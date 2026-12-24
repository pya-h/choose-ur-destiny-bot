"""New-story flow: genre, premise, hero, choices, confirmation."""

from __future__ import annotations

import random
from dataclasses import replace

from aiogram import Bot, F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from destinies.bot.callbacks import decode, encode
from destinies.bot.i18n import Translator
from destinies.bot.reply_keyboards import answer_in_mode
from destinies.bot.routers.play import notify_story_achievements, run_opening
from destinies.bot.session import DEFAULT_PLAY_CONFIG, ChatMode, PlayConfig, PlaySession
from destinies.db.repository import Repository
from destinies.story.engine import StoryEngine
from destinies.story.genres import (
    all_genres,
    genre_label,
    sanitize_custom_genre,
)
from destinies.story.models import (
    POV,
    Difficulty,
    Language,
    SectionLength,
    StorySetup,
    Tone,
    User,
    UserPreferences,
)
from destinies.story.seeds import (
    SeedSetup,
    make_seed_setup,
    resolve_seed,
    seed_link,
    store_seed,
)
from destinies.story.setup import random_setup
from destinies.story.text import (
    MAX_CUSTOM_GENRE_LENGTH,
    MAX_PREMISE_LENGTH,
    MAX_PROTAGONIST_LENGTH,
    clean_user_text,
    has_control_characters,
)
from destinies.timeutil import utc_now

router = Router(name="story_setup")

_EDIT_FIELDS = (
    "genre",
    "premise",
    "protagonist",
    "pov",
    "tone",
    "difficulty",
    "section_length",
    "features",
)
_FEATURE_FIELDS = ("survival", "inventory", "abilities", "map")


class NewStory(StatesGroup):
    GENRE = State()
    CUSTOM_GENRE = State()
    PREMISE = State()
    PROTAGONIST = State()
    POV = State()
    TONE = State()
    DIFFICULTY = State()
    SECTION_LENGTH = State()
    FEATURES = State()
    CONFIRM = State()


def _kb_rows(
    buttons: list[InlineKeyboardButton], per_row: int = 2
) -> list[list[InlineKeyboardButton]]:
    return [buttons[index : index + per_row] for index in range(0, len(buttons), per_row)]


def _controls(translator: Translator, *, back: bool = True) -> list[InlineKeyboardButton]:
    row = [
        InlineKeyboardButton(text=translator.t("ns_btn_cancel"), callback_data=encode("ns_cancel"))
    ]
    if back:
        row.insert(
            0,
            InlineKeyboardButton(text=translator.t("ns_btn_back"), callback_data=encode("ns_back")),
        )
    return row


def _genre_keyboard(translator: Translator, language: Language) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(
            text=genre_label(genre.value, language), callback_data=encode("ns_genre", genre.value)
        )
        for genre in all_genres()
    ]
    rows = _kb_rows(buttons)
    rows.append(
        [
            InlineKeyboardButton(
                text=translator.t("ns_btn_random"), callback_data=encode("ns_genre", "random")
            ),
            InlineKeyboardButton(
                text=translator.t("ns_btn_custom"), callback_data=encode("ns_genre", "custom")
            ),
        ]
    )
    rows.append(_controls(translator, back=False))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _skip_keyboard(translator: Translator, skip_data: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=translator.t("ns_btn_skip"), callback_data=skip_data),
                InlineKeyboardButton(
                    text=translator.t("ns_btn_back"), callback_data=encode("ns_back")
                ),
                InlineKeyboardButton(
                    text=translator.t("ns_btn_cancel"), callback_data=encode("ns_cancel")
                ),
            ]
        ]
    )


def _premise_keyboard(translator: Translator) -> InlineKeyboardMarkup:
    return _skip_keyboard(translator, encode("ns_skip"))


def _protagonist_keyboard(translator: Translator) -> InlineKeyboardMarkup:
    return _skip_keyboard(translator, encode("ns_skip_protagonist"))


def _choice_keyboard(
    translator: Translator, prefix: str, label_keys: tuple[tuple[str, str], ...]
) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(text=translator.t(key), callback_data=encode(prefix, value))
        for value, key in label_keys
    ]
    rows = _kb_rows(buttons)
    rows.append(_controls(translator))
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _render_genre(target: Message, translator: Translator, language: Language) -> None:
    await target.answer(
        translator.t("ns_genre_title"), reply_markup=_genre_keyboard(translator, language)
    )


async def _render_premise(target: Message, translator: Translator) -> None:
    await target.answer(
        translator.t("ns_premise_title"), reply_markup=_premise_keyboard(translator)
    )


async def _render_protagonist(target: Message, translator: Translator) -> None:
    await target.answer(
        translator.t("ns_protagonist_title"),
        reply_markup=_protagonist_keyboard(translator),
    )


async def _render_pov(target: Message, translator: Translator) -> None:
    await target.answer(
        translator.t("ns_pov_title"),
        reply_markup=_choice_keyboard(
            translator,
            "ns_pov",
            ((POV.FIRST.value, "pov_first"), (POV.THIRD.value, "pov_third")),
        ),
    )


async def _render_tone(target: Message, translator: Translator) -> None:
    await target.answer(
        translator.t("ns_tone_title"),
        reply_markup=_choice_keyboard(
            translator, "ns_tone", tuple((t.value, f"tone_{t.value}") for t in Tone)
        ),
    )


async def _render_difficulty(target: Message, translator: Translator) -> None:
    await target.answer(
        translator.t("ns_difficulty_title"),
        reply_markup=_choice_keyboard(
            translator,
            "ns_difficulty",
            tuple((d.value, f"difficulty_{d.value}") for d in Difficulty),
        ),
    )


async def _render_features(
    target: Message, translator: Translator, data: dict[str, object]
) -> None:
    features = _feature_values(data)
    keyboard = _feature_keyboard(
        translator,
        survival=features["survival"],
        inventory=features["inventory"],
        abilities=features["abilities"],
        map_feature=features["map"],
    )
    await target.answer(translator.t("feat_title"), reply_markup=keyboard)


async def _render_length(target: Message, translator: Translator) -> None:
    await target.answer(
        translator.t("ns_length_title"),
        reply_markup=_choice_keyboard(
            translator, "ns_length", tuple((x.value, f"length_{x.value}") for x in SectionLength)
        ),
    )


async def _go_premise(target: Message, translator: Translator, state: FSMContext) -> None:
    await state.set_state(NewStory.PREMISE)
    await _render_premise(target, translator)


async def _finish_step(
    target: Message,
    translator: Translator,
    state: FSMContext,
    repository: Repository | None = None,
) -> bool:
    data = await state.get_data()
    if not data.get("editing"):
        return False
    await state.update_data(editing=False)
    await _go_confirm(target, translator, state, repository=repository)
    return True


async def _after_premise(
    target: Message,
    translator: Translator,
    state: FSMContext,
    *,
    premise: str | None,
    repository: Repository | None = None,
) -> None:
    await state.update_data(premise=premise)
    if await _finish_step(target, translator, state, repository):
        return
    await state.set_state(NewStory.PROTAGONIST)
    await _render_protagonist(target, translator)


async def _after_protagonist(
    target: Message,
    translator: Translator,
    state: FSMContext,
    *,
    protagonist: str | None,
    repository: Repository | None = None,
) -> None:
    await state.update_data(protagonist=protagonist)
    if await _finish_step(target, translator, state, repository):
        return
    await state.set_state(NewStory.POV)
    await _render_pov(target, translator)


def _fate_enabled(data: dict[str, object], difficulty: Difficulty) -> bool:
    if difficulty is Difficulty.GENTLE:
        # fate only applies to balanced and brutal stories, so gentle never offers it
        return False
    raw = data.get("fate_dice")
    if isinstance(raw, bool):
        return raw
    return difficulty is Difficulty.BRUTAL


def _random_values(
    features: dict[str, bool] | None = None,
) -> dict[str, str | bool | None]:
    chosen = random_setup(random.SystemRandom())
    selected_features = features or {field: False for field in _FEATURE_FIELDS}
    return {
        "genre": chosen.genre,
        "premise": chosen.premise,
        "protagonist": None,
        "pov": chosen.pov.value,
        "tone": chosen.tone.value,
        "difficulty": chosen.difficulty.value,
        "section_length": chosen.section_length.value,
        "fate_dice": chosen.fate_dice,
        **selected_features,
        "randomized": True,
        "editing": False,
    }


def _feature_values(data: dict[str, object]) -> dict[str, bool]:
    return {field: data.get(field) is True for field in _FEATURE_FIELDS}


def _feature_keyboard(
    translator: Translator,
    survival: bool = False,
    inventory: bool = False,
    abilities: bool = False,
    map_feature: bool = False,
) -> InlineKeyboardMarkup:
    s_label = translator.t("feat_survival")
    i_label = translator.t("feat_inventory")
    a_label = translator.t("feat_abilities")
    m_label = translator.t("feat_map")
    b_label = translator.t("ns_btn_back")
    c_label = translator.t("ns_btn_confirm")

    btn_survival = InlineKeyboardButton(
        text=f"{'☑️' if survival else '☐'} {s_label}",
        callback_data=encode("feat_toggle", "survival"),
    )
    btn_inventory = InlineKeyboardButton(
        text=f"{'☑️' if inventory else '☐'} {i_label}",
        callback_data=encode("feat_toggle", "inventory"),
    )
    btn_abilities = InlineKeyboardButton(
        text=f"{'☑️' if abilities else '☐'} {a_label}",
        callback_data=encode("feat_toggle", "abilities"),
    )
    btn_map = InlineKeyboardButton(
        text=f"{'☑️' if map_feature else '☐'} {m_label}",
        callback_data=encode("feat_toggle", "map"),
    )
    btn_back = InlineKeyboardButton(text=b_label, callback_data=encode("ns_back"))
    btn_confirm = InlineKeyboardButton(text=c_label, callback_data=encode("feat_continue"))

    rows: list[list[InlineKeyboardButton]] = [
        [btn_survival, btn_inventory],
        [btn_abilities, btn_map],
        [btn_back, btn_confirm],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _go_confirm(
    target: Message,
    translator: Translator,
    state: FSMContext,
    *,
    randomized: bool | None = None,
    repository: Repository | None = None,
) -> None:
    await state.set_state(NewStory.CONFIRM)
    data = await state.get_data()
    show_reroll = bool(data.get("randomized")) if randomized is None else randomized
    difficulty = _safe_enum(Difficulty, data.get("difficulty"), Difficulty.BALANCED)
    fate = _fate_enabled(data, difficulty)
    keyboard = _confirm_keyboard(
        translator,
        randomized=show_reroll,
        fate=fate,
        show_fate=difficulty is not Difficulty.GENTLE,
    )
    setup = _seed_from_data(data)
    if repository is not None:
        await store_seed(repository, setup, created_at=utc_now())
    text = f"{translator.t('ns_confirm_title')}\n\n{_confirmation_card(translator, data)}"
    bot_username = data.get("bot_username")
    link = (
        seed_link(bot_username, setup) if isinstance(bot_username, str) and bot_username else None
    )
    if link is not None:
        text = f"{text}\n\n{translator.t('seed_link_line', link=link)}"
    await target.answer(text, reply_markup=keyboard)


def _seed_from_data(data: dict[str, object]) -> SeedSetup:
    genre_value = str(data.get("genre") or all_genres()[0].value)
    pov = _safe_enum(POV, data.get("pov"), POV.THIRD)
    tone = _safe_enum(Tone, data.get("tone"), Tone.BALANCED)
    difficulty = _safe_enum(Difficulty, data.get("difficulty"), Difficulty.BALANCED)
    length = _safe_enum(SectionLength, data.get("section_length"), SectionLength.SHORT)
    premise_raw = data.get("premise")
    premise = (
        clean_user_text(premise_raw, MAX_PREMISE_LENGTH) if isinstance(premise_raw, str) else None
    )
    protagonist_raw = data.get("protagonist")
    protagonist = (
        clean_user_text(protagonist_raw, MAX_PROTAGONIST_LENGTH)
        if isinstance(protagonist_raw, str)
        else None
    )
    return make_seed_setup(
        genre=genre_value,
        premise=premise or None,
        protagonist=protagonist or None,
        pov=pov,
        tone=tone,
        difficulty=difficulty,
        section_length=length,
        fate_dice=_fate_enabled(data, difficulty),
        **_feature_values(data),
    )


def _seed_values(setup: SeedSetup) -> dict[str, str | bool | None]:
    return {
        "genre": setup.genre,
        "premise": setup.premise,
        "protagonist": setup.protagonist,
        "pov": setup.pov.value,
        "tone": setup.tone.value,
        "difficulty": setup.difficulty.value,
        "section_length": setup.section_length.value,
        "fate_dice": setup.fate_dice,
        "survival": setup.survival,
        "inventory": setup.inventory,
        "abilities": setup.abilities,
        "map": setup.map,
        "randomized": False,
        "editing": False,
    }


def _confirm_keyboard(
    translator: Translator, *, randomized: bool, fate: bool, show_fate: bool = True
) -> InlineKeyboardMarkup:
    top_row = [
        InlineKeyboardButton(
            text=f"▶️ {translator.t('ns_btn_confirm')}", callback_data=encode("ns_confirm")
        )
    ]
    if randomized:
        top_row.append(
            InlineKeyboardButton(
                text=f"🔄 {translator.t('ns_btn_reroll')}", callback_data=encode("ns_reroll")
            )
        )
    fate_label = translator.t("ns_fate_on" if fate else "ns_fate_off")
    fate_row = [
        InlineKeyboardButton(
            text=f"🎲 {translator.t('ns_btn_fate')}: {fate_label}",
            callback_data=encode("ns_fate"),
        )
    ]
    edit_buttons = [
        InlineKeyboardButton(
            text=f"✏️ {translator.t(f'ns_edit_{field}')}",
            callback_data=encode("ns_edit", field),
        )
        for field in _EDIT_FIELDS
    ]
    rows: list[list[InlineKeyboardButton]] = [top_row]
    if show_fate:
        rows.append(fate_row)
    rows.extend(_kb_rows(edit_buttons))
    rows.append(_controls(translator))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _confirmation_card(translator: Translator, data: dict[str, object]) -> str:
    language = translator.language
    genre_value = str(data.get("genre") or "")
    pov = _safe_enum(POV, data.get("pov"), POV.THIRD)
    tone = _safe_enum(Tone, data.get("tone"), Tone.BALANCED)
    difficulty = _safe_enum(Difficulty, data.get("difficulty"), Difficulty.BALANCED)
    length = _safe_enum(SectionLength, data.get("section_length"), SectionLength.SHORT)
    premise = data.get("premise")
    protagonist = data.get("protagonist")
    fate = _fate_enabled(data, difficulty)
    features = _feature_values(data)
    return translator.t(
        "ns_confirm_card",
        genre=genre_label(genre_value, language),
        premise=str(premise) if premise else translator.t("ns_premise_none"),
        protagonist=(str(protagonist) if protagonist else translator.t("ns_protagonist_none")),
        pov=translator.t(f"pov_{pov.value}"),
        tone=translator.t(f"tone_{tone.value}"),
        difficulty=translator.t(f"difficulty_{difficulty.value}"),
        length=translator.t(f"length_{length.value}"),
        fate=translator.t("ns_fate_on" if fate else "ns_fate_off"),
        survival=translator.t(f"feat_survival_{'on' if features['survival'] else 'off'}"),
        inventory=translator.t(f"feat_inventory_{'on' if features['inventory'] else 'off'}"),
        abilities=translator.t(f"feat_abilities_{'on' if features['abilities'] else 'off'}"),
        map=translator.t(f"feat_map_{'on' if features['map'] else 'off'}"),
    )


def _setup_from(user: User, data: dict[str, object]) -> StorySetup:
    genre_value = str(data.get("genre") or all_genres()[0].value)
    pov = _safe_enum(POV, data.get("pov"), POV.THIRD)
    tone = _safe_enum(Tone, data.get("tone"), Tone.BALANCED)
    difficulty = _safe_enum(Difficulty, data.get("difficulty"), Difficulty.BALANCED)
    length = _safe_enum(SectionLength, data.get("section_length"), SectionLength.SHORT)
    premise_raw = data.get("premise")
    premise = str(premise_raw) if isinstance(premise_raw, str) and premise_raw else None
    protagonist_raw = data.get("protagonist")
    protagonist = (
        clean_user_text(protagonist_raw, MAX_PROTAGONIST_LENGTH)
        if isinstance(protagonist_raw, str) and protagonist_raw
        else ""
    ) or None
    return StorySetup(
        user_id=user.user_id,
        title="",
        genre=genre_value,
        seed=premise,
        protagonist=protagonist,
        language=user.preferences.language,
        pov=pov,
        tone=tone,
        difficulty=difficulty,
        section_length=length,
        fate_dice=_fate_enabled(data, difficulty),
        **_feature_values(data),
    )


def _safe_enum[E: (POV, Tone, Difficulty, SectionLength)](
    kind: type[E], value: object, default: E
) -> E:
    try:
        return kind(str(value if value is not None else default.value))
    except ValueError:
        return default


def _message_of(callback: CallbackQuery) -> Message | None:
    return callback.message if isinstance(callback.message, Message) else None


async def _stale(callback: CallbackQuery, translator: Translator) -> None:
    await callback.answer(translator.t("ns_stale"))


def _callback_part(callback: CallbackQuery) -> str:
    parsed = decode(callback.data or "")
    return parsed.part if parsed is not None else ""


@router.message(Command("cancel"))
async def on_cancel_command(message: Message, translator: Translator, state: FSMContext) -> None:
    await state.clear()
    await message.answer(translator.t("ns_cancelled"))


@router.message(Command("new"))
async def on_new_command(
    message: Message,
    user: User,
    translator: Translator,
    state: FSMContext,
    bot_username: str = "",
) -> None:
    await open_new_story(message, user, translator, state, bot_username=bot_username)


@router.message(Command("random"))
async def on_random_command(
    message: Message,
    user: User,
    translator: Translator,
    state: FSMContext,
    repository: Repository | None = None,
    bot_username: str = "",
) -> None:
    await open_random_story(
        message,
        translator,
        state,
        preferences=user.preferences,
        repository=repository,
        bot_username=bot_username,
    )


async def open_new_story(
    message: Message,
    user: User,
    translator: Translator,
    state: FSMContext,
    *,
    bot_username: str = "",
) -> None:
    await state.clear()
    await state.set_state(NewStory.GENRE)
    # Remember last feature choices; first-use default all four toggles off
    await state.update_data(
        bot_username=bot_username,
        survival=user.preferences.survival,
        inventory=user.preferences.inventory,
        abilities=user.preferences.abilities,
        map=user.preferences.map,
    )
    await _render_genre(message, translator, user.preferences.language)


async def open_random_story(
    message: Message,
    translator: Translator,
    state: FSMContext,
    *,
    preferences: UserPreferences | None = None,
    repository: Repository | None = None,
    bot_username: str = "",
) -> None:
    await state.clear()
    features = (
        {field: getattr(preferences, field) for field in _FEATURE_FIELDS}
        if preferences is not None
        else None
    )
    await state.set_state(NewStory.FEATURES)
    await state.update_data(_random_values(features), bot_username=bot_username)
    await _render_features(message, translator, data=await state.get_data())


async def open_seed_story(
    target: Message,
    translator: Translator,
    state: FSMContext,
    repository: Repository,
    payload: str,
    *,
    bot_username: str = "",
) -> bool:
    setup = await resolve_seed(repository, payload)
    if setup is None:
        await target.answer(translator.t("seed_invalid"))
        return False
    await state.clear()
    await state.update_data({**_seed_values(setup), "bot_username": bot_username})
    await _go_confirm(target, translator, state, randomized=False, repository=repository)
    return True


@router.callback_query(F.data.startswith("1.ns_genre."))
async def on_genre(
    callback: CallbackQuery,
    translator: Translator,
    user: User,
    state: FSMContext,
    repository: Repository | None = None,
) -> None:
    await callback.answer()
    if await state.get_state() != NewStory.GENRE:
        await _stale(callback, translator)
        return
    value = _callback_part(callback)
    target = _message_of(callback)
    if target is None:
        return

    if value == "custom":
        await state.set_state(NewStory.CUSTOM_GENRE)
        await target.answer(translator.t("ns_custom_genre_title"))
        return
    if value == "random":
        data = await state.get_data()
        await state.update_data(_random_values(_feature_values(data)))
        await state.set_state(NewStory.FEATURES)
        await _render_features(target, translator, data=await state.get_data())
        return
    if value in {genre.value for genre in all_genres()}:
        await state.update_data(genre=value)
    else:
        await _stale(callback, translator)
        return
    if await _finish_step(target, translator, state, repository):
        return
    await _go_premise(target, translator, state)


@router.message(StateFilter(NewStory.CUSTOM_GENRE), F.text, ~F.text.startswith("/"))
async def on_custom_genre(
    message: Message,
    translator: Translator,
    state: FSMContext,
    repository: Repository | None = None,
) -> None:
    raw = message.text or ""
    if has_control_characters(raw):
        await message.answer(translator.t("ns_invalid_text"))
        return
    if len(raw.strip()) > MAX_CUSTOM_GENRE_LENGTH:
        await message.answer(
            translator.t("ns_custom_genre_too_long", limit=MAX_CUSTOM_GENRE_LENGTH)
        )
        return
    cleaned = sanitize_custom_genre(raw)
    if cleaned is None:
        await message.answer(translator.t("ns_invalid_text"))
        return
    await state.update_data(genre=cleaned)
    if await _finish_step(message, translator, state, repository):
        return
    await _go_premise(message, translator, state)


@router.message(StateFilter(NewStory.CUSTOM_GENRE), ~F.text.startswith("/"))
async def on_custom_genre_other(message: Message, translator: Translator) -> None:
    await message.answer(translator.t("ns_invalid_text"))


@router.message(StateFilter(NewStory.PREMISE), F.text, ~F.text.startswith("/"))
async def on_premise(
    message: Message,
    translator: Translator,
    state: FSMContext,
    repository: Repository | None = None,
) -> None:
    raw = message.text or ""
    if has_control_characters(raw):
        await message.answer(translator.t("ns_invalid_text"))
        return
    if len(raw) > MAX_PREMISE_LENGTH:
        await message.answer(translator.t("ns_premise_too_long", limit=MAX_PREMISE_LENGTH))
        return
    premise = clean_user_text(raw, MAX_PREMISE_LENGTH)
    await _after_premise(message, translator, state, premise=premise or None, repository=repository)


@router.message(StateFilter(NewStory.PREMISE), ~F.text.startswith("/"))
async def on_premise_other(message: Message, translator: Translator) -> None:
    await message.answer(translator.t("ns_invalid_text"))


@router.callback_query(F.data == encode("ns_skip"))
async def on_premise_skip(
    callback: CallbackQuery,
    translator: Translator,
    state: FSMContext,
    repository: Repository | None = None,
) -> None:
    await callback.answer()
    if await state.get_state() != NewStory.PREMISE:
        await _stale(callback, translator)
        return
    target = _message_of(callback)
    if target is None:
        return
    await _after_premise(target, translator, state, premise=None, repository=repository)


@router.message(StateFilter(NewStory.PROTAGONIST), F.text, ~F.text.startswith("/"))
async def on_protagonist(
    message: Message,
    translator: Translator,
    state: FSMContext,
    repository: Repository | None = None,
) -> None:
    raw = message.text or ""
    if has_control_characters(raw):
        await message.answer(translator.t("ns_invalid_text"))
        return
    if len(raw) > MAX_PROTAGONIST_LENGTH:
        await message.answer(translator.t("ns_protagonist_too_long", limit=MAX_PROTAGONIST_LENGTH))
        return
    protagonist = clean_user_text(raw, MAX_PROTAGONIST_LENGTH)
    await _after_protagonist(
        message, translator, state, protagonist=protagonist or None, repository=repository
    )


@router.message(StateFilter(NewStory.PROTAGONIST), ~F.text.startswith("/"))
async def on_protagonist_other(message: Message, translator: Translator) -> None:
    await message.answer(translator.t("ns_invalid_text"))


@router.callback_query(F.data == encode("ns_skip_protagonist"))
async def on_protagonist_skip(
    callback: CallbackQuery,
    translator: Translator,
    state: FSMContext,
    repository: Repository | None = None,
) -> None:
    await callback.answer()
    if await state.get_state() != NewStory.PROTAGONIST:
        await _stale(callback, translator)
        return
    target = _message_of(callback)
    if target is None:
        return
    await _after_protagonist(target, translator, state, protagonist=None, repository=repository)


@router.callback_query(F.data.startswith("1.ns_pov."))
async def on_pov(
    callback: CallbackQuery,
    translator: Translator,
    state: FSMContext,
    repository: Repository | None = None,
) -> None:
    await callback.answer()
    if await state.get_state() != NewStory.POV:
        await _stale(callback, translator)
        return
    value = _callback_part(callback)
    if value not in {pov.value for pov in POV}:
        await _stale(callback, translator)
        return
    await state.update_data(pov=value)
    target = _message_of(callback)
    if target is None:
        return
    if await _finish_step(target, translator, state, repository):
        return
    await state.set_state(NewStory.TONE)
    await _render_tone(target, translator)


@router.callback_query(F.data.startswith("1.ns_tone."))
async def on_tone(
    callback: CallbackQuery,
    translator: Translator,
    state: FSMContext,
    repository: Repository | None = None,
) -> None:
    await callback.answer()
    if await state.get_state() != NewStory.TONE:
        await _stale(callback, translator)
        return
    value = _callback_part(callback)
    if value not in {t.value for t in Tone}:
        await _stale(callback, translator)
        return
    await state.update_data(tone=value)
    target = _message_of(callback)
    if target is None:
        return
    if await _finish_step(target, translator, state, repository):
        return
    await state.set_state(NewStory.DIFFICULTY)
    await _render_difficulty(target, translator)


@router.callback_query(F.data.startswith("1.ns_difficulty."))
async def on_difficulty(
    callback: CallbackQuery,
    translator: Translator,
    state: FSMContext,
    repository: Repository | None = None,
) -> None:
    await callback.answer()
    if await state.get_state() != NewStory.DIFFICULTY:
        await _stale(callback, translator)
        return
    value = _callback_part(callback)
    if value not in {d.value for d in Difficulty}:
        await _stale(callback, translator)
        return
    await state.update_data(difficulty=value, fate_dice=value == Difficulty.BRUTAL.value)
    target = _message_of(callback)
    if target is None:
        return
    if await _finish_step(target, translator, state, repository):
        return
    await state.set_state(NewStory.SECTION_LENGTH)
    await _render_length(target, translator)


@router.callback_query(F.data.startswith("1.ns_length."))
async def on_length(
    callback: CallbackQuery,
    translator: Translator,
    state: FSMContext,
    repository: Repository | None = None,
) -> None:
    await callback.answer()
    if await state.get_state() != NewStory.SECTION_LENGTH:
        await _stale(callback, translator)
        return
    value = _callback_part(callback)
    if value not in {x.value for x in SectionLength}:
        await _stale(callback, translator)
        return
    await state.update_data(section_length=value)
    target = _message_of(callback)
    if target is None:
        return
    if await _finish_step(target, translator, state, repository):
        return
    await state.set_state(NewStory.FEATURES)
    await _render_features(target, translator, data=await state.get_data())


@router.callback_query(F.data.startswith("1.ns_edit."))
async def on_edit(callback: CallbackQuery, translator: Translator, state: FSMContext) -> None:
    await callback.answer()
    if await state.get_state() != NewStory.CONFIRM:
        await _stale(callback, translator)
        return
    field = _callback_part(callback)
    target = _message_of(callback)
    if target is None:
        return
    if field not in _EDIT_FIELDS:
        await _stale(callback, translator)
        return
    await state.update_data(editing=True)
    match field:
        case "genre":
            await state.set_state(NewStory.GENRE)
            await _render_genre(target, translator, translator.language)
        case "premise":
            await state.set_state(NewStory.PREMISE)
            await _render_premise(target, translator)
        case "protagonist":
            await state.set_state(NewStory.PROTAGONIST)
            await _render_protagonist(target, translator)
        case "pov":
            await state.set_state(NewStory.POV)
            await _render_pov(target, translator)
        case "tone":
            await state.set_state(NewStory.TONE)
            await _render_tone(target, translator)
        case "difficulty":
            await state.set_state(NewStory.DIFFICULTY)
            await _render_difficulty(target, translator)
        case "section_length":
            await state.set_state(NewStory.SECTION_LENGTH)
            await _render_length(target, translator)
        case "features":
            await state.set_state(NewStory.FEATURES)
            await _render_features(target, translator, data=await state.get_data())


@router.callback_query(F.data == encode("ns_fate"))
async def on_fate_toggle(
    callback: CallbackQuery,
    translator: Translator,
    state: FSMContext,
    repository: Repository | None = None,
) -> None:
    await callback.answer()
    if await state.get_state() != NewStory.CONFIRM:
        await _stale(callback, translator)
        return
    target = _message_of(callback)
    if target is None:
        return
    data = await state.get_data()
    difficulty = _safe_enum(Difficulty, data.get("difficulty"), Difficulty.BALANCED)
    await state.update_data(fate_dice=not _fate_enabled(data, difficulty))
    await _go_confirm(target, translator, state, repository=repository)


@router.callback_query(F.data.startswith("1.feat_toggle."))
async def on_feat_toggle(
    callback: CallbackQuery,
    translator: Translator,
    state: FSMContext,
) -> None:
    await callback.answer()
    if await state.get_state() != NewStory.FEATURES:
        await _stale(callback, translator)
        return
    target = _message_of(callback)
    if target is None:
        return
    value = _callback_part(callback)
    if value not in {"survival", "inventory", "abilities", "map"}:
        await _stale(callback, translator)
        return
    data = await state.get_data()
    current = data.get(value, False)
    await state.update_data({value: current is not True})
    await _render_features(target, translator, data=await state.get_data())


@router.callback_query(F.data == encode("feat_continue"))
async def on_features_continue(
    callback: CallbackQuery,
    translator: Translator,
    state: FSMContext,
    repository: Repository | None = None,
) -> None:
    await callback.answer()
    if await state.get_state() != NewStory.FEATURES:
        await _stale(callback, translator)
        return
    target = _message_of(callback)
    if target is None:
        return
    if await _finish_step(target, translator, state, repository):
        return
    await _go_confirm(target, translator, state, repository=repository)


@router.callback_query(F.data == encode("ns_reroll"))
async def on_reroll(
    callback: CallbackQuery,
    translator: Translator,
    state: FSMContext,
    repository: Repository | None = None,
) -> None:
    await callback.answer()
    if await state.get_state() != NewStory.CONFIRM:
        await _stale(callback, translator)
        return
    target = _message_of(callback)
    if target is None:
        return
    data = await state.get_data()
    await state.update_data(_random_values(_feature_values(data)))
    await _go_confirm(target, translator, state, randomized=True, repository=repository)


@router.callback_query(F.data == encode("ns_confirm"))
async def on_confirm(
    callback: CallbackQuery,
    translator: Translator,
    user: User,
    state: FSMContext,
    repository: Repository,
    engine: StoryEngine,
    session: PlaySession,
    bot: Bot,
    play_config: PlayConfig = DEFAULT_PLAY_CONFIG,
) -> None:
    await callback.answer()
    if await state.get_state() != NewStory.CONFIRM:
        await _stale(callback, translator)
        return
    target = _message_of(callback)
    if target is None:
        return
    if session.lock.locked():
        # keep the wizard state so the player can confirm again once the current section is done
        await target.answer(translator.t("still_writing"))
        return

    data = await state.get_data()
    setup = _setup_from(user, data)
    # Remember last feature choices
    preferences = replace(user.preferences, **_feature_values(data))
    await repository.save_preferences(user.user_id, preferences)
    await store_seed(repository, _seed_from_data(data), created_at=utc_now())
    stored_bot_username = data.get("bot_username")
    bot_username = stored_bot_username if isinstance(stored_bot_username, str) else ""
    await state.clear()
    await answer_in_mode(target, translator, session, ChatMode.PLAYING, translator.t("ns_writing"))

    result = await run_opening(
        message=target,
        setup=setup,
        engine=engine,
        translator=translator,
        session=session,
        bot=bot,
        config=play_config,
        preferred=user.preferences.preferred,
        stream_mode=user.preferences.stream_mode,
        bot_username=bot_username,
        repository=repository,
    )
    if result is not None and result.persisted:
        await notify_story_achievements(target, translator, repository, setup.user_id, result.story)


@router.callback_query(F.data == encode("ns_cancel"))
async def on_cancel(callback: CallbackQuery, translator: Translator, state: FSMContext) -> None:
    await callback.answer()
    await state.clear()
    target = _message_of(callback)
    if target is None:
        return
    await target.answer(translator.t("ns_cancelled"))


@router.callback_query(F.data == encode("ns_back"))
async def on_back(
    callback: CallbackQuery,
    translator: Translator,
    state: FSMContext,
    repository: Repository | None = None,
) -> None:
    await callback.answer()
    current = await state.get_state()
    target = _message_of(callback)
    if current is None or target is None:
        await _stale(callback, translator)
        return
    data = await state.get_data()
    if data.get("editing"):
        await state.update_data(editing=False)
        await _go_confirm(target, translator, state, repository=repository)
        return
    language = translator.language
    if current in {NewStory.CUSTOM_GENRE, NewStory.PREMISE}:
        await state.set_state(NewStory.GENRE)
        await _render_genre(target, translator, language)
    elif current == NewStory.PROTAGONIST:
        await state.set_state(NewStory.PREMISE)
        await _render_premise(target, translator)
    elif current == NewStory.POV:
        await state.set_state(NewStory.PROTAGONIST)
        await _render_protagonist(target, translator)
    elif current == NewStory.TONE:
        await state.set_state(NewStory.POV)
        await _render_pov(target, translator)
    elif current == NewStory.DIFFICULTY:
        await state.set_state(NewStory.TONE)
        await _render_tone(target, translator)
    elif current == NewStory.SECTION_LENGTH:
        await state.set_state(NewStory.DIFFICULTY)
        await _render_difficulty(target, translator)
    elif current == NewStory.FEATURES:
        await state.set_state(NewStory.SECTION_LENGTH)
        await _render_length(target, translator)
    elif current == NewStory.CONFIRM:
        await state.set_state(NewStory.FEATURES)
        await _render_features(target, translator, data=data)
    else:
        await _stale(callback, translator)
