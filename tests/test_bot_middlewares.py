from __future__ import annotations

from typing import Any, cast

import pytest
from aiogram.enums import ChatType
from aiogram.types import Chat, MessageGenerationStopped, TelegramObject, Update

from destinies.bot.i18n import translator_for
from destinies.bot.middlewares import (
    ErrorBoundaryMiddleware,
    UpdateDedupeMiddleware,
    UserMiddleware,
)
from destinies.bot.session import PlaySession, SessionRegistry
from destinies.db.repository import Repository
from destinies.story.models import Language, User
from tests.bot_support import make_message

LANG_ERROR = translator_for(Language.EN).t("error_generic")


async def test_user_middleware_creates_user_attaches_lock_and_translator(
    repository: Repository,
) -> None:
    middleware = UserMiddleware(repository, SessionRegistry())
    message, _sent = make_message("hi")
    received: dict[str, Any] = {}

    async def handler(event: TelegramObject, data: dict[str, Any]) -> object:
        received.update(data)
        return "done"

    result = await middleware(handler, message, {})

    assert result == "done"
    user = received["user"]
    assert isinstance(user, User)
    assert user.user_id == 1
    assert isinstance(received["session"], PlaySession)
    assert received["repository"] is repository
    assert received["translator"].t("menu_title")

    stored = await repository.get_user(1)
    assert stored is not None
    assert stored.user_id == 1


async def test_user_middleware_reuses_one_session_per_user(repository: Repository) -> None:
    middleware = UserMiddleware(repository, SessionRegistry())
    message, _ = make_message()
    sessions: list[PlaySession] = []

    async def handler(event: TelegramObject, data: dict[str, Any]) -> object:
        sessions.append(data["session"])
        return None

    await middleware(handler, message, {})
    await middleware(handler, message, {})

    assert sessions[0] is sessions[1]


async def test_user_middleware_attaches_existing_session_to_native_stop() -> None:
    sessions_registry = SessionRegistry()
    expected = sessions_registry.get(1)
    middleware = UserMiddleware(cast("Repository", object()), sessions_registry)
    update = Update(
        update_id=3,
        stopped_message_generation=MessageGenerationStopped(
            chat=Chat(id=1, type=ChatType.PRIVATE), draft_id=77
        ),
    )
    received: dict[str, Any] = {}

    async def handler(event: TelegramObject, data: dict[str, Any]) -> object:
        received.update(data)
        return None

    await middleware(handler, update, {})

    assert received["session"] is expected


async def test_user_middleware_resolves_the_user_for_an_inline_query(
    repository: Repository,
) -> None:
    from aiogram.types import InlineQuery
    from aiogram.types import User as TelegramUser

    middleware = UserMiddleware(repository, SessionRegistry())
    update = Update(
        update_id=4,
        inline_query=InlineQuery(
            id="iq1",
            from_user=TelegramUser(id=7, is_bot=False, first_name="P"),
            query="",
            offset="",
        ),
    )
    received: dict[str, Any] = {}

    async def handler(event: TelegramObject, data: dict[str, Any]) -> object:
        received.update(data)
        return None

    await middleware(handler, update, {})

    assert isinstance(received.get("user"), User)
    assert received["user"].user_id == 7


async def test_error_boundary_logs_and_replies_friendly(
    repository: Repository, caplog: object
) -> None:
    boundary = ErrorBoundaryMiddleware()
    message, sent = make_message("x")

    async def handler(event: TelegramObject, data: dict[str, Any]) -> object:
        raise RuntimeError("boom")

    result = await boundary(handler, message, {"translator": translator_for(Language.EN)})

    assert result is None
    assert sent
    assert sent[-1]["text"] == LANG_ERROR


async def test_update_dedupe_middleware_ignores_duplicate_update(
    repository: Repository,
) -> None:
    middleware = UpdateDedupeMiddleware(repository)
    update = Update(update_id=42)
    handled: list[int] = []

    async def handler(event: TelegramObject, data: dict[str, Any]) -> object:
        _ = data
        assert isinstance(event, Update)
        handled.append(event.update_id)
        return "done"

    assert await middleware(handler, update, {}) == "done"
    assert await middleware(handler, update, {}) is None
    assert handled == [42]


async def test_update_dedupe_releases_the_claim_if_the_handler_fails(
    repository: Repository,
) -> None:
    middleware = UpdateDedupeMiddleware(repository)
    update = Update(update_id=43)
    attempts: list[int] = []

    async def failing(event: TelegramObject, data: dict[str, Any]) -> object:
        _ = event, data
        attempts.append(43)
        raise RuntimeError("crash")

    async def succeeding(event: TelegramObject, data: dict[str, Any]) -> object:
        _ = data
        assert isinstance(event, Update)
        attempts.append(event.update_id)
        return "ok"

    with pytest.raises(RuntimeError, match="crash"):
        await middleware(failing, update, {})
    assert await middleware(succeeding, update, {}) == "ok"
    assert attempts == [43, 43]
