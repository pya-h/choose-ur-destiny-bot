"""Typed errors for provider calls; none of them are silently swallowed."""

from __future__ import annotations

import re
from collections.abc import Sequence

# wording providers use when a 400 is a content decision rather than a broken request
_CONTENT_POLICY = re.compile(
    r"safety|content[ _-]?(policy|filter|management)|moderation|flagged|prohibited|harm",
    re.IGNORECASE,
)


class LlmError(Exception):
    pass


class ProviderError(LlmError):
    def __init__(self, provider: str, message: str) -> None:
        super().__init__(f"{provider}: {message}")
        self.provider = provider
        self.message = message


class ProviderHTTPError(ProviderError):
    def __init__(
        self,
        provider: str,
        status: int,
        message: str,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(provider, f"HTTP {status}: {message}")
        self.status = status
        self.retry_after = retry_after

    @property
    def retryable(self) -> bool:
        return self.status == 429 or self.status >= 500

    @property
    def fallback_blocked(self) -> bool:
        # a safety decision would repeat on every provider; any other 4xx may be provider-specific
        return self.status in {400, 422} and _CONTENT_POLICY.search(self.message) is not None

    @property
    def auth_failed(self) -> bool:
        return self.status in {401, 403}


class ProviderTimeoutError(ProviderError):
    pass


class ProviderStreamError(ProviderError):
    pass


class ProviderRefusalError(ProviderStreamError):
    """The provider refused the request; do not retry or fall back to other providers."""


class AllProvidersFailedError(LlmError):
    def __init__(self, attempts: Sequence[str]) -> None:
        self.attempts = tuple(attempts)
        detail = "; ".join(self.attempts) if self.attempts else "no provider configured"
        super().__init__(f"all providers failed: {detail}")


class RateLimitWaitTimeoutError(LlmError):
    def __init__(self, reason: str, *, wait_seconds: float | None = None) -> None:
        self.reason = reason
        self.wait_seconds = wait_seconds
        super().__init__(reason)


DAILY_BUDGET_EXCEEDED_MESSAGE = "daily request budget exhausted"

# surfaced by the bot with its own localized message instead of a generic error
REFUSAL_MESSAGE = "the model declined to continue this scene"


class DailyBudgetExceededError(LlmError):
    def __init__(self) -> None:
        super().__init__(DAILY_BUDGET_EXCEEDED_MESSAGE)
