"""Merge rules and rendering for the hero's tracked status."""

from __future__ import annotations

import json
from typing import cast

from pydantic import BaseModel, Field, ValidationError, field_validator

from destinies.story.text import clean_user_text

MAX_HEALTH = 100
MAX_INVENTORY = 8
MAX_COMPANIONS = 8
MAX_LOCATION_LENGTH = 80
MAX_ITEM_LENGTH = 60


def _clean_list(value: object, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    cleaned: list[str] = []
    for entry in cast("list[object]", value):
        if not isinstance(entry, str):
            continue
        text = clean_user_text(entry, MAX_ITEM_LENGTH)
        if text and text not in cleaned:
            cleaned.append(text)
        if len(cleaned) >= limit:
            break
    return cleaned


class HeroState(BaseModel):
    health: int | None = None
    location: str | None = None
    inventory: list[str] = Field(default_factory=list[str])
    companions: list[str] = Field(default_factory=list[str])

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
        return _clean_list(value, MAX_INVENTORY)

    @field_validator("companions", mode="before")
    @classmethod
    def _clean_companions(cls, value: object) -> list[str]:
        return _clean_list(value, MAX_COMPANIONS)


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
    )


def has_state(state: HeroState) -> bool:
    return bool(state.health is not None or state.location or state.inventory or state.companions)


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
    return " · ".join(parts)
