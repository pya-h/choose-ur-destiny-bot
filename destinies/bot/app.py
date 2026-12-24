"""aiogram application: bot + dispatcher wiring, startup/shutdown."""

from __future__ import annotations

import logging

from aiogram import Bot, Dispatcher

from destinies.bot.digest import SEND_SPACING_SECONDS, WeeklyDigestScheduler
from destinies.bot.middlewares import (
    ErrorBoundaryMiddleware,
    UpdateDedupeMiddleware,
    UserMiddleware,
)
from destinies.bot.routers import (
    buttons,
    daily,
    endings,
    export,
    history,
    inline,
    menu,
    onboarding,
    play,
    settings,
    story_setup,
)
from destinies.bot.session import DEFAULT_PLAY_CONFIG, PlayConfig, SessionRegistry
from destinies.config import ConfigurationError, Settings, build_model_registry
from destinies.db.connection import Database
from destinies.db.migrations import apply_migrations
from destinies.db.repository import Repository
from destinies.llm.factory import LlmStack, build_stack, engine_config
from destinies.llm.health import HealthRefreshScheduler
from destinies.logging_setup import setup_logging
from destinies.story.engine import StoryEngine

logger = logging.getLogger(__name__)


async def run_bot(settings: Settings | None = None) -> None:
    settings = settings or Settings()
    if settings.telegram_bot_token is None:
        raise ConfigurationError("TELEGRAM_BOT_TOKEN is required to run the bot")

    setup_logging(settings.log_level, settings.log_format, settings.secret_values())

    database = await Database.open(settings.database_path)
    await apply_migrations(database)
    repository = Repository(database)
    await repository.repair_orphan_actions()

    registry = build_model_registry(settings)
    llm = build_stack(settings, registry=registry)
    engine = StoryEngine(repository, llm.router, engine_config(settings, registry))

    play_config = PlayConfig(
        cooldown_seconds=settings.per_user_cooldown_seconds,
        stream_sentences=settings.stream_sentences,
        stream_min_interval_seconds=settings.stream_min_interval_seconds,
        stream_max_interval_seconds=settings.stream_max_interval_seconds,
        turn_timeout_seconds=settings.turn_timeout_seconds,
    )
    sessions = SessionRegistry()

    bot = Bot(token=settings.telegram_bot_token.get_secret_value())

    digest_scheduler = WeeklyDigestScheduler(
        repository, bot, send_spacing_seconds=SEND_SPACING_SECONDS
    )
    health_scheduler = HealthRefreshScheduler(
        llm.health,
        llm.client,
        llm.registry.models,
        interval_seconds=settings.health_cache_seconds,
    )
    try:
        await bot.delete_webhook(drop_pending_updates=settings.drop_pending_updates)
        bot_username = settings.telegram_bot_username or (await bot.me()).username or ""
        dispatcher = build_dispatcher(
            repository,
            engine,
            llm=llm,
            play_config=play_config,
            sessions=sessions,
            bot_username=bot_username,
        )
        await onboarding.register_all_commands(bot)
        await onboarding.set_command_menu_button(bot)
        await digest_scheduler.start()
        await llm.health.refresh(llm.client, llm.registry.models)
        await health_scheduler.start()
        logger.info("bot starting", extra={"event": "bot_start"})
        await dispatcher.start_polling(  # pyright: ignore[reportUnknownMemberType]  # aiogram **kwargs: Any
            bot,
            # aiogram stops polling on SIGINT/SIGTERM, so the cleanup below always runs
            handle_signals=True,
            close_bot_session=False,
            tasks_shutdown_timeout=5.0,
        )
    finally:
        await health_scheduler.stop()
        await digest_scheduler.stop()
        await sessions.cancel_active()
        await bot.session.close()
        await llm.client.aclose()
        await database.close()
        logger.info("bot stopped", extra={"event": "bot_stop"})


def build_dispatcher(
    repository: Repository,
    engine: StoryEngine,
    *,
    llm: LlmStack | None = None,
    play_config: PlayConfig = DEFAULT_PLAY_CONFIG,
    sessions: SessionRegistry | None = None,
    bot_username: str = "",
) -> Dispatcher:
    dispatcher = Dispatcher()
    dispatcher.update.middleware(UpdateDedupeMiddleware(repository))
    dispatcher.update.middleware(ErrorBoundaryMiddleware())
    dispatcher.update.middleware(UserMiddleware(repository, sessions or SessionRegistry()))
    dispatcher["repository"] = repository
    dispatcher["engine"] = engine
    dispatcher["play_config"] = play_config
    dispatcher["bot_username"] = bot_username
    if llm is not None:
        dispatcher["llm_client"] = llm.client
        dispatcher["model_registry"] = llm.registry
        dispatcher["health_registry"] = llm.health
    dispatcher.include_router(onboarding.router)
    # before the wizard and play loop, so a pressed label never becomes story text
    dispatcher.include_router(buttons.router)
    dispatcher.include_router(story_setup.router)
    dispatcher.include_router(play.router)
    dispatcher.include_router(endings.router)
    dispatcher.include_router(export.router)
    dispatcher.include_router(history.router)
    dispatcher.include_router(settings.router)
    dispatcher.include_router(daily.router)
    dispatcher.include_router(inline.router)
    dispatcher.include_router(menu.router)
    return dispatcher
