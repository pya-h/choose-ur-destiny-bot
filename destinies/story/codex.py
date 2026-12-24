"""Codex derivation from accumulated per-turn canon facts."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from destinies.story.context import facts_from_codex
from destinies.story.models import Story
from destinies.story.state import state_from_json

_PROTAGONIST = "protagonist"

_CHARACTER_WORDS = (
    "named",
    "called",
    "character",
    "stranger",
    "king",
    "queen",
    "prince",
    "princess",
    "captain",
    "doctor",
    "professor",
    "friend",
    "brother",
    "sister",
    "mother",
    "father",
    "mentor",
    "rival",
    "villain",
    "narrator",
)
_PLACE_WORDS = (
    "city",
    "town",
    "village",
    "street",
    "door",
    "room",
    "harbour",
    "harbor",
    "pier",
    "station",
    "school",
    "house",
    "hotel",
    "forest",
    "island",
    "mountain",
    "sea",
    "river",
    "castle",
    "temple",
    "shop",
    "district",
    "mansion",
    "library",
    "hospital",
    "prison",
    "planet",
    "ship",
    "train",
)
_ITEM_WORDS = (
    "key",
    "sword",
    "book",
    "letter",
    "stone",
    "staff",
    "phone",
    "gun",
    "knife",
    "lantern",
    "map",
    "coin",
    "ring",
    "scroll",
    "potion",
    "artifact",
    "weapon",
    "instrument",
    "document",
    "device",
    "codex",
    "ticket",
    "diary",
    "photograph",
    "camera",
    "compass",
    "amulet",
)
_PROMISE_WORDS = (
    "promise",
    "vow",
    "oath",
    "swore",
    "promised",
    "swear",
    "pledge",
    "promises",
    "vowed",
    "bargain",
    "deal",
    "secret",
    "pledged",
)

_PROPER_NOUN = re.compile(r"\b[A-Z][a-zA-Z'-]{1,}\b")

_FUNCTION_WORDS = frozenset(
    {
        "i",
        "a",
        "an",
        "the",
        "this",
        "that",
        "these",
        "those",
        "he",
        "she",
        "it",
        "we",
        "they",
        "you",
        "me",
        "him",
        "her",
        "us",
        "them",
    }
)


@dataclass(slots=True)
class CodexReport:
    protagonist: str = ""
    characters: list[str] = field(default_factory=list[str])
    places: list[str] = field(default_factory=list[str])
    items: list[str] = field(default_factory=list[str])
    promises: list[str] = field(default_factory=list[str])
    facts: list[str] = field(default_factory=list[str])


def _word_pattern(words: tuple[str, ...]) -> re.Pattern[str]:
    alternatives = "|".join(re.escape(word) for word in sorted(words, key=len, reverse=True))
    return re.compile(rf"\b(?:{alternatives})\b", re.IGNORECASE)


_CHARACTER_PATTERN = _word_pattern(_CHARACTER_WORDS)
_PLACE_PATTERN = _word_pattern(_PLACE_WORDS)
_ITEM_PATTERN = _word_pattern(_ITEM_WORDS)
_PROMISE_PATTERN = _word_pattern(_PROMISE_WORDS)


def derive_codex_report(story: Story) -> CodexReport:
    facts = list(facts_from_codex(story.codex_json))
    report = CodexReport(protagonist=story.protagonist or "", facts=list(facts))
    characters: list[str] = []
    places: list[str] = []
    items: list[str] = []
    promises: list[str] = []
    protagonist = (story.protagonist or "").casefold()
    seen_names: set[str] = set()
    for fact in facts:
        if _PROMISE_PATTERN.search(fact):
            promises.append(fact)
        if _ITEM_PATTERN.search(fact):
            items.append(fact)
        if _PLACE_PATTERN.search(fact):
            places.append(fact)
        if _CHARACTER_PATTERN.search(fact):
            characters.append(fact)
        for name in _PROPER_NOUN.findall(fact):
            folded = name.casefold()
            if folded in _FUNCTION_WORDS or folded in seen_names or folded == protagonist:
                continue
            characters.append(name)
            seen_names.add(folded)
    report.characters = characters
    report.places = places
    report.items = items
    report.promises = promises
    return report


def render_codex(translator_labels: dict[str, str], story: Story) -> str:
    report = derive_codex_report(story)
    lines = [translator_labels.get("title", "Codex")]
    if report.protagonist:
        lines.append(f"{translator_labels.get('protagonist', 'Protagonist')}: {report.protagonist}")
    hero_state = state_from_json(story.state_json)
    state_lines: list[str] = []
    if hero_state.health is not None:
        state_lines.append(f"{translator_labels.get('health', 'Health')}: {hero_state.health}")
    if hero_state.location:
        state_lines.append(
            f"{translator_labels.get('location', 'Location')}: {hero_state.location}"
        )
    if hero_state.inventory:
        state_lines.append(
            f"{translator_labels.get('inventory', 'Inventory')}: " + ", ".join(hero_state.inventory)
        )
    if hero_state.companions:
        state_lines.append(
            f"{translator_labels.get('companions', 'Companions')}: "
            + ", ".join(hero_state.companions)
        )
    if hero_state.abilities:
        state_lines.append(
            f"{translator_labels.get('abilities', 'Abilities')}: " + ", ".join(hero_state.abilities)
        )
    if hero_state.map:
        state_lines.append(f"{translator_labels.get('map', 'Map')}:\n{hero_state.map}")
    if state_lines:
        lines.append("")
        lines.append(translator_labels.get("state", "Status"))
        lines.extend(f"• {entry}" for entry in state_lines)
    sections = (
        ("characters", report.characters),
        ("places", report.places),
        ("items", report.items),
        ("promises", report.promises),
        ("facts", report.facts),
    )
    for key, entries in sections:
        if not entries:
            continue
        lines.append("")
        lines.append(translator_labels.get(key, key.title()))
        lines.extend(f"• {entry}" for entry in entries[:20])
    if len(lines) == 1:
        lines.append(translator_labels.get("empty", "Nothing learned yet."))
    return "\n".join(lines)
