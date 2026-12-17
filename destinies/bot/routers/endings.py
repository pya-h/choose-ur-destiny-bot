"""Ending renderer per status; action buttons and cover card for finished stories."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence

from aiogram import Bot, Router
from aiogram.types import (
    BufferedInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from destinies.bot.callbacks import encode
from destinies.bot.i18n import Translator
from destinies.bot.routers.export import PREFERRED_EXPORT, sanitized_filename
from destinies.bot.streaming import telegram_length
from destinies.db.repository import Repository
from destinies.export.cover import render_cover_png
from destinies.story.achievements import achievement_for, evaluate_achievements
from destinies.story.context import meta_from_json
from destinies.story.genres import genre_label
from destinies.story.models import Story, StoryStatus, Turn, TurnKind

logger = logging.getLogger(__name__)

router = Router(name="endings")

_TITLE_KEYS = {
    StoryStatus.ENDED: "end_title",
    StoryStatus.GAME_OVER: "end_title_game_over",
    StoryStatus.ABANDONED: "end_title_abandoned",
}
_CARD_STATUSES = frozenset({StoryStatus.ENDED, StoryStatus.GAME_OVER})
_WORDS_PER_MINUTE = 200
_MAX_CAPTION_LENGTH = 1024


def render_ending(
    translator: Translator,
    story: Story,
    reason: str | None = None,
    *,
    seed_link: str | None = None,
    achievements: Sequence[str] = (),
) -> str:
    title_key = _TITLE_KEYS.get(story.status, "end_title")
    lines = [
        translator.t(title_key, title=story.title),
        translator.t(
            "end_stats",
            genre=genre_label(story.genre, story.language),
            turns=story.turn_count,
            words=story.word_count,
        ),
    ]
    if story.synopsis:
        lines.append(translator.t("end_synopsis", synopsis=story.synopsis))
    if achievements:
        lines.append(
            translator.t(
                "end_achievements",
                achievements=_achievement_names(translator, achievements),
            )
        )
    if reason:
        lines.append(translator.t("end_reason", reason=reason))
    if seed_link:
        lines.append(translator.t("seed_link_line", link=seed_link))
    return "\n\n".join(lines)


def fate_rolls(turns: Sequence[Turn]) -> tuple[int, ...]:
    rolls: list[int] = []
    for turn in turns:
        if turn.kind not in {TurnKind.NARRATOR, TurnKind.OPENING}:
            continue
        fate = meta_from_json(turn.meta_json).fate
        if fate is not None:
            rolls.append(fate)
    return tuple(rolls)


def render_ending_caption(
    translator: Translator,
    story: Story,
    reason: str | None = None,
    *,
    seed_link: str | None = None,
    turns: Sequence[Turn] = (),
    achievements: Sequence[str] = (),
) -> str:
    title_key = _TITLE_KEYS.get(story.status, "end_title")
    minutes = max(1, (story.word_count + _WORDS_PER_MINUTE - 1) // _WORDS_PER_MINUTE)
    lines = [
        translator.t(title_key, title=story.title),
        translator.t(
            "end_stats",
            genre=genre_label(story.genre, story.language),
            turns=story.turn_count,
            words=story.word_count,
        ),
        translator.t("end_reading_time", minutes=minutes),
    ]
    rolls = fate_rolls(turns)
    if rolls:
        average = sum(rolls) / len(rolls)
        lines.append(
            translator.t(
                "end_fate_summary",
                count=len(rolls),
                average=f"{average:.1f}",
                best=max(rolls),
            )
        )
    if achievements:
        lines.append(
            translator.t(
                "end_achievements",
                achievements=_achievement_names(translator, achievements),
            )
        )
    if reason:
        lines.append(translator.t("end_reason", reason=reason))
    if seed_link:
        lines.append(translator.t("seed_link_line", link=seed_link))
    return _cap_caption("\n\n".join(lines))


def ending_keyboard(
    translator: Translator,
    story_id: str,
    *,
    seed_link: str | None = None,
) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=translator.t("btn_export"),
                callback_data=encode("story_export", PREFERRED_EXPORT, story_id),
            ),
            InlineKeyboardButton(
                text=translator.t("btn_other_formats"),
                callback_data=encode("story", "export", story_id),
            ),
        ],
        [
            InlineKeyboardButton(
                text=translator.t("btn_read"), callback_data=encode("story", "read", story_id)
            ),
            InlineKeyboardButton(
                text=translator.t("btn_new_story"), callback_data=encode("menu", "new")
            ),
        ],
    ]
    if seed_link is not None:
        rows.append(
            [
                InlineKeyboardButton(
                    text=translator.t("btn_share_seed"),
                    url=seed_link,
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def send_ending_card(
    target: Message,
    bot: Bot,
    translator: Translator,
    story: Story,
    *,
    repository: Repository | None = None,
    reason: str | None = None,
    seed_link: str | None = None,
) -> None:
    turns: tuple[Turn, ...] = ()
    achievements: tuple[str, ...] = ()
    if repository is not None:
        turns = await repository.all_turns(story.id)
        if story.status in _CARD_STATUSES:
            achievements = await evaluate_achievements(
                repository, story.user_id, story, persisted=True
            )
    markup = ending_keyboard(translator, story.id, seed_link=seed_link)
    if story.status in _CARD_STATUSES:
        caption = render_ending_caption(
            translator,
            story,
            reason,
            seed_link=seed_link,
            turns=turns,
            achievements=achievements,
        )
        try:
            payload = await asyncio.to_thread(render_cover_png, story)
            photo = BufferedInputFile(
                payload, filename=sanitized_filename(story.title, "png", story.id)
            )
            await bot.send_photo(
                chat_id=target.chat.id,
                photo=photo,
                caption=caption,
                reply_markup=markup,
            )
            return
        except Exception:
            logger.warning(
                "ending cover failed",
                extra={"event": "ending_cover_failed", "story_id": story.id},
                exc_info=True,
            )
    await target.answer(
        render_ending(
            translator,
            story,
            reason,
            seed_link=seed_link,
            achievements=achievements,
        ),
        reply_markup=markup,
    )


def _achievement_names(translator: Translator, keys: Sequence[str]) -> str:
    return ", ".join(
        translator.t(achievement.title_key)
        if (achievement := achievement_for(key)) is not None
        else key
        for key in keys
    )


def _cap_caption(text: str) -> str:
    # telegram measures the 1024-char caption limit in utf-16 units, so emoji cost two
    if telegram_length(text) <= _MAX_CAPTION_LENGTH:
        return text
    budget = _MAX_CAPTION_LENGTH - 1  # room for the ellipsis
    head = text
    while telegram_length(head) > budget:
        head = head[: max(1, len(head) * budget // telegram_length(head))]
    cut = head.rsplit(" ", 1)[0].rstrip() if " " in head else head.rstrip()
    if telegram_length(cut) < _MAX_CAPTION_LENGTH // 2:
        cut = head.rstrip()
    return f"{cut}…"
