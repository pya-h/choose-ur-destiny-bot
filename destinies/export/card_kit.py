"""Shared Pillow rendering helpers for styled PNG cards."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

from PIL import ImageDraw, ImageFont

FONTS_DIR = Path(__file__).resolve().parents[1] / "assets" / "fonts"
_ARABIC_SCRIPT = re.compile(r"[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff\ufb50-\ufdff\ufe70-\ufeff]")

RGB = tuple[int, int, int]

PALETTES: tuple[tuple[RGB, RGB], ...] = (
    ((24, 36, 58), (232, 197, 108)),
    ((43, 24, 42), (239, 173, 155)),
    ((18, 48, 43), (173, 221, 179)),
    ((48, 34, 22), (224, 190, 145)),
    ((33, 30, 60), (181, 181, 245)),
    ((52, 20, 25), (244, 172, 175)),
    ((24, 42, 52), (165, 214, 227)),
    ((38, 38, 38), (238, 238, 238)),
)


def is_arabic_script(text: str) -> bool:
    return _ARABIC_SCRIPT.search(text) is not None


def text_direction(text: str) -> str:
    """Direction for one line of card text; a latin title in a persian story stays ltr."""
    return "rtl" if is_arabic_script(text) else "ltr"


def card_font(size: int, text: str = "", *, bold: bool = False) -> ImageFont.FreeTypeFont:
    """Vazirmatn for arabic-script text, Literata for everything else."""
    family = "Vazirmatn" if is_arabic_script(text) else "Literata"
    face = FONTS_DIR / f"{family}-{'Bold' if bold else 'Regular'}.ttf"
    try:
        return ImageFont.truetype(str(face), size)
    except OSError:
        return ImageFont.load_default(size)  # type: ignore[return-value]  # fallback face


def wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    direction: str,
    language: str,
    max_lines: int,
) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip()
        width = text_length(draw, trial, font, direction, language)
        if width <= max_width or not current:
            current = trial
        else:
            lines.append(current)
            current = word
        if len(lines) == max_lines:
            break
    if current and len(lines) < max_lines:
        lines.append(current)
    return lines or [text[:30]]


def text_length(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    direction: str,
    language: str,
) -> float:
    return float(draw.textlength(text, font=font, direction=direction, language=language))  # type: ignore[arg-type]  # pillow typing


def draw_centered(
    draw: ImageDraw.ImageDraw,
    lines: Sequence[str],
    font: ImageFont.FreeTypeFont,
    top: int,
    color: RGB,
    direction: str,
    language: str,
    width: int,
) -> None:
    line_height = int(font.size * 1.25)
    for index, line in enumerate(lines):
        x = width // 2
        y = top + index * line_height
        draw.text(
            (x, y),
            line,
            font=font,
            fill=color,
            direction=direction,  # type: ignore[arg-type]  # pillow typing
            language=language,
            anchor="mm",
            align="center",
        )
