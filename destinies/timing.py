"""Monotonic timing helpers for structured duration logs."""

from __future__ import annotations

import time
from collections.abc import Callable

type Monotonic = Callable[[], float]


def elapsed_ms(started_at: float, *, clock: Monotonic = time.monotonic) -> int:
    return max(0, round((clock() - started_at) * 1000))


class Stopwatch:
    __slots__ = ("_clock", "_started_at")

    def __init__(self, *, clock: Monotonic = time.monotonic) -> None:
        self._clock = clock
        self._started_at = clock()

    def elapsed_ms(self) -> int:
        return elapsed_ms(self._started_at, clock=self._clock)
