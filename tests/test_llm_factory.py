from datetime import timedelta

import pytest

from destinies.config import build_model_registry
from destinies.llm.errors import ProviderTimeoutError
from destinies.llm.factory import build_stack, engine_config, router_config
from destinies.llm.health import HealthStatus
from tests.support import settings_with


def test_router_config_comes_from_settings() -> None:
    settings = settings_with(
        llm_max_attempts=2,
        llm_backoff_base_seconds=0.25,
        llm_backoff_max_seconds=4.0,
        max_concurrent_generations=7,
    )

    config = router_config(settings)

    assert config.max_attempts == 2
    assert config.backoff_base_seconds == 0.25
    assert config.backoff_max_seconds == 4.0
    assert config.max_concurrent == 7


async def test_health_registry_uses_the_unreachable_cooldown_setting() -> None:
    stack = build_stack(
        settings_with(
            gemini_api_key="x" * 16,
            health_unreachable_cooldown_seconds=15,
        )
    )
    try:
        ref = stack.registry.models[0].ref
        state = stack.health.record_error(ref, ProviderTimeoutError("gemini", "timed out"))
        assert state.status is HealthStatus.UNREACHABLE
        assert state.checked_at is not None
        assert state.retry_at is not None
        assert state.retry_at - state.checked_at == timedelta(seconds=15)
    finally:
        await stack.client.aclose()


def test_engine_config_comes_from_settings_and_registry() -> None:
    settings = settings_with(
        gemini_api_key="x" * 16,
        context_turns=5,
        max_output_tokens=900,
    )
    registry = build_model_registry(settings)

    config = engine_config(settings, registry)

    assert config.context_turns == 5
    assert config.base_output_tokens == 900
    assert config.context_tokens == min(item.spec.context_tokens for item in registry.models)


def test_no_key_configured_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    from destinies.config import ConfigurationError, ProviderName, Settings, build_model_registry

    monkeypatch.delenv("OLLAMA_MODELS", raising=False)
    settings = Settings(
        llm_providers=[ProviderName.GEMINI],
        llm_disabled=[],
        gemini_api_key=None,
        gemini_models=["gemini-3.5-flash-lite"],
        ollama_models=[],
    )
    with pytest.raises(ConfigurationError):
        build_model_registry(settings)
