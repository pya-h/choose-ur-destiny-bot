"""Hand-written queries for users, stories, turns and achievements."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import NoReturn

import aiosqlite

from destinies.db import rows
from destinies.db.connection import Database
from destinies.story.models import (
    POV,
    Achievement,
    Difficulty,
    ExportFormat,
    Language,
    SectionLength,
    Story,
    StoryCursor,
    StoryStatus,
    StreamMode,
    Tone,
    Turn,
    TurnKind,
    User,
    UserPreferences,
)
from destinies.timeutil import to_iso, utc_date

_STORY_COLUMNS = (
    "id, user_id, title, genre, seed, protagonist, language, pov, tone, difficulty, "
    "section_length, status, synopsis, codex_json, cover_seed, turn_count, word_count, "
    "created_at, updated_at, ended_at, fate_dice, state_json, "
    "parent_story_id, forked_at_seq, survival, inventory, abilities, map, map_uses, map_last_turn"
)
_TURN_COLUMNS = "id, story_id, seq, kind, text, meta_json, created_at"
_USER_COLUMNS = (
    "user_id, username, first_name, language, pov, tone, difficulty, section_length, "
    "preferred_provider, preferred_model, survival, inventory, abilities, map, "
    "created_at, last_seen_at, onboarded, "
    "export_format, stream_mode, digest_opt_in, digest_last_sent_at"
)

_STORY_VALUES = (
    ":id, :user_id, :title, :genre, :seed, :protagonist, :language, :pov, :tone, "
    ":difficulty, :section_length, :status, :synopsis, :codex_json, :cover_seed, "
    ":turn_count, :word_count, :created_at, :updated_at, :ended_at, :fate_dice, :state_json, "
    ":parent_story_id, :forked_at_seq, :survival, :inventory, :abilities, :map, "
    ":map_uses, :map_last_turn"
)
_STORY_UPDATE_COLUMNS = (
    "title",
    "genre",
    "seed",
    "protagonist",
    "language",
    "pov",
    "tone",
    "difficulty",
    "section_length",
    "status",
    "synopsis",
    "codex_json",
    "cover_seed",
    "turn_count",
    "word_count",
    "updated_at",
    "ended_at",
    "fate_dice",
    "state_json",
    "parent_story_id",
    "forked_at_seq",
    "survival",
    "inventory",
    "abilities",
    "map",
    "map_uses",
    "map_last_turn",
)
_STORY_UPDATE_SQL = (
    "UPDATE stories SET "
    + ", ".join(f"{column} = :{column}" for column in _STORY_UPDATE_COLUMNS)
    + " WHERE id = :id AND user_id = :user_id AND updated_at = :expected_updated_at"
)


class StoryNotFoundError(Exception):
    pass


class StoryConflictError(Exception):
    """The story was changed by another writer since the caller read it."""


_FTS_TOKEN = re.compile(r"\w+", re.UNICODE)


def _fts_query(raw: str) -> str | None:
    """Build a safe FTS5 MATCH query: each word quoted, implicit AND; None if no tokens."""
    terms = _FTS_TOKEN.findall(raw)
    if not terms:
        return None
    return " ".join(f'"{term}"' for term in terms)


@dataclass(frozen=True, slots=True)
class PendingTurn:
    kind: TurnKind
    text: str
    meta_json: str | None


@dataclass(frozen=True, slots=True)
class DailyAttempt:
    user_id: int
    day: str
    story_id: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class SearchResult:
    story_id: str
    story_title: str
    seq: int
    kind: TurnKind
    snippet: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class StoryStats:
    stories_started: int
    stories_finished: int
    total_turns: int
    total_words: int
    favourite_genre: str | None
    current_streak: int


class Repository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def get_user(self, user_id: int) -> User | None:
        row = await self._db.fetch_one(
            f"SELECT {_USER_COLUMNS} FROM users WHERE user_id = ?", (user_id,)
        )
        return None if row is None else _user_from_row(row)

    async def upsert_user(
        self,
        user_id: int,
        username: str | None,
        first_name: str | None,
        now: datetime,
    ) -> User:
        async with self._db.transaction() as connection:
            await connection.execute(
                """
                INSERT INTO users (user_id, username, first_name, created_at, last_seen_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                  username = excluded.username,
                  first_name = excluded.first_name,
                  last_seen_at = excluded.last_seen_at
                """,
                (user_id, username, first_name, to_iso(now), to_iso(now)),
            )
            cursor = await connection.execute(
                f"SELECT {_USER_COLUMNS} FROM users WHERE user_id = ?", (user_id,)
            )
            row = await cursor.fetchone()
            await cursor.close()
        if row is None:
            raise RuntimeError(f"user {user_id} vanished after upsert")
        return _user_from_row(row)

    async def set_language(
        self, user_id: int, language: Language, *, onboarded: bool = True
    ) -> bool:
        changed = await self._db.execute(
            "UPDATE users SET language = ?, onboarded = ? WHERE user_id = ?",
            (language.value, int(onboarded), user_id),
        )
        return changed > 0

    async def save_preferences(self, user_id: int, preferences: UserPreferences) -> bool:
        changed = await self._db.execute(
            """
            UPDATE users
            SET language = ?, pov = ?, tone = ?, difficulty = ?, section_length = ?,
                survival = ?, inventory = ?, abilities = ?, map = ?,
                preferred_provider = ?, preferred_model = ?, export_format = ?, stream_mode = ?
            WHERE user_id = ?
            """,
            (
                preferences.language.value,
                preferences.pov.value,
                preferences.tone.value,
                preferences.difficulty.value,
                preferences.section_length.value,
                int(preferences.survival),
                int(preferences.inventory),
                int(preferences.abilities),
                int(preferences.map),
                preferences.preferred_provider,
                preferences.preferred_model,
                preferences.export_format.value,
                preferences.stream_mode.value,
                user_id,
            ),
        )
        return changed > 0

    async def set_digest_opt_in(self, user_id: int, enabled: bool) -> bool:
        changed = await self._db.execute(
            "UPDATE users SET digest_opt_in = ? WHERE user_id = ?",
            (int(enabled), user_id),
        )
        return changed > 0

    async def set_digest_last_sent_at(self, user_id: int, sent_at: datetime) -> bool:
        changed = await self._db.execute(
            "UPDATE users SET digest_last_sent_at = ? WHERE user_id = ?",
            (to_iso(sent_at), user_id),
        )
        return changed > 0

    async def list_digest_users(self) -> tuple[User, ...]:
        rows_ = await self._db.fetch_all(
            f"SELECT {_USER_COLUMNS} FROM users WHERE digest_opt_in = 1"
        )
        return tuple(_user_from_row(row) for row in rows_)

    async def list_unfinished_stories(self, user_id: int) -> tuple[Story, ...]:
        rows_ = await self._db.fetch_all(
            f"SELECT {_STORY_COLUMNS} FROM stories "
            "WHERE user_id = ? AND status = ? ORDER BY updated_at DESC, id DESC",
            (user_id, StoryStatus.ACTIVE.value),
        )
        return tuple(_story_from_row(row) for row in rows_)

    async def delete_user(self, user_id: int) -> bool:
        deleted = await self._db.execute("DELETE FROM users WHERE user_id = ?", (user_id,))
        return deleted > 0

    async def claim_update(self, update_id: int, *, now: datetime) -> bool:
        """Return True once per Telegram update_id; duplicates are ignored."""
        inserted = await self._db.execute(
            "INSERT OR IGNORE INTO processed_updates (update_id, processed_at) VALUES (?, ?)",
            (update_id, to_iso(now)),
        )
        return inserted > 0

    async def release_update(self, update_id: int) -> None:
        """Let an interrupted update be retried instead of losing it."""
        await self._db.execute("DELETE FROM processed_updates WHERE update_id = ?", (update_id,))

    async def create_story(self, story: Story) -> None:
        await self._db.execute(
            f"INSERT INTO stories ({_STORY_COLUMNS}) VALUES ({_STORY_VALUES})",
            _story_parameters(story),
        )

    async def commit_story(
        self,
        story: Story,
        turns: Sequence[PendingTurn],
        *,
        create: bool,
        expected_updated_at: datetime | None = None,
    ) -> tuple[int, ...]:
        """Persist a story state and its new turns in one transaction.

        Updates use optimistic concurrency: ``expected_updated_at`` must match the
        snapshot the turn was derived from, otherwise ``StoryConflictError`` is raised.
        """
        async with self._db.transaction() as connection:
            if create:
                await connection.execute(
                    f"INSERT INTO stories ({_STORY_COLUMNS}) VALUES ({_STORY_VALUES})",
                    _story_parameters(story),
                )
            else:
                if expected_updated_at is None:
                    raise ValueError("expected_updated_at is required when updating a story")
                update_cursor = await connection.execute(
                    _STORY_UPDATE_SQL, _story_update_parameters(story, expected_updated_at)
                )
                updated = update_cursor.rowcount
                await update_cursor.close()
                if updated != 1:
                    await _raise_story_update_error(connection, story)
            next_seq = await _next_sequence(connection, story.id)
            identifiers: list[int] = []
            for offset, turn in enumerate(turns):
                cursor = await connection.execute(
                    "INSERT INTO turns (story_id, seq, kind, text, meta_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        story.id,
                        next_seq + offset,
                        turn.kind.value,
                        turn.text,
                        turn.meta_json,
                        to_iso(story.updated_at),
                    ),
                )
                identifier = cursor.lastrowid
                await cursor.close()
                identifiers.append(identifier or 0)
            return tuple(identifiers)

    async def undo_from(
        self, story: Story, first_seq: int, *, expected_updated_at: datetime
    ) -> int:
        """Delete turns from a sequence and restore the story state atomically."""
        async with self._db.transaction() as connection:
            update_cursor = await connection.execute(
                _STORY_UPDATE_SQL, _story_update_parameters(story, expected_updated_at)
            )
            updated = update_cursor.rowcount
            await update_cursor.close()
            if updated != 1:
                await _raise_story_update_error(connection, story)
            cursor = await connection.execute(
                "DELETE FROM turns WHERE story_id = ? AND seq >= ?", (story.id, first_seq)
            )
            deleted = cursor.rowcount
            await cursor.close()
            return deleted

    async def get_story(self, user_id: int, story_id: str) -> Story | None:
        row = await self._db.fetch_one(
            f"SELECT {_STORY_COLUMNS} FROM stories WHERE id = ? AND user_id = ?",
            (story_id, user_id),
        )
        return None if row is None else _story_from_row(row)

    async def get_active_story(self, user_id: int) -> Story | None:
        row = await self._db.fetch_one(
            f"""
            SELECT {_STORY_COLUMNS} FROM stories
            WHERE user_id = ? AND status = ?
            ORDER BY updated_at DESC, id DESC
            LIMIT 1
            """,
            (user_id, StoryStatus.ACTIVE.value),
        )
        return None if row is None else _story_from_row(row)

    async def touch_story(self, user_id: int, story_id: str, *, updated_at: datetime) -> bool:
        """Mark a story as the most recent one; the play loop routes actions to it."""
        changed = await self._db.execute(
            "UPDATE stories SET updated_at = ? WHERE id = ? AND user_id = ? AND status = ?",
            (to_iso(updated_at), story_id, user_id, StoryStatus.ACTIVE.value),
        )
        return changed > 0

    async def list_stories(
        self, user_id: int, limit: int, before: StoryCursor | None = None
    ) -> tuple[Story, ...]:
        if limit < 1:
            raise ValueError("limit must be positive")
        if before is None:
            rows_ = await self._db.fetch_all(
                f"""
                SELECT {_STORY_COLUMNS} FROM stories
                WHERE user_id = ?
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (user_id, limit),
            )
        else:
            rows_ = await self._db.fetch_all(
                f"""
                SELECT {_STORY_COLUMNS} FROM stories
                WHERE user_id = ?
                  AND (updated_at < ? OR (updated_at = ? AND id < ?))
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (
                    user_id,
                    to_iso(before.updated_at),
                    to_iso(before.updated_at),
                    before.story_id,
                    limit,
                ),
            )
        return tuple(_story_from_row(row) for row in rows_)

    async def list_all_stories(self, user_id: int) -> tuple[Story, ...]:
        rows_ = await self._db.fetch_all(
            f"SELECT {_STORY_COLUMNS} FROM stories WHERE user_id = ? "
            "ORDER BY updated_at DESC, id DESC",
            (user_id,),
        )
        return tuple(_story_from_row(row) for row in rows_)

    async def count_stories(self, user_id: int) -> int:
        row = await self._db.fetch_one(
            "SELECT COUNT(*) AS total FROM stories WHERE user_id = ?", (user_id,)
        )
        if row is None:
            raise RuntimeError("COUNT(*) returned no row")
        return rows.integer(row, "total")

    async def delete_story(self, user_id: int, story_id: str) -> bool:
        deleted = await self._db.execute(
            "DELETE FROM stories WHERE id = ? AND user_id = ?", (story_id, user_id)
        )
        return deleted > 0

    async def delete_finished_stories(self, user_id: int) -> int:
        # "finished" means any non-active story (ended, game_over, abandoned)
        deleted = await self._db.execute(
            "DELETE FROM stories WHERE user_id = ? AND status != ?",
            (user_id, StoryStatus.ACTIVE.value),
        )
        return deleted

    async def update_map_state(
        self,
        story_id: str,
        *,
        state_json: str,
        map_uses: int,
        map_last_turn: int,
        updated_at: datetime,
    ) -> None:
        await self._db.execute(
            "UPDATE stories SET state_json = ?, map_uses = ?, map_last_turn = ?, updated_at = ? "
            "WHERE id = ?",
            (state_json, map_uses, map_last_turn, to_iso(updated_at), story_id),
        )

    async def append_turn(
        self,
        story_id: str,
        seq: int,
        kind: TurnKind,
        text: str,
        meta_json: str | None,
        created_at: datetime,
    ) -> int:
        return await self._db.insert(
            """
            INSERT INTO turns (story_id, seq, kind, text, meta_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (story_id, seq, kind.value, text, meta_json, to_iso(created_at)),
        )

    async def next_sequence(self, story_id: str) -> int:
        row = await self._db.fetch_one(
            "SELECT COALESCE(MAX(seq), 0) + 1 AS next FROM turns WHERE story_id = ?",
            (story_id,),
        )
        if row is None:
            raise RuntimeError("next sequence query returned no row")
        return rows.integer(row, "next")

    async def recent_turns(self, story_id: str, limit: int) -> tuple[Turn, ...]:
        if limit < 1:
            raise ValueError("limit must be positive")
        rows_ = await self._db.fetch_all(
            f"""
            SELECT {_TURN_COLUMNS} FROM turns
            WHERE story_id = ?
            ORDER BY seq DESC
            LIMIT ?
            """,
            (story_id, limit),
        )
        return tuple(_turn_from_row(row) for row in reversed(rows_))

    async def all_turns(self, story_id: str) -> tuple[Turn, ...]:
        rows_ = await self._db.fetch_all(
            f"SELECT {_TURN_COLUMNS} FROM turns WHERE story_id = ? ORDER BY seq",
            (story_id,),
        )
        return tuple(_turn_from_row(row) for row in rows_)

    async def recent_narrator(self, story_id: str, limit: int = 3) -> tuple[Turn, ...]:
        if limit < 1:
            raise ValueError("limit must be positive")
        rows_ = await self._db.fetch_all(
            f"""
            SELECT {_TURN_COLUMNS} FROM turns
            WHERE story_id = ? AND kind IN ('narrator', 'opening')
            ORDER BY seq DESC
            LIMIT ?
            """,
            (story_id, limit),
        )
        return tuple(_turn_from_row(row) for row in reversed(rows_))

    async def delete_turns_from(self, story_id: str, seq: int) -> int:
        return await self._db.execute(
            "DELETE FROM turns WHERE story_id = ? AND seq >= ?", (story_id, seq)
        )

    async def repair_orphan_actions(self) -> int:
        """Remove action turns left without their narrator and recount counters."""
        async with self._db.transaction() as connection:
            cursor = await connection.execute(
                """
                SELECT id, story_id FROM turns
                WHERE kind = 'action'
                  AND NOT EXISTS (
                    SELECT 1 FROM turns AS narrator
                    WHERE narrator.story_id = turns.story_id
                      AND narrator.seq = turns.seq + 1
                      AND narrator.kind = 'narrator'
                  )
                """
            )
            orphans = list(await cursor.fetchall())
            await cursor.close()
            if not orphans:
                return 0
            for orphan in orphans:
                await connection.execute("DELETE FROM turns WHERE id = ?", (orphan["id"],))
            for story_id in {orphan["story_id"] for orphan in orphans}:
                await _recompute_counters(connection, story_id)
        return len(orphans)

    async def distinct_genres(self, user_id: int, among: Sequence[str]) -> int:
        """Count the distinct genres a user played, limited to `among` (e.g. built-ins)."""
        if not among:
            return 0
        placeholders = ", ".join("?" for _ in among)
        row = await self._db.fetch_one(
            "SELECT COUNT(DISTINCT genre) AS value FROM stories "
            f"WHERE user_id = ? AND genre IN ({placeholders})",
            (user_id, *among),
        )
        return rows.integer(row, "value") if row is not None else 0

    async def story_stats(self, user_id: int, *, today: str | None = None) -> StoryStats:
        async def scalar(sql: str, params: Sequence[object]) -> int:
            row = await self._db.fetch_one(sql, params)
            return rows.integer(row, "value") if row is not None else 0

        started = await scalar(
            "SELECT COUNT(*) AS value FROM stories WHERE user_id = ?", (user_id,)
        )
        finished = await scalar(
            "SELECT COUNT(*) AS value FROM stories "
            "WHERE user_id = ? AND status IN ('ended', 'game_over')",
            (user_id,),
        )
        total_turns = await scalar(
            "SELECT COALESCE(SUM(turn_count), 0) AS value FROM stories WHERE user_id = ?",
            (user_id,),
        )
        total_words = await scalar(
            "SELECT COALESCE(SUM(word_count), 0) AS value FROM stories WHERE user_id = ?",
            (user_id,),
        )
        favourite_row = await self._db.fetch_one(
            """
            SELECT genre FROM stories WHERE user_id = ?
            GROUP BY genre ORDER BY COUNT(*) DESC, genre ASC LIMIT 1
            """,
            (user_id,),
        )
        streak_row = await self._db.fetch_one(
            _STREAK_SQL, {"user_id": user_id, "today": today or utc_date()}
        )
        return StoryStats(
            stories_started=started,
            stories_finished=finished,
            total_turns=total_turns,
            total_words=total_words,
            favourite_genre=rows.optional_text(favourite_row, "genre") if favourite_row else None,
            current_streak=rows.integer(streak_row, "value") if streak_row is not None else 0,
        )

    async def unlock_achievement(self, user_id: int, key: str, now: datetime) -> bool:
        inserted = await self._db.execute(
            """
            INSERT OR IGNORE INTO achievements (user_id, key, unlocked_at)
            VALUES (?, ?, ?)
            """,
            (user_id, key, to_iso(now)),
        )
        return inserted > 0

    async def list_achievements(self, user_id: int) -> tuple[Achievement, ...]:
        rows_ = await self._db.fetch_all(
            "SELECT user_id, key, unlocked_at FROM achievements WHERE user_id = ? ORDER BY key",
            (user_id,),
        )
        return tuple(_achievement_from_row(row) for row in rows_)

    async def get_daily_attempt(self, user_id: int, day: str) -> DailyAttempt | None:
        row = await self._db.fetch_one(
            "SELECT user_id, day, story_id, created_at FROM daily_attempts "
            "WHERE user_id = ? AND day = ?",
            (user_id, day),
        )
        return None if row is None else _daily_attempt_from_row(row)

    async def list_daily_attempts(self, user_id: int) -> tuple[DailyAttempt, ...]:
        rows_ = await self._db.fetch_all(
            "SELECT user_id, day, story_id, created_at FROM daily_attempts "
            "WHERE user_id = ? ORDER BY day",
            (user_id,),
        )
        return tuple(_daily_attempt_from_row(row) for row in rows_)

    async def record_daily_attempt(
        self, user_id: int, day: str, story_id: str, *, created_at: datetime
    ) -> bool:
        inserted = await self._db.execute(
            "INSERT OR IGNORE INTO daily_attempts (user_id, day, story_id, created_at) "
            "VALUES (?, ?, ?, ?)",
            (user_id, day, story_id, to_iso(created_at)),
        )
        return inserted > 0

    async def save_seed_code(self, code: str, setup_json: str, *, created_at: datetime) -> None:
        await self._db.execute(
            "INSERT OR IGNORE INTO seed_codes (code, setup_json, created_at) VALUES (?, ?, ?)",
            (code, setup_json, to_iso(created_at)),
        )

    async def get_seed_code(self, code: str) -> str | None:
        row = await self._db.fetch_one("SELECT setup_json FROM seed_codes WHERE code = ?", (code,))
        return None if row is None else rows.text(row, "setup_json")

    async def daily_best_turns(self, user_id: int) -> int:
        row = await self._db.fetch_one(
            """
            SELECT COALESCE(MAX(s.turn_count), 0) AS value
            FROM daily_attempts AS d
            JOIN stories AS s ON s.id = d.story_id
            WHERE d.user_id = ?
            """,
            (user_id,),
        )
        return rows.integer(row, "value") if row is not None else 0

    async def search(self, user_id: int, query: str, limit: int = 20) -> tuple[SearchResult, ...]:
        match = _fts_query(query)
        if match is None:
            return ()
        if limit < 1:
            raise ValueError("limit must be positive")
        rows_ = await self._db.fetch_all(
            """
            SELECT t.story_id AS story_id, t.seq AS seq, t.kind AS kind, t.created_at AS created_at,
                   s.title AS story_title,
                   snippet(turns_fts, 0, '', '', '…', 24) AS snippet
            FROM turns_fts
            JOIN turns AS t ON t.id = turns_fts.rowid
            JOIN stories AS s ON s.id = t.story_id
            WHERE turns_fts MATCH ?
              AND s.user_id = ?
              AND t.kind IN ('narrator', 'opening')
            ORDER BY bm25(turns_fts)
            LIMIT ?
            """,
            (match, user_id, limit),
        )
        return tuple(
            SearchResult(
                story_id=rows.text(row, "story_id"),
                story_title=rows.text(row, "story_title"),
                seq=rows.integer(row, "seq"),
                kind=TurnKind(rows.text(row, "kind")),
                snippet=rows.text(row, "snippet"),
                created_at=rows.timestamp(row, "created_at"),
            )
            for row in rows_
        )


def _story_update_parameters(story: Story, expected_updated_at: datetime) -> dict[str, object]:
    parameters = _story_parameters(story)
    parameters["expected_updated_at"] = to_iso(expected_updated_at)
    return parameters


async def _raise_story_update_error(connection: aiosqlite.Connection, story: Story) -> NoReturn:
    cursor = await connection.execute(
        "SELECT 1 FROM stories WHERE id = ? AND user_id = ?", (story.id, story.user_id)
    )
    row = await cursor.fetchone()
    await cursor.close()
    if row is None:
        raise StoryNotFoundError(f"story {story.id} not found for user {story.user_id}")
    raise StoryConflictError(f"story {story.id} changed since it was read")


def _story_parameters(story: Story) -> dict[str, object]:
    return {
        "id": story.id,
        "user_id": story.user_id,
        "title": story.title,
        "genre": story.genre,
        "seed": story.seed,
        "protagonist": story.protagonist,
        "language": story.language.value,
        "pov": story.pov.value,
        "tone": story.tone.value,
        "difficulty": story.difficulty.value,
        "section_length": story.section_length.value,
        "status": story.status.value,
        "synopsis": story.synopsis,
        "codex_json": story.codex_json,
        "cover_seed": story.cover_seed,
        "turn_count": story.turn_count,
        "word_count": story.word_count,
        "created_at": to_iso(story.created_at),
        "updated_at": to_iso(story.updated_at),
        "ended_at": None if story.ended_at is None else to_iso(story.ended_at),
        "fate_dice": int(story.fate_dice),
        "state_json": story.state_json,
        "parent_story_id": story.parent_story_id,
        "forked_at_seq": story.forked_at_seq,
        "survival": int(story.survival),
        "inventory": int(story.inventory),
        "abilities": int(story.abilities),
        "map": int(story.map),
        "map_uses": story.map_uses,
        "map_last_turn": story.map_last_turn,
    }


async def _next_sequence(connection: aiosqlite.Connection, story_id: str) -> int:
    cursor = await connection.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 AS next FROM turns WHERE story_id = ?", (story_id,)
    )
    row = await cursor.fetchone()
    await cursor.close()
    if row is None:
        raise RuntimeError("next sequence query returned no row")
    return rows.integer(row, "next")


async def _recompute_counters(connection: aiosqlite.Connection, story_id: str) -> None:
    cursor = await connection.execute(
        """
        SELECT kind, text FROM turns
        WHERE story_id = ? AND kind IN ('narrator', 'opening')
        ORDER BY seq
        """,
        (story_id,),
    )
    rows_ = list(await cursor.fetchall())
    await cursor.close()
    turn_count = len(rows_)
    word_count = sum(len(rows.text(row, "text").split()) for row in rows_)
    await connection.execute(
        "UPDATE stories SET turn_count = ?, word_count = ? WHERE id = ?",
        (turn_count, word_count, story_id),
    )


_STREAK_SQL = """
WITH RECURSIVE
days(day) AS (
    SELECT DISTINCT substr(created_at, 1, 10) FROM stories WHERE user_id = :user_id
),
anchor(start_day) AS (
    SELECT CASE
        WHEN EXISTS(SELECT 1 FROM days WHERE day = date(:today)) THEN date(:today)
        WHEN EXISTS(SELECT 1 FROM days WHERE day = date(:today, '-1 day'))
            THEN date(:today, '-1 day')
        ELSE NULL
    END
),
walk(day, value) AS (
    SELECT start_day, 0 FROM anchor WHERE start_day IS NOT NULL
    UNION ALL
    SELECT date(walk.day, '-1 day'), walk.value + 1
    FROM walk
    WHERE EXISTS (SELECT 1 FROM days WHERE days.day = walk.day)
    LIMIT 366
)
SELECT COALESCE(MAX(value), 0) AS value FROM walk
"""


def _user_from_row(row: sqlite3.Row) -> User:
    preferences = UserPreferences(
        language=Language(rows.text(row, "language")),
        pov=POV(rows.text(row, "pov")),
        tone=Tone(rows.text(row, "tone")),
        difficulty=Difficulty(rows.text(row, "difficulty")),
        section_length=SectionLength(rows.text(row, "section_length")),
        survival=rows.integer(row, "survival") != 0,
        inventory=rows.integer(row, "inventory") != 0,
        abilities=rows.integer(row, "abilities") != 0,
        map=rows.integer(row, "map") != 0,
        preferred_provider=rows.optional_text(row, "preferred_provider"),
        preferred_model=rows.optional_text(row, "preferred_model"),
        stream_mode=StreamMode(rows.text(row, "stream_mode")),
        export_format=ExportFormat(rows.text(row, "export_format")),
    )
    return User(
        user_id=rows.integer(row, "user_id"),
        username=rows.optional_text(row, "username"),
        first_name=rows.optional_text(row, "first_name"),
        preferences=preferences,
        created_at=rows.timestamp(row, "created_at"),
        last_seen_at=rows.timestamp(row, "last_seen_at"),
        onboarded=rows.integer(row, "onboarded") == 1,
        digest_opt_in=rows.integer(row, "digest_opt_in") == 1,
        digest_last_sent_at=rows.optional_timestamp(row, "digest_last_sent_at"),
    )


def _story_from_row(row: sqlite3.Row) -> Story:
    return Story(
        id=rows.text(row, "id"),
        user_id=rows.integer(row, "user_id"),
        title=rows.text(row, "title"),
        genre=rows.text(row, "genre"),
        seed=rows.optional_text(row, "seed"),
        protagonist=rows.optional_text(row, "protagonist"),
        language=Language(rows.text(row, "language")),
        pov=POV(rows.text(row, "pov")),
        tone=Tone(rows.text(row, "tone")),
        difficulty=Difficulty(rows.text(row, "difficulty")),
        section_length=SectionLength(rows.text(row, "section_length")),
        status=StoryStatus(rows.text(row, "status")),
        synopsis=rows.text(row, "synopsis"),
        codex_json=rows.text(row, "codex_json"),
        cover_seed=rows.integer(row, "cover_seed"),
        turn_count=rows.integer(row, "turn_count"),
        word_count=rows.integer(row, "word_count"),
        created_at=rows.timestamp(row, "created_at"),
        updated_at=rows.timestamp(row, "updated_at"),
        ended_at=rows.optional_timestamp(row, "ended_at"),
        fate_dice=rows.integer(row, "fate_dice") == 1,
        state_json=rows.text(row, "state_json"),
        parent_story_id=rows.optional_text(row, "parent_story_id"),
        forked_at_seq=rows.optional_integer(row, "forked_at_seq"),
        survival=rows.integer(row, "survival") != 0,
        inventory=rows.integer(row, "inventory") != 0,
        abilities=rows.integer(row, "abilities") != 0,
        map=rows.integer(row, "map") != 0,
        map_uses=rows.integer(row, "map_uses"),
        map_last_turn=rows.optional_integer(row, "map_last_turn"),
    )


def _turn_from_row(row: sqlite3.Row) -> Turn:
    return Turn(
        id=rows.integer(row, "id"),
        story_id=rows.text(row, "story_id"),
        seq=rows.integer(row, "seq"),
        kind=TurnKind(rows.text(row, "kind")),
        text=rows.text(row, "text"),
        meta_json=rows.optional_text(row, "meta_json"),
        created_at=rows.timestamp(row, "created_at"),
    )


def _achievement_from_row(row: sqlite3.Row) -> Achievement:
    return Achievement(
        user_id=rows.integer(row, "user_id"),
        key=rows.text(row, "key"),
        unlocked_at=rows.timestamp(row, "unlocked_at"),
    )


def _daily_attempt_from_row(row: sqlite3.Row) -> DailyAttempt:
    return DailyAttempt(
        user_id=rows.integer(row, "user_id"),
        day=rows.text(row, "day"),
        story_id=rows.optional_text(row, "story_id"),
        created_at=rows.timestamp(row, "created_at"),
    )
