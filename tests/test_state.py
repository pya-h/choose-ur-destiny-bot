from destinies.story.state import (
    MAX_HEALTH,
    MAX_INVENTORY,
    HeroState,
    compact_state_line,
    empty_state,
    has_state,
    inventory_capacity,
    merge_state,
    state_from_json,
    state_to_json,
)


def test_health_is_clamped_and_inventory_is_capped() -> None:
    state = HeroState(
        health=140,
        location="  Old   Harbour  ",
        inventory=[f"item {index}" for index in range(12)],
        companions=["Mara", "Mara", "  Sam  "],
    )

    assert state.health == MAX_HEALTH
    assert HeroState(health=-10).health == 0
    assert HeroState.model_validate({"health": "72"}).health == 72
    assert HeroState.model_validate({"health": "strong"}).health is None
    assert HeroState(location="x" * 200).location is not None
    assert len(HeroState(location="x" * 200).location or "") == 80
    assert state.location == "Old Harbour"
    assert state.inventory == [f"item {index}" for index in range(MAX_INVENTORY)]
    assert state.companions == ["Mara", "Sam"]
    mixed = HeroState.model_validate({"companions": ["Mara", "Mara", "  Sam  ", 7]})
    assert mixed.companions == ["Mara", "Sam"]
    assert len((HeroState(inventory=["x" * 100]).inventory)[0]) == 60


def test_merge_updates_only_supplied_fields_and_can_clear_lists() -> None:
    current = HeroState(
        health=80,
        location="Old Harbour",
        inventory=["brass key", "lantern"],
        companions=["Mara"],
    )

    partial = HeroState.model_validate({"health": 72})
    merged = merge_state(current, partial)
    assert merged.health == 72
    assert merged.location == "Old Harbour"
    assert merged.inventory == ["brass key", "lantern"]
    assert merged.companions == ["Mara"]

    cleared = merge_state(merged, HeroState.model_validate({"inventory": []}))
    assert cleared.health == 72
    assert cleared.inventory == []

    assert merge_state(current, None) is current


def test_state_json_round_trip_and_invalid_fallback() -> None:
    state = HeroState(health=72, location="Old Harbour", inventory=["brass key"])
    raw = state_to_json(state)

    assert state_from_json(raw) == state
    assert state_from_json("not json") == empty_state()
    assert state_to_json(empty_state()) == "{}"
    assert has_state(empty_state()) is False


def test_compact_line_matches_the_status_format() -> None:
    state = HeroState(
        health=72,
        location="Old Harbour",
        inventory=["brass key", "lantern"],
        companions=["Mara"],
    )

    assert compact_state_line(state) == ("❤️ 72 · 📍 Old Harbour · 🎒 brass key, lantern · 👥 Mara")


def test_inventory_capacity_and_abilities_are_bounded() -> None:
    from destinies.story.models import Difficulty

    assert inventory_capacity(Difficulty.GENTLE) == 10
    assert inventory_capacity(Difficulty.BALANCED) == 8
    assert inventory_capacity(Difficulty.BRUTAL) == 5
    assert HeroState(abilities=["echo sense", "keen hearing", "third", "third"]).abilities == [
        "echo sense",
        "keen hearing",
    ]


def test_map_state_is_bounded_and_round_trips() -> None:
    raw_map = "\n".join(["x" * 50 for _ in range(15)])
    state = HeroState(map=raw_map)

    assert state.map is not None
    assert len(state.map.splitlines()) == 12
    assert all(len(line) == 32 for line in state.map.splitlines())
    assert state_from_json(state_to_json(state)) == state
