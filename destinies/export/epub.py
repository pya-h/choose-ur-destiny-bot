"""Chaptered EPUB with the story's own fonts, title page, back matter and RTL support."""

from __future__ import annotations

import asyncio
import logging
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ebooklib import epub

from destinies.bot.i18n import translator_for
from destinies.export.cover import render_cover_png
from destinies.export.html import (
    chapter_titles,
    narrator_rows,
    render_back_matter,
    render_chapter,
    render_title_page,
    split_chapters,
)
from destinies.story.genres import genre_label
from destinies.story.models import Story, Turn

logger = logging.getLogger(__name__)

_FONTS_DIR = Path(__file__).resolve().parents[1] / "assets" / "fonts"


@dataclass(frozen=True, slots=True)
class _FontFace:
    file_name: str
    weight: int
    style: str


_LATIN_FACES = (
    _FontFace("Literata-Regular.ttf", 400, "normal"),
    _FontFace("Literata-Bold.ttf", 700, "normal"),
    _FontFace("Literata-Italic.ttf", 400, "italic"),
)
_PERSIAN_FACES = (
    _FontFace("Vazirmatn-Regular.ttf", 400, "normal"),
    _FontFace("Vazirmatn-Bold.ttf", 700, "normal"),
)

_LAYOUT_CSS = """
body { margin: 0 4%; }
h1 { font-size: 1.5em; margin: 1.2em 0 1em; }
p { margin: 0; text-align: justify; }
p + p { text-indent: 1.2em; }
.scene-break { margin: 0.9em 0; text-align: center; text-indent: 0; letter-spacing: 0.4em; }
.scene-break + p { text-indent: 0; }
.title-page, .back-matter { text-align: center; }
.title-page p, .back-matter p { text-align: center; text-indent: 0; }
.title-page { padding-top: 25%; }
.title-page h1 { font-size: 2em; }
.title-page .author { margin-top: 2em; }
.back-matter .synopsis { margin-bottom: 1.5em; }
.back-matter .colophon { margin-top: 2.5em; font-size: 0.8em; }
"""


def _stylesheet(faces: Sequence[_FontFace], family: str, rtl: bool) -> str:
    font_faces = "\n".join(
        f'@font-face {{ font-family: "{family}"; src: url("fonts/{face.file_name}"); '
        f"font-weight: {face.weight}; font-style: {face.style}; }}"
        for face in faces
    )
    body = (
        f'body {{ font-family: "{family}", serif; line-height: {1.75 if rtl else 1.5}; '
        f"direction: {'rtl' if rtl else 'ltr'}; }}"
    )
    return f"{font_faces}\n{body}\n{_LAYOUT_CSS}"


def render_epub(story: Story, turns: list[Turn], *, display_name: str | None = None) -> bytes:
    translator = translator_for(story.language)
    rtl = story.language.is_rtl
    direction = "rtl" if rtl else "ltr"
    language = story.language.value
    chapters = split_chapters(turns)
    titles = chapter_titles(chapters, story.language)
    narrator = narrator_rows(turns)

    book = epub.EpubBook()
    book.set_identifier(f"destinies-{story.id}")
    book.set_title(story.title)
    book.set_language(language)
    book.add_author(display_name or translator.t("app_name"))
    book.set_direction(direction)
    book.add_metadata(  # pyright: ignore[reportUnknownMemberType]  # ebooklib has no full stubs
        None, "meta", "", {"name": "description", "content": story.synopsis}
    )
    book.add_metadata(  # pyright: ignore[reportUnknownMemberType]  # ebooklib has no full stubs
        None, "meta", "", {"name": "subject", "content": genre_label(story.genre, story.language)}
    )

    has_cover = _add_cover(book, story, display_name)
    faces, family = (_PERSIAN_FACES, "Vazirmatn") if rtl else (_LATIN_FACES, "Literata")
    for face in faces:
        book.add_item(
            epub.EpubItem(
                uid=f"font-{face.file_name}",
                file_name=f"fonts/{face.file_name}",
                media_type="font/ttf",
                content=(_FONTS_DIR / face.file_name).read_bytes(),
            )
        )
    css = epub.EpubItem(
        uid="style",
        file_name="style.css",
        media_type="text/css",
        content=_stylesheet(faces, family, rtl),
    )
    book.add_item(css)

    def page(uid: str, title: str, body: str) -> epub.EpubHtml:
        item = epub.EpubHtml(uid=uid, title=title, file_name=f"{uid}.xhtml", lang=language)
        item.direction = direction
        item.content = (
            f'<html lang="{language}" dir="{direction}"><head>'
            '<link rel="stylesheet" href="style.css" type="text/css"/></head>'
            f'<body dir="{direction}">{body}</body></html>'
        )
        item.add_item(css)
        book.add_item(item)
        return item

    title_page = page("title", story.title, render_title_page(story, translator, display_name))
    chapter_pages = [
        page(
            f"chapter_{index}", titles[index - 1], render_chapter(index, chapter, titles[index - 1])
        )
        for index, chapter in enumerate(chapters, start=1)
    ]
    words = sum(len(turn.text.split()) for turn in narrator)
    back = page(
        "back",
        translator.t("the_end"),
        render_back_matter(story, translator, sections=len(narrator), words=words),
    )

    book.toc = tuple(chapter_pages)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = [
        *(("cover",) if has_cover else ()),
        title_page,
        "nav",
        *chapter_pages,
        back,
    ]

    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / "story.epub"
        epub.write_epub(str(output), book)
        return output.read_bytes()


def _add_cover(book: epub.EpubBook, story: Story, display_name: str | None) -> bool:
    try:
        png = render_cover_png(story, display_name=display_name)
    except (OSError, ValueError):
        # a broken cover must not block the story itself
        logger.warning(
            "cover render failed",
            extra={"event": "cover_failed", "story_id": story.id},
            exc_info=True,
        )
        return False
    book.set_cover("cover.png", png)
    return True


async def render_epub_async(
    story: Story, turns: list[Turn], *, display_name: str | None = None
) -> bytes:
    return await asyncio.to_thread(render_epub, story, turns, display_name=display_name)
