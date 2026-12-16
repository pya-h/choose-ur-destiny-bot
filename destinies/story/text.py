"""Cleaning of untrusted text before it is stored or quoted into a prompt."""

from __future__ import annotations

import re
import unicodedata

MAX_CUSTOM_GENRE_LENGTH = 40
MAX_PREMISE_LENGTH = 600
MAX_PROTAGONIST_LENGTH = 80
MAX_TITLE_LENGTH = 80
MAX_ACTION_LENGTH = 2_000

_META_MARKER = re.compile(r"\[\[\s*/?\s*DESTINY_META\s*\]\]", re.IGNORECASE)
_BRACKETS = re.compile(r"[\[\]]")


def clean_user_text(value: str | None, max_length: int) -> str:
    """Trim, collapse whitespace and remove control characters and protocol markers."""
    without_markers = _META_MARKER.sub(" ", value or "")
    printable = "".join(
        char
        for char in without_markers
        if unicodedata.category(char) not in {"Cc", "Cs", "Co", "Cn"}
    )
    collapsed = " ".join(_BRACKETS.sub(" ", printable).split())
    return collapsed[:max_length].strip()


def has_control_characters(value: str) -> bool:
    return any(unicodedata.category(char) in {"Cc", "Cs", "Co", "Cn"} for char in value)


def is_action_allowed(value: str) -> bool:
    return (
        bool(value.strip())
        and len(value) <= MAX_ACTION_LENGTH
        and not has_control_characters(value)
    )
