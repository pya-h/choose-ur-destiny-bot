"""Typed accessors for sqlite3 rows, which otherwise hand back Any."""

from __future__ import annotations

import sqlite3
from datetime import datetime

from destinies.timeutil import from_iso


def text(row: sqlite3.Row, column: str) -> str:
    value: object = row[column]
    if not isinstance(value, str):
        raise TypeError(f"column {column!r} is not text")
    return value


def optional_text(row: sqlite3.Row, column: str) -> str | None:
    value: object = row[column]
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"column {column!r} is not text")
    return value


def integer(row: sqlite3.Row, column: str) -> int:
    value: object = row[column]
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"column {column!r} is not an integer")
    return value


def timestamp(row: sqlite3.Row, column: str) -> datetime:
    return from_iso(text(row, column))


def optional_timestamp(row: sqlite3.Row, column: str) -> datetime | None:
    value = optional_text(row, column)
    return None if value is None else from_iso(value)


def optional_integer(row: sqlite3.Row, column: str) -> int | None:
    value: object = row[column]
    if value is None:
        return None
    if not isinstance(value, int):
        raise TypeError(f"column {column!r} is not an integer")
    return value
