"""Shareable story setup seeds: compact base32 codes with stored custom text."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import cast

from destinies.db.repository import Repository
from destinies.story.genres import all_genres
from destinies.story.models import (
    POV,
    Difficulty,
    SectionLength,
    Story,
    Tone,
)
from destinies.story.setup import RANDOM_PREMISES
from destinies.story.text import (
    MAX_CUSTOM_GENRE_LENGTH,
    MAX_PREMISE_LENGTH,
    MAX_PROTAGONIST_LENGTH,
    clean_user_text,
)

SEED_PREFIX = "seed_"
MAX_START_PAYLOAD = 64
_BOT_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{1,32}$")
_CODE_RE = re.compile(r"^[A-Z2-7]{5}(?:[A-Z2-7]{8})?$")
_CUSTOM_FIELD_LIMIT = 5

_GENRE_VALUES = tuple(genre.value for genre in all_genres())
_TONE_VALUES = tuple(tone.value for tone in Tone)
_DIFFICULTY_VALUES = tuple(difficulty.value for difficulty in Difficulty)
_LENGTH_VALUES = tuple(length.value for length in SectionLength)
# keep these frozen to reproduce setup links created before the seed layout changed
_LEGACY_GENRE_VALUES = (
    "fantasy",
    "science_fiction",
    "mystery",
    "horror",
    "historical",
    "romance",
    "adventure",
    "cyberpunk",
    "western",
    "supernatural",
    "comedy",
    "literary",
    "thriller",
    "dystopian",
    "slice_of_life",
    "fairy_tale",
    "steampunk",
    "post_apocalyptic",
)
_LEGACY_TONE_VALUES = (
    "balanced",
    "cinematic",
    "dark",
    "light",
    "mysterious",
    "epic",
    "friendly",
    "conversational",
    "literary",
    "romantic",
    "satirical",
    "surreal",
)
_LEGACY_LENGTH_VALUES = ("short", "balanced", "long")


@dataclass(frozen=True, slots=True)
class SeedSetup:
    genre: str
    premise: str | None
    protagonist: str | None
    pov: POV
    tone: Tone
    difficulty: Difficulty
    section_length: SectionLength
    fate_dice: bool = False
    survival: bool = False
    inventory: bool = False
    abilities: bool = False
    map: bool = False

    @classmethod
    def from_story(cls, story: Story) -> SeedSetup:
        return make_seed_setup(
            genre=story.genre,
            premise=story.seed,
            protagonist=story.protagonist,
            pov=story.pov,
            tone=story.tone,
            difficulty=story.difficulty,
            section_length=story.section_length,
            fate_dice=story.fate_dice,
            survival=story.survival,
            inventory=story.inventory,
            abilities=story.abilities,
            map=story.map,
        )


def make_seed_setup(
    *,
    genre: str,
    premise: str | None,
    protagonist: str | None,
    pov: POV,
    tone: Tone,
    difficulty: Difficulty,
    section_length: SectionLength,
    fate_dice: bool = False,
    survival: bool = False,
    inventory: bool = False,
    abilities: bool = False,
    map: bool = False,
) -> SeedSetup:
    cleaned_genre = clean_user_text(genre, MAX_CUSTOM_GENRE_LENGTH)
    if not cleaned_genre:
        raise ValueError("seed genre must not be empty")
    cleaned_premise = clean_user_text(premise, MAX_PREMISE_LENGTH) or None
    cleaned_protagonist = clean_user_text(protagonist, MAX_PROTAGONIST_LENGTH) or None
    return SeedSetup(
        genre=cleaned_genre,
        premise=cleaned_premise,
        protagonist=cleaned_protagonist,
        pov=pov,
        tone=tone,
        difficulty=difficulty,
        section_length=section_length,
        fate_dice=fate_dice and difficulty is not Difficulty.GENTLE,
        survival=survival,
        inventory=inventory,
        abilities=abilities,
        map=map,
    )


def seed_code(setup: SeedSetup) -> str:
    """Encode setup choices in base32, adding a short hash for custom text."""
    genre_index = _GENRE_VALUES.index(setup.genre) if setup.genre in _GENRE_VALUES else 15
    premise_index = (
        RANDOM_PREMISES.index(setup.premise)
        if setup.premise in RANDOM_PREMISES
        else (12 if setup.premise is None else 13)
    )
    value = genre_index
    value = (value << 1) | (0 if setup.pov is POV.FIRST else 1)
    value = (value << 4) | _TONE_VALUES.index(setup.tone.value)
    value = (value << 2) | _DIFFICULTY_VALUES.index(setup.difficulty.value)
    value = (value << 2) | _LENGTH_VALUES.index(setup.section_length.value)
    value = (value << 1) | int(setup.fate_dice)
    value = (value << 4) | premise_index
    feature_bits = (
        int(setup.survival) << 3
        | int(setup.inventory) << 2
        | int(setup.abilities) << 1
        | int(setup.map)
    )
    value = (value << 4) | feature_bits
    base = base64.b32encode(value.to_bytes(3, "big")).decode("ascii").rstrip("=")
    if not _needs_hash(setup):
        return base
    return base + _custom_suffix(setup)


def seed_payload_json(setup: SeedSetup) -> str:
    return json.dumps(
        {
            "genre": setup.genre,
            "premise": setup.premise,
            "protagonist": setup.protagonist,
            "pov": setup.pov.value,
            "tone": setup.tone.value,
            "difficulty": setup.difficulty.value,
            "section_length": setup.section_length.value,
            "fate_dice": setup.fate_dice,
            "survival": setup.survival,
            "inventory": setup.inventory,
            "abilities": setup.abilities,
            "map": setup.map,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def seed_setup_from_json(raw: str) -> SeedSetup | None:
    try:
        document: object = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(document, dict):
        return None
    items = cast("dict[object, object]", document)
    data: dict[str, object] = {str(key): value for key, value in items.items()}
    genre = data.get("genre")
    premise = data.get("premise")
    protagonist = data.get("protagonist")
    if not isinstance(genre, str):
        return None
    if premise is not None and not isinstance(premise, str):
        return None
    if protagonist is not None and not isinstance(protagonist, str):
        return None
    fate = data.get("fate_dice")
    if not isinstance(fate, bool):
        return None
    features = tuple(data.get(key, False) for key in ("survival", "inventory", "abilities", "map"))
    if any(not isinstance(feature, bool) for feature in features):
        return None
    try:
        return make_seed_setup(
            genre=genre,
            premise=premise,
            protagonist=protagonist,
            pov=POV(str(data.get("pov"))),
            tone=Tone(str(data.get("tone"))),
            difficulty=Difficulty(str(data.get("difficulty"))),
            section_length=SectionLength(str(data.get("section_length"))),
            fate_dice=fate,
            survival=cast("bool", features[0]),
            inventory=cast("bool", features[1]),
            abilities=cast("bool", features[2]),
            map=cast("bool", features[3]),
        )
    except ValueError:
        return None


async def store_seed(repository: Repository, setup: SeedSetup, *, created_at: datetime) -> str:
    """Persist the setup payload and return its share code."""
    code = seed_code(setup)
    await repository.save_seed_code(code, seed_payload_json(setup), created_at=created_at)
    return code


async def resolve_seed(repository: Repository, payload: str) -> SeedSetup | None:
    normalized = payload.strip()
    if len(normalized) > MAX_START_PAYLOAD or not normalized.startswith(SEED_PREFIX):
        return None
    code = normalized[len(SEED_PREFIX) :]
    if not _CODE_RE.fullmatch(code):
        return None
    raw = await repository.get_seed_code(code)
    if raw is None:
        return None
    setup = seed_setup_from_json(raw)
    if setup is None or (seed_code(setup) != code and _legacy_seed_code(setup) != code):
        return None
    return setup


def start_payload(setup: SeedSetup) -> str:
    return SEED_PREFIX + seed_code(setup)


def seed_link(bot_username: str, setup: SeedSetup) -> str | None:
    username = bot_username.strip().lstrip("@")
    if not _BOT_USERNAME_RE.fullmatch(username):
        return None
    payload = start_payload(setup)
    if len(payload) > MAX_START_PAYLOAD:
        raise ValueError("seed start payload exceeds Telegram's 64-character limit")
    return f"https://t.me/{username}?start={payload}"


def seed_link_for_story(bot_username: str, story: Story) -> str | None:
    return seed_link(bot_username, SeedSetup.from_story(story))


def _needs_hash(setup: SeedSetup) -> bool:
    return (
        setup.genre not in _GENRE_VALUES
        or (setup.premise is not None and setup.premise not in RANDOM_PREMISES)
        or setup.protagonist is not None
    )


def _legacy_seed_code(setup: SeedSetup) -> str | None:
    if (
        setup.tone.value not in _LEGACY_TONE_VALUES
        or setup.section_length.value not in _LEGACY_LENGTH_VALUES
        or setup.survival
        or setup.inventory
        or setup.abilities
        or setup.map
    ):
        return None
    premise_index = (
        RANDOM_PREMISES.index(setup.premise)
        if setup.premise in RANDOM_PREMISES
        else (12 if setup.premise is None else 13)
    )
    genre_index = (
        _LEGACY_GENRE_VALUES.index(setup.genre) if setup.genre in _LEGACY_GENRE_VALUES else 15
    )
    value = genre_index
    value = (value << 1) | (0 if setup.pov is POV.FIRST else 1)
    value = (value << 3) | _LEGACY_TONE_VALUES.index(setup.tone.value)
    value = (value << 2) | _DIFFICULTY_VALUES.index(setup.difficulty.value)
    value = (value << 2) | _LEGACY_LENGTH_VALUES.index(setup.section_length.value)
    value = (value << 1) | int(setup.fate_dice)
    value = (value << 4) | premise_index
    base = base64.b32encode(value.to_bytes(3, "big")).decode("ascii").rstrip("=")
    if not _needs_hash(setup):
        return base
    return base + _legacy_custom_suffix(setup)


def _legacy_custom_suffix(setup: SeedSetup) -> str:
    payload = json.dumps(
        {
            "genre": setup.genre,
            "premise": setup.premise,
            "protagonist": setup.protagonist,
            "pov": setup.pov.value,
            "tone": setup.tone.value,
            "difficulty": setup.difficulty.value,
            "section_length": setup.section_length.value,
            "fate_dice": setup.fate_dice,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.blake2s(payload.encode("utf-8"), digest_size=_CUSTOM_FIELD_LIMIT).digest()
    return base64.b32encode(digest).decode("ascii").rstrip("=")


def _custom_suffix(setup: SeedSetup) -> str:
    digest = hashlib.blake2s(
        seed_payload_json(setup).encode("utf-8"), digest_size=_CUSTOM_FIELD_LIMIT
    ).digest()
    return base64.b32encode(digest).decode("ascii").rstrip("=")
