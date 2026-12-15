"""Achievement checks evaluated on story milestones; unlock exactly once."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from destinies.db.repository import Repository
from destinies.story.genres import all_genres
from destinies.story.models import Difficulty, Story, StoryStatus
from destinies.timeutil import utc_now

type Clock = Callable[[], datetime]


@dataclass(frozen=True, slots=True)
class AchievementDef:
    key: str
    title_key: str
    description_key: str


ACHIEVEMENTS: tuple[AchievementDef, ...] = (
    AchievementDef("first_story", "achievement_first_story", "achievement_first_story_desc"),
    AchievementDef("first_ending", "achievement_first_ending", "achievement_first_ending_desc"),
    AchievementDef(
        "genre_explorer", "achievement_genre_explorer", "achievement_genre_explorer_desc"
    ),
    AchievementDef("50_turns", "achievement_50_turns", "achievement_50_turns_desc"),
    AchievementDef("10k_words", "achievement_10k_words", "achievement_10k_words_desc"),
    AchievementDef(
        "brutal_survivor", "achievement_brutal_survivor", "achievement_brutal_survivor_desc"
    ),
)

_BY_KEY = {achievement.key: achievement for achievement in ACHIEVEMENTS}


def achievement_for(key: str) -> AchievementDef | None:
    return _BY_KEY.get(key)


async def evaluate_achievements(
    repository: Repository,
    user_id: int,
    story: Story,
    *,
    persisted: bool,
    now: datetime | None = None,
    clock: Clock = utc_now,
) -> tuple[str, ...]:
    """Check unlock conditions; return keys that were unlocked for the first time."""
    if not persisted:
        return ()
    timestamp = now or clock()
    stats = await repository.story_stats(user_id, today=timestamp.date().isoformat())
    already = {achievement.key for achievement in await repository.list_achievements(user_id)}
    built_in = all_genres()
    genre_count = await repository.distinct_genres(user_id, [genre.value for genre in built_in])

    conditions: dict[str, bool] = {
        "first_story": stats.stories_started >= 1,
        "first_ending": stats.stories_finished >= 1,
        "genre_explorer": genre_count >= len(built_in),
        "50_turns": stats.total_turns >= 50,
        "10k_words": stats.total_words >= 10_000,
        "brutal_survivor": story.difficulty is Difficulty.BRUTAL
        and story.status is StoryStatus.ENDED,
    }

    unlocked: list[str] = []
    for achievement in ACHIEVEMENTS:
        if achievement.key in already:
            continue
        if not conditions.get(achievement.key, False):
            continue
        if await repository.unlock_achievement(user_id, achievement.key, timestamp):
            unlocked.append(achievement.key)
    return tuple(unlocked)


async def list_with_status(
    repository: Repository, user_id: int
) -> list[tuple[AchievementDef, bool]]:
    unlocked = {achievement.key for achievement in await repository.list_achievements(user_id)}
    return [(achievement, achievement.key in unlocked) for achievement in ACHIEVEMENTS]
