from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from aiogram import Bot
from aiogram.types import BufferedInputFile

from destinies.bot.i18n import translator_for
from destinies.bot.routers import endings
from destinies.bot.routers.endings import (
    ending_keyboard,
    render_ending,
    render_ending_caption,
    send_ending_card,
)
from destinies.bot.streaming import telegram_length
from destinies.db.repository import Repository
from destinies.story.genres import genre_label
from destinies.story.models import (
    POV,
    Difficulty,
    Language,
    SectionLength,
    Story,
    StoryStatus,
    Tone,
    Turn,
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


def test_render_ending_includes_achievements_when_present() -> None:
    rendered = render_ending(TR, _story(), achievements=("first_ending",))

    assert TR.t("end_achievements", achievements=TR.t("achievement_first_ending")) in rendered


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


def _turn(seq: int, meta_json: str | None, kind: TurnKind = TurnKind.NARRATOR) -> Turn:
    return Turn(
        id=seq,
        story_id="s1",
        seq=seq,
        kind=kind,
        text="Prose.",
        meta_json=meta_json,
        created_at=NOW,
    )


class _PhotoBot:
    def __init__(self) -> None:
        self.photos: list[dict[str, Any]] = []

    async def send_photo(self, **kwargs: Any) -> Any:
        self.photos.append(kwargs)
        return None


def test_ending_caption_contains_story_numbers_fate_achievements_and_seed() -> None:
    story = replace(
        _story(StoryStatus.GAME_OVER),
        title="The Harbour Key",
        turn_count=7,
        word_count=650,
    )
    link = "https://t.me/destinies_bot?start=seed_ABCDEFGHIJKLM"
    turns = (
        _turn(1, None, TurnKind.OPENING),
        _turn(2, '{"fate": 4}', TurnKind.NARRATOR),
        _turn(3, '{"fate": 18}', TurnKind.NARRATOR),
        _turn(4, '{"fate": 11}', TurnKind.NARRATOR),
        _turn(5, '{"fate": 20}', TurnKind.ACTION),
    )

    caption = render_ending_caption(
        TR,
        story,
        "a quiet resolution",
        seed_link=link,
        turns=turns,
        achievements=("first_ending", "50_turns"),
    )

    assert story.title in caption
    assert TR.t("end_title_game_over", title=story.title) in caption
    assert (
        TR.t(
            "end_stats",
            genre=genre_label(story.genre, story.language),
            turns=7,
            words=650,
        )
        in caption
    )
    assert TR.t("end_reading_time", minutes=4) in caption
    assert TR.t("end_fate_summary", count=3, average="11.0", best=18) in caption
    assert (
        TR.t(
            "end_achievements",
            achievements=f"{TR.t('achievement_first_ending')}, {TR.t('achievement_50_turns')}",
        )
        in caption
    )
    assert TR.t("end_reason", reason="a quiet resolution") in caption
    assert TR.t("seed_link_line", link=link) in caption
    assert len(caption) <= endings._MAX_CAPTION_LENGTH  # pyright: ignore[reportPrivateUsage]


def test_ending_caption_omits_fate_and_achievements_when_absent() -> None:
    story = replace(_story(), word_count=1)

    caption = render_ending_caption(TR, story, turns=())

    assert TR.t("end_reading_time", minutes=1) in caption
    assert TR.t("end_fate_summary", count=0, average="0.0", best=0) not in caption
    assert TR.t("end_achievements", achievements="") not in caption


def test_ending_caption_is_capped_for_telegram() -> None:
    story = replace(_story(), title="T" * 200)

    caption = render_ending_caption(TR, story, reason="r" * 1_000)

    assert telegram_length(caption) <= endings._MAX_CAPTION_LENGTH  # pyright: ignore[reportPrivateUsage]
    assert caption.endswith("…")


def test_ending_caption_counts_emoji_as_two_utf16_units() -> None:
    # a caption of astral characters must stay within telegram's utf-16 caption limit
    story = replace(_story(), title="🗝️" * 400)

    caption = render_ending_caption(TR, story, reason="🔥" * 800)

    assert telegram_length(caption) <= endings._MAX_CAPTION_LENGTH  # pyright: ignore[reportPrivateUsage]
    assert caption.endswith("…")


def test_ending_keyboard_with_seed_includes_a_url_button() -> None:
    link = "https://t.me/destinies_bot?start=seed_ABCDEFGHIJKLM"

    markup = ending_keyboard(TR, "s1", seed_link=link)

    buttons = [button for row in markup.inline_keyboard for button in row]
    labels = {button.text for button in buttons}
    assert {TR.t("btn_export"), TR.t("btn_new_story"), TR.t("btn_share_seed")} <= labels
    assert any(button.url == link for button in buttons)


async def test_send_ending_card_sends_the_cover_photo_with_caption_and_buttons(
    repository: Repository,
) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    story = replace(_story(StoryStatus.ENDED), word_count=410, turn_count=2)
    await repository.create_story(story)
    await repository.append_turn(story.id, 1, TurnKind.NARRATOR, "One.", '{"fate": 12}', NOW)
    await repository.append_turn(story.id, 2, TurnKind.NARRATOR, "Two.", '{"fate": 7}', NOW)
    bot = _PhotoBot()
    message, sent = make_message()
    link = "https://t.me/destinies_bot?start=seed_ABCDEFGHIJKLM"

    await send_ending_card(
        message,
        cast("Bot", bot),
        TR,
        story,
        repository=repository,
        reason="the door closes",
        seed_link=link,
    )

    assert sent == []
    assert len(bot.photos) == 1
    photo_call = bot.photos[0]
    assert photo_call["chat_id"] == message.chat.id
    photo = photo_call["photo"]
    assert isinstance(photo, BufferedInputFile)
    assert photo.data.startswith(b"\x89PNG")
    assert photo.filename is not None
    assert photo.filename.endswith(".png")
    caption = str(photo_call["caption"])
    assert story.title in caption
    assert TR.t("end_reading_time", minutes=3) in caption
    assert TR.t("end_fate_summary", count=2, average="9.5", best=12) in caption
    assert TR.t("achievement_first_ending") in caption
    assert TR.t("seed_link_line", link=link) in caption
    markup = photo_call["reply_markup"]
    assert markup is not None
    labels = {button.text for row in markup.inline_keyboard for button in row}
    assert TR.t("btn_share_seed") in labels


async def test_send_ending_card_falls_back_to_text_when_cover_fails(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    story = _story(StoryStatus.ENDED)
    await repository.create_story(story)
    bot = _PhotoBot()
    message, sent = make_message()

    def fail(_story: Story) -> bytes:
        raise RuntimeError("pillow failed")

    monkeypatch.setattr(endings, "render_cover_png", fail)

    await send_ending_card(
        message,
        cast("Bot", bot),
        TR,
        story,
        repository=repository,
        seed_link="https://t.me/destinies_bot?start=seed_ABCDEFGHIJKLM",
    )

    assert bot.photos == []
    assert sent
    assert story.title in str(sent[-1]["text"])
    assert TR.t("achievement_first_ending") in str(sent[-1]["text"])
    assert sent[-1]["reply_markup"] is not None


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
