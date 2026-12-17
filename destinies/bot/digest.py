"""Weekly digest of unfinished stories for opted-in users."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from destinies.bot.callbacks import encode
from destinies.bot.i18n import Translator, translator_for
from destinies.db.repository import Repository
from destinies.story.models import Story, User
from destinies.story.text import clean_user_text

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)

WEEK = timedelta(days=7)
MAX_DIGEST_STORIES = 5
# stay well under telegram's ~30 messages/second global limit when a batch goes out
SEND_SPACING_SECONDS = 0.1
_MAX_TITLE_CHARS = 80
_MAX_RECAP_CHARS = 180


class WeeklyDigestScheduler:
    """Send at most one digest message per user per week."""

    def __init__(
        self,
        repository: Repository,
        bot: Bot,
        *,
        clock: Callable[[], datetime] | None = None,
        interval: timedelta = WEEK,
        send_spacing_seconds: float = 0.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._repository = repository
        self._bot = bot
        self._clock = clock or (lambda: datetime.now(UTC))
        self._interval = interval
        self._send_spacing_seconds = send_spacing_seconds
        self._sleep = sleep
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                await self.run_digest()
            except Exception:
                # a transient database or telegram failure must not end the weekly scheduler
                logger.warning(
                    "digest run failed", extra={"event": "digest_run_failed"}, exc_info=True
                )
            await asyncio.sleep(self._interval.total_seconds())

    async def run_digest(self, now: datetime | None = None) -> int:
        """Send the digest for every opted-in user with an unfinished story.

        A user never receives more than one message per `interval`. When `now`
        is omitted the injected clock is used.
        """
        if now is None:
            now = self._clock()
        sent = 0
        for user in await self._repository.list_digest_users():
            last = user.digest_last_sent_at
            if last is not None and now - last < self._interval:
                continue
            stories = await self._repository.list_unfinished_stories(user.user_id)
            if not stories:
                continue
            # claim the week before sending: a crash mid-send must never cause a second
            # message, and "at most one digest per week" matters more than retrying a
            # failed nudge, so a failed send simply waits for next week
            await self._repository.set_digest_last_sent_at(user.user_id, now)
            try:
                await self._send_digest(user, stories)
            except Exception:
                logger.warning(
                    "digest send failed",
                    extra={"event": "digest_failed", "user_id": user.user_id},
                    exc_info=True,
                )
                continue
            sent += 1
            if self._send_spacing_seconds > 0:
                await self._sleep(self._send_spacing_seconds)
        return sent

    async def _recap_for(self, story: Story) -> str:
        raw = story.synopsis.strip()
        if not raw:
            recent = await self._repository.recent_narrator(story.id, 1)
            raw = recent[-1].text if recent else ""
        return _clean_capped(raw, _MAX_RECAP_CHARS)

    async def _send_digest(self, user: User, stories: tuple[Story, ...]) -> None:
        translator: Translator = translator_for(user.preferences.language)
        lines = [translator.t("digest_title"), translator.t("digest_intro")]
        buttons: list[InlineKeyboardButton] = []
        for story in stories[:MAX_DIGEST_STORIES]:
            title = _clean_capped(story.title, _MAX_TITLE_CHARS)
            entry = [title]
            recap = await self._recap_for(story)
            if recap:
                entry.append(translator.t("digest_recap", title=title, recap=recap))
            lines.append("\n".join(entry))
            buttons.append(
                InlineKeyboardButton(
                    text=translator.t("btn_continue"),
                    callback_data=encode("menu", "continue", story.id),
                )
            )
        buttons.append(
            InlineKeyboardButton(
                text=translator.t("digest_opt_out_button"),
                callback_data=encode("digest", "opt_out"),
            )
        )
        rows = [[button] for button in buttons]
        await self._bot.send_message(
            chat_id=user.user_id,
            text="\n\n".join(lines),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )


def _clean_capped(value: str, limit: int) -> str:
    cleaned = clean_user_text(value, limit + 1)
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1].rstrip() + "…"
