from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from destinies.bot.callbacks import encode
from destinies.bot.i18n import translator_for
from destinies.bot.routers.history import (
    PAGE_SIZE,
    _branch_picker,  # pyright: ignore[reportPrivateUsage]
    _decode_cursor,  # pyright: ignore[reportPrivateUsage]
    _encode_cursor,  # pyright: ignore[reportPrivateUsage]
    _read_full,  # pyright: ignore[reportPrivateUsage]
    _recap,  # pyright: ignore[reportPrivateUsage]
    _story_view,  # pyright: ignore[reportPrivateUsage]
    on_stories,
    on_story,
    show_stories,
)
from destinies.bot.session import PlaySession
from destinies.db.repository import Repository
from destinies.story.models import (
    POV,
    Difficulty,
    Language,
    SectionLength,
    Story,
    StoryStatus,
    Tone,
    TurnKind,
    User,
    UserPreferences,
)
from tests.bot_support import make_callback, make_message

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)
TR = translator_for(Language.EN)


def _story(
    story_id: str,
    *,
    user_id: int = 1,
    status: StoryStatus = StoryStatus.ENDED,
    genre: str = "mystery",
    turn_count: int = 3,
    word_count: int = 200,
    created_at: datetime = NOW,
    updated_at: datetime = NOW,
    title: str | None = None,
) -> Story:
    return Story(
        id=story_id,
        user_id=user_id,
        title=title or f"Story {story_id}",
        genre=genre,
        seed=None,
        protagonist=None,
        language=Language.EN,
        pov=POV.THIRD,
        tone=Tone.BALANCED,
        difficulty=Difficulty.BALANCED,
        section_length=SectionLength.SHORT,
        status=status,
        synopsis=f"Synopsis for {story_id}.",
        codex_json='{"facts": []}',
        cover_seed=1,
        turn_count=turn_count,
        word_count=word_count,
        created_at=created_at,
        updated_at=updated_at,
        ended_at=None,
    )


def _user() -> User:
    return User(
        user_id=1,
        username="p",
        first_name="P",
        preferences=UserPreferences(),
        created_at=NOW,
        last_seen_at=NOW,
    )


async def _make(repository: Repository, story: Story) -> None:
    await repository.create_story(story)


def test_cursor_round_trip() -> None:
    story = _story("abc123", updated_at=NOW)
    from destinies.story.models import StoryCursor

    cursor = StoryCursor.after(story)
    encoded = _encode_cursor(cursor)
    assert encoded  # URL-safe, no '=' padding
    assert "=" not in encoded
    decoded = _decode_cursor(encoded)
    assert decoded == cursor


def test_cursor_rejects_garbage() -> None:
    assert _decode_cursor("") is None
    assert _decode_cursor("nope") is None
    assert _decode_cursor("aGVsbG8") is None
    assert _decode_cursor("1" * 500) is None
    assert _decode_cursor("-1-abc") is None
    assert _decode_cursor("ffffffffffffffff-abc") is None


def test_cursor_callback_fits_telegram_limit() -> None:
    from destinies.bot.callbacks import encode
    from destinies.story.models import StoryCursor

    # realistic worst case: microsecond timestamp and a 32-character story id
    cursor = StoryCursor(
        updated_at=datetime(2026, 12, 11, 14, 22, 31, 123456, tzinfo=UTC),
        story_id="a" * 32,
    )
    encoded = _encode_cursor(cursor)
    data = encode("stories", "page", encoded)
    assert len(data.encode("utf-8")) <= 64
    assert _decode_cursor(encoded) == cursor


async def test_pagination_boundaries(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    # PAGE_SIZE stories on page 1, remainder on page 2
    total = PAGE_SIZE + 2
    for index in range(total):
        await _make(
            repository,
            _story(
                f"s{index}",
                updated_at=NOW + timedelta(minutes=index),
                created_at=NOW + timedelta(minutes=index),
            ),
        )

    first_target, first_sent = make_message()
    await show_stories(first_target, TR, _user(), repository)
    first = first_sent[-1]
    assert first["text"].count("•") == PAGE_SIZE
    markup = first["reply_markup"]
    buttons = [button for row in markup.inline_keyboard for button in row]
    next_buttons = [b for b in buttons if b.text == TR.t("btn_next_page")]
    assert len(next_buttons) == 1

    # extract cursor from callback data
    callback_data = next_buttons[0].callback_data
    assert callback_data is not None
    cursor_part = callback_data.split(".", 3)[3]
    second_target, second_sent = make_message()
    await show_stories(second_target, TR, _user(), repository, cursor=cursor_part)
    second = second_sent[-1]
    assert second["text"].count("•") == total - PAGE_SIZE
    buttons2 = [button for row in second["reply_markup"].inline_keyboard for button in row]
    assert not any(b.text == TR.t("btn_next_page") for b in buttons2)


async def test_empty_state(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    target, sent = make_message()

    await show_stories(target, TR, _user(), repository)

    assert sent[-1]["text"] == TR.t("stories_empty")


async def test_story_view_buttons_and_content(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    story = _story("abc123", status=StoryStatus.ACTIVE, title="Mara's Story")
    await _make(repository, story)
    target, sent = make_message()

    await _story_view(target, TR, _user(), repository, story.id)

    rendered = sent[-1]["text"]
    assert "Mara's Story" in rendered
    assert "mystery" in rendered.lower()
    assert story.synopsis in rendered
    buttons = [button for row in sent[-1]["reply_markup"].inline_keyboard for button in row]
    labels = {button.text for button in buttons}
    assert {
        TR.t("btn_continue"),
        TR.t("btn_recap"),
        TR.t("btn_branch"),
        TR.t("read_full_story"),
        TR.t("btn_export"),
        TR.t("btn_delete"),
    } <= labels
    data = {button.callback_data for button in buttons}
    assert f"1.menu.continue.{story.id}" in data


async def test_branch_picker_lists_section_boundaries(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    story = _story("s1", status=StoryStatus.ACTIVE)
    await _make(repository, story)
    await repository.append_turn(story.id, 1, TurnKind.OPENING, "Opening words.", None, NOW)
    await repository.append_turn(story.id, 2, TurnKind.ACTION, "I look.", None, NOW)
    await repository.append_turn(story.id, 3, TurnKind.NARRATOR, "The door opens.", None, NOW)
    target, sent = make_message()

    await _branch_picker(target, TR, _user(), repository, story.id)

    rendered = sent[-1]["text"]
    assert TR.t("branch_picker_title") in rendered
    buttons = [button for row in sent[-1]["reply_markup"].inline_keyboard for button in row]
    assert {button.text for button in buttons} == {"1", "3"}
    data = {button.callback_data for button in buttons}
    assert {f"1.story.branch_pick.s1.{seq}" for seq in (1, 3)} == data


async def test_continue_switches_to_the_chosen_active_story(repository: Repository) -> None:
    from destinies.bot.routers.menu import continue_story
    from destinies.bot.session import PlaySession

    await repository.upsert_user(1, "p", "P", NOW)
    older = _story("older", status=StoryStatus.ACTIVE, updated_at=NOW)
    newer = _story("newer", status=StoryStatus.ACTIVE, updated_at=NOW + timedelta(minutes=5))
    await _make(repository, older)
    await _make(repository, newer)
    assert (await repository.get_active_story(1)) == newer

    target, _ = make_message()
    await continue_story(target, TR, _user(), repository, PlaySession(), older.id)

    active = await repository.get_active_story(1)
    assert active is not None
    assert active.id == older.id


async def test_continue_falls_back_to_the_active_story_when_the_requested_one_finished(
    repository: Repository,
) -> None:
    from destinies.bot.routers.menu import continue_story
    from destinies.bot.session import PlaySession

    await repository.upsert_user(1, "p", "P", NOW)
    active = _story("active", status=StoryStatus.ACTIVE, title="Ongoing", updated_at=NOW)
    finished = _story(
        "done", status=StoryStatus.ENDED, title="Closed", updated_at=NOW + timedelta(minutes=5)
    )
    await _make(repository, active)
    await _make(repository, finished)

    target, sent = make_message()
    await continue_story(target, TR, _user(), repository, PlaySession(), finished.id)

    assert "Ongoing" in sent[-1]["text"]
    assert "Closed" not in sent[-1]["text"]


async def test_recap_uses_synopsis_and_last_two_or_three_beats(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    story = _story("s1", status=StoryStatus.ACTIVE)
    await _make(repository, story)
    for seq in range(1, 9, 2):
        await repository.append_turn(
            story.id,
            seq,
            TurnKind.OPENING if seq == 1 else TurnKind.NARRATOR,
            f"Beat {(seq + 1) // 2}.",
            None,
            NOW,
        )
        await repository.append_turn(story.id, seq + 1, TurnKind.ACTION, "go", None, NOW)
    target, sent = make_message()

    await _recap(target, TR, _user(), repository, story.id)

    rendered = sent[-1]["text"]
    assert story.synopsis in rendered
    assert all(f"Beat {beat}." in rendered for beat in (2, 3, 4))
    assert "Beat 1." not in rendered  # only the last three sections


def test_pack_messages_joins_sections_and_respects_the_limit() -> None:
    from destinies.bot.routers.history import pack_messages

    assert pack_messages(["One.", "Two."]) == ["One.\n\nTwo."]
    packed = pack_messages(["a" * 30, "b" * 30, "c" * 30], limit=70)
    assert packed == ["a" * 30 + "\n\n" + "b" * 30, "c" * 30]
    long_section = " ".join(["word"] * 40)
    assert all(len(message) <= 50 for message in pack_messages([long_section], limit=50))


async def test_read_full_sends_a_file_for_long_stories(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    story = _story("s1", status=StoryStatus.ENDED)
    await _make(repository, story)
    for seq in range(1, 13):
        await repository.append_turn(story.id, seq, TurnKind.NARRATOR, "x " * 2_000, None, NOW)
    target, sent = make_message()
    documents: list[object] = []

    async def answer_document(document: object, **kwargs: object) -> None:
        documents.append(document)

    object.__setattr__(target, "answer_document", answer_document)

    await _read_full(target, TR, _user(), repository, story.id)

    assert len(documents) == 1
    assert sent == []


async def test_read_full_story_sends_only_narrator_rows(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    story = _story("s1", status=StoryStatus.ENDED)
    await _make(repository, story)
    await repository.append_turn(story.id, 1, TurnKind.OPENING, "Opening words.", None, NOW)
    await repository.append_turn(story.id, 2, TurnKind.ACTION, "SECRET ACTION", None, NOW)
    await repository.append_turn(story.id, 3, TurnKind.NARRATOR, "Middle words.", None, NOW)
    await repository.append_turn(story.id, 4, TurnKind.ACTION, "SECRET2", None, NOW)
    await repository.append_turn(story.id, 5, TurnKind.NARRATOR, "Final words.", None, NOW)
    target, sent = make_message()

    await _read_full(target, TR, _user(), repository, story.id)

    rendered = "\n".join(item["text"] for item in sent)
    assert "Opening words." in rendered
    assert "Middle words." in rendered
    assert "Final words." in rendered
    assert "SECRET ACTION" not in rendered
    assert "SECRET2" not in rendered


async def test_story_read_opens_that_story_not_latest(repository: Repository) -> None:
    from destinies.bot.routers.history import on_story
    from tests.bot_support import make_callback

    await repository.upsert_user(1, "p", "P", NOW)
    first = _story("s1", status=StoryStatus.ENDED, updated_at=NOW)
    await _make(repository, first)
    await repository.append_turn(first.id, 1, TurnKind.OPENING, "First story words.", None, NOW)

    second = _story("s2", status=StoryStatus.ENDED, updated_at=NOW + timedelta(hours=1))
    await _make(repository, second)
    await repository.append_turn(second.id, 1, TurnKind.OPENING, "Second story words.", None, NOW)

    message, sent = make_message()
    callback, _answered = make_callback("1.story.read.s1", message=message, user_id=1)

    await on_story(callback, TR, _user(), repository)

    rendered = "\n".join(item["text"] for item in sent)
    assert "First story words." in rendered
    assert "Second story words." not in rendered


async def test_delete_removes_story_and_turns(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    story = _story("s1", status=StoryStatus.ACTIVE)
    await _make(repository, story)
    await repository.append_turn(story.id, 1, TurnKind.OPENING, "Hello.", None, NOW)

    assert await repository.delete_story(1, story.id) is True
    assert await repository.get_story(1, story.id) is None
    assert await repository.recent_turns(story.id, 10) == ()
    assert await repository.get_active_story(1) is None


async def test_bulk_delete_finished_requires_confirmation_and_is_user_scoped(
    repository: Repository,
) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.upsert_user(2, "q", "Q", NOW)
    await _make(repository, _story("active", status=StoryStatus.ACTIVE))
    await _make(repository, _story("finished", status=StoryStatus.ENDED))
    await _make(repository, _story("other", user_id=2, status=StoryStatus.GAME_OVER))
    message, sent = make_message()

    confirm, _ = make_callback(encode("stories", "delete_finished"), message=message, user_id=1)
    await on_stories(confirm, TR, _user(), repository)
    assert await repository.get_story(1, "finished") is not None
    confirm_delete, _ = make_callback(
        encode("stories", "delete_finished_confirm"), message=message, user_id=1
    )
    await on_stories(confirm_delete, TR, _user(), repository)

    assert await repository.get_story(1, "active") is not None
    assert await repository.get_story(1, "finished") is None
    assert await repository.get_story(2, "other") is not None
    assert any(TR.t("delete_finished_done") in str(item["text"]) for item in sent)


async def test_single_story_delete_requires_confirmation(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    story = _story("single", status=StoryStatus.ENDED)
    await _make(repository, story)
    message, sent = make_message()
    session = PlaySession()
    delete, _ = make_callback(encode("story", "delete", story.id), message=message, user_id=1)

    await on_story(delete, TR, _user(), repository, session)

    assert await repository.get_story(1, story.id) is not None
    confirm, _ = make_callback(
        encode("story", "delete_confirm", story.id), message=message, user_id=1
    )
    await on_story(confirm, TR, _user(), repository, session)

    assert await repository.get_story(1, story.id) is None
    assert any(TR.t("delete_done") in str(item["text"]) for item in sent)


async def test_active_story_deletion_waits_for_the_play_session_lock(
    repository: Repository,
) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    story = _story("active-delete", status=StoryStatus.ACTIVE)
    await _make(repository, story)
    message, _sent = make_message()
    callback, _ = make_callback(
        encode("story", "delete_confirm", story.id), message=message, user_id=1
    )
    session = PlaySession()

    async with session.exclusive():
        deletion = asyncio.create_task(on_story(callback, TR, _user(), repository, session))
        await asyncio.sleep(0)
        assert not deletion.done()

    await deletion
    assert await repository.get_story(1, story.id) is None


async def test_abandoned_stories_do_not_count_as_finished(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await _make(repository, _story("a", status=StoryStatus.ENDED))
    await _make(repository, _story("b", status=StoryStatus.ABANDONED))

    stats = await repository.story_stats(1)

    assert stats.stories_started == 2
    assert stats.stories_finished == 1


async def test_stats_aggregate_matches_a_seeded_fixture(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await _make(
        repository,
        _story("a", status=StoryStatus.ENDED, genre="mystery", turn_count=3, word_count=100),
    )
    await _make(
        repository,
        _story("b", status=StoryStatus.ACTIVE, genre="mystery", turn_count=5, word_count=250),
    )
    await _make(
        repository,
        _story("c", status=StoryStatus.GAME_OVER, genre="fantasy", turn_count=7, word_count=400),
    )
    await _make(
        repository,
        _story(
            "d", user_id=1, status=StoryStatus.ENDED, genre="fantasy", turn_count=1, word_count=50
        ),
    )

    stats = await repository.story_stats(1, today="2026-01-01")

    assert stats.stories_started == 4
    assert stats.stories_finished == 3
    assert stats.total_turns == 16
    assert stats.total_words == 800
    # mystery 2, fantasy 2 tie broken alphabetically
    assert stats.favourite_genre == "fantasy"


async def test_current_streak(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    for offset in range(4):  # 4 consecutive days incl. today
        day = NOW - timedelta(days=offset)
        await _make(repository, _story(f"s{offset}", created_at=day, updated_at=day))
    await _make(
        repository,
        _story("old", created_at=NOW - timedelta(days=5), updated_at=NOW - timedelta(days=5)),
    )

    stats = await repository.story_stats(1, today=NOW.date().isoformat())

    assert stats.current_streak == 4


async def test_undo_refused_when_finished(repository: Repository) -> None:
    from typing import cast

    from destinies.llm.router import LlmRouter
    from destinies.story.engine import EngineConfig, StoryEngine, UndoUnavailableError

    engine = StoryEngine(
        repository, cast("LlmRouter", object()), EngineConfig(context_tokens=1_000)
    )
    story = replace(_story("x", status=StoryStatus.ENDED))

    with pytest.raises(UndoUnavailableError):
        await engine.undo(story)
