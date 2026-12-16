"""Command-line interface for Destinies."""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TextIO

from destinies import __version__
from destinies.bot.app import run_bot
from destinies.config import (
    ConfigurationError,
    ProviderName,
    ProviderSpec,
    Settings,
    build_model_registry,
)
from destinies.db.connection import Database
from destinies.db.migrations import apply_migrations
from destinies.db.rows import integer
from destinies.llm.client import OpenAICompatibleClient
from destinies.llm.errors import LlmError
from destinies.llm.fake import fake_setup
from destinies.llm.health import HealthRegistry
from destinies.llm.ratelimit import RateLimiter
from destinies.llm.router import LlmRouter
from destinies.llm.types import ChatMessage, ChatRequest, TextDelta
from destinies.logging_setup import setup_logging


@dataclass(frozen=True, slots=True)
class CliOptions:
    dry_run: bool
    healthcheck: bool
    list_models: bool = False


class ModelCatalog(Protocol):
    async def list_models(self, spec: ProviderSpec) -> tuple[str, ...]: ...

    async def aclose(self) -> None: ...


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="destinies",
        description="An AI-narrated, open-ended interactive story bot for Telegram.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--dry-run",
        action="store_true",
        help="play one scripted story against a fake provider, without Telegram or keys",
    )
    modes.add_argument(
        "--healthcheck",
        action="store_true",
        help="check configuration, database access and provider key presence, then exit",
    )
    modes.add_argument(
        "--list-models",
        action="store_true",
        help="fetch chat model IDs from configured provider catalogs",
    )
    return parser


def parse_args(argv: Sequence[str] | None = None) -> CliOptions:
    namespace = build_parser().parse_args(argv)
    return CliOptions(
        dry_run=bool(namespace.dry_run),
        healthcheck=bool(namespace.healthcheck),
        list_models=bool(namespace.list_models),
    )


def main(argv: Sequence[str] | None = None) -> int:
    options = parse_args(argv)
    if options.dry_run:
        _configure_logging()
        run_dry_run(sys.stdout)
        return 0
    if options.healthcheck:
        settings = Settings()
        setup_logging(settings.log_level, settings.log_format, settings.secret_values())
        return run_healthcheck(settings, sys.stdout)
    if options.list_models:
        settings = Settings()
        setup_logging(settings.log_level, settings.log_format, settings.secret_values())
        return asyncio.run(list_configured_models(settings, sys.stdout))
    try:
        asyncio.run(run_bot())
    except ConfigurationError as error:
        sys.stderr.write(f"error: {error}\n")
        return 2
    return 0


def _configure_logging() -> None:
    settings = Settings()
    setup_logging(settings.log_level, settings.log_format, settings.secret_values())


def run_healthcheck(settings: Settings, out: TextIO) -> int:
    """Check config, provider key presence and DB read/write; never a paid request."""
    failures = 0

    try:
        registry = build_model_registry(settings)
    except ConfigurationError as error:
        out.write(f"config: FAIL - {error}\n")
        failures += 1
    else:
        providers = ", ".join(sorted({item.ref.provider for item in registry.models}))
        out.write(f"config: OK - {len(registry.models)} model(s) from {providers}\n")

    for provider in ProviderName:
        if provider is ProviderName.OLLAMA:
            out.write(f"provider {provider.value}: local, no key needed\n")
        elif settings.api_key_for(provider) is not None:
            out.write(f"provider {provider.value}: key present\n")
        else:
            out.write(f"provider {provider.value}: no key\n")

    try:
        asyncio.run(_check_database(settings.database_path))
    except Exception as error:  # a healthcheck reports every failure instead of a traceback
        out.write(f"database: FAIL - {error}\n")
        failures += 1
    else:
        out.write(f"database: OK - read/write at {settings.database_path}\n")

    if failures:
        out.write(f"healthcheck: {failures} check(s) failed\n")
        return 1
    out.write("healthcheck: OK\n")
    return 0


async def list_configured_models(
    settings: Settings,
    out: TextIO,
    *,
    client: ModelCatalog | None = None,
) -> int:
    try:
        registry = build_model_registry(settings)
    except ConfigurationError as error:
        out.write(f"catalog: FAIL - {error}\n")
        return 2

    owns_client = client is None
    catalog = (
        client
        if client is not None
        else OpenAICompatibleClient(
            connect_timeout=settings.llm_connect_timeout_seconds,
            read_timeout=settings.llm_read_timeout_seconds,
            total_timeout=settings.llm_total_timeout_seconds,
            probe_timeout=settings.health_probe_timeout_seconds,
        )
    )
    provider_specs = {item.ref.provider: item.spec for item in registry.models}
    failures = 0
    try:
        for provider, spec in provider_specs.items():
            try:
                models = await catalog.list_models(spec)
            except LlmError as error:
                out.write(f"{provider}: FAIL - {error}\n")
                failures += 1
            else:
                listing = ", ".join(models) if models else "(no free chat models)"
                out.write(f"{provider}: {listing}\n")
    finally:
        if owns_client:
            await catalog.aclose()
    return 1 if failures else 0


async def _check_database(path: Path) -> None:
    database = await Database.open(path)
    try:
        await apply_migrations(database)
        await database.execute("CREATE TEMP TABLE healthcheck (value INTEGER NOT NULL)")
        await database.execute("INSERT INTO healthcheck (value) VALUES (1)")
        row = await database.fetch_one("SELECT value FROM healthcheck")
        if row is None or integer(row, "value") != 1:
            raise RuntimeError("database write/read round trip failed")
        await database.execute("DROP TABLE healthcheck")
    finally:
        await database.close()


def run_dry_run(out: TextIO) -> None:
    registry, client = fake_setup()
    router = LlmRouter(
        client=client,
        registry=registry,
        limiter=RateLimiter(registry.models),
        health=HealthRegistry(),
    )
    request = ChatRequest(messages=(ChatMessage(role="user", content="Begin."),))

    async def stream_story() -> None:
        async for event in router.stream(request):
            if isinstance(event, TextDelta):
                out.write(event.text)
        out.write("\n")

    asyncio.run(stream_story())
