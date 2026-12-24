"""Request, usage and stream event types shared by the LLM layer."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from destinies.story.models import ProviderModel

type MessageRole = Literal["system", "user", "assistant"]


class StreamStatusKind(StrEnum):
    QUEUED = "queued"
    WAITING_CAPACITY = "waiting_capacity"
    RATE_LIMITED = "rate_limited"
    RETRYING = "retrying"


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: MessageRole
    content: str


@dataclass(frozen=True, slots=True)
class ChatRequest:
    messages: tuple[ChatMessage, ...]
    temperature: float = 0.9
    max_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class TokenUsage:
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None


@dataclass(frozen=True, slots=True)
class StreamStarted:
    provider: ProviderModel
    fallback_from: ProviderModel | None
    queue_wait_ms: int = 0


@dataclass(frozen=True, slots=True)
class StreamStatus:
    kind: StreamStatusKind
    provider: ProviderModel | None = None
    wait_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class TextDelta:
    text: str


@dataclass(frozen=True, slots=True)
class ReasoningDelta:
    """Signal hidden model activity without carrying reasoning text into the story."""


@dataclass(frozen=True, slots=True)
class UsageReport:
    usage: TokenUsage


type StreamEvent = StreamStarted | StreamStatus | TextDelta | ReasoningDelta | UsageReport
