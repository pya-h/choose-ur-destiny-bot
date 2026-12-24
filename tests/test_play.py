from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncGenerator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from destinies.bot.callbacks import encode
from destinies.bot.i18n import translator_for
from destinies.bot.routers import play
from destinies.bot.session import (
    PlayConfig,
    PlaySession,
    PreviewUpdatePacer,
    SessionRegistry,
)
from destinies.bot.streaming import StreamingMessage, render_chunks
from destinies.config import ProviderSpec
from destinies.db.repository import Repository, StoryConflictError
from destinies.llm.errors import ProviderStreamError
from destinies.llm.health import HealthRegistry
from destinies.llm.parser import DestinyMeta, MetaStatus
from destinies.llm.ratelimit import RateLimiter
from destinies.llm.router import LlmRouter, RouterConfig
from destinies.llm.types import (
    ChatRequest,
    StreamEvent,
    StreamStatus,
    StreamStatusKind,
    TextDelta,
)
from destinies.story.engine import (
    EngineConfig,
    RetryUnavailableError,
    StoryEngine,
    TurnResult,
)
from destinies.story.models import (
    POV,
    Difficulty,
    Language,
    ProviderModel,
    SectionLength,
    Story,
    StoryStatus,
    StreamMode,
    Tone,
    TurnKind,
    User,
    UserPreferences,
)
from tests.bot_support import make_callback, make_message
from tests.support import provider_spec, registry_of

TR = translator_for(Language.EN)

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)


def _story(story_id: str = "s1", user_id: int = 1) -> Story:
    return Story(
        id=story_id,
        user_id=user_id,
        title="Test",
        genre="mystery",
        seed=None,
        protagonist=None,
        language=Language.EN,
        pov=POV.THIRD,
        tone=Tone.BALANCED,
        difficulty=Difficulty.BALANCED,
        section_length=SectionLength.SHORT,
        status=StoryStatus.ACTIVE,
        synopsis="",
        codex_json='{"facts": []}',
        cover_seed=1,
        turn_count=1,
        word_count=10,
        created_at=NOW,
        updated_at=NOW,
        ended_at=None,
    )


def _result(status: MetaStatus = MetaStatus.ONGOING, persisted: bool = True) -> TurnResult:
    return TurnResult(
        story=_story(),
        prose="Hello world",
        meta=DestinyMeta(status=status),
        turn=None,
        answering_model=ProviderModel("fake", "scripted"),
        fallback_from=ProviderModel("gemini", "x"),
        persisted=persisted,
        error=None,
    )


def _user() -> User:
    return User(
        user_id=1,
        username="p",
        first_name="P",
        preferences=UserPreferences(language=Language.EN),
        created_at=NOW,
        last_seen_at=NOW,
    )


class FakeTransport:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.edits: list[str] = []
        self.reply_markups: list[object | None] = []
        self.drafts: list[tuple[int, str, bool]] = []
        self.typing_count = 0
        self._next_id = 1

    async def send_text(self, chat_id: int, text: str, reply_markup: object | None = None) -> int:
        self.sent.append(text)
        self.reply_markups.append(reply_markup)
        self._next_id += 1
        return self._next_id - 1

    async def edit_text(
        self, chat_id: int, message_id: int, text: str, reply_markup: object | None = None
    ) -> None:
        self.edits.append(text)
        self.reply_markups.append(reply_markup)

    async def send_draft(self, chat_id: int, draft_id: int, text: str, *, can_stop: bool) -> None:
        self.drafts.append((draft_id, text, can_stop))

    async def send_typing(self, chat_id: int) -> None:
        self.typing_count += 1

    async def delete_message(self, chat_id: int, message_id: int) -> None:
        pass


def _patch_transport(monkeypatch: pytest.MonkeyPatch, transport: FakeTransport) -> None:
    def factory(bot: Bot) -> FakeTransport:
        _ = bot
        return transport

    monkeypatch.setattr(play, "AiogramTransport", factory)


async def test_deliver_streams_and_renders_answering_model(monkeypatch: pytest.MonkeyPatch) -> None:
    transport = FakeTransport()
    _patch_transport(monkeypatch, transport)
    message, sent = make_message()

    async def run(sink: object) -> TurnResult:
        await sink(TextDelta("Hello "))  # type: ignore[operator]
        await sink(TextDelta("world"))  # type: ignore[operator]
        return _result()

    result = await play._deliver(  # pyright: ignore[reportPrivateUsage]
        message,
        run,  # type: ignore[arg-type]
        translator=TR,
        session=PlaySession(),
        bot=cast("Bot", object()),
        user_id=1,
        stream_mode=StreamMode.EDIT,
    )

    assert result is not None
    footer = (
        f"{TR.t('answering_model', model='fake:scripted')}"
        f" {TR.t('fallback_from', model='gemini:x')}"
    )
    expected = render_chunks(f"Hello world\n\n{footer}")
    assert transport.edits[-1] == expected[-1]
    assert transport.reply_markups[-1] is not None
    assert not any("What do you do?" in item["text"] for item in sent)


async def test_map_button_generates_once_then_shows_cached_map(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    story = replace(_story(), map=True)
    await repository.create_story(story)
    engine = SimpleNamespace(generate_map=AsyncMock(return_value="@---*"))
    user = _user()
    session = PlaySession()
    message, sent = make_message()
    first, _ = make_callback(encode("turn", "map"), message=message, user_id=1)

    await play.on_map(first, TR, user, repository, cast("StoryEngine", engine), session)

    saved = await repository.get_story(1, story.id)
    assert saved is not None
    assert saved.map_uses == 1
    assert saved.map_last_turn == story.turn_count
    assert json.loads(saved.state_json)["map"] == "@---*"
    assert "@---*" in str(sent[-1]["text"])

    second, _ = make_callback(encode("turn", "map"), message=message, user_id=1)
    await play.on_map(second, TR, user, repository, cast("StoryEngine", engine), session)

    engine.generate_map.assert_awaited_once()
    assert TR.t("map_cooldown") in str(sent[-1]["text"])
    assert "@---*" in str(sent[-1]["text"])


@pytest.mark.parametrize(
    ("difficulty", "max_uses"),
    [
        (Difficulty.GENTLE, 5),
        (Difficulty.BALANCED, 3),
        (Difficulty.BRUTAL, 2),
    ],
)
async def test_map_limit_is_per_story_and_returns_the_cached_map(
    repository: Repository, difficulty: Difficulty, max_uses: int
) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    story = replace(
        _story(),
        difficulty=difficulty,
        map=True,
        map_uses=max_uses,
        map_last_turn=0,
        state_json='{"map":"cached map"}',
    )
    await repository.create_story(story)
    engine = SimpleNamespace(generate_map=AsyncMock(return_value="must not be used"))
    message, sent = make_message()
    callback, _ = make_callback(encode("turn", "map"), message=message, user_id=1)

    await play.on_map(callback, TR, _user(), repository, cast("StoryEngine", engine), PlaySession())

    engine.generate_map.assert_not_awaited()
    assert TR.t("map_limit_reached") in str(sent[-1]["text"])
    assert "cached map" in str(sent[-1]["text"])


async def test_deliver_finished_sends_the_local_ending_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = FakeTransport()
    _patch_transport(monkeypatch, transport)
    message, _sent = make_message()
    finished_story = replace(_story(), status=StoryStatus.ENDED)
    delivered: list[tuple[Story, str | None, str | None]] = []

    async def fake_card(
        target: object,
        bot: object,
        translator: object,
        story: Story,
        *,
        repository: object = None,
        reason: str | None = None,
        seed_link: str | None = None,
    ) -> None:
        delivered.append((story, reason, seed_link))

    monkeypatch.setattr(play, "send_ending_card", fake_card)

    async def run(sink: object) -> TurnResult:
        await sink(TextDelta("The end."))  # type: ignore[operator]
        return replace(
            _result(status=MetaStatus.ENDED),
            story=finished_story,
            meta=DestinyMeta(status=MetaStatus.ENDED, reason="the door closes"),
        )

    result = await play._deliver(  # pyright: ignore[reportPrivateUsage]
        message,
        run,  # type: ignore[arg-type]
        translator=TR,
        session=PlaySession(),
        bot=cast("Bot", object()),
        user_id=1,
        stream_mode=StreamMode.EDIT,
        bot_username="destinies_bot",
    )

    assert result is not None
    assert len(delivered) == 1
    story, reason, seed_link = delivered[0]
    assert story.id == "s1"
    assert reason == "the door closes"
    assert seed_link is not None
    assert seed_link.startswith("https://t.me/destinies_bot?start=seed_")


async def test_deliver_invalid_shows_warning_and_does_not_claim_persisted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = FakeTransport()
    _patch_transport(monkeypatch, transport)
    message, _sent = make_message()

    async def run(sink: object) -> TurnResult:
        await sink(TextDelta("That action cannot happen."))  # type: ignore[operator]
        return replace(
            _result(status=MetaStatus.INVALID, persisted=False),
            prose="That action cannot happen.",
        )

    await play._deliver(  # pyright: ignore[reportPrivateUsage]
        message,
        run,  # type: ignore[arg-type]
        translator=TR,
        session=PlaySession(),
        bot=cast("Bot", object()),
        user_id=1,
        stream_mode=StreamMode.EDIT,
    )

    rendered = render_chunks("That action cannot happen.\n\n" + TR.t("invalid_action"))
    assert transport.edits[-1] == rendered[-1]
    assert not any("Narrated by" in edit for edit in transport.edits)


async def test_deliver_shows_the_fate_roll_under_the_section(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = FakeTransport()
    _patch_transport(monkeypatch, transport)
    message, _sent = make_message()

    async def run(sink: object) -> TurnResult:
        await sink(TextDelta("Hello world"))  # type: ignore[operator]
        return replace(
            _result(),
            meta=DestinyMeta(fate=4),
            answering_model=None,
            fallback_from=None,
        )

    await play._deliver(  # pyright: ignore[reportPrivateUsage]
        message,
        run,  # type: ignore[arg-type]
        translator=TR,
        session=PlaySession(),
        bot=cast("Bot", object()),
        user_id=1,
        stream_mode=StreamMode.EDIT,
    )

    rendered = render_chunks(f"Hello world\n\n{TR.t('fate_line', roll=4)}")
    assert transport.edits[-1] == rendered[-1]
    assert "🎲 Fate: 4" in transport.edits[-1]


async def test_deliver_shows_hero_status_only_when_it_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = FakeTransport()
    _patch_transport(monkeypatch, transport)
    message, _sent = make_message()
    changed_story = replace(
        _story(), state_json='{"health":72,"location":"Old Harbour","inventory":["brass key"]}'
    )

    async def run(sink: object) -> TurnResult:
        await sink(TextDelta("Hello world"))  # type: ignore[operator]
        return replace(
            _result(),
            story=changed_story,
            meta=DestinyMeta(),
            answering_model=None,
            fallback_from=None,
            state_changed=True,
        )

    await play._deliver(  # pyright: ignore[reportPrivateUsage]
        message,
        run,  # type: ignore[arg-type]
        translator=TR,
        session=PlaySession(),
        bot=cast("Bot", object()),
        user_id=1,
        stream_mode=StreamMode.EDIT,
    )

    rendered = render_chunks("Hello world\n\n❤️ 72 · 📍 Old Harbour · 🎒 brass key")
    assert transport.edits[-1] == rendered[-1]


async def test_deliver_mid_stream_error_still_finalizes(monkeypatch: pytest.MonkeyPatch) -> None:
    transport = FakeTransport()
    _patch_transport(monkeypatch, transport)
    message, _sent = make_message()

    async def run(sink: object) -> TurnResult:
        await sink(TextDelta("Partial"))  # type: ignore[operator]
        raise ProviderStreamError("fake", "dropped")

    with pytest.raises(ProviderStreamError):
        await play._deliver(  # pyright: ignore[reportPrivateUsage]
            message,
            run,  # type: ignore[arg-type]
            translator=TR,
            session=PlaySession(),
            bot=cast("Bot", object()),
            user_id=1,
            stream_mode=StreamMode.EDIT,
        )

    rendered = render_chunks("Partial\n\n" + TR.t("error_footer"))
    assert transport.edits[-1] == rendered[-1]


async def test_native_stop_cancels_live_generation_and_keeps_partial_preview(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aiogram.enums import ChatType
    from aiogram.types import Chat, MessageGenerationStopped

    transport = FakeTransport()
    _patch_transport(monkeypatch, transport)
    message, _sent = make_message()
    session = PlaySession()
    started = asyncio.Event()
    finish_generation = asyncio.Event()
    generation_completed = False

    async def run(sink: object) -> TurnResult:
        nonlocal generation_completed
        await sink(TextDelta("Partial scene."))  # type: ignore[operator]
        started.set()
        await finish_generation.wait()
        generation_completed = True
        return _result()

    task = asyncio.create_task(
        play._deliver(  # pyright: ignore[reportPrivateUsage]
            message,
            run,  # type: ignore[arg-type]
            translator=TR,
            session=session,
            bot=cast("Bot", object()),
            user_id=1,
        )
    )
    await started.wait()
    draft_id = session.active_draft_id
    assert draft_id is not None

    await play.on_stopped_message_generation(
        MessageGenerationStopped(chat=Chat(id=1, type=ChatType.PRIVATE), draft_id=draft_id),
        session,
    )

    with pytest.raises(asyncio.CancelledError):
        await task
    assert not generation_completed
    assert session.active is None
    assert session.active_draft_id is None
    assert any(TR.t("stopped_footer") in text for text in transport.sent)


async def test_stale_native_stop_does_not_cancel_a_different_draft() -> None:
    from aiogram.enums import ChatType
    from aiogram.types import Chat, MessageGenerationStopped

    session = PlaySession()
    started = asyncio.Event()

    async def active_work() -> object:
        started.set()
        await asyncio.Future()

    task = asyncio.create_task(active_work())
    session.active = task
    session.active_draft_id = 123
    await started.wait()

    await play.on_stopped_message_generation(
        MessageGenerationStopped(chat=Chat(id=1, type=ChatType.PRIVATE), draft_id=456),
        session,
    )

    assert not task.cancelled()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_stop_command_cancels_active_generation_without_end_confirmation() -> None:
    message, sent = make_message("/stop")
    session = PlaySession()

    async def active_work() -> object:
        await asyncio.Future()

    task = asyncio.create_task(active_work())
    session.active = task

    await play.cmd_stop(message, TR, cast(FSMContext, object()), session)

    assert task.cancelled()
    assert sent == []


async def test_deliver_reports_provider_error_without_persistence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = FakeTransport()
    _patch_transport(monkeypatch, transport)
    message, _sent = make_message()

    async def run(sink: object) -> TurnResult:
        await sink(TextDelta("Partial"))  # type: ignore[operator]
        return replace(_result(persisted=False), prose="Partial", error="x")

    result = await play._deliver(  # pyright: ignore[reportPrivateUsage]
        message,
        run,  # type: ignore[arg-type]
        translator=TR,
        session=PlaySession(),
        bot=cast("Bot", object()),
        user_id=1,
        stream_mode=StreamMode.EDIT,
    )
    assert result is not None
    assert result.error == "x"
    rendered = render_chunks("Partial\n\n" + TR.t("error_footer"))
    assert transport.edits[-1] == rendered[-1]


async def test_second_action_while_locked_answers_still_writing() -> None:
    message, sent = make_message()
    session = PlaySession()
    async with session.lock:
        result = await play._deliver(  # pyright: ignore[reportPrivateUsage]
            message,
            run=None,  # type: ignore[arg-type]
            translator=TR,
            session=session,
            bot=cast("Bot", object()),
            user_id=1,
        )
    assert result is None
    assert sent[-1]["text"] == TR.t("still_writing")


async def test_on_action_rejects_empty_and_oversized_input(repository: Repository) -> None:
    user = _user()
    await repository.upsert_user(1, "p", "P", NOW)

    empty, sent_empty = make_message("   ")
    await play.on_action(
        empty,
        TR,
        user,
        repository,
        PlaySession(),
        cast("StoryEngine", object()),
        cast("Bot", object()),
    )
    assert sent_empty == []  # silently ignored

    long_message, sent_long = make_message("x" * (play.MAX_ACTION_LENGTH + 1))
    await play.on_action(
        long_message,
        TR,
        user,
        repository,
        PlaySession(),
        cast("StoryEngine", object()),
        cast("Bot", object()),
    )
    assert any(str(play.MAX_ACTION_LENGTH) in item["text"] for item in sent_long)


async def test_end_story_requires_confirmation_then_abandons(repository: Repository) -> None:
    user = _user()
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(_story())

    engine = StoryEngine(repository, cast("object", None), EngineConfig(context_tokens=1000))  # type: ignore[arg-type]
    message, sent = make_message()

    # ask for confirmation first
    confirm_prompt_cb, _ = make_callback(encode("turn", "end"), message=message)
    await play.on_end(confirm_prompt_cb, TR)
    # nothing changed yet
    story = await repository.get_story(1, "s1")
    assert story is not None
    assert story.status is StoryStatus.ACTIVE

    confirm_cb, _ = make_callback(encode("turn", "end_confirm"), message=message, user_id=1)
    await play.on_end_confirm(
        confirm_cb,
        TR,
        user,
        repository,
        engine,
        PlaySession(),
        cast("Bot", object()),
        bot_username="destinies_bot",
    )

    story = await repository.get_story(1, "s1")
    assert story is not None
    assert story.status is StoryStatus.ABANDONED
    assert story.ended_at is not None
    assert any("https://t.me/destinies_bot?start=seed_" in str(item["text"]) for item in sent)
    assert any(TR.t("achievement_first_story") in str(item["text"]) for item in sent)


async def test_undo_runs_under_the_session_lock(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(_story())
    session = PlaySession()
    seen: list[bool] = []

    class LockCheckingEngine:
        async def undo(self, story: Story) -> Story:
            seen.append(session.lock.locked())
            return story

    target, _ = make_message()
    callback, _ = make_callback(encode("turn", "undo"), message=target)

    await play.on_undo(
        callback,
        TR,
        _user(),
        repository,
        LockCheckingEngine(),  # type: ignore[arg-type]  # only undo is used
        session,
    )

    assert seen == [True]


async def test_deliver_finalize_failure_does_not_mask_or_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = FakeTransport()
    _patch_transport(monkeypatch, transport)
    message, _sent = make_message()

    class ExplodingTransport(FakeTransport):
        async def edit_text(
            self, chat_id: int, message_id: int, text: str, reply_markup: object | None = None
        ) -> None:
            raise RuntimeError("telegram down")

    transport = ExplodingTransport()
    _patch_transport(monkeypatch, transport)

    async def run(sink: object) -> object:
        await sink(TextDelta("Hello"))  # type: ignore[operator]
        return _result()

    # rendering failure inside finalize is swallowed after logging; original outcome returned
    result = await play._deliver(  # pyright: ignore[reportPrivateUsage]
        message,
        run,  # type: ignore[arg-type]
        translator=TR,
        session=PlaySession(),
        bot=cast("Bot", object()),
        user_id=1,
        stream_mode=StreamMode.EDIT,
    )
    assert result is not None
    assert result.persisted is True


async def test_finalize_quiet_awaits_the_render_to_completion() -> None:
    class GatedStreaming:
        def __init__(self) -> None:
            self.started = asyncio.Event()
            self.release = asyncio.Event()
            self.finished = False

        async def finalize(
            self,
            *,
            final_text: str | None,
            footer: str | None,
            reply_markup: object | None,
        ) -> None:
            self.started.set()
            await self.release.wait()
            self.finished = True

    streaming = GatedStreaming()
    task = asyncio.create_task(
        play._finalize_quiet(  # pyright: ignore[reportPrivateUsage]
            cast("StreamingMessage", streaming),
            final_text=None,
            footer=None,
            reply_markup=None,
        )
    )
    await asyncio.wait_for(streaming.started.wait(), timeout=1.0)
    streaming.release.set()
    await task
    assert streaming.finished


async def test_finalize_quiet_preserves_cancellation_during_finalize() -> None:
    class BlockingStreaming:
        def __init__(self) -> None:
            self.started = asyncio.Event()

        async def finalize(
            self,
            *,
            final_text: str | None,
            footer: str | None,
            reply_markup: object | None,
        ) -> None:
            self.started.set()
            await asyncio.Event().wait()

    streaming = BlockingStreaming()
    task = asyncio.create_task(
        play._finalize_quiet(  # pyright: ignore[reportPrivateUsage]
            cast("StreamingMessage", streaming),
            final_text=None,
            footer=None,
            reply_markup=None,
        )
    )
    await asyncio.wait_for(streaming.started.wait(), timeout=1.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_deliver_local_invalid_reason_is_localized(monkeypatch: pytest.MonkeyPatch) -> None:
    transport = FakeTransport()
    _patch_transport(monkeypatch, transport)
    message, _sent = make_message()

    result_invalid = _result(status=MetaStatus.INVALID, persisted=False)
    result_invalid = replace(
        result_invalid, meta=DestinyMeta(status=MetaStatus.INVALID, reason="invalid_action")
    )

    async def run_invalid(sink: object) -> object:
        return result_invalid

    await play._deliver(  # pyright: ignore[reportPrivateUsage]
        message,
        run_invalid,  # type: ignore[arg-type]
        translator=TR,
        session=PlaySession(),
        bot=cast("Bot", object()),
        user_id=1,
        stream_mode=StreamMode.EDIT,
    )

    assert transport.edits
    last = transport.edits[-1]
    assert "invalid_action" not in last
    assert TR.t("invalid_action") in last


async def test_on_surprise_evaluates_achievements(repository: Repository) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    await repository.upsert_user(1, "p", "P", NOW)
    story = _story("s1")
    await repository.create_story(story)

    result = TurnResult(
        story=story,
        prose="x",
        meta=DestinyMeta(),
        turn=None,
        answering_model=None,
        fallback_from=None,
        persisted=True,
    )
    run_action_mock = AsyncMock(return_value=result)
    notify_mock = AsyncMock(return_value=None)
    engine = SimpleNamespace(suggest=AsyncMock(return_value=("A bold move.",)))

    message, _sent = make_message()
    callback, _answered = make_callback(encode("turn", "surprise"), message=message, user_id=1)
    user = User(
        user_id=1,
        username="p",
        first_name="P",
        preferences=UserPreferences(),
        created_at=NOW,
        last_seen_at=NOW,
    )

    with (
        patch.object(play, "run_action", run_action_mock),
        patch.object(play, "notify_story_achievements", notify_mock),
    ):
        await play.on_surprise(
            callback,
            TR,
            user,
            repository,
            PlaySession(),
            cast("StoryEngine", engine),
            cast("Bot", object()),
        )

    notify_mock.assert_awaited_once()


async def test_cooldown_answers_slow_down_not_still_writing(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    session = PlaySession(last_action_at=10**9)
    message, sent = make_message("I open the door.")

    await play.on_action(
        message,
        TR,
        _user(),
        repository,
        session,
        cast("StoryEngine", object()),
        cast("Bot", object()),
        PlayConfig(cooldown_seconds=10**10),
    )

    assert [item["text"] for item in sent] == [TR.t("slow_down")]


async def test_stale_suggestion_from_another_story_is_rejected(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(_story("s2"))
    session = PlaySession(suggestions_story_id="s1", suggestions=("Run.",))
    message, sent = make_message()
    callback, _ = make_callback(encode("suggest_pick", "s1", "0"), message=message, user_id=1)

    await play.on_suggest_pick(
        callback,
        TR,
        _user(),
        repository,
        session,
        cast("StoryEngine", object()),
        cast("Bot", object()),
    )

    assert [item["text"] for item in sent] == [TR.t("ns_stale")]
    assert session.suggestions == ("Run.",)


async def test_on_suggest_pick_rejects_a_story_that_changed(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    story = _story("s1")
    await repository.create_story(story)
    session = PlaySession(
        suggestions_story_id="s1",
        suggestions=("Run.",),
        # the stored updated_at no longer matches the story in the repository
        suggestions_story_updated_at=story.updated_at + timedelta(seconds=1),
    )
    message, sent = make_message()
    callback, _ = make_callback(encode("suggest_pick", "s1", "0"), message=message, user_id=1)

    await play.on_suggest_pick(
        callback,
        TR,
        _user(),
        repository,
        session,
        cast("StoryEngine", object()),
        cast("Bot", object()),
    )

    assert [item["text"] for item in sent] == [TR.t("ns_stale")]
    assert session.suggestions == ("Run.",)


async def test_non_text_during_play_asks_for_words(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    message, sent = make_message()
    await play.on_non_text(message, TR, _user(), repository)
    assert sent == []

    await repository.create_story(_story())
    await play.on_non_text(message, TR, _user(), repository)
    assert [item["text"] for item in sent] == [TR.t("action_text_only")]


def test_session_registry_is_bounded_and_keeps_busy_sessions() -> None:
    now = [0.0]
    registry = SessionRegistry(max_sessions=2, idle_seconds=100.0, clock=lambda: now[0])
    assert registry.get(1).preview_pacer is registry.get(2).preview_pacer
    busy = registry.get(1)
    registry.get(2)
    registry.get(3)
    # the oldest session (1) is evicted once the bound is exceeded
    assert len(registry) == 2
    assert registry.get(1) is not busy

    now[0] = 50.0
    locked = registry.get(4)

    async def hold() -> None:
        async with locked.lock:
            now[0] = 500.0
            registry.get(5)
            # session 4 is busy, so it survives even though it is idle and over the bound
            assert registry.get(4) is locked

    asyncio.run(hold())


async def test_failed_preview_edits_never_drop_the_section(monkeypatch: pytest.MonkeyPatch) -> None:
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import EditMessageText

    class GoneMessageTransport(FakeTransport):
        async def edit_text(
            self, chat_id: int, message_id: int, text: str, reply_markup: object | None = None
        ) -> None:
            raise TelegramBadRequest(
                EditMessageText(text=text), "Bad Request: message to edit not found"
            )

    _patch_transport(monkeypatch, GoneMessageTransport())
    message, _sent = make_message()
    fed: list[str] = []

    async def run(sink: object) -> TurnResult:
        for chunk in ("First sentence. ", "Second sentence. ", "Third."):
            await sink(TextDelta(chunk))  # type: ignore[operator]
            fed.append(chunk)
        return _result()

    result = await play._deliver(  # pyright: ignore[reportPrivateUsage]
        message,
        run,  # type: ignore[arg-type]
        translator=TR,
        session=PlaySession(),
        bot=cast("Bot", object()),
        user_id=1,
        config=PlayConfig(
            stream_sentences=1,
            stream_min_interval_seconds=0.001,
            stream_max_interval_seconds=0.002,
        ),
        stream_mode=StreamMode.EDIT,
    )

    assert len(fed) == 3
    assert result is not None
    assert result.persisted is True


async def test_deliver_turn_timeout_finalizes_with_timeout_footer_and_unlocks(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    transport = FakeTransport()
    _patch_transport(monkeypatch, transport)
    message, _sent = make_message()
    session = PlaySession()

    async def run(sink: object) -> TurnResult:
        await sink(TextDelta("Partial scene."))  # type: ignore[operator]
        await asyncio.Future()
        raise AssertionError("turn should have timed out")

    with caplog.at_level(logging.WARNING, logger="destinies.bot.routers.play"):
        result = await play._deliver(  # pyright: ignore[reportPrivateUsage]
            message,
            run,  # type: ignore[arg-type]
            translator=TR,
            session=session,
            bot=cast("Bot", object()),
            user_id=1,
            config=PlayConfig(turn_timeout_seconds=0.02),
            stream_mode=StreamMode.EDIT,
        )

    assert result is None
    assert not session.lock.locked()
    assert session.active is None
    assert session.active_draft_id is None
    rendered = render_chunks("Partial scene.\n\n" + TR.t("turn_timeout"))
    assert transport.edits[-1] == rendered[-1]
    record = next(
        record for record in caplog.records if getattr(record, "event", None) == "turn_timeout"
    )
    assert getattr(record, "user_id", None) == 1
    assert getattr(record, "last_event", None) == "TextDelta"
    assert getattr(record, "elapsed_seconds", 0) >= 0
    finished = next(
        item for item in caplog.records if getattr(item, "event", None) == "turn_finished"
    )
    assert getattr(finished, "outcome", None) == "timeout"
    assert getattr(finished, "persisted", None) is False
    assert getattr(finished, "finalize_ms", -1) >= 0

    next_message, _ = make_message()

    async def run_next(sink: object) -> TurnResult:
        await sink(TextDelta("Next."))  # type: ignore[operator]
        return _result()

    next_result = await play._deliver(  # pyright: ignore[reportPrivateUsage]
        next_message,
        run_next,  # type: ignore[arg-type]
        translator=TR,
        session=session,
        bot=cast("Bot", object()),
        user_id=1,
        stream_mode=StreamMode.EDIT,
    )
    assert next_result is not None


async def test_deliver_timeout_leaves_the_story_unchanged(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(_story())
    transport = FakeTransport()
    _patch_transport(monkeypatch, transport)
    message, _sent = make_message()

    class StallingRouter:
        def __init__(self) -> None:
            self.calls = 0
            self.closed = 0

        async def stream(
            self, request: ChatRequest, preferred: ProviderModel | None = None
        ) -> AsyncGenerator[StreamEvent, None]:
            _ = request, preferred
            self.calls += 1
            try:
                if self.calls == 1:
                    yield TextDelta("Partial")
                    await asyncio.Future()
                else:
                    meta = json.dumps(
                        {
                            "status": "ongoing",
                            "synopsis": "Mara opens the door.",
                            "facts": [],
                            "chapter": None,
                            "title": None,
                            "reason": None,
                        }
                    )
                    yield TextDelta(f"The door opens.\n[[DESTINY_META]]\n{meta}\n[[/DESTINY_META]]")
            finally:
                self.closed += 1

    router = StallingRouter()
    engine = StoryEngine(
        repository,
        cast("LlmRouter", router),
        EngineConfig(context_tokens=1_000),
    )
    story = await repository.get_active_story(1)
    assert story is not None

    async def run(sink: object) -> TurnResult:
        return await engine.take_action(story, "I open the door.", on_event=sink)  # type: ignore[arg-type]

    session = PlaySession()
    result = await play._deliver(  # pyright: ignore[reportPrivateUsage]
        message,
        run,
        translator=TR,
        session=session,
        bot=cast("Bot", object()),
        user_id=1,
        config=PlayConfig(turn_timeout_seconds=0.02),
        stream_mode=StreamMode.EDIT,
    )

    assert result is None
    assert router.closed == 1
    stored = await repository.get_story(1, "s1")
    assert stored is not None
    assert stored.turn_count == 1
    assert stored.word_count == 10
    assert stored.updated_at == NOW
    assert await repository.all_turns(story.id) == ()
    assert not session.lock.locked()

    next_message, _ = make_message()
    next_result = await play._deliver(  # pyright: ignore[reportPrivateUsage]
        next_message,
        run,
        translator=TR,
        session=session,
        bot=cast("Bot", object()),
        user_id=1,
        config=PlayConfig(turn_timeout_seconds=1.0),
        stream_mode=StreamMode.EDIT,
    )
    assert next_result is not None
    assert next_result.persisted is True
    assert router.closed == 2
    stored = await repository.get_story(1, "s1")
    assert stored is not None
    assert stored.turn_count == 2


async def test_turn_finished_logs_timing_queue_wait_and_model(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    transport = FakeTransport()
    _patch_transport(monkeypatch, transport)
    message, _sent = make_message()

    async def run(sink: object) -> TurnResult:
        await sink(TextDelta("Hello world"))  # type: ignore[operator]
        return replace(_result(), queue_wait_ms=1_234)

    with caplog.at_level(logging.INFO, logger="destinies.bot.routers.play"):
        result = await play._deliver(  # pyright: ignore[reportPrivateUsage]
            message,
            run,  # type: ignore[arg-type]
            translator=TR,
            session=PlaySession(),
            bot=cast("Bot", object()),
            user_id=1,
            stream_mode=StreamMode.EDIT,
        )

    assert result is not None
    record = next(
        item for item in caplog.records if getattr(item, "event", None) == "turn_finished"
    )
    assert getattr(record, "user_id", None) == 1
    assert getattr(record, "persisted", None) is True
    assert getattr(record, "outcome", None) == "ok"
    assert getattr(record, "queue_wait_ms", None) == 1_234
    assert getattr(record, "provider", None) == "fake"
    assert getattr(record, "model", None) == "scripted"
    assert getattr(record, "duration_ms", -1) >= 0
    assert getattr(record, "finalize_ms", -1) >= 0


async def test_turn_finished_error_logs_do_not_include_provider_secret(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    transport = FakeTransport()
    _patch_transport(monkeypatch, transport)
    message, _sent = make_message()
    secret = "sk-test-secret-value-67890"

    async def run(sink: object) -> TurnResult:
        await sink(TextDelta("Partial."))  # type: ignore[operator]
        return replace(
            _result(persisted=False),
            answering_model=None,
            fallback_from=None,
            error=f"provider failed with api_key={secret}",
        )

    with caplog.at_level(logging.INFO, logger="destinies.bot.routers.play"):
        await play._deliver(  # pyright: ignore[reportPrivateUsage]
            message,
            run,  # type: ignore[arg-type]
            translator=TR,
            session=PlaySession(),
            bot=cast("Bot", object()),
            user_id=1,
            stream_mode=StreamMode.EDIT,
        )

    record = next(
        item for item in caplog.records if getattr(item, "event", None) == "turn_finished"
    )
    assert getattr(record, "outcome", None) == "error"
    assert getattr(record, "persisted", None) is False
    assert getattr(record, "queue_wait_ms", "missing") is None
    assert getattr(record, "provider", "missing") is None
    assert getattr(record, "model", "missing") is None
    for item in caplog.records:
        assert secret not in item.getMessage()
        for value in item.__dict__.values():
            assert secret not in str(value)


async def test_deliver_renders_waiting_status_without_leaking_into_final_prose(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = FakeTransport()
    _patch_transport(monkeypatch, transport)
    message, _sent = make_message()

    async def noop(_delay: float) -> None:
        return None

    session = PlaySession(
        preview_pacer=PreviewUpdatePacer(clock=lambda: 0.0, sleep=noop),
    )

    async def run(sink: object) -> TurnResult:
        await sink(StreamStatus(StreamStatusKind.QUEUED))  # type: ignore[operator]
        await sink(  # type: ignore[operator]
            StreamStatus(
                StreamStatusKind.RATE_LIMITED,
                provider=ProviderModel("fake", "scripted"),
                wait_seconds=4.4,
            )
        )
        await sink(StreamStatus(StreamStatusKind.RETRYING))  # type: ignore[operator]
        await sink(TextDelta("Hello world"))  # type: ignore[operator]
        return _result()

    result = await play._deliver(  # pyright: ignore[reportPrivateUsage]
        message,
        run,  # type: ignore[arg-type]
        translator=TR,
        session=session,
        bot=cast("Bot", object()),
        user_id=1,
        stream_mode=StreamMode.EDIT,
    )

    assert result is not None
    assert result.persisted is True
    queued = TR.t("status_queued")
    limited = TR.t("status_rate_limited", seconds=4)
    retrying = TR.t("status_retrying")
    assert queued in transport.edits
    assert limited in transport.edits
    assert retrying in transport.edits
    assert "Hello world" in transport.edits[-1]
    assert queued not in transport.edits[-1]
    assert limited not in transport.edits[-1]
    assert retrying not in transport.edits[-1]


async def test_stop_cancels_a_turn_waiting_for_rate_limit(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(_story())
    transport = FakeTransport()
    _patch_transport(monkeypatch, transport)
    message, _sent = make_message()
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    entered = asyncio.Event()

    def clock() -> datetime:
        return now

    async def blocked_sleep(delay: float) -> None:
        _ = delay
        entered.set()
        await asyncio.Future()

    spec = provider_spec("fake", rpm=1)
    registry = registry_of({"fake": spec})
    limiter = RateLimiter(registry.models, clock=clock, sleep=blocked_sleep)
    model = ProviderModel("fake", "fake-model")
    assert await limiter.bucket_for(model).try_reserve(0) is None

    class UnusedClient:
        def __init__(self) -> None:
            self.calls = 0

        async def stream_chat(
            self, spec: ProviderSpec, model: str, request: ChatRequest
        ) -> AsyncGenerator[StreamEvent, None]:
            _ = spec, model, request
            self.calls += 1
            yield TextDelta("never")

        async def probe(self, spec: ProviderSpec, model: str) -> None:
            return None

    client = UnusedClient()
    router = LlmRouter(
        client=client,
        registry=registry,
        limiter=limiter,
        health=HealthRegistry(clock=clock),
        config=RouterConfig(
            max_attempts=1,
            backoff_base_seconds=0.0,
            backoff_max_seconds=0.0,
            max_queue_wait_seconds=120.0,
        ),
        sleep=blocked_sleep,
        rng=lambda: 0.0,
        clock=clock,
    )
    engine = StoryEngine(
        repository,
        router,
        EngineConfig(context_tokens=1_000),
        clock=lambda: NOW,
    )
    story = await repository.get_active_story(1)
    assert story is not None
    session = PlaySession()

    async def run(sink: object) -> TurnResult:
        return await engine.take_action(story, "I wait.", on_event=sink)  # type: ignore[arg-type]

    task = asyncio.create_task(
        play._deliver(  # pyright: ignore[reportPrivateUsage]
            message,
            run,
            translator=TR,
            session=session,
            bot=cast("Bot", object()),
            user_id=1,
            stream_mode=StreamMode.EDIT,
        )
    )
    await asyncio.wait_for(entered.wait(), timeout=1.0)
    assert TR.t("status_rate_limited", seconds=60) in transport.edits

    stop_message, stop_sent = make_message("/stop")
    await play.cmd_stop(stop_message, TR, cast(FSMContext, object()), session)

    with pytest.raises(asyncio.CancelledError):
        await task
    assert stop_sent == []
    assert not session.lock.locked()
    assert session.active is None
    assert client.calls == 0
    assert limiter.bucket_for(model).snapshot().requests_this_minute == 1
    stored = await repository.get_story(1, "s1")
    assert stored is not None
    assert stored.turn_count == 1
    assert stored.updated_at == NOW
    assert await repository.all_turns("s1") == ()
    assert any(TR.t("stopped_footer") in text for text in transport.edits)


async def test_suggest_runs_under_lock_and_stop_cancels_it(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(_story())
    session = PlaySession()
    message, _sent = make_message()
    callback, _answered = make_callback(encode("turn", "suggest"), message=message)
    started = asyncio.Event()
    lock_seen: list[bool] = []
    active_seen: list[bool] = []

    class WaitingEngine:
        async def suggest(
            self, story: Story, *, preferred: ProviderModel | None = None
        ) -> tuple[str, ...]:
            _ = story, preferred
            lock_seen.append(session.lock.locked())
            active_seen.append(session.active is asyncio.current_task())
            started.set()
            await asyncio.Future()
            return ()

    task = asyncio.create_task(
        play.on_suggest(
            callback,
            TR,
            _user(),
            repository,
            cast("StoryEngine", WaitingEngine()),
            session,
        )
    )
    await asyncio.wait_for(started.wait(), timeout=1.0)

    action_message, action_sent = make_message("I wait.")
    await play.on_action(
        action_message,
        TR,
        _user(),
        repository,
        session,
        cast("StoryEngine", object()),
        cast("Bot", object()),
    )
    assert [item["text"] for item in action_sent] == [TR.t("still_writing")]

    stop_message, stop_sent = make_message("/stop")
    await play.cmd_stop(stop_message, TR, cast(FSMContext, object()), session)

    with pytest.raises(asyncio.CancelledError):
        await task
    assert lock_seen == [True]
    assert active_seen == [True]
    assert not session.lock.locked()
    assert session.active is None
    assert stop_sent == []


async def test_suggest_failure_replies_with_a_friendly_error(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(_story())
    message, sent = make_message()
    callback, _answered = make_callback(encode("turn", "suggest"), message=message)

    class FailingEngine:
        async def suggest(
            self, story: Story, *, preferred: ProviderModel | None = None
        ) -> tuple[str, ...]:
            _ = story, preferred
            raise ProviderStreamError("fake", "down")

    await play.on_suggest(
        callback,
        TR,
        _user(),
        repository,
        cast("StoryEngine", FailingEngine()),
        PlaySession(),
    )

    assert [item["text"] for item in sent] == [TR.t("error_generic")]


async def test_surprise_releases_the_lock_before_running_the_action(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(_story())
    session = PlaySession()
    message, _sent = make_message()
    callback, _answered = make_callback(encode("turn", "surprise"), message=message, user_id=1)

    class SuggestingEngine:
        async def suggest(
            self, story: Story, *, preferred: ProviderModel | None = None
        ) -> tuple[str, ...]:
            _ = story, preferred
            assert session.lock.locked()
            return ("A bold move.",)

    seen: dict[str, object] = {}

    async def fake_run_action(**kwargs: object) -> None:
        _ = kwargs
        seen["locked"] = session.lock.locked()
        seen["active"] = session.active

    monkeypatch.setattr(play, "run_action", fake_run_action)
    await play.on_surprise(
        callback,
        TR,
        _user(),
        repository,
        session,
        cast("StoryEngine", SuggestingEngine()),
        cast("Bot", object()),
    )

    assert seen == {"locked": False, "active": None}


async def test_retry_marks_group_chats_as_not_private(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aiogram.enums import ChatType

    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(_story())

    class FakeEngine:
        async def retry_action_text(self, story: Story) -> str:
            return "I listen."

    captured: dict[str, object] = {}

    async def fake_deliver(message: Message, run: object = None, **kwargs: object) -> None:
        _ = message, run
        captured.update(kwargs)

    monkeypatch.setattr(play, "_deliver", fake_deliver)
    for chat_type, expected in ((ChatType.GROUP, False), (ChatType.PRIVATE, True)):
        message, _ = make_message(chat_type=chat_type)
        callback, _ = make_callback(encode("turn", "retry"), message=message)
        await play.on_retry(
            callback,
            TR,
            _user(),
            repository,
            cast("StoryEngine", FakeEngine()),
            PlaySession(),
            cast("Bot", object()),
        )
        assert captured["is_private"] is expected


async def test_deliver_maps_story_conflict_to_retry_footer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = FakeTransport()
    _patch_transport(monkeypatch, transport)
    message, _sent = make_message()

    async def run(sink: object) -> TurnResult:
        await sink(TextDelta("Partial scene."))  # type: ignore[operator]
        raise StoryConflictError("changed")

    result = await play._deliver(  # pyright: ignore[reportPrivateUsage]
        message,
        run,  # type: ignore[arg-type]
        translator=TR,
        session=PlaySession(),
        bot=cast("Bot", object()),
        user_id=1,
        stream_mode=StreamMode.EDIT,
    )

    assert result is None
    rendered = render_chunks("Partial scene.\n\n" + TR.t("story_conflict"))
    assert transport.edits[-1] == rendered[-1]


async def test_undo_conflict_answers_with_retry_message(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(_story())
    target, sent = make_message()
    callback, _answered = make_callback(encode("turn", "undo"), message=target)

    class ConflictingEngine:
        async def undo(self, story: Story) -> Story:
            _ = story
            raise StoryConflictError("changed")

    await play.on_undo(
        callback,
        TR,
        _user(),
        repository,
        cast("StoryEngine", ConflictingEngine()),
        PlaySession(),
    )

    assert [item["text"] for item in sent] == [TR.t("story_conflict")]


async def test_two_simultaneous_actions_generate_once_and_keep_turns_consistent(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(_story())
    transport = FakeTransport()
    _patch_transport(monkeypatch, transport)
    started = asyncio.Event()
    release = asyncio.Event()
    meta = json.dumps(
        {
            "status": "ongoing",
            "synopsis": "Mara opens the door.",
            "facts": [],
            "chapter": None,
            "title": None,
            "reason": None,
        }
    )

    class GatedRouter:
        def __init__(self) -> None:
            self.calls = 0

        async def stream(
            self, request: ChatRequest, preferred: ProviderModel | None = None
        ) -> AsyncGenerator[StreamEvent, None]:
            _ = request, preferred
            self.calls += 1
            started.set()
            await release.wait()
            yield TextDelta(f"The door opens.\n[[DESTINY_META]]\n{meta}\n[[/DESTINY_META]]")

    router = GatedRouter()
    engine = StoryEngine(
        repository,
        cast("LlmRouter", router),
        EngineConfig(context_tokens=1_000),
    )
    session = PlaySession()
    first_message, _first_sent = make_message("I open the door.")
    second_message, second_sent = make_message("I run away.")
    user = _user()

    first_task = asyncio.create_task(
        play.on_action(
            first_message,
            TR,
            user,
            repository,
            session,
            engine,
            cast("Bot", object()),
        )
    )
    await asyncio.wait_for(started.wait(), timeout=1.0)
    await play.on_action(
        second_message,
        TR,
        user,
        repository,
        session,
        engine,
        cast("Bot", object()),
    )

    assert [item["text"] for item in second_sent] == [TR.t("still_writing")]
    assert not first_task.done()
    release.set()
    await asyncio.wait_for(first_task, timeout=1.0)

    assert router.calls == 1
    assert not session.lock.locked()
    turns = await repository.recent_turns("s1", 10)
    assert [turn.kind for turn in turns] == [TurnKind.ACTION, TurnKind.NARRATOR]
    assert turns[0].text == "I open the door."
    stored = await repository.get_story(1, "s1")
    assert stored is not None
    assert stored.turn_count == 2
    assert stored.synopsis == "Mara opens the door."


async def test_retry_reads_and_validates_the_story_under_the_lock(
    repository: Repository,
) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(_story())
    session = PlaySession()
    message, sent = make_message()
    callback, _answered = make_callback(encode("turn", "retry"), message=message)
    lock_states: list[bool] = []

    class RetryEngine:
        async def retry_action_text(self, story: Story) -> str:
            _ = story
            lock_states.append(session.lock.locked())
            raise RetryUnavailableError("no action")

    await play.on_retry(
        callback,
        TR,
        _user(),
        repository,
        cast("StoryEngine", RetryEngine()),
        session,
        cast("Bot", object()),
    )

    assert lock_states == [True]
    assert [item["text"] for item in sent] == [TR.t("retry_unavailable")]
    assert not session.lock.locked()


async def test_surprise_rejects_a_story_changed_before_the_action_lock(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = FakeTransport()
    _patch_transport(monkeypatch, transport)
    await repository.upsert_user(1, "p", "P", NOW)
    original = _story()
    await repository.create_story(original)
    session = PlaySession()
    message, sent = make_message()
    callback, _answered = make_callback(encode("turn", "surprise"), message=message, user_id=1)
    advanced = replace(original, updated_at=datetime(2026, 1, 2, tzinfo=UTC))
    real_get_active = repository.get_active_story
    reads = 0

    async def racing_get_active(user_id: int) -> Story | None:
        nonlocal reads
        reads += 1
        if reads == 1:
            return await real_get_active(user_id)
        return advanced

    monkeypatch.setattr(repository, "get_active_story", racing_get_active)

    class SuggestingEngine:
        async def suggest(
            self, story: Story, *, preferred: ProviderModel | None = None
        ) -> tuple[str, ...]:
            _ = story, preferred
            return ("A bold move.",)

        async def take_action(self, *args: object, **kwargs: object) -> TurnResult:
            _ = args, kwargs
            raise AssertionError("stale surprise action must not run")

    await play.on_surprise(
        callback,
        TR,
        _user(),
        repository,
        session,
        cast("StoryEngine", SuggestingEngine()),
        cast("Bot", object()),
    )

    assert reads == 2
    assert [item["text"] for item in sent] == [TR.t("ns_stale")]
    assert not session.lock.locked()


async def test_end_confirm_reads_and_ends_the_story_under_the_lock(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(_story())
    session = PlaySession()
    message, _sent = make_message()
    callback, _answered = make_callback(encode("turn", "end_confirm"), message=message, user_id=1)
    lock_states: list[bool] = []

    class EndEngine:
        async def end_story(self, story: Story) -> Story:
            lock_states.append(session.lock.locked())
            return replace(story, status=StoryStatus.ABANDONED)

    async def fake_card(*args: object, **kwargs: object) -> None:
        _ = args, kwargs

    async def fake_achievements(*args: object, **kwargs: object) -> None:
        _ = args, kwargs

    monkeypatch.setattr(play, "send_ending_card", fake_card)
    monkeypatch.setattr(play, "notify_story_achievements", fake_achievements)
    await play.on_end_confirm(
        callback,
        TR,
        _user(),
        repository,
        cast("StoryEngine", EndEngine()),
        session,
        cast("Bot", object()),
        bot_username="destinies_bot",
    )

    assert lock_states == [True]
    assert not session.lock.locked()
