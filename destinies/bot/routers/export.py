"""Per-story export: PDF, EPUB, Markdown, TXT; sanitized filenames; size shown."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from destinies.bot.callbacks import decode, encode
from destinies.bot.i18n import Translator
from destinies.db.repository import Repository
from destinies.export.cover import render_cover_png
from destinies.export.epub import render_epub_async
from destinies.export.pdf import PdfUnavailableError, render_story_pdf
from destinies.export.quote_card import QuoteCardStyle, render_quote_card
from destinies.export.text import render_markdown, render_txt
from destinies.story.models import ExportFormat, Story, Turn, TurnKind, User
from destinies.story.text import has_control_characters

logger = logging.getLogger(__name__)

router = Router(name="export")

# callback value meaning "the user's saved export format", resolved when pressed
PREFERRED_EXPORT = "pref"

_QUOTE_CHOICES = 8
_MAX_QUOTE_PASSAGE = 600
_QUOTE_KINDS = {TurnKind.NARRATOR, TurnKind.OPENING}

_EXTENSIONS: Mapping[ExportFormat, str] = {
    ExportFormat.PDF: "pdf",
    ExportFormat.EPUB: "epub",
    ExportFormat.MARKDOWN: "md",
    ExportFormat.TXT: "txt",
}


# letters and digits of any script survive; zwnj keeps persian compound words whole
_FILENAME_UNSAFE = re.compile(r"[^\w\u200c]+")
_MAX_SLUG_LENGTH = 60


def sanitized_filename(story_title: str, extension: str, story_id: str) -> str:
    slug = _FILENAME_UNSAFE.sub("-", story_title.strip()).lower()[:_MAX_SLUG_LENGTH]
    base = slug.strip("-_\u200c") or "story"
    return f"{base}-{story_id[:8]}.{extension}"


def export_keyboard(
    translator: Translator, story_id: str, *, exclude: ExportFormat | None = None
) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(
            text=translator.t(f"export_format_{export_format.value}"),
            callback_data=encode("story_export", export_format.value, story_id),
        )
        for export_format in ExportFormat
        if export_format is not exclude
    ]
    rows = [buttons[index : index + 2] for index in range(0, len(buttons), 2)]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _format_size(size: int) -> str:
    if size < 1_024:
        return f"{size} B"
    if size < 1_024 * 1_024:
        return f"{size / 1_024:.1f} KB"
    return f"{size / (1_024 * 1_024):.1f} MB"


async def _render(
    export_format: ExportFormat, story: Story, turns: list[Turn], display_name: str | None
) -> bytes:
    match export_format:
        case ExportFormat.PDF:
            return await render_story_pdf(story, turns, display_name=display_name)
        case ExportFormat.EPUB:
            return await render_epub_async(story, turns, display_name=display_name)
        case ExportFormat.MARKDOWN:
            return render_markdown(story, turns, display_name=display_name).encode("utf-8")
        case ExportFormat.TXT:
            return render_txt(story, turns, display_name=display_name).encode("utf-8")


async def _send_export(
    target: Message,
    bot: Bot,
    translator: Translator,
    repository: Repository,
    user_id: int,
    story_id: str,
    export_format: ExportFormat,
    display_name: str | None,
) -> None:
    story = await repository.get_story(user_id, story_id)
    if story is None:
        await target.answer(translator.t("story_not_found"))
        return
    turns = list(await repository.all_turns(story.id))
    try:
        payload = await _render(export_format, story, turns, display_name)
    except PdfUnavailableError:
        logger.warning(
            "pdf export unavailable",
            extra={"event": "pdf_unavailable", "story_id": story.id},
            exc_info=True,
        )
        await target.answer(
            translator.t("export_pdf_unavailable"),
            reply_markup=export_keyboard(translator, story.id, exclude=ExportFormat.PDF),
        )
        return
    document = BufferedInputFile(
        payload, filename=sanitized_filename(story.title, _EXTENSIONS[export_format], story.id)
    )
    await bot.send_document(chat_id=target.chat.id, document=document)
    await target.answer(translator.t("export_sent_size", size=_format_size(len(payload))))


async def _pick_story(repository: Repository, user_id: int) -> Story | None:
    story = await repository.get_active_story(user_id)
    if story is not None:
        return story
    stories = await repository.list_stories(user_id, 1)
    return stories[0] if stories else None


@router.message(Command("export"))
async def cmd_export(
    message: Message, translator: Translator, user: User, repository: Repository, state: FSMContext
) -> None:
    await state.clear()
    story = await _pick_story(repository, user.user_id)
    if story is None:
        await message.answer(translator.t("no_active_story"))
        return
    await message.answer(
        translator.t("settings_export_format"), reply_markup=export_keyboard(translator, story.id)
    )


@router.callback_query(F.data.startswith("1.story_export."))
async def on_story_export(
    callback: CallbackQuery, translator: Translator, user: User, repository: Repository, bot: Bot
) -> None:
    parsed = decode(callback.data or "")
    if parsed is None or len(parsed.parts) < 2 or not isinstance(callback.message, Message):
        await callback.answer(translator.t("ns_stale"))
        return
    format_part, story_id = parsed.parts[0], parsed.parts[1]
    if format_part == PREFERRED_EXPORT:
        export_format = user.preferences.export_format
    else:
        try:
            export_format = ExportFormat(format_part)
        except ValueError:
            await callback.answer(translator.t("ns_stale"))
            return
    await callback.answer()
    await _send_export(
        callback.message,
        bot,
        translator,
        repository,
        user.user_id,
        story_id,
        export_format,
        user.username or user.first_name,
    )


@router.message(Command("cover"))
async def cmd_cover(
    message: Message, translator: Translator, user: User, repository: Repository, state: FSMContext
) -> None:
    await state.clear()
    story = await _pick_story(repository, user.user_id)
    if story is None:
        await message.answer(translator.t("no_active_story"))
        return
    png = await asyncio.to_thread(
        render_cover_png, story, display_name=user.username or user.first_name
    )
    document = BufferedInputFile(png, filename=sanitized_filename(story.title, "png", story.id))
    await message.answer_document(
        document, caption=translator.t("export_sent_size", size=_format_size(len(png)))
    )


@router.message(Command("quote"))
async def cmd_quote(
    message: Message,
    translator: Translator,
    user: User,
    repository: Repository,
    state: FSMContext,
    command: CommandObject,
) -> None:
    await state.clear()
    story = await _pick_story(repository, user.user_id)
    if story is None:
        await message.answer(translator.t("no_active_story"))
        return

    display_name = user.username or user.first_name
    args = (command.args or "").strip()

    if args:
        if has_control_characters(args):
            await message.answer(translator.t("action_invalid"))
            return
        await _send_quote_card(message, translator, story, args[:_MAX_QUOTE_PASSAGE], display_name)
        return

    narrator = await repository.recent_narrator(story.id, _QUOTE_CHOICES)
    if not narrator:
        await message.answer(translator.t("recap_empty"))
        return
    buttons = [
        InlineKeyboardButton(
            text=_excerpt(turn.text, 48),
            callback_data=encode("quote", "pick", story.id, str(turn.id)),
        )
        for turn in narrator
    ]
    await message.answer(
        translator.t("quote_pick"),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[button] for button in buttons]),
    )


@router.callback_query(F.data.startswith("1.quote."))
async def on_quote_pick(
    callback: CallbackQuery, translator: Translator, user: User, repository: Repository
) -> None:
    await callback.answer()
    if not isinstance(callback.message, Message):
        return
    parsed = decode(callback.data or "")
    if parsed is None or parsed.part != "pick" or len(parsed.parts) < 3:
        await callback.message.answer(translator.t("ns_stale"))
        return
    story_id = parsed.parts[1]
    try:
        turn_id = int(parsed.parts[2])
    except ValueError:
        await callback.message.answer(translator.t("ns_stale"))
        return
    story = await repository.get_story(user.user_id, story_id)
    if story is None:
        await callback.message.answer(translator.t("story_not_found"))
        return
    turns = await repository.all_turns(story.id)
    match = next((turn for turn in turns if turn.id == turn_id and turn.kind in _QUOTE_KINDS), None)
    if match is None:
        await callback.message.answer(translator.t("ns_stale"))
        return
    await _send_quote_card(
        callback.message,
        translator,
        story,
        match.text[:_MAX_QUOTE_PASSAGE],
        user.username or user.first_name,
    )


async def _send_quote_card(
    target: Message,
    translator: Translator,
    story: Story,
    passage: str,
    display_name: str | None,
) -> None:
    style = QuoteCardStyle(
        language=story.language,
        title=story.title,
        attribution=(display_name or "").strip(),
        seed=story.cover_seed,
    )
    payload = await asyncio.to_thread(render_quote_card, passage, style=style)
    document = BufferedInputFile(payload, filename=sanitized_filename(story.title, "png", story.id))
    await target.answer_document(
        document, caption=translator.t("export_sent_size", size=_format_size(len(payload)))
    )


def _excerpt(text: str, limit: int) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1].rstrip() + "…"
