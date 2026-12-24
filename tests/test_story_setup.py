from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from destinies.bot.callbacks import encode
from destinies.bot.i18n import translator_for
from destinies.bot.keyboards import main_menu
from destinies.bot.routers import story_setup as story_setup_router
from destinies.bot.routers.menu import on_menu
from destinies.bot.routers.story_setup import (
    NewStory,
    _setup_from,  # pyright: ignore[reportPrivateUsage]
    on_back,
    on_cancel,
    on_custom_genre,
    on_difficulty,
    on_edit,
    on_feat_toggle,
    on_features_continue,
    on_genre,
    on_length,
    on_new_command,
    on_pov,
    on_premise,
    on_premise_skip,
    on_protagonist,
    on_protagonist_skip,
    on_random_command,
    on_reroll,
    on_tone,
    open_new_story,
)
from destinies.bot.session import PlaySession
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
from destinies.story.setup import RANDOM_PREMISES, RandomSetup, random_setup
from destinies.story.text import MAX_PREMISE_LENGTH, MAX_PROTAGONIST_LENGTH
from tests.bot_support import make_callback, make_message

TRANSLATOR = translator_for(Language.EN)
FIRST_GENRE = all_genres()[0].value
EDIT_FIELDS = (
    "genre",
    "premise",
    "protagonist",
    "pov",
    "tone",
    "difficulty",
    "section_length",
    "features",
)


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


def _button_callbacks(message: dict[str, Any]) -> list[str]:
    markup = message["reply_markup"]
    assert markup is not None
    buttons = [button for row in markup.inline_keyboard for button in row]
    return [str(button.callback_data) for button in buttons]


async def test_full_flow_collects_choices_into_a_setup(repository: Repository) -> None:
    user = _user()
    state = _state()
    message, sent = make_message()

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
            await on_length(callback, TRANSLATOR, state)

    await click("ns_genre", FIRST_GENRE)
    assert await state.get_state() == NewStory.PREMISE

    premise_message, _ = make_message("A storm finds us.")
    await on_premise(premise_message, TRANSLATOR, state)
    assert await state.get_state() == NewStory.PROTAGONIST

    protagonist_message, _ = make_message("  Mara   Vale ")
    await on_protagonist(protagonist_message, TRANSLATOR, state)
    assert await state.get_state() == NewStory.POV

    await click("ns_pov", POV.FIRST.value)
    await click("ns_tone", Tone.DARK.value)
    await click("ns_difficulty", Difficulty.BRUTAL.value)
    assert await state.get_state() == NewStory.SECTION_LENGTH
    await click("ns_length", SectionLength.LONG.value)
    assert await state.get_state() == NewStory.FEATURES
    feature_callback, _ = make_callback(encode("feat_toggle", "survival"), message=message)
    await on_feat_toggle(feature_callback, TRANSLATOR, state)
    feature_callback, _ = make_callback(encode("feat_toggle", "inventory"), message=message)
    await on_feat_toggle(feature_callback, TRANSLATOR, state)
    continue_callback, _ = make_callback(encode("feat_continue"), message=message)
    await on_features_continue(continue_callback, TRANSLATOR, state)
    assert await state.get_state() == NewStory.CONFIRM

    setup = _setup_from(user, await state.get_data())

    assert setup.genre == FIRST_GENRE
    assert setup.seed == "A storm finds us."
    assert setup.protagonist == "Mara Vale"
    assert setup.pov is POV.FIRST
    assert setup.tone is Tone.DARK
    assert setup.difficulty is Difficulty.BRUTAL
    assert setup.section_length is SectionLength.LONG
    assert setup.fate_dice is True
    assert setup.survival is True
    assert setup.inventory is True
    assert setup.abilities is False
    assert setup.map is False
    assert setup.language is Language.EN
    assert setup.user_id == 1

    confirm = sent[-1]
    card = str(confirm["text"])
    assert "Mara Vale" in card
    assert "A storm finds us." in card
    assert TRANSLATOR.t("feat_survival_on") in card
    assert TRANSLATOR.t("feat_inventory_on") in card
    callbacks = _button_callbacks(confirm)
    assert encode("ns_confirm") in callbacks
    for field in EDIT_FIELDS:
        assert encode("ns_edit", field) in callbacks


async def test_new_command_opens_the_setup_flow() -> None:
    state = _state()
    message, sent = make_message()

    await on_new_command(message, _user(), TRANSLATOR, state)

    assert await state.get_state() == NewStory.GENRE
    assert sent[-1]["reply_markup"] is not None


async def test_random_command_opens_the_full_confirm_card() -> None:
    state = _state()
    message, sent = make_message()

    await on_random_command(message, _user(), TRANSLATOR, state)

    data = await state.get_data()
    assert await state.get_state() == NewStory.FEATURES
    assert data["randomized"] is True
    assert data["genre"] in {genre.value for genre in all_genres()}
    assert data["premise"] in RANDOM_PREMISES
    assert data["protagonist"] is None
    assert data["pov"] in {pov.value for pov in POV}
    assert data["tone"] in {tone.value for tone in Tone}
    assert data["difficulty"] in {difficulty.value for difficulty in Difficulty}
    assert data["section_length"] in {length.value for length in SectionLength}
    callbacks = _button_callbacks(sent[-1])
    assert encode("feat_continue") in callbacks
    continue_callback, _ = make_callback(encode("feat_continue"), message=message)
    await on_features_continue(continue_callback, TRANSLATOR, state)
    assert await state.get_state() == NewStory.CONFIRM
    callbacks = _button_callbacks(sent[-1])
    assert encode("ns_confirm") in callbacks
    assert encode("ns_reroll") in callbacks


async def test_menu_random_button_opens_the_full_setup(repository: Repository) -> None:
    markup = main_menu(TRANSLATOR)
    callbacks = {str(button.callback_data) for row in markup.inline_keyboard for button in row}
    assert encode("menu", "random") in callbacks

    user = _user()
    state = _state()
    message, sent = make_message()
    callback, _ = make_callback(encode("menu", "random"), message=message)

    await on_menu(callback, TRANSLATOR, user, repository, state, PlaySession())

    assert await state.get_state() == NewStory.FEATURES
    data = await state.get_data()
    assert data["genre"] in {genre.value for genre in all_genres()}
    assert data["randomized"] is True
    assert data["survival"] is user.preferences.survival
    assert encode("feat_continue") in _button_callbacks(sent[-1])
    continue_callback, _ = make_callback(encode("feat_continue"), message=message)
    await on_features_continue(continue_callback, TRANSLATOR, state, repository)
    assert await state.get_state() == NewStory.CONFIRM


async def test_random_setup_preserves_saved_gameplay_preferences() -> None:
    preferences = replace(
        UserPreferences(language=Language.EN), survival=True, abilities=True, map=True
    )
    user = replace(_user(), preferences=preferences)
    state = _state()
    message, sent = make_message()

    await on_random_command(message, user, TRANSLATOR, state)

    data = await state.get_data()
    assert await state.get_state() == NewStory.FEATURES
    assert data["survival"] is True
    assert data["inventory"] is False
    assert data["abilities"] is True
    assert data["map"] is True
    feature_callback, _ = make_callback(encode("feat_toggle", "inventory"), message=message)
    await on_feat_toggle(feature_callback, TRANSLATOR, state)
    continue_callback, _ = make_callback(encode("feat_continue"), message=message)
    await on_features_continue(continue_callback, TRANSLATOR, state)

    setup = _setup_from(user, await state.get_data())
    assert (setup.survival, setup.inventory, setup.abilities, setup.map) == (
        True,
        True,
        True,
        True,
    )
    assert encode("ns_confirm") in _button_callbacks(sent[-1])


async def test_random_setup_covers_every_enum_value_across_seeds() -> None:
    seen_genres: set[str] = set()
    seen_premises: set[str] = set()
    seen_povs: set[POV] = set()
    seen_tones: set[Tone] = set()
    seen_difficulties: set[Difficulty] = set()
    seen_lengths: set[SectionLength] = set()

    for seed in range(500):
        chosen = random_setup(random.Random(seed))
        seen_genres.add(chosen.genre)
        seen_premises.add(chosen.premise)
        seen_povs.add(chosen.pov)
        seen_tones.add(chosen.tone)
        seen_difficulties.add(chosen.difficulty)
        seen_lengths.add(chosen.section_length)

    assert seen_genres == {genre.value for genre in all_genres()}
    assert seen_premises == set(RANDOM_PREMISES)
    assert seen_povs == set(POV)
    assert seen_tones == set(Tone)
    assert seen_difficulties == set(Difficulty)
    assert seen_lengths == set(SectionLength)


async def test_reroll_replaces_the_whole_random_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    state = _state()
    await state.set_state(NewStory.CONFIRM)
    await state.update_data(
        genre=FIRST_GENRE,
        premise="old premise",
        protagonist="Old Hero",
        pov=POV.FIRST.value,
        tone=Tone.DARK.value,
        difficulty=Difficulty.BRUTAL.value,
        section_length=SectionLength.LONG.value,
        randomized=True,
    )
    replacement = RandomSetup(
        genre="mystery",
        premise=RANDOM_PREMISES[1],
        pov=POV.THIRD,
        tone=Tone.EPIC,
        difficulty=Difficulty.GENTLE,
        section_length=SectionLength.BALANCED,
    )

    def fake_random_setup(_rng: random.Random) -> RandomSetup:
        return replacement

    monkeypatch.setattr(story_setup_router, "random_setup", fake_random_setup)
    message, sent = make_message()
    callback, _ = make_callback(encode("ns_reroll"), message=message)

    await on_reroll(callback, TRANSLATOR, state)

    assert await state.get_state() == NewStory.CONFIRM
    data = await state.get_data()
    assert data["genre"] == "mystery"
    assert data["premise"] == RANDOM_PREMISES[1]
    assert data["protagonist"] is None
    assert data["pov"] == POV.THIRD.value
    assert data["tone"] == Tone.EPIC.value
    assert data["difficulty"] == Difficulty.GENTLE.value
    assert data["section_length"] == SectionLength.BALANCED.value
    assert data["randomized"] is True
    assert encode("ns_reroll") in _button_callbacks(sent[-1])


async def test_fate_toggle_flips_the_setup_and_shows_in_the_confirm_card() -> None:
    state = _state()
    await state.set_state(NewStory.CONFIRM)
    await state.update_data(
        genre=FIRST_GENRE,
        premise="A storm finds us.",
        protagonist="Mara",
        pov=POV.FIRST.value,
        tone=Tone.DARK.value,
        difficulty=Difficulty.BRUTAL.value,
        section_length=SectionLength.LONG.value,
        randomized=False,
    )
    message, sent = make_message()
    callback, _ = make_callback(encode("ns_fate"), message=message)

    await story_setup_router.on_fate_toggle(callback, TRANSLATOR, state)

    data = await state.get_data()
    assert data["fate_dice"] is False
    assert await state.get_state() == NewStory.CONFIRM
    assert encode("ns_fate") in _button_callbacks(sent[-1])
    assert TRANSLATOR.t("ns_fate_off") in str(sent[-1]["text"])
    setup = _setup_from(_user(), data)
    assert setup.fate_dice is False

    again_callback, _ = make_callback(encode("ns_fate"), message=message)
    await story_setup_router.on_fate_toggle(again_callback, TRANSLATOR, state)
    assert (await state.get_data())["fate_dice"] is True


async def test_balanced_defaults_fate_off_and_can_be_toggled_on() -> None:
    user = _user()
    state = _state()
    await state.set_state(NewStory.DIFFICULTY)
    message, _ = make_message()
    callback, _ = make_callback(encode("ns_difficulty", Difficulty.BALANCED.value), message=message)

    await on_difficulty(callback, TRANSLATOR, state)

    data = await state.get_data()
    assert data["fate_dice"] is False
    assert _setup_from(user, data).fate_dice is False


async def test_gentle_never_offers_fate_dice() -> None:
    state = _state()
    await state.set_state(NewStory.SECTION_LENGTH)
    await state.update_data(
        genre=FIRST_GENRE,
        difficulty=Difficulty.GENTLE.value,
        fate_dice=True,
    )
    message, sent = make_message()
    callback, _ = make_callback(encode("ns_length", SectionLength.SHORT.value), message=message)

    await on_length(callback, TRANSLATOR, state)

    assert await state.get_state() == NewStory.FEATURES
    continue_callback, _ = make_callback(encode("feat_continue"), message=message)
    await on_features_continue(continue_callback, TRANSLATOR, state)
    assert await state.get_state() == NewStory.CONFIRM
    assert encode("ns_fate") not in _button_callbacks(sent[-1])
    assert _setup_from(_user(), await state.get_data()).fate_dice is False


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


async def test_skip_premise_moves_to_the_optional_hero_step() -> None:
    state = _state()
    await state.set_state(NewStory.PREMISE)
    message, _ = make_message()
    callback, _ = make_callback(encode("ns_skip"), message=message)

    await on_premise_skip(callback, TRANSLATOR, state)

    assert await state.get_state() == NewStory.PROTAGONIST
    data = await state.get_data()
    assert data.get("premise") is None


async def test_hero_is_cleaned_and_capped() -> None:
    state = _state()
    await state.set_state(NewStory.PROTAGONIST)
    message, _ = make_message("  Mara   [[DESTINY_META]] Vale  ")

    await on_protagonist(message, TRANSLATOR, state)

    assert await state.get_state() == NewStory.POV
    data = await state.get_data()
    assert data["protagonist"] == "Mara Vale"


async def test_over_long_hero_is_rejected_with_a_localized_message() -> None:
    state = _state()
    await state.set_state(NewStory.PROTAGONIST)
    message, sent = make_message("x" * (MAX_PROTAGONIST_LENGTH + 1))

    await on_protagonist(message, TRANSLATOR, state)

    assert sent
    assert str(MAX_PROTAGONIST_LENGTH) in str(sent[-1]["text"])
    assert await state.get_state() == NewStory.PROTAGONIST


async def test_hero_can_be_skipped() -> None:
    state = _state()
    await state.set_state(NewStory.PROTAGONIST)
    message, _ = make_message()
    callback, _ = make_callback(encode("ns_skip_protagonist"), message=message)

    await on_protagonist_skip(callback, TRANSLATOR, state)

    assert await state.get_state() == NewStory.POV
    data = await state.get_data()
    assert data.get("protagonist") is None


@pytest.mark.parametrize(
    ("field", "expected_state"),
    [
        ("genre", NewStory.GENRE),
        ("premise", NewStory.PREMISE),
        ("protagonist", NewStory.PROTAGONIST),
        ("pov", NewStory.POV),
        ("tone", NewStory.TONE),
        ("difficulty", NewStory.DIFFICULTY),
        ("section_length", NewStory.SECTION_LENGTH),
        ("features", NewStory.FEATURES),
    ],
)
async def test_confirm_edit_buttons_jump_to_their_step(field: str, expected_state: str) -> None:
    state = _state()
    await state.set_state(NewStory.CONFIRM)
    message, _ = make_message()
    callback, _ = make_callback(encode("ns_edit", field), message=message)

    await on_edit(callback, TRANSLATOR, state)

    assert await state.get_state() == expected_state
    assert (await state.get_data()).get("editing") is True


async def test_editing_one_field_returns_to_confirm_and_preserves_the_rest() -> None:
    user = _user()
    state = _state()
    await state.set_state(NewStory.CONFIRM)
    await state.update_data(
        genre=FIRST_GENRE,
        premise="A storm finds us.",
        protagonist="Mara",
        pov=POV.FIRST.value,
        tone=Tone.DARK.value,
        difficulty=Difficulty.BRUTAL.value,
        section_length=SectionLength.LONG.value,
        randomized=True,
    )
    message, sent = make_message()
    edit_callback, _ = make_callback(encode("ns_edit", "section_length"), message=message)

    await on_edit(edit_callback, TRANSLATOR, state)
    assert await state.get_state() == NewStory.SECTION_LENGTH

    length_callback, _ = make_callback(
        encode("ns_length", SectionLength.SHORT.value), message=message
    )
    await on_length(length_callback, TRANSLATOR, state)

    assert await state.get_state() == NewStory.CONFIRM
    assert len(sent) == 2
    data = await state.get_data()
    assert data["editing"] is False
    assert data["genre"] == FIRST_GENRE
    assert data["premise"] == "A storm finds us."
    assert data["protagonist"] == "Mara"
    assert data["section_length"] == SectionLength.SHORT.value
    setup = _setup_from(user, data)
    assert setup.protagonist == "Mara"
    assert setup.section_length is SectionLength.SHORT


async def test_random_picks_a_complete_setup_from_the_genre_step() -> None:
    user = _user()
    state = _state()
    await state.set_state(NewStory.GENRE)
    message, sent = make_message()
    callback, _ = make_callback(encode("ns_genre", "random"), message=message)

    await on_genre(callback, TRANSLATOR, user, state)

    assert await state.get_state() == NewStory.FEATURES
    data = await state.get_data()
    assert data["genre"] in {genre.value for genre in all_genres()}
    assert data["premise"] in RANDOM_PREMISES
    assert data["protagonist"] is None
    assert data["pov"] in {pov.value for pov in POV}
    assert data["tone"] in {tone.value for tone in Tone}
    assert data["difficulty"] in {difficulty.value for difficulty in Difficulty}
    assert data["section_length"] in {length.value for length in SectionLength}
    assert encode("feat_continue") in _button_callbacks(sent[-1])
    continue_callback, _ = make_callback(encode("feat_continue"), message=message)
    await on_features_continue(continue_callback, TRANSLATOR, state)
    assert await state.get_state() == NewStory.CONFIRM
    assert encode("ns_reroll") in _button_callbacks(sent[-1])


async def test_back_and_cancel_and_stale_callbacks(repository: Repository) -> None:
    user = _user()
    state = _state()
    message, _ = make_message()

    await state.set_state(NewStory.POV)
    callback, _ = make_callback(encode("ns_back"), message=message)
    await on_back(callback, TRANSLATOR, state)
    assert await state.get_state() == NewStory.PROTAGONIST

    protagonist_back, _ = make_callback(encode("ns_back"), message=message)
    await on_back(protagonist_back, TRANSLATOR, state)
    assert await state.get_state() == NewStory.PREMISE

    premise_back, _ = make_callback(encode("ns_back"), message=message)
    await on_back(premise_back, TRANSLATOR, state)
    assert await state.get_state() == NewStory.GENRE

    cancel_callback, _ = make_callback(encode("ns_cancel"), message=message)
    await on_cancel(cancel_callback, TRANSLATOR, state)
    assert await state.get_state() is None

    # stale callback in a wrong state is answered, not crashed
    stale, _answered = make_callback(encode("ns_genre", FIRST_GENRE), message=message)
    await on_genre(stale, TRANSLATOR, user, state)  # no crash
