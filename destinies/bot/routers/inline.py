"""Inline query handler for finished stories and recent passages."""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from aiogram import Router
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQuery,
    InlineQueryResultArticle,
    InlineQueryResultUnion,
    InputTextMessageContent,
)

from destinies.bot.i18n import Translator
from destinies.db.repository import Repository
from destinies.story.models import Story, StoryStatus, User
from destinies.story.seeds import seed_link_for_story
from destinies.story.text import clean_user_text

router = Router(name="inline")

MAX_INLINE_RESULTS = 10
MAX_TEXT_CHARS = 200
MAX_TITLE_CHARS = 60
_FINISHED_STATUSES = frozenset({StoryStatus.ENDED, StoryStatus.GAME_OVER})


@dataclass(frozen=True, slots=True)
class InlineItem:
    id: str
    title: str
    text: str
    url: str | None


async def build_inline_results(
    repository: Repository,
    user_id: int,
    bot_username: str,
    translator: Translator,
) -> list[InlineQueryResultArticle]:
    stories = await repository.list_all_stories(user_id)
    items: list[InlineItem] = []

    for story in stories:
        if story.status not in _FINISHED_STATUSES:
            continue
        teaser = clean_user_text(story.synopsis or story.title, MAX_TEXT_CHARS)
        items.append(
            InlineItem(
                id=story.id,
                title=clean_user_text(story.title, MAX_TITLE_CHARS),
                text=teaser,
                url=_story_url(bot_username, story),
            )
        )

    if stories:
        recent_story = stories[0]
        turns = await repository.recent_narrator(recent_story.id, 3)
        for turn in turns:
            items.append(
                InlineItem(
                    id=str(turn.id),
                    title=clean_user_text(turn.text, MAX_TITLE_CHARS),
                    text=clean_user_text(turn.text, MAX_TEXT_CHARS),
                    url=_start_url(bot_username),
                )
            )

    limited = items[:MAX_INLINE_RESULTS]
    results: list[InlineQueryResultArticle] = []
    for item in limited:
        markup = (
            InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text=translator.t("btn_play_own"),
                            url=item.url,
                        )
                    ]
                ]
            )
            if item.url is not None
            else None
        )
        results.append(
            InlineQueryResultArticle(
                id=item.id,
                title=item.title,
                description=item.text,
                input_message_content=InputTextMessageContent(message_text=item.text),
                reply_markup=markup,
            )
        )
    return results


@router.inline_query()
async def on_inline_query(
    inline_query: InlineQuery,
    user: User,
    repository: Repository,
    translator: Translator,
    bot_username: str = "",
) -> None:
    user_id = user.user_id
    results = await build_inline_results(repository, user_id, bot_username, translator)
    if not results:
        await inline_query.answer([])
        return
    await inline_query.answer(cast("list[InlineQueryResultUnion]", results))


def _start_url(bot_username: str) -> str | None:
    username = bot_username.strip().lstrip("@")
    if not username:
        return None
    return f"https://t.me/{username}?start=new"


def _story_url(bot_username: str, story: Story) -> str | None:
    link = seed_link_for_story(bot_username, story)
    if link is not None:
        return link
    return _start_url(bot_username)
