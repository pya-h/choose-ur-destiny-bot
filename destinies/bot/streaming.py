"""Sentence-paced Telegram stream renderers for drafts, edits, and final-only output."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import InlineKeyboardMarkup

from destinies.bot.flood import with_flood_retry as _retry
from destinies.bot.session import DraftSupportRegistry, PreviewUpdatePacer
from destinies.story.models import StreamMode

logger = logging.getLogger(__name__)

MAX_TELEGRAM_CHARS: int = 4_096
_PLACEHOLDER = "…"
_TYPING_INTERVAL = 4.0
_FLUSH_POLL_INTERVAL = 0.1
_SENTENCE_ENDS = frozenset(".!?…؟\u06d4")
_CLOSERS = frozenset("\"'\u201d\u2019\u00bb)]}\uff09\u3011")
_ABBREVIATIONS = frozenset(
    {"dr", "e.g", "etc", "i.e", "jr", "mr", "mrs", "ms", "prof", "sr", "st", "vs"}
)


class DraftUnavailableError(Exception):
    pass


class TelegramTransport(Protocol):
    async def send_text(
        self, chat_id: int, text: str, reply_markup: InlineKeyboardMarkup | None = None
    ) -> int: ...

    async def edit_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> None: ...

    async def send_draft(
        self, chat_id: int, draft_id: int, text: str, *, can_stop: bool
    ) -> None: ...

    async def send_typing(self, chat_id: int) -> None: ...

    async def delete_message(self, chat_id: int, message_id: int) -> None: ...


class StreamRenderer(Protocol):
    async def start(self) -> None: ...

    async def update(self, text: str) -> None: ...

    async def finalize(self, text: str, reply_markup: InlineKeyboardMarkup | None) -> None: ...

    async def discard(self) -> None: ...


@dataclass(frozen=True, slots=True)
class StreamConfig:
    mode: StreamMode = StreamMode.LIVE
    is_private: bool = True
    sentence_count: int = 2
    min_interval: float = 1.0
    max_interval: float = 3.0

    def __post_init__(self) -> None:
        if self.sentence_count < 1:
            raise ValueError("stream sentence count must be positive")
        if self.min_interval <= 0 or self.max_interval < self.min_interval:
            raise ValueError("stream intervals must be positive and max must be at least min")


DEFAULT_STREAM_CONFIG: StreamConfig = StreamConfig()


@dataclass(slots=True)
class StreamRuntime:
    draft_support: DraftSupportRegistry = field(default_factory=DraftSupportRegistry)
    preview_pacer: PreviewUpdatePacer = field(default_factory=PreviewUpdatePacer)
    on_draft_id_change: Callable[[int | None], None] | None = None
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep


@dataclass(slots=True)
class StreamBuffer:
    text: str = ""
    last_update_at: float = 0.0
    flushed_chars: int = 0

    def append(self, chunk: str) -> None:
        self.text += chunk

    def ready(
        self,
        now: float,
        *,
        sentence_count: int,
        min_interval: float,
        max_interval: float,
    ) -> bool:
        if len(self.text) == self.flushed_chars:
            return False
        elapsed = now - self.last_update_at
        complete = count_complete_sentences(self.text[self.flushed_chars :])
        return (elapsed >= min_interval and complete >= sentence_count) or elapsed >= max_interval

    def mark_flushed(self, now: float) -> None:
        self.flushed_chars = len(self.text)
        self.last_update_at = now


def count_complete_sentences(text: str) -> int:
    count = 0
    index = 0
    while index < len(text):
        if text[index] not in _SENTENCE_ENDS:
            index += 1
            continue
        if text[index] == "." and _is_abbreviation_period(text, index):
            index += 1
            continue
        end = index + 1
        while end < len(text) and text[end] in _CLOSERS:
            end += 1
        if end == len(text) or text[end].isspace():
            count += 1
            index = end
        else:
            index += 1
    return count


def _is_abbreviation_period(text: str, index: int) -> bool:
    before = text[index - 1] if index else ""
    after = text[index + 1] if index + 1 < len(text) else ""
    if before.isdigit() and after.isdigit():
        return True
    start = index
    while start > 0 and (text[start - 1].isalpha() or text[start - 1] == "."):
        start -= 1
    return text[start:index].lower() in _ABBREVIATIONS


class AiogramTransport:
    def __init__(self, bot: Bot) -> None:
        self._bot = bot

    async def send_text(
        self, chat_id: int, text: str, reply_markup: InlineKeyboardMarkup | None = None
    ) -> int:
        message = await _retry(
            lambda: self._bot.send_message(
                chat_id=chat_id, text=text, reply_markup=reply_markup, parse_mode=None
            )
        )
        return message.message_id

    async def edit_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> None:
        await _retry(
            lambda: self._bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                text=text,
                reply_markup=reply_markup,
                parse_mode=None,
            )
        )

    async def send_draft(self, chat_id: int, draft_id: int, text: str, *, can_stop: bool) -> None:
        try:
            await _retry(
                lambda: self._bot.send_message_draft(
                    chat_id=chat_id,
                    draft_id=draft_id,
                    text=text,
                    parse_mode=None,
                    can_stop=can_stop,
                )
            )
        except TelegramAPIError as error:
            if _is_draft_unavailable(error):
                raise DraftUnavailableError from error
            raise

    async def send_typing(self, chat_id: int) -> None:
        await self._bot.send_chat_action(chat_id=chat_id, action="typing")

    async def delete_message(self, chat_id: int, message_id: int) -> None:
        await _retry(lambda: self._bot.delete_message(chat_id=chat_id, message_id=message_id))


class DraftRenderer:
    def __init__(self, chat_id: int, transport: TelegramTransport) -> None:
        self.chat_id = chat_id
        self.transport = transport
        self._draft_ids = [_new_draft_id()]
        self._finalized_parts = 0

    @property
    def active_draft_id(self) -> int:
        return self._draft_ids[self._finalized_parts]

    async def start(self) -> None:
        await self.transport.send_draft(self.chat_id, self._draft_ids[0], "", can_stop=True)

    async def update(self, text: str) -> None:
        chunks = render_chunks(text)
        if not chunks:
            await self.transport.send_draft(
                self.chat_id, self._draft_ids[self._finalized_parts], "", can_stop=True
            )
            return
        while self._finalized_parts < len(chunks) - 1:
            await self.transport.send_text(self.chat_id, chunks[self._finalized_parts])
            self._finalized_parts += 1
        while len(self._draft_ids) <= self._finalized_parts:
            self._draft_ids.append(_new_draft_id())
        await self.transport.send_draft(
            self.chat_id,
            self._draft_ids[self._finalized_parts],
            chunks[-1],
            can_stop=True,
        )

    async def finalize(self, text: str, reply_markup: InlineKeyboardMarkup | None) -> None:
        chunks = render_chunks(text) or [_PLACEHOLDER]
        for index in range(self._finalized_parts, len(chunks)):
            markup = reply_markup if index == len(chunks) - 1 else None
            await self.transport.send_text(self.chat_id, chunks[index], markup)

    async def discard(self) -> None:
        return


class EditRenderer:
    def __init__(self, chat_id: int, transport: TelegramTransport) -> None:
        self.chat_id = chat_id
        self.transport = transport
        self._message_ids: list[int] = []
        self._rendered: list[str] = []

    async def start(self) -> None:
        message_id = await self.transport.send_text(self.chat_id, _PLACEHOLDER)
        self._message_ids.append(message_id)
        self._rendered.append(_PLACEHOLDER)

    async def update(self, text: str) -> None:
        await self._render(text, None)

    async def finalize(self, text: str, reply_markup: InlineKeyboardMarkup | None) -> None:
        await self._render(text or _PLACEHOLDER, reply_markup)

    async def _render(self, text: str, reply_markup: InlineKeyboardMarkup | None) -> None:
        chunks = render_chunks(text) or [_PLACEHOLDER]
        for index, chunk in enumerate(chunks):
            markup = reply_markup if index == len(chunks) - 1 else None
            if index < len(self._message_ids):
                if self._rendered[index] == chunk and markup is None:
                    continue
                await _retry(
                    lambda chunk=chunk, index=index, markup=markup: _safe_edit(
                        self.transport, self.chat_id, self._message_ids[index], chunk, markup
                    )
                )
                self._rendered[index] = chunk
            else:
                message_id = await self.transport.send_text(self.chat_id, chunk, markup)
                self._message_ids.append(message_id)
                self._rendered.append(chunk)
        if len(self._message_ids) > len(chunks):
            extra_ids = self._message_ids[len(chunks) :]
            del self._message_ids[len(chunks) :]
            del self._rendered[len(chunks) :]
            for message_id in extra_ids:
                await _safe_delete(self.transport, self.chat_id, message_id)

    async def discard(self) -> None:
        message_ids = tuple(self._message_ids)
        self._message_ids.clear()
        self._rendered.clear()
        for message_id in message_ids:
            await _safe_delete(self.transport, self.chat_id, message_id)


class OffRenderer:
    def __init__(self, chat_id: int, transport: TelegramTransport) -> None:
        self.chat_id = chat_id
        self.transport = transport

    async def start(self) -> None:
        return

    async def update(self, text: str) -> None:
        return

    async def finalize(self, text: str, reply_markup: InlineKeyboardMarkup | None) -> None:
        chunks = render_chunks(text) or [_PLACEHOLDER]
        for index, chunk in enumerate(chunks):
            markup = reply_markup if index == len(chunks) - 1 else None
            await self.transport.send_text(self.chat_id, chunk, markup)

    async def discard(self) -> None:
        return


class StreamingMessage:
    def __init__(
        self,
        *,
        chat_id: int,
        transport: TelegramTransport,
        config: StreamConfig = DEFAULT_STREAM_CONFIG,
        runtime: StreamRuntime | None = None,
    ) -> None:
        runtime = runtime if runtime is not None else StreamRuntime()
        self.chat_id = chat_id
        self.transport = transport
        self.config = config
        self.runtime = runtime
        self.buffer = StreamBuffer(last_update_at=runtime.clock())
        self._renderer = self._make_renderer()
        self._flusher: asyncio.Task[None] | None = None
        self._typing: asyncio.Task[None] | None = None
        self._closed = False
        self._preview_failed = False
        self._status_text: str | None = None

    @property
    def active_draft_id(self) -> int | None:
        if isinstance(self._renderer, DraftRenderer):
            return self._renderer.active_draft_id
        return None

    async def start(self) -> None:
        try:
            await self._renderer.start()
        except DraftUnavailableError:
            await self._switch_to_edit()
        self._notify_draft_id_change(self.active_draft_id)
        self._flusher = asyncio.create_task(self._flush_loop())
        self._typing = asyncio.create_task(self._typing_loop())

    async def feed(self, chunk: str) -> None:
        self.buffer.append(chunk)

    async def status(self, text: str) -> None:
        """Show a temporary waiting status in the preview without touching the prose buffer."""
        if (
            self._closed
            or self.buffer.text
            or self._status_text == text
            or isinstance(self._renderer, OffRenderer)
        ):
            return
        self._status_text = text
        try:
            await self.runtime.preview_pacer.wait(self.chat_id)
            if self._closed or self.buffer.text:
                return
            await self._renderer.update(text)
        except DraftUnavailableError:
            await self._switch_to_edit()
            if not isinstance(self._renderer, OffRenderer):
                try:
                    await self._renderer.update(text)
                except TelegramAPIError:
                    await self._disable_preview()
        except TelegramAPIError:
            await self._disable_preview()
        self._notify_draft_id_change(self.active_draft_id)

    async def flush(self) -> None:
        if self._closed or len(self.buffer.text) == self.buffer.flushed_chars:
            return
        self._status_text = None
        try:
            await self.runtime.preview_pacer.wait(self.chat_id)
            await self._renderer.update(self.buffer.text)
        except DraftUnavailableError:
            await self._switch_to_edit()
        except TelegramAPIError:
            await self._disable_preview()
        self._notify_draft_id_change(self.active_draft_id)
        self.buffer.mark_flushed(self.runtime.clock())

    async def finalize(
        self,
        *,
        final_text: str | None = None,
        footer: str | None = None,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> None:
        if self._closed:
            return
        self._closed = True
        self._status_text = None
        self._notify_draft_id_change(None)
        await self._cancel_background_tasks()
        body = self.buffer.text if final_text is None else final_text
        if footer:
            body = f"{body}\n\n{footer}" if body else footer
        try:
            await self._renderer.finalize(body, reply_markup)
        except TelegramAPIError:
            if not isinstance(self._renderer, EditRenderer):
                raise
            await self._disable_preview()
            await self._renderer.finalize(body, reply_markup)

    async def _cancel_background_tasks(self) -> None:
        tasks = [task for task in (self._flusher, self._typing) if task is not None]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _flush_loop(self) -> None:
        try:
            while not self._closed:
                await self.runtime.sleep(_FLUSH_POLL_INTERVAL)
                if self.buffer.ready(
                    self.runtime.clock(),
                    sentence_count=self.config.sentence_count,
                    min_interval=self.config.min_interval,
                    max_interval=self.config.max_interval,
                ):
                    await self.flush()
        except asyncio.CancelledError:
            return

    async def _typing_loop(self) -> None:
        try:
            while not self._closed:
                await self.runtime.sleep(_TYPING_INTERVAL)
                if self._closed:
                    return
                try:
                    await self.transport.send_typing(self.chat_id)
                except TelegramAPIError:
                    logger.warning("typing heartbeat failed", extra={"event": "typing_failed"})
        except asyncio.CancelledError:
            return

    def _make_renderer(self) -> StreamRenderer:
        if self.config.mode is StreamMode.OFF:
            return OffRenderer(self.chat_id, self.transport)
        if (
            self.config.mode is StreamMode.LIVE
            and self.config.is_private
            and not self.runtime.draft_support.is_unsupported(self.chat_id)
        ):
            return DraftRenderer(self.chat_id, self.transport)
        return EditRenderer(self.chat_id, self.transport)

    async def _switch_to_edit(self) -> None:
        if not isinstance(self._renderer, DraftRenderer):
            return
        first_fallback = self.runtime.draft_support.mark_unsupported(self.chat_id)
        if first_fallback:
            logger.warning(
                "live drafts unavailable; using message edits",
                extra={"event": "draft_fallback", "chat_id": self.chat_id},
            )
        self._renderer = EditRenderer(self.chat_id, self.transport)
        try:
            await self._renderer.start()
            if self.buffer.text:
                await self._renderer.update(self.buffer.text)
                self.buffer.mark_flushed(self.runtime.clock())
        except TelegramAPIError:
            await self._disable_preview()

    async def _disable_preview(self) -> None:
        if self._preview_failed:
            return
        self._preview_failed = True
        logger.warning(
            "stream preview failed; final message will be sent once",
            extra={"event": "stream_preview_failed", "chat_id": self.chat_id},
        )
        renderer = self._renderer
        self._renderer = OffRenderer(self.chat_id, self.transport)
        self._notify_draft_id_change(None)
        try:
            await renderer.discard()
        except TelegramAPIError:
            logger.warning(
                "stream preview could not be removed",
                extra={"event": "stream_preview_cleanup_failed", "chat_id": self.chat_id},
            )

    def _notify_draft_id_change(self, draft_id: int | None) -> None:
        if self.runtime.on_draft_id_change is not None:
            self.runtime.on_draft_id_change(draft_id)


def _new_draft_id() -> int:
    return secrets.randbelow(2_147_483_646) + 1


def _is_draft_unavailable(error: TelegramAPIError) -> bool:
    message = error.message.lower()
    return any(
        marker in message
        for marker in (
            "method not found",
            "method is not available",
            "not available for this chat",
            "chat is not private",
            "only private chats",
            "not supported",
        )
    )


def render_chunks(body: str, *, max_len: int = MAX_TELEGRAM_CHARS) -> list[str]:
    if not body.strip():
        return []
    return [chunk for chunk in _split(body, max_len) if chunk.strip()]


def telegram_length(text: str) -> int:
    """Telegram counts message length in UTF-16 code units, so astral chars cost two."""
    return len(text.encode("utf-16-le")) // 2


def _fitting_prefix(text: str, max_len: int) -> int:
    used = 0
    for index, char in enumerate(text):
        used += 2 if ord(char) > 0xFFFF else 1
        if used > max_len:
            return index
    return len(text)


def _split(text: str, max_len: int) -> list[str]:
    if telegram_length(text) <= max_len:
        return [text] if text.strip() else []
    chunks: list[str] = []
    remaining = text
    while telegram_length(remaining) > max_len:
        window = remaining[: _fitting_prefix(remaining, max_len)]
        cut = window.rfind("\n\n")
        if cut == -1:
            cut = window.rfind("\n")
        if cut == -1:
            cut = window.rfind(" ")
        if cut <= 0:
            cut = len(window)
        piece = remaining[:cut].rstrip()
        if piece.strip():
            chunks.append(piece)
        remaining = remaining[cut:].lstrip()
    if remaining.strip():
        chunks.append(remaining)
    return chunks


async def _safe_edit(
    transport: TelegramTransport,
    chat_id: int,
    message_id: int,
    text: str,
    reply_markup: InlineKeyboardMarkup | None,
) -> None:
    try:
        await transport.edit_text(chat_id, message_id, text, reply_markup)
    except TelegramBadRequest as error:
        if "not modified" not in error.message.lower():
            raise


async def _safe_delete(transport: TelegramTransport, chat_id: int, message_id: int) -> None:
    try:
        await transport.delete_message(chat_id, message_id)
    except TelegramBadRequest:
        return
