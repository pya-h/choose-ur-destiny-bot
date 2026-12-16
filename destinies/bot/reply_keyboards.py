"""Persistent reply keyboards that follow the chat: menu, playing or finished."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from functools import cache

from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup

from destinies.bot.i18n import Translator, translator_for
from destinies.bot.session import ChatMode, PlaySession
from destinies.story.models import Language


class ButtonAction(StrEnum):
    NEW = "new"
    RANDOM = "random"
    CONTINUE = "continue"
    STORIES = "stories"
    DAILY = "daily"
    SETTINGS = "settings"
    HELP = "help"
    RECAP = "recap"
    CODEX = "codex"
    END = "end"
    MENU = "menu"
    EXPORT = "export"
    COVER = "cover"


# labels reuse the existing button strings, so every language already has them
_LABELS: Mapping[ButtonAction, tuple[str, str]] = {
    ButtonAction.NEW: ("🆕", "btn_new_story"),
    ButtonAction.RANDOM: ("🎲", "kb_random"),
    ButtonAction.CONTINUE: ("▶️", "btn_continue"),
    ButtonAction.STORIES: ("📚", "btn_my_stories"),
    ButtonAction.DAILY: ("🔥", "daily_title"),
    ButtonAction.SETTINGS: ("⚙️", "btn_settings"),
    ButtonAction.HELP: ("❓", "btn_help"),
    ButtonAction.RECAP: ("📜", "btn_recap"),
    ButtonAction.CODEX: ("📖", "btn_codex"),
    ButtonAction.END: ("🏁", "btn_end_story"),
    ButtonAction.MENU: ("🏠", "kb_menu"),
    ButtonAction.EXPORT: ("📄", "btn_export"),
    ButtonAction.COVER: ("🖼", "cmd_cover"),
}

_LAYOUTS: Mapping[ChatMode, tuple[tuple[ButtonAction, ...], ...]] = {
    ChatMode.MENU: (
        (ButtonAction.NEW, ButtonAction.RANDOM),
        (ButtonAction.CONTINUE, ButtonAction.STORIES),
        (ButtonAction.DAILY, ButtonAction.SETTINGS),
        (ButtonAction.HELP,),
    ),
    ChatMode.PLAYING: (
        (ButtonAction.RECAP, ButtonAction.CODEX),
        (ButtonAction.END, ButtonAction.MENU),
    ),
    ChatMode.FINISHED: (
        (ButtonAction.EXPORT, ButtonAction.COVER),
        (ButtonAction.NEW, ButtonAction.RANDOM),
        (ButtonAction.MENU,),
    ),
}

_MODE_NOTES: Mapping[ChatMode, str] = {
    ChatMode.MENU: "kb_mode_menu",
    ChatMode.PLAYING: "kb_mode_playing",
    ChatMode.FINISHED: "kb_mode_finished",
}


def button_label(translator: Translator, action: ButtonAction) -> str:
    emoji, key = _LABELS[action]
    return f"{emoji} {translator.t(key)}"


def reply_keyboard(translator: Translator, mode: ChatMode) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=button_label(translator, action)) for action in row]
            for row in _LAYOUTS[mode]
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder=(
            translator.t("what_do_you_do") if mode is ChatMode.PLAYING else None
        ),
    )


@cache
def _actions_by_label() -> Mapping[str, ButtonAction]:
    # every language at once: a keyboard sent before a language change stays clickable
    return {
        button_label(translator_for(language), action): action
        for language in Language
        for action in ButtonAction
    }


def button_action(text: str | None) -> ButtonAction | None:
    return None if text is None else _actions_by_label().get(text.strip())


async def answer_in_mode(
    target: Message, translator: Translator, session: PlaySession, mode: ChatMode, text: str
) -> None:
    """Send `text`, attaching the mode's keyboard only when the chat is not showing it yet."""
    if session.chat_mode is mode:
        await target.answer(text)
        return
    await target.answer(text, reply_markup=reply_keyboard(translator, mode))
    session.chat_mode = mode


async def enter_mode(
    target: Message, translator: Translator, session: PlaySession, mode: ChatMode
) -> None:
    """Switch keyboards with a one-line note; silent when the chat is already in `mode`."""
    if session.chat_mode is not mode:
        await answer_in_mode(target, translator, session, mode, translator.t(_MODE_NOTES[mode]))
