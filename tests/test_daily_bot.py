from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, patch

from aiogram.filters.command import CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from destinies.bot.i18n import translator_for
from destinies.bot.routers.daily import cmd_daily
from destinies.bot.routers.export import cmd_quote, on_quote_pick
from destinies.bot.routers.history import cmd_search
from destinies.bot.session import PlaySession
from destinies.db.repository import Repository
from destinies.llm.parser import DestinyMeta
from destinies.story.daily import daily_challenge
from destinies.story.engine import TurnResult
from destinies.story.models import (
    POV,
    Difficulty,
    Language,
    SectionLength,
    Story,
    StorySetup,
    StoryStatus,
    Tone,
    TurnKind,
    User,
    UserPreferences,
)
from destinies.timeutil import utc_date
from tests.bot_support import make_callback, make_message

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
TR = translator_for(Language.EN)


def _state() -> FSMContext:
    return FSMContext(
        storage=MemoryStorage(),
        key=StorageKey(bot_id=1, chat_id=1, user_id=1),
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


def _story(story_id: str = "s1", user_id: int = 1, title: str = "A Story") -> Story:
    return Story(
        id=story_id,
        user_id=user_id,
        title=title,
        genre="mystery",
        seed=None,
        protagonist=None,
        language=Language.EN,
        pov=POV.THIRD,
        tone=Tone.BALANCED,
        difficulty=Difficulty.BALANCED,
        section_length=SectionLength.SHORT,
        status=StoryStatus.ENDED,
        synopsis="",
        codex_json='{"facts": []}',
        cover_seed=1,
        turn_count=1,
        word_count=1,
        created_at=NOW,
        updated_at=NOW,
        ended_at=NOW,
    )


def _answer_document(message: Any, sent: list[dict[str, Any]]) -> None:
    async def answer_document(document: Any, **kwargs: Any) -> Any:
        sent.append({"document": document, "caption": kwargs.get("caption")})
        return message

    object.__setattr__(message, "answer_document", answer_document)


async def test_cmd_daily_starts_date_seeded_challenge(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    message, _sent = make_message()
    user = replace(
        _user(),
        preferences=replace(
            UserPreferences(language=Language.EN),
            survival=True,
            inventory=True,
            abilities=True,
            map=True,
        ),
    )
    translator = TR

    result_story = _story("d1")
    result = TurnResult(
        story=result_story,
        prose="opening",
        meta=DestinyMeta(),
        turn=None,
        answering_model=None,
        fallback_from=None,
        persisted=True,
    )
    opening_mock = AsyncMock(return_value=result)

    from destinies.bot.routers import daily as daily_router

    with patch.object(daily_router, "run_opening", opening_mock):
        await cmd_daily(
            message,
            translator,
            user,
            repository,
            engine=None,  # type: ignore[arg-type]  # patched run_opening never touches it
            session=PlaySession(),
            bot=None,  # type: ignore[arg-type]  # patched run_opening never touches it
            state=_state(),
        )

    challenge = daily_challenge(utc_date())
    opening_mock.assert_awaited_once()
    assert opening_mock.await_args is not None
    setup = opening_mock.await_args.kwargs["setup"]
    assert isinstance(setup, StorySetup)
    assert setup.genre == challenge.genre
    assert setup.seed == challenge.premise
    assert setup.user_id == 1
    assert setup.title == f"{TR.t('daily_title')} · {utc_date()}"
    assert (setup.survival, setup.inventory, setup.abilities, setup.map) == (
        True,
        True,
        True,
        True,
    )
    assert opening_mock.await_args.kwargs["keep_setup_title"] is True

    attempt = await repository.get_daily_attempt(1, utc_date())
    assert attempt is not None
    assert attempt.story_id == "d1"


async def test_cmd_daily_second_time_today_blocked(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.record_daily_attempt(1, utc_date(), "s1", created_at=NOW)
    message, sent = make_message()

    opening_mock = AsyncMock(side_effect=AssertionError("must not run twice per day"))

    from destinies.bot.routers import daily as daily_router

    with patch.object(daily_router, "run_opening", opening_mock):
        await cmd_daily(
            message,
            TR,
            _user(),
            repository,
            engine=None,  # type: ignore[arg-type]  # patched run_opening never touches it
            session=PlaySession(),
            bot=None,  # type: ignore[arg-type]  # patched run_opening never touches it
            state=_state(),
        )

    opening_mock.assert_not_awaited()
    rendered = "\n".join(str(item["text"]) for item in sent)
    assert TR.t("daily_already_done") in rendered


async def test_cmd_daily_not_recorded_when_opening_fails(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    message, _sent = make_message()

    opening_mock = AsyncMock(return_value=None)

    from destinies.bot.routers import daily as daily_router

    with patch.object(daily_router, "run_opening", opening_mock):
        await cmd_daily(
            message,
            TR,
            _user(),
            repository,
            engine=None,  # type: ignore[arg-type]  # patched run_opening never touches it
            session=PlaySession(),
            bot=None,  # type: ignore[arg-type]  # patched run_opening never touches it
            state=_state(),
        )

    assert await repository.get_daily_attempt(1, utc_date()) is None


async def test_cmd_quote_with_args_renders_card(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(_story("s1"))
    message, _sent = make_message()
    sent_docs: list[dict[str, Any]] = []
    _answer_document(message, sent_docs)

    await cmd_quote(
        message,
        TR,
        _user(),
        repository,
        _state(),
        CommandObject(command="quote", args="Rain fell on the harbour."),
    )

    assert sent_docs
    document = sent_docs[0]["document"]
    payload: bytes = document.data
    assert payload.startswith(b"\x89PNG")
    assert document.filename.endswith(".png")


async def test_cmd_quote_lists_recent_passages(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(_story("s1"))
    await repository.append_turn("s1", 1, TurnKind.OPENING, "Rain fell.", None, NOW)
    await repository.append_turn("s1", 2, TurnKind.ACTION, "SECRET ACTION", None, NOW)
    await repository.append_turn("s1", 3, TurnKind.NARRATOR, "The harbour wakes.", None, NOW)
    message, sent = make_message()

    await cmd_quote(message, TR, _user(), repository, _state(), CommandObject(command="quote"))

    picker = next(item for item in sent if item.get("reply_markup") is not None)
    markup = picker["reply_markup"]
    buttons = [button for row in markup.inline_keyboard for button in row]
    labels = {button.text for button in buttons}
    assert "Rain fell." in labels
    assert "The harbour wakes." in labels
    assert "SECRET ACTION" not in labels  # recent_narrator filters to prose kinds
    data = {button.callback_data for button in buttons}
    assert any(str(entry).startswith("1.quote.pick.s1.") for entry in data)


async def test_cmd_quote_empty_story(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    message, sent = make_message()

    await cmd_quote(message, TR, _user(), repository, _state(), CommandObject(command="quote"))

    rendered = "\n".join(str(item["text"]) for item in sent)
    assert TR.t("no_active_story") in rendered or TR.t("recap_empty") in rendered


async def test_on_quote_pick_renders_chosen_turn(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(_story("s1"))
    turn_id = await repository.append_turn("s1", 1, TurnKind.NARRATOR, "A quiet room.", None, NOW)
    await repository.append_turn("s1", 2, TurnKind.NARRATOR, "Another page.", None, NOW)

    message, _sent = make_message()
    sent_docs: list[dict[str, Any]] = []
    _answer_document(message, sent_docs)
    callback, _answered = make_callback(f"1.quote.pick.s1.{turn_id}", message=message, user_id=1)

    await on_quote_pick(callback, TR, _user(), repository)

    assert sent_docs
    payload: bytes = sent_docs[0]["document"].data
    assert payload.startswith(b"\x89PNG")


async def test_on_quote_pick_rejects_unknown_turn(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(_story("s1"))
    message, sent = make_message()
    callback, _answered = make_callback("1.quote.pick.s1.99999", message=message, user_id=1)

    await on_quote_pick(callback, TR, _user(), repository)

    rendered = "\n".join(str(item["text"]) for item in sent)
    assert TR.t("ns_stale") in rendered


async def test_on_quote_pick_only_own_story(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.upsert_user(2, "q", "Q", NOW)
    await repository.create_story(_story("s2", user_id=2))
    await repository.append_turn("s2", 1, TurnKind.NARRATOR, "secret", None, NOW)
    message, sent = make_message()
    callback, _answered = make_callback("1.quote.pick.s2.1", message=message, user_id=1)

    await on_quote_pick(callback, TR, _user(), repository)

    rendered = "\n".join(str(item["text"]) for item in sent)
    assert TR.t("story_not_found") in rendered


async def test_cmd_search_renders_results_and_read_links(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(_story("s1", title="The Harbour Key"))
    await repository.append_turn("s1", 1, TurnKind.NARRATOR, "Rain fell on the harbour.", None, NOW)
    await repository.create_story(_story("s2", title="Mountains"))
    await repository.append_turn(
        "s2", 1, TurnKind.NARRATOR, "Snow fell on the mountain.", None, NOW
    )

    message, sent = make_message()
    await cmd_search(
        message, TR, _user(), repository, _state(), CommandObject(command="search", args="harbour")
    )

    rendered = "\n".join(str(item["text"]) for item in sent)
    assert TR.t("search_title") in rendered
    assert "The Harbour Key" in rendered
    assert "Mountains" not in rendered

    picker = next(item for item in sent if item.get("reply_markup") is not None)
    markup = picker["reply_markup"]
    buttons = [button for row in markup.inline_keyboard for button in row]
    data = {button.callback_data for button in buttons}
    assert "1.story.read.s1" in data


async def test_cmd_search_empty_query_prompts(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    message, sent = make_message()

    await cmd_search(message, TR, _user(), repository, _state(), CommandObject(command="search"))

    rendered = "\n".join(str(item["text"]) for item in sent)
    assert TR.t("search_prompt") in rendered


async def test_cmd_search_no_matches(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    message, sent = make_message()

    await cmd_search(
        message,
        TR,
        _user(),
        repository,
        _state(),
        CommandObject(command="search", args="zzzznothing"),
    )

    rendered = "\n".join(str(item["text"]) for item in sent)
    assert TR.t("search_empty") in rendered


async def test_cmd_search_per_user_isolation(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.upsert_user(2, "q", "Q", NOW)
    await repository.create_story(_story("s2", user_id=2, title="Secret Story"))
    await repository.append_turn("s2", 1, TurnKind.NARRATOR, "harbour", None, NOW)

    message, sent = make_message()
    await cmd_search(
        message, TR, _user(), repository, _state(), CommandObject(command="search", args="harbour")
    )

    rendered = "\n".join(str(item["text"]) for item in sent)
    assert "Secret Story" not in rendered
