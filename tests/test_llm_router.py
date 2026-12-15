import logging
from collections.abc import AsyncGenerator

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
from destinies.llm.types import (
    ChatMessage,
    ChatRequest,
    StreamEvent,
    StreamStarted,
    TextDelta,
    TokenUsage,
    UsageReport,
)
from destinies.story.models import ProviderModel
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


class Harness:
    def __init__(
        self,
        script: dict[str, list[list[Step]]],
        *,
        max_attempts: int = 2,
        specs: dict[str, ProviderSpec] | None = None,
    ) -> None:
        self.client = ScriptedClient(script)
        self.registry = registry_of(
            specs
            or {
                "gemini": provider_spec("gemini"),
                "groq": provider_spec("groq"),
            }
        )
        self.limiter = RateLimiter(self.registry.models)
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
            ),
            sleep=self._sleep,
            rng=lambda: 0.0,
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

    assert isinstance(events[0], StreamStarted)
    assert events[0].provider == GROQ
    assert events[0].fallback_from is None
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


async def test_rate_limit_moves_on_without_retrying(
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


async def test_exhausted_local_limit_skips_the_provider() -> None:
    harness = Harness(
        {"gemini": [[text("never")]], "groq": [[text("ok")]]},
        specs={
            "gemini": provider_spec("gemini", rpm=1),
            "groq": provider_spec("groq"),
        },
    )
    harness.limiter.bucket_for(GEMINI).record_request(0)

    events = await harness.collect()

    assert harness.client.calls == [("groq", "groq-model")]
    assert isinstance(events[0], StreamStarted)
    assert events[0].provider == GROQ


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
