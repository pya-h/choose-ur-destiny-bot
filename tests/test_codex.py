from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from destinies.story.codex import derive_codex_report, render_codex
from destinies.story.models import (
    POV,
    Difficulty,
    Language,
    SectionLength,
    Story,
    StoryStatus,
    Tone,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _story(facts: list[str], protagonist: str | None = "Mara") -> Story:
    import json

    return Story(
        id="s1",
        user_id=1,
        title="T",
        genre="mystery",
        seed=None,
        protagonist=protagonist,
        language=Language.EN,
        pov=POV.THIRD,
        tone=Tone.BALANCED,
        difficulty=Difficulty.BALANCED,
        section_length=SectionLength.SHORT,
        status=StoryStatus.ACTIVE,
        synopsis="",
        codex_json=json.dumps({"facts": facts}),
        cover_seed=1,
        turn_count=1,
        word_count=1,
        created_at=NOW,
        updated_at=NOW,
        ended_at=None,
    )


def test_codex_matches_whole_words_and_skips_the_protagonist_by_case() -> None:
    story = _story(
        [
            "She was asking about the weather.",
            "The season turned.",
            "MARA returned at dawn.",
        ]
    )

    report = derive_codex_report(story)

    assert report.characters == []
    assert report.places == []


def test_codex_derives_people_places_items_promises() -> None:
    story = _story(
        [
            "The key opens the pier door.",
            "Mara promised the Captain to return before dawn.",
            "The old library in the city holds a scroll.",
        ]
    )
    report = derive_codex_report(story)

    assert report.protagonist == "Mara"
    assert any("key" in item.lower() for item in report.items)
    assert any("promised" in promise.lower() for promise in report.promises)
    assert any("library" in place.lower() or "city" in place.lower() for place in report.places)
    assert report.facts  # raw facts retained


def test_codex_renders_abilities_and_the_current_map() -> None:
    story = replace(
        _story([]),
        state_json=(
            '{"abilities":["echo sense"],"map":"@---*","health":72,"location":"Old Harbour"}'
        ),
    )

    rendered = render_codex(
        {
            "title": "Codex",
            "state": "Status",
            "health": "Health",
            "location": "Location",
            "abilities": "Abilities",
            "map": "Map",
            "empty": "Empty",
        },
        story,
    )

    assert "Abilities: echo sense" in rendered
    assert "Map:\n@---*" in rendered
