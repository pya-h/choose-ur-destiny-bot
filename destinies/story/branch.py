"""Create a new story from a chosen checkpoint of an existing story."""

from __future__ import annotations

import secrets
from dataclasses import replace
from typing import TYPE_CHECKING

from destinies.db.repository import PendingTurn, Repository, StoryNotFoundError
from destinies.story.context import checkpoint_metrics, rebuild_checkpoint
from destinies.story.models import Story, StoryStatus, TurnKind
from destinies.timeutil import utc_now

if TYPE_CHECKING:
    from collections.abc import Callable

SectionKinds = frozenset({TurnKind.NARRATOR, TurnKind.OPENING})


class BranchPointError(Exception):
    """The requested sequence is not a section boundary that can be branched."""


async def branch_story(
    repository: Repository,
    user_id: int,
    parent_id: str,
    seq: int,
    *,
    new_id: Callable[[], str] | None = None,
) -> Story:
    parent = await repository.get_story(user_id, parent_id)
    if parent is None:
        raise StoryNotFoundError(f"story {parent_id} not found for user {user_id}")
    turns = await repository.all_turns(parent_id)
    section_seqs = {turn.seq for turn in turns if turn.kind in SectionKinds}
    if seq not in section_seqs:
        raise BranchPointError("branch seq must be a section boundary")
    copied = tuple(turn for turn in turns if turn.seq <= seq)
    if not copied:
        raise BranchPointError("branch seq has no copied turns")
    new_story_id = new_id() if new_id is not None else secrets.token_hex(8)
    synopsis, codex_json, state_json = rebuild_checkpoint(copied)
    turn_count, word_count = checkpoint_metrics(copied)
    now = utc_now()
    story = replace(
        parent,
        id=new_story_id,
        status=StoryStatus.ACTIVE,
        synopsis=synopsis,
        codex_json=codex_json,
        state_json=state_json,
        turn_count=turn_count,
        word_count=word_count,
        created_at=now,
        updated_at=now,
        ended_at=None,
        parent_story_id=parent.id,
        forked_at_seq=seq,
        map_uses=0,
        map_last_turn=None,
    )
    await repository.commit_story(
        story,
        tuple(PendingTurn(turn.kind, turn.text, turn.meta_json) for turn in copied),
        create=True,
    )
    return story
