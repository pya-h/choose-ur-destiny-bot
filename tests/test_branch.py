from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from destinies.db.repository import Repository
from destinies.story.branch import BranchPointError, branch_story
from destinies.story.models import (
    POV,
    Difficulty,
    Language,
    SectionLength,
    Story,
    StoryStatus,
    Tone,
    TurnKind,
)

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)


def _story(story_id: str = "s1") -> Story:
    return Story(
        id=story_id,
        user_id=1,
        title="The Harbour Key",
        genre="mystery",
        seed=None,
        protagonist=None,
        language=Language.EN,
        pov=POV.THIRD,
        tone=Tone.BALANCED,
        difficulty=Difficulty.BALANCED,
        section_length=SectionLength.SHORT,
        status=StoryStatus.ACTIVE,
        synopsis="",
        codex_json="{}",
        cover_seed=1,
        turn_count=0,
        word_count=0,
        created_at=NOW,
        updated_at=NOW,
        ended_at=None,
    )


async def test_branch_copies_turns_up_to_a_section_boundary(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    later = datetime(2026, 1, 2, 12, tzinfo=UTC)
    monkeypatch.setattr("destinies.story.branch.utc_now", lambda: later)
    await repository.upsert_user(1, "p", "P", NOW)
    story = replace(
        _story(),
        map=True,
        map_uses=2,
        map_last_turn=2,
        state_json='{"map":"@---*"}',
    )
    await repository.create_story(story)
    await repository.append_turn(story.id, 1, TurnKind.OPENING, "Opening words.", None, NOW)
    await repository.append_turn(story.id, 2, TurnKind.ACTION, "I listen.", None, NOW)
    await repository.append_turn(
        story.id, 3, TurnKind.NARRATOR, "The harbour wakes.", '{"synopsis":"A wake."}', NOW
    )

    branch = await branch_story(repository, 1, story.id, 3, new_id=lambda: "b1")

    assert branch.id == "b1"
    assert branch.parent_story_id == story.id
    assert branch.forked_at_seq == 3
    assert branch.status is StoryStatus.ACTIVE
    assert branch.map is True
    assert branch.map_uses == 0
    assert branch.map_last_turn is None
    assert branch.synopsis == "A wake."
    assert branch.created_at == later
    assert branch.updated_at == later
    turns = await repository.all_turns("b1")
    assert [turn.seq for turn in turns] == [1, 2, 3]
    assert [turn.kind for turn in turns] == [TurnKind.OPENING, TurnKind.ACTION, TurnKind.NARRATOR]
    assert all(turn.created_at == later for turn in turns)
    assert branch.turn_count == 2
    assert branch.word_count == len(["Opening", "words."]) + len(["The", "harbour", "wakes."])

    original = await repository.get_story(1, story.id)
    assert original is not None
    assert original.turn_count == 0
    assert original.word_count == 0
    assert original.updated_at == NOW


async def test_branch_rejects_a_seq_that_is_not_a_section_boundary(
    repository: Repository,
) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    story = _story()
    await repository.create_story(story)
    await repository.append_turn(story.id, 1, TurnKind.OPENING, "Opening words.", None, NOW)

    with pytest.raises(BranchPointError, match="branch seq must be a section boundary"):
        await branch_story(repository, 1, story.id, 2)
