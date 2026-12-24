"""Typed domain objects for users, stories and turns."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping


class Language(StrEnum):
    EN = "en"
    FA = "fa"
    NL = "nl"
    ES = "es"
    DE = "de"
    FR = "fr"

    @property
    def native_name(self) -> str:
        return _LANGUAGE_NAMES[self]

    @property
    def is_rtl(self) -> bool:
        return self is Language.FA


_LANGUAGE_NAMES: Mapping[Language, str] = {
    Language.EN: "English",
    Language.FA: "فارسی",
    Language.NL: "Nederlands",
    Language.ES: "Español",
    Language.DE: "Deutsch",
    Language.FR: "Français",
}


class POV(StrEnum):
    FIRST = "first"
    THIRD = "third"


class Tone(StrEnum):
    BALANCED = "balanced"
    CINEMATIC = "cinematic"
    DARK = "dark"
    LIGHT = "light"
    MYSTERIOUS = "mysterious"
    EPIC = "epic"
    FRIENDLY = "friendly"
    CONVERSATIONAL = "conversational"
    LITERARY = "literary"
    ROMANTIC = "romantic"
    SATIRICAL = "satirical"
    SURREAL = "surreal"


class Difficulty(StrEnum):
    GENTLE = "gentle"
    BALANCED = "balanced"
    BRUTAL = "brutal"


class SectionLength(StrEnum):
    SHORT = "short"
    BALANCED = "balanced"
    LONG = "long"
    FLASH = "flash"

    @property
    def word_range(self) -> tuple[int, int]:
        return _WORD_RANGES[self]

    @property
    def prompt_hint(self) -> str:
        low, high = self.word_range
        return f"{low}-{high} words"


_WORD_RANGES: Mapping[SectionLength, tuple[int, int]] = {
    SectionLength.SHORT: (120, 220),
    SectionLength.BALANCED: (220, 350),
    SectionLength.LONG: (350, 500),
    SectionLength.FLASH: (40, 120),
}


class ExportFormat(StrEnum):
    PDF = "pdf"
    EPUB = "epub"
    MARKDOWN = "markdown"
    TXT = "txt"


class StreamMode(StrEnum):
    LIVE = "live"
    EDIT = "edit"
    OFF = "off"


class StoryStatus(StrEnum):
    ACTIVE = "active"
    ENDED = "ended"
    GAME_OVER = "game_over"
    ABANDONED = "abandoned"

    @property
    def is_finished(self) -> bool:
        return self is not StoryStatus.ACTIVE


class TurnKind(StrEnum):
    OPENING = "opening"
    NARRATOR = "narrator"
    ACTION = "action"
    SYSTEM = "system"


MAX_CODEX_FACTS = 50  # total canon facts retained; per-turn new facts are capped at five


@dataclass(frozen=True, slots=True, order=True)
class ProviderModel:
    provider: str
    model: str

    def __str__(self) -> str:
        return f"{self.provider}:{self.model}"

    @classmethod
    def parse(cls, value: str) -> ProviderModel:
        # split once: local model names may contain a colon, e.g. qwen3.5:9b
        provider, separator, model = value.partition(":")
        if not separator or not provider.strip() or not model.strip():
            raise ValueError(f"expected 'provider:model', got {value!r}")
        return cls(provider.strip(), model.strip())


@dataclass(frozen=True, slots=True)
class UserPreferences:
    language: Language = Language.EN
    pov: POV = POV.THIRD
    tone: Tone = Tone.BALANCED
    difficulty: Difficulty = Difficulty.BALANCED
    section_length: SectionLength = SectionLength.SHORT
    survival: bool = False
    inventory: bool = False
    abilities: bool = False
    map: bool = False
    preferred_provider: str | None = None
    preferred_model: str | None = None
    stream_mode: StreamMode = StreamMode.LIVE
    export_format: ExportFormat = ExportFormat.PDF

    def __post_init__(self) -> None:
        has_provider = self.preferred_provider is not None
        if has_provider != (self.preferred_model is not None):
            raise ValueError("preferred_provider and preferred_model must be set together")

    @property
    def preferred(self) -> ProviderModel | None:
        if self.preferred_provider is None or self.preferred_model is None:
            return None
        return ProviderModel(self.preferred_provider, self.preferred_model)


@dataclass(frozen=True, slots=True)
class User:
    user_id: int
    username: str | None
    first_name: str | None
    preferences: UserPreferences
    created_at: datetime
    last_seen_at: datetime
    onboarded: bool = False
    digest_opt_in: bool = False
    digest_last_sent_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class StorySetup:
    user_id: int
    title: str
    genre: str
    seed: str | None
    protagonist: str | None
    language: Language
    pov: POV
    tone: Tone
    difficulty: Difficulty
    section_length: SectionLength
    fate_dice: bool = False
    survival: bool = False
    inventory: bool = False
    abilities: bool = False
    map: bool = False


@dataclass(frozen=True, slots=True)
class Story:
    id: str
    user_id: int
    title: str
    genre: str
    seed: str | None
    protagonist: str | None
    language: Language
    pov: POV
    tone: Tone
    difficulty: Difficulty
    section_length: SectionLength
    status: StoryStatus
    synopsis: str
    codex_json: str
    cover_seed: int
    turn_count: int
    word_count: int
    created_at: datetime
    updated_at: datetime
    ended_at: datetime | None
    fate_dice: bool = False
    state_json: str = "{}"
    parent_story_id: str | None = None
    forked_at_seq: int | None = None
    survival: bool = False
    inventory: bool = False
    abilities: bool = False
    map: bool = False
    map_uses: int = 0
    map_last_turn: int | None = None


@dataclass(frozen=True, slots=True)
class StoryCursor:
    updated_at: datetime
    story_id: str

    @classmethod
    def after(cls, story: Story) -> StoryCursor:
        return cls(updated_at=story.updated_at, story_id=story.id)


@dataclass(frozen=True, slots=True)
class Turn:
    id: int
    story_id: str
    seq: int
    kind: TurnKind
    text: str
    meta_json: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class Achievement:
    user_id: int
    key: str
    unlocked_at: datetime
