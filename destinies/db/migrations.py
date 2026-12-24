"""Versioned schema migrations applied in order and recorded in SQLite."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from destinies.db.connection import Database
from destinies.db.rows import integer
from destinies.timeutil import to_iso, utc_now


class SchemaTooNewError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    statements: tuple[str, ...]


_MIGRATIONS_TABLE = """
CREATE TABLE IF NOT EXISTS migrations (
  version    INTEGER PRIMARY KEY,
  applied_at TEXT NOT NULL
)
"""

_SCHEMA_V1: tuple[str, ...] = (
    """
    CREATE TABLE users (
      user_id            INTEGER PRIMARY KEY,
      username           TEXT,
      first_name         TEXT,
      language           TEXT NOT NULL DEFAULT 'en',
      pov                TEXT NOT NULL DEFAULT 'third',
      tone               TEXT NOT NULL DEFAULT 'balanced',
      difficulty         TEXT NOT NULL DEFAULT 'balanced',
      section_length     TEXT NOT NULL DEFAULT 'short',
      preferred_provider TEXT,
      preferred_model    TEXT,
      streaming          INTEGER NOT NULL DEFAULT 1,
      created_at         TEXT NOT NULL,
      last_seen_at       TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE stories (
      id             TEXT PRIMARY KEY,
      user_id        INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
      title          TEXT NOT NULL,
      genre          TEXT NOT NULL,
      seed           TEXT,
      protagonist    TEXT,
      language       TEXT NOT NULL,
      pov            TEXT NOT NULL,
      tone           TEXT NOT NULL,
      difficulty     TEXT NOT NULL,
      section_length TEXT NOT NULL DEFAULT 'short',
      status         TEXT NOT NULL,
      synopsis       TEXT NOT NULL DEFAULT '',
      codex_json     TEXT NOT NULL DEFAULT '{}',
      cover_seed     INTEGER NOT NULL,
      turn_count     INTEGER NOT NULL DEFAULT 0,
      word_count     INTEGER NOT NULL DEFAULT 0,
      created_at     TEXT NOT NULL,
      updated_at     TEXT NOT NULL,
      ended_at       TEXT
    )
    """,
    "CREATE INDEX idx_stories_user_updated ON stories(user_id, updated_at DESC)",
    """
    CREATE TABLE turns (
      id         INTEGER PRIMARY KEY AUTOINCREMENT,
      story_id   TEXT NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
      seq        INTEGER NOT NULL,
      kind       TEXT NOT NULL,
      text       TEXT NOT NULL,
      meta_json  TEXT,
      created_at TEXT NOT NULL,
      UNIQUE(story_id, seq)
    )
    """,
    "CREATE INDEX idx_turns_story_seq ON turns(story_id, seq)",
    """
    CREATE TABLE achievements (
      user_id     INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
      key         TEXT NOT NULL,
      unlocked_at TEXT NOT NULL,
      PRIMARY KEY (user_id, key)
    )
    """,
)

_SCHEMA_V2: tuple[str, ...] = ("ALTER TABLE users ADD COLUMN onboarded INTEGER NOT NULL DEFAULT 0",)

_SCHEMA_V3: tuple[str, ...] = (
    "ALTER TABLE users ADD COLUMN export_format TEXT NOT NULL DEFAULT 'pdf'",
)

# fts5 full-text index over turns, kept in sync by triggers; per-user filtering
# happens in the query by joining stories
_SCHEMA_V4: tuple[str, ...] = (
    """
    CREATE VIRTUAL TABLE turns_fts USING fts5(
      text,
      story_id UNINDEXED,
      kind UNINDEXED
    )
    """,
    """
    CREATE TRIGGER turns_ai AFTER INSERT ON turns BEGIN
      INSERT INTO turns_fts(rowid, text, story_id, kind)
      VALUES (new.id, new.text, new.story_id, new.kind);
    END
    """,
    """
    CREATE TRIGGER turns_ad AFTER DELETE ON turns BEGIN
      DELETE FROM turns_fts WHERE rowid = old.id;
    END
    """,
    """
    CREATE TRIGGER turns_au AFTER UPDATE ON turns BEGIN
      DELETE FROM turns_fts WHERE rowid = old.id;
      INSERT INTO turns_fts(rowid, text, story_id, kind)
      VALUES (new.id, new.text, new.story_id, new.kind);
    END
    """,
    """
    INSERT INTO turns_fts(rowid, text, story_id, kind)
    SELECT id, text, story_id, kind FROM turns
    """,
)

_SCHEMA_V5: tuple[str, ...] = (
    """
    CREATE TABLE daily_attempts (
      user_id    INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
      day        TEXT NOT NULL,
      story_id   TEXT,
      created_at TEXT NOT NULL,
      PRIMARY KEY (user_id, day)
    )
    """,
)

_SCHEMA_V6: tuple[str, ...] = (
    "ALTER TABLE users ADD COLUMN stream_mode TEXT NOT NULL DEFAULT 'live'",
    "UPDATE users SET stream_mode = CASE WHEN streaming = 1 THEN 'live' ELSE 'off' END",
)

_SCHEMA_V7: tuple[str, ...] = (
    "ALTER TABLE stories ADD COLUMN fate_dice INTEGER NOT NULL DEFAULT 0",
)

_SCHEMA_V8: tuple[str, ...] = (
    "ALTER TABLE stories ADD COLUMN state_json TEXT NOT NULL DEFAULT '{}'",
)

_SCHEMA_V9: tuple[str, ...] = (
    """
    CREATE TABLE seed_codes (
      code       TEXT PRIMARY KEY,
      setup_json TEXT NOT NULL,
      created_at TEXT NOT NULL
    )
    """,
)

_SCHEMA_V10: tuple[str, ...] = (
    "ALTER TABLE stories ADD COLUMN parent_story_id TEXT",
    "ALTER TABLE stories ADD COLUMN forked_at_seq INTEGER",
)

_SCHEMA_V11: tuple[str, ...] = (
    "ALTER TABLE users ADD COLUMN digest_opt_in INTEGER NOT NULL DEFAULT 0",
)

_SCHEMA_V12: tuple[str, ...] = ("ALTER TABLE users ADD COLUMN digest_last_sent_at TEXT",)

_SCHEMA_V13: tuple[str, ...] = (
    """
    CREATE TABLE processed_updates (
      update_id    INTEGER PRIMARY KEY,
      processed_at TEXT NOT NULL
    )
    """,
)

_SCHEMA_V14: tuple[str, ...] = (
    "ALTER TABLE users ADD COLUMN survival INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE users ADD COLUMN inventory INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE users ADD COLUMN abilities INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE users ADD COLUMN map INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE stories ADD COLUMN survival INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE stories ADD COLUMN inventory INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE stories ADD COLUMN abilities INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE stories ADD COLUMN map INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE stories ADD COLUMN map_uses INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE stories ADD COLUMN map_last_turn INTEGER",
)

MIGRATIONS: tuple[Migration, ...] = (
    Migration(version=1, statements=_SCHEMA_V1),
    Migration(version=2, statements=_SCHEMA_V2),
    Migration(version=3, statements=_SCHEMA_V3),
    Migration(version=4, statements=_SCHEMA_V4),
    Migration(version=5, statements=_SCHEMA_V5),
    Migration(version=6, statements=_SCHEMA_V6),
    Migration(version=7, statements=_SCHEMA_V7),
    Migration(version=8, statements=_SCHEMA_V8),
    Migration(version=9, statements=_SCHEMA_V9),
    Migration(version=10, statements=_SCHEMA_V10),
    Migration(version=11, statements=_SCHEMA_V11),
    Migration(version=12, statements=_SCHEMA_V12),
    Migration(version=13, statements=_SCHEMA_V13),
    Migration(version=14, statements=_SCHEMA_V14),
)


async def apply_migrations(db: Database, now: datetime | None = None) -> None:
    await db.execute(_MIGRATIONS_TABLE)

    applied = await _applied_versions(db)
    latest = MIGRATIONS[-1].version
    current = max((*applied, await _user_version(db)))
    if current > latest:
        raise SchemaTooNewError(
            f"database schema is version {current}, but this build supports {latest}"
        )

    for migration in MIGRATIONS:
        if migration.version <= current:
            continue
        if migration.version != current + 1:
            raise SchemaTooNewError(f"migration gap before version {migration.version}")
        timestamp = to_iso(now or utc_now())
        async with db.transaction() as connection:
            for statement in migration.statements:
                await connection.execute(statement)
            await connection.execute(
                "INSERT INTO migrations (version, applied_at) VALUES (?, ?)",
                (migration.version, timestamp),
            )
            # PRAGMA does not accept bound parameters; the value is from our own tuple.
            await connection.execute(f"PRAGMA user_version = {migration.version}")
        current = migration.version

    if await _user_version(db) != current:
        await db.execute(f"PRAGMA user_version = {current}")


async def _applied_versions(db: Database) -> tuple[int, ...]:
    rows = await db.fetch_all("SELECT version FROM migrations ORDER BY version")
    return tuple(integer(row, "version") for row in rows)


async def _user_version(db: Database) -> int:
    row = await db.fetch_one("PRAGMA user_version")
    if row is None:
        raise RuntimeError("PRAGMA user_version returned no row")
    return integer(row, "user_version")
