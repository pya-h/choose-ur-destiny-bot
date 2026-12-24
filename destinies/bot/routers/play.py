"""Play loop: free-form actions, streaming sections, recap/undo/suggest, stop."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    MessageGenerationStopped,
)

from destinies.bot.callbacks import decode, encode
from destinies.bot.i18n import Translator
from destinies.bot.reply_keyboards import enter_mode
from destinies.bot.routers.endings import send_ending_card
from destinies.bot.session import DEFAULT_PLAY_CONFIG, ChatMode, PlayConfig, PlaySession
from destinies.bot.streaming import AiogramTransport, StreamConfig, StreamingMessage, StreamRuntime
from destinies.db.repository import Repository, StoryConflictError
from destinies.llm.errors import DAILY_BUDGET_EXCEEDED_MESSAGE, REFUSAL_MESSAGE, LlmError
from destinies.llm.parser import MetaStatus
from destinies.llm.types import StreamEvent, StreamStatus, StreamStatusKind, TextDelta
from destinies.story.achievements import achievement_for, evaluate_achievements, list_with_status
from destinies.story.codex import render_codex
from destinies.story.engine import (
    EventSink,
    OpeningUndoError,
    RetryUnavailableError,
    StoryEngine,
    TurnResult,
    UndoUnavailableError,
)
from destinies.story.models import Difficulty, ProviderModel, Story, StorySetup, StreamMode, User
from destinies.story.seeds import seed_link_for_story
from destinies.story.state import compact_state_line, has_state, state_from_json, state_to_json
from destinies.story.text import MAX_ACTION_LENGTH, has_control_characters
from destinies.timeutil import utc_now
from destinies.timing import Stopwatch

logger = logging.getLogger(__name__)

router = Router(name="play")

type TurnRunner = Callable[[EventSink], Awaitable[TurnResult]]
type TurnPrepare = Callable[[], Awaitable[TurnRunner | str]]
type StoryValidator = Callable[[Story | None], str | None]

_SUGGESTION_LABEL_LENGTH = 60
_MAP_LIMITS: dict[Difficulty, tuple[int, int]] = {
    Difficulty.GENTLE: (5, 1),
    Difficulty.BALANCED: (3, 2),
    Difficulty.BRUTAL: (2, 3),
}


def turn_keyboard(
    translator: Translator,
    *,
    suggestions: bool = True,
    show_map: bool = False,
    show_details: bool = False,
) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=translator.t("btn_recap"), callback_data=encode("turn", "recap")
            ),
            InlineKeyboardButton(
                text=translator.t("btn_undo"), callback_data=encode("turn", "undo")
            ),
            InlineKeyboardButton(
                text=f"🔄 {translator.t('btn_retry')}",
                callback_data=encode("turn", "retry"),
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
    map_row: list[InlineKeyboardButton] = []
    if show_map:
        map_row.append(
            InlineKeyboardButton(text=translator.t("feat_map"), callback_data=encode("turn", "map"))
        )
    if map_row:
        rows.append(map_row)
    details_row: list[InlineKeyboardButton] = []
    if show_details:
        details_row.append(
            InlineKeyboardButton(
                text=translator.t("btn_details"), callback_data=encode("turn", "details")
            )
        )
    if details_row:
        rows.append(details_row)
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
    session: PlaySession,
    bot: Bot,
    config: PlayConfig = DEFAULT_PLAY_CONFIG,
    preferred: ProviderModel | None = None,
    stream_mode: StreamMode = StreamMode.LIVE,
    keep_setup_title: bool = False,
    bot_username: str = "",
    repository: Repository | None = None,
) -> TurnResult | None:
    async def run(sink: EventSink) -> TurnResult:
        return await engine.start_story(
            setup, on_event=sink, preferred=preferred, keep_setup_title=keep_setup_title
        )

    return await _deliver(
        message,
        run,
        translator=translator,
        session=session,
        bot=bot,
        user_id=setup.user_id,
        config=config,
        stream_mode=stream_mode,
        is_private=message.chat.type == ChatType.PRIVATE,
        bot_username=bot_username,
        repository=repository,
    )


def _action_runner(
    engine: StoryEngine,
    story: Story,
    action: str,
    preferred: ProviderModel | None,
) -> TurnRunner:
    async def run(sink: EventSink) -> TurnResult:
        return await engine.take_action(story, action, on_event=sink, preferred=preferred)

    return run


async def run_action(
    *,
    message: Message,
    story_engine: StoryEngine,
    translator: Translator,
    session: PlaySession,
    bot: Bot,
    user_id: int,
    action: str,
    story_repository: Repository,
    config: PlayConfig = DEFAULT_PLAY_CONFIG,
    preferred: ProviderModel | None = None,
    stream_mode: StreamMode = StreamMode.LIVE,
    bot_username: str = "",
    validate_story: StoryValidator | None = None,
    cooldown_seconds: float | None = None,
) -> TurnResult | None:
    async def prepare() -> TurnRunner | str:
        # validation and the story snapshot both happen after the session lock is held
        story = await story_repository.get_active_story(user_id)
        if validate_story is not None:
            rejected = validate_story(story)
            if rejected is not None:
                return rejected
        if story is None:
            return "no_active_story"
        if story.status.is_finished:
            return "story_finished"
        return _action_runner(story_engine, story, action, preferred)

    return await _deliver(
        message,
        prepare=prepare,
        translator=translator,
        session=session,
        bot=bot,
        user_id=user_id,
        config=config,
        stream_mode=stream_mode,
        is_private=message.chat.type == ChatType.PRIVATE,
        bot_username=bot_username,
        repository=story_repository,
        cooldown_seconds=cooldown_seconds,
    )


async def _deliver(
    message: Message,
    run: TurnRunner | None = None,
    *,
    prepare: TurnPrepare | None = None,
    translator: Translator,
    session: PlaySession,
    bot: Bot,
    user_id: int,
    config: PlayConfig = DEFAULT_PLAY_CONFIG,
    stream_mode: StreamMode = StreamMode.LIVE,
    is_private: bool = True,
    bot_username: str = "",
    repository: Repository | None = None,
    cooldown_seconds: float | None = None,
) -> TurnResult | None:
    if session.lock.locked():
        await message.answer(translator.t("still_writing"))
        return None
    if run is None and prepare is None:
        raise ValueError("either run or prepare is required")

    async with session.exclusive():
        if cooldown_seconds is not None:
            now = time.monotonic()
            if (
                cooldown_seconds
                and session.last_action_at
                and now - session.last_action_at < cooldown_seconds
            ):
                await message.answer(translator.t("slow_down"))
                return None
            session.last_action_at = now
        if prepare is not None:
            prepared = await prepare()
            if isinstance(prepared, str):
                await message.answer(translator.t(prepared))
                return None
            runner = prepared
        else:
            assert run is not None
            runner = run

        def update_active_draft_id(draft_id: int | None) -> None:
            session.active_draft_id = draft_id

        streaming = StreamingMessage(
            chat_id=message.chat.id,
            transport=AiogramTransport(bot),
            config=StreamConfig(
                mode=stream_mode,
                is_private=is_private,
                sentence_count=config.stream_sentences,
                min_interval=config.stream_min_interval_seconds,
                max_interval=config.stream_max_interval_seconds,
            ),
            runtime=StreamRuntime(
                draft_support=session.draft_support,
                preview_pacer=session.preview_pacer,
                on_draft_id_change=update_active_draft_id,
            ),
        )

        last_event = "none"

        async def sink(event: StreamEvent) -> None:
            nonlocal last_event
            last_event = type(event).__name__
            if isinstance(event, StreamStatus):
                status_text = _status_message(translator, event)
                if status_text:
                    await streaming.status(status_text)
                return
            if not isinstance(event, TextDelta):
                return
            try:
                await streaming.feed(event.text)
            except TelegramAPIError:
                # a failed preview edit must never cost the player a generated section
                logger.warning(
                    "stream preview failed",
                    extra={"event": "stream_preview_failed", "user_id": user_id},
                    exc_info=True,
                )

        result: TurnResult | None = None
        footer: str | None = None
        reply_markup: InlineKeyboardMarkup | None = None
        outcome = "ok"
        turn_watch = Stopwatch()
        try:
            await streaming.start()
            run_watch = Stopwatch()
            baseline_story = (
                await repository.get_active_story(user_id) if repository is not None else None
            )
            try:
                async with asyncio.timeout(config.turn_timeout_seconds):
                    result = await runner(sink)
            except TimeoutError:
                outcome = "timeout"
                logger.warning(
                    "turn timed out",
                    extra={
                        "event": "turn_timeout",
                        "user_id": user_id,
                        "elapsed_seconds": round(run_watch.elapsed_ms() / 1000, 3),
                        "last_event": last_event,
                    },
                )
                footer = translator.t("turn_timeout")
                if repository is not None:
                    current = await repository.get_active_story(user_id)
                    if (baseline_story is None) != (current is None) or (
                        baseline_story is not None
                        and current is not None
                        and current.updated_at != baseline_story.updated_at
                    ):
                        # the deadline can land after the engine committed the
                        # story but before the post-commit persistence finished
                        logger.warning(
                            "turn timed out after the story was committed",
                            extra={"event": "turn_timeout_after_commit", "user_id": user_id},
                        )
            if result is not None:
                if result.error is not None:
                    outcome = "error"
                if not result.finished:
                    hero_state = state_from_json(result.story.state_json)
                    show_details = (
                        has_state(hero_state)
                        or result.story.survival
                        or result.story.inventory
                        or result.story.abilities
                        or result.story.map
                    )
                    reply_markup = turn_keyboard(
                        translator, show_map=result.story.map, show_details=show_details
                    )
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
                elif result.fallback_from is not None and result.answering_model is not None:
                    # the model only matters to the player when it is not the one they expect
                    footer = " ".join(
                        (
                            translator.t("answering_model", model=str(result.answering_model)),
                            translator.t("fallback_from", model=str(result.fallback_from)),
                        )
                    )
                hero_state = state_from_json(result.story.state_json)
                if (
                    result.persisted
                    and result.error is None
                    and result.meta.status is not MetaStatus.INVALID
                    and result.state_changed
                    and has_state(hero_state)
                ):
                    state_line = compact_state_line(hero_state)
                    footer = f"{footer}\n{state_line}" if footer else state_line
                if (
                    result.persisted
                    and result.error is None
                    and result.meta.status is not MetaStatus.INVALID
                    and result.meta.fate is not None
                ):
                    fate_line = translator.t("fate_line", roll=result.meta.fate)
                    footer = f"{footer}\n{fate_line}" if footer else fate_line
        except asyncio.CancelledError:
            outcome = "cancelled"
            footer = translator.t("stopped_footer")
            raise
        except StoryConflictError:
            outcome = "error"
            logger.warning(
                "story changed before commit",
                extra={"event": "story_conflict", "user_id": user_id},
            )
            footer = translator.t("story_conflict")
        except Exception:
            outcome = "error"
            logger.exception(
                "generation failed", extra={"event": "generation_error", "user_id": user_id}
            )
            footer = translator.t("error_footer")
            raise
        finally:
            finalize_watch = Stopwatch()
            try:
                await _finalize_quiet(
                    streaming,
                    final_text=result.prose if result is not None else None,
                    footer=footer,
                    reply_markup=reply_markup,
                )
            finally:
                _log_turn_finished(
                    user_id=user_id,
                    outcome=outcome,
                    result=result,
                    duration_ms=turn_watch.elapsed_ms(),
                    finalize_ms=finalize_watch.elapsed_ms(),
                )

        if result is not None and result.finished:
            await send_ending_card(
                message,
                bot,
                translator,
                result.story,
                repository=repository,
                reason=result.meta.reason,
                seed_link=seed_link_for_story(bot_username, result.story),
            )
            await enter_mode(message, translator, session, ChatMode.FINISHED)
        elif result is not None and result.persisted:
            await enter_mode(message, translator, session, ChatMode.PLAYING)
        return result


def _log_turn_finished(
    *,
    user_id: int,
    outcome: str,
    result: TurnResult | None,
    duration_ms: int,
    finalize_ms: int,
) -> None:
    answering = result.answering_model if result is not None else None
    logger.log(
        logging.INFO if outcome == "ok" else logging.WARNING,
        "turn finished",
        extra={
            "event": "turn_finished",
            "user_id": user_id,
            "persisted": result.persisted if result is not None else False,
            "outcome": outcome,
            "duration_ms": duration_ms,
            "finalize_ms": finalize_ms,
            "queue_wait_ms": result.queue_wait_ms if result is not None else None,
            "provider": answering.provider if answering is not None else None,
            "model": answering.model if answering is not None else None,
        },
    )


async def _finalize_quiet(
    streaming: StreamingMessage,
    *,
    final_text: str | None,
    footer: str | None,
    reply_markup: InlineKeyboardMarkup | None,
) -> None:
    """Finalize in `finally`; never let a rendering error mask the original outcome.

    The finalize coroutine is awaited to completion (no shield) so the
    session lock is held until the final render is done; a cancellation
    arriving during finalize is preserved instead of being swallowed.
    """
    try:
        await streaming.finalize(
            final_text=final_text,
            footer=footer,
            reply_markup=reply_markup,
        )
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("failed to finalize streaming", extra={"event": "finalize_error"})


@router.message(StateFilter(None), F.text, ~F.text.startswith("/"))
async def on_action(
    message: Message,
    translator: Translator,
    user: User,
    repository: Repository,
    session: PlaySession,
    engine: StoryEngine,
    bot: Bot,
    play_config: PlayConfig = DEFAULT_PLAY_CONFIG,
    bot_username: str = "",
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
    result = await run_action(
        message=message,
        story_engine=engine,
        translator=translator,
        session=session,
        bot=bot,
        user_id=user_id,
        action=raw.strip(),
        story_repository=repository,
        config=play_config,
        preferred=user.preferences.preferred,
        stream_mode=user.preferences.stream_mode,
        bot_username=bot_username,
        cooldown_seconds=play_config.cooldown_seconds,
    )
    if result is not None and result.persisted:
        await notify_story_achievements(message, translator, repository, user_id, result.story)


@router.message(StateFilter(None), ~F.text)
async def on_non_text(
    message: Message, translator: Translator, user: User, repository: Repository
) -> None:
    if await repository.get_active_story(user.user_id) is not None:
        await message.answer(translator.t("action_text_only"))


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
    if target is not None:
        await send_recap(target, translator, user, repository, engine)


async def send_recap(
    target: Message,
    translator: Translator,
    user: User,
    repository: Repository,
    engine: StoryEngine,
) -> None:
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
    session: PlaySession,
) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    if session.lock.locked():
        await target.answer(translator.t("still_writing"))
        return
    # the lock keeps an undo from racing a generation that starts in the same window
    async with session.exclusive():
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
        except StoryConflictError:
            logger.warning(
                "story changed before undo",
                extra={"event": "story_conflict", "user_id": user.user_id},
            )
            await target.answer(translator.t("story_conflict"))
            return
        await target.answer(translator.t("undo_done"))


@router.callback_query(F.data == encode("turn", "retry"))
async def on_retry(
    callback: CallbackQuery,
    translator: Translator,
    user: User,
    repository: Repository,
    engine: StoryEngine,
    session: PlaySession,
    bot: Bot,
    play_config: PlayConfig = DEFAULT_PLAY_CONFIG,
    bot_username: str = "",
) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return

    async def prepare() -> TurnRunner | str:
        story = await repository.get_active_story(user.user_id)
        if story is None:
            return "no_active_story"
        try:
            await engine.retry_action_text(story)
        except RetryUnavailableError:
            return "retry_unavailable"

        async def run(sink: EventSink) -> TurnResult:
            return await engine.retry(story, on_event=sink, preferred=user.preferences.preferred)

        return run

    result = await _deliver(
        target,
        prepare=prepare,
        translator=translator,
        session=session,
        bot=bot,
        user_id=user.user_id,
        config=play_config,
        stream_mode=user.preferences.stream_mode,
        is_private=target.chat.type == ChatType.PRIVATE,
        bot_username=bot_username,
        repository=repository,
    )
    if result is not None and result.persisted:
        await notify_story_achievements(target, translator, repository, user.user_id, result.story)


@router.callback_query(F.data == encode("turn", "suggest"))
async def on_suggest(
    callback: CallbackQuery,
    translator: Translator,
    user: User,
    repository: Repository,
    engine: StoryEngine,
    session: PlaySession,
) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    if session.lock.locked():
        await target.answer(translator.t("still_writing"))
        return
    story, suggestions = await _load_suggestions(repository, session, engine, user)
    if story is None:
        await target.answer(translator.t("no_active_story"))
        return
    if not suggestions:
        await target.answer(translator.t("error_generic"))
        return
    session.suggestions_story_id = story.id
    session.suggestions = suggestions
    session.suggestions_story_updated_at = story.updated_at
    buttons = [
        InlineKeyboardButton(
            text=suggestion[:_SUGGESTION_LABEL_LENGTH],
            callback_data=encode("suggest_pick", story.id, str(index)),
        )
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
    session: PlaySession,
    engine: StoryEngine,
    bot: Bot,
    play_config: PlayConfig = DEFAULT_PLAY_CONFIG,
    bot_username: str = "",
) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    parsed = decode(callback.data or "")
    if parsed is None or len(parsed.parts) != 2 or not parsed.parts[1].isdigit():
        await target.answer(translator.t("ns_stale"))
        return
    story_id, index = parsed.parts[0], int(parsed.parts[1])

    async def prepare() -> TurnRunner | str:
        active = await repository.get_active_story(user.user_id)
        suggestions = session.suggestions if session.suggestions_story_id == story_id else ()
        if (
            active is None
            or active.id != story_id
            or session.suggestions_story_updated_at is None
            or active.updated_at != session.suggestions_story_updated_at
            or not index < len(suggestions)
        ):
            return "ns_stale"
        action = suggestions[index]
        session.suggestions_story_id, session.suggestions = None, ()
        session.suggestions_story_updated_at = None
        return _action_runner(engine, active, action, user.preferences.preferred)

    result = await _deliver(
        target,
        prepare=prepare,
        translator=translator,
        session=session,
        bot=bot,
        user_id=user.user_id,
        config=play_config,
        stream_mode=user.preferences.stream_mode,
        is_private=target.chat.type == ChatType.PRIVATE,
        bot_username=bot_username,
        repository=repository,
    )
    if result is not None and result.persisted:
        await notify_story_achievements(target, translator, repository, user.user_id, result.story)


@router.callback_query(F.data == encode("turn", "surprise"))
async def on_surprise(
    callback: CallbackQuery,
    translator: Translator,
    user: User,
    repository: Repository,
    session: PlaySession,
    engine: StoryEngine,
    bot: Bot,
    play_config: PlayConfig = DEFAULT_PLAY_CONFIG,
    bot_username: str = "",
) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    if session.lock.locked():
        await target.answer(translator.t("still_writing"))
        return
    story, suggestions = await _load_suggestions(repository, session, engine, user)
    if story is None:
        await target.answer(translator.t("no_active_story"))
        return
    if not suggestions:
        await target.answer(translator.t("error_generic"))
        return

    def validate_active(current: Story | None) -> str | None:
        if current is None or current.id != story.id or current.updated_at != story.updated_at:
            return "ns_stale"
        return None

    result = await run_action(
        message=target,
        story_engine=engine,
        translator=translator,
        session=session,
        bot=bot,
        user_id=user.user_id,
        action=suggestions[0],
        story_repository=repository,
        config=play_config,
        preferred=user.preferences.preferred,
        stream_mode=user.preferences.stream_mode,
        bot_username=bot_username,
        validate_story=validate_active,
    )
    if result is not None and result.persisted:
        await notify_story_achievements(target, translator, repository, user.user_id, result.story)


@router.message(Command("stop"))
async def cmd_stop(
    message: Message,
    translator: Translator,
    state: FSMContext,
    session: PlaySession,
) -> None:
    if await _cancel_generation(session):
        return
    await state.clear()
    await message.answer(translator.t("end_confirm"), reply_markup=end_confirm_keyboard(translator))


@router.stopped_message_generation()
async def on_stopped_message_generation(
    event: MessageGenerationStopped, session: PlaySession | None = None
) -> None:
    if session is not None and event.chat.type == ChatType.PRIVATE:
        await _cancel_generation(session, draft_id=event.draft_id)


async def _cancel_generation(session: PlaySession, *, draft_id: int | None = None) -> bool:
    task = session.active
    if task is None or task.done():
        return False
    if draft_id is not None and session.active_draft_id != draft_id:
        return False
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    return True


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
    session: PlaySession,
    bot: Bot,
    bot_username: str = "",
) -> None:
    await callback.answer()
    target = _message_of(callback)

    await _cancel_generation(session)
    async with session.exclusive():
        story = await repository.get_active_story(user.user_id)
        if story is None:
            if target is not None:
                await target.answer(translator.t("no_active_story"))
            return
        if story.status.is_finished:
            if target is not None:
                await target.answer(translator.t("story_finished"))
            return
        try:
            ended = await engine.end_story(story)
        except StoryConflictError:
            logger.warning(
                "story changed before ending",
                extra={"event": "story_conflict", "user_id": user.user_id},
            )
            if target is not None:
                await target.answer(translator.t("story_conflict"))
            return
        if target is not None:
            seed_link = seed_link_for_story(bot_username, ended)
            await send_ending_card(
                target,
                bot,
                translator,
                ended,
                repository=repository,
                seed_link=seed_link,
            )
            await enter_mode(target, translator, session, ChatMode.FINISHED)
            await notify_story_achievements(target, translator, repository, user.user_id, ended)


@router.callback_query(F.data == encode("cancel"))
async def on_cancel_plain(callback: CallbackQuery, translator: Translator) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is not None:
        await target.answer(translator.t("ns_cancelled"))


async def _load_suggestions(
    repository: Repository,
    session: PlaySession,
    engine: StoryEngine,
    user: User,
) -> tuple[Story | None, tuple[str, ...]]:
    async with session.exclusive():
        story = await repository.get_active_story(user.user_id)
        if story is None:
            return None, ()
        return story, await _suggestions_for(engine, user, story)


async def _suggestions_for(engine: StoryEngine, user: User, story: Story) -> tuple[str, ...]:
    """Ask for in-world ideas; failures return an empty tuple for a friendly caller reply."""
    try:
        return await engine.suggest(story, preferred=user.preferences.preferred)
    except LlmError:
        logger.warning(
            "suggest failed",
            extra={"event": "suggest_error", "user_id": user.user_id},
            exc_info=True,
        )
        return ()


def _status_message(translator: Translator, event: StreamStatus) -> str | None:
    match event.kind:
        case StreamStatusKind.QUEUED | StreamStatusKind.WAITING_CAPACITY:
            return translator.t("status_queued")
        case StreamStatusKind.RATE_LIMITED:
            wait = event.wait_seconds if event.wait_seconds is not None else 1.0
            seconds = max(1, min(60, round(wait)))
            return translator.t("status_rate_limited", seconds=seconds)
        case StreamStatusKind.RETRYING:
            return translator.t("status_retrying")
    return None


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
    await target.answer(render_codex(_codex_labels(translator), story))


@router.callback_query(F.data == encode("turn", "details"))
async def on_details(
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
    # Show full hero state
    state = state_from_json(story.state_json)
    lines: list[str] = []
    if state.health is not None:
        lines.append(f"{translator.t('codex_health')}: {state.health}")
    if state.location:
        lines.append(f"{translator.t('codex_location')}: {state.location}")
    if state.inventory:
        items = ", ".join(state.inventory)
        lines.append(f"{translator.t('codex_inventory')}: {items}")
    if state.abilities:
        abilities = ", ".join(state.abilities)
        lines.append(translator.t("codex_abilities", abilities=abilities))
    if state.companions:
        comps = ", ".join(state.companions)
        lines.append(f"{translator.t('codex_companions')}: {comps}")
    if state.map:
        lines.append(translator.t("codex_map", map=state.map))
    await target.answer("\n".join(lines) if lines else translator.t("codex_empty"))


@router.callback_query(F.data == encode("turn", "map"))
async def on_map(
    callback: CallbackQuery,
    translator: Translator,
    user: User,
    repository: Repository,
    engine: StoryEngine,
    session: PlaySession,
) -> None:
    await callback.answer()
    target = _message_of(callback)
    if target is None:
        return
    if session.busy:
        await target.answer(translator.t("still_writing"))
        return
    response: str
    async with session.exclusive():
        story = await repository.get_active_story(user.user_id)
        if story is None:
            response = translator.t("no_active_story")
        elif not story.map:
            response = translator.t("feat_map_off")
        else:
            state = state_from_json(story.state_json)
            max_uses, cooldown = _MAP_LIMITS[story.difficulty]
            if story.map_uses >= max_uses:
                response = translator.t("map_limit_reached")
                if state.map:
                    response = f"{response}\n\n{translator.t('map_description', map=state.map)}"
            elif (
                story.map_last_turn is not None
                and story.turn_count - story.map_last_turn < cooldown
            ):
                response = translator.t("map_cooldown")
                if state.map:
                    response = f"{response}\n\n{translator.t('map_description', map=state.map)}"
            else:
                try:
                    map_text = await engine.generate_map(
                        story, preferred=user.preferences.preferred
                    )
                except Exception:
                    logger.warning(
                        "map generation failed",
                        extra={"event": "map_error", "user_id": user.user_id},
                        exc_info=True,
                    )
                    response = translator.t("error_generic")
                else:
                    if not map_text:
                        response = translator.t("error_generic")
                    else:
                        updated_state = state.model_copy(update={"map": map_text})
                        await repository.update_map_state(
                            story.id,
                            state_json=state_to_json(updated_state),
                            map_uses=story.map_uses + 1,
                            map_last_turn=story.turn_count,
                            updated_at=utc_now(),
                        )
                        response = translator.t("map_description", map=map_text)
    await target.answer(response)


@router.message(Command("codex"))
async def cmd_codex(
    message: Message,
    translator: Translator,
    user: User,
    repository: Repository,
    state: FSMContext,
) -> None:
    await state.clear()
    story = await repository.get_active_story(user.user_id)
    if story is None:
        await message.answer(translator.t("no_active_story"))
        return
    await message.answer(render_codex(_codex_labels(translator), story))


def _codex_labels(translator: Translator) -> dict[str, str]:
    return {
        "title": translator.t("codex_title"),
        "protagonist": translator.t("codex_protagonist"),
        "characters": translator.t("codex_characters"),
        "places": translator.t("codex_places"),
        "items": translator.t("codex_items"),
        "promises": translator.t("codex_promises"),
        "facts": translator.t("codex_facts"),
        "empty": translator.t("codex_empty"),
        "state": translator.t("codex_state"),
        "health": translator.t("codex_health"),
        "location": translator.t("codex_location"),
        "inventory": translator.t("codex_inventory"),
        "companions": translator.t("codex_companions"),
        "abilities": translator.t("feat_abilities"),
        "map": translator.t("feat_map"),
    }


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
