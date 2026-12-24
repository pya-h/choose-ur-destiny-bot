import asyncio
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from destinies.db.connection import Database
from destinies.db.migrations import MIGRATIONS, SchemaTooNewError, apply_migrations
from destinies.db.repository import PendingTurn, Repository, StoryConflictError, StoryNotFoundError
from destinies.db.seed import seed_demo
from destinies.story.models import (
    POV,
    Difficulty,
    Language,
    SectionLength,
    Story,
    StoryCursor,
    StoryStatus,
    StreamMode,
    Tone,
    TurnKind,
    UserPreferences,
)

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def make_story(
    story_id: str,
    *,
    user_id: int = 1,
    updated_at: datetime = NOW,
    status: StoryStatus = StoryStatus.ACTIVE,
    title: str = "A Story",
) -> Story:
    return Story(
        id=story_id,
        user_id=user_id,
        title=title,
        genre="mystery",
        seed=None,
        protagonist="Mara",
        language=Language.EN,
        pov=POV.THIRD,
        tone=Tone.MYSTERIOUS,
        difficulty=Difficulty.BALANCED,
        section_length=SectionLength.SHORT,
        status=status,
        synopsis="",
        codex_json="{}",
        cover_seed=1,
        turn_count=0,
        word_count=0,
        created_at=updated_at,
        updated_at=updated_at,
        ended_at=None,
    )


async def test_connection_pragmas(database: Database) -> None:
    journal = await database.fetch_one("PRAGMA journal_mode")
    foreign_keys = await database.fetch_one("PRAGMA foreign_keys")
    busy_timeout = await database.fetch_one("PRAGMA busy_timeout")

    assert journal is not None
    assert str(journal["journal_mode"]).lower() == "wal"
    assert foreign_keys is not None
    assert int(foreign_keys["foreign_keys"]) == 1
    assert busy_timeout is not None
    assert int(busy_timeout["timeout"]) == 5_000


async def test_migrations_apply_twice(database: Database) -> None:
    await apply_migrations(database, now=NOW)
    await apply_migrations(database, now=NOW)

    tables = await database.fetch_all("SELECT name FROM sqlite_master WHERE type = 'table'")
    names = {str(row["name"]) for row in tables}

    assert {"users", "stories", "turns", "achievements", "migrations"} <= names
    rows = await database.fetch_all("SELECT COUNT(*) AS total FROM migrations")
    assert int(rows[0]["total"]) == len(MIGRATIONS)
    version = await database.fetch_one("PRAGMA user_version")
    assert version is not None
    assert int(version["user_version"]) == MIGRATIONS[-1].version


async def test_v14_migrates_an_existing_v13_database(database: Database) -> None:
    await database.execute(
        "CREATE TABLE migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    for migration in MIGRATIONS[:-1]:
        async with database.transaction() as connection:
            for statement in migration.statements:
                await connection.execute(statement)
            await connection.execute(
                "INSERT INTO migrations (version, applied_at) VALUES (?, ?)",
                (migration.version, NOW.isoformat()),
            )
        await database.execute(f"PRAGMA user_version = {migration.version}")

    await apply_migrations(database, now=NOW)

    user_columns = await database.fetch_all("PRAGMA table_info(users)")
    story_columns = await database.fetch_all("PRAGMA table_info(stories)")
    assert {"survival", "inventory", "abilities", "map"} <= {
        str(row["name"]) for row in user_columns
    }
    assert {"survival", "inventory", "abilities", "map", "map_uses", "map_last_turn"} <= {
        str(row["name"]) for row in story_columns
    }
    version = await database.fetch_one("PRAGMA user_version")
    assert version is not None
    assert int(version["user_version"]) == 14


async def test_gameplay_preferences_and_story_flags_round_trip(repository: Repository) -> None:
    await repository.upsert_user(1, "tester", "Tester", NOW)
    preferences = replace(
        UserPreferences(), survival=True, inventory=True, abilities=True, map=True
    )
    assert await repository.save_preferences(1, preferences) is True
    user = await repository.get_user(1)
    assert user is not None
    assert user.preferences == preferences

    story = replace(
        make_story("features"),
        survival=True,
        inventory=True,
        abilities=True,
        map=True,
        map_uses=2,
        map_last_turn=4,
    )
    await repository.create_story(story)
    assert await repository.get_story(1, story.id) == story


async def test_v5_streaming_values_migrate_to_typed_modes(database: Database) -> None:
    await database.execute(
        "CREATE TABLE migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    for migration in MIGRATIONS[:5]:
        for statement in migration.statements:
            await database.execute(statement)
        await database.execute(
            "INSERT INTO migrations (version, applied_at) VALUES (?, ?)",
            (migration.version, NOW.isoformat()),
        )
    await database.execute(
        "INSERT INTO users (user_id, created_at, last_seen_at, streaming) VALUES (?, ?, ?, ?)",
        (1, NOW.isoformat(), NOW.isoformat(), 1),
    )
    await database.execute(
        "INSERT INTO users (user_id, created_at, last_seen_at, streaming) VALUES (?, ?, ?, ?)",
        (2, NOW.isoformat(), NOW.isoformat(), 0),
    )

    await apply_migrations(database, now=NOW)
    repository = Repository(database)
    live = await repository.get_user(1)
    off = await repository.get_user(2)

    assert live is not None
    assert live.preferences.stream_mode is StreamMode.LIVE
    assert off is not None
    assert off.preferences.stream_mode is StreamMode.OFF


async def test_migrations_refuse_newer_schema(database: Database) -> None:
    await database.execute("PRAGMA user_version = 99")

    with pytest.raises(SchemaTooNewError):
        await apply_migrations(database)


async def test_user_round_trip_and_preferences(repository: Repository) -> None:
    created = await repository.upsert_user(10, "mara", "Mara", NOW)
    assert created.user_id == 10
    assert created.username == "mara"
    assert created.preferences == UserPreferences()
    assert created.created_at == NOW

    preferences = UserPreferences(
        language=Language.FA,
        pov=POV.FIRST,
        tone=Tone.DARK,
        difficulty=Difficulty.BRUTAL,
        section_length=SectionLength.LONG,
        preferred_provider="gemini",
        preferred_model="flash",
        stream_mode=StreamMode.OFF,
    )
    assert await repository.save_preferences(10, preferences) is True

    loaded = await repository.get_user(10)
    assert loaded is not None
    assert loaded.preferences == preferences
    assert loaded.preferences.preferred is not None
    assert str(loaded.preferences.preferred) == "gemini:flash"


async def test_upsert_preserves_preferences_and_touches_last_seen(repository: Repository) -> None:
    await repository.upsert_user(10, "mara", "Mara", NOW)
    preferences = UserPreferences(language=Language.FA)
    await repository.save_preferences(10, preferences)

    later = datetime(2026, 1, 2, 12, 0, tzinfo=UTC)
    updated = await repository.upsert_user(10, "mara2", "Mara Two", later)

    assert updated.preferences.language is Language.FA
    assert updated.username == "mara2"
    assert updated.last_seen_at == later
    assert updated.created_at == NOW


async def test_story_queries_are_scoped_to_owner(repository: Repository) -> None:
    await repository.upsert_user(1, None, None, NOW)
    await repository.upsert_user(2, None, None, NOW)
    story = make_story("story-1")
    await repository.create_story(story)

    assert await repository.get_story(1, "story-1") == story
    assert await repository.get_story(2, "story-1") is None
    assert await repository.delete_story(2, "story-1") is False
    assert await repository.delete_story(1, "story-1") is True


async def test_active_story_and_turns(repository: Repository) -> None:
    await repository.upsert_user(1, None, None, NOW)
    await repository.create_story(make_story("old", updated_at=NOW))
    await repository.create_story(make_story("new", updated_at=datetime(2026, 2, 1, tzinfo=UTC)))
    await repository.create_story(
        make_story("done", status=StoryStatus.ENDED, updated_at=datetime(2026, 3, 1, tzinfo=UTC))
    )

    active = await repository.get_active_story(1)
    assert active is not None
    assert active.id == "new"

    assert await repository.next_sequence("new") == 1
    await repository.append_turn("new", 1, TurnKind.OPENING, "first", None, NOW)
    await repository.append_turn("new", 2, TurnKind.ACTION, "look", None, NOW)
    await repository.append_turn("new", 3, TurnKind.NARRATOR, "second", "{}", NOW)
    assert await repository.next_sequence("new") == 4

    recent = await repository.recent_turns("new", 2)
    assert [turn.seq for turn in recent] == [2, 3]
    assert recent[1].kind is TurnKind.NARRATOR
    assert recent[1].meta_json == "{}"

    assert await repository.delete_turns_from("new", 3) == 1
    assert await repository.next_sequence("new") == 3


async def test_keyset_pagination_is_stable(repository: Repository) -> None:
    await repository.upsert_user(1, None, None, NOW)
    for index, story_id in enumerate(("a", "b", "c")):
        await repository.create_story(
            make_story(story_id, updated_at=datetime(2026, 1, 1, index, tzinfo=UTC))
        )

    first_page = await repository.list_stories(1, 2)
    assert [story.id for story in first_page] == ["c", "b"]

    second_page = await repository.list_stories(1, 2, StoryCursor.after(first_page[-1]))
    assert [story.id for story in second_page] == ["a"]

    assert await repository.count_stories(1) == 3


async def test_achievements_are_idempotent(repository: Repository) -> None:
    await repository.upsert_user(1, None, None, NOW)

    assert await repository.unlock_achievement(1, "first_story", NOW) is True
    assert await repository.unlock_achievement(1, "first_story", NOW) is False

    achievements = await repository.list_achievements(1)
    assert [achievement.key for achievement in achievements] == ["first_story"]


async def test_cascade_delete_removes_stories_turns_and_achievements(
    repository: Repository, database: Database
) -> None:
    story = await seed_demo(repository, now=NOW)
    await repository.unlock_achievement(1, "first_story", NOW)

    assert await repository.get_active_story(1) is not None
    assert await repository.delete_user(1) is True

    assert await repository.get_user(1) is None
    assert await repository.get_story(1, story.id) is None
    assert await repository.list_achievements(1) == ()
    turns = await database.fetch_all("SELECT COUNT(*) AS total FROM turns")
    assert int(turns[0]["total"]) == 0


async def test_foreign_keys_are_enabled(repository: Repository) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        await repository.create_story(make_story("orphan", user_id=999))


async def test_transaction_rolls_back(database: Database, repository: Repository) -> None:
    await repository.upsert_user(1, None, None, NOW)

    async def insert_then_fail() -> None:
        async with database.transaction() as connection:
            await connection.execute(
                "INSERT INTO stories (id, user_id, title, genre, language, pov, tone, "
                "difficulty, section_length, status, cover_seed, created_at, updated_at) "
                "VALUES ('x', 1, 't', 'g', 'en', 'third', 'balanced', 'balanced', "
                "'short', 'active', 1, '2026-01-01', '2026-01-01')"
            )
            raise RuntimeError("stop")

    with pytest.raises(RuntimeError, match="stop"):
        await insert_then_fail()

    assert await repository.get_story(1, "x") is None


async def test_hot_queries_use_their_indexes(database: Database) -> None:
    await apply_migrations(database)

    active_plan = await database.fetch_all(
        """
        EXPLAIN QUERY PLAN
        SELECT id FROM stories
        WHERE user_id = 1 AND status = 'active'
        ORDER BY updated_at DESC LIMIT 1
        """
    )
    context_plan = await database.fetch_all(
        """
        EXPLAIN QUERY PLAN
        SELECT id FROM turns WHERE story_id = 'x' ORDER BY seq DESC LIMIT 8
        """
    )

    assert "idx_stories_user_updated" in " ".join(str(row["detail"]) for row in active_plan)
    assert "idx_turns_story_seq" in " ".join(str(row["detail"]) for row in context_plan)


async def test_commit_story_wrong_user_rolls_back(repository: Repository) -> None:
    story = make_story("s1", user_id=1)
    await repository.upsert_user(1, None, None, NOW)
    await repository.upsert_user(2, None, None, NOW)
    await repository.commit_story(
        story, (PendingTurn(TurnKind.OPENING, "hello", None),), create=True
    )

    intruder = replace(story, user_id=2, synopsis="hijack")
    with pytest.raises(StoryNotFoundError):
        await repository.commit_story(
            intruder,
            (PendingTurn(TurnKind.NARRATOR, "x", None),),
            create=False,
            expected_updated_at=story.updated_at,
        )
    original = await repository.get_story(1, "s1")
    assert original is not None
    assert original.synopsis != "hijack"
    assert len(await repository.recent_turns("s1", 10)) == 1


async def test_undo_from_missing_story_cannot_touch_other_story_turns(
    repository: Repository,
) -> None:
    story = make_story("s1", user_id=1)
    await repository.upsert_user(1, None, None, NOW)
    await repository.upsert_user(2, None, None, NOW)
    await repository.commit_story(
        story, (PendingTurn(TurnKind.OPENING, "hello", None),), create=True
    )

    wrong = replace(story, id="s1", user_id=2, synopsis="x")
    with pytest.raises(StoryNotFoundError):
        await repository.undo_from(wrong, 1, expected_updated_at=story.updated_at)
    assert len(await repository.recent_turns("s1", 10)) == 1


async def test_commit_story_missing_story_creates_no_turns(repository: Repository) -> None:
    story = make_story("ghost", user_id=1)
    await repository.upsert_user(1, None, None, NOW)

    with pytest.raises(StoryNotFoundError):
        await repository.commit_story(
            story,
            (PendingTurn(TurnKind.NARRATOR, "x", None),),
            create=False,
            expected_updated_at=story.updated_at,
        )
    assert await repository.recent_turns("ghost", 10) == ()


async def test_nested_database_call_from_transaction_owner_raises_immediately(
    database: Database,
) -> None:
    await database.execute("CREATE TABLE probe (value INTEGER)")

    async def nested_calls() -> None:
        async with database.transaction() as connection:
            await connection.execute("INSERT INTO probe (value) VALUES (1)")
            with pytest.raises(RuntimeError, match="transaction"):
                await asyncio.wait_for(database.execute("INSERT INTO probe VALUES (2)"), 0.05)
            with pytest.raises(RuntimeError, match="transaction"):
                await asyncio.wait_for(database.insert("INSERT INTO probe VALUES (3)"), 0.05)
            with pytest.raises(RuntimeError, match="transaction"):
                await asyncio.wait_for(database.fetch_one("SELECT COUNT(*) FROM probe"), 0.05)
            with pytest.raises(RuntimeError, match="transaction"):
                await asyncio.wait_for(database.fetch_all("SELECT * FROM probe"), 0.05)
            with pytest.raises(RuntimeError, match="nested transactions"):
                async with database.transaction():
                    pass

    await asyncio.wait_for(nested_calls(), 1.0)
    rows = await database.fetch_all("SELECT value FROM probe ORDER BY value")
    assert [int(row["value"]) for row in rows] == [1]


async def test_other_task_waits_for_active_transaction_then_succeeds(database: Database) -> None:
    await database.execute("CREATE TABLE probe (value INTEGER)")
    entered = asyncio.Event()
    release = asyncio.Event()
    order: list[str] = []

    async def owner() -> None:
        async with database.transaction() as connection:
            await connection.execute("INSERT INTO probe (value) VALUES (1)")
            entered.set()
            await release.wait()
            order.append("owner-commit")

    async def waiter() -> None:
        await entered.wait()
        task = asyncio.create_task(database.execute("INSERT INTO probe (value) VALUES (2)"))
        await asyncio.sleep(0)
        assert not task.done()
        order.append("waiter-waiting")
        release.set()
        await task
        order.append("waiter-committed")

    await asyncio.wait_for(asyncio.gather(owner(), waiter()), 1.0)
    assert order == ["waiter-waiting", "owner-commit", "waiter-committed"]
    rows = await database.fetch_all("SELECT value FROM probe ORDER BY value")
    assert [int(row["value"]) for row in rows] == [1, 2]


async def test_cancelled_transaction_releases_ownership_and_lock(database: Database) -> None:
    await database.execute("CREATE TABLE probe (value INTEGER)")
    entered = asyncio.Event()

    async def own() -> None:
        async with database.transaction() as connection:
            await connection.execute("INSERT INTO probe (value) VALUES (1)")
            entered.set()
            await asyncio.Future()

    task = asyncio.create_task(own())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # the rolled-back transaction no longer blocks new work or poisons owner checks
    async with database.transaction() as connection:
        await connection.execute("INSERT INTO probe (value) VALUES (3)")
    rows = await database.fetch_all("SELECT value FROM probe ORDER BY value")
    assert [int(row["value"]) for row in rows] == [3]


async def test_commit_story_stale_snapshot_raises_conflict(repository: Repository) -> None:
    story = make_story("s1", updated_at=NOW)
    await repository.upsert_user(1, None, None, NOW)
    await repository.commit_story(
        story, (PendingTurn(TurnKind.OPENING, "hello", None),), create=True
    )
    newer_at = datetime(2026, 1, 2, tzinfo=UTC)
    newer = replace(story, synopsis="newer", updated_at=newer_at)
    await repository.commit_story(newer, (), create=False, expected_updated_at=NOW)

    stale = replace(
        story,
        synopsis="stale",
        updated_at=datetime(2026, 1, 3, tzinfo=UTC),
    )
    with pytest.raises(StoryConflictError):
        await repository.commit_story(
            stale,
            (PendingTurn(TurnKind.NARRATOR, "stale prose", None),),
            create=False,
            expected_updated_at=NOW,
        )
    stored = await repository.get_story(1, "s1")
    assert stored is not None
    assert stored.synopsis == "newer"
    assert stored.updated_at == newer_at
    assert len(await repository.recent_turns("s1", 10)) == 1

    with pytest.raises(StoryConflictError):
        await repository.undo_from(stale, 1, expected_updated_at=NOW)
    assert len(await repository.recent_turns("s1", 10)) == 1
