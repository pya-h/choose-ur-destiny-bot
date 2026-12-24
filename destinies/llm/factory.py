"""Build routers and engine configs from typed settings."""

from __future__ import annotations

from dataclasses import dataclass

from destinies.config import ModelRegistry, Settings, build_model_registry
from destinies.llm.client import LlmClient, OpenAICompatibleClient
from destinies.llm.health import HealthRegistry
from destinies.llm.ratelimit import RateLimiter
from destinies.llm.router import LlmRouter, RouterConfig
from destinies.story.context import smallest_context_tokens
from destinies.story.engine import EngineConfig


@dataclass(frozen=True, slots=True)
class LlmStack:
    router: LlmRouter
    client: OpenAICompatibleClient
    registry: ModelRegistry
    health: HealthRegistry


def router_config(settings: Settings) -> RouterConfig:
    return RouterConfig(
        max_attempts=settings.llm_max_attempts,
        backoff_base_seconds=settings.llm_backoff_base_seconds,
        backoff_max_seconds=settings.llm_backoff_max_seconds,
        max_concurrent=settings.max_concurrent_generations,
        first_token_timeout_seconds=settings.llm_first_token_timeout_seconds,
        stream_idle_timeout_seconds=settings.llm_stream_idle_timeout_seconds,
        max_rate_limit_retries=settings.llm_rate_limit_retries,
        max_queue_wait_seconds=settings.llm_max_queue_wait_seconds,
    )


def build_router_with(
    *,
    client: LlmClient,
    registry: ModelRegistry,
    config: RouterConfig | None = None,
    health: HealthRegistry | None = None,
    daily_budget: int = 0,
) -> LlmRouter:
    return LlmRouter(
        client=client,
        registry=registry,
        limiter=RateLimiter(registry.models),
        health=health or HealthRegistry(),
        config=config or RouterConfig(),
        daily_budget=daily_budget,
    )


def engine_config(settings: Settings, registry: ModelRegistry) -> EngineConfig:
    return EngineConfig(
        context_tokens=smallest_context_tokens(registry),
        base_output_tokens=settings.max_output_tokens,
        context_turns=settings.context_turns,
        reasoning_reserve_tokens=max(
            (item.spec.reasoning_reserve_tokens for item in registry.models), default=0
        ),
    )


def build_stack(settings: Settings, *, registry: ModelRegistry | None = None) -> LlmStack:
    registry = registry or build_model_registry(settings)
    client = OpenAICompatibleClient(
        connect_timeout=settings.llm_connect_timeout_seconds,
        read_timeout=settings.llm_read_timeout_seconds,
        total_timeout=settings.llm_total_timeout_seconds,
        probe_timeout=settings.health_probe_timeout_seconds,
    )
    health = HealthRegistry(
        ttl_seconds=settings.health_cache_seconds,
        unreachable_cooldown_seconds=settings.health_unreachable_cooldown_seconds,
    )
    router = build_router_with(
        client=client,
        registry=registry,
        config=router_config(settings),
        health=health,
        daily_budget=settings.daily_request_budget,
    )
    return LlmStack(router=router, client=client, registry=registry, health=health)
