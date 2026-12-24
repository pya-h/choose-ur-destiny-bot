"""Settings: language, story defaults, model picker, streaming, export format, data."""

from __future__ import annotations

import json
from dataclasses import replace

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from destinies.bot.callbacks import decode, encode
from destinies.bot.i18n import Translator
from destinies.bot.keyboards import language_keyboard
from destinies.config import ModelRegistry
from destinies.db.repository import Repository
from destinies.llm.client import LlmClient
from destinies.llm.health import HealthRegistry, HealthStatus, ModelHealth
from destinies.story.models import (
    POV,
    Difficulty,
    ExportFormat,
    SectionLength,
    StreamMode,
    Tone,
    User,
    UserPreferences,
)
from destinies.timeutil import to_iso

router = Router(name="settings")

_POV_LABELS = ((POV.FIRST.value, "pov_first"), (POV.THIRD.value, "pov_third"))
_TONE_LABELS = tuple((t.value, f"tone_{t.value}") for t in Tone)
_DIFFICULTY_LABELS = tuple((d.value, f"difficulty_{d.value}") for d in Difficulty)
_LENGTH_LABELS = tuple(
    (x.value, f"length_{x.value}", f"{x.word_range[0]}-{x.word_range[1]}") for x in SectionLength
)
_EXPORT_LABELS = tuple((x.value, f"export_format_{x.value}") for x in ExportFormat)
_STREAM_MODE_LABELS = tuple((x.value, f"stream_mode_{x.value}") for x in StreamMode)
_DIGEST_LABELS = (("on", "digest_opt_in"), ("off", "digest_off"))

_SETTINGS_SECTIONS = (
    ("settings_language", "language"),
    ("settings_pov", "pov"),
    ("settings_tone", "tone"),
    ("settings_difficulty", "difficulty"),
    ("settings_length", "length"),
    ("settings_model", "model"),
    ("settings_streaming", "streaming"),
    ("settings_export_format", "export"),
    ("settings_digest", "digest"),
    ("settings_privacy", "privacy"),
)


def render_settings(translator: Translator, user: User) -> str:
    prefs = user.preferences
    preferred = prefs.preferred
    model = f"{preferred.provider}:{preferred.model}" if preferred else translator.t("model_auto")
    lines = [
        translator.t("settings_title"),
        "",
        translator.t("settings_language_current", language=prefs.language.native_name),
        translator.t("settings_pov") + f": {translator.t(_pov_key(prefs.pov))}",
        translator.t("settings_tone") + f": {translator.t(f'tone_{prefs.tone.value}')}",
        translator.t("settings_difficulty")
        + f": {translator.t(f'difficulty_{prefs.difficulty.value}')}",
        translator.t("settings_length")
        + f": {translator.t(f'length_{prefs.section_length.value}')}",
        translator.t("settings_model") + f": {model}",
        translator.t("settings_streaming")
        + f": {translator.t(f'stream_mode_{prefs.stream_mode.value}')}",
        translator.t("settings_export_format")
        + f": {translator.t(f'export_format_{prefs.export_format.value}')}",
        translator.t("settings_digest")
        + f": {translator.t('digest_opt_in' if user.digest_opt_in else 'digest_off')}",
        "",
        translator.t("settings_language_note"),
    ]
    return "\n".join(lines)


def _pov_key(pov: POV) -> str:
    return "pov_first" if pov is POV.FIRST else "pov_third"


def settings_keyboard(translator: Translator) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(text=translator.t(key), callback_data=encode("set", part))
        for key, part in _SETTINGS_SECTIONS
    ]
    rows = [buttons[index : index + 2] for index in range(0, len(buttons), 2)]
    rows.append(
        [
            InlineKeyboardButton(
                text=translator.t("cmd_language"), callback_data=encode("set", "lang")
            ),
            InlineKeyboardButton(
                text=translator.t("settings_back"), callback_data=encode("menu", "home")
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _choice_keyboard(
    translator: Translator,
    action: str,
    part: str,
    label_keys: tuple[tuple[str, str], ...] | tuple[tuple[str, str, str], ...],
    *,
    current: str | None = None,
) -> InlineKeyboardMarkup:
    buttons: list[InlineKeyboardButton] = []
    for item in label_keys:
        value, key = item[0], item[1]
        suffix = f" ({item[2]})" if len(item) > 2 else ""
        marker = " •" if current == value else ""
        buttons.append(
            InlineKeyboardButton(
                text=f"{translator.t(key)}{suffix}{marker}",
                callback_data=encode(action, part, value),
            )
        )
    rows = [buttons[index : index + 2] for index in range(0, len(buttons), 2)]
    rows.append(
        [
            InlineKeyboardButton(
                text=translator.t("settings_back"), callback_data=encode("set", "home")
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _save(repository: Repository, user: User, preferences: UserPreferences) -> None:
    await repository.save_preferences(user.user_id, preferences)


async def _replace_and_render(
    callback: CallbackQuery,
    translator: Translator,
    repository: Repository,
    user: User,
    preferences: UserPreferences,
) -> None:
    await _save(repository, user, preferences)
    await render_main(callback, translator, replace(user, preferences=preferences))


async def render_main(callback: CallbackQuery, translator: Translator, user: User) -> None:
    target = _message_of(callback)
    if target is None:
        return
    await target.answer(
        render_settings(translator, user), reply_markup=settings_keyboard(translator)
    )


def _callback_value(callback: CallbackQuery) -> str:
    parsed = decode(callback.data or "")
    return parsed.parts[-1] if parsed is not None and parsed.parts else ""


async def _stale(callback: CallbackQuery, translator: Translator) -> None:
    await callback.answer(translator.t("ns_stale"))


def _message_of(callback: CallbackQuery) -> Message | None:
    return callback.message if isinstance(callback.message, Message) else None


@router.message(Command("settings"))
async def cmd_settings(
    message: Message, translator: Translator, user: User, state: FSMContext
) -> None:
    await state.clear()
    await message.answer(
        render_settings(translator, user), reply_markup=settings_keyboard(translator)
    )


@router.callback_query(F.data == encode("menu", "settings"))
async def on_menu_settings(callback: CallbackQuery, translator: Translator, user: User) -> None:
    await callback.answer()
    await render_main(callback, translator, user)


@router.callback_query(F.data == encode("set", "home"))
async def on_settings_home(callback: CallbackQuery, translator: Translator, user: User) -> None:
    await callback.answer()
    await render_main(callback, translator, user)


@router.callback_query(F.data == encode("set", "digest"))
async def on_digest_menu(callback: CallbackQuery, translator: Translator, user: User) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    await target.answer(
        translator.t("settings_digest"),
        reply_markup=_choice_keyboard(
            translator,
            "set",
            "digest",
            _DIGEST_LABELS,
            current="on" if user.digest_opt_in else "off",
        ),
    )


@router.callback_query(F.data.startswith("1.set.digest."))
async def on_digest_set(
    callback: CallbackQuery, translator: Translator, repository: Repository, user: User
) -> None:
    parsed = decode(callback.data or "")
    if (
        parsed is None
        or parsed.action != "set"
        or len(parsed.parts) != 2
        or parsed.parts[0] != "digest"
        or parsed.parts[1] not in {"on", "off"}
    ):
        await _stale(callback, translator)
        return
    enabled = parsed.parts[1] == "on"
    if not await repository.set_digest_opt_in(user.user_id, enabled):
        await _stale(callback, translator)
        return
    await callback.answer()
    updated = replace(user, digest_opt_in=enabled)
    await render_main(callback, translator, updated)


@router.callback_query(F.data.startswith("1.digest."))
async def on_digest_opt_out(
    callback: CallbackQuery, translator: Translator, user: User, repository: Repository
) -> None:
    parsed = decode(callback.data or "")
    if parsed is None or parsed.action != "digest" or parsed.parts != ("opt_out",):
        await _stale(callback, translator)
        return
    if not await repository.set_digest_opt_in(user.user_id, False):
        await _stale(callback, translator)
        return
    await callback.answer(translator.t("digest_opt_out_done"))
    await render_main(callback, translator, replace(user, digest_opt_in=False))


@router.callback_query(F.data == encode("set", "language"))
@router.callback_query(F.data == encode("set", "lang"))
async def on_language_section(callback: CallbackQuery, translator: Translator) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    await target.answer(translator.t("choose_language"), reply_markup=language_keyboard())


@router.callback_query(F.data == encode("set", "pov"))
async def on_pov_menu(callback: CallbackQuery, translator: Translator, user: User) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    await target.answer(
        translator.t("settings_pov"),
        reply_markup=_choice_keyboard(
            translator, "set", "pov", _POV_LABELS, current=user.preferences.pov.value
        ),
    )


@router.callback_query(F.data.startswith("1.set.pov."))
async def on_pov_set(
    callback: CallbackQuery, translator: Translator, user: User, repository: Repository
) -> None:
    await callback.answer()
    value = _callback_value(callback)
    if value not in {pov.value for pov in POV}:
        await _stale(callback, translator)
        return
    await _replace_and_render(
        callback, translator, repository, user, replace(user.preferences, pov=POV(value))
    )


@router.callback_query(F.data == encode("set", "tone"))
async def on_tone_menu(callback: CallbackQuery, translator: Translator, user: User) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    await target.answer(
        translator.t("settings_tone"),
        reply_markup=_choice_keyboard(
            translator, "set", "tone", _TONE_LABELS, current=user.preferences.tone.value
        ),
    )


@router.callback_query(F.data.startswith("1.set.tone."))
async def on_tone_set(
    callback: CallbackQuery, translator: Translator, user: User, repository: Repository
) -> None:
    await callback.answer()
    value = _callback_value(callback)
    if value not in {t.value for t in Tone}:
        await _stale(callback, translator)
        return
    await _replace_and_render(
        callback, translator, repository, user, replace(user.preferences, tone=Tone(value))
    )


@router.callback_query(F.data == encode("set", "difficulty"))
async def on_difficulty_menu(callback: CallbackQuery, translator: Translator, user: User) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    await target.answer(
        translator.t("settings_difficulty"),
        reply_markup=_choice_keyboard(
            translator,
            "set",
            "difficulty",
            _DIFFICULTY_LABELS,
            current=user.preferences.difficulty.value,
        ),
    )


@router.callback_query(F.data.startswith("1.set.difficulty."))
async def on_difficulty_set(
    callback: CallbackQuery, translator: Translator, user: User, repository: Repository
) -> None:
    await callback.answer()
    value = _callback_value(callback)
    if value not in {d.value for d in Difficulty}:
        await _stale(callback, translator)
        return
    await _replace_and_render(
        callback,
        translator,
        repository,
        user,
        replace(user.preferences, difficulty=Difficulty(value)),
    )


@router.callback_query(F.data == encode("set", "length"))
async def on_length_menu(callback: CallbackQuery, translator: Translator, user: User) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    await target.answer(
        translator.t("settings_length"),
        reply_markup=_choice_keyboard(
            translator,
            "set",
            "length",
            _LENGTH_LABELS,
            current=user.preferences.section_length.value,
        ),
    )


@router.callback_query(F.data.startswith("1.set.length."))
async def on_length_set(
    callback: CallbackQuery, translator: Translator, user: User, repository: Repository
) -> None:
    await callback.answer()
    value = _callback_value(callback)
    if value not in {x.value for x in SectionLength}:
        await _stale(callback, translator)
        return
    await _replace_and_render(
        callback,
        translator,
        repository,
        user,
        replace(user.preferences, section_length=SectionLength(value)),
    )


@router.callback_query(F.data == encode("set", "streaming"))
async def on_streaming(callback: CallbackQuery, translator: Translator, user: User) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    await target.answer(
        translator.t("settings_streaming"),
        reply_markup=_choice_keyboard(
            translator,
            "set",
            "streaming",
            _STREAM_MODE_LABELS,
            current=user.preferences.stream_mode.value,
        ),
    )


@router.callback_query(F.data.startswith("1.set.streaming."))
async def on_stream_mode_set(
    callback: CallbackQuery, translator: Translator, user: User, repository: Repository
) -> None:
    await callback.answer()
    value = _callback_value(callback)
    if value not in {mode.value for mode in StreamMode}:
        await _stale(callback, translator)
        return
    await _replace_and_render(
        callback,
        translator,
        repository,
        user,
        replace(user.preferences, stream_mode=StreamMode(value)),
    )


@router.callback_query(F.data == encode("set", "export"))
async def on_export_menu(callback: CallbackQuery, translator: Translator, user: User) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    await target.answer(
        translator.t("settings_export_format"),
        reply_markup=_choice_keyboard(
            translator,
            "set",
            "export",
            _EXPORT_LABELS,
            current=user.preferences.export_format.value,
        ),
    )


@router.callback_query(F.data.startswith("1.set.export."))
async def on_export_set(
    callback: CallbackQuery, translator: Translator, user: User, repository: Repository
) -> None:
    await callback.answer()
    value = _callback_value(callback)
    if value not in {x.value for x in ExportFormat}:
        await _stale(callback, translator)
        return
    await _replace_and_render(
        callback,
        translator,
        repository,
        user,
        replace(user.preferences, export_format=ExportFormat(value)),
    )


def _health_reason(translator: Translator, state: ModelHealth) -> str:
    match state.status:
        case HealthStatus.UNAUTHORIZED:
            return translator.t("model_disabled")
        case HealthStatus.COOLDOWN:
            retry = state.retry_at.strftime("%H:%M") if state.retry_at else ""
            return translator.t("model_cooldown") + (f" ({retry})" if retry else "")
        case HealthStatus.UNREACHABLE:
            return translator.t("model_unreachable")
        case HealthStatus.UNKNOWN:
            return translator.t("model_unknown")
        case HealthStatus.HEALTHY:
            return translator.t("model_healthy")


@router.callback_query(F.data == encode("set", "model"))
async def on_model_menu(
    callback: CallbackQuery,
    translator: Translator,
    user: User,
    model_registry: ModelRegistry,
    health_registry: HealthRegistry,
    llm_client: LlmClient,
) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return

    await health_registry.refresh(llm_client, model_registry.models)

    preferred = user.preferences.preferred
    current_label = (
        f"{preferred.provider}:{preferred.model}" if preferred else translator.t("model_auto")
    )

    lines = [
        translator.t("settings_model"),
        f"{translator.t('settings_model')}: {current_label}",
        "",
    ]
    for item in model_registry.models:
        status = _health_reason(translator, health_registry.state(item.ref))
        tag = (
            translator.t("model_healthy")
            if health_registry.is_usable(item.ref)
            else translator.t("model_unavailable")
        )
        lines.append(f"• {item.ref} — {tag}: {status}")

    buttons = [
        InlineKeyboardButton(
            text=translator.t("model_auto"), callback_data=encode("set", "model", "auto")
        )
    ]
    for index, item in enumerate(model_registry.models):
        if not health_registry.is_usable(item.ref):
            continue
        buttons.append(
            InlineKeyboardButton(
                text=str(item.ref), callback_data=encode("set", "model", str(index))
            )
        )
    rows = [[button] for button in buttons]
    rows.append(
        [
            InlineKeyboardButton(
                text=translator.t("settings_back"), callback_data=encode("set", "home")
            )
        ]
    )
    await target.answer("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith("1.set.model."))
async def on_model_set(
    callback: CallbackQuery,
    translator: Translator,
    user: User,
    repository: Repository,
    model_registry: ModelRegistry,
) -> None:
    await callback.answer()
    value = _callback_value(callback)
    if value == "auto":
        await _replace_and_render(
            callback,
            translator,
            repository,
            user,
            replace(user.preferences, preferred_provider=None, preferred_model=None),
        )
        return
    try:
        index = int(value)
    except ValueError:
        await _stale(callback, translator)
        return
    if not 0 <= index < len(model_registry.models):
        await _stale(callback, translator)
        return
    chosen = model_registry.models[index]
    await _replace_and_render(
        callback,
        translator,
        repository,
        user,
        replace(
            user.preferences,
            preferred_provider=chosen.ref.provider,
            preferred_model=chosen.ref.model,
        ),
    )


@router.callback_query(F.data == encode("set", "privacy"))
async def on_privacy(callback: CallbackQuery, translator: Translator) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translator.t("settings_data_export"),
                    callback_data=encode("set", "data_export"),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translator.t("settings_delete_all"), callback_data=encode("set", "delete")
                )
            ],
            [
                InlineKeyboardButton(
                    text=translator.t("settings_back"), callback_data=encode("set", "home")
                )
            ],
        ]
    )
    await target.answer(translator.t("about_text"), reply_markup=kb)


@router.callback_query(F.data == encode("set", "data_export"))
async def on_data_export(
    callback: CallbackQuery, translator: Translator, user: User, repository: Repository, bot: Bot
) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    backup = await _user_backup(user.user_id, repository)
    document = BufferedInputFile(
        json.dumps(backup, ensure_ascii=False, indent=2).encode("utf-8"),
        filename=f"destinies-backup-{user.user_id}.json",
    )
    await bot.send_document(chat_id=target.chat.id, document=document)
    await target.answer(translator.t("data_export_sent"))


@router.callback_query(F.data == encode("set", "delete"))
async def on_delete_all_menu(callback: CallbackQuery, translator: Translator) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translator.t("delete_all_confirm_button"),
                    callback_data=encode("set", "delete_confirm"),
                )
            ],
            [
                InlineKeyboardButton(
                    text=translator.t("ns_btn_cancel"), callback_data=encode("set", "home")
                )
            ],
        ]
    )
    await target.answer(translator.t("delete_all_confirm"), reply_markup=kb)


@router.callback_query(F.data == encode("set", "delete_confirm"))
async def on_delete_all_confirm(
    callback: CallbackQuery, translator: Translator, user: User, repository: Repository
) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    await repository.delete_user(user.user_id)
    await target.answer(translator.t("delete_all_done"))


async def _user_backup(user_id: int, repository: Repository) -> dict[str, object]:
    user = await repository.get_user(user_id)
    stories = await repository.list_all_stories(user_id)
    story_rows: list[dict[str, object]] = []
    for story in stories:
        turns = await repository.all_turns(story.id)
        story_rows.append(
            {
                "id": story.id,
                "title": story.title,
                "genre": story.genre,
                "seed": story.seed,
                "protagonist": story.protagonist,
                "language": story.language.value,
                "pov": story.pov.value,
                "tone": story.tone.value,
                "difficulty": story.difficulty.value,
                "section_length": story.section_length.value,
                "status": story.status.value,
                "synopsis": story.synopsis,
                "codex": json.loads(story.codex_json) if story.codex_json else {},
                "cover_seed": story.cover_seed,
                "fate_dice": story.fate_dice,
                "state_json": json.loads(story.state_json) if story.state_json else {},
                "survival": story.survival,
                "inventory": story.inventory,
                "abilities": story.abilities,
                "map": story.map,
                "map_uses": story.map_uses,
                "map_last_turn": story.map_last_turn,
                "parent_story_id": story.parent_story_id,
                "forked_at_seq": story.forked_at_seq,
                "turn_count": story.turn_count,
                "word_count": story.word_count,
                "created_at": to_iso(story.created_at),
                "updated_at": to_iso(story.updated_at),
                "ended_at": to_iso(story.ended_at) if story.ended_at else None,
                "turns": [
                    {
                        "seq": turn.seq,
                        "kind": turn.kind.value,
                        "text": turn.text,
                        "meta": json.loads(turn.meta_json) if turn.meta_json else None,
                        "created_at": to_iso(turn.created_at),
                    }
                    for turn in turns
                ],
            }
        )
    achievements = await repository.list_achievements(user_id)
    daily_attempts = await repository.list_daily_attempts(user_id)
    preferences: dict[str, object] = {}
    if user is not None:
        prefs = user.preferences
        preferences = {
            "language": prefs.language.value,
            "pov": prefs.pov.value,
            "tone": prefs.tone.value,
            "difficulty": prefs.difficulty.value,
            "section_length": prefs.section_length.value,
            "survival": prefs.survival,
            "inventory": prefs.inventory,
            "abilities": prefs.abilities,
            "map": prefs.map,
            "preferred_provider": prefs.preferred_provider,
            "preferred_model": prefs.preferred_model,
            "stream_mode": prefs.stream_mode.value,
            "export_format": prefs.export_format.value,
        }
    return {
        "user_id": user_id,
        "digest_opt_in": user.digest_opt_in if user is not None else False,
        "digest_last_sent_at": (
            to_iso(user.digest_last_sent_at)
            if user is not None and user.digest_last_sent_at is not None
            else None
        ),
        "preferences": preferences,
        "stories": story_rows,
        "achievements": [
            {"key": a.key, "unlocked_at": to_iso(a.unlocked_at)} for a in achievements
        ],
        "daily_attempts": [
            {
                "day": attempt.day,
                "story_id": attempt.story_id,
                "created_at": to_iso(attempt.created_at),
            }
            for attempt in daily_attempts
        ],
    }
