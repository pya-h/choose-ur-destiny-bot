import asyncio
from typing import cast

import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.methods import EditMessageText, SendMessageDraft
from aiogram.types import InlineKeyboardMarkup

from destinies.bot.session import DraftSupportRegistry, PreviewUpdatePacer
from destinies.bot.streaming import (
    MAX_TELEGRAM_CHARS,
    AiogramTransport,
    DraftRenderer,
    DraftUnavailableError,
    EditRenderer,
    StreamBuffer,
    StreamConfig,
    StreamingMessage,
    StreamRuntime,
    _retry,  # pyright: ignore[reportPrivateUsage]
    count_complete_sentences,
    render_chunks,
)
from destinies.story.models import StreamMode


class FakeTransport:
    def __init__(self) -> None:
        self.sent: list[tuple[str, InlineKeyboardMarkup | None]] = []
        self.edits: list[tuple[int, str, InlineKeyboardMarkup | None]] = []
        self.drafts: list[tuple[int, int, str, bool]] = []
        self.deleted: list[int] = []
        self.typing_count = 0
        self.fail_drafts = False
        self.fail_edits = False
        self._next_id = 1

    async def send_text(
        self,
        chat_id: int,
        text: str,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> int:
        self.sent.append((text, reply_markup))
        message_id = self._next_id
        self._next_id += 1
        return message_id

    async def edit_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> None:
        if self.fail_edits:
            raise TelegramBadRequest(EditMessageText(text=text), "Bad Request: message not found")
        self.edits.append((message_id, text, reply_markup))

    async def send_draft(self, chat_id: int, draft_id: int, text: str, *, can_stop: bool) -> None:
        if self.fail_drafts:
            raise DraftUnavailableError
        self.drafts.append((chat_id, draft_id, text, can_stop))

    async def send_typing(self, chat_id: int) -> None:
        self.typing_count += 1

    async def delete_message(self, chat_id: int, message_id: int) -> None:
        self.deleted.append(message_id)


async def _park(_delay: float) -> None:
    await asyncio.Future()


def test_sentence_count_handles_languages_abbreviations_and_decimals() -> None:
    assert count_complete_sentences("Dr. Lee used 3.5 m. “Why?” Then left.") == 3
    assert count_complete_sentences("راه باز شد؟ سپس رفت\u06d4") == 2


def test_stream_buffer_enforces_sentence_minimum_and_maximum_interval() -> None:
    buffer = StreamBuffer(last_update_at=0.0)
    buffer.append("One. Two.")

    assert not buffer.ready(0.99, sentence_count=2, min_interval=1.0, max_interval=3.0)
    assert buffer.ready(1.0, sentence_count=2, min_interval=1.0, max_interval=3.0)
    buffer.mark_flushed(1.0)

    buffer.append(" Three.")
    assert not buffer.ready(3.99, sentence_count=2, min_interval=1.0, max_interval=3.0)
    assert buffer.ready(4.0, sentence_count=2, min_interval=1.0, max_interval=3.0)


async def test_preview_pacer_shares_one_second_limit_per_chat() -> None:
    now = [0.0]
    waits: list[float] = []

    async def advance(delay: float) -> None:
        waits.append(delay)
        now[0] += delay

    pacer = PreviewUpdatePacer(clock=lambda: now[0], sleep=advance)
    await pacer.wait(1)
    await pacer.wait(1)
    await pacer.wait(2)

    assert waits == [1.0]


async def test_live_renderer_reuses_draft_id_and_finalizes_clean_prose_with_controls() -> None:
    transport = FakeTransport()
    streaming = StreamingMessage(
        chat_id=1,
        transport=transport,
        config=StreamConfig(mode=StreamMode.LIVE),
        runtime=StreamRuntime(clock=lambda: 10.0, sleep=_park),
    )
    markup = InlineKeyboardMarkup(inline_keyboard=[])
    await streaming.start()
    draft_id = streaming.active_draft_id
    assert draft_id is not None
    assert transport.drafts == [(1, draft_id, "", True)]

    await streaming.feed("First sentence. Second sentence.")
    await streaming.flush()
    assert transport.drafts[-1] == (1, draft_id, "First sentence. Second sentence.", True)

    await streaming.finalize(final_text="Clean parser prose.", reply_markup=markup)

    assert transport.sent == [("Clean parser prose.", markup)]
    assert {draft_id for _, draft_id, _, _ in transport.drafts} == {draft_id}


async def test_status_updates_preview_without_entering_prose_or_final_message() -> None:
    transport = FakeTransport()

    async def noop(_delay: float) -> None:
        return None

    streaming = StreamingMessage(
        chat_id=1,
        transport=transport,
        config=StreamConfig(mode=StreamMode.EDIT),
        runtime=StreamRuntime(
            clock=lambda: 10.0,
            sleep=_park,
            preview_pacer=PreviewUpdatePacer(clock=lambda: 0.0, sleep=noop),
        ),
    )
    await streaming.start()
    await streaming.status("Waiting for a free model slot…")
    assert transport.edits[-1][1] == "Waiting for a free model slot…"
    assert streaming.buffer.text == ""

    await streaming.status("Waiting for a free model slot…")
    assert len(transport.edits) == 1

    await streaming.feed("Real prose.")
    await streaming.flush()
    assert transport.edits[-1][1] == "Real prose."
    assert streaming.buffer.text == "Real prose."

    await streaming.status("late status")
    assert transport.edits[-1][1] == "Real prose."

    await streaming.finalize(final_text="Clean final prose.")
    assert transport.edits[-1][1] == "Clean final prose."
    assert "Waiting" not in transport.edits[-1][1]


async def test_status_before_a_prose_less_finish_is_replaced_by_the_footer() -> None:
    transport = FakeTransport()
    streaming = StreamingMessage(
        chat_id=1,
        transport=transport,
        config=StreamConfig(mode=StreamMode.LIVE),
        runtime=StreamRuntime(clock=lambda: 10.0, sleep=_park),
    )
    await streaming.start()
    await streaming.status("Provider is busy — waiting ~5s…")
    assert transport.drafts[-1][2] == "Provider is busy — waiting ~5s…"
    assert streaming.buffer.text == ""

    await streaming.finalize(footer="Timed out.")
    assert transport.sent[-1] == ("Timed out.", None)
    assert all("Provider is busy" not in text for text, _ in transport.sent)


async def test_draft_renderer_starts_a_new_id_after_a_4096_character_part() -> None:
    transport = FakeTransport()
    renderer = DraftRenderer(chat_id=1, transport=transport)
    markup = InlineKeyboardMarkup(inline_keyboard=[])
    await renderer.start()
    first_id = transport.drafts[0][1]

    body = "a" * (MAX_TELEGRAM_CHARS + 100)
    await renderer.update(body)
    second_id = transport.drafts[-1][1]
    await renderer.update(body + "b")
    await renderer.finalize(body + "b", markup)

    assert second_id != first_id
    assert transport.sent[0][0] == "a" * MAX_TELEGRAM_CHARS
    assert transport.drafts[-1][1] == second_id
    assert transport.sent[-1][1] is markup
    assert all(len(text) <= MAX_TELEGRAM_CHARS for text, _ in transport.sent)


async def test_stop_binding_tracks_the_current_draft_after_a_part_split() -> None:
    transport = FakeTransport()
    active_draft_ids: list[int | None] = []
    streaming = StreamingMessage(
        chat_id=1,
        transport=transport,
        config=StreamConfig(mode=StreamMode.LIVE),
        runtime=StreamRuntime(on_draft_id_change=active_draft_ids.append, sleep=_park),
    )
    await streaming.start()
    first_id = active_draft_ids[-1]
    assert first_id is not None

    await streaming.feed("x" * (MAX_TELEGRAM_CHARS + 100))
    await streaming.flush()

    assert active_draft_ids[-1] == streaming.active_draft_id
    assert active_draft_ids[-1] is not None
    assert active_draft_ids[-1] != first_id
    await streaming.finalize()
    assert active_draft_ids[-1] is None


async def test_draft_unavailable_falls_back_to_edit_and_is_remembered() -> None:
    transport = FakeTransport()
    transport.fail_drafts = True
    support = DraftSupportRegistry()
    streaming = StreamingMessage(
        chat_id=1,
        transport=transport,
        config=StreamConfig(mode=StreamMode.LIVE),
        runtime=StreamRuntime(draft_support=support, sleep=_park),
    )
    await streaming.start()

    assert support.is_unsupported(1)
    assert transport.sent[0][0] == "…"

    await streaming.feed("A complete sentence.")
    await streaming.flush()
    await streaming.finalize(final_text="A complete sentence.")

    assert transport.edits[-1][1] == "A complete sentence."
    assert not transport.drafts


async def test_aiogram_transport_classifies_unavailable_draft_errors() -> None:
    class UnsupportedDraftBot:
        async def send_message_draft(
            self,
            *,
            chat_id: int,
            draft_id: int,
            text: str,
            parse_mode: None,
            can_stop: bool,
        ) -> bool:
            raise TelegramBadRequest(
                SendMessageDraft(chat_id=chat_id, draft_id=draft_id, text=text),
                "Bad Request: method not found",
            )

    transport = AiogramTransport(cast(Bot, UnsupportedDraftBot()))
    with pytest.raises(DraftUnavailableError):
        await transport.send_draft(1, 7, "", can_stop=True)


async def test_known_unsupported_chat_skips_draft_attempt() -> None:
    transport = FakeTransport()
    support = DraftSupportRegistry()
    support.mark_unsupported(4)
    streaming = StreamingMessage(
        chat_id=4,
        transport=transport,
        config=StreamConfig(mode=StreamMode.LIVE),
        runtime=StreamRuntime(draft_support=support, sleep=_park),
    )
    await streaming.start()
    await streaming.finalize(final_text="Done.")

    assert not transport.drafts
    assert transport.sent[0][0] == "…"


async def test_edit_renderer_splits_and_removes_surplus_messages() -> None:
    transport = FakeTransport()
    renderer = EditRenderer(chat_id=1, transport=transport)
    await renderer.start()
    long_text = "\n\n".join("x" * 1_500 for _ in range(4))
    await renderer.update(long_text)
    long_count = len(transport.sent)

    await renderer.finalize("Short final text.", None)

    assert long_count > 1
    assert transport.edits[-1][1] == "Short final text."
    assert len(transport.deleted) == long_count - 1


async def test_off_mode_sends_one_final_message_without_preview() -> None:
    transport = FakeTransport()
    streaming = StreamingMessage(
        chat_id=1,
        transport=transport,
        config=StreamConfig(mode=StreamMode.OFF),
        runtime=StreamRuntime(sleep=_park),
    )
    markup = InlineKeyboardMarkup(inline_keyboard=[])
    await streaming.start()
    await streaming.feed("Hello. ")
    await streaming.feed("Goodbye.")
    await streaming.finalize(reply_markup=markup)

    assert transport.sent == [("Hello. Goodbye.", markup)]
    assert transport.edits == []
    assert transport.drafts == []


async def test_typing_continues_in_off_mode() -> None:
    transport = FakeTransport()
    now = [0.0]

    async def advance(delay: float) -> None:
        now[0] += delay
        await asyncio.sleep(0)

    streaming = StreamingMessage(
        chat_id=1,
        transport=transport,
        config=StreamConfig(mode=StreamMode.OFF),
        runtime=StreamRuntime(clock=lambda: now[0], sleep=advance),
    )
    await streaming.start()
    for _ in range(10):
        await asyncio.sleep(0)
        if transport.typing_count:
            break
    await streaming.finalize(final_text="Finished.")

    assert transport.typing_count >= 1


async def test_provider_feed_does_not_wait_for_a_slow_telegram_update() -> None:
    class SlowTransport(FakeTransport):
        def __init__(self) -> None:
            super().__init__()
            self.update_started = asyncio.Event()
            self.release_update = asyncio.Event()

        async def send_draft(
            self, chat_id: int, draft_id: int, text: str, *, can_stop: bool
        ) -> None:
            if text:
                self.update_started.set()
                await self.release_update.wait()
            await super().send_draft(chat_id, draft_id, text, can_stop=can_stop)

    transport = SlowTransport()
    streaming = StreamingMessage(
        chat_id=1,
        transport=transport,
        config=StreamConfig(mode=StreamMode.LIVE),
        runtime=StreamRuntime(sleep=_park),
    )
    await streaming.start()
    await streaming.feed("First. Second.")
    flush = asyncio.create_task(streaming.flush())
    await transport.update_started.wait()

    await asyncio.wait_for(streaming.feed(" Third."), timeout=0.1)
    transport.release_update.set()
    await flush
    await streaming.finalize()

    assert streaming.buffer.text == "First. Second. Third."


def test_render_chunks_respects_telegram_utf16_limit_and_paragraphs() -> None:
    body = "x" * 3_000 + "\n\n" + "y" * 3_000
    chunks = render_chunks(body)
    assert len(chunks) == 2
    assert chunks[0].endswith("x")
    assert chunks[1].startswith("y")

    emoji_chunks = render_chunks("😀" * 3_000)
    assert len(emoji_chunks) > 1
    assert all(len(chunk.encode("utf-16-le")) // 2 <= MAX_TELEGRAM_CHARS for chunk in emoji_chunks)


async def test_flood_control_waits_retry_after_and_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    attempts = 0

    async def fake_sleep(delay: float) -> None:
        waits.append(delay)

    async def operation() -> str:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise TelegramRetryAfter(
                method=None,  # pyright: ignore[reportArgumentType]
                message="slow down",
                retry_after=5,
            )
        return "ok"

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    assert await _retry(operation) == "ok"
    assert attempts == 3
    assert waits == [5, 5]


async def test_flood_control_gives_up_after_the_attempt_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits: list[float] = []
    attempts = 0

    async def fake_sleep(delay: float) -> None:
        waits.append(delay)

    async def operation() -> str:
        nonlocal attempts
        attempts += 1
        raise TelegramRetryAfter(
            method=None,  # pyright: ignore[reportArgumentType]
            message="slow down",
            retry_after=5,
        )

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    with pytest.raises(TelegramRetryAfter):
        await _retry(operation)
    assert attempts == 3
    assert waits == [5, 5]


async def test_flood_control_gives_up_when_the_total_wait_would_exceed_the_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits: list[float] = []

    async def fake_sleep(delay: float) -> None:
        waits.append(delay)

    async def operation() -> str:
        raise TelegramRetryAfter(
            method=None,  # pyright: ignore[reportArgumentType]
            message="slow down",
            retry_after=40,
        )

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    with pytest.raises(TelegramRetryAfter):
        await _retry(operation)
    assert waits == []


async def test_aiogram_transport_propagates_a_bounded_flood_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FloodingBot:
        def __init__(self) -> None:
            self.calls = 0

        async def send_message(self, **kwargs: object) -> object:
            _ = kwargs
            self.calls += 1
            raise TelegramRetryAfter(
                method=None,  # pyright: ignore[reportArgumentType]
                message="slow down",
                retry_after=1,
            )

    async def fake_sleep(delay: float) -> None:
        return None

    bot = FloodingBot()
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    transport = AiogramTransport(cast("Bot", bot))

    with pytest.raises(TelegramRetryAfter):
        await transport.send_text(1, "hello")
    assert bot.calls == 3


async def test_not_modified_edit_is_ignored() -> None:
    class NotModifiedTransport(FakeTransport):
        async def edit_text(
            self,
            chat_id: int,
            message_id: int,
            text: str,
            reply_markup: InlineKeyboardMarkup | None = None,
        ) -> None:
            raise TelegramBadRequest(
                EditMessageText(text=text), "Bad Request: message is not modified"
            )

    streaming = StreamingMessage(
        chat_id=1,
        transport=NotModifiedTransport(),
        config=StreamConfig(mode=StreamMode.EDIT),
        runtime=StreamRuntime(sleep=_park),
    )
    await streaming.start()
    await streaming.feed("Hello")
    await streaming.finalize()


async def test_failed_edit_disables_preview_but_final_message_is_sent() -> None:
    transport = FakeTransport()
    transport.fail_edits = True
    streaming = StreamingMessage(
        chat_id=1,
        transport=transport,
        config=StreamConfig(mode=StreamMode.EDIT),
        runtime=StreamRuntime(sleep=_park),
    )
    await streaming.start()
    await streaming.feed("Hello.")
    await streaming.flush()
    await streaming.finalize(final_text="Hello.")

    assert transport.sent[-1][0] == "Hello."
    assert transport.deleted == [1]
