"""Streaming detector and validator for the hidden meta trailer."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import cast

from pydantic import BaseModel, Field, ValidationError, field_validator

from destinies.story.state import HeroState

# models write the markers with stray spaces or in lowercase; accept both
_OPEN = re.compile(r"\[\[\s*DESTINY_META\s*\]\]", re.IGNORECASE)
_CLOSE = re.compile(r"\[\[\s*/\s*DESTINY_META\s*\]\]", re.IGNORECASE)
_CANONICAL_OPEN = "[[DESTINY_META]]"
# the longest tail that could still grow into an opening marker
_MAX_MARKER_LENGTH = 40
_MAX_META_CHARS = 8_000
_MAX_FACT_LENGTH = 200
_MAX_SYNOPSIS_LENGTH = 2_000
_MAX_REASON_LENGTH = 500
_MAX_CHAPTER_LENGTH = 120
_MAX_TITLE_LENGTH = 80
_TRAILING_COMMA = re.compile(r",(\s*[}\]])")


class MetaStatus(StrEnum):
    ONGOING = "ongoing"
    INVALID = "invalid"
    ENDED = "ended"
    GAME_OVER = "game_over"


class DestinyMeta(BaseModel):
    status: MetaStatus = MetaStatus.ONGOING
    synopsis: str = ""
    facts: list[str] = Field(default_factory=list)
    chapter: str | None = None
    title: str | None = None
    reason: str | None = None
    fate: int | None = None
    state: HeroState | None = None

    @field_validator("facts")
    @classmethod
    def _limit_facts(cls, value: list[str]) -> list[str]:
        cleaned = [fact.strip()[:_MAX_FACT_LENGTH] for fact in value]
        return [fact for fact in cleaned if fact][:5]

    @field_validator("synopsis")
    @classmethod
    def _cap_synopsis(cls, value: str) -> str:
        return value[:_MAX_SYNOPSIS_LENGTH]

    @field_validator("chapter")
    @classmethod
    def _cap_chapter(cls, value: str | None) -> str | None:
        return None if value is None or not value.strip() else value[:_MAX_CHAPTER_LENGTH]

    @field_validator("title")
    @classmethod
    def _cap_title(cls, value: str | None) -> str | None:
        return None if value is None or not value.strip() else value[:_MAX_TITLE_LENGTH]

    @field_validator("reason")
    @classmethod
    def _cap_reason(cls, value: str | None) -> str | None:
        return None if value is None or not value.strip() else value[:_MAX_REASON_LENGTH]

    @field_validator("fate", mode="before")
    @classmethod
    def _valid_fate(cls, value: object) -> int | None:
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value if 1 <= value <= 20 else None

    @field_validator("state", mode="before")
    @classmethod
    def _valid_state(cls, value: object) -> dict[str, object] | None:
        if not isinstance(value, dict):
            return None
        items = cast("dict[object, object]", value)
        return {str(key): item for key, item in items.items()}


@dataclass(frozen=True, slots=True)
class ParsedSection:
    prose: str
    meta: DestinyMeta
    had_marker: bool


class MetaParser:
    """Feeds raw provider chunks and emits only prose safe to show immediately."""

    def __init__(self) -> None:
        self._pending: str = ""
        self._emitted: list[str] = []
        self._meta_chunks: list[str] = []
        self._in_meta = False
        self._saw_open = False
        self._result: ParsedSection | None = None

    def feed(self, chunk: str) -> str:
        if self._result is not None:
            return ""
        if not chunk:
            return ""
        if self._in_meta:
            self._meta_chunks.append(chunk[:_MAX_META_CHARS])
            return ""

        text = self._pending + chunk
        marker = _OPEN.search(text)
        if marker is not None:
            self._emitted.append(text[: marker.start()])
            self._meta_chunks.append(text[marker.end() :][:_MAX_META_CHARS])
            self._in_meta = True
            self._saw_open = True
            self._pending = ""
            return text[: marker.start()]

        hold = _marker_prefix_start(text)
        self._pending = text[hold:]
        visible = text[:hold]
        if visible:
            self._emitted.append(visible)
        return visible

    def finalize(self) -> ParsedSection:
        if self._result is None:
            raw = "".join(self._meta_chunks)[:_MAX_META_CHARS]
            if self._in_meta:
                closing = _CLOSE.search(raw)
                if closing is not None:
                    raw = raw[: closing.start()]
            visible = "" if self._in_meta else self._pending
            self._result = ParsedSection(
                prose="".join((*self._emitted, visible)).strip(),
                meta=_parse_meta(raw) if self._saw_open else DestinyMeta(),
                had_marker=self._saw_open,
            )
        return self._result


def parse_section(text: str) -> ParsedSection:
    parser = MetaParser()
    parser.feed(text)
    return parser.finalize()


def _marker_prefix_start(text: str) -> int:
    """Index where a possible, still incomplete opening marker begins; len(text) if none."""
    window_start = max(0, len(text) - _MAX_MARKER_LENGTH)
    for index in range(window_start, len(text)):
        if text[index] != "[":
            continue
        squeezed = "".join(text[index:].split()).upper()
        if _CANONICAL_OPEN.startswith(squeezed):
            return index
    return len(text)


def load_json_lenient(raw: str, opener: str, closer: str) -> object | None:
    """Parse the outermost `opener...closer` value, tolerating code fences and trailing commas."""
    candidate = raw.strip()
    if candidate.startswith("```"):
        candidate = candidate.removeprefix("```json").removeprefix("```")
        candidate = candidate.removesuffix("```").strip()
    start = candidate.find(opener)
    end = candidate.rfind(closer)
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(_TRAILING_COMMA.sub(r"\1", candidate[start : end + 1]))
    except (ValueError, TypeError):
        return None


def _parse_meta(raw: str) -> DestinyMeta:
    document = load_json_lenient(raw, "{", "}")
    if not isinstance(document, dict):
        return DestinyMeta()
    try:
        return DestinyMeta.model_validate(document)
    except ValidationError:
        return DestinyMeta()
