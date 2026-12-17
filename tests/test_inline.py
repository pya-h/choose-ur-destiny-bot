from __future__ import annotations

from datetime import UTC, datetime

from aiogram.types import InputTextMessageContent

from destinies.bot.i18n import translator_for
from destinies.bot.routers.inline import MAX_INLINE_RESULTS, build_inline_results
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

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)
TR = translator_for(Language.EN)


def _story(story_id: str, user_id: int, *, status: StoryStatus, synopsis: str) -> Story:
    return Story(
        id=story_id,
        user_id=user_id,
        title=f"Story {story_id}",
        genre="mystery",
        seed=None,
        protagonist=None,
        language=Language.EN,
        pov=POV.THIRD,
        tone=Tone.BALANCED,
        difficulty=Difficulty.BALANCED,
        section_length=SectionLength.SHORT,
        status=status,
        synopsis=synopsis,
        codex_json="{}",
        cover_seed=1,
        turn_count=1,
        word_count=5,
        created_at=NOW,
        updated_at=NOW,
        ended_at=NOW if status.is_finished else None,
    )


async def test_inline_results_include_only_the_requesting_users_finished_stories(
    repository: Repository,
) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.upsert_user(2, "q", "Q", NOW)
    await repository.create_story(
        _story("s1", 1, status=StoryStatus.ENDED, synopsis="Safe <b> text\n\t")
    )
    await repository.create_story(
        _story("s2", 2, status=StoryStatus.ENDED, synopsis="Other user's story")
    )

    results = await build_inline_results(repository, 1, "destinies_bot", TR)

    assert len(results) == 1
    result = results[0]
    assert result.id == "s1"
    assert result.title == "Story s1"
    assert result.description == "Safe <b> text"
    content = result.input_message_content
    assert isinstance(content, InputTextMessageContent)
    assert content.message_text == "Safe <b> text"
    assert result.reply_markup is not None
    button = result.reply_markup.inline_keyboard[0][0]
    assert button.text == TR.t("btn_play_own")
    assert button.url is not None
    assert button.url.startswith("https://t.me/destinies_bot?start=seed_")


async def test_inline_results_include_recent_passages_when_no_finished_story_exists(
    repository: Repository,
) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    story = _story("s1", 1, status=StoryStatus.ACTIVE, synopsis="")
    await repository.create_story(story)
    await repository.append_turn(story.id, 1, TurnKind.OPENING, "Opening words.", None, NOW)
    await repository.append_turn(story.id, 2, TurnKind.ACTION, "I look.", None, NOW)
    await repository.append_turn(story.id, 3, TurnKind.NARRATOR, "The door opens.", None, NOW)

    results = await build_inline_results(repository, 1, "destinies_bot", TR)

    assert len(results) >= 1
    assert any(result.id in {"1", "3"} for result in results)
    assert all(result.id != "s1" for result in results)


async def test_inline_results_respect_the_result_limit(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    for index in range(MAX_INLINE_RESULTS + 3):
        await repository.create_story(
            _story(f"s{index}", 1, status=StoryStatus.ENDED, synopsis=f"Story {index}")
        )

    results = await build_inline_results(repository, 1, "destinies_bot", TR)

    assert len(results) == MAX_INLINE_RESULTS
    assert len({result.id for result in results}) == MAX_INLINE_RESULTS


async def test_inline_omits_link_markup_without_a_bot_username(
    repository: Repository,
) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(
        _story("s1", 1, status=StoryStatus.ENDED, synopsis="A finished story.")
    )

    results = await build_inline_results(repository, 1, "", TR)

    assert len(results) == 1
    assert results[0].reply_markup is None
