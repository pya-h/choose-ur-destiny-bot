import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from datetime import UTC, datetime, timedelta

import pytest

from destinies.config import ProviderSpec
from destinies.llm.errors import (
    AllProvidersFailedError,
    ProviderHTTPError,
    ProviderStreamError,
    ProviderTimeoutError,
)
from destinies.llm.health import HealthRegistry, HealthStatus
from destinies.llm.ratelimit import RateLimiter
from destinies.llm.router import LlmRouter, RouterConfig
from destinies.llm.tokens import estimate_tokens
from destinies.llm.types import (
    ChatMessage,
    ChatRequest,
    StreamEvent,
    StreamStarted,
    StreamStatus,
    StreamStatusKind,
    TextDelta,
    TokenUsage,
    UsageReport,
)
from destinies.story.models import ProviderModel
from destinies.timeutil import utc_now
from tests.support import provider_spec, registry_of

GEMINI = ProviderModel("gemini", "gemini-model")
GROQ = ProviderModel("groq", "groq-model")
REQUEST = ChatRequest(messages=(ChatMessage(role="user", content="continue"),))

type Step = StreamEvent | Exception


class ScriptedClient:
    def __init__(self, script: dict[str, list[list[Step]]]) -> None:
        self.script = script
        self.calls: list[tuple[str, str]] = []

    async def stream_chat(
        self, spec: ProviderSpec, model: str, request: ChatRequest
    ) -> AsyncGenerator[StreamEvent, None]:
        self.calls.append((spec.name, model))
        runs = self.script[spec.name]
        run = runs.pop(0) if len(runs) > 1 else runs[0]
        for step in run:
            if isinstance(step, Exception):
                raise step
            yield step

    async def probe(self, spec: ProviderSpec, model: str) -> None:
        return None


class BlockingClient:
    def __init__(self, modes: dict[str, str] | None = None) -> None:
        self.modes = modes or {}
        self.calls: list[tuple[str, str]] = []
        self.closed: list[tuple[str, str]] = []

    async def stream_chat(
        self, spec: ProviderSpec, model: str, request: ChatRequest
    ) -> AsyncGenerator[StreamEvent, None]:
        _ = request
        self.calls.append((spec.name, model))
        mode = self.modes.get(spec.name, "text")
        try:
            if mode == "silent":
                await asyncio.Event().wait()
            elif mode == "stall":
                yield TextDelta("partial")
                await asyncio.Event().wait()
            else:
                yield TextDelta("ok")
        finally:
            self.closed.append((spec.name, model))

    async def probe(self, spec: ProviderSpec, model: str) -> None:
        return None


class GateClient:
    def __init__(self, started: asyncio.Event, release: asyncio.Event) -> None:
        self.started = started
        self.release = release
        self.calls = 0
        self.closed = 0

    async def stream_chat(
        self, spec: ProviderSpec, model: str, request: ChatRequest
    ) -> AsyncGenerator[StreamEvent, None]:
        _ = spec, model, request
        self.calls += 1
        call = self.calls
        try:
            if call == 1:
                yield TextDelta("first")
                self.started.set()
                await self.release.wait()
                yield TextDelta(" done")
            else:
                yield TextDelta(f"call{call}")
        finally:
            self.closed += 1

    async def probe(self, spec: ProviderSpec, model: str) -> None:
        return None


async def _drain(router: LlmRouter) -> list[StreamEvent]:
    return [event async for event in router.stream(REQUEST)]


async def _drain_texts(stream: AsyncIterator[StreamEvent]) -> list[str]:
    return [event.text async for event in stream if isinstance(event, TextDelta)]


class Harness:
    def __init__(
        self,
        script: dict[str, list[list[Step]]],
        *,
        max_attempts: int = 2,
        max_queue_wait_seconds: float = 30.0,
        max_rate_limit_retries: int = 2,
        specs: dict[str, ProviderSpec] | None = None,
        limiter: RateLimiter | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.client = ScriptedClient(script)
        self.registry = registry_of(
            specs
            or {
                "gemini": provider_spec("gemini"),
                "groq": provider_spec("groq"),
            }
        )
        self.limiter = limiter or RateLimiter(self.registry.models)
        self.health = HealthRegistry()
        self.delays: list[float] = []
        self.router = LlmRouter(
            client=self.client,
            registry=self.registry,
            limiter=self.limiter,
            health=self.health,
            config=RouterConfig(
                max_attempts=max_attempts,
                backoff_base_seconds=0.0,
                backoff_max_seconds=0.0,
                max_queue_wait_seconds=max_queue_wait_seconds,
                max_rate_limit_retries=max_rate_limit_retries,
            ),
            sleep=self._sleep,
            rng=lambda: 0.0,
            clock=clock or utc_now,
        )

    async def _sleep(self, delay: float) -> None:
        self.delays.append(delay)

    async def collect(self, preferred: ProviderModel | None = None) -> list[StreamEvent]:
        return [event async for event in self.router.stream(REQUEST, preferred)]


async def _noop_sleep(delay: float) -> None:
    return None


def text(value: str) -> TextDelta:
    return TextDelta(value)


async def test_retries_within_a_provider_then_falls_back() -> None:
    harness = Harness(
        {
            "gemini": [
                [ProviderTimeoutError("gemini", "timed out")],
                [ProviderTimeoutError("gemini", "timed out")],
            ],
            "groq": [[text("Hello")]],
        }
    )

    events = await harness.collect()

    retry_status = next(event for event in events if isinstance(event, StreamStatus))
    assert retry_status.kind is StreamStatusKind.RETRYING
    assert retry_status.provider == GEMINI
    started = next(event for event in events if isinstance(event, StreamStarted))
    assert started.provider == GROQ
    assert started.fallback_from is None
    assert [event.text for event in events if isinstance(event, TextDelta)] == ["Hello"]
    assert harness.client.calls == [
        ("gemini", "gemini-model"),
        ("gemini", "gemini-model"),
        ("groq", "groq-model"),
    ]
    assert harness.delays == [0.0]
    assert harness.health.state(GEMINI).status is HealthStatus.UNREACHABLE
    assert harness.health.state(GROQ).status is HealthStatus.HEALTHY


async def test_pinned_model_failure_reports_the_fallback() -> None:
    harness = Harness(
        {"gemini": [[ProviderStreamError("gemini", "dropped")]], "groq": [[text("ok")]]},
        max_attempts=1,
    )

    events = await harness.collect(preferred=GEMINI)

    assert isinstance(events[0], StreamStarted)
    assert events[0].provider == GROQ
    assert events[0].fallback_from == GEMINI


async def test_auth_failure_is_not_retried_or_called_again() -> None:
    harness = Harness(
        {
            "gemini": [[ProviderHTTPError("gemini", 401, "bad key")]],
            "groq": [[text("ok")]],
        },
        max_attempts=1,
    )

    await harness.collect()
    assert harness.client.calls == [("gemini", "gemini-model"), ("groq", "groq-model")]

    await harness.collect()
    assert harness.client.calls == [
        ("gemini", "gemini-model"),
        ("groq", "groq-model"),
        ("groq", "groq-model"),
    ]
    assert harness.health.state(GEMINI).status is HealthStatus.UNAUTHORIZED


async def test_rate_limit_falls_back_first_when_another_provider_is_usable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    harness = Harness(
        {
            "gemini": [[ProviderHTTPError("gemini", 429, "slow down", retry_after=60)]],
            "groq": [[text("ok")]],
        }
    )

    with caplog.at_level(logging.WARNING, logger="destinies.llm.router"):
        await harness.collect()

    assert harness.client.calls == [("gemini", "gemini-model"), ("groq", "groq-model")]
    state = harness.health.state(GEMINI)
    assert state.status is HealthStatus.COOLDOWN
    assert state.retry_at is not None

    fallback = next(
        record for record in caplog.records if record.message == "provider failed; falling back"
    )
    assert getattr(fallback, "fallback_from", None) == "gemini:gemini-model"


async def test_rate_limit_waits_and_retries_when_no_other_provider_is_usable() -> None:
    harness = Harness(
        {
            "gemini": [
                [ProviderHTTPError("gemini", 429, "slow down", retry_after=5)],
                [text("recovered")],
            ],
            "groq": [[text("never")]],
        },
        specs={"gemini": provider_spec("gemini")},
        max_attempts=1,
    )

    events = await harness.collect()

    assert harness.client.calls == [
        ("gemini", "gemini-model"),
        ("gemini", "gemini-model"),
    ]
    assert harness.delays == [5.0]
    statuses = [event for event in events if isinstance(event, StreamStatus)]
    assert len(statuses) == 1
    assert statuses[0].kind is StreamStatusKind.RATE_LIMITED
    assert statuses[0].wait_seconds == 5.0
    assert [event.text for event in events if isinstance(event, TextDelta)] == ["recovered"]
    assert harness.health.state(GEMINI).status is HealthStatus.HEALTHY


async def test_rate_limit_429_respects_the_queue_wait_and_retry_caps() -> None:
    harness = Harness(
        {
            "gemini": [[ProviderHTTPError("gemini", 429, "slow down", retry_after=120)]],
        },
        specs={"gemini": provider_spec("gemini")},
        max_attempts=1,
        max_queue_wait_seconds=30.0,
    )

    with pytest.raises(AllProvidersFailedError) as info:
        await harness.collect()

    assert "exceeds limit 30s" in str(info.value)
    assert harness.delays == []
    assert harness.client.calls == [("gemini", "gemini-model")]

    retry_harness = Harness(
        {
            "gemini": [
                [ProviderHTTPError("gemini", 429, "slow down", retry_after=1)],
                [ProviderHTTPError("gemini", 429, "still slow", retry_after=1)],
            ],
        },
        specs={"gemini": provider_spec("gemini")},
        max_attempts=1,
        max_rate_limit_retries=1,
    )
    with pytest.raises(AllProvidersFailedError) as retry_info:
        await retry_harness.collect()
    assert "rate limit retry budget exhausted" in str(retry_info.value)
    assert retry_harness.delays == [1.0]
    assert len(retry_harness.client.calls) == 2


async def test_rate_limit_retry_without_retry_after_waits_for_the_health_cooldown() -> None:
    harness = Harness(
        {
            "gemini": [
                [ProviderHTTPError("gemini", 429, "slow down")],
                [text("recovered")],
            ],
        },
        specs={"gemini": provider_spec("gemini")},
        max_attempts=1,
        max_queue_wait_seconds=120.0,
    )

    events = await harness.collect()

    assert harness.client.calls == [
        ("gemini", "gemini-model"),
        ("gemini", "gemini-model"),
    ]
    # without retry_after the health cooldown (60s) replaces the short backoff
    assert harness.delays == [pytest.approx(60.0)]
    statuses = [event for event in events if isinstance(event, StreamStatus)]
    assert len(statuses) == 1
    assert statuses[0].kind is StreamStatusKind.RATE_LIMITED
    assert statuses[0].wait_seconds == pytest.approx(60.0)
    assert [event.text for event in events if isinstance(event, TextDelta)] == ["recovered"]


async def test_content_policy_400_does_not_fall_back() -> None:
    harness = Harness(
        {"gemini": [[ProviderHTTPError("gemini", 400, "blocked by safety settings")]]},
        max_attempts=1,
    )

    with pytest.raises(ProviderHTTPError) as info:
        await harness.collect()

    assert info.value.status == 400
    assert harness.client.calls == [("gemini", "gemini-model")]


async def test_provider_specific_400_falls_back() -> None:
    harness = Harness(
        {
            "gemini": [[ProviderHTTPError("gemini", 400, "unknown field stream_options")]],
            "groq": [[text("Hello")]],
        },
        max_attempts=1,
    )

    await harness.collect()

    assert [provider for provider, _ in harness.client.calls] == ["gemini", "groq"]


async def test_failure_after_partial_text_does_not_fall_back() -> None:
    harness = Harness(
        {
            "gemini": [[text("partial"), ProviderStreamError("gemini", "dropped")]],
            "groq": [[text("full")]],
        },
        max_attempts=2,
    )

    received: list[StreamEvent] = []

    async def drain() -> None:
        async for event in harness.router.stream(REQUEST):
            received.append(event)

    with pytest.raises(ProviderStreamError):
        await drain()

    assert [event.text for event in received if isinstance(event, TextDelta)] == ["partial"]
    assert harness.client.calls == [("gemini", "gemini-model")]


async def test_all_providers_failing_lists_each_reason() -> None:
    harness = Harness(
        {
            "gemini": [[ProviderTimeoutError("gemini", "timed out")]],
            "groq": [[ProviderStreamError("groq", "dropped")]],
        },
        max_attempts=1,
    )

    with pytest.raises(AllProvidersFailedError) as info:
        await harness.collect()

    assert len(info.value.attempts) == 2
    assert any("gemini" in attempt for attempt in info.value.attempts)
    assert any("groq" in attempt for attempt in info.value.attempts)


async def test_exhausted_local_limit_skips_the_provider_when_wait_exceeds_budget() -> None:
    harness = Harness(
        {"gemini": [[text("never")]], "groq": [[text("ok")]]},
        specs={
            "gemini": provider_spec("gemini", rpm=1),
            "groq": provider_spec("groq"),
        },
        max_queue_wait_seconds=0.0,
    )
    assert await harness.limiter.bucket_for(GEMINI).try_reserve(0) is None

    events = await harness.collect()

    assert harness.client.calls == [("groq", "groq-model")]
    assert isinstance(events[0], StreamStarted)
    assert events[0].provider == GROQ


async def test_local_limit_waits_with_status_and_recovers_at_minute_boundary() -> None:
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    delays: list[float] = []

    def clock() -> datetime:
        return now

    async def advance(delay: float) -> None:
        nonlocal now
        delays.append(delay)
        now += timedelta(seconds=delay)

    spec = provider_spec("gemini", rpm=1)
    registry = registry_of({"gemini": spec})
    limiter = RateLimiter(registry.models, clock=clock, sleep=advance)
    assert await limiter.bucket_for(GEMINI).try_reserve(0) is None
    client = ScriptedClient({"gemini": [[text("quota back")]]})
    router = LlmRouter(
        client=client,
        registry=registry,
        limiter=limiter,
        health=HealthRegistry(clock=clock),
        config=RouterConfig(
            max_attempts=1,
            backoff_base_seconds=0.0,
            backoff_max_seconds=0.0,
            max_queue_wait_seconds=120.0,
        ),
        sleep=advance,
        rng=lambda: 0.0,
        clock=clock,
    )

    events = await _drain(router)

    statuses = [event for event in events if isinstance(event, StreamStatus)]
    assert len(statuses) == 1
    assert statuses[0].kind is StreamStatusKind.RATE_LIMITED
    assert statuses[0].wait_seconds == pytest.approx(60.0)
    assert delays == [pytest.approx(60.0)]
    assert client.calls == [("gemini", "gemini-model")]
    assert [event.text for event in events if isinstance(event, TextDelta)] == ["quota back"]
    assert limiter.bucket_for(GEMINI).snapshot().requests_this_minute == 1
    assert limiter.bucket_for(GEMINI).snapshot().requests_today == 2


async def test_two_concurrent_users_wait_for_quota_and_both_complete() -> None:
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)

    def clock() -> datetime:
        return now

    async def advance(delay: float) -> None:
        nonlocal now
        await asyncio.sleep(0)
        now += timedelta(seconds=delay)

    spec = provider_spec("gemini", rpm=1)
    registry = registry_of({"gemini": spec})
    limiter = RateLimiter(registry.models, clock=clock, sleep=advance)
    client = ScriptedClient({"gemini": [[text("first")], [text("second")]]})
    router = LlmRouter(
        client=client,
        registry=registry,
        limiter=limiter,
        health=HealthRegistry(clock=clock),
        config=RouterConfig(
            max_attempts=1,
            backoff_base_seconds=0.0,
            backoff_max_seconds=0.0,
            max_concurrent=4,
            max_queue_wait_seconds=120.0,
        ),
        sleep=advance,
        rng=lambda: 0.0,
        clock=clock,
    )

    async def collect() -> tuple[list[StreamEvent], list[str]]:
        events = await _drain(router)
        return events, [event.text for event in events if isinstance(event, TextDelta)]

    first, second = await asyncio.gather(collect(), collect())

    assert sorted(first[1] + second[1]) == ["first", "second"]
    all_events = first[0] + second[0]
    assert any(
        isinstance(event, StreamStatus) and event.kind is StreamStatusKind.RATE_LIMITED
        for event in all_events
    )
    assert len(client.calls) == 2
    assert now > datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


async def test_backoff_sleep_does_not_hold_the_concurrency_slot() -> None:
    sleeping = asyncio.Event()
    release_sleep = asyncio.Event()

    class Client:
        def __init__(self) -> None:
            self.gemini_calls = 0

        async def stream_chat(
            self, spec: ProviderSpec, model: str, request: ChatRequest
        ) -> AsyncGenerator[StreamEvent, None]:
            _ = model, request
            if spec.name == "gemini":
                self.gemini_calls += 1
                if self.gemini_calls == 1:
                    raise ProviderHTTPError("gemini", 500, "boom")
                await asyncio.sleep(0)
                yield text("recovered")
            else:
                yield text("other")

        async def probe(self, spec: ProviderSpec, model: str) -> None:
            return None

    client = Client()
    registry = registry_of(
        {
            "gemini": provider_spec("gemini"),
            "groq": provider_spec("groq"),
        }
    )

    async def sleep(delay: float) -> None:
        _ = delay
        sleeping.set()
        await release_sleep.wait()

    router = LlmRouter(
        client=client,
        registry=registry,
        limiter=RateLimiter(registry.models),
        health=HealthRegistry(),
        config=RouterConfig(
            max_attempts=2,
            backoff_base_seconds=1.0,
            backoff_max_seconds=1.0,
            max_concurrent=1,
        ),
        sleep=sleep,
        rng=lambda: 0.0,
    )

    async def collect(preferred: ProviderModel | None = None) -> list[str]:
        return await _drain_texts(router.stream(REQUEST, preferred))

    first = asyncio.create_task(collect(preferred=GEMINI))
    await asyncio.wait_for(sleeping.wait(), timeout=1.0)
    second = await asyncio.wait_for(collect(preferred=GROQ), timeout=1.0)
    assert second == ["other"]
    release_sleep.set()
    assert await asyncio.wait_for(first, timeout=1.0) == ["recovered"]


async def test_waiting_for_a_concurrency_slot_emits_a_status_event() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    client = GateClient(started, release)
    router = _blocking_router(client, max_concurrent=1)

    async def collect() -> list[str]:
        return await _drain_texts(router.stream(REQUEST))

    first = asyncio.create_task(collect())
    await asyncio.wait_for(started.wait(), timeout=1.0)

    stream = router.stream(REQUEST)
    status = await asyncio.wait_for(anext(stream), timeout=1.0)
    assert isinstance(status, StreamStatus)
    assert status.kind is StreamStatusKind.WAITING_CAPACITY

    release.set()
    assert await asyncio.wait_for(first, timeout=1.0) == ["first", " done"]
    rest = [event async for event in stream]
    assert [event.text for event in rest if isinstance(event, TextDelta)] == ["call2"]


async def test_cancelling_during_rate_limit_wait_does_not_charge_the_bucket() -> None:
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    entered = asyncio.Event()

    def clock() -> datetime:
        return now

    async def blocked_sleep(delay: float) -> None:
        _ = delay
        entered.set()
        await asyncio.Future()

    spec = provider_spec("gemini", rpm=1)
    registry = registry_of({"gemini": spec})
    limiter = RateLimiter(registry.models, clock=clock, sleep=blocked_sleep)
    assert await limiter.bucket_for(GEMINI).try_reserve(0) is None
    client = ScriptedClient({"gemini": [[text("never")]]})
    router = LlmRouter(
        client=client,
        registry=registry,
        limiter=limiter,
        health=HealthRegistry(clock=clock),
        config=RouterConfig(
            max_attempts=1,
            backoff_base_seconds=0.0,
            backoff_max_seconds=0.0,
            max_queue_wait_seconds=120.0,
        ),
        sleep=blocked_sleep,
        rng=lambda: 0.0,
        clock=clock,
    )

    async def collect() -> list[StreamEvent]:
        return [event async for event in router.stream(REQUEST)]

    task = asyncio.create_task(collect())
    await asyncio.wait_for(entered.wait(), timeout=1.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert client.calls == []
    assert limiter.bucket_for(GEMINI).snapshot().requests_this_minute == 1
    assert limiter.bucket_for(GEMINI).snapshot().requests_today == 1


async def test_cancelling_while_waiting_for_capacity_releases_the_rate_reservation() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    client = GateClient(started, release)
    registry = registry_of({"gemini": provider_spec("gemini")})
    limiter = RateLimiter(registry.models)
    router = LlmRouter(
        client=client,
        registry=registry,
        limiter=limiter,
        health=HealthRegistry(),
        config=RouterConfig(
            max_concurrent=1,
            first_token_timeout_seconds=1.0,
            stream_idle_timeout_seconds=1.0,
        ),
        sleep=_noop_sleep,
        rng=lambda: 0.0,
    )
    bucket = limiter.bucket_for(GEMINI)

    async def collect() -> list[str]:
        return await _drain_texts(router.stream(REQUEST))

    first = asyncio.create_task(collect())
    await asyncio.wait_for(started.wait(), timeout=1.0)

    second_stream = router.stream(REQUEST)
    status = await asyncio.wait_for(anext(second_stream), timeout=1.0)
    assert isinstance(status, StreamStatus)
    assert status.kind is StreamStatusKind.WAITING_CAPACITY

    # the second stream reserved rate quota, then waits for the capacity slot
    assert bucket.snapshot().requests_this_minute == 2

    second_task = asyncio.create_task(_drain_texts(second_stream))
    second_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second_task
    await second_stream.aclose()

    # the cancelled attempt never started a provider call, so its reservation
    # (request count + token estimate) must be released
    snapshot = bucket.snapshot()
    expected_tokens = sum(estimate_tokens(message.content) for message in REQUEST.messages) + (
        REQUEST.max_tokens or 0
    )
    assert snapshot.requests_this_minute == 1
    assert snapshot.requests_today == 1
    assert snapshot.tokens_this_minute == expected_tokens

    release.set()
    assert await asyncio.wait_for(first, timeout=1.0) == ["first", " done"]


async def test_transient_5xx_is_retried_on_the_same_provider() -> None:
    harness = Harness(
        {
            "gemini": [
                [ProviderHTTPError("gemini", 500, "boom")],
                [text("recovered")],
            ],
        },
        max_attempts=2,
    )

    events = await harness.collect()

    assert harness.client.calls == [
        ("gemini", "gemini-model"),
        ("gemini", "gemini-model"),
    ]
    assert [event.text for event in events if isinstance(event, TextDelta)] == ["recovered"]
    assert harness.delays == [0.0]


async def test_request_too_large_for_a_context_is_skipped() -> None:
    harness = Harness(
        {"gemini": [[text("never")]], "groq": [[text("ok")]]},
        specs={
            "gemini": provider_spec("gemini", context_tokens=1),
            "groq": provider_spec("groq"),
        },
    )

    events = await harness.collect()

    assert harness.client.calls == [("groq", "groq-model")]
    assert isinstance(events[0], StreamStarted)
    assert events[0].provider == GROQ


async def test_usage_is_recorded_against_the_bucket() -> None:
    harness = Harness(
        {
            "gemini": [
                [
                    text("ok"),
                    UsageReport(
                        TokenUsage(
                            prompt_tokens=10,
                            completion_tokens=20,
                            total_tokens=30,
                        )
                    ),
                ]
            ],
        }
    )

    await harness.collect()

    assert harness.limiter.bucket_for(GEMINI).snapshot().tokens_this_minute >= 30


async def test_unknown_pinned_model_falls_back_to_auto_and_reports_it() -> None:
    harness = Harness({"gemini": [[text("ok")]]})
    missing = ProviderModel("gemini", "not-configured")

    events = await harness.collect(preferred=missing)

    assert harness.client.calls == [("gemini", "gemini-model")]
    assert isinstance(events[0], StreamStarted)
    assert events[0].fallback_from == missing


async def test_daily_request_budget_blocks_after_n_calls_per_day() -> None:
    from datetime import UTC, datetime

    from destinies.llm.errors import DailyBudgetExceededError

    harness = Harness({"gemini": [[text("ok")]], "groq": [[text("ok")]]})
    today = [datetime(2026, 12, 11, 9, tzinfo=UTC)]
    router = LlmRouter(
        client=harness.client,
        registry=harness.registry,
        limiter=harness.limiter,
        health=harness.health,
        config=RouterConfig(max_attempts=1, backoff_base_seconds=0.0, backoff_max_seconds=0.0),
        sleep=_noop_sleep,
        rng=lambda: 0.0,
        daily_budget=1,
        clock=lambda: today[0],
    )

    async def collect() -> list[StreamEvent]:
        return [event async for event in router.stream(REQUEST)]

    await collect()
    with pytest.raises(DailyBudgetExceededError):
        await collect()

    today[0] = datetime(2026, 12, 12, 9, tzinfo=UTC)  # next UTC day resets
    await collect()


async def test_daily_request_budget_zero_means_unlimited() -> None:
    harness = Harness({"gemini": [[text("ok")]], "groq": [[text("ok")]]})
    router = LlmRouter(
        client=harness.client,
        registry=harness.registry,
        limiter=harness.limiter,
        health=harness.health,
        sleep=_noop_sleep,
        rng=lambda: 0.0,
        daily_budget=0,
    )
    for _ in range(5):
        _events = [event async for event in router.stream(REQUEST)]


async def test_content_refusal_is_not_retried_or_fallen_back() -> None:
    from destinies.llm.errors import ProviderRefusalError

    harness = Harness(
        {
            "gemini": [[ProviderRefusalError("gemini", "can't help with that")]],
            "groq": [[text("ok")]],
        }
    )
    with pytest.raises(ProviderRefusalError, match="can't help"):
        await harness.collect()

    assert harness.client.calls == [("gemini", "gemini-model")]  # no retry, no fallback


def _blocking_router(client: BlockingClient | GateClient, *, max_concurrent: int = 4) -> LlmRouter:
    registry = registry_of(
        {
            "gemini": provider_spec("gemini"),
            "groq": provider_spec("groq"),
        }
    )
    return LlmRouter(
        client=client,
        registry=registry,
        limiter=RateLimiter(registry.models),
        health=HealthRegistry(),
        config=RouterConfig(
            max_attempts=1,
            backoff_base_seconds=0.0,
            backoff_max_seconds=0.0,
            max_concurrent=max_concurrent,
            first_token_timeout_seconds=0.02,
            stream_idle_timeout_seconds=0.02,
        ),
        sleep=_noop_sleep,
        rng=lambda: 0.0,
    )


async def test_silent_provider_times_out_at_first_token_and_falls_back() -> None:
    client = BlockingClient({"gemini": "silent"})
    router = _blocking_router(client)

    events = await asyncio.wait_for(_drain(router), timeout=1.0)

    assert client.calls == [("gemini", "gemini-model"), ("groq", "groq-model")]
    assert ("gemini", "gemini-model") in client.closed
    started = next(event for event in events if isinstance(event, StreamStarted))
    assert started.provider == GROQ
    texts = [event.text for event in events if isinstance(event, TextDelta)]
    assert texts == ["ok"]


async def test_stream_idle_timeout_after_text_does_not_fall_back() -> None:
    client = BlockingClient({"gemini": "stall"})
    router = _blocking_router(client)
    received: list[StreamEvent] = []

    async def drain() -> None:
        async for event in router.stream(REQUEST):
            received.append(event)

    with pytest.raises(ProviderTimeoutError, match="stalled"):
        await asyncio.wait_for(drain(), timeout=1.0)

    assert client.calls == [("gemini", "gemini-model")]
    assert [event.text for event in received if isinstance(event, TextDelta)] == ["partial"]


async def test_cancelling_a_queued_turn_releases_the_semaphore_for_the_next_turn() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    client = GateClient(started, release)
    router = _blocking_router(client, max_concurrent=1)

    async def collect() -> list[str]:
        return await _drain_texts(router.stream(REQUEST))

    first = asyncio.create_task(collect())
    await asyncio.wait_for(started.wait(), timeout=1.0)
    second = asyncio.create_task(collect())
    await asyncio.sleep(0)
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second

    release.set()
    assert await asyncio.wait_for(first, timeout=1.0) == ["first", " done"]
    assert await asyncio.wait_for(collect(), timeout=1.0) == ["call2"]
    assert client.calls == 2


async def test_cancelling_mid_stream_releases_the_semaphore_for_the_next_turn() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    client = GateClient(started, release)
    router = _blocking_router(client, max_concurrent=1)

    async def collect() -> list[str]:
        return await _drain_texts(router.stream(REQUEST))

    first = asyncio.create_task(collect())
    await asyncio.wait_for(started.wait(), timeout=1.0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    assert await asyncio.wait_for(collect(), timeout=1.0) == ["call2"]
    assert client.calls == 2
    assert client.closed == 2


async def test_unreachable_provider_is_skipped_then_recovers_after_refresh(
    caplog: pytest.LogCaptureFixture,
) -> None:
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)

    def clock() -> datetime:
        return now

    registry = registry_of(
        {
            "gemini": provider_spec("gemini"),
            "groq": provider_spec("groq"),
        }
    )
    client = ScriptedClient(
        {
            "gemini": [[text("gemini back")]],
            "groq": [[text("ok")]],
        }
    )
    health = HealthRegistry(clock=clock, ttl_seconds=10, unreachable_cooldown_seconds=20)
    health.record_error(GEMINI, ProviderTimeoutError("gemini", "timed out"))
    router = LlmRouter(
        client=client,
        registry=registry,
        limiter=RateLimiter(registry.models, clock=clock),
        health=health,
        config=RouterConfig(
            max_attempts=1,
            backoff_base_seconds=0.0,
            backoff_max_seconds=0.0,
        ),
        sleep=_noop_sleep,
        rng=lambda: 0.0,
        clock=clock,
    )

    await _drain(router)
    assert client.calls == [("groq", "groq-model")]
    assert health.state(GEMINI).status is HealthStatus.UNREACHABLE

    now += timedelta(seconds=19)
    await _drain(router)
    assert client.calls == [("groq", "groq-model"), ("groq", "groq-model")]

    now += timedelta(seconds=2)
    await health.refresh(client, registry.models)
    with caplog.at_level(logging.INFO, logger="destinies.llm.router"):
        events = await _drain(router)

    assert client.calls[-1] == ("gemini", "gemini-model")
    assert health.state(GEMINI).status is HealthStatus.HEALTHY
    assert [event.text for event in events if isinstance(event, TextDelta)] == ["gemini back"]
    attempt = next(
        record
        for record in reversed(caplog.records)
        if getattr(record, "event", None) == "llm_attempt"
    )
    assert getattr(attempt, "provider", None) == "gemini"
    assert getattr(attempt, "model", None) == "gemini-model"
    assert getattr(attempt, "attempt", None) == 1
    assert getattr(attempt, "outcome", None) == "ok"
    assert getattr(attempt, "queue_wait_ms", -1) >= 0
    assert getattr(attempt, "ttft_ms", None) is not None
    assert getattr(attempt, "duration_ms", -1) >= 0
    assert getattr(attempt, "status", "missing") is None
    assert getattr(attempt, "error_kind", "missing") is None


async def test_llm_attempt_logs_error_fields_without_provider_secret(
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "sk-test-secret-value-12345"
    harness = Harness(
        {
            "gemini": [
                [ProviderHTTPError("gemini", 500, f"upstream failed api_key={secret}")],
                [text("ok")],
            ],
        },
        max_attempts=2,
    )

    with caplog.at_level(logging.INFO, logger="destinies.llm.router"):
        await harness.collect()

    attempts = [
        record for record in caplog.records if getattr(record, "event", None) == "llm_attempt"
    ]
    assert len(attempts) == 2
    failed, recovered = attempts
    assert getattr(failed, "attempt", None) == 1
    assert getattr(failed, "outcome", None) == "http_error"
    assert getattr(failed, "status", None) == 500
    assert getattr(failed, "error_kind", None) == "ProviderHTTPError"
    assert getattr(failed, "ttft_ms", "missing") is None
    assert getattr(failed, "duration_ms", -1) >= 0
    assert getattr(failed, "queue_wait_ms", -1) >= 0
    assert getattr(recovered, "attempt", None) == 2
    assert getattr(recovered, "outcome", None) == "ok"
    assert getattr(recovered, "ttft_ms", None) is not None
    assert getattr(recovered, "status", "missing") is None
    assert getattr(recovered, "error_kind", "missing") is None
    for record in caplog.records:
        assert secret not in record.getMessage()
        for value in record.__dict__.values():
            assert secret not in str(value)


async def test_attempt_logs_separate_queue_wait_from_provider_wait(
    caplog: pytest.LogCaptureFixture,
) -> None:
    now = [0.0]

    def monotonic() -> float:
        return now[0]

    async def sleep(delay: float) -> None:
        now[0] += delay

    class TimedClient:
        def __init__(self) -> None:
            self.calls = 0

        async def stream_chat(
            self, spec: ProviderSpec, model: str, request: ChatRequest
        ) -> AsyncGenerator[StreamEvent, None]:
            _ = spec, model, request
            self.calls += 1
            if self.calls == 1:
                raise ProviderHTTPError("gemini", 429, "slow down", retry_after=2)
            now[0] += 0.5
            yield text("ok")

        async def probe(self, spec: ProviderSpec, model: str) -> None:
            return None

    registry = registry_of({"gemini": provider_spec("gemini")})
    router = LlmRouter(
        client=TimedClient(),
        registry=registry,
        limiter=RateLimiter(registry.models),
        health=HealthRegistry(),
        config=RouterConfig(
            max_attempts=1,
            backoff_base_seconds=0.0,
            backoff_max_seconds=0.0,
            max_rate_limit_retries=2,
            max_queue_wait_seconds=30.0,
        ),
        sleep=sleep,
        rng=lambda: 0.0,
        monotonic=monotonic,
    )

    with caplog.at_level(logging.INFO, logger="destinies.llm.router"):
        await _drain(router)

    attempts = [
        record for record in caplog.records if getattr(record, "event", None) == "llm_attempt"
    ]
    assert [getattr(record, "attempt", None) for record in attempts] == [1, 2]
    assert getattr(attempts[0], "outcome", None) == "http_error"
    assert getattr(attempts[0], "queue_wait_ms", None) == 0
    assert getattr(attempts[0], "status", None) == 429
    assert getattr(attempts[1], "outcome", None) == "ok"
    assert getattr(attempts[1], "queue_wait_ms", None) == 2_000
    assert getattr(attempts[1], "ttft_ms", None) == 500
    assert getattr(attempts[1], "duration_ms", None) == 500
