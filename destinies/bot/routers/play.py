"""Play loop: free-form actions, streaming sections, recap/undo/suggest, stop."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable

from aiogram import Bot, F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from destinies.bot.callbacks import encode
from destinies.bot.i18n import Translator
from destinies.bot.routers.endings import ending_keyboard, render_ending
from destinies.bot.streaming import AiogramTransport, StreamingMessage
from destinies.db.repository import Repository
from destinies.llm.errors import DAILY_BUDGET_EXCEEDED_MESSAGE, REFUSAL_MESSAGE
from destinies.llm.parser import MetaStatus
from destinies.llm.types import StreamEvent, TextDelta
from destinies.story.achievements import achievement_for, evaluate_achievements, list_with_status
from destinies.story.engine import (
    EventSink,
    OpeningUndoError,
    StoryEngine,
    TurnResult,
    UndoUnavailableError,
)
from destinies.story.models import ProviderModel, Story, StorySetup, User
from destinies.story.text import MAX_ACTION_LENGTH, has_control_characters

logger = logging.getLogger(__name__)

router = Router(name="play")

_stream_min_chars = 48
_stream_interval = 1.2

_cooldown_seconds = 2.0
_last_action_at: dict[int, float] = {}
_active: dict[int, asyncio.Task[object]] = {}


def configure(
    *,
    cooldown_seconds: float | None = None,
    min_chars: int | None = None,
    interval: float | None = None,
) -> None:
    global _cooldown_seconds, _stream_min_chars, _stream_interval
    if cooldown_seconds is not None:
        _cooldown_seconds = cooldown_seconds
    if min_chars is not None:
        _stream_min_chars = min_chars
    if interval is not None:
        _stream_interval = interval


def turn_keyboard(translator: Translator, *, suggestions: bool = True) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=translator.t("btn_recap"), callback_data=encode("turn", "recap")
            ),
            InlineKeyboardButton(
                text=translator.t("btn_undo"), callback_data=encode("turn", "undo")
            ),
        ]
    ]
    if suggestions:
        rows.append(
            [
                InlineKeyboardButton(
                    text=translator.t("btn_suggest"), callback_data=encode("turn", "suggest")
                ),
                InlineKeyboardButton(
                    text=translator.t("btn_surprise"), callback_data=encode("turn", "surprise")
                ),
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=translator.t("btn_codex"), callback_data=encode("turn", "codex")
            ),
            InlineKeyboardButton(
                text=translator.t("btn_end_story"), callback_data=encode("turn", "end")
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def end_confirm_keyboard(translator: Translator) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=translator.t("btn_confirm_end"),
                    callback_data=encode("turn", "end_confirm"),
                ),
                InlineKeyboardButton(
                    text=translator.t("ns_btn_cancel"), callback_data=encode("cancel")
                ),
            ]
        ]
    )


async def run_opening(
    *,
    message: Message,
    setup: StorySetup,
    engine: StoryEngine,
    translator: Translator,
    lock: asyncio.Lock,
    bot: Bot,
    preferred: ProviderModel | None = None,
    streaming: bool = True,
) -> TurnResult | None:
    async def run(sink: EventSink) -> TurnResult:
        return await engine.start_story(setup, on_event=sink, preferred=preferred)

    return await _deliver(
        message,
        run,
        translator=translator,
        lock=lock,
        bot=bot,
        user_id=setup.user_id,
        streaming_enabled=streaming,
    )


async def run_action(
    *,
    message: Message,
    story_engine: StoryEngine,
    translator: Translator,
    lock: asyncio.Lock,
    bot: Bot,
    user_id: int,
    action: str,
    preferred: ProviderModel | None = None,
    story_repository: Repository,
    streaming: bool = True,
) -> TurnResult | None:
    story = await story_repository.get_active_story(user_id)
    if story is None:
        await message.answer(translator.t("no_active_story"))
        return None
    if story.status.is_finished:
        await message.answer(translator.t("story_finished"))
        return None

    async def run(sink: EventSink) -> TurnResult:
        return await story_engine.take_action(story, action, on_event=sink, preferred=preferred)

    return await _deliver(
        message,
        run,
        translator=translator,
        lock=lock,
        bot=bot,
        user_id=user_id,
        streaming_enabled=streaming,
    )


async def _deliver(
    message: Message,
    run: Callable[[EventSink], Awaitable[TurnResult]],
    *,
    translator: Translator,
    lock: asyncio.Lock,
    bot: Bot,
    user_id: int,
    streaming_enabled: bool = True,
) -> TurnResult | None:
    if lock.locked():
        await message.answer(translator.t("still_writing"))
        return None

    async with lock:
        streaming = StreamingMessage(
            chat_id=message.chat.id,
            transport=AiogramTransport(bot),
            min_chars=_stream_min_chars,
            interval=_stream_interval,
            enabled=streaming_enabled,
        )

        async def sink(event: StreamEvent) -> None:
            if isinstance(event, TextDelta):
                await streaming.feed(event.text)

        result: TurnResult | None = None
        footer: str | None = None
        current = asyncio.current_task()
        if current is not None:
            _active[user_id] = current
        try:
            await streaming.start()
            result = await run(sink)
            if result.error is not None:
                if result.error == DAILY_BUDGET_EXCEEDED_MESSAGE:
                    footer = translator.t("daily_budget_exhausted")
                elif result.error == REFUSAL_MESSAGE:
                    footer = translator.t("refusal_footer")
                else:
                    footer = translator.t("error_footer")
            elif result.meta.status is MetaStatus.INVALID:
                reason = result.meta.reason
                footer = (
                    translator.t("invalid_action")
                    if reason in {None, "", "invalid_action"}
                    else reason
                )
            else:
                footer_parts: list[str] = []
                if result.answering_model is not None:
                    footer_parts.append(
                        translator.t("answering_model", model=str(result.answering_model))
                    )
                if result.fallback_from is not None:
                    footer_parts.append(
                        translator.t("fallback_from", model=str(result.fallback_from))
                    )
                footer = " ".join(footer_parts) or None
        except asyncio.CancelledError:
            footer = translator.t("error_footer")
            raise
        except Exception:
            logger.exception(
                "generation failed", extra={"event": "generation_error", "user_id": user_id}
            )
            footer = translator.t("error_footer")
            raise
        finally:
            _active.pop(user_id, None)
            await _finalize_quiet(streaming, footer)

        if result.error is not None:
            await message.answer(
                translator.t("what_do_you_do"), reply_markup=turn_keyboard(translator)
            )
            return result

        if result.meta.status is MetaStatus.INVALID:
            await message.answer(
                translator.t("what_do_you_do"), reply_markup=turn_keyboard(translator)
            )
            return result

        if result.finished:
            await message.answer(
                render_ending(translator, result.story, result.meta.reason),
                reply_markup=ending_keyboard(translator, result.story.id),
            )
        else:
            await message.answer(
                translator.t("what_do_you_do"), reply_markup=turn_keyboard(translator)
            )
        return result


async def _finalize_quiet(streaming: StreamingMessage, footer: str | None) -> None:
    """Finalize in `finally`; never let a rendering error mask the original outcome."""
    try:
        await asyncio.shield(streaming.finalize(footer=footer))
    except asyncio.CancelledError:
        return  # shield keeps the inner render running; re-raise original cancellation
    except Exception:
        logger.exception("failed to finalize streaming", extra={"event": "finalize_error"})


@router.message(StateFilter(None), F.text, ~F.text.startswith("/"))
async def on_action(
    message: Message,
    translator: Translator,
    user: User,
    repository: Repository,
    lock: asyncio.Lock,
    engine: StoryEngine,
    bot: Bot,
) -> None:
    raw = message.text or ""
    if not raw.strip():
        return
    if len(raw) > MAX_ACTION_LENGTH:
        await message.answer(translator.t("action_too_long", limit=MAX_ACTION_LENGTH))
        return
    if has_control_characters(raw):
        await message.answer(translator.t("action_invalid"))
        return

    user_id = user.user_id
    if lock.locked():
        await message.answer(translator.t("still_writing"))
        return
    now = time.monotonic()
    last = _last_action_at.get(user_id, 0.0)
    if _cooldown_seconds and now - last < _cooldown_seconds:
        await message.answer(translator.t("still_writing"))
        return
    _last_action_at[user_id] = now

    result = await run_action(
        message=message,
        story_engine=engine,
        translator=translator,
        lock=lock,
        bot=bot,
        user_id=user_id,
        action=raw.strip(),
        preferred=user.preferences.preferred,
        story_repository=repository,
        streaming=user.preferences.streaming,
    )
    if result is not None and result.persisted:
        await notify_story_achievements(message, translator, repository, user_id, result.story)


@router.callback_query(F.data == encode("turn", "recap"))
async def on_recap(
    callback: CallbackQuery,
    translator: Translator,
    user: User,
    repository: Repository,
    engine: StoryEngine,
) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    story = await repository.get_active_story(user.user_id)
    if story is None:
        await target.answer(translator.t("no_active_story"))
        return
    synopsis, beats = await engine.recap(story)
    if not synopsis and not beats:
        await target.answer(translator.t("recap_empty"))
        return
    lines = [translator.t("recap_title")]
    if synopsis:
        lines.append(translator.t("recap_synopsis", synopsis=synopsis))
    lines.extend(beats)
    await target.answer("\n\n".join(lines))


@router.callback_query(F.data == encode("turn", "undo"))
async def on_undo(
    callback: CallbackQuery,
    translator: Translator,
    user: User,
    repository: Repository,
    engine: StoryEngine,
    lock: asyncio.Lock,
) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    if lock.locked():
        await target.answer(translator.t("still_writing"))
        return
    story = await repository.get_active_story(user.user_id)
    if story is None:
        await target.answer(translator.t("no_active_story"))
        return
    try:
        await engine.undo(story)
    except OpeningUndoError:
        await target.answer(translator.t("undo_opening"))
        return
    except UndoUnavailableError:
        await target.answer(translator.t("undo_unavailable"))
        return
    await target.answer(translator.t("undo_done"))


_suggestions: dict[int, tuple[str, ...]] = {}


@router.callback_query(F.data == encode("turn", "suggest"))
async def on_suggest(
    callback: CallbackQuery,
    translator: Translator,
    user: User,
    repository: Repository,
    engine: StoryEngine,
    lock: asyncio.Lock,
) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    if lock.locked():
        await target.answer(translator.t("still_writing"))
        return
    story = await repository.get_active_story(user.user_id)
    if story is None:
        await target.answer(translator.t("no_active_story"))
        return
    try:
        suggestions = await engine.suggest(story, preferred=user.preferences.preferred)
    except Exception:
        logger.exception(
            "suggest failed", extra={"event": "suggest_error", "user_id": user.user_id}
        )
        await target.answer(translator.t("error_generic"))
        return
    if not suggestions:
        await target.answer(translator.t("error_generic"))
        return
    _suggestions[user.user_id] = suggestions
    buttons = [
        InlineKeyboardButton(text=suggestion[:60], callback_data=encode("suggest_pick", str(index)))
        for index, suggestion in enumerate(suggestions)
    ]
    await target.answer(
        translator.t("what_do_you_do"),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[button] for button in buttons]),
    )


@router.callback_query(F.data.startswith("1.suggest_pick."))
async def on_suggest_pick(
    callback: CallbackQuery,
    translator: Translator,
    user: User,
    repository: Repository,
    lock: asyncio.Lock,
    engine: StoryEngine,
    bot: Bot,
) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    raw = callback.data or ""
    value = raw.rsplit(".", 1)[1]
    try:
        index = int(value)
    except ValueError:
        await target.answer(translator.t("ns_stale"))
        return
    suggestions = _suggestions.get(user.user_id, ())
    if not 0 <= index < len(suggestions):
        await target.answer(translator.t("ns_stale"))
        return
    action = suggestions[index]
    _suggestions.pop(user.user_id, None)
    result = await run_action(
        message=target,
        story_engine=engine,
        translator=translator,
        lock=lock,
        bot=bot,
        user_id=user.user_id,
        action=action,
        preferred=user.preferences.preferred,
        story_repository=repository,
        streaming=user.preferences.streaming,
    )
    if result is not None and result.persisted:
        await notify_story_achievements(target, translator, repository, user.user_id, result.story)


@router.callback_query(F.data == encode("turn", "surprise"))
async def on_surprise(
    callback: CallbackQuery,
    translator: Translator,
    user: User,
    repository: Repository,
    lock: asyncio.Lock,
    engine: StoryEngine,
    bot: Bot,
) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    if lock.locked():
        await target.answer(translator.t("still_writing"))
        return
    story = await repository.get_active_story(user.user_id)
    if story is None:
        await target.answer(translator.t("no_active_story"))
        return
    try:
        suggestions = await engine.suggest(story, preferred=user.preferences.preferred)
    except Exception:
        logger.exception(
            "surprise failed", extra={"event": "suggest_error", "user_id": user.user_id}
        )
        await target.answer(translator.t("error_generic"))
        return
    if not suggestions:
        await target.answer(translator.t("error_generic"))
        return
    result = await run_action(
        message=target,
        story_engine=engine,
        translator=translator,
        lock=lock,
        bot=bot,
        user_id=user.user_id,
        action=suggestions[0],
        preferred=user.preferences.preferred,
        story_repository=repository,
        streaming=user.preferences.streaming,
    )
    if result is not None and result.persisted:
        await notify_story_achievements(target, translator, repository, user.user_id, result.story)


@router.message(Command("stop"))
async def cmd_stop(message: Message, translator: Translator, state: FSMContext) -> None:
    await state.clear()
    await message.answer(translator.t("end_confirm"), reply_markup=end_confirm_keyboard(translator))


@router.callback_query(F.data == encode("turn", "end"))
async def on_end(callback: CallbackQuery, translator: Translator) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    await target.answer(translator.t("end_confirm"), reply_markup=end_confirm_keyboard(translator))


@router.callback_query(F.data == encode("turn", "end_confirm"))
async def on_end_confirm(
    callback: CallbackQuery,
    translator: Translator,
    user: User,
    repository: Repository,
    engine: StoryEngine,
) -> None:
    await callback.answer()
    target = _message_of(callback)

    task = _active.get(user.user_id)
    if task is not None and not task.done():
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    story = await repository.get_active_story(user.user_id)
    if story is None:
        if target is not None:
            await target.answer(translator.t("no_active_story"))
        return
    if story.status.is_finished:
        if target is not None:
            await target.answer(translator.t("story_finished"))
        return
    ended = await engine.end_story(story)
    if target is not None:
        await target.answer(
            render_ending(translator, ended),
            reply_markup=ending_keyboard(translator, ended.id),
        )
        await notify_story_achievements(target, translator, repository, user.user_id, ended)


@router.callback_query(F.data == encode("cancel"))
async def on_cancel_plain(callback: CallbackQuery, translator: Translator) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is not None:
        await target.answer(translator.t("ns_cancelled"))


async def cancel_active() -> None:
    """Cancel in-flight generations; used on shutdown."""
    tasks = [task for task in _active.values() if not task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def _message_of(callback: CallbackQuery) -> Message | None:
    return callback.message if isinstance(callback.message, Message) else None


@router.callback_query(F.data == encode("turn", "codex"))
async def on_codex(
    callback: CallbackQuery, translator: Translator, user: User, repository: Repository
) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    story = await repository.get_active_story(user.user_id)
    if story is None:
        await target.answer(translator.t("no_active_story"))
        return
    from destinies.story.codex import render_codex

    labels = {
        "title": translator.t("codex_title"),
        "protagonist": translator.t("codex_protagonist"),
        "characters": translator.t("codex_characters"),
        "places": translator.t("codex_places"),
        "items": translator.t("codex_items"),
        "promises": translator.t("codex_promises"),
        "facts": translator.t("codex_facts"),
        "empty": translator.t("codex_empty"),
    }
    await target.answer(render_codex(labels, story))


async def notify_story_achievements(
    message: Message,
    translator: Translator,
    repository: Repository,
    user_id: int,
    story: Story,
) -> None:
    """Evaluate unlock conditions for a persisted story and announce new unlocks."""
    newly = await evaluate_achievements(repository, user_id, story, persisted=True)
    for key in newly:
        achievement = achievement_for(key)
        name = translator.t(achievement.title_key) if achievement else key
        await message.answer(translator.t("achievement_unlocked", name=name))


@router.message(Command("achievements"))
async def cmd_achievements(
    message: Message,
    translator: Translator,
    user: User,
    repository: Repository,
    state: FSMContext,
) -> None:
    await state.clear()
    entries = await list_with_status(repository, user.user_id)
    lines = [translator.t("achievements_title")]
    for achievement, unlocked in entries:
        status = (
            translator.t("achievements_unlocked")
            if unlocked
            else translator.t("achievements_locked")
        )
        title = translator.t(achievement.title_key)
        description = translator.t(achievement.description_key)
        lines.append(f"{title}: {description} ({status})")
    await message.answer("\n".join(lines))
