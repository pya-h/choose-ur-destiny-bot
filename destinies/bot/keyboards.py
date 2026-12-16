"""Inline keyboard builders."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from destinies.bot.callbacks import encode
from destinies.bot.i18n import Translator
from destinies.story.models import Language

_MENU_ROWS = (
    ("btn_new_story", "menu.new"),
    ("kb_random", "menu.random"),
    ("btn_continue", "menu.continue"),
    ("btn_my_stories", "menu.stories"),
    ("btn_settings", "menu.settings"),
    ("btn_help", "menu.help"),
    ("btn_about", "menu.about"),
)


def language_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=language.native_name, callback_data=encode("lang", language.value)
                )
            ]
            for language in Language
        ]
    )


def main_menu(translator: Translator) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(text=translator.t(label), callback_data=encode(*action.split(".")))
        for label, action in _MENU_ROWS
    ]
    rows = [buttons[index : index + 2] for index in range(0, len(buttons), 2)]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def back_to_menu(translator: Translator) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translator.t("btn_back"), callback_data=encode("menu", "home")
                )
            ]
        ]
    )
