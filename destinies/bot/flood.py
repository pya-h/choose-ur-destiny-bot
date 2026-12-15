"""Telegram flood-control handling shared by every outgoing call."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from aiogram.exceptions import TelegramRetryAfter

logger = logging.getLogger(__name__)


async def with_flood_retry[T](operation: Callable[[], Awaitable[T]]) -> T:
    """Run a Telegram call, waiting out `retry_after` as often as Telegram asks."""
    while True:
        try:
            return await operation()
        except TelegramRetryAfter as error:
            logger.warning(
                "telegram flood control; waiting",
                extra={"event": "flood_wait", "retry_after": error.retry_after},
            )
            await asyncio.sleep(error.retry_after)
