from __future__ import annotations

from datetime import UTC, datetime

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from destinies.bot.callbacks import encode
from destinies.bot.i18n import translator_for
from destinies.bot.routers.story_setup import (
    RANDOM_PREMISES,
    NewStory,
    _setup_from,  # pyright: ignore[reportPrivateUsage]
    on_back,
    on_cancel,
    on_custom_genre,
    on_difficulty,
    on_genre,
    on_length,
    on_new_command,
    on_pov,
    on_premise,
    on_premise_skip,
    on_random_command,
    on_tone,
    open_new_story,
)
from destinies.db.repository import Repository
from destinies.story.genres import all_genres
from destinies.story.models import (
    POV,
    Difficulty,
    Language,
    SectionLength,
    Tone,
    User,
    UserPreferences,
)
from destinies.story.text import MAX_PREMISE_LENGTH
from tests.bot_support import make_callback, make_message

TRANSLATOR = translator_for(Language.EN)
FIRST_GENRE = all_genres()[0].value


def _user() -> User:
    return User(
        user_id=1,
        username="player",
        first_name="Player",
        preferences=UserPreferences(language=Language.EN),
        created_at=datetime.now(UTC),
        last_seen_at=datetime.now(UTC),
    )


def _state() -> FSMContext:
    return FSMContext(
        storage=MemoryStorage(),
        key=StorageKey(bot_id=1, chat_id=1, user_id=1),
    )


async def test_full_flow_collects_choices_into_a_setup(repository: Repository) -> None:
    user = _user()
    state = _state()
    message, _sent = make_message()

    await open_new_story(message, user, TRANSLATOR, state)
    assert await state.get_state() == NewStory.GENRE

    async def click(prefix: str, value: str) -> None:
        callback, _ = make_callback(encode(prefix, value), message=message)
        if prefix == "ns_genre":
            await on_genre(callback, TRANSLATOR, user, state)
        elif prefix == "ns_pov":
            await on_pov(callback, TRANSLATOR, state)
        elif prefix == "ns_tone":
            await on_tone(callback, TRANSLATOR, state)
        elif prefix == "ns_difficulty":
            await on_difficulty(callback, TRANSLATOR, state)
        elif prefix == "ns_length":
            await on_length(callback, TRANSLATOR, user, state)

    await click("ns_genre", FIRST_GENRE)
    assert await state.get_state() == NewStory.PREMISE

    await message.answer("")  # no-op
    premise_message, _ = make_message("A storm finds us.")
    await on_premise(premise_message, TRANSLATOR, state)
    assert await state.get_state() == NewStory.POV

    await click("ns_pov", POV.FIRST.value)
    await click("ns_tone", Tone.DARK.value)
    await click("ns_difficulty", Difficulty.BRUTAL.value)
    await click("ns_length", SectionLength.LONG.value)
    assert await state.get_state() == NewStory.CONFIRM

    setup = _setup_from(user, await state.get_data())

    assert setup.genre == FIRST_GENRE
    assert setup.seed == "A storm finds us."
    assert setup.pov is POV.FIRST
    assert setup.tone is Tone.DARK
    assert setup.difficulty is Difficulty.BRUTAL
    assert setup.section_length is SectionLength.LONG
    assert setup.language is Language.EN
    assert setup.user_id == 1


async def test_new_command_opens_the_setup_flow() -> None:
    state = _state()
    message, sent = make_message()

    await on_new_command(message, _user(), TRANSLATOR, state)

    assert await state.get_state() == NewStory.GENRE
    assert sent[-1]["reply_markup"] is not None


async def test_random_command_picks_a_genre_and_premise_before_setup() -> None:
    state = _state()
    message, sent = make_message()

    await on_random_command(message, TRANSLATOR, state)

    data = await state.get_data()
    assert await state.get_state() == NewStory.PREMISE
    assert data["genre"] in {genre.value for genre in all_genres()}
    assert data["random_premise"] in RANDOM_PREMISES
    assert sent[-1]["reply_markup"] is not None


async def test_custom_genre_and_premise_are_sanitized(repository: Repository) -> None:
    state = _state()
    await state.set_state(NewStory.CUSTOM_GENRE)
    message, _ = make_message("  my   [[DESTINY_META]] space opera ")

    await on_custom_genre(message, TRANSLATOR, state)

    data = await state.get_data()
    assert data["genre"] == "my space opera"

    await state.set_state(NewStory.PREMISE)
    long_message, _ = make_message("x" * (MAX_PREMISE_LENGTH + 1))
    await on_premise(long_message, TRANSLATOR, state)
    assert (await state.get_state()) == NewStory.PREMISE  # still here; rejected
    data_after = await state.get_data()
    assert data_after.get("premise") != "x" * (MAX_PREMISE_LENGTH + 1)


async def test_5000_character_premise_is_rejected_with_a_localized_message(
    repository: Repository,
) -> None:
    state = _state()
    await state.set_state(NewStory.PREMISE)
    message, sent = make_message("x" * 5_000)

    await on_premise(message, TRANSLATOR, state)

    assert sent, "a message should be sent"
    rendered = sent[-1]["text"]
    assert str(MAX_PREMISE_LENGTH) in rendered
    assert (await state.get_state()) == NewStory.PREMISE


async def test_control_characters_are_rejected() -> None:
    state = _state()
    await state.set_state(NewStory.PREMISE)
    message, _ = make_message("hello\x07world")

    await on_premise(message, TRANSLATOR, state)

    assert (await state.get_state()) == NewStory.PREMISE


async def test_skip_premise_moves_on() -> None:
    state = _state()
    await state.set_state(NewStory.PREMISE)
    message, _ = make_message()
    callback, _ = make_callback(encode("ns_skip"), message=message)

    await on_premise_skip(callback, TRANSLATOR, state)

    assert await state.get_state() == NewStory.POV
    data = await state.get_data()
    assert data.get("premise") is None


async def test_random_picks_a_genre_and_a_curated_premise(repository: Repository) -> None:
    user = _user()
    state = _state()
    await state.set_state(NewStory.GENRE)
    message, _ = make_message()
    callback, _ = make_callback(encode("ns_genre", "random"), message=message)

    await on_genre(callback, TRANSLATOR, user, state)

    data = await state.get_data()
    assert data["genre"] in {genre.value for genre in all_genres()}
    assert isinstance(data.get("random_premise"), str)


async def test_random_premise_does_not_leak_when_switching_to_specific_genre() -> None:
    user = _user()
    state = _state()
    await state.set_state(NewStory.GENRE)
    message, _ = make_message()

    random_cb, _ = make_callback(encode("ns_genre", "random"), message=message)
    await on_genre(random_cb, TRANSLATOR, user, state)

    back_cb, _ = make_callback(encode("ns_back"), message=message)
    await on_back(back_cb, TRANSLATOR, user, state)

    specific_cb, _ = make_callback(encode("ns_genre", FIRST_GENRE), message=message)
    await on_genre(specific_cb, TRANSLATOR, user, state)

    skip_cb, _ = make_callback(encode("ns_skip"), message=message)
    await on_premise_skip(skip_cb, TRANSLATOR, state)

    data = await state.get_data()
    assert data.get("genre") == FIRST_GENRE
    assert data.get("premise") is None


async def test_back_and_cancel_and_stale_callbacks(repository: Repository) -> None:
    user = _user()
    state = _state()
    message, _ = make_message()

    await state.set_state(NewStory.POV)
    callback, _ = make_callback(encode("ns_back"), message=message)
    await on_back(callback, TRANSLATOR, user, state)
    assert await state.get_state() == NewStory.PREMISE

    cancel_callback, _ = make_callback(encode("ns_cancel"), message=message)
    await on_cancel(cancel_callback, TRANSLATOR, state)
    assert await state.get_state() is None

    # stale callback in a wrong state is answered, not crashed
    stale, _answered = make_callback(encode("ns_genre", FIRST_GENRE), message=message)
    await on_genre(stale, TRANSLATOR, user, state)  # no crash
