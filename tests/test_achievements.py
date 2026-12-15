from __future__ import annotations

from datetime import UTC, datetime

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from destinies.db.repository import Repository
from destinies.story.achievements import ACHIEVEMENTS, evaluate_achievements, list_with_status
from destinies.story.genres import all_genres
from destinies.story.models import (
    POV,
    Difficulty,
    Language,
    SectionLength,
    Story,
    StoryStatus,
    Tone,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _state() -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=1, user_id=1))


@pytest.fixture
async def repository_with_user(repository: Repository) -> Repository:
    await repository.upsert_user(1, "p", "P", NOW)
    return repository


def _story(
    *,
    story_id: str = "s1",
    user_id: int = 1,
    genre: str = "mystery",
    status: StoryStatus = StoryStatus.ACTIVE,
    difficulty: Difficulty = Difficulty.BALANCED,
    turn_count: int = 0,
    word_count: int = 0,
) -> Story:
    return Story(
        id=story_id,
        user_id=user_id,
        title="T",
        genre=genre,
        seed=None,
        protagonist=None,
        language=Language.EN,
        pov=POV.THIRD,
        tone=Tone.BALANCED,
        difficulty=difficulty,
        section_length=SectionLength.SHORT,
        status=status,
        synopsis="",
        codex_json='{"facts": []}',
        cover_seed=1,
        turn_count=turn_count,
        word_count=word_count,
        created_at=NOW,
        updated_at=NOW,
        ended_at=NOW if status.is_finished else None,
    )


async def test_first_story_unlocks(repository_with_user: Repository) -> None:
    story = _story()
    await repository_with_user.create_story(story)
    unlocked = await evaluate_achievements(
        repository_with_user, story.user_id, story, persisted=True
    )
    assert unlocked == ("first_story",)


async def test_unlock_once(repository_with_user: Repository) -> None:
    story = _story()
    await repository_with_user.create_story(story)
    first = await evaluate_achievements(repository_with_user, story.user_id, story, persisted=True)
    second = await evaluate_achievements(repository_with_user, story.user_id, story, persisted=True)
    assert first == ("first_story",)
    assert second == ()


async def test_not_persisted_does_not_unlock(repository_with_user: Repository) -> None:
    story = _story()
    await repository_with_user.create_story(story)
    unlocked = await evaluate_achievements(
        repository_with_user, story.user_id, story, persisted=False
    )
    assert unlocked == ()


async def test_first_ending_unlocks(repository_with_user: Repository) -> None:
    story = _story(status=StoryStatus.ENDED)
    await repository_with_user.create_story(story)
    unlocked = await evaluate_achievements(
        repository_with_user, story.user_id, story, persisted=True
    )
    assert "first_story" in unlocked
    assert "first_ending" in unlocked


async def test_abandoned_story_does_not_unlock_first_ending(
    repository_with_user: Repository,
) -> None:
    story = _story(status=StoryStatus.ABANDONED)
    await repository_with_user.create_story(story)
    unlocked = await evaluate_achievements(
        repository_with_user, story.user_id, story, persisted=True
    )
    assert "first_story" in unlocked
    assert "first_ending" not in unlocked


async def test_custom_genres_do_not_count_towards_genre_explorer(
    repository_with_user: Repository,
) -> None:
    for index in range(len(all_genres())):
        await repository_with_user.create_story(
            _story(story_id=f"c{index}", genre=f"custom {index}")
        )

    built_in = [genre.value for genre in all_genres()]
    assert await repository_with_user.distinct_genres(1, built_in) == 0


async def test_genre_explorer_unlocks(repository_with_user: Repository) -> None:
    for genre in all_genres():
        await repository_with_user.create_story(_story(story_id=genre.value, genre=genre.value))
    story = _story()
    await repository_with_user.create_story(story)
    unlocked = await evaluate_achievements(
        repository_with_user, story.user_id, story, persisted=True
    )
    assert "genre_explorer" in unlocked


async def test_50_turns_unlocks(repository_with_user: Repository) -> None:
    story = _story(turn_count=50)
    await repository_with_user.create_story(story)
    unlocked = await evaluate_achievements(
        repository_with_user, story.user_id, story, persisted=True
    )
    assert "50_turns" in unlocked


async def test_10k_words_unlocks(repository_with_user: Repository) -> None:
    story = _story(word_count=10_000)
    await repository_with_user.create_story(story)
    unlocked = await evaluate_achievements(
        repository_with_user, story.user_id, story, persisted=True
    )
    assert "10k_words" in unlocked


async def test_brutal_survivor_unlocks(repository_with_user: Repository) -> None:
    story = _story(status=StoryStatus.ENDED, difficulty=Difficulty.BRUTAL)
    await repository_with_user.create_story(story)
    unlocked = await evaluate_achievements(
        repository_with_user, story.user_id, story, persisted=True
    )
    assert "brutal_survivor" in unlocked


async def test_list_with_status(repository_with_user: Repository) -> None:
    story = _story()
    await repository_with_user.create_story(story)
    entries = await list_with_status(repository_with_user, story.user_id)
    assert all(not unlocked for _, unlocked in entries)
    await evaluate_achievements(repository_with_user, story.user_id, story, persisted=True)
    entries = await list_with_status(repository_with_user, story.user_id)
    assert [achievement.key for achievement, unlocked in entries if unlocked] == ["first_story"]


async def test_achievement_defs_match_keys() -> None:
    assert [achievement.key for achievement in ACHIEVEMENTS] == [
        "first_story",
        "first_ending",
        "genre_explorer",
        "50_turns",
        "10k_words",
        "brutal_survivor",
    ]


async def test_cmd_achievements_lists_entries(
    repository_with_user: Repository,
) -> None:
    from destinies.bot.i18n import translator_for
    from destinies.bot.routers.play import cmd_achievements
    from destinies.story.models import Language, User, UserPreferences
    from tests.bot_support import make_message

    story = _story()
    await repository_with_user.create_story(story)
    await evaluate_achievements(repository_with_user, story.user_id, story, persisted=True)

    message, sent = make_message()
    user = User(
        user_id=1,
        username="p",
        first_name="P",
        preferences=UserPreferences(),
        created_at=NOW,
        last_seen_at=NOW,
    )
    translator = translator_for(Language.EN)
    await cmd_achievements(message, translator, user, repository_with_user, _state())
    text = sent[0]["text"]
    assert "Achievements" in text
    assert "First story" in text
    assert "Unlocked" in text
