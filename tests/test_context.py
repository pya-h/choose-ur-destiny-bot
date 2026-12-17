import json
from datetime import UTC, datetime

from destinies.config import ModelRegistry, ProviderSpec, RegisteredModel
from destinies.story.context import (
    ContextPlanner,
    codex_with_facts,
    empty_codex,
    facts_from_codex,
    narrator_texts,
    rebuild_checkpoint,
    select_turns,
    smallest_context_tokens,
)
from destinies.story.models import ProviderModel, Turn, TurnKind
from destinies.story.state import HeroState, merge_state, state_from_json, state_to_json
from tests.test_prompts import STORY

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _turn(seq: int, words: int) -> Turn:
    return Turn(seq, "s1", seq, TurnKind.NARRATOR, "word " * words, None, NOW)


def test_select_turns_drops_the_oldest_first() -> None:
    turns = tuple(_turn(index, 30) for index in range(1, 6))

    selected = select_turns(turns, max_turns=3, budget_tokens=1_000)

    assert [turn.seq for turn in selected] == [3, 4, 5]


def test_select_turns_respects_the_token_budget() -> None:
    turns = tuple(_turn(index, 20) for index in range(1, 5))

    selected = select_turns(turns, max_turns=8, budget_tokens=100)

    assert [turn.seq for turn in selected] == [3, 4]


def test_select_turns_respects_the_turn_cap() -> None:
    turns = tuple(_turn(index, 1) for index in range(1, 6))
    assert len(select_turns(turns, max_turns=2, budget_tokens=10_000)) == 2
    assert select_turns(turns, max_turns=0, budget_tokens=10_000) == ()


def test_codex_round_trip_cleans_and_keeps_accumulated_facts() -> None:
    assert facts_from_codex(empty_codex()) == ()
    stored = codex_with_facts([" one ", "two", "", "three", "four", "five", "six"])
    assert facts_from_codex(stored) == ("one", "two", "three", "four", "five", "six")
    assert facts_from_codex("not json") == ()


def test_narrator_texts_returns_the_last_beats() -> None:
    turns = (
        Turn(1, "s1", 1, TurnKind.OPENING, "First", None, NOW),
        Turn(2, "s1", 2, TurnKind.ACTION, "Go", None, NOW),
        Turn(3, "s1", 3, TurnKind.NARRATOR, "Second", None, NOW),
    )
    assert narrator_texts(turns) == ("First", "Second")
    assert narrator_texts(turns, limit=1) == ("Second",)


def test_smallest_context_tokens_uses_the_registry() -> None:
    def spec(context: int) -> ProviderSpec:
        return ProviderSpec(
            name="p",
            base_url="https://p.test/v1",
            api_key=None,
            api_key_env=None,
            context_tokens=context,
            rpm=0,
            rpd=0,
            tpm=0,
        )

    first = RegisteredModel(ProviderModel("p", "m"), spec(4_000))
    second = RegisteredModel(ProviderModel("p", "other"), spec(9_000))
    assert smallest_context_tokens(ModelRegistry((first, second))) == 4_000


def test_planner_reserves_output_tokens_and_trims_history() -> None:
    planner = ContextPlanner(context_tokens=400, output_tokens=100, context_turns=2)
    opening = planner.opening(STORY)
    assert opening.max_tokens == 100
    assert len(opening.messages) == 2

    turns = tuple(_turn(index, 10) for index in range(1, 5))
    request = planner.turn(STORY, turns, "I listen at the door.")
    assert request.max_tokens == 100
    assert 3 <= len(request.messages) <= 5
    assert request.messages[1].content.startswith("STORY BIBLE")


def _state_turn(seq: int, state: HeroState) -> Turn:
    meta = {"state": state_from_json(state_to_json(state)).model_dump()}
    return Turn(seq, "s1", seq, TurnKind.NARRATOR, "word", json.dumps(meta), NOW)


def test_rebuild_checkpoint_keeps_a_cleared_hero_field_cleared() -> None:
    # a later section emptied the inventory; replaying deltas would wrongly resurrect it
    with_key = merge_state(HeroState(), HeroState.model_validate({"inventory": ["brass key"]}))
    emptied = merge_state(with_key, HeroState.model_validate({"inventory": []}))

    _, _, state_json = rebuild_checkpoint([_state_turn(1, with_key), _state_turn(2, emptied)])

    assert state_from_json(state_json).inventory == []


def test_rebuild_checkpoint_restores_the_latest_full_state() -> None:
    first = merge_state(HeroState(), HeroState.model_validate({"health": 80, "location": "Pier"}))
    second = merge_state(first, HeroState.model_validate({"health": 55}))

    _, _, state_json = rebuild_checkpoint([_state_turn(1, first), _state_turn(2, second)])

    restored = state_from_json(state_json)
    assert restored.health == 55
    assert restored.location == "Pier"
