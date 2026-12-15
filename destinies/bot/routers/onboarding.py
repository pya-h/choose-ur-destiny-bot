"""Onboarding: /start, language picker, per-language command descriptions."""

from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.filters.command import CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import BotCommand, CallbackQuery, Message

from destinies.bot.callbacks import decode
from destinies.bot.i18n import Translator, translator_for
from destinies.bot.keyboards import language_keyboard, main_menu
from destinies.bot.routers.story_setup import open_new_story
from destinies.db.repository import Repository
from destinies.story.models import Language, User

router = Router(name="onboarding")

LANG_CALLBACKS = F.data.startswith("1.lang.")

_COMMAND_KEYS = (
    ("start", "cmd_start"),
    ("menu", "cmd_menu"),
    ("continue", "cmd_continue"),
    ("help", "cmd_help"),
    ("about", "cmd_about"),
    ("language", "cmd_language"),
    ("stats", "cmd_stats"),
    ("settings", "cmd_settings"),
    ("stop", "cmd_stop"),
    ("export", "cmd_export"),
    ("cover", "cmd_cover"),
    ("achievements", "cmd_achievements"),
    ("daily", "cmd_daily"),
    ("quote", "cmd_quote"),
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
) -> None:
    if not user.onboarded:
        await state.clear()
        prompt = translator_for(Language.EN).t("welcome_new")
        await message.answer(prompt, reply_markup=language_keyboard())
        return

    if command.args == "new":
        await open_new_story(message, user, translator, state)
        return

    await state.clear()
    name = _display_name(message, user)
    await message.answer(
        translator.t("welcome_back", name=name),
        reply_markup=main_menu(translator),
    )


@router.message(Command("language"))
async def choose_language(message: Message, translator: Translator, state: FSMContext) -> None:
    await state.clear()
    await message.answer(translator.t("choose_language"), reply_markup=language_keyboard())


@router.callback_query(LANG_CALLBACKS)
async def on_language(
    callback: CallbackQuery,
    user: User,
    repository: Repository,
    bot: Bot,
    state: FSMContext,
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

    await state.clear()
    await repository.set_language(user.user_id, language)
    tr = translator_for(language)
    await callback.answer(tr.t("language_set", language=language.native_name))
    await register_commands(bot, language)

    if isinstance(callback.message, Message):
        name = user.first_name or user.username or "friend"
        rendered = tr.t("welcome_back", name=name)
        try:
            await callback.message.edit_text(rendered, reply_markup=main_menu(tr))
        except TelegramBadRequest:
            await callback.message.answer(rendered, reply_markup=main_menu(tr))


async def register_commands(bot: Bot, language: Language) -> None:
    tr = translator_for(language)
    commands = [BotCommand(command=name, description=tr.t(key)) for name, key in _COMMAND_KEYS]
    await bot.set_my_commands(commands, language_code=language.value)


async def register_all_commands(bot: Bot) -> None:
    await bot.set_my_commands(
        [
            BotCommand(command=name, description=translator_for(Language.EN).t(key))
            for name, key in _COMMAND_KEYS
        ]
    )
    for language in Language:
        await register_commands(bot, language)


def _display_name(message: Message, user: User) -> str:
    if message.from_user and message.from_user.first_name:
        return message.from_user.first_name
    return user.first_name or user.username or "friend"
