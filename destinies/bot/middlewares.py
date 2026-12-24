"""User loading, per-user locks and a handler error boundary."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.enums import ChatType
from aiogram.types import (
    CallbackQuery,
    Message,
    MessageGenerationStopped,
    TelegramObject,
    Update,
)
from aiogram.types import User as TelegramUser

from destinies.bot.i18n import translator_for
from destinies.bot.session import SessionRegistry
from destinies.db.repository import Repository
from destinies.story.models import User
from destinies.timeutil import utc_now

logger = logging.getLogger(__name__)

type Handler = Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]]


class UpdateDedupeMiddleware(BaseMiddleware):
    """Claim each Telegram update_id once so at-least-once delivery stays idempotent."""

    def __init__(self, repository: Repository) -> None:
        self._repository = repository

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        if isinstance(event, Update):
            claimed = await self._repository.claim_update(event.update_id, now=utc_now())
            if not claimed:
                logger.info(
                    "duplicate update ignored",
                    extra={"event": "update_duplicate", "update_id": event.update_id},
                )
                return None
            try:
                return await handler(event, data)
            except BaseException:
                await self._repository.release_update(event.update_id)
                raise
        return await handler(event, data)


class UserMiddleware(BaseMiddleware):
    """Create/refresh the user, expose `user`, `translator`, `session`."""

    def __init__(self, repository: Repository, sessions: SessionRegistry) -> None:
        self._repository = repository
        self._sessions = sessions

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        from_user = _event_from_user(event)
        if from_user is None:
            stopped = _stopped_message_generation(event)
            if stopped is not None and stopped.chat.type == ChatType.PRIVATE:
                session = self._sessions.get_existing(stopped.chat.id)
                if session is not None:
                    data["session"] = session
            return await handler(event, data)
        user_id = from_user.id
        username = from_user.username
        first_name = from_user.first_name
        user: User = await self._repository.upsert_user(user_id, username, first_name, utc_now())
        data["user"] = user
        data["repository"] = self._repository
        data["session"] = self._sessions.get(user_id)
        data["translator"] = translator_for(user.preferences.language)
        return await handler(event, data)


class ErrorBoundaryMiddleware(BaseMiddleware):
    """Log handler errors; reply with a localized friendly message."""

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        try:
            return await handler(event, data)
        except Exception:
            logger.exception(
                "handler failed",
                extra={
                    "event": "handler_error",
                    "update_type": type(event).__name__,
                    "user_id": _user_id(event),
                },
            )
            await _respond(event, data)
            return None


def _event_from_user(event: TelegramObject) -> TelegramUser | None:
    direct = getattr(event, "from_user", None)
    if isinstance(direct, TelegramUser):
        return direct
    for attr in (
        "message",
        "edited_message",
        "callback_query",
        "inline_query",
        "chosen_inline_result",
        "business_message",
    ):
        inner = getattr(event, attr, None)
        if inner is not None:
            found = getattr(inner, "from_user", None)
            if isinstance(found, TelegramUser):
                return found
    return None


def _stopped_message_generation(event: TelegramObject) -> MessageGenerationStopped | None:
    if isinstance(event, MessageGenerationStopped):
        return event
    stopped = getattr(event, "stopped_message_generation", None)
    return stopped if isinstance(stopped, MessageGenerationStopped) else None


def _user_id(event: TelegramObject) -> int | None:
    from_user = _event_from_user(event)
    return None if from_user is None else from_user.id


async def _respond(event: TelegramObject, data: dict[str, Any]) -> None:
    translator = data.get("translator")
    text = translator.t("error_generic") if translator is not None else "Please try again."
    try:
        incoming_message = _incoming_message(event)
        if incoming_message is not None:
            await incoming_message.answer(text)
            return
        callback = _incoming_callback(event)
        if callback is not None:
            await callback.answer(text, show_alert=True)
            if isinstance(callback.message, Message):
                await callback.message.answer(text)
    except Exception:
        logger.warning("failed to deliver error reply", extra={"event": "error_reply_failed"})


def _incoming_message(event: TelegramObject) -> Message | None:
    if isinstance(event, Message):
        return event
    for attr in ("message", "edited_message"):
        inner = getattr(event, attr, None)
        if isinstance(inner, Message):
            return inner
    return None


def _incoming_callback(event: TelegramObject) -> CallbackQuery | None:
    if isinstance(event, CallbackQuery):
        return event
    inner = getattr(event, "callback_query", None)
    return inner if isinstance(inner, CallbackQuery) else None
