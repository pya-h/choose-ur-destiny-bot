"""Async SQLite connection with PRAGMAs, a serialization lock and transactions."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

type SqlParameters = Sequence[object] | dict[str, object]

_BUSY_TIMEOUT_MS = 5_000


class Database:
    def __init__(self, connection: aiosqlite.Connection) -> None:
        self._connection = connection
        self._lock = asyncio.Lock()
        self._transaction_task: asyncio.Task[object] | None = None

    @classmethod
    async def open(cls, path: Path | str = ":memory:") -> Database:
        location = str(path)
        if location != ":memory:":
            Path(location).parent.mkdir(parents=True, exist_ok=True)
        connection = await aiosqlite.connect(location)
        connection.row_factory = sqlite3.Row
        database = cls(connection)
        await database._configure()
        return database

    async def _configure(self) -> None:
        await self._connection.execute("PRAGMA journal_mode=WAL")
        await self._connection.execute("PRAGMA synchronous=NORMAL")
        await self._connection.execute("PRAGMA foreign_keys=ON")
        await self._connection.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
        await self._connection.commit()

    def _check_not_transaction_owner(self) -> None:
        task = asyncio.current_task()
        if task is not None and self._transaction_task is task:
            raise RuntimeError(
                "database is in a transaction; use the connection yielded by transaction()"
            )

    @asynccontextmanager
    async def _guard(self) -> AsyncGenerator[None, None]:
        # check before waiting on the lock: the owner would otherwise deadlock itself
        self._check_not_transaction_owner()
        async with self._lock:
            yield

    async def execute(self, sql: str, parameters: SqlParameters = ()) -> int:
        async with self._guard():
            cursor = await self._connection.execute(sql, parameters)
            await self._connection.commit()
            rowcount = cursor.rowcount
            await cursor.close()
            return rowcount

    async def insert(self, sql: str, parameters: SqlParameters = ()) -> int:
        async with self._guard():
            cursor = await self._connection.execute(sql, parameters)
            await self._connection.commit()
            lastrowid = cursor.lastrowid
            await cursor.close()
            return lastrowid or 0

    async def fetch_one(self, sql: str, parameters: SqlParameters = ()) -> sqlite3.Row | None:
        async with self._guard():
            cursor = await self._connection.execute(sql, parameters)
            row = await cursor.fetchone()
            await cursor.close()
            return row

    async def fetch_all(self, sql: str, parameters: SqlParameters = ()) -> list[sqlite3.Row]:
        async with self._guard():
            cursor = await self._connection.execute(sql, parameters)
            rows = list(await cursor.fetchall())
            await cursor.close()
            return rows

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[aiosqlite.Connection, None]:
        owner = asyncio.current_task()
        if owner is None:
            raise RuntimeError("database transactions require a running task")
        if self._transaction_task is owner:
            raise RuntimeError("nested transactions are not supported")
        async with self._lock:
            self._transaction_task = owner
            try:
                yield self._connection
                await self._connection.commit()
            except BaseException:
                await self._connection.rollback()
                raise
            finally:
                self._transaction_task = None

    async def close(self) -> None:
        async with self._lock:
            await self._connection.close()
