"""Lazy provider health checks shared across users."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from destinies.config import RegisteredModel
from destinies.llm.client import LlmClient
from destinies.llm.errors import LlmError, ProviderHTTPError
from destinies.story.models import ProviderModel
from destinies.timeutil import utc_now

logger = logging.getLogger(__name__)

_MIN_REFRESH_INTERVAL_SECONDS = 1.0


class HealthStatus(StrEnum):
    UNKNOWN = "unknown"
    HEALTHY = "healthy"
    COOLDOWN = "cooldown"
    UNAUTHORIZED = "unauthorized"
    UNREACHABLE = "unreachable"


@dataclass(frozen=True, slots=True)
class ModelHealth:
    ref: ProviderModel
    status: HealthStatus
    checked_at: datetime | None
    detail: str | None
    retry_at: datetime | None


class HealthRegistry:
    def __init__(
        self,
        *,
        clock: Callable[[], datetime] = utc_now,
        ttl_seconds: float = 600.0,
        cooldown_seconds: float = 60.0,
        unreachable_cooldown_seconds: float = 20.0,
    ) -> None:
        self._clock = clock
        self._ttl_seconds = ttl_seconds
        self._cooldown_seconds = cooldown_seconds
        self._unreachable_cooldown_seconds = max(0.0, unreachable_cooldown_seconds)
        self._refresh_lock = asyncio.Lock()
        self._states: dict[ProviderModel, ModelHealth] = {}

    def state(self, ref: ProviderModel) -> ModelHealth:
        return self._states.get(
            ref,
            ModelHealth(
                ref=ref, status=HealthStatus.UNKNOWN, checked_at=None, detail=None, retry_at=None
            ),
        )

    def is_usable(self, ref: ProviderModel, *, now: datetime | None = None) -> bool:
        state = self.state(ref)
        if state.status is HealthStatus.UNAUTHORIZED:
            return False
        if state.status in {HealthStatus.COOLDOWN, HealthStatus.UNREACHABLE}:
            if state.retry_at is None:
                return False
            return (now or self._clock()) >= state.retry_at
        return True

    def mark_healthy(self, ref: ProviderModel) -> ModelHealth:
        return self._store(
            ModelHealth(
                ref=ref,
                status=HealthStatus.HEALTHY,
                checked_at=self._clock(),
                detail=None,
                retry_at=None,
            )
        )

    def record_error(self, ref: ProviderModel, error: LlmError) -> ModelHealth:
        now = self._clock()
        if isinstance(error, ProviderHTTPError) and error.auth_failed:
            return self._store(
                ModelHealth(
                    ref=ref,
                    status=HealthStatus.UNAUTHORIZED,
                    checked_at=now,
                    detail="the API key was rejected; fix it and restart",
                    retry_at=None,
                )
            )
        if isinstance(error, ProviderHTTPError) and error.status == 429:
            wait = error.retry_after or self._cooldown_seconds
            return self._store(
                ModelHealth(
                    ref=ref,
                    status=HealthStatus.COOLDOWN,
                    checked_at=now,
                    detail="rate limited by the provider",
                    retry_at=now + timedelta(seconds=wait),
                )
            )
        return self._store(
            ModelHealth(
                ref=ref,
                status=HealthStatus.UNREACHABLE,
                checked_at=now,
                detail=str(error),
                retry_at=now + timedelta(seconds=self._unreachable_cooldown_seconds),
            )
        )

    async def refresh(
        self,
        client: LlmClient,
        models: Sequence[RegisteredModel],
        *,
        force: bool = False,
    ) -> tuple[ModelHealth, ...]:
        async with self._refresh_lock:
            return await self._refresh_locked(client, models, force=force)

    async def _refresh_locked(
        self,
        client: LlmClient,
        models: Sequence[RegisteredModel],
        *,
        force: bool,
    ) -> tuple[ModelHealth, ...]:
        now = self._clock()
        states: list[ModelHealth | None] = [None] * len(models)
        pending: list[tuple[int, RegisteredModel]] = []
        for index, registered in enumerate(models):
            cached = self._states.get(registered.ref)
            if not force and cached is not None and _is_fresh(cached, now, self._ttl_seconds):
                states[index] = cached
            else:
                pending.append((index, registered))

        # probes run concurrently: one unreachable provider must not delay the rest
        async def probe(index: int, registered: RegisteredModel) -> None:
            try:
                await client.probe(registered.spec, registered.ref.model)
            except LlmError as error:
                states[index] = self.record_error(registered.ref, error)
            else:
                states[index] = self.mark_healthy(registered.ref)

        await asyncio.gather(*(probe(index, registered) for index, registered in pending))
        return tuple(state for state in states if state is not None)

    def _store(self, state: ModelHealth) -> ModelHealth:
        self._states[state.ref] = state
        return state


class HealthRefreshScheduler:
    """Refresh provider health in the background without overlapping probes."""

    def __init__(
        self,
        health: HealthRegistry,
        client: LlmClient,
        models: Sequence[RegisteredModel],
        *,
        interval_seconds: float,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._health = health
        self._client = client
        self._models = tuple(models)
        self._interval_seconds = max(_MIN_REFRESH_INTERVAL_SECONDS, interval_seconds)
        self._sleep = sleep
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                await self._health.refresh(self._client, self._models)
            except Exception:
                logger.warning(
                    "health refresh failed",
                    extra={"event": "health_refresh_failed"},
                    exc_info=True,
                )
            await self._sleep(self._interval_seconds)


def _is_fresh(state: ModelHealth, now: datetime, ttl_seconds: float) -> bool:
    if state.checked_at is None:
        return False
    return (now - state.checked_at).total_seconds() < ttl_seconds
