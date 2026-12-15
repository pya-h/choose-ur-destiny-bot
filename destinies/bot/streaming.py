"""One placeholder message, throttled edits, safe splits and finalization."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Message

from destinies.bot.flood import with_flood_retry as _retry

logger = logging.getLogger(__name__)

MAX_TELEGRAM_CHARS = 4_096
_CURSOR = "|"
_PLACEHOLDER = "…"
_TYPING_INTERVAL = 4.0
_SAFE_TAIL = (" ", "\n", ".", "!", "?", "…", ",", ";", ":", "،", "؛", "؟", "-")


class TelegramTransport(Protocol):
    async def send_text(self, chat_id: int, text: str) -> int: ...

    async def edit_text(self, chat_id: int, message_id: int, text: str) -> None: ...

    async def send_typing(self, chat_id: int) -> None: ...

    async def delete_message(self, chat_id: int, message_id: int) -> None: ...


async def _safe_delete(transport: TelegramTransport, chat_id: int, message_id: int) -> None:
    try:
        await transport.delete_message(chat_id, message_id)
    except TelegramBadRequest:
        return  # already gone or cannot be removed; leave it rather than failing the render


class AiogramTransport:
    def __init__(self, bot: Bot) -> None:
        self._bot = bot

    async def send_text(self, chat_id: int, text: str) -> int:
        message = await _retry(lambda: _send(self._bot, chat_id, text))
        return message.message_id

    async def edit_text(self, chat_id: int, message_id: int, text: str) -> None:
        await _retry(lambda: _edit(self._bot, chat_id, message_id, text))

    async def send_typing(self, chat_id: int) -> None:
        await _send_typing(self._bot, chat_id)

    async def delete_message(self, chat_id: int, message_id: int) -> None:
        await _retry(lambda: _delete(self._bot, chat_id, message_id))


async def _send(bot: Bot, chat_id: int, text: str) -> Message:
    return await bot.send_message(chat_id=chat_id, text=text)


async def _edit(bot: Bot, chat_id: int, message_id: int, text: str) -> None:
    await bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=text)


async def _send_typing(bot: Bot, chat_id: int) -> None:
    await bot.send_chat_action(chat_id=chat_id, action="typing")


async def _delete(bot: Bot, chat_id: int, message_id: int) -> None:
    await bot.delete_message(chat_id=chat_id, message_id=message_id)


def _is_not_modified(error: TelegramBadRequest) -> bool:
    return "not modified" in error.message.lower()


@dataclass
class StreamingMessage:
    chat_id: int
    transport: TelegramTransport
    min_chars: int = 48
    interval: float = 1.2
    enabled: bool = True
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    clock: Callable[[], float] = time.monotonic

    _message_ids: list[int] = field(default_factory=list[int])
    _rendered: list[str] = field(default_factory=list[str])
    _text: str = ""
    _dirty: bool = False
    _last_flush: float = 0.0
    _last_rendered_len: int = 0
    _flusher: asyncio.Task[None] | None = None
    _typing: asyncio.Task[None] | None = None
    _closed: bool = False
    _render_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def __aenter__(self) -> StreamingMessage:
        await self.start()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.finalize()

    async def start(self) -> None:
        if not self.enabled:
            return
        message_id = await _retry(lambda: self.transport.send_text(self.chat_id, _PLACEHOLDER))
        self._message_ids.append(message_id)
        self._rendered.append(_PLACEHOLDER)
        self._last_flush = self.clock()
        self._flusher = asyncio.create_task(self._flush_loop())
        self._typing = asyncio.create_task(self._typing_loop())

    async def feed(self, chunk: str) -> None:
        if not chunk:
            return
        if not self.enabled:
            self._text += chunk
            return
        self._text += chunk
        self._dirty = True
        if (
            _at_safe_boundary(self._text)
            or len(self._text) - self._last_rendered_len >= self.min_chars
        ) and self.clock() - self._last_flush >= self.interval:
            await self.flush(with_cursor=True)

    async def flush(self, *, with_cursor: bool = True) -> None:
        if not self.enabled:
            return
        if not self._message_ids:
            await self.start()
        if not self._dirty and self._rendered:
            return
        await self._render(with_cursor=with_cursor)
        self._dirty = False
        self._last_flush = self.clock()
        self._last_rendered_len = len(self._text)

    async def finalize(self, footer: str | None = None) -> None:
        if self._closed:
            return
        self._closed = True
        for task in (self._flusher, self._typing):
            if task is not None:
                task.cancel()
        if self._flusher is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await self._flusher
        if self._typing is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await self._typing

        body = self._text
        if footer:
            body = f"{body}\n\n{footer}" if body else footer

        if not self.enabled:
            if body:
                for chunk in render_chunks(body, cursor=False):
                    await _retry(lambda chunk=chunk: self.transport.send_text(self.chat_id, chunk))
            return
        if not self._message_ids:
            await self.start()
            # start() sends a placeholder; still render final below
        if not body:
            body = _PLACEHOLDER
        await self._render(with_cursor=False, body=body)

    async def _render(self, *, with_cursor: bool, body: str | None = None) -> None:
        async with self._render_lock:
            rendered = [
                chunk
                for chunk in render_chunks(
                    body if body is not None else self._text, cursor=with_cursor
                )
                if chunk
            ]
            if not rendered:
                # remove any previously rendered content
                extra_ids = list(self._message_ids)
                self._message_ids.clear()
                self._rendered.clear()
                for message_id in extra_ids[1:] if extra_ids else []:
                    await _safe_delete(self.transport, self.chat_id, message_id)
                if extra_ids:
                    await _safe_edit(self.transport, self.chat_id, extra_ids[0], _PLACEHOLDER)
                return
            for index, chunk in enumerate(rendered):
                if index < len(self._message_ids):
                    if self._rendered[index] == chunk:
                        continue
                    await _retry(
                        lambda chunk=chunk, index=index: _safe_edit(
                            self.transport, self.chat_id, self._message_ids[index], chunk
                        )
                    )
                    self._rendered[index] = chunk
                else:
                    message_id_result = await _retry(
                        lambda chunk=chunk: self.transport.send_text(self.chat_id, chunk)
                    )
                    self._message_ids.append(message_id_result)
                    self._rendered.append(chunk)
            if len(self._message_ids) > len(rendered):
                extra_ids = self._message_ids[len(rendered) :]
                del self._message_ids[len(rendered) :]
                del self._rendered[len(rendered) :]
                for message_id in extra_ids:
                    await _safe_delete(self.transport, self.chat_id, message_id)

    async def _flush_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(self.interval / 2)
                if self._closed:
                    return
                if not self._dirty:
                    continue
                ready_chars = len(self._text) - self._last_rendered_len >= self.min_chars
                ready_time = self.clock() - self._last_flush >= self.interval
                if (
                    ((ready_chars or ready_time) and _at_safe_boundary(self._text))
                    or ready_chars
                    or ready_time
                ):
                    await self.flush(with_cursor=True)
        except asyncio.CancelledError:
            return

    async def _typing_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(_TYPING_INTERVAL)
                if self._closed:
                    return
                try:
                    await self.transport.send_typing(self.chat_id)
                except Exception:
                    logger.warning("typing heartbeat failed", extra={"event": "typing_failed"})
        except asyncio.CancelledError:
            return


def render_chunks(
    body: str, *, cursor: bool = False, max_len: int = MAX_TELEGRAM_CHARS
) -> list[str]:
    if not body.strip():
        return []
    rendered_len = max_len - (len(_CURSOR) if cursor else 0)
    chunks = _split(body, rendered_len if body else max_len)
    chunks = [chunk for chunk in chunks if chunk.strip()]
    if cursor and chunks:
        chunks[-1] = chunks[-1] + _CURSOR
    return chunks


def _telegram_length(text: str) -> int:
    """Telegram counts UTF-16 code units, so astral characters (emoji) cost two."""
    return len(text.encode("utf-16-le")) // 2


def _fitting_prefix(text: str, max_len: int) -> int:
    used = 0
    for index, char in enumerate(text):
        used += 2 if ord(char) > 0xFFFF else 1
        if used > max_len:
            return index
    return len(text)


def _split(text: str, max_len: int) -> list[str]:
    if _telegram_length(text) <= max_len:
        return [text] if text.strip() else []
    chunks: list[str] = []
    remaining = text
    while _telegram_length(remaining) > max_len:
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
    transport: TelegramTransport, chat_id: int, message_id: int, text: str
) -> None:
    try:
        await transport.edit_text(chat_id, message_id, text)
    except TelegramBadRequest as error:
        if _is_not_modified(error):
            return
        raise


def _at_safe_boundary(text: str) -> bool:
    return bool(text) and text[-1] in _SAFE_TAIL
