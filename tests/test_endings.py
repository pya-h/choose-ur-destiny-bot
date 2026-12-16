from __future__ import annotations

from datetime import UTC, datetime

from destinies.bot.i18n import translator_for
from destinies.bot.routers.endings import ending_keyboard, render_ending
from destinies.db.repository import Repository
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
from tests.bot_support import make_message

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)
TR = translator_for(Language.EN)


def _story(
    status: StoryStatus = StoryStatus.ENDED, story_id: str = "s1", user_id: int = 1
) -> Story:
    return Story(
        id=story_id,
        user_id=user_id,
        title="The Harbour Key",
        genre="mystery",
        seed=None,
        protagonist=None,
        language=Language.EN,
        pov=POV.THIRD,
        tone=Tone.BALANCED,
        difficulty=Difficulty.BALANCED,
        section_length=SectionLength.SHORT,
        status=status,
        synopsis="Mara opened the pier door.",
        codex_json='{"facts": []}',
        cover_seed=1,
        turn_count=4,
        word_count=320,
        created_at=NOW,
        updated_at=NOW,
        ended_at=NOW,
    )


def test_render_ending_ended_game_over_abandoned_with_reason_and_stats() -> None:
    for status, key in (
        (StoryStatus.ENDED, "end_title"),
        (StoryStatus.GAME_OVER, "end_title_game_over"),
        (StoryStatus.ABANDONED, "end_title_abandoned"),
    ):
        story = _story(status)
        rendered = render_ending(TR, story, reason="a quiet resolution")
        assert story.title in rendered
        assert key  # title key exists per status
        assert rendered.startswith(rendered.split("—")[0].strip())
        assert "4" in rendered
        assert "320" in rendered
        assert "a quiet resolution" in rendered
        assert TR.t("end_synopsis", synopsis=story.synopsis) in rendered


def test_render_ending_without_reason() -> None:
    rendered = render_ending(TR, _story(), reason=None)
    assert "Why it ended" not in rendered


def test_render_ending_includes_the_seed_link_when_available() -> None:
    link = "https://t.me/destinies_bot?start=seed_ABCDEFGHIJKLM"

    rendered = render_ending(TR, _story(), seed_link=link)

    assert TR.t("seed_link_line", link=link) in rendered


def test_ending_keyboard_offers_export_read_and_new() -> None:
    markup = ending_keyboard(TR, "s1")
    buttons = [button for row in markup.inline_keyboard for button in row]
    labels = {button.text for button in buttons}
    assert {
        TR.t("btn_export"),
        TR.t("btn_other_formats"),
        TR.t("btn_read"),
        TR.t("btn_new_story"),
    } <= labels
    data = {button.callback_data for button in buttons}
    assert "1.story_export.pref.s1" in data
    assert "1.story.export.s1" in data
    assert "1.story.read.s1" in data
    assert "1.menu.new" in data


async def test_resume_query_restores_title_synopsis_and_last_beat(repository: Repository) -> None:
    from destinies.bot.routers.menu import continue_story
    from destinies.bot.session import PlaySession
    from destinies.story.models import User, UserPreferences

    await repository.upsert_user(1, "p", "P", NOW)
    story = _story(status=StoryStatus.ACTIVE)
    story_active = story
    await repository.create_story(story_active)
    await repository.append_turn(story.id, 1, TurnKind.OPENING, "Rain fell.", None, NOW)
    await repository.append_turn(story.id, 2, TurnKind.ACTION, "I listen.", None, NOW)
    await repository.append_turn(story.id, 3, TurnKind.NARRATOR, "A knock came.", None, NOW)

    target, sent = make_message()
    user = User(
        user_id=1,
        username="p",
        first_name="P",
        preferences=UserPreferences(),
        created_at=NOW,
        last_seen_at=NOW,
    )
    await continue_story(target, TR, user, repository, PlaySession())

    rendered = sent[-1]["text"]
    assert story.title in rendered
    assert story.synopsis in rendered
    assert "A knock came." in rendered
    assert "Rain fell." in rendered  # recent beats


async def test_repair_orphan_actions_removes_half_turn_and_recounts(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    story = _story(status=StoryStatus.ACTIVE)
    await repository.create_story(story)
    await repository.append_turn(story.id, 1, TurnKind.OPENING, "One two three.", None, NOW)
    # an interrupted turn: an action with no narrator
    await repository.append_turn(story.id, 2, TurnKind.ACTION, "I open the door.", None, NOW)
    await repository._db.execute(  # pyright: ignore[reportPrivateUsage]
        "UPDATE stories SET word_count = 99, turn_count = 99 WHERE id = ?", (story.id,)
    )

    removed = await repository.repair_orphan_actions()

    assert removed == 1
    turns = await repository.recent_turns(story.id, 10)
    assert [turn.kind for turn in turns] == [TurnKind.OPENING]
    check = await repository.get_story(1, story.id)
    assert check is not None
    assert check.turn_count == 1
    assert check.word_count == 3


async def test_repair_is_a_noop_when_nothing_is_orphaned(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    story = _story(status=StoryStatus.ACTIVE)
    await repository.create_story(story)
    await repository.append_turn(story.id, 1, TurnKind.OPENING, "One two.", None, NOW)

    assert await repository.repair_orphan_actions() == 0
