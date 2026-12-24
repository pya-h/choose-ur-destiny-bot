"""Telegram flood-control handling shared by every outgoing call."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from aiogram.exceptions import TelegramRetryAfter

logger = logging.getLogger(__name__)

MAX_FLOOD_ATTEMPTS = 3
MAX_FLOOD_WAIT_SECONDS = 30.0


async def with_flood_retry[T](
    operation: Callable[[], Awaitable[T]],
    *,
    max_attempts: int = MAX_FLOOD_ATTEMPTS,
    max_wait_seconds: float = MAX_FLOOD_WAIT_SECONDS,
) -> T:
    """Run a Telegram call, waiting out bounded `retry_after` pauses."""
    attempts = 0
    waited = 0.0
    while True:
        attempts += 1
        try:
            return await operation()
        except TelegramRetryAfter as error:
            wait = float(error.retry_after)
            if attempts >= max(1, max_attempts) or waited + wait > max_wait_seconds:
                logger.warning(
                    "telegram flood control; giving up",
                    extra={
                        "event": "flood_give_up",
                        "retry_after": error.retry_after,
                        "attempts": attempts,
                    },
                )
                raise
            logger.warning(
                "telegram flood control; waiting",
                extra={"event": "flood_wait", "retry_after": error.retry_after},
            )
            await asyncio.sleep(wait)
            waited += wait
