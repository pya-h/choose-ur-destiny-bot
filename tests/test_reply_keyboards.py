from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from unittest.mock import AsyncMock, patch

from aiogram import Bot
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import ReplyKeyboardMarkup

from destinies.bot.i18n import translator_for
from destinies.bot.reply_keyboards import (
    ButtonAction,
    answer_in_mode,
    button_action,
    button_label,
    enter_mode,
    reply_keyboard,
)
from destinies.bot.routers import buttons
from destinies.bot.session import ChatMode, PlaySession
from destinies.db.repository import Repository
from destinies.story.engine import StoryEngine
from destinies.story.models import Language, User, UserPreferences
from tests.bot_support import make_message

EN = translator_for(Language.EN)
FA = translator_for(Language.FA)
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _labels(markup: object) -> list[str]:
    assert isinstance(markup, ReplyKeyboardMarkup)
    return [button.text for row in markup.keyboard for button in row]


def test_each_mode_has_its_own_buttons() -> None:
    menu = _labels(reply_keyboard(EN, ChatMode.MENU))
    playing = _labels(reply_keyboard(EN, ChatMode.PLAYING))
    finished = _labels(reply_keyboard(EN, ChatMode.FINISHED))

    assert button_label(EN, ButtonAction.NEW) in menu
    assert button_label(EN, ButtonAction.END) in playing
    assert button_label(EN, ButtonAction.END) not in menu
    assert button_label(EN, ButtonAction.EXPORT) in finished
    assert reply_keyboard(EN, ChatMode.PLAYING).input_field_placeholder == EN.t("what_do_you_do")


def test_labels_route_in_every_language_and_free_text_does_not() -> None:
    assert button_action(button_label(FA, ButtonAction.END)) is ButtonAction.END
    assert button_action(f"  {button_label(EN, ButtonAction.MENU)} ") is ButtonAction.MENU
    assert button_action("I open the door.") is None
    assert button_action(None) is None
    every_label = [
        button_label(translator_for(language), action)
        for language in Language
        for action in ButtonAction
    ]
    # two actions sharing a label in one language would make a press ambiguous
    for language in Language:
        labels = [button_label(translator_for(language), action) for action in ButtonAction]
        assert len(set(labels)) == len(labels), language
    assert all(label.strip() for label in every_label)


async def test_keyboard_is_sent_only_when_the_mode_changes() -> None:
    session = PlaySession()
    message, sent = make_message()

    await enter_mode(message, EN, session, ChatMode.MENU)
    await enter_mode(message, EN, session, ChatMode.MENU)
    await answer_in_mode(message, EN, session, ChatMode.MENU, "plain")
    await answer_in_mode(message, EN, session, ChatMode.PLAYING, "writing")

    assert len(sent) == 3
    assert isinstance(sent[0]["reply_markup"], ReplyKeyboardMarkup)
    assert sent[1] == {"text": "plain", "reply_markup": None}
    assert _labels(sent[2]["reply_markup"]) == _labels(reply_keyboard(EN, ChatMode.PLAYING))
    assert session.chat_mode is ChatMode.PLAYING


async def test_a_pressed_label_runs_its_handler_instead_of_a_story_turn(
    repository: Repository,
) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    user = User(
        user_id=1,
        username="p",
        first_name="P",
        preferences=UserPreferences(),
        created_at=NOW,
        last_seen_at=NOW,
    )
    message, _sent = make_message(button_label(EN, ButtonAction.END))
    state = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=1, user_id=1))
    stop = AsyncMock(return_value=None)

    with patch.object(buttons.play, "cmd_stop", stop):
        await buttons.on_button(
            message,
            ButtonAction.END,
            EN,
            user,
            repository,
            cast("StoryEngine", object()),
            PlaySession(),
            state,
            cast("Bot", object()),
        )

    stop.assert_awaited_once()
