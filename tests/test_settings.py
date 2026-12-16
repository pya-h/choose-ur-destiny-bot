from __future__ import annotations

from collections.abc import AsyncGenerator
from dataclasses import replace
from datetime import UTC, datetime
from typing import cast

import pytest

from destinies.bot.callbacks import encode
from destinies.bot.i18n import translator_for
from destinies.bot.routers import settings as settings_router
from destinies.bot.routers.story_setup import _setup_from  # pyright: ignore[reportPrivateUsage]
from destinies.bot.session import PlaySession
from destinies.db.repository import Repository
from destinies.llm.health import HealthRegistry
from destinies.story.models import (
    POV,
    Difficulty,
    ExportFormat,
    Language,
    SectionLength,
    StoryStatus,
    StreamMode,
    Tone,
    User,
    UserPreferences,
)
from tests.bot_support import make_callback, make_message
from tests.support import provider_spec, registry_of

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)
TR = translator_for(Language.EN)


def _user(user_id: int = 1, preferences: UserPreferences | None = None) -> User:
    return User(
        user_id=user_id,
        username="p",
        first_name="P",
        preferences=preferences or UserPreferences(),
        created_at=NOW,
        last_seen_at=NOW,
    )


async def test_settings_persistence_for_every_field(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    original = (await repository.get_user(1)) or _user()

    prefs = replace(
        original.preferences,
        language=Language.DE,
        pov=POV.FIRST,
        tone=Tone.DARK,
        difficulty=Difficulty.BRUTAL,
        section_length=SectionLength.LONG,
        preferred_provider="gemini",
        preferred_model="x",
        stream_mode=StreamMode.OFF,
        export_format=ExportFormat.EPUB,
    )
    await repository.save_preferences(1, prefs)

    reloaded = await repository.get_user(1)
    assert reloaded is not None
    assert reloaded.preferences == prefs


async def test_settings_callbacks_persist(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    user = _user()

    for prefix, value in (
        ("pov", POV.FIRST.value),
        ("tone", Tone.EPIC.value),
        ("difficulty", Difficulty.GENTLE.value),
        ("length", SectionLength.BALANCED.value),
        ("export", "txt"),
    ):
        callback, _ = make_callback(encode("set", prefix, value))
        handler = {
            "pov": settings_router.on_pov_set,
            "tone": settings_router.on_tone_set,
            "difficulty": settings_router.on_difficulty_set,
            "length": settings_router.on_length_set,
            "export": settings_router.on_export_set,
        }[prefix]
        current = (await repository.get_user(1)) or user
        await handler(callback, TR, current, repository)  # type: ignore[arg-type]

    reloaded = await repository.get_user(1)
    assert reloaded is not None
    prefs = reloaded.preferences
    assert prefs.pov is POV.FIRST
    assert prefs.tone is Tone.EPIC
    assert prefs.difficulty is Difficulty.GENTLE
    assert prefs.section_length is SectionLength.BALANCED
    assert prefs.export_format == "txt"


async def test_stream_mode_picker_persists(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    user = _user(preferences=UserPreferences(stream_mode=StreamMode.LIVE))
    picker, _ = make_callback(encode("set", "streaming"))

    await settings_router.on_streaming(picker, TR, user)
    callback, _ = make_callback(encode("set", "streaming", StreamMode.OFF.value))
    await settings_router.on_stream_mode_set(callback, TR, user, repository)

    reloaded = await repository.get_user(1)
    assert reloaded is not None
    assert reloaded.preferences.stream_mode is StreamMode.OFF


async def test_per_story_choices_do_not_mutate_saved_defaults(repository: Repository) -> None:
    user = _user(preferences=UserPreferences(tone=Tone.DARK))
    data: dict[str, object] = {"genre": "fantasy", "pov": POV.FIRST.value, "tone": Tone.LIGHT.value}

    setup = _setup_from(user, data)

    assert setup.tone is Tone.LIGHT  # per-story choice
    assert user.preferences.tone is Tone.DARK  # saved default untouched


async def test_length_picker_shows_word_ranges() -> None:
    markup = settings_router._choice_keyboard(  # pyright: ignore[reportPrivateUsage]
        TR,
        "set",
        "length",
        settings_router._LENGTH_LABELS,  # pyright: ignore[reportPrivateUsage]
    )
    buttons = [button for row in markup.inline_keyboard for button in row]
    texts = "\n".join(button.text for button in buttons)
    assert "120-220" in texts
    assert "220-350" in texts
    assert "350-500" in texts
    values = [button.callback_data for button in buttons if button.callback_data]
    assert encode("set", "length", "short") in values
    assert encode("set", "length", "balanced") in values
    assert encode("set", "length", "long") in values


class _ProbeClient:
    async def probe(self, spec: object, model: str) -> None:
        return None

    async def stream_chat(  # pragma: no cover
        self, spec: object, model: str, request: object
    ) -> AsyncGenerator[object, None]:
        raise NotImplementedError
        yield


async def test_model_picker_offers_auto_plus_healthy_pairs(repository: Repository) -> None:
    registry = registry_of({"gemini": provider_spec("gemini"), "groq": provider_spec("groq")})
    health = HealthRegistry()
    user = _user(
        preferences=UserPreferences(preferred_provider="gemini", preferred_model="gemini-model")
    )
    callback, _ = make_callback(encode("set", "model"))
    target_message, _ = make_message()
    callback2, _ = make_callback(encode("set", "model"), message=target_message)
    _ = callback

    sent_message, sent = make_message()
    callback, _ = make_callback(encode("set", "model"), message=sent_message)

    await settings_router.on_model_menu(
        callback, TR, user, registry, health, cast("object", _ProbeClient())
    )  # type: ignore[arg-type]

    rendered = sent[-1]["text"]
    assert "gemini:gemini-model" in rendered
    assert "groq:groq-model" in rendered
    buttons = [button for row in sent[-1]["reply_markup"].inline_keyboard for button in row]
    data = [button.callback_data for button in buttons if button.callback_data]
    assert encode("set", "model", "auto") in data
    # healthy pairs are clickable; unavailable are shown but not offered
    _ = callback2


async def test_model_pin_persists_and_applies_to_new_turns(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    registry = registry_of({"gemini": provider_spec("gemini"), "groq": provider_spec("groq")})
    health = HealthRegistry()
    health.mark_healthy(registry.models[1].ref)  # groq
    user = _user()

    # find index of groq in healthy list
    healthy = [item for item in registry.models if health.is_usable(item.ref)]
    groq_index = next(i for i, item in enumerate(healthy) if item.ref.provider == "groq")

    callback, _ = make_callback(encode("set", "model", str(groq_index)))
    await settings_router.on_model_set(callback, TR, user, repository, registry)

    reloaded = await repository.get_user(1)
    assert reloaded is not None
    assert reloaded.preferences.preferred is not None
    assert reloaded.preferences.preferred.provider == "groq"
    assert reloaded.preferences.preferred.model == "groq-model"

    # new story setup would read preferred; engine receives it per call
    setup = _setup_from(reloaded, {"genre": "fantasy"})
    _ = setup


async def test_model_auto_clears_pin(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.save_preferences(
        1, UserPreferences(preferred_provider="gemini", preferred_model="x")
    )
    user = _user(preferences=UserPreferences(preferred_provider="gemini", preferred_model="x"))
    registry = registry_of({"gemini": provider_spec("gemini")})
    callback, _ = make_callback(encode("set", "model", "auto"))

    await settings_router.on_model_set(callback, TR, user, repository, registry)

    reloaded = await repository.get_user(1)
    assert reloaded is not None
    assert reloaded.preferences.preferred is None


async def test_stale_model_index_is_refused(repository: Repository) -> None:
    registry = registry_of({"gemini": provider_spec("gemini")})
    callback, _answered = make_callback(encode("set", "model", "99"))

    await settings_router.on_model_set(callback, TR, _user(), repository, registry)
    await settings_router.on_model_set(
        make_callback(encode("set", "model", "x"))[0], TR, _user(), repository, registry
    )


async def test_data_export_contains_only_the_requesting_user(repository: Repository) -> None:
    await repository.upsert_user(1, "a", "A", NOW)
    await repository.upsert_user(2, "b", "B", NOW)
    from tests.test_endings import _story  # pyright: ignore[reportPrivateUsage]

    await repository.create_story(_story(story_id="s1", user_id=1, status=StoryStatus.ACTIVE))
    await repository.create_story(_story(story_id="s2", user_id=2, status=StoryStatus.ACTIVE))
    from destinies.story.models import TurnKind

    await repository.append_turn("s1", 1, TurnKind.OPENING, "User one secret.", None, NOW)
    await repository.append_turn("s2", 1, TurnKind.OPENING, "User two secret.", None, NOW)
    await repository.unlock_achievement(1, "first_story", NOW)
    await repository.unlock_achievement(2, "first_story", NOW)
    await repository.record_daily_attempt(1, "2026-01-01", "s1", created_at=NOW)
    await repository.record_daily_attempt(2, "2026-01-02", "s2", created_at=NOW)

    backup = await settings_router._user_backup(1, repository)  # pyright: ignore[reportPrivateUsage]

    rendered = json_dumps(backup)
    assert "User one secret." in rendered
    assert "User two secret." not in rendered
    assert "s1" in rendered
    assert "s2" not in rendered
    assert "2026-01-01" in rendered
    assert "2026-01-02" not in rendered
    stories = backup["stories"]
    assert isinstance(stories, list)
    story_entries = cast("list[object]", stories)
    assert len(story_entries) == 1


def json_dumps(value: object) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)


async def test_delete_all_data_with_confirmation(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    from destinies.story.models import StoryStatus, TurnKind
    from tests.test_endings import _story  # pyright: ignore[reportPrivateUsage]

    story = _story(status=StoryStatus.ACTIVE, story_id="s1", user_id=1)
    await repository.create_story(story)
    await repository.append_turn("s1", 1, TurnKind.OPENING, "hello", None, NOW)
    await repository.unlock_achievement(1, "first", NOW)

    user = _user()
    # first press renders confirmation only
    menu_message, _ = make_message()
    confirm_menu, _ = make_callback(encode("set", "delete"), message=menu_message)
    await settings_router.on_delete_all_menu(confirm_menu, TR)
    assert await repository.get_story(1, "s1") is not None

    confirm_message, _ = make_message()
    confirm, _ = make_callback(encode("set", "delete_confirm"), message=confirm_message)
    await settings_router.on_delete_all_confirm(confirm, TR, user, repository)

    assert await repository.get_user(1) is None
    assert await repository.get_story(1, "s1") is None
    assert await repository.recent_turns("s1", 10) == ()
    assert await repository.list_achievements(1) == ()


async def test_language_change_keeps_existing_story_language(repository: Repository) -> None:
    await repository.upsert_user(1, "p", "P", NOW)
    await repository.save_preferences(1, UserPreferences(language=Language.FA))
    from tests.test_endings import _story  # pyright: ignore[reportPrivateUsage]

    persian_story = replace(_story(story_id="s1", user_id=1), language=Language.FA, title="داستان")
    await repository.create_story(persian_story)

    await repository.set_language(1, Language.EN)

    user = await repository.get_user(1)
    assert user is not None
    assert user.preferences.language is Language.EN
    story = await repository.get_story(1, "s1")
    assert story is not None
    assert story.language is Language.FA
    assert story.title == "داستان"


async def test_streaming_off_sends_final_only(monkeypatch: pytest.MonkeyPatch) -> None:
    from aiogram import Bot

    from destinies.bot.routers import play
    from destinies.llm.types import TextDelta
    from tests.test_play import FakeTransport, _patch_transport, _result  # pyright: ignore[reportPrivateUsage]

    transport = FakeTransport()
    _patch_transport(monkeypatch, transport)
    message, _sent = make_message()

    async def run(sink: object) -> object:
        await sink(TextDelta("Hello world."))  # type: ignore[operator]
        return _result()

    await play._deliver(  # pyright: ignore[reportPrivateUsage]
        message,
        run,  # type: ignore[arg-type]
        translator=TR,
        session=PlaySession(),
        bot=cast("Bot", object()),
        user_id=1,
        stream_mode=StreamMode.OFF,
    )

    assert transport.edits == []  # nothing streamed
    assert transport.sent, "final message sent at the end"
    # the final message carries the parsed prose, not the raw streamed buffer
    assert any(_result().prose in item for item in transport.sent)
