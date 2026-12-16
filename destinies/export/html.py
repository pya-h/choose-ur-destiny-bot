"""Story -> novel HTML for WeasyPrint; everything user-provided is escaped."""

from __future__ import annotations

import base64
import html
import logging
from dataclasses import dataclass, field
from pathlib import Path

from destinies.bot.i18n import Translator, translator_for
from destinies.export.cover import render_cover_png
from destinies.story.context import meta_from_json
from destinies.story.genres import genre_label
from destinies.story.models import Language, Story, Turn, TurnKind

logger = logging.getLogger(__name__)

_NARRATOR_KINDS = {TurnKind.NARRATOR, TurnKind.OPENING}
_ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"
_CSS_PATH = _ASSETS_DIR / "templates" / "novel.css"
_PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
_SCENE_BREAK = '<p class="scene-break" aria-hidden="true">* * *</p>'
# page numbers in persian books use persian digits; the css counter style does that natively
_PERSIAN_PAGE_NUMBERS = """
@page { @bottom-center { content: counter(page, persian); } }
.contents a::after { content: leader(". ") target-counter(attr(href), page, persian); }
"""


@dataclass(slots=True)
class Chapter:
    title: str | None
    sections: list[str] = field(default_factory=list[str])


def narrator_rows(turns: list[Turn] | tuple[Turn, ...]) -> list[Turn]:
    return [turn for turn in turns if turn.kind in _NARRATOR_KINDS and turn.text.strip()]


def split_chapters(turns: list[Turn]) -> list[Chapter]:
    chapters: list[Chapter] = [Chapter(title=None)]
    for turn in narrator_rows(turns):
        meta = meta_from_json(turn.meta_json)
        if meta.chapter:
            if chapters[-1].sections or chapters[-1].title:
                chapters.append(Chapter(title=meta.chapter))
            else:
                chapters[-1].title = meta.chapter
        chapters[-1].sections.append(turn.text.strip())
    return [chapter for chapter in chapters if chapter.sections]


def localize_digits(text: str, language: Language) -> str:
    return text.translate(_PERSIAN_DIGITS) if language is Language.FA else text


def chapter_titles(chapters: list[Chapter], language: Language) -> list[str]:
    translator = translator_for(language)
    return [
        chapter.title or translator.t("chapter_label", number=localize_digits(str(index), language))
        for index, chapter in enumerate(chapters, start=1)
    ]


def render_html(story: Story, turns: list[Turn], *, display_name: str | None = None) -> str:
    translator = translator_for(story.language)
    direction = "rtl" if story.language.is_rtl else "ltr"
    chapters = split_chapters(turns)
    titles = chapter_titles(chapters, story.language)
    narrator = narrator_rows(turns)
    words = sum(len(turn.text.split()) for turn in narrator)
    css = _CSS_PATH.read_text(encoding="utf-8")
    if story.language is Language.FA:
        css += _PERSIAN_PAGE_NUMBERS
    body = "\n".join(
        (
            _cover(story, display_name),
            render_title_page(story, translator, display_name),
            _contents(titles, translator),
            *(
                render_chapter(index, chapter, titles[index - 1])
                for index, chapter in enumerate(chapters, start=1)
            ),
            render_back_matter(story, translator, sections=len(narrator), words=words),
        )
    )
    return f"""<!DOCTYPE html>
<html lang="{story.language.value}" dir="{direction}" class="{direction}">
<head>
<meta charset="utf-8">
<title>{html.escape(story.title)}</title>
<style>
{css}
</style>
</head>
<body>
{body}
</body>
</html>
"""


def render_title_page(story: Story, translator: Translator, display_name: str | None) -> str:
    author = display_name or translator.t("app_name")
    created = localize_digits(story.created_at.date().isoformat(), story.language)
    return (
        '<section class="title-page">\n'
        f"<h1>{html.escape(story.title)}</h1>\n"
        f'<p class="genre">{html.escape(genre_label(story.genre, story.language))}</p>\n'
        f'<p class="author">{html.escape(translator.t("export_by"))} {html.escape(author)}</p>\n'
        f'<p class="date">{html.escape(created)}</p>\n'
        "</section>"
    )


def render_chapter(index: int, chapter: Chapter, title: str) -> str:
    inner = f"\n{_SCENE_BREAK}\n".join(_paragraphs(section) for section in chapter.sections)
    return (
        f'<section class="chapter" id="ch{index}">\n'
        f"<h1>{html.escape(title)}</h1>\n{inner}\n</section>"
    )


def render_back_matter(story: Story, translator: Translator, *, sections: int, words: int) -> str:
    language = story.language
    created = localize_digits(story.created_at.date().isoformat(), language)
    updated = localize_digits(story.updated_at.date().isoformat(), language)
    lines = (
        translator.t("story_genre", genre=genre_label(story.genre, language)),
        translator.t("story_turns", turns=localize_digits(str(sections), language)),
        translator.t("story_words", words=localize_digits(str(words), language)),
        translator.t("story_dates", created=created, updated=updated),
    )
    synopsis = f'<p class="synopsis">{html.escape(story.synopsis)}</p>\n' if story.synopsis else ""
    stats = "\n".join(f'<p class="stats">{html.escape(line)}</p>' for line in lines)
    colophon = html.escape(translator.t("export_colophon", date=updated))
    return (
        '<section class="back-matter">\n'
        f"<h1>{html.escape(translator.t('the_end'))}</h1>\n"
        f"{synopsis}{stats}\n"
        f'<p class="colophon">{colophon}</p>\n'
        "</section>"
    )


def _contents(titles: list[str], translator: Translator) -> str:
    items = "\n".join(
        f'<li><a href="#ch{index}">{html.escape(title)}</a></li>'
        for index, title in enumerate(titles, start=1)
    )
    return (
        '<nav class="contents">\n'
        f"<h1>{html.escape(translator.t('contents'))}</h1>\n"
        f"<ol>\n{items}\n</ol>\n"
        "</nav>"
    )


def _cover(story: Story, display_name: str | None) -> str:
    try:
        png = render_cover_png(story, display_name=display_name)
    except (OSError, ValueError):
        # a broken cover must not block the story itself
        logger.warning(
            "cover render failed",
            extra={"event": "cover_failed", "story_id": story.id},
            exc_info=True,
        )
        return ""
    encoded = base64.b64encode(png).decode("ascii")
    return f'<section class="cover"><img src="data:image/png;base64,{encoded}" alt=""></section>'


def _paragraphs(text: str) -> str:
    blocks = [block.strip() for block in text.split("\n\n") if block.strip()]
    return "\n".join(f"<p>{html.escape(block.replace(chr(10), ' '))}</p>" for block in blocks)
