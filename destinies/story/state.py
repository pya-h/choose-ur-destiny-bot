"""Merge rules and rendering for the hero's tracked status."""

from __future__ import annotations

import json
import unicodedata
from typing import cast

from pydantic import BaseModel, Field, ValidationError, field_validator

from destinies.story.models import Difficulty
from destinies.story.text import clean_user_text

MAX_HEALTH = 100
MAX_INVENTORY = 10
MAX_INVENTORY_GENTLE = MAX_INVENTORY
MAX_INVENTORY_BALANCED = 8
MAX_INVENTORY_BRUTAL = 5
MAX_COMPANIONS = 8
MAX_ABILITIES = 2
MAX_LOCATION_LENGTH = 80
MAX_ITEM_LENGTH = 60
MAX_MAP_LINES = 12
MAX_MAP_LINE_LENGTH = 32
MAX_MAP_LENGTH = MAX_MAP_LINES * (MAX_MAP_LINE_LENGTH + 1)


def _clean_list(value: object, limit: int, max_length: int = MAX_ITEM_LENGTH) -> list[str]:
    if not isinstance(value, list):
        return []
    cleaned: list[str] = []
    for entry in cast("list[object]", value):
        if not isinstance(entry, str):
            continue
        text = clean_user_text(entry, max_length)
        if text and text not in cleaned:
            cleaned.append(text)
        if len(cleaned) >= limit:
            break
    return cleaned


def inventory_capacity(difficulty: Difficulty) -> int:
    """Return the maximum inventory size for the given difficulty."""
    return {
        Difficulty.GENTLE: MAX_INVENTORY_GENTLE,
        Difficulty.BALANCED: MAX_INVENTORY_BALANCED,
        Difficulty.BRUTAL: MAX_INVENTORY_BRUTAL,
    }[difficulty]


class HeroState(BaseModel):
    health: int | None = None
    location: str | None = None
    inventory: list[str] = Field(default_factory=list[str])
    companions: list[str] = Field(default_factory=list[str])
    abilities: list[str] = Field(default_factory=list[str])
    map: str | None = None  # current text map description

    @field_validator("health", mode="before")
    @classmethod
    def _clamp_health(cls, value: object) -> int | None:
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            number = int(value)
        elif isinstance(value, str):
            try:
                number = int(value.strip())
            except ValueError:
                return None
        else:
            return None
        return max(0, min(MAX_HEALTH, number))

    @field_validator("location", mode="before")
    @classmethod
    def _clean_location(cls, value: object) -> str | None:
        if not isinstance(value, str):
            return None
        cleaned = clean_user_text(value, MAX_LOCATION_LENGTH)
        return cleaned or None

    @field_validator("inventory", mode="before")
    @classmethod
    def _clean_inventory(cls, value: object) -> list[str]:
        return _clean_list(value, MAX_INVENTORY_GENTLE)

    @field_validator("companions", mode="before")
    @classmethod
    def _clean_companions(cls, value: object) -> list[str]:
        return _clean_list(value, MAX_COMPANIONS)

    @field_validator("abilities", mode="before")
    @classmethod
    def _clean_abilities(cls, value: object) -> list[str]:
        return _clean_list(value, MAX_ABILITIES, max_length=40)

    @field_validator("map", mode="before")
    @classmethod
    def _clean_map(cls, value: object) -> str | None:
        if not isinstance(value, str):
            return None
        lines = [
            "".join(char for char in line if unicodedata.category(char) not in {"Cc", "Cs"})[
                :MAX_MAP_LINE_LENGTH
            ]
            for line in value.splitlines()[:MAX_MAP_LINES]
        ]
        cleaned = "\n".join(lines).strip()[:MAX_MAP_LENGTH]
        return cleaned or None


def empty_state() -> HeroState:
    return HeroState()


def state_from_json(raw: str | None) -> HeroState:
    if not raw:
        return empty_state()
    try:
        document: object = json.loads(raw)
    except (ValueError, TypeError):
        return empty_state()
    if not isinstance(document, dict):
        return empty_state()
    try:
        return HeroState.model_validate(document)
    except ValidationError:
        return empty_state()


def state_to_json(state: HeroState) -> str:
    if not has_state(state):
        return "{}"
    document: dict[str, object] = {}
    if state.health is not None:
        document["health"] = state.health
    if state.location:
        document["location"] = state.location
    if state.inventory:
        document["inventory"] = state.inventory
    if state.companions:
        document["companions"] = state.companions
    if state.abilities:
        document["abilities"] = state.abilities
    if state.map:
        document["map"] = state.map
    return json.dumps(document, ensure_ascii=False)


def merge_state(current: HeroState, incoming: HeroState | None) -> HeroState:
    """Apply only the fields the narrator actually supplied; keep the rest."""
    if incoming is None:
        return current
    fields = incoming.model_fields_set
    return HeroState(
        health=incoming.health if "health" in fields else current.health,
        location=incoming.location if "location" in fields else current.location,
        inventory=incoming.inventory if "inventory" in fields else current.inventory,
        companions=incoming.companions if "companions" in fields else current.companions,
        abilities=incoming.abilities if "abilities" in fields else current.abilities,
        map=incoming.map if "map" in fields else current.map,
    )


def has_state(state: HeroState) -> bool:
    return bool(
        state.health is not None
        or state.location
        or state.inventory
        or state.companions
        or state.abilities
        or state.map
    )


def compact_state_line(state: HeroState) -> str:
    parts: list[str] = []
    if state.health is not None:
        parts.append(f"❤️ {state.health}")
    if state.location:
        parts.append(f"📍 {state.location}")
    if state.inventory:
        parts.append(f"🎒 {', '.join(state.inventory)}")
    if state.companions:
        parts.append(f"👥 {', '.join(state.companions)}")
    if state.abilities:
        parts.append(f"⚡ {', '.join(state.abilities)}")
    return " · ".join(parts)
