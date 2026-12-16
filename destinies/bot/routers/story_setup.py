"""New-story flow: genre, premise, POV, tone, difficulty, length, confirmation."""

from __future__ import annotations

import secrets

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
    random_genre,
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
)
from destinies.story.text import (
    MAX_CUSTOM_GENRE_LENGTH,
    MAX_PREMISE_LENGTH,
    clean_user_text,
    has_control_characters,
)

router = Router(name="story_setup")

# short curated premises; random can seed the prompt without committing the player
RANDOM_PREMISES = (
    "A letter arrives that seems to be addressed to your childhood self.",
    "A map appears on your pillow naming streets that do not exist.",
    "Someone returns an object you lost years ago, with no explanation.",
    "A storm forces you into a town where every resident insists you are expected.",
    "A tiny key is delivered in a parcel with your name and no sender.",
    "Your shadow takes one step in the opposite direction.",
    "A room in your home has a door you are sure was not there yesterday.",
    "A song you have never heard plays from every screen in the city.",
    "A stranger asks for your help finding someone named exactly like you.",
    "The last train on the line stops at a platform for a vanished village.",
    "A diary in your handwriting describes events that have not happened.",
    "A cat brings you something that looks like evidence.",
)


class NewStory(StatesGroup):
    GENRE = State()
    CUSTOM_GENRE = State()
    PREMISE = State()
    POV = State()
    TONE = State()
    DIFFICULTY = State()
    SECTION_LENGTH = State()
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


def _premise_keyboard(translator: Translator) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translator.t("ns_btn_skip"), callback_data=encode("ns_skip")
                ),
                InlineKeyboardButton(
                    text=translator.t("ns_btn_back"), callback_data=encode("ns_back")
                ),
                InlineKeyboardButton(
                    text=translator.t("ns_btn_cancel"), callback_data=encode("ns_cancel")
                ),
            ]
        ]
    )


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


async def _go_pov(
    target: Message, translator: Translator, state: FSMContext, *, premise: str | None
) -> None:
    await state.update_data(premise=premise)
    await state.set_state(NewStory.POV)
    await _render_pov(target, translator)


async def _go_confirm(
    target: Message, translator: Translator, state: FSMContext, language: Language
) -> None:
    await state.set_state(NewStory.CONFIRM)
    data = await state.get_data()
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translator.t("ns_btn_confirm"), callback_data=encode("ns_confirm")
                )
            ],
            _controls(translator),
        ]
    )
    await target.answer(
        f"{translator.t('ns_confirm_title')}\n\n{_confirmation_card(translator, data, language)}",
        reply_markup=keyboard,
    )


def _confirmation_card(translator: Translator, data: dict[str, object], language: Language) -> str:
    genre_value = str(data.get("genre") or "")
    pov = _safe_enum(POV, data.get("pov"), POV.THIRD)
    tone = _safe_enum(Tone, data.get("tone"), Tone.BALANCED)
    difficulty = _safe_enum(Difficulty, data.get("difficulty"), Difficulty.BALANCED)
    length = _safe_enum(SectionLength, data.get("section_length"), SectionLength.SHORT)
    premise = data.get("premise")
    return translator.t(
        "ns_confirm_card",
        genre=genre_label(genre_value, language),
        premise=str(premise) if premise else translator.t("ns_premise_none"),
        pov=translator.t(f"pov_{pov.value}"),
        tone=translator.t(f"tone_{tone.value}"),
        difficulty=translator.t(f"difficulty_{difficulty.value}"),
        length=translator.t(f"length_{length.value}"),
    )


def _setup_from(user: User, data: dict[str, object]) -> StorySetup:
    genre_value = str(data.get("genre") or all_genres()[0].value)
    pov = _safe_enum(POV, data.get("pov"), POV.THIRD)
    tone = _safe_enum(Tone, data.get("tone"), Tone.BALANCED)
    difficulty = _safe_enum(Difficulty, data.get("difficulty"), Difficulty.BALANCED)
    length = _safe_enum(SectionLength, data.get("section_length"), SectionLength.SHORT)
    premise_raw = data.get("premise")
    premise = str(premise_raw) if isinstance(premise_raw, str) and premise_raw else None
    return StorySetup(
        user_id=user.user_id,
        title=genre_label(genre_value, user.preferences.language),
        genre=genre_value,
        seed=premise,
        protagonist=None,
        language=user.preferences.language,
        pov=pov,
        tone=tone,
        difficulty=difficulty,
        section_length=length,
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
    message: Message, user: User, translator: Translator, state: FSMContext
) -> None:
    await open_new_story(message, user, translator, state)


@router.message(Command("random"))
async def on_random_command(message: Message, translator: Translator, state: FSMContext) -> None:
    await open_random_story(message, translator, state)


async def open_new_story(
    message: Message, user: User, translator: Translator, state: FSMContext
) -> None:
    await state.clear()
    await state.set_state(NewStory.GENRE)
    await _render_genre(message, translator, user.preferences.language)


async def open_random_story(message: Message, translator: Translator, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(NewStory.PREMISE)
    await state.update_data(
        genre=random_genre().value,
        random_premise=secrets.choice(RANDOM_PREMISES),
    )
    await _render_premise(message, translator)


@router.callback_query(F.data.startswith("1.ns_genre."))
async def on_genre(
    callback: CallbackQuery, translator: Translator, user: User, state: FSMContext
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
        await state.update_data(random_premise=None)
        await target.answer(translator.t("ns_custom_genre_title"))
        return
    if value == "random":
        chosen = random_genre()
        await state.update_data(genre=chosen.value, random_premise=secrets.choice(RANDOM_PREMISES))
    elif value in {genre.value for genre in all_genres()}:
        await state.update_data(genre=value, random_premise=None)
    else:
        await _stale(callback, translator)
        return
    await _go_premise(target, translator, state)


@router.message(StateFilter(NewStory.CUSTOM_GENRE), F.text, ~F.text.startswith("/"))
async def on_custom_genre(message: Message, translator: Translator, state: FSMContext) -> None:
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
    await state.update_data(genre=cleaned, random_premise=None)
    await _go_premise(message, translator, state)


@router.message(StateFilter(NewStory.CUSTOM_GENRE), ~F.text.startswith("/"))
async def on_custom_genre_other(message: Message, translator: Translator) -> None:
    await message.answer(translator.t("ns_invalid_text"))


@router.message(StateFilter(NewStory.PREMISE), F.text, ~F.text.startswith("/"))
async def on_premise(message: Message, translator: Translator, state: FSMContext) -> None:
    raw = message.text or ""
    if has_control_characters(raw):
        await message.answer(translator.t("ns_invalid_text"))
        return
    if len(raw) > MAX_PREMISE_LENGTH:
        await message.answer(translator.t("ns_premise_too_long", limit=MAX_PREMISE_LENGTH))
        return
    premise = clean_user_text(raw, MAX_PREMISE_LENGTH)
    await _go_pov(message, translator, state, premise=premise or None)


@router.message(StateFilter(NewStory.PREMISE), ~F.text.startswith("/"))
async def on_premise_other(message: Message, translator: Translator) -> None:
    await message.answer(translator.t("ns_invalid_text"))


@router.callback_query(F.data == encode("ns_skip"))
async def on_premise_skip(
    callback: CallbackQuery, translator: Translator, state: FSMContext
) -> None:
    await callback.answer()
    if await state.get_state() != NewStory.PREMISE:
        await _stale(callback, translator)
        return
    target = _message_of(callback)
    if target is None:
        return
    data = await state.get_data()
    random_premise = data.get("random_premise")
    premise = random_premise if isinstance(random_premise, str) and random_premise else None
    await _go_pov(target, translator, state, premise=premise)


@router.callback_query(F.data.startswith("1.ns_pov."))
async def on_pov(callback: CallbackQuery, translator: Translator, state: FSMContext) -> None:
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
    await state.set_state(NewStory.TONE)
    await _render_tone(target, translator)


@router.callback_query(F.data.startswith("1.ns_tone."))
async def on_tone(callback: CallbackQuery, translator: Translator, state: FSMContext) -> None:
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
    await state.set_state(NewStory.DIFFICULTY)
    await _render_difficulty(target, translator)


@router.callback_query(F.data.startswith("1.ns_difficulty."))
async def on_difficulty(callback: CallbackQuery, translator: Translator, state: FSMContext) -> None:
    await callback.answer()
    if await state.get_state() != NewStory.DIFFICULTY:
        await _stale(callback, translator)
        return
    value = _callback_part(callback)
    if value not in {d.value for d in Difficulty}:
        await _stale(callback, translator)
        return
    await state.update_data(difficulty=value)
    target = _message_of(callback)
    if target is None:
        return
    await state.set_state(NewStory.SECTION_LENGTH)
    await _render_length(target, translator)


@router.callback_query(F.data.startswith("1.ns_length."))
async def on_length(
    callback: CallbackQuery, translator: Translator, user: User, state: FSMContext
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
    await _go_confirm(target, translator, state, user.preferences.language)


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
    callback: CallbackQuery, translator: Translator, user: User, state: FSMContext
) -> None:
    await callback.answer()
    current = await state.get_state()
    target = _message_of(callback)
    if current is None or target is None:
        await _stale(callback, translator)
        return
    language = user.preferences.language

    if current == NewStory.CUSTOM_GENRE or current == NewStory.PREMISE:
        await state.set_state(NewStory.GENRE)
        await _render_genre(target, translator, language)
    elif current == NewStory.POV:
        await state.set_state(NewStory.PREMISE)
        await _render_premise(target, translator)
    elif current == NewStory.TONE:
        await state.set_state(NewStory.POV)
        await _render_pov(target, translator)
    elif current == NewStory.DIFFICULTY:
        await state.set_state(NewStory.TONE)
        await _render_tone(target, translator)
    elif current == NewStory.SECTION_LENGTH:
        await state.set_state(NewStory.DIFFICULTY)
        await _render_difficulty(target, translator)
    elif current == NewStory.CONFIRM:
        await state.set_state(NewStory.SECTION_LENGTH)
        await _render_length(target, translator)
    else:
        await _stale(callback, translator)
