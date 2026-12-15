"""Main menu, help and about."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from destinies.bot.callbacks import decode
from destinies.bot.i18n import Translator
from destinies.bot.keyboards import back_to_menu, main_menu
from destinies.bot.routers.history import show_stories
from destinies.bot.routers.story_setup import open_new_story
from destinies.db.repository import Repository
from destinies.story.context import narrator_texts
from destinies.story.models import User
from destinies.timeutil import utc_now

router = Router(name="menu")

MENU_CALLBACKS = F.data.startswith("1.menu.")


async def render_menu(target: Message, translator: Translator) -> None:
    await target.answer(translator.t("menu_title"), reply_markup=main_menu(translator))


@router.message(Command("menu"))
async def cmd_menu(message: Message, translator: Translator, state: FSMContext) -> None:
    await state.clear()
    await render_menu(message, translator)


@router.message(Command("continue"))
async def cmd_continue(
    message: Message,
    translator: Translator,
    user: User,
    repository: Repository,
    state: FSMContext,
) -> None:
    await state.clear()
    await _continue(message, translator, user, repository)


@router.message(Command("help"))
async def cmd_help(message: Message, translator: Translator, state: FSMContext) -> None:
    await state.clear()
    await message.answer(translator.t("help_text"), reply_markup=back_to_menu(translator))


@router.message(Command("about"))
async def cmd_about(message: Message, translator: Translator, state: FSMContext) -> None:
    await state.clear()
    await message.answer(translator.t("about_text"), reply_markup=back_to_menu(translator))


@router.callback_query(MENU_CALLBACKS)
async def on_menu(
    callback: CallbackQuery,
    translator: Translator,
    user: User,
    repository: Repository,
    state: FSMContext,
) -> None:
    parsed = decode(callback.data or "")
    await callback.answer()
    if parsed is None or not isinstance(callback.message, Message):
        return
    await state.clear()

    target = callback.message
    if parsed.part in {"home", ""}:
        await render_menu(target, translator)
    elif parsed.part == "new":
        await open_new_story(target, user, translator, state)
    elif parsed.part == "help":
        await target.answer(translator.t("help_text"), reply_markup=back_to_menu(translator))
    elif parsed.part == "about":
        await target.answer(translator.t("about_text"), reply_markup=back_to_menu(translator))
    elif parsed.part == "stories":
        await show_stories(target, translator, user, repository)
    elif parsed.part == "continue":
        story_id = parsed.parts[1] if len(parsed.parts) > 1 else None
        await _continue(target, translator, user, repository, story_id)


async def _continue(
    target: Message,
    translator: Translator,
    user: User,
    repository: Repository,
    story_id: str | None = None,
) -> None:
    story = None
    if story_id is not None:
        story = await repository.get_story(user.user_id, story_id)
    if story is not None:
        # resuming an older active story must make it the one new actions reach
        await repository.touch_story(user.user_id, story.id, updated_at=utc_now())
    else:
        story = await repository.get_active_story(user.user_id)
    if story is None:
        await target.answer(translator.t("no_active_story"), reply_markup=main_menu(translator))
        return
    turns = await repository.recent_narrator(story.id, 3)
    beats = narrator_texts(turns, 3)
    lines = [translator.t("recap_title"), story.title]
    if story.synopsis:
        lines.append(translator.t("recap_synopsis", synopsis=story.synopsis))
    lines.extend(beats)
    await target.answer("\n\n".join(lines), reply_markup=main_menu(translator))
