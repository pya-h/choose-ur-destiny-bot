"""Per-user play state kept in memory: locks, cooldowns, running generations."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class ChatMode(StrEnum):
    """Which reply keyboard the chat currently shows."""

    MENU = "menu"
    PLAYING = "playing"
    FINISHED = "finished"


class DraftSupportRegistry:
    def __init__(self, max_chats: int = 10_000) -> None:
        self._max_chats = max(1, max_chats)
        self._unsupported: dict[int, None] = {}

    def is_unsupported(self, chat_id: int) -> bool:
        return chat_id in self._unsupported

    def mark_unsupported(self, chat_id: int) -> bool:
        if chat_id in self._unsupported:
            self._unsupported.pop(chat_id)
            self._unsupported[chat_id] = None
            return False
        self._unsupported[chat_id] = None
        if len(self._unsupported) > self._max_chats:
            del self._unsupported[next(iter(self._unsupported))]
        return True


_PREVIEW_INTERVAL_SECONDS: float = 1.0


@dataclass(slots=True)
class _PreviewPaceEntry:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_update_at: float | None = None


class PreviewUpdatePacer:
    """Share the one-second preview limit across users in the same Telegram chat."""

    def __init__(
        self,
        *,
        max_chats: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._max_chats = max(1, max_chats)
        self._clock = clock
        self._sleep = sleep
        self._entries: dict[int, _PreviewPaceEntry] = {}

    async def wait(self, chat_id: int) -> None:
        entry = self._entry(chat_id)
        async with entry.lock:
            now = self._clock()
            if entry.last_update_at is not None:
                delay = _PREVIEW_INTERVAL_SECONDS - (now - entry.last_update_at)
                if delay > 0:
                    await self._sleep(delay)
            entry.last_update_at = self._clock()

    def _entry(self, chat_id: int) -> _PreviewPaceEntry:
        entry = self._entries.pop(chat_id, None) or _PreviewPaceEntry()
        self._entries[chat_id] = entry
        if len(self._entries) > self._max_chats:
            old_chat_id = next(
                (key for key, old_entry in self._entries.items() if not old_entry.lock.locked()),
                None,
            )
            if old_chat_id is not None:
                del self._entries[old_chat_id]
        return entry


DEFAULT_MAX_SESSIONS: int = 10_000
DEFAULT_IDLE_SECONDS: float = 3_600.0


@dataclass(frozen=True, slots=True)
class PlayConfig:
    cooldown_seconds: float = 2.0
    stream_sentences: int = 2
    stream_min_interval_seconds: float = 1.0
    stream_max_interval_seconds: float = 3.0
    turn_timeout_seconds: float = 60.0

    def __post_init__(self) -> None:
        if self.stream_sentences < 1:
            raise ValueError("stream sentence count must be positive")
        if self.stream_min_interval_seconds <= 0 or self.stream_max_interval_seconds <= 0:
            raise ValueError("stream intervals must be positive")
        if self.stream_max_interval_seconds < self.stream_min_interval_seconds:
            raise ValueError("stream max interval must be at least the min interval")
        if self.turn_timeout_seconds <= 0:
            raise ValueError("turn timeout must be positive")


DEFAULT_PLAY_CONFIG: PlayConfig = PlayConfig()


@dataclass(slots=True)
class PlaySession:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # monotonic seconds of the last accepted action; 0.0 means none yet
    last_action_at: float = 0.0
    active: asyncio.Task[object] | None = None
    active_draft_id: int | None = None
    # None until a keyboard was sent in this process, so a restart re-sends it once
    chat_mode: ChatMode | None = None
    suggestions_story_id: str | None = None
    suggestions: tuple[str, ...] = ()
    # updated_at of the story the suggestions were generated from
    suggestions_story_updated_at: datetime | None = None
    touched_at: float = 0.0
    draft_support: DraftSupportRegistry = field(default_factory=DraftSupportRegistry)
    preview_pacer: PreviewUpdatePacer = field(default_factory=PreviewUpdatePacer)

    @property
    def busy(self) -> bool:
        return self.lock.locked() or (self.active is not None and not self.active.done())

    @contextlib.asynccontextmanager
    async def exclusive(self) -> AsyncGenerator[None]:
        async with self.lock:
            self.active = asyncio.current_task()
            self.active_draft_id = None
            try:
                yield
            finally:
                self.active = None
                self.active_draft_id = None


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
        self._draft_support = DraftSupportRegistry(max_chats=max_sessions)
        self.preview_pacer = PreviewUpdatePacer(max_chats=max_sessions)

    def __len__(self) -> int:
        return len(self._sessions)

    def get(self, user_id: int) -> PlaySession:
        now = self._clock()
        session = self._sessions.pop(user_id, None) or PlaySession(
            draft_support=self._draft_support,
            preview_pacer=self.preview_pacer,
        )
        session.touched_at = now
        # re-inserting keeps dict order as least- to most-recently used
        self._sessions[user_id] = session
        self._evict(now)
        return session

    def get_existing(self, user_id: int) -> PlaySession | None:
        return self._sessions.get(user_id)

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
