"""Daily challenge: date-seeded genre/premise, one attempt per day, best score."""

from __future__ import annotations

from aiogram import Bot, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from destinies.bot.i18n import Translator
from destinies.bot.reply_keyboards import answer_in_mode
from destinies.bot.routers.play import notify_story_achievements, run_opening
from destinies.bot.session import DEFAULT_PLAY_CONFIG, ChatMode, PlayConfig, PlaySession
from destinies.db.repository import Repository
from destinies.story.daily import daily_challenge
from destinies.story.engine import StoryEngine
from destinies.story.genres import genre_label
from destinies.story.models import Difficulty, StorySetup, User
from destinies.timeutil import utc_date, utc_now

router = Router(name="daily")


@router.message(Command("daily"))
async def cmd_daily(
    message: Message,
    translator: Translator,
    user: User,
    repository: Repository,
    engine: StoryEngine,
    session: PlaySession,
    bot: Bot,
    state: FSMContext,
    play_config: PlayConfig = DEFAULT_PLAY_CONFIG,
    bot_username: str = "",
) -> None:
    await state.clear()
    day = utc_date()
    challenge = daily_challenge(day)
    best = await repository.daily_best_turns(user.user_id)

    existing = await repository.get_daily_attempt(user.user_id, day)
    if existing is not None:
        lines = [translator.t("daily_already_done")]
        if best > 0:
            lines.append(translator.t("daily_best_turns", n=best))
        await message.answer("\n".join(lines))
        return

    if session.lock.locked():
        await message.answer(translator.t("still_writing"))
        return

    intro = translator.t(
        "daily_intro",
        genre=genre_label(challenge.genre, user.preferences.language),
        premise=challenge.premise,
    )
    await answer_in_mode(message, translator, session, ChatMode.PLAYING, intro)

    setup = StorySetup(
        user_id=user.user_id,
        title=f"{translator.t('daily_title')} · {day}",
        genre=challenge.genre,
        seed=challenge.premise,
        protagonist=None,
        language=user.preferences.language,
        pov=user.preferences.pov,
        tone=user.preferences.tone,
        difficulty=user.preferences.difficulty,
        section_length=user.preferences.section_length,
        fate_dice=user.preferences.difficulty is Difficulty.BRUTAL,
        survival=user.preferences.survival,
        inventory=user.preferences.inventory,
        abilities=user.preferences.abilities,
        map=user.preferences.map,
    )

    result = await run_opening(
        message=message,
        setup=setup,
        engine=engine,
        translator=translator,
        session=session,
        bot=bot,
        config=play_config,
        preferred=user.preferences.preferred,
        stream_mode=user.preferences.stream_mode,
        keep_setup_title=True,
        bot_username=bot_username,
        repository=repository,
    )
    if result is not None and result.persisted:
        recorded = await repository.record_daily_attempt(
            user.user_id, day, result.story.id, created_at=utc_now()
        )
        if recorded:
            await notify_story_achievements(
                message, translator, repository, user.user_id, result.story
            )
        best = await repository.daily_best_turns(user.user_id)
        if best > 0:
            await message.answer(translator.t("daily_best_turns", n=best))
