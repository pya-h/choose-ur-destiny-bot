"""Per-user play state kept in memory: locks, cooldowns, running generations."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field

DEFAULT_MAX_SESSIONS = 10_000
DEFAULT_IDLE_SECONDS = 3_600.0


@dataclass(frozen=True, slots=True)
class PlayConfig:
    cooldown_seconds: float = 2.0
    stream_min_chars: int = 48
    stream_interval_seconds: float = 1.2


DEFAULT_PLAY_CONFIG = PlayConfig()


@dataclass(slots=True)
class PlaySession:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # monotonic seconds of the last accepted action; 0.0 means none yet
    last_action_at: float = 0.0
    active: asyncio.Task[object] | None = None
    suggestions_story_id: str | None = None
    suggestions: tuple[str, ...] = ()
    touched_at: float = 0.0

    @property
    def busy(self) -> bool:
        return self.lock.locked() or (self.active is not None and not self.active.done())


class SessionRegistry:
    """Least-recently-used sessions with an idle timeout, so memory stays bounded.

    A busy session is never evicted: dropping it would hand the same user a second lock.
    """

    def __init__(
        self,
        *,
        max_sessions: int = DEFAULT_MAX_SESSIONS,
        idle_seconds: float = DEFAULT_IDLE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_sessions = max(1, max_sessions)
        self._idle_seconds = idle_seconds
        self._clock = clock
        self._sessions: dict[int, PlaySession] = {}

    def __len__(self) -> int:
        return len(self._sessions)

    def get(self, user_id: int) -> PlaySession:
        now = self._clock()
        session = self._sessions.pop(user_id, None) or PlaySession()
        session.touched_at = now
        # re-inserting keeps dict order as least- to most-recently used
        self._sessions[user_id] = session
        self._evict(now)
        return session

    async def cancel_active(self) -> None:
        tasks = [
            session.active
            for session in self._sessions.values()
            if session.active is not None and not session.active.done()
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _evict(self, now: float) -> None:
        while self._sessions:
            user_id, oldest = next(iter(self._sessions.items()))
            stale = now - oldest.touched_at >= self._idle_seconds
            if not stale and len(self._sessions) <= self._max_sessions:
                return
            if oldest.busy:
                # retried on a later lookup, once that generation has finished
                return
            del self._sessions[user_id]
