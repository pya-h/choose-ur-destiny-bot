"""Onboarding, language selection, and startup command registration."""

from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.filters.command import CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    BotCommand,
    BotCommandScopeAllPrivateChats,
    BotCommandScopeDefault,
    BotCommandScopeUnion,
    CallbackQuery,
    MenuButtonCommands,
    Message,
)

from destinies.bot.callbacks import decode
from destinies.bot.i18n import Translator, translator_for
from destinies.bot.keyboards import language_keyboard, main_menu
from destinies.bot.reply_keyboards import enter_mode
from destinies.bot.routers.story_setup import open_new_story, open_seed_story
from destinies.bot.session import ChatMode, PlaySession
from destinies.db.repository import Repository
from destinies.story.models import Language, User
from destinies.story.seeds import SEED_PREFIX

router = Router(name="onboarding")
logger = logging.getLogger(__name__)

LANG_CALLBACKS = F.data.startswith("1.lang.")

_COMMAND_KEYS = (
    ("start", "cmd_start"),
    ("new", "cmd_new"),
    ("random", "cmd_random"),
    ("menu", "cmd_menu"),
    ("continue", "cmd_continue"),
    ("stories", "cmd_stories"),
    ("settings", "cmd_settings"),
    ("language", "cmd_language"),
    ("help", "cmd_help"),
    ("about", "cmd_about"),
    ("stop", "cmd_stop"),
    ("cancel", "cmd_cancel"),
    ("export", "cmd_export"),
    ("cover", "cmd_cover"),
    ("quote", "cmd_quote"),
    ("codex", "cmd_codex"),
    ("achievements", "cmd_achievements"),
    ("daily", "cmd_daily"),
    ("stats", "cmd_stats"),
    ("search", "cmd_search"),
)


@router.message(CommandStart())
async def start(
    message: Message,
    user: User,
    repository: Repository,
    translator: Translator,
    command: CommandObject,
    state: FSMContext,
    session: PlaySession,
    bot_username: str = "",
) -> None:
    args = command.args or ""
    if not user.onboarded:
        await state.clear()
        if args.startswith(SEED_PREFIX):
            await state.update_data(pending_seed=args, pending_bot_username=bot_username)
        prompt = translator_for(Language.EN).t("welcome_new")
        await message.answer(prompt, reply_markup=language_keyboard())
        return

    if args == "new":
        await open_new_story(message, user, translator, state, bot_username=bot_username)
        return

    if args.startswith(SEED_PREFIX):
        if await open_seed_story(
            message, translator, state, repository, args, bot_username=bot_username
        ):
            await enter_mode(message, translator, session, ChatMode.MENU)
            return
        await message.answer(
            translator.t("welcome_back", name=_display_name(message, user)),
            reply_markup=main_menu(translator),
        )
        await enter_mode(message, translator, session, ChatMode.MENU)
        return

    await state.clear()
    name = _display_name(message, user)
    await message.answer(
        translator.t("welcome_back", name=name),
        reply_markup=main_menu(translator),
    )
    await enter_mode(message, translator, session, ChatMode.MENU)


@router.message(Command("language"))
async def choose_language(message: Message, translator: Translator, state: FSMContext) -> None:
    await state.clear()
    await message.answer(translator.t("choose_language"), reply_markup=language_keyboard())


@router.callback_query(LANG_CALLBACKS)
async def on_language(
    callback: CallbackQuery,
    user: User,
    repository: Repository,
    state: FSMContext,
    session: PlaySession,
    bot_username: str = "",
) -> None:
    parsed = decode(callback.data or "")
    if parsed is None or not parsed.part:
        await callback.answer()
        return
    try:
        language = Language(parsed.part)
    except ValueError:
        await callback.answer()
        return

    state_data = await state.get_data()
    pending_seed = state_data.get("pending_seed")
    pending_bot_username = state_data.get("pending_bot_username")
    await state.clear()
    await repository.set_language(user.user_id, language)
    tr = translator_for(language)
    await callback.answer(tr.t("language_set", language=language.native_name))

    if isinstance(callback.message, Message):
        if isinstance(pending_seed, str):
            seed_bot = (
                pending_bot_username
                if isinstance(pending_bot_username, str) and pending_bot_username
                else bot_username
            )
            if await open_seed_story(
                callback.message, tr, state, repository, pending_seed, bot_username=seed_bot
            ):
                session.chat_mode = None
                await enter_mode(callback.message, tr, session, ChatMode.MENU)
                return
        name = user.first_name or user.username or "friend"
        rendered = tr.t("welcome_back", name=name)
        try:
            await callback.message.edit_text(rendered, reply_markup=main_menu(tr))
        except TelegramBadRequest:
            await callback.message.answer(rendered, reply_markup=main_menu(tr))
        # the keyboard on screen is in the old language, so resend it even in the same mode
        session.chat_mode = None
        await enter_mode(callback.message, tr, session, ChatMode.MENU)


async def register_all_commands(bot: Bot) -> None:
    scopes: tuple[tuple[str, BotCommandScopeUnion], ...] = (
        ("default", BotCommandScopeDefault()),
        ("all_private_chats", BotCommandScopeAllPrivateChats()),
    )
    # None is the list telegram shows to every client language we do not translate
    language_codes: tuple[str | None, ...] = (None, *(language.value for language in Language))
    for scope_name, scope in scopes:
        for language_code in language_codes:
            commands = _commands_for(Language(language_code or Language.EN.value))
            try:
                await bot.set_my_commands(commands, scope=scope, language_code=language_code)
            except TelegramAPIError as exc:
                logger.warning(
                    "command registration failed",
                    extra={
                        "event": "command_registration_failed",
                        "scope": scope_name,
                        "language": language_code or "default",
                        "error_type": type(exc).__name__,
                    },
                )

            try:
                registered = await bot.get_my_commands(scope=scope, language_code=language_code)
            except TelegramAPIError as exc:
                logger.warning(
                    "command verification failed",
                    extra={
                        "event": "command_verification_failed",
                        "scope": scope_name,
                        "language": language_code or "default",
                        "error_type": type(exc).__name__,
                    },
                )
                continue

            expected = [(item.command, item.description) for item in commands]
            actual = [(item.command, item.description) for item in registered]
            logger.info(
                "commands registered",
                extra={
                    "event": "commands_registered",
                    "scope": scope_name,
                    "language": language_code or "default",
                    "expected_count": len(expected),
                    "registered_count": len(actual),
                },
            )
            if actual != expected:
                logger.warning(
                    "registered commands do not match",
                    extra={
                        "event": "commands_registration_mismatch",
                        "scope": scope_name,
                        "language": language_code or "default",
                        "expected_count": len(expected),
                        "registered_count": len(actual),
                    },
                )


def _commands_for(language: Language) -> list[BotCommand]:
    translator = translator_for(language)
    return [BotCommand(command=name, description=translator.t(key)) for name, key in _COMMAND_KEYS]


async def set_command_menu_button(bot: Bot) -> None:
    try:
        configured = await bot.set_chat_menu_button(menu_button=MenuButtonCommands())
    except TelegramAPIError as exc:
        logger.warning(
            "command menu button setup failed",
            extra={"event": "command_menu_button_failed", "error_type": type(exc).__name__},
        )
        return
    if not configured:
        logger.warning(
            "command menu button setup returned false",
            extra={"event": "command_menu_button_failed"},
        )


def _display_name(message: Message, user: User) -> str:
    if message.from_user and message.from_user.first_name:
        return message.from_user.first_name
    return user.first_name or user.username or "friend"
