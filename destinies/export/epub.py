"""Chaptered EPUB with bundled fonts, metadata, CSS and RTL support."""

from __future__ import annotations

import asyncio
import logging
import tempfile
from pathlib import Path

from ebooklib import epub

from destinies.bot.i18n import translator_for
from destinies.export.cover import render_cover_png
from destinies.export.html import render_chapter, split_chapters
from destinies.story.genres import genre_label
from destinies.story.models import Story, Turn

logger = logging.getLogger(__name__)

_ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"
_FONTS_DIR = _ASSETS_DIR / "fonts"

EPUB_CSS = """
body { font-family: "Vazirmatn", serif; line-height: 1.45; }
html[dir="rtl"], body[dir="rtl"] { direction: rtl; text-align: right; }
h1 { font-size: 1.5em; margin: 0 0 1em; }
p { margin: 0 0 0.7em; }
p + p { text-indent: 1em; margin-top: 0; }
.scene-break { text-align: center; margin: 1em 0; letter-spacing: 0.3em; }
@font-face { font-family: "Vazirmatn"; src: url("fonts/Vazirmatn-Regular.ttf"); }
@font-face { font-family: "Vazirmatn"; src: url("fonts/Vazirmatn-Bold.ttf"); font-weight: bold; }
"""


def render_epub(story: Story, turns: list[Turn], *, display_name: str | None = None) -> bytes:
    translator = translator_for(story.language)
    rtl = story.language.is_rtl
    direction = "rtl" if rtl else "ltr"
    chapters = split_chapters(turns)
    chapter_titles = [
        chapter.title or translator.t("chapter_label", number=index)
        for index, chapter in enumerate(chapters, start=1)
    ]

    book = epub.EpubBook()
    book.set_identifier(f"destinies-{story.id}")
    book.set_title(story.title)
    book.set_language(story.language.value)
    book.add_author(display_name or translator.t("app_name"))
    book.set_direction(direction)
    try:
        book.set_cover("cover.png", render_cover_png(story, display_name=display_name))
    except (OSError, ValueError):
        # a broken cover must not block the story itself
        logger.warning(
            "cover render failed",
            extra={"event": "cover_failed", "story_id": story.id},
            exc_info=True,
        )
    book.add_metadata(  # pyright: ignore[reportUnknownMemberType]  # ebooklib has no full stubs
        None, "meta", "", {"name": "description", "content": story.synopsis}
    )
    book.add_metadata(  # pyright: ignore[reportUnknownMemberType]  # ebooklib has no full stubs
        None, "meta", "", {"name": "subject", "content": genre_label(story.genre, story.language)}
    )

    css_item = epub.EpubItem(
        uid="style", file_name="style.css", media_type="text/css", content=EPUB_CSS
    )
    book.add_item(css_item)

    regular = _FONTS_DIR / "Vazirmatn-Regular.ttf"
    bold = _FONTS_DIR / "Vazirmatn-Bold.ttf"
    if regular.exists():
        book.add_item(
            epub.EpubItem(
                uid="font-regular",
                file_name="fonts/Vazirmatn-Regular.ttf",
                media_type="font/ttf",
                content=regular.read_bytes(),
            )
        )
    if bold.exists():
        book.add_item(
            epub.EpubItem(
                uid="font-bold",
                file_name="fonts/Vazirmatn-Bold.ttf",
                media_type="font/ttf",
                content=bold.read_bytes(),
            )
        )

    epub_chapters: list[epub.EpubHtml] = []
    for index, chapter in enumerate(chapters, start=1):
        rendered = render_chapter(index, chapter, chapter_titles[index - 1])
        chapter_item = epub.EpubHtml(
            title=chapter_titles[index - 1],
            file_name=f"chapter_{index}.xhtml",
            lang=story.language.value,
        )
        chapter_item.direction = direction
        chapter_item.content = (
            f'<html dir="{direction}"><head><link rel="stylesheet" href="style.css" '
            f'type="text/css"/></head><body dir="{direction}">{rendered}</body></html>'
        )
        chapter_item.add_item(css_item)
        book.add_item(chapter_item)
        epub_chapters.append(chapter_item)

    book.toc = tuple(epub_chapters)
    book.spine = ["nav", *epub_chapters]
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())

    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / "story.epub"
        epub.write_epub(str(output), book)
        return output.read_bytes()


async def render_epub_async(
    story: Story, turns: list[Turn], *, display_name: str | None = None
) -> bytes:
    return await asyncio.to_thread(render_epub, story, turns, display_name=display_name)
