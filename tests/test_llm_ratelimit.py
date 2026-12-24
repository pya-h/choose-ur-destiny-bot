import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from destinies.config import ProviderName
from destinies.llm.errors import RateLimitWaitTimeoutError
from destinies.llm.ratelimit import RateLimiter, RateLimitWait, TokenBucket
from destinies.story.models import ProviderModel
from tests.support import provider_spec, registry_of

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _advancing_sleep(clock: Clock, sleeps: list[float]):
    async def sleep(delay: float) -> None:
        sleeps.append(delay)
        clock.now += timedelta(seconds=delay)

    return sleep


async def test_rpm_resets_on_the_minute_boundary_and_waits() -> None:
    clock = Clock(NOW)
    sleeps: list[float] = []
    waits: list[RateLimitWait] = []

    async def notify(wait: RateLimitWait) -> None:
        waits.append(wait)

    bucket = TokenBucket(
        rpm=2,
        rpd=0,
        tpm=0,
        clock=clock,
        sleep=_advancing_sleep(clock, sleeps),
    )

    assert await bucket.try_reserve(0) is None
    assert await bucket.try_reserve(0) is None
    blocked = await bucket.try_reserve(0)
    assert blocked is not None
    assert blocked.wait_seconds == pytest.approx(60.0)

    waited = await bucket.acquire(0, deadline=90, wait_notifier=notify)
    assert waited == pytest.approx(60.0)
    assert sleeps == [pytest.approx(60.0)]
    assert len(waits) == 1
    assert "requests per minute" in waits[0].reason
    assert bucket.snapshot().requests_this_minute == 1
    assert bucket.snapshot().requests_today == 3


async def test_rpd_boundary_waits_or_times_out() -> None:
    clock = Clock(NOW)
    sleeps: list[float] = []
    bucket = TokenBucket(
        rpm=0,
        rpd=1,
        tpm=0,
        clock=clock,
        sleep=_advancing_sleep(clock, sleeps),
    )
    assert await bucket.try_reserve(0) is None

    with pytest.raises(RateLimitWaitTimeoutError, match="daily request limit") as info:
        await bucket.acquire(0, deadline=30)
    assert info.value.wait_seconds == pytest.approx(12 * 3600)
    assert sleeps == []

    clock.now += timedelta(days=1)
    assert await bucket.try_reserve(0) is None


async def test_tpm_counts_estimates_usage_corrections_and_refunds() -> None:
    clock = Clock(NOW)
    bucket = TokenBucket(rpm=0, rpd=0, tpm=100, clock=clock)

    assert await bucket.try_reserve(60) is None
    bucket.record_usage(80, 60)
    assert bucket.snapshot().tokens_this_minute == 80
    blocked = bucket.wait_info(30)
    assert blocked is not None
    assert blocked.wait_seconds == pytest.approx(60.0)
    assert bucket.wait_info(20) is None

    bucket.refund_tokens(80)
    assert bucket.snapshot().tokens_this_minute == 0
    assert await bucket.try_reserve(100) is None


async def test_zero_limits_mean_unlimited() -> None:
    bucket = TokenBucket(rpm=0, rpd=0, tpm=0)

    for _ in range(50):
        assert await bucket.try_reserve(10_000) is None


async def test_request_larger_than_tpm_fails_immediately() -> None:
    bucket = TokenBucket(rpm=0, rpd=0, tpm=100)

    with pytest.raises(RateLimitWaitTimeoutError, match="per-minute limit is 100"):
        await bucket.acquire(150, deadline=30)


async def test_concurrent_reserves_never_exceed_the_bucket() -> None:
    bucket = TokenBucket(rpm=2, rpd=0, tpm=0)

    results = await asyncio.gather(
        *(bucket.acquire(0, deadline=0) for _ in range(5)),
        return_exceptions=True,
    )

    successes = [result for result in results if result == 0.0]
    failures = [result for result in results if isinstance(result, RateLimitWaitTimeoutError)]
    assert len(successes) == 2
    assert len(failures) == 3
    assert bucket.snapshot().requests_this_minute == 2
    assert bucket.snapshot().requests_today == 2


async def test_cancelled_waiter_does_not_corrupt_counts() -> None:
    clock = Clock(NOW)
    entered = asyncio.Event()

    async def blocked_sleep(delay: float) -> None:
        _ = delay
        entered.set()
        await asyncio.Future()

    bucket = TokenBucket(rpm=1, rpd=0, tpm=0, clock=clock, sleep=blocked_sleep)
    assert await bucket.try_reserve(0) is None

    waiter = asyncio.create_task(bucket.acquire(0, deadline=60))
    await asyncio.wait_for(entered.wait(), timeout=1.0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter

    assert bucket.snapshot().requests_this_minute == 1
    assert bucket.snapshot().requests_today == 1

    clock.now += timedelta(minutes=1)
    assert await bucket.acquire(0, deadline=0) == 0.0
    assert bucket.snapshot().requests_this_minute == 1


def test_limiter_has_one_bucket_per_provider() -> None:
    registry = registry_of(
        {
            ProviderName.GEMINI.value: provider_spec("gemini", rpm=5),
            ProviderName.GROQ.value: provider_spec("groq", rpm=5),
        }
    )
    limiter = RateLimiter(registry.models)

    assert limiter.bucket_for(ProviderModel("gemini", "any")) is limiter.bucket_for(
        ProviderModel("gemini", "other")
    )
    assert limiter.bucket_for(ProviderModel("gemini", "any")) is not limiter.bucket_for(
        ProviderModel("groq", "any")
    )


async def test_release_request_refunds_the_reservation() -> None:
    clock = Clock(NOW)
    bucket = TokenBucket(rpm=2, rpd=0, tpm=100, clock=clock)

    assert await bucket.try_reserve(60) is None
    assert bucket.snapshot().requests_this_minute == 1
    assert bucket.snapshot().tokens_this_minute == 60

    bucket.release_request(60)

    snapshot = bucket.snapshot()
    assert snapshot.requests_this_minute == 0
    assert snapshot.requests_today == 0
    assert snapshot.tokens_this_minute == 0


async def test_release_request_after_minute_rollover_keeps_new_minute_counts() -> None:
    clock = Clock(NOW)
    bucket = TokenBucket(rpm=2, rpd=0, tpm=0, clock=clock)

    assert await bucket.try_reserve(0) is None
    clock.now += timedelta(minutes=1)
    assert await bucket.try_reserve(0) is None

    # the stale release belongs to the closed minute; it must not touch the new one
    bucket.release_request(0)

    snapshot = bucket.snapshot()
    assert snapshot.requests_this_minute == 1
    assert snapshot.requests_today == 2


async def test_refund_tokens_after_minute_rollover_does_not_undercount() -> None:
    clock = Clock(NOW)
    bucket = TokenBucket(rpm=2, rpd=0, tpm=100, clock=clock)

    assert await bucket.try_reserve(60) is None
    clock.now += timedelta(minutes=1)
    assert await bucket.try_reserve(0) is None

    bucket.refund_tokens(60)

    snapshot = bucket.snapshot()
    assert snapshot.tokens_this_minute == 0
    assert snapshot.requests_this_minute == 1
