"""Ending renderer per status; action buttons for export, reading and a new story."""

from __future__ import annotations

from aiogram import Router
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from destinies.bot.callbacks import encode
from destinies.bot.i18n import Translator
from destinies.bot.routers.export import PREFERRED_EXPORT
from destinies.story.genres import genre_label
from destinies.story.models import Story, StoryStatus

router = Router(name="endings")

_TITLE_KEYS = {
    StoryStatus.ENDED: "end_title",
    StoryStatus.GAME_OVER: "end_title_game_over",
    StoryStatus.ABANDONED: "end_title_abandoned",
}


def render_ending(
    translator: Translator,
    story: Story,
    reason: str | None = None,
    *,
    seed_link: str | None = None,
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
    if reason:
        lines.append(translator.t("end_reason", reason=reason))
    if seed_link:
        lines.append(translator.t("seed_link_line", link=seed_link))
    return "\n\n".join(lines)


def ending_keyboard(translator: Translator, story_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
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
    )
