"""Token-aware context assembly, rolling turn selection and codex helpers."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import cast

from pydantic import ValidationError

from destinies.config import ModelRegistry
from destinies.llm.parser import DestinyMeta
from destinies.llm.prompts import build_opening_messages, build_turn_messages
from destinies.llm.tokens import estimate_tokens
from destinies.llm.types import ChatRequest
from destinies.story.models import MAX_CODEX_FACTS, Story, Turn, TurnKind
from destinies.story.state import empty_state, state_to_json

_TURN_OVERHEAD_TOKENS = 16


@dataclass(frozen=True, slots=True)
class ContextPlanner:
    context_tokens: int
    output_tokens: int
    context_turns: int = 8

    def opening(self, story: Story) -> ChatRequest:
        return ChatRequest(
            messages=build_opening_messages(story),
            max_tokens=self.output_tokens,
        )

    def turn(
        self, story: Story, turns: Sequence[Turn], action: str, *, fate_roll: int | None = None
    ) -> ChatRequest:
        base = build_turn_messages(story, (), action, fate_roll=fate_roll)
        fixed = sum(estimate_tokens(message.content) for message in base)
        available = max(0, self.context_tokens - self.output_tokens - fixed)
        selected = select_turns(turns, self.context_turns, available)
        return ChatRequest(
            messages=build_turn_messages(story, selected, action, fate_roll=fate_roll),
            max_tokens=self.output_tokens,
        )


def select_turns(turns: Sequence[Turn], max_turns: int, budget_tokens: int) -> tuple[Turn, ...]:
    """Keep the newest contiguous tail that fits; the oldest turns are dropped first."""
    if max_turns < 1:
        return ()
    kept: list[Turn] = []
    used = 0
    for turn in reversed(turns):
        if turn.kind not in {TurnKind.ACTION, TurnKind.NARRATOR, TurnKind.OPENING}:
            continue
        cost = estimate_tokens(turn.text) + _TURN_OVERHEAD_TOKENS
        if len(kept) >= max_turns or used + cost > budget_tokens:
            break
        kept.append(turn)
        used += cost
    return tuple(reversed(kept))


def smallest_context_tokens(registry: ModelRegistry) -> int:
    return min(item.spec.context_tokens for item in registry.models)


def empty_codex() -> str:
    return '{"facts": []}'


def codex_with_facts(facts: Sequence[str]) -> str:
    cleaned = [fact.strip()[:200] for fact in facts if fact.strip()][:MAX_CODEX_FACTS]
    return json.dumps({"facts": cleaned}, ensure_ascii=False)


def facts_from_codex(codex_json: str) -> tuple[str, ...]:
    try:
        document: object = json.loads(codex_json)
    except (ValueError, TypeError):
        return ()
    if not isinstance(document, dict):
        return ()
    facts = cast("dict[str, object]", document).get("facts")
    if not isinstance(facts, list):
        return ()
    return tuple(fact for fact in cast("list[object]", facts) if isinstance(fact, str))


def merge_facts(existing: Sequence[str], new: Sequence[str]) -> list[str]:
    merged = list(existing)
    for fact in new:
        if fact not in merged:
            merged.append(fact)
    return merged[-MAX_CODEX_FACTS:]


def rebuild_checkpoint(turns: Sequence[Turn]) -> tuple[str, str, str]:
    """Replay narrator checkpoints to restore synopsis, canon and hero state."""
    synopsis = ""
    facts: list[str] = []
    hero_state = empty_state()
    for turn in turns:
        if turn.kind not in {TurnKind.NARRATOR, TurnKind.OPENING}:
            continue
        meta = meta_from_json(turn.meta_json)
        synopsis = meta.synopsis or synopsis
        facts = merge_facts(facts, meta.facts)
        # each checkpoint stores the full merged state, so the newest one is authoritative;
        # re-merging deltas would resurrect fields a later section had cleared
        if meta.state is not None:
            hero_state = meta.state
    return synopsis, codex_with_facts(facts), state_to_json(hero_state)


def checkpoint_metrics(turns: Sequence[Turn]) -> tuple[int, int]:
    sections = [turn for turn in turns if turn.kind in {TurnKind.NARRATOR, TurnKind.OPENING}]
    words = sum(len(turn.text.split()) for turn in sections)
    return len(sections), words


def meta_from_json(raw: str | None) -> DestinyMeta:
    if not raw:
        return DestinyMeta()
    try:
        document: object = json.loads(raw)
    except (ValueError, TypeError):
        return DestinyMeta()
    try:
        return DestinyMeta.model_validate(document)
    except ValidationError:
        return DestinyMeta()


def narrator_texts(turns: Sequence[Turn], limit: int = 3) -> tuple[str, ...]:
    beats = [
        turn.text.strip()
        for turn in turns
        if turn.kind in {TurnKind.NARRATOR, TurnKind.OPENING} and turn.text.strip()
    ]
    return tuple(beats[-limit:])
