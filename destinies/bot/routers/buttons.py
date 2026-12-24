"""Reply-keyboard presses: each label runs the same handler as its command."""

from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from destinies.bot.i18n import Translator
from destinies.bot.reply_keyboards import ButtonAction, button_action
from destinies.bot.routers import daily, export, history, menu, play, settings, story_setup
from destinies.bot.session import DEFAULT_PLAY_CONFIG, PlayConfig, PlaySession
from destinies.db.repository import Repository
from destinies.story.engine import StoryEngine
from destinies.story.models import User

router = Router(name="buttons")


@router.message(F.text.func(button_action).as_("button"))
async def on_button(
    message: Message,
    button: ButtonAction,
    translator: Translator,
    user: User,
    repository: Repository,
    engine: StoryEngine,
    session: PlaySession,
    state: FSMContext,
    bot: Bot,
    play_config: PlayConfig = DEFAULT_PLAY_CONFIG,
    bot_username: str = "",
) -> None:
    match button:
        case ButtonAction.NEW:
            await story_setup.open_new_story(
                message, user, translator, state, bot_username=bot_username
            )
        case ButtonAction.RANDOM:
            await story_setup.open_random_story(
                message,
                translator,
                state,
                preferences=user.preferences,
                repository=repository,
                bot_username=bot_username,
            )
        case ButtonAction.CONTINUE:
            await state.clear()
            await menu.continue_story(message, translator, user, repository, session)
        case ButtonAction.STORIES:
            await history.cmd_stories(message, translator, user, repository, state)
        case ButtonAction.DAILY:
            await daily.cmd_daily(
                message,
                translator,
                user,
                repository,
                engine,
                session,
                bot,
                state,
                play_config,
                bot_username,
            )
        case ButtonAction.SETTINGS:
            await settings.cmd_settings(message, translator, user, state)
        case ButtonAction.HELP:
            await menu.cmd_help(message, translator, state)
        case ButtonAction.RECAP:
            await play.send_recap(message, translator, user, repository, engine)
        case ButtonAction.CODEX:
            await play.cmd_codex(message, translator, user, repository, state)
        case ButtonAction.END:
            await play.cmd_stop(message, translator, state, session)
        case ButtonAction.MENU:
            await menu.cmd_menu(message, translator, state, session)
        case ButtonAction.EXPORT:
            await export.cmd_export(message, translator, user, repository, state)
        case ButtonAction.COVER:
            await export.cmd_cover(message, translator, user, repository, state)
