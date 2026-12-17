from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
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
    def __init__(self, fail_chat_ids: set[int] | None = None) -> None:
        self.messages: list[dict[str, Any]] = []
        self.fail_chat_ids: set[int] = fail_chat_ids or set()

    async def send_message(self, **kwargs: Any) -> None:
        if kwargs.get("chat_id") in self.fail_chat_ids:
            raise RuntimeError("telegram down")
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
    assert "Pick up where you left off:" in str(message["text"])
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
    restarted = WeeklyDigestScheduler(repository, cast("Bot", bot), clock=lambda: NOW)
    assert await restarted.run_digest(NOW + timedelta(hours=1)) == 0
    assert len(bot.messages) == 1
    assert await restarted.run_digest(NOW + timedelta(days=7)) == 1
    assert len(bot.messages) == 2
    user = await repository.get_user(1)
    assert user is not None
    assert user.digest_last_sent_at == NOW + timedelta(days=7)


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
    assert "Opening words." in text
    assert "Previously on The Lantern: Opening words." in text


async def test_digest_paces_sends_but_not_skips(repository: Repository) -> None:
    for user_id in (1, 2, 3):
        await repository.upsert_user(user_id, f"u{user_id}", "U", NOW)
        await repository.set_digest_opt_in(user_id, True)
    # only users 1 and 3 have an unfinished story, so user 2 is skipped without a pause
    await repository.create_story(_story("s1", 1, status=StoryStatus.ACTIVE, title="One"))
    await repository.create_story(_story("s3", 3, status=StoryStatus.ACTIVE, title="Three"))
    delays: list[float] = []

    async def record(seconds: float) -> None:
        delays.append(seconds)

    bot = FakeDigestBot()
    scheduler = WeeklyDigestScheduler(
        repository,
        cast("Bot", bot),
        clock=lambda: NOW,
        send_spacing_seconds=0.1,
        sleep=record,
    )

    assert await scheduler.run_digest(NOW) == 2
    # one pause per delivered message, none for the skipped user
    assert delays == [0.1, 0.1]


async def test_a_failed_digest_send_still_claims_the_week_and_does_not_block_others(
    repository: Repository,
) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.upsert_user(2, "q", "Q", NOW)
    await repository.create_story(_story("s1", 1, status=StoryStatus.ACTIVE, title="One"))
    await repository.create_story(_story("s2", 2, status=StoryStatus.ACTIVE, title="Two"))
    await repository.set_digest_opt_in(1, True)
    await repository.set_digest_opt_in(2, True)
    bot = FakeDigestBot(fail_chat_ids={1})
    scheduler = WeeklyDigestScheduler(repository, cast("Bot", bot), clock=lambda: NOW)

    assert await scheduler.run_digest(NOW) == 1
    assert [message["chat_id"] for message in bot.messages] == [2]
    # the week is claimed before the send, so even a failed user is not retried until next week
    failed = await repository.get_user(1)
    delivered = await repository.get_user(2)
    assert failed is not None
    assert failed.digest_last_sent_at == NOW
    assert delivered is not None
    assert delivered.digest_last_sent_at == NOW

    bot.fail_chat_ids.clear()
    assert await scheduler.run_digest(NOW + timedelta(minutes=1)) == 0
    assert [message["chat_id"] for message in bot.messages] == [2]


async def test_the_scheduler_loop_survives_a_failing_run(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot = FakeDigestBot()
    scheduler = WeeklyDigestScheduler(repository, cast("Bot", bot), interval=timedelta(0))
    calls: list[int] = []

    async def flaky_run(now: datetime | None = None) -> int:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database hiccup")
        return 0

    monkeypatch.setattr(scheduler, "run_digest", flaky_run)

    await scheduler.start()
    for _ in range(5):
        await asyncio.sleep(0)
    await scheduler.stop()

    assert len(calls) >= 2


async def test_digest_recap_is_cleaned_and_capped(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    long_synopsis = "The door opens. [[DESTINY_META]] " + "x" * 500
    story = _story("s1", 1, status=StoryStatus.ACTIVE, title="The Lantern")
    await repository.create_story(replace(story, synopsis=long_synopsis))
    await repository.set_digest_opt_in(1, True)
    bot = FakeDigestBot()
    scheduler = WeeklyDigestScheduler(repository, cast("Bot", bot), clock=lambda: NOW)

    await scheduler.run_digest()

    text = str(bot.messages[0]["text"])
    assert "Previously on The Lantern: The door opens." in text
    assert "DESTINY_META" not in text
    recap_line = next(line for line in text.splitlines() if line.startswith("Previously on"))
    assert len(recap_line) <= len("Previously on The Lantern: ") + 180
    assert recap_line.endswith("…")


async def test_digest_does_not_resend_when_the_send_succeeds_but_a_later_step_crashes(
    repository: Repository,
) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.create_story(_story("s1", 1, status=StoryStatus.ACTIVE, title="One"))
    await repository.set_digest_opt_in(1, True)

    class CrashAfterSendBot(FakeDigestBot):
        async def send_message(self, **kwargs: Any) -> None:
            await super().send_message(**kwargs)
            # the week is already claimed before the send, so a crash here cannot double-send
            raise RuntimeError("delivered, then the process died")

    bot = CrashAfterSendBot()
    scheduler = WeeklyDigestScheduler(repository, cast("Bot", bot), clock=lambda: NOW)

    assert await scheduler.run_digest(NOW) == 0  # the send raised, so it is not counted
    assert len(bot.messages) == 1

    restarted = WeeklyDigestScheduler(repository, cast("Bot", bot), clock=lambda: NOW)
    assert await restarted.run_digest(NOW + timedelta(minutes=1)) == 0
    assert len(bot.messages) == 1  # the user is not messaged a second time this week
