"""Typed environment settings and the provider/model registry."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Self, cast

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from destinies.logging_setup import LogFormat, LogLevel
from destinies.story.models import ProviderModel


class ProviderName(StrEnum):
    GEMINI = "gemini"
    GROQ = "groq"
    OPENROUTER = "openrouter"
    CLOUDFLARE = "cloudflare"
    OLLAMA = "ollama"


class ConfigurationError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class ProviderDefaults:
    base_url: str
    context_tokens: int
    rpm: int
    rpd: int
    tpm: int
    supports_models_endpoint: bool = True
    model_list_url: str | None = None


# limits checked 2026-12-10; 0 means "no known limit"
_PROVIDER_DEFAULTS: Mapping[ProviderName, ProviderDefaults] = {
    ProviderName.GEMINI: ProviderDefaults(
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        context_tokens=1_048_576,
        rpm=15,
        rpd=500,
        tpm=250_000,
    ),
    ProviderName.GROQ: ProviderDefaults(
        base_url="https://api.groq.com/openai/v1",
        context_tokens=131_072,
        rpm=10,
        rpd=100,
        tpm=8_000,
    ),
    ProviderName.OPENROUTER: ProviderDefaults(
        base_url="https://openrouter.ai/api/v1",
        context_tokens=131_072,
        rpm=20,
        rpd=50,
        tpm=0,
    ),
    ProviderName.CLOUDFLARE: ProviderDefaults(
        base_url="https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1",
        context_tokens=128_000,
        rpm=30,
        rpd=0,
        tpm=0,
        supports_models_endpoint=False,
        model_list_url=(
            "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/models/search"
            "?task=Text%20Generation&per_page=100"
        ),
    ),
    ProviderName.OLLAMA: ProviderDefaults(
        base_url="http://127.0.0.1:11434/v1",
        context_tokens=32_768,
        rpm=0,
        rpd=0,
        tpm=0,
    ),
}

_API_KEY_ENV: Mapping[ProviderName, str | None] = {
    ProviderName.GEMINI: "GEMINI_API_KEY",
    ProviderName.GROQ: "GROQ_API_KEY",
    ProviderName.OPENROUTER: "OPENROUTER_API_KEY",
    ProviderName.CLOUDFLARE: "CLOUDFLARE_API_TOKEN",
    ProviderName.OLLAMA: None,
}


@dataclass(frozen=True, slots=True)
class ProviderSpec:
    name: str
    base_url: str
    api_key: SecretStr | None
    api_key_env: str | None
    context_tokens: int
    rpm: int
    rpd: int
    tpm: int
    supports_models_endpoint: bool = True
    include_usage: bool = True
    extra_body: Mapping[str, object] = field(default_factory=dict[str, object])
    model_list_url: str | None = None
    reasoning_reserve_tokens: int = 0


# hidden reasoning is billed against max_tokens, so these models need room before the prose
_REASONING_RESERVE_TOKENS = 1_024
_REASONING_MODELS: Mapping[ProviderName, frozenset[str]] = {
    ProviderName.GROQ: frozenset({"openai/gpt-oss-20b", "openai/gpt-oss-120b"}),
    ProviderName.OPENROUTER: frozenset(
        {
            "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
            "nvidia/nemotron-3-ultra-550b-a55b:free",
        }
    ),
    ProviderName.CLOUDFLARE: frozenset(
        {
            "@cf/openai/gpt-oss-120b",
            "@cf/openai/gpt-oss-20b",
            "@cf/deepseek-ai/deepseek-r1-distill-qwen-32b",
            "@cf/qwen/qwq-32b",
        }
    ),
}
# groq documents reasoning_effort for gpt-oss; its other models reject the field
_LOW_EFFORT_MODELS: Mapping[ProviderName, frozenset[str]] = {
    ProviderName.GROQ: frozenset({"openai/gpt-oss-20b", "openai/gpt-oss-120b"}),
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        str_strip_whitespace=True,
    )

    telegram_bot_token: SecretStr | None = None
    telegram_bot_username: str | None = None

    llm_providers: Annotated[list[ProviderName], NoDecode] = Field(
        default_factory=lambda: list(ProviderName)
    )
    llm_primary: ProviderName = ProviderName.GEMINI
    llm_disabled: Annotated[list[ProviderName], NoDecode] = Field(
        default_factory=list[ProviderName]
    )

    gemini_api_key: SecretStr | None = None
    gemini_models: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["gemini-3.5-flash-lite", "gemma-4-31b-it"]
    )
    groq_api_key: SecretStr | None = None
    groq_models: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["openai/gpt-oss-120b"]
    )
    openrouter_api_key: SecretStr | None = None
    openrouter_models: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["google/gemma-4-31b-it:free"]
    )
    cloudflare_account_id: str | None = None
    cloudflare_api_token: SecretStr | None = None
    cloudflare_models: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["@cf/openai/gpt-oss-120b"]
    )
    ollama_base_url: str = "http://127.0.0.1:11434/v1"
    ollama_models: Annotated[list[str], NoDecode] = Field(default_factory=list)

    database_path: Path = Path("data/destinies.db")

    log_level: LogLevel = LogLevel.INFO
    log_format: LogFormat = LogFormat.CONSOLE

    max_concurrent_generations: int = Field(default=4, ge=1)
    per_user_cooldown_seconds: float = Field(default=2.0, ge=0)
    turn_timeout_seconds: float = Field(default=60.0, ge=1)
    context_turns: int = Field(default=8, ge=1)
    max_output_tokens: int = Field(default=600, ge=1)
    daily_request_budget: int = Field(default=0, ge=0)

    stream_sentences: int = Field(default=2, ge=1)
    stream_min_interval_seconds: float = Field(default=1.0, gt=0)
    stream_max_interval_seconds: float = Field(default=3.0, gt=0)
    drop_pending_updates: bool = False

    # per-provider extra request fields, keyed by provider name: {"groq":{"top_p":0.9}}
    llm_extra_body_json: str = ""
    # per-provider numeric limits keyed by provider name:
    # {"groq":{"rpm":10,"rpd":100,"tpm":8000,"context_tokens":131072}}
    llm_limits_json: str = ""

    llm_max_attempts: int = Field(default=3, ge=1)
    llm_rate_limit_retries: int = Field(default=2, ge=0)
    llm_max_queue_wait_seconds: float = Field(default=30.0, ge=0)
    llm_backoff_base_seconds: float = Field(default=0.5, ge=0)
    llm_backoff_max_seconds: float = Field(default=8.0, ge=0)
    llm_total_timeout_seconds: float = Field(default=180.0, gt=0)
    llm_first_token_timeout_seconds: float = Field(default=20.0, gt=0)
    llm_stream_idle_timeout_seconds: float = Field(default=20.0, gt=0)
    llm_connect_timeout_seconds: float = Field(default=10.0, gt=0)
    llm_read_timeout_seconds: float = Field(default=120.0, gt=0)
    health_cache_seconds: float = Field(default=600.0, ge=0)
    health_unreachable_cooldown_seconds: float = Field(default=20.0, ge=1)
    health_probe_timeout_seconds: float = Field(default=10.0, gt=0)

    @model_validator(mode="after")
    def validate_stream_timing(self) -> Self:
        if self.stream_max_interval_seconds < self.stream_min_interval_seconds:
            raise ValueError(
                "STREAM_MAX_INTERVAL_SECONDS must be at least STREAM_MIN_INTERVAL_SECONDS"
            )
        return self

    @field_validator(
        "llm_providers",
        "llm_disabled",
        "gemini_models",
        "groq_models",
        "openrouter_models",
        "cloudflare_models",
        "ollama_models",
        mode="before",
    )
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value

    @field_validator(
        "telegram_bot_token",
        "gemini_api_key",
        "groq_api_key",
        "openrouter_api_key",
        "cloudflare_api_token",
        mode="before",
    )
    @classmethod
    def _blank_secret_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("cloudflare_account_id", "telegram_bot_username", mode="before")
    @classmethod
    def _blank_text_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    def api_key_for(self, provider: ProviderName) -> SecretStr | None:
        match provider:
            case ProviderName.GEMINI:
                return self.gemini_api_key
            case ProviderName.GROQ:
                return self.groq_api_key
            case ProviderName.OPENROUTER:
                return self.openrouter_api_key
            case ProviderName.CLOUDFLARE:
                return self.cloudflare_api_token
            case ProviderName.OLLAMA:
                return None

    def extra_body_for(self, provider: ProviderName) -> Mapping[str, object]:
        raw = self.llm_extra_body_json.strip()
        if not raw:
            return {}
        try:
            document: object = json.loads(raw)
        except ValueError as exc:
            raise ConfigurationError(f"LLM_EXTRA_BODY_JSON is not valid JSON: {exc}") from exc
        if not isinstance(document, dict):
            raise ConfigurationError("LLM_EXTRA_BODY_JSON must be a JSON object")
        provider_body = cast("dict[str, object]", document).get(provider.value, {})
        if not isinstance(provider_body, dict):
            raise ConfigurationError(
                f"LLM_EXTRA_BODY_JSON[{provider.value!r}] must be a JSON object"
            )
        return cast("dict[str, object]", provider_body)

    def limits_for(self, provider: ProviderName) -> Mapping[str, int]:
        raw = self.llm_limits_json.strip()
        if not raw:
            return {}
        try:
            document: object = json.loads(raw)
        except ValueError as exc:
            raise ConfigurationError(f"LLM_LIMITS_JSON is not valid JSON: {exc}") from exc
        if not isinstance(document, dict):
            raise ConfigurationError("LLM_LIMITS_JSON must be a JSON object")
        provider_limits = cast("dict[str, object]", document).get(provider.value, {})
        if not isinstance(provider_limits, dict):
            raise ConfigurationError(f"LLM_LIMITS_JSON[{provider.value!r}] must be an object")
        allowed = {"rpm", "rpd", "tpm", "context_tokens"}
        result: dict[str, int] = {}
        for key, value in cast("dict[str, object]", provider_limits).items():
            if key not in allowed:
                raise ConfigurationError(f"unknown limit {key!r} for provider {provider.value}")
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ConfigurationError(f"limit {key!r} for {provider.value} must be >= 0")
            result[key] = value
        return result

    def models_for(self, provider: ProviderName) -> tuple[str, ...]:
        match provider:
            case ProviderName.GEMINI:
                return tuple(self.gemini_models)
            case ProviderName.GROQ:
                return tuple(self.groq_models)
            case ProviderName.OPENROUTER:
                return tuple(self.openrouter_models)
            case ProviderName.CLOUDFLARE:
                return tuple(self.cloudflare_models)
            case ProviderName.OLLAMA:
                return tuple(self.ollama_models)

    def base_url_for(self, provider: ProviderName) -> str | None:
        defaults = _PROVIDER_DEFAULTS[provider]
        match provider:
            case ProviderName.CLOUDFLARE:
                if self.cloudflare_account_id is None:
                    return None
                return defaults.base_url.format(account_id=self.cloudflare_account_id)
            case ProviderName.OLLAMA:
                return self.ollama_base_url.rstrip("/")
            case _:
                return defaults.base_url

    def secret_values(self) -> tuple[str, ...]:
        candidates = (
            self.telegram_bot_token,
            self.gemini_api_key,
            self.groq_api_key,
            self.openrouter_api_key,
            self.cloudflare_api_token,
        )
        return tuple(secret.get_secret_value() for secret in candidates if secret is not None)


@dataclass(frozen=True, slots=True)
class RegisteredModel:
    ref: ProviderModel
    spec: ProviderSpec


@dataclass(frozen=True, slots=True)
class ModelRegistry:
    models: tuple[RegisteredModel, ...]

    def __post_init__(self) -> None:
        if not self.models:
            raise ConfigurationError("model registry cannot be empty")

    def get(self, ref: ProviderModel) -> RegisteredModel | None:
        return next((item for item in self.models if item.ref == ref), None)

    def refs(self) -> tuple[ProviderModel, ...]:
        return tuple(item.ref for item in self.models)


def build_model_registry(settings: Settings) -> ModelRegistry:
    models: list[RegisteredModel] = []
    for provider in _ordered_providers(settings):
        spec = _provider_spec(settings, provider)
        if spec is None:
            continue
        seen: set[str] = set()
        for model in settings.models_for(provider):
            if model in seen:
                continue
            seen.add(model)
            extra_body = dict(_default_extra_body(provider, model))
            extra_body.update(spec.extra_body)
            model_spec = replace(
                spec,
                extra_body=extra_body,
                reasoning_reserve_tokens=_reasoning_reserve_for(provider, model),
            )
            models.append(RegisteredModel(ProviderModel(provider.value, model), model_spec))
    if not models:
        raise ConfigurationError(
            "no usable LLM provider: set an API key and its model list in .env"
        )
    return ModelRegistry(tuple(models))


def _ordered_providers(settings: Settings) -> tuple[ProviderName, ...]:
    disabled = set(settings.llm_disabled)
    ordered = [settings.llm_primary]
    ordered.extend(
        provider for provider in settings.llm_providers if provider is not settings.llm_primary
    )
    unique: list[ProviderName] = []
    for provider in ordered:
        if provider not in disabled and provider not in unique:
            unique.append(provider)
    return tuple(unique)


def _provider_spec(settings: Settings, provider: ProviderName) -> ProviderSpec | None:
    base_url = settings.base_url_for(provider)
    if base_url is None or not settings.models_for(provider):
        return None
    api_key = settings.api_key_for(provider)
    if provider is not ProviderName.OLLAMA and api_key is None:
        return None
    defaults = _PROVIDER_DEFAULTS[provider]
    overrides = settings.limits_for(provider)
    model_list_url = defaults.model_list_url
    if provider is ProviderName.CLOUDFLARE and model_list_url is not None:
        model_list_url = model_list_url.format(account_id=settings.cloudflare_account_id)
    return ProviderSpec(
        name=provider.value,
        base_url=base_url,
        api_key=api_key,
        api_key_env=_API_KEY_ENV[provider],
        context_tokens=overrides.get("context_tokens", defaults.context_tokens),
        rpm=overrides.get("rpm", defaults.rpm),
        rpd=overrides.get("rpd", defaults.rpd),
        tpm=overrides.get("tpm", defaults.tpm),
        supports_models_endpoint=defaults.supports_models_endpoint,
        include_usage=provider is not ProviderName.CLOUDFLARE,
        extra_body=settings.extra_body_for(provider),
        model_list_url=model_list_url,
    )


def _default_extra_body(provider: ProviderName, model: str) -> Mapping[str, object]:
    if model in _LOW_EFFORT_MODELS.get(provider, frozenset()):
        return {"reasoning_effort": "low"}
    return {}


def _reasoning_reserve_for(provider: ProviderName, model: str) -> int:
    is_reasoning = model in _REASONING_MODELS.get(provider, frozenset())
    return _REASONING_RESERVE_TOKENS if is_reasoning else 0
