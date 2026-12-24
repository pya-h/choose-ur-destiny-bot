from __future__ import annotations

from typing import cast

from destinies.bot.app import build_dispatcher
from destinies.db.repository import Repository
from destinies.llm.router import LlmRouter
from destinies.story.engine import EngineConfig, StoryEngine


def _engine(repository: Repository) -> StoryEngine:
    return StoryEngine(
        repository,
        cast("LlmRouter", object()),
        EngineConfig(context_tokens=1_000),
    )


async def test_build_dispatcher_registers_routers_and_middleware(repository: Repository) -> None:
    dispatcher = build_dispatcher(repository, _engine(repository))

    update_types = dispatcher.resolve_used_update_types()
    assert "message" in update_types
    assert "callback_query" in update_types
    assert "stopped_message_generation" in update_types

    middleware_names = {
        type(m).__name__
        for m in dispatcher.update.middleware._middlewares  # pyright: ignore[reportPrivateUsage]
    }
    assert {
        "UpdateDedupeMiddleware",
        "UserMiddleware",
        "ErrorBoundaryMiddleware",
    } <= middleware_names
    assert dispatcher["engine"] is not None
    names = [router.name for router in dispatcher.sub_routers]
    # a pressed keyboard label must never reach the wizard or become a story action
    assert names.index("buttons") < names.index("story_setup") < names.index("play")
