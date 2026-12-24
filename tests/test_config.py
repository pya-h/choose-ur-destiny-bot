from pathlib import Path

import pytest
from pydantic import ValidationError

from destinies.config import (
    ConfigurationError,
    ProviderName,
    Settings,
    build_model_registry,
)
from destinies.story.models import ProviderModel
from tests.support import settings_with


def test_defaults() -> None:
    settings = settings_with()

    assert settings.llm_primary is ProviderName.GEMINI
    assert settings.llm_providers[0] is ProviderName.GEMINI
    assert settings.database_path.name == "destinies.db"
    assert settings.max_output_tokens == 600
    assert settings.ollama_models == []
    assert settings.health_unreachable_cooldown_seconds == 20.0


def test_unreachable_cooldown_must_be_positive() -> None:
    with pytest.raises(ValidationError):
        settings_with(health_unreachable_cooldown_seconds=0)


def test_stream_maximum_interval_must_not_precede_minimum() -> None:
    with pytest.raises(ValidationError, match="STREAM_MAX_INTERVAL_SECONDS"):
        settings_with(stream_min_interval_seconds=2.0, stream_max_interval_seconds=1.0)


def test_env_csv_parsing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LLM_PROVIDERS", " groq , gemini ,, ")
    monkeypatch.setenv("GROQ_MODELS", "openai/gpt-oss-120b, llama-4")
    monkeypatch.setenv("GEMINI_API_KEY", "placeholder-key")

    settings = Settings()

    assert settings.llm_providers == [ProviderName.GROQ, ProviderName.GEMINI]
    assert settings.groq_models == ["openai/gpt-oss-120b", "llama-4"]


def test_blank_secrets_become_none(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "   ")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "")

    settings = Settings()

    assert settings.gemini_api_key is None
    assert settings.cloudflare_account_id is None


def test_registry_requires_a_configured_provider() -> None:
    with pytest.raises(ConfigurationError, match="no usable LLM provider"):
        build_model_registry(settings_with())


def test_registry_builds_provider_model_pairs() -> None:
    registry = build_model_registry(
        settings_with(
            gemini_api_key="key",
            gemini_models=["flash", "gemma"],
            openrouter_api_key="key",
            openrouter_models=["gemma:free"],
        )
    )

    assert registry.refs() == (
        ProviderModel("gemini", "flash"),
        ProviderModel("gemini", "gemma"),
        ProviderModel("openrouter", "gemma:free"),
    )
    spec = registry.get(ProviderModel("gemini", "flash"))
    assert spec is not None
    assert spec.spec.base_url.startswith("https://generativelanguage")


def test_primary_provider_comes_first() -> None:
    registry = build_model_registry(
        settings_with(
            llm_providers=["groq", "gemini"],
            llm_primary="gemini",
            gemini_api_key="key",
            groq_api_key="key",
        )
    )

    assert registry.refs()[0].provider == "gemini"
    assert {ref.provider for ref in registry.refs()} == {"gemini", "groq"}


def test_disabled_provider_is_skipped() -> None:
    registry = build_model_registry(
        settings_with(
            gemini_api_key="key",
            groq_api_key="key",
            llm_disabled=["groq"],
        )
    )

    assert all(ref.provider != "groq" for ref in registry.refs())


def test_provider_without_key_is_not_registered() -> None:
    registry = build_model_registry(settings_with(gemini_api_key="key"))

    assert {ref.provider for ref in registry.refs()} == {"gemini"}


def test_cloudflare_needs_account_id_and_token() -> None:
    with pytest.raises(ConfigurationError):
        build_model_registry(settings_with(cloudflare_api_token="token"))

    registry = build_model_registry(
        settings_with(cloudflare_api_token="token", cloudflare_account_id="abc123")
    )
    spec = registry.get(ProviderModel("cloudflare", "@cf/openai/gpt-oss-120b"))
    assert spec is not None
    assert "/accounts/abc123/" in spec.spec.base_url


def test_ollama_needs_no_key() -> None:
    registry = build_model_registry(settings_with(ollama_models=["qwen3.5:9b"]))

    ref = registry.refs()[0]
    assert ref == ProviderModel("ollama", "qwen3.5:9b")
    assert registry.get(ref) is not None


def test_secrets_are_not_exposed_in_repr() -> None:
    settings = settings_with(gemini_api_key="super-secret-value")

    assert "super-secret-value" not in repr(settings)
    # compare to a bool so a failure can never echo a secret into the test output
    only_the_configured_secret = settings.secret_values() == ("super-secret-value",)
    assert only_the_configured_secret


def test_tests_never_read_the_host_env() -> None:
    assert not Path(".env").exists()
    assert Settings().telegram_bot_token is None
    assert Settings().secret_values() == ()


def test_settings_with_ignores_a_local_env_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "TELEGRAM_BOT_TOKEN=leaked-token\nGEMINI_API_KEY=leaked-key\n", encoding="utf-8"
    )

    settings = settings_with()

    assert settings.telegram_bot_token is None
    assert settings.gemini_api_key is None
    assert settings.secret_values() == ()


def test_extra_body_json_is_parsed_per_provider() -> None:
    settings = settings_with(
        llm_extra_body_json='{"groq":{"top_p":0.9},"gemini":{"temperature":0.2}}'
    )

    assert settings.extra_body_for(ProviderName.GROQ) == {"top_p": 0.9}
    assert settings.extra_body_for(ProviderName.GEMINI) == {"temperature": 0.2}
    assert settings.extra_body_for(ProviderName.OLLAMA) == {}


def test_extra_body_json_must_be_an_object() -> None:
    settings = settings_with(llm_extra_body_json="[1,2,3]")

    with pytest.raises(ConfigurationError, match="must be a JSON object"):
        settings.extra_body_for(ProviderName.GROQ)


def test_extra_body_json_must_be_valid_json() -> None:
    settings = settings_with(llm_extra_body_json="{nope")

    with pytest.raises(ConfigurationError, match="not valid JSON"):
        settings.extra_body_for(ProviderName.GROQ)


def test_registry_forwards_extra_body() -> None:
    settings = settings_with(
        gemini_api_key="x" * 16,
        llm_extra_body_json='{"gemini":{"top_p":0.9}}',
    )

    registry = build_model_registry(settings)
    gemini = next(item for item in registry.models if item.ref.provider == "gemini")

    assert gemini.spec.extra_body == {"top_p": 0.9}


def test_limits_json_overrides_provider_defaults() -> None:
    settings = settings_with(
        gemini_api_key="x" * 16,
        llm_limits_json='{"gemini":{"rpm":60,"context_tokens":262144}}',
    )

    registry = build_model_registry(settings)
    gemini = next(item for item in registry.models if item.ref.provider == "gemini")

    assert gemini.spec.rpm == 60
    assert gemini.spec.context_tokens == 262_144
    assert gemini.spec.rpd > 0  # untouched fields keep provider defaults


def test_limits_json_rejects_unknown_keys() -> None:
    settings = settings_with(llm_limits_json='{"groq":{"burst":1}}')

    with pytest.raises(ConfigurationError, match="unknown limit"):
        settings.limits_for(ProviderName.GROQ)


def test_reasoning_models_get_a_reserve_and_groq_gets_low_effort() -> None:
    registry = build_model_registry(
        settings_with(
            groq_api_key="key",
            groq_models=["openai/gpt-oss-120b", "qwen/qwen3.8-27b"],
            llm_extra_body_json='{"groq":{"top_p":0.9}}',
        )
    )

    reasoning = registry.get(ProviderModel("groq", "openai/gpt-oss-120b"))
    plain = registry.get(ProviderModel("groq", "qwen/qwen3.8-27b"))
    assert reasoning is not None
    assert plain is not None
    assert reasoning.spec.reasoning_reserve_tokens > 0
    assert reasoning.spec.extra_body == {"reasoning_effort": "low", "top_p": 0.9}
    assert plain.spec.reasoning_reserve_tokens == 0
    assert plain.spec.extra_body == {"top_p": 0.9}


def test_owner_extra_body_overrides_the_reasoning_default() -> None:
    registry = build_model_registry(
        settings_with(
            groq_api_key="key",
            groq_models=["openai/gpt-oss-120b"],
            llm_extra_body_json='{"groq":{"reasoning_effort":"medium"}}',
        )
    )

    spec = registry.get(ProviderModel("groq", "openai/gpt-oss-120b"))
    assert spec is not None
    assert spec.spec.extra_body == {"reasoning_effort": "medium"}
