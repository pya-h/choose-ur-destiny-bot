"""In-memory per-provider rate limiting (RPM, RPD, TPM)."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from destinies.config import RegisteredModel
from destinies.llm.errors import RateLimitWaitTimeoutError
from destinies.story.models import ProviderModel
from destinies.timeutil import utc_now

type Clock = Callable[[], datetime]
type Sleep = Callable[[float], Awaitable[None]]
type WaitNotifier = Callable[["RateLimitWait"], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class RateLimitWait:
    wait_seconds: float
    reason: str


@dataclass(frozen=True, slots=True)
class BucketSnapshot:
    requests_this_minute: int
    requests_today: int
    tokens_this_minute: int


@dataclass(slots=True)
class _Reservation:
    """A reserved request: the quota it charged and the window it belongs to."""

    estimated_tokens: int
    minute: datetime
    day: date


class TokenBucket:
    def __init__(
        self,
        rpm: int,
        rpd: int,
        tpm: int,
        *,
        clock: Clock = utc_now,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._rpm = rpm
        self._rpd = rpd
        self._tpm = tpm
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()
        now = clock()
        self._minute = now.replace(second=0, microsecond=0)
        self._day: date = now.date()
        self._minute_requests = 0
        self._day_requests = 0
        self._minute_tokens = 0
        self._reservations: list[_Reservation] = []

    def _roll(self) -> None:
        now = self._clock()
        minute = now.replace(second=0, microsecond=0)
        if minute != self._minute:
            self._minute = minute
            self._minute_requests = 0
            self._minute_tokens = 0
        if now.date() != self._day:
            self._day = now.date()
            self._day_requests = 0

    def _same_window(self) -> bool:
        """Whether the bucket counters still belong to the current minute/day."""
        now = self._clock()
        return now.replace(second=0, microsecond=0) == self._minute and now.date() == self._day

    def wait_info(self, estimated_tokens: int) -> RateLimitWait | None:
        self._roll()
        return self._blocked(estimated_tokens)

    def _blocked(self, estimated_tokens: int) -> RateLimitWait | None:
        now = self._clock()
        waits: list[RateLimitWait] = []
        if self._rpm and self._minute_requests >= self._rpm:
            waits.append(
                RateLimitWait(
                    max(0.001, _seconds_until_next_minute(now)),
                    f"requests per minute limit ({self._rpm}) reached",
                )
            )
        if self._rpd and self._day_requests >= self._rpd:
            waits.append(
                RateLimitWait(
                    max(0.001, _seconds_until_next_day(now)),
                    f"daily request limit ({self._rpd}) reached",
                )
            )
        if self._tpm and self._minute_tokens + estimated_tokens > self._tpm:
            if estimated_tokens > self._tpm:
                return RateLimitWait(
                    math.inf,
                    f"request needs ~{estimated_tokens} tokens, per-minute limit is {self._tpm}",
                )
            waits.append(
                RateLimitWait(
                    max(0.001, _seconds_until_next_minute(now)),
                    f"tokens per minute limit ({self._tpm}) reached",
                )
            )
        if not waits:
            return None
        return max(waits, key=lambda item: item.wait_seconds)

    async def try_reserve(self, estimated_tokens: int) -> RateLimitWait | None:
        """Atomically reserve quota, or report how long the caller must wait."""
        async with self._lock:
            self._roll()
            blocked = self._blocked(estimated_tokens)
            if blocked is not None:
                return blocked
            self._minute_requests += 1
            self._day_requests += 1
            self._minute_tokens += estimated_tokens
            self._reservations.append(_Reservation(estimated_tokens, self._minute, self._day))
            return None

    async def acquire(
        self,
        estimated_tokens: int,
        *,
        deadline: float,
        wait_notifier: WaitNotifier | None = None,
    ) -> float:
        """Reserve one request, waiting up to `deadline` seconds; returns time waited."""
        waited = 0.0
        while True:
            blocked = await self.try_reserve(estimated_tokens)
            if blocked is None:
                return waited
            if math.isinf(blocked.wait_seconds) or blocked.wait_seconds > deadline - waited:
                raise RateLimitWaitTimeoutError(
                    f"{blocked.reason}; needs ~{blocked.wait_seconds:.0f}s",
                    wait_seconds=blocked.wait_seconds,
                )
            if wait_notifier is not None:
                await wait_notifier(blocked)
            await self._sleep(blocked.wait_seconds)
            waited += blocked.wait_seconds

    async def sleep(self, seconds: float) -> None:
        await self._sleep(seconds)

    def record_usage(self, actual_tokens: int, estimated_tokens: int) -> None:
        reservation = self._take_reservation(estimated_tokens)
        same_window = (
            reservation is not None
            and reservation.minute == self._minute
            and reservation.day == self._day
        )
        self._roll()
        if same_window:
            self._minute_tokens = max(0, self._minute_tokens + actual_tokens - estimated_tokens)
        else:
            # the reservation belonged to a closed window; only the actual usage applies
            self._minute_tokens = max(0, self._minute_tokens + actual_tokens)

    def refund_tokens(self, estimated_tokens: int) -> None:
        self._take_reservation(estimated_tokens)
        if not self._same_window():
            # the estimate belonged to a closed window; nothing to refund
            return
        self._minute_tokens = max(0, self._minute_tokens - estimated_tokens)

    def release_request(self, estimated_tokens: int) -> None:
        """Undo a reservation whose provider call never started.

        A request is recorded only when the provider call starts, so a
        reservation that never reached the call is refunded here: the
        request counts and the reserved token estimate are removed while
        they still belong to the current window.
        """
        reservation = self._take_reservation(estimated_tokens)
        if reservation is None or (
            reservation.minute != self._minute or reservation.day != self._day
        ):
            # the reservation belonged to a closed window; nothing to undo
            return
        self._minute_requests = max(0, self._minute_requests - 1)
        self._day_requests = max(0, self._day_requests - 1)
        self._minute_tokens = max(0, self._minute_tokens - estimated_tokens)

    def _take_reservation(self, estimated_tokens: int) -> _Reservation | None:
        """Remove and return the oldest reservation for this estimate."""
        for index in range(len(self._reservations)):
            if self._reservations[index].estimated_tokens == estimated_tokens:
                return self._reservations.pop(index)
        return None

    def snapshot(self) -> BucketSnapshot:
        self._roll()
        return BucketSnapshot(
            requests_this_minute=self._minute_requests,
            requests_today=self._day_requests,
            tokens_this_minute=self._minute_tokens,
        )


class RateLimiter:
    def __init__(
        self,
        models: Iterable[RegisteredModel],
        *,
        clock: Clock = utc_now,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._buckets: dict[str, TokenBucket] = {}
        for registered in models:
            spec = registered.spec
            self._buckets.setdefault(
                spec.name,
                TokenBucket(spec.rpm, spec.rpd, spec.tpm, clock=clock, sleep=sleep),
            )

    def bucket_for(self, ref: ProviderModel) -> TokenBucket:
        bucket = self._buckets.get(ref.provider)
        if bucket is None:
            raise KeyError(f"no rate bucket for {ref}")
        return bucket


def _seconds_until_next_minute(now: datetime) -> float:
    next_minute = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    return (next_minute - now).total_seconds()


def _seconds_until_next_day(now: datetime) -> float:
    next_day = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return (next_day - now).total_seconds()
