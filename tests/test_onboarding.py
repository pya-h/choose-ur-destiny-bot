from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import cast

import pytest
from aiogram import Bot
from aiogram.filters.command import CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommandScopeAllPrivateChats,
    BotCommandScopeDefault,
    MenuButtonCommands,
    ReplyKeyboardMarkup,
)

from destinies.bot.callbacks import encode
from destinies.bot.i18n import translator_for
from destinies.bot.routers.onboarding import (
    on_language,
    register_all_commands,
    set_command_menu_button,
    start,
)
from destinies.bot.routers.story_setup import NewStory
from destinies.bot.session import PlaySession
from destinies.db.repository import Repository
from destinies.story.models import Language, User, UserPreferences
from tests.bot_support import FakeBot, make_callback, make_message

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _command(args: str | None = None) -> CommandObject:
    return CommandObject(command="start", prefix="/", args=args)


def _state() -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=1, user_id=1))


def _user(user_id: int = 1, onboarded: bool = True, language: Language = Language.EN) -> User:
    return User(
        user_id=user_id,
        username="player",
        first_name="Player",
        preferences=UserPreferences(language=language),
        created_at=NOW,
        last_seen_at=NOW,
        onboarded=onboarded,
    )


async def test_fresh_account_sees_the_language_picker(repository: Repository) -> None:
    message, sent = make_message()
    user = _user(onboarded=False)

    await start(
        message, user, repository, translator_for(Language.EN), _command(), _state(), PlaySession()
    )

    assert sent, "answer expected"
    markup = sent[-1]["reply_markup"]
    buttons = [button for row in markup.inline_keyboard for button in row]
    offered = {button.callback_data for button in buttons}
    for language in Language:
        assert encode("lang", language.value) in offered
    labels = {button.text for button in buttons}
    assert Language.FA.native_name in labels


async def test_returning_user_gets_the_main_menu(repository: Repository) -> None:
    message, sent = make_message()
    user = _user(onboarded=True, language=Language.FA)

    await start(
        message, user, repository, translator_for(Language.FA), _command(), _state(), PlaySession()
    )

    menu, keyboard = sent[0], sent[1]
    buttons = [button for row in menu["reply_markup"].inline_keyboard for button in row]
    assert any(button.text == translator_for(Language.FA).t("btn_new_story") for button in buttons)
    # the persistent menu keyboard follows the inline menu, in the player's language
    assert isinstance(keyboard["reply_markup"], ReplyKeyboardMarkup)
    assert keyboard["text"] == translator_for(Language.FA).t("kb_mode_menu")


async def test_picking_persian_persists_and_rerenders_welcome_in_persian(
    repository: Repository,
) -> None:
    await repository.upsert_user(1, "player", "Player", NOW)
    user = _user(onboarded=True)
    message, sent = make_message()
    callback, _answered = make_callback(encode("lang", "fa"), message=message)

    await on_language(callback, user, repository, _state(), PlaySession())

    updated = await repository.get_user(1)
    assert updated is not None
    assert updated.preferences.language is Language.FA
    assert updated.onboarded is True

    rendered = sent[0]
    assert rendered["text"].startswith("خوش برگشتی")
    assert isinstance(sent[-1]["reply_markup"], ReplyKeyboardMarkup)
    markup = rendered["reply_markup"]
    buttons = [button for row in markup.inline_keyboard for button in row]
    assert any(button.text == translator_for(Language.FA).t("btn_new_story") for button in buttons)


async def test_registers_commands_for_both_scopes_and_all_languages() -> None:
    bot = FakeBot()

    await register_all_commands(cast("Bot", bot))
    await set_command_menu_button(cast("Bot", bot))

    expected_names = [
        "start",
        "new",
        "random",
        "menu",
        "continue",
        "stories",
        "settings",
        "language",
        "help",
        "about",
        "stop",
        "cancel",
        "export",
        "cover",
        "quote",
        "codex",
        "achievements",
        "daily",
        "stats",
        "search",
    ]
    expected_scopes = {BotCommandScopeDefault, BotCommandScopeAllPrivateChats}
    codes = (None, *(language.value for language in Language))
    expected_pairs = {(scope, code) for scope in expected_scopes for code in codes}
    assert len(bot.command_sets) == 14
    assert len(bot.command_reads) == 14
    assert {(type(scope), language) for scope, language, _commands in bot.command_sets} == (
        expected_pairs
    )
    assert {(type(scope), language) for scope, language in bot.command_reads} == expected_pairs
    for _scope, _language, commands in bot.command_sets:
        assert [command.command for command in commands] == expected_names
        assert all(command.description for command in commands)
    fallback = bot.commands_by_scope[("BotCommandScopeDefault", None)]
    english = bot.commands_by_scope[("BotCommandScopeDefault", "en")]
    # clients in untranslated languages get the english list, not an empty menu
    assert [item.description for item in fallback] == [item.description for item in english]
    assert len(bot.menu_button_sets) == 1
    assert isinstance(bot.menu_button_sets[0], MenuButtonCommands)


async def test_command_registration_mismatch_is_logged_without_raising(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bot = FakeBot()
    bot.omit_last_registered_command = True

    with caplog.at_level(logging.WARNING, logger="destinies.bot.routers.onboarding"):
        await register_all_commands(cast("Bot", bot))

    assert len(bot.command_sets) == 14
    assert any(
        getattr(record, "event", None) == "commands_registration_mismatch"
        for record in caplog.records
    )


async def test_deep_link_new_opens_the_new_story_flow(repository: Repository) -> None:
    message, _sent = make_message(text="/start new")
    user = _user(onboarded=True)
    state = _state()

    await start(
        message,
        user,
        repository,
        translator_for(Language.EN),
        _command(args="new"),
        state,
        PlaySession(),
    )

    assert await state.get_state() == NewStory.GENRE


async def test_stale_language_callback_is_answered_safely(repository: Repository) -> None:
    message, _ = make_message()
    user = _user()
    callback, _answered = make_callback(encode("lang", "xx"), message=message)

    await on_language(callback, user, repository, _state(), PlaySession())
    await on_language(
        make_callback("garbage", message=message)[0],
        user,
        repository,
        _state(),
        PlaySession(),
    )
