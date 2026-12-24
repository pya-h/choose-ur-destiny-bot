"""Provider fallback, retries, rate limits and concurrency control."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

from destinies.config import ModelRegistry, RegisteredModel
from destinies.llm.client import LlmClient
from destinies.llm.errors import (
    AllProvidersFailedError,
    DailyBudgetExceededError,
    ProviderHTTPError,
    ProviderRefusalError,
    ProviderStreamError,
    ProviderTimeoutError,
)
from destinies.llm.health import HealthRegistry
from destinies.llm.ratelimit import RateLimiter
from destinies.llm.tokens import estimate_tokens
from destinies.llm.types import (
    ChatRequest,
    StreamEvent,
    StreamStarted,
    TextDelta,
    UsageReport,
)
from destinies.story.models import ProviderModel
from destinies.timeutil import utc_now

logger = logging.getLogger(__name__)

type Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class RouterConfig:
    max_attempts: int = 3
    backoff_base_seconds: float = 0.5
    backoff_max_seconds: float = 8.0
    max_concurrent: int = 4
    first_token_timeout_seconds: float = 20.0
    stream_idle_timeout_seconds: float = 20.0


class LlmRouter:
    def __init__(
        self,
        *,
        client: LlmClient,
        registry: ModelRegistry,
        limiter: RateLimiter,
        health: HealthRegistry,
        config: RouterConfig = RouterConfig(),
        sleep: Sleep = asyncio.sleep,
        rng: Callable[[], float] = random.random,
        daily_budget: int = 0,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._client = client
        self._registry = registry
        self._limiter = limiter
        self._health = health
        self._config = config
        self._sleep = sleep
        self._rng = rng
        self._semaphore = asyncio.Semaphore(config.max_concurrent)
        self._daily_budget = max(0, daily_budget)
        self._clock = clock
        self._budget_day: str = ""
        self._day_requests = 0

    async def stream(
        self, request: ChatRequest, preferred: ProviderModel | None = None
    ) -> AsyncGenerator[StreamEvent]:
        self._refresh_budget_day()
        if self._daily_budget > 0:
            if self._day_requests >= self._daily_budget:
                logger.warning(
                    "daily request budget exhausted",
                    extra={"event": "daily_budget_exhausted", "requests": self._day_requests},
                )
                raise DailyBudgetExceededError()
            self._day_requests += 1
        candidates = self._candidates(preferred)
        failures: list[str] = []
        loop = asyncio.get_running_loop()
        for index, registered in enumerate(candidates):
            ref = registered.ref
            if not self._health.is_usable(ref):
                failures.append(f"{ref}: marked unavailable")
                continue

            bucket = self._limiter.bucket_for(ref)
            estimated = _estimate_request_tokens(request)
            if estimated > registered.spec.context_tokens:
                failures.append(
                    f"{ref}: request needs ~{estimated} tokens, "
                    f"context holds {registered.spec.context_tokens}"
                )
                continue
            if not bucket.can_spend(estimated):
                failures.append(f"{ref}: rate limit reached")
                continue

            for attempt in range(1, self._config.max_attempts + 1):
                if attempt > 1 and not bucket.can_spend(estimated):
                    failures.append(f"{ref}: rate limit reached")
                    break
                started = False
                chars = 0
                first_token_deadline = loop.time() + self._config.first_token_timeout_seconds
                try:
                    async with self._semaphore:
                        bucket.record_request(estimated)
                        stream = self._client.stream_chat(registered.spec, ref.model, request)
                        async with contextlib.aclosing(stream):
                            while True:
                                timeout = (
                                    self._config.stream_idle_timeout_seconds
                                    if started
                                    else max(0.0, first_token_deadline - loop.time())
                                )
                                try:
                                    async with asyncio.timeout(timeout):
                                        event = await anext(stream)
                                except StopAsyncIteration:
                                    break
                                except TimeoutError as exc:
                                    detail = (
                                        "stream stalled for "
                                        f"{self._config.stream_idle_timeout_seconds:g}s"
                                        if started
                                        else "no text within "
                                        f"{self._config.first_token_timeout_seconds:g}s"
                                    )
                                    raise ProviderTimeoutError(ref.provider, detail) from exc
                                if isinstance(event, TextDelta) and event.text:
                                    chars += len(event.text)
                                    if not started:
                                        started = True
                                        yield StreamStarted(
                                            provider=ref,
                                            fallback_from=(
                                                preferred
                                                if preferred is not None and ref != preferred
                                                else None
                                            ),
                                        )
                                elif (
                                    isinstance(event, UsageReport)
                                    and event.usage.total_tokens is not None
                                ):
                                    bucket.record_usage(event.usage.total_tokens, estimated)
                                yield event

                    if not started:
                        raise ProviderStreamError(ref.provider, "provider returned no text")
                    self._health.mark_healthy(ref)
                    logger.info(
                        "turn streamed",
                        extra={
                            "event": "llm_completed",
                            "provider": ref.provider,
                            "model": ref.model,
                            "chars": chars,
                        },
                    )
                    return

                except ProviderHTTPError as error:
                    self._health.record_error(ref, error)
                    failures.append(f"{ref}: HTTP {error.status}")
                    if error.fallback_blocked or started:
                        raise
                    if error.status == 429 or not error.retryable:
                        break
                    if attempt == self._config.max_attempts:
                        break
                    await self._sleep(self._backoff(attempt))

                except ProviderRefusalError:
                    # a content refusal will fail on every provider; never retry or fall back
                    raise

                except (ProviderTimeoutError, ProviderStreamError) as error:
                    self._health.record_error(ref, error)
                    failures.append(f"{ref}: {error.message}")
                    if started:
                        raise
                    if attempt == self._config.max_attempts:
                        break
                    await self._sleep(self._backoff(attempt))

            if index + 1 < len(candidates):
                logger.warning(
                    "provider failed; falling back",
                    extra={"event": "llm_fallback", "fallback_from": str(ref)},
                )

        raise AllProvidersFailedError(failures)

    def _refresh_budget_day(self) -> None:
        today = self._clock().date().isoformat()
        if today != self._budget_day:
            self._budget_day = today
            self._day_requests = 0

    def _candidates(self, preferred: ProviderModel | None) -> tuple[RegisteredModel, ...]:
        auto = self._registry.models
        if preferred is None:
            return auto
        pinned = self._registry.get(preferred)
        if pinned is None:
            logger.warning(
                "pinned model is not configured",
                extra={"event": "model_missing", "model": str(preferred)},
            )
            return auto
        return (pinned, *(item for item in auto if item.ref != preferred))

    def _backoff(self, attempt: int) -> float:
        base = self._config.backoff_base_seconds
        delay = min(base * (2 ** (attempt - 1)), self._config.backoff_max_seconds)
        return delay + self._rng() * base


def _estimate_request_tokens(request: ChatRequest) -> int:
    return sum(estimate_tokens(message.content) for message in request.messages) + (
        request.max_tokens or 0
    )
