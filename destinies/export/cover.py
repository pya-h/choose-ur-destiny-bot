"""Typographic cover image (Pillow) for PDF/EPUB/PNG export."""

from __future__ import annotations

import io

from PIL import Image, ImageDraw

from destinies.bot.i18n import translator_for
from destinies.export.card_kit import (
    PALETTES,
    card_font,
    draw_centered,
    text_direction,
    wrap_text,
)
from destinies.story.genres import genre_label
from destinies.story.models import Story

# 2:3, the 6x9 inch page of the pdf, so the cover fills page one exactly
_WIDTH, _HEIGHT = 1200, 1800
_BORDER = 48
_TITLE_SIZE = 96
_GENRE_SIZE = 44
_AUTHOR_SIZE = 38


def render_cover_png(story: Story, *, display_name: str | None = None) -> bytes:
    background, accent = PALETTES[story.cover_seed % len(PALETTES)]
    image = Image.new("RGB", (_WIDTH, _HEIGHT), background)
    draw = ImageDraw.Draw(image)
    language = story.language.value
    inner_width = _WIDTH - 2 * (_BORDER + 90)

    draw.rectangle((_BORDER, _BORDER, _WIDTH - _BORDER, _HEIGHT - _BORDER), outline=accent, width=4)
    draw.rectangle(
        (_BORDER + 18, _BORDER + 18, _WIDTH - _BORDER - 18, _HEIGHT - _BORDER - 18),
        outline=accent,
        width=1,
    )

    title = story.title or "Untitled"
    title_font = card_font(_TITLE_SIZE, title, bold=True)
    title_direction = text_direction(title)
    title_lines = wrap_text(draw, title, title_font, inner_width, title_direction, language, 5)
    title_height = len(title_lines) * int(_TITLE_SIZE * 1.25)
    title_top = max(200, (_HEIGHT - title_height) // 2 - 120)
    draw_centered(
        draw, title_lines, title_font, title_top, accent, title_direction, language, _WIDTH
    )

    divider_y = title_top + title_height + 30
    draw.line((_WIDTH // 4, divider_y, _WIDTH * 3 // 4, divider_y), fill=accent, width=3)

    genre = genre_label(story.genre, story.language)
    genre_font = card_font(_GENRE_SIZE, genre)
    genre_direction = text_direction(genre)
    genre_lines = wrap_text(draw, genre, genre_font, inner_width, genre_direction, language, 2)
    draw_centered(
        draw, genre_lines, genre_font, divider_y + 40, accent, genre_direction, language, _WIDTH
    )

    if display_name:
        byline = f"{translator_for(story.language).t('export_by')} {display_name}"
        byline_font = card_font(_AUTHOR_SIZE, byline)
        byline_direction = text_direction(byline)
        byline_lines = wrap_text(
            draw, byline, byline_font, inner_width, byline_direction, language, 2
        )
        draw_centered(
            draw,
            byline_lines,
            byline_font,
            _HEIGHT - _BORDER - 160,
            accent,
            byline_direction,
            language,
            _WIDTH,
        )

    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()
