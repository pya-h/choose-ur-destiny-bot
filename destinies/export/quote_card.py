"""Quote card: render a chosen passage to a styled PNG."""

from __future__ import annotations

import io
from dataclasses import dataclass

from PIL import Image, ImageDraw

from destinies.export.card_kit import (
    PALETTES,
    card_font,
    draw_centered,
    text_direction,
    wrap_text,
)
from destinies.story.models import Language

_WIDTH, _HEIGHT = 1080, 1080
_BORDER = 64
_MAX_QUOTE_CHARS = 600
_MAX_LINES = 14

_QUOTE_FONT_SIZE = 44
_TITLE_FONT_SIZE = 34
_ATTRIBUTION_FONT_SIZE = 30


@dataclass(frozen=True, slots=True)
class QuoteCardStyle:
    language: Language = Language.EN
    title: str = ""
    attribution: str = ""
    seed: int = 0


def render_quote_card(quote: str, *, style: QuoteCardStyle | None = None) -> bytes:
    """Render `quote` as a styled square PNG; long passages are truncated with an ellipsis."""
    style = style or QuoteCardStyle()
    background, accent = PALETTES[style.seed % len(PALETTES)]
    image = Image.new("RGB", (_WIDTH, _HEIGHT), background)
    draw = ImageDraw.Draw(image)

    language_code = style.language.value

    draw.rectangle((_BORDER, _BORDER, _WIDTH - _BORDER, _HEIGHT - _BORDER), outline=accent, width=3)
    draw.rectangle(
        (_BORDER + 16, _BORDER + 16, _WIDTH - _BORDER - 16, _HEIGHT - _BORDER - 16),
        outline=accent,
        width=1,
    )

    inner_width = _WIDTH - 2 * (_BORDER + 80)
    text, raw_truncated = _truncate(quote.strip(), _MAX_QUOTE_CHARS)
    direction = text_direction(text)
    body_font = card_font(_QUOTE_FONT_SIZE, text)
    title_font = card_font(_TITLE_FONT_SIZE, style.title, bold=True)
    title_direction = text_direction(style.title)
    attribution = style.attribution.strip()
    attribution_font = card_font(_ATTRIBUTION_FONT_SIZE, attribution)
    attribution_direction = text_direction(attribution)

    lines = wrap_text(draw, text, body_font, inner_width, direction, language_code, _MAX_LINES)
    if lines:
        rendered_words = sum(len(line.split()) for line in lines)
        if raw_truncated or rendered_words < len(text.split()):
            lines[-1] = lines[-1].rstrip() + "…"

    title_lines = wrap_text(
        draw, style.title, title_font, inner_width, title_direction, language_code, 2
    )
    body_height = len(lines) * int(_QUOTE_FONT_SIZE * 1.25)
    title_height = len(title_lines) * int(_TITLE_FONT_SIZE * 1.25)
    attribution_height = int(_ATTRIBUTION_FONT_SIZE * 1.25) * 2 if attribution else 0

    top = max(_BORDER + title_height + 48, (_HEIGHT - body_height) // 2)
    bottom_space = _BORDER + attribution_height + 40
    top = min(top, _HEIGHT - bottom_space - body_height)
    top = max(top, _BORDER + title_height + 24)

    if title_lines:
        draw_centered(
            draw,
            title_lines,
            title_font,
            _BORDER + 30,
            accent,
            title_direction,
            language_code,
            _WIDTH,
        )

    mark = "«" if direction == "rtl" else "“"
    mark_font = card_font(_QUOTE_FONT_SIZE + 12, text)
    draw.text(
        (_WIDTH // 2, top - 12),
        mark,
        font=mark_font,
        fill=accent,
        anchor="mm",
        align="center",
    )

    draw_centered(draw, lines, body_font, top, accent, direction, language_code, _WIDTH)

    divider_y = top + body_height + 24
    draw.line((_WIDTH // 3, divider_y, _WIDTH * 2 // 3, divider_y), fill=accent, width=2)

    if attribution:
        rendered_attribution = attribution if attribution.startswith("—") else f"— {attribution}"
        attribution_lines = wrap_text(
            draw,
            rendered_attribution,
            attribution_font,
            inner_width,
            attribution_direction,
            language_code,
            2,
        )
        draw_centered(
            draw,
            attribution_lines,
            attribution_font,
            divider_y + 24,
            accent,
            attribution_direction,
            language_code,
            _WIDTH,
        )

    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _truncate(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    cut = text[:limit].rsplit(" ", 1)[0].rstrip()
    if len(cut) < limit // 2:
        cut = text[:limit].rstrip()
    return cut, True
