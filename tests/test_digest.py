from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast

from aiogram import Bot

from destinies.bot.callbacks import decode, encode
from destinies.bot.digest import WeeklyDigestScheduler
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


class FakeDigestBot:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    async def send_message(self, **kwargs: Any) -> None:
        self.messages.append(kwargs)


def _story(story_id: str, user_id: int, *, status: StoryStatus, title: str) -> Story:
    return Story(
        id=story_id,
        user_id=user_id,
        title=title,
        genre="mystery",
        seed=None,
        protagonist=None,
        language=Language.EN,
        pov=POV.THIRD,
        tone=Tone.BALANCED,
        difficulty=Difficulty.BALANCED,
        section_length=SectionLength.SHORT,
        status=status,
        synopsis="",
        codex_json="{}",
        cover_seed=1,
        turn_count=1,
        word_count=5,
        created_at=NOW,
        updated_at=NOW,
        ended_at=NOW if status is not StoryStatus.ACTIVE else None,
    )


async def test_digest_only_sends_to_opted_in_users_with_unfinished_stories(
    repository: Repository,
) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.upsert_user(2, "q", "Q", NOW)
    active = _story("s1", 1, status=StoryStatus.ACTIVE, title="The Lantern")
    ended = _story("s2", 1, status=StoryStatus.ENDED, title="The Closed Door")
    await repository.create_story(active)
    await repository.create_story(ended)
    await repository.create_story(_story("s3", 2, status=StoryStatus.ACTIVE, title="Other"))
    await repository.set_digest_opt_in(1, True)

    bot = FakeDigestBot()
    scheduler = WeeklyDigestScheduler(repository, cast("Bot", bot), clock=lambda: NOW)

    sent = await scheduler.run_digest()

    assert sent == 1
    assert len(bot.messages) == 1
    message = bot.messages[0]
    assert message["chat_id"] == 1
    assert "Weekly digest" in str(message["text"])
    assert "The Lantern" in str(message["text"])
    assert "The Closed Door" not in str(message["text"])
    buttons = message["reply_markup"].inline_keyboard
    data = {button.callback_data for row in buttons for button in row}
    assert encode("menu", "continue", active.id) in data
    assert encode("digest", "opt_out") in data
    parsed = decode(encode("digest", "opt_out"))
    assert parsed is not None
    assert parsed.part == "opt_out"


async def test_digest_respects_the_one_message_per_week_rule(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    story = _story("s1", 1, status=StoryStatus.ACTIVE, title="The Lantern")
    await repository.create_story(story)
    await repository.set_digest_opt_in(1, True)

    bot = FakeDigestBot()
    scheduler = WeeklyDigestScheduler(repository, cast("Bot", bot), clock=lambda: NOW)

    assert await scheduler.run_digest(NOW) == 1
    assert len(bot.messages) == 1
    assert await scheduler.run_digest(NOW + timedelta(hours=1)) == 0
    assert len(bot.messages) == 1
    assert await scheduler.run_digest(NOW + timedelta(days=7)) == 1
    assert len(bot.messages) == 2


async def test_digest_uses_the_injected_clock(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    story = _story("s1", 1, status=StoryStatus.ACTIVE, title="The Lantern")
    await repository.create_story(story)
    await repository.set_digest_opt_in(1, True)

    bot = FakeDigestBot()
    scheduler = WeeklyDigestScheduler(repository, cast("Bot", bot), clock=lambda: NOW)

    assert await scheduler.run_digest() == 1
    assert len(bot.messages) == 1


async def test_digest_opt_in_can_be_turned_off(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    user = await repository.get_user(1)
    assert user is not None
    assert user.digest_opt_in is False
    assert await repository.set_digest_opt_in(1, True)
    user = await repository.get_user(1)
    assert user is not None
    assert user.digest_opt_in is True
    assert await repository.set_digest_opt_in(1, False)
    user = await repository.get_user(1)
    assert user is not None
    assert user.digest_opt_in is False


async def test_list_unfinished_stories_returns_only_active_stories(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(_story("s1", 1, status=StoryStatus.ACTIVE, title="A"))
    await repository.create_story(_story("s2", 1, status=StoryStatus.ENDED, title="B"))
    stories = await repository.list_unfinished_stories(1)
    assert [story.id for story in stories] == ["s1"]
    assert await repository.list_digest_users() == ()


async def test_digest_message_lists_the_unfinished_story(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    story = _story("s1", 1, status=StoryStatus.ACTIVE, title="The Lantern")
    await repository.create_story(story)
    await repository.append_turn(story.id, 1, TurnKind.OPENING, "Opening words.", None, NOW)
    await repository.set_digest_opt_in(1, True)

    bot = FakeDigestBot()
    scheduler = WeeklyDigestScheduler(repository, cast("Bot", bot), clock=lambda: NOW)
    await scheduler.run_digest()

    text = str(bot.messages[0]["text"])
    assert "The Lantern" in text
