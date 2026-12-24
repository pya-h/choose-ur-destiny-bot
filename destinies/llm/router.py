"""Provider fallback, retries, rate limits and concurrency control."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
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
    RateLimitWaitTimeoutError,
)
from destinies.llm.health import HealthRegistry, HealthStatus
from destinies.llm.ratelimit import RateLimiter, TokenBucket
from destinies.llm.tokens import estimate_tokens
from destinies.llm.types import (
    ChatRequest,
    StreamEvent,
    StreamStarted,
    StreamStatus,
    StreamStatusKind,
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
    max_rate_limit_retries: int = 2
    max_queue_wait_seconds: float = 30.0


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
            rate_limit_retries = 0
            health = self._health.state(ref)
            if not self._health.is_usable(ref):
                wait = self._cooldown_wait(health.status, health.retry_at)
                if (
                    wait is not None
                    and wait <= self._config.max_queue_wait_seconds
                    and rate_limit_retries < self._config.max_rate_limit_retries
                ):
                    rate_limit_retries += 1
                    yield StreamStatus(
                        kind=StreamStatusKind.RATE_LIMITED,
                        provider=ref,
                        wait_seconds=wait,
                    )
                    await self._sleep(wait)
                    if not self._health.is_usable(ref):
                        failures.append(f"{ref}: marked unavailable")
                        continue
                else:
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

            attempt = 1
            while attempt <= self._config.max_attempts:
                try:
                    async for status in self._acquire_rate(bucket, estimated, ref):
                        yield status
                except RateLimitWaitTimeoutError as error:
                    failures.append(f"{ref}: {error.reason}")
                    break

                started = False
                usage_recorded = False
                succeeded = False
                chars = 0
                first_token_deadline = loop.time() + self._config.first_token_timeout_seconds
                try:
                    if self._semaphore.locked():
                        yield StreamStatus(
                            kind=StreamStatusKind.WAITING_CAPACITY,
                            provider=ref,
                            wait_seconds=None,
                        )
                    async with self._semaphore:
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
                                    and not usage_recorded
                                ):
                                    bucket.record_usage(event.usage.total_tokens, estimated)
                                    usage_recorded = True
                                yield event

                    if not started:
                        raise ProviderStreamError(ref.provider, "provider returned no text")
                    succeeded = True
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
                    if error.status == 429:
                        if self._has_usable_candidate(candidates[index + 1 :]):
                            break
                        wait = (
                            float(error.retry_after)
                            if error.retry_after is not None
                            else self._backoff(attempt)
                        )
                        if rate_limit_retries >= self._config.max_rate_limit_retries:
                            failures.append(f"{ref}: rate limit retry budget exhausted")
                            break
                        if wait > self._config.max_queue_wait_seconds:
                            failures.append(
                                f"{ref}: rate limited; wait ~{wait:.0f}s exceeds limit "
                                f"{self._config.max_queue_wait_seconds:.0f}s"
                            )
                            break
                        rate_limit_retries += 1
                        yield StreamStatus(
                            kind=StreamStatusKind.RATE_LIMITED,
                            provider=ref,
                            wait_seconds=wait,
                        )
                        await self._sleep(wait)
                        continue
                    if not error.retryable or attempt >= self._config.max_attempts:
                        break
                    wait = self._backoff(attempt)
                    yield StreamStatus(
                        kind=StreamStatusKind.RETRYING,
                        provider=ref,
                        wait_seconds=wait,
                    )
                    await self._sleep(wait)
                    attempt += 1
                    continue

                except ProviderRefusalError:
                    # a content refusal will fail on every provider; never retry or fall back
                    raise

                except (ProviderTimeoutError, ProviderStreamError) as error:
                    self._health.record_error(ref, error)
                    failures.append(f"{ref}: {error.message}")
                    if started:
                        raise
                    if attempt >= self._config.max_attempts:
                        break
                    wait = self._backoff(attempt)
                    await self._sleep(wait)
                    attempt += 1
                    continue

                finally:
                    if not usage_recorded and not succeeded:
                        bucket.refund_tokens(estimated)

            if index + 1 < len(candidates):
                logger.warning(
                    "provider failed; falling back",
                    extra={"event": "llm_fallback", "fallback_from": str(ref)},
                )

        raise AllProvidersFailedError(failures)

    async def _acquire_rate(
        self, bucket: TokenBucket, estimated: int, ref: ProviderModel
    ) -> AsyncGenerator[StreamStatus]:
        waited = 0.0
        budget = self._config.max_queue_wait_seconds
        while True:
            blocked = await bucket.try_reserve(estimated)
            if blocked is None:
                return
            if math.isinf(blocked.wait_seconds) or blocked.wait_seconds > budget - waited:
                reason = blocked.reason
                if not math.isinf(blocked.wait_seconds):
                    reason = f"{reason}; needs ~{blocked.wait_seconds:.0f}s, limit {budget:.0f}s"
                raise RateLimitWaitTimeoutError(reason, wait_seconds=blocked.wait_seconds)
            yield StreamStatus(
                kind=StreamStatusKind.RATE_LIMITED,
                provider=ref,
                wait_seconds=blocked.wait_seconds,
            )
            await bucket.sleep(blocked.wait_seconds)
            waited += blocked.wait_seconds

    def _has_usable_candidate(self, candidates: tuple[RegisteredModel, ...]) -> bool:
        return any(self._health.is_usable(item.ref) for item in candidates)

    def _cooldown_wait(self, status: HealthStatus, retry_at: datetime | None) -> float | None:
        if status is not HealthStatus.COOLDOWN or retry_at is None:
            return None
        return max(0.0, (retry_at - self._clock()).total_seconds())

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
