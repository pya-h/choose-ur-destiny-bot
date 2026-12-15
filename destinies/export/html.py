"""Story -> novel HTML; everything user-provided is escaped."""

from __future__ import annotations

import base64
import html
import logging
from dataclasses import dataclass, field
from pathlib import Path

from destinies.bot.i18n import translator_for
from destinies.export.cover import render_cover_png
from destinies.story.context import meta_from_json
from destinies.story.genres import genre_label
from destinies.story.models import Story, Turn, TurnKind

logger = logging.getLogger(__name__)

_NARRATOR_KINDS = {TurnKind.NARRATOR, TurnKind.OPENING}
_ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"
_CSS_PATH = _ASSETS_DIR / "templates" / "novel.css"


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


def _paragraphs(text: str) -> str:
    blocks = [block.strip() for block in text.split("\n\n") if block.strip()]
    if not blocks:
        blocks = [text.strip()] if text.strip() else []
    return "\n".join(f"<p>{_inline(block)}</p>" for block in blocks if block)


def _inline(text: str) -> str:
    return html.escape(text.replace("\n", " "))


def render_html(story: Story, turns: list[Turn], *, display_name: str | None = None) -> str:
    translator = translator_for(story.language)
    rtl = story.language.is_rtl
    direction = "rtl" if rtl else "ltr"
    chapters = split_chapters(turns)
    narrator = narrator_rows(turns)
    word_count = sum(len(turn.text.split()) for turn in narrator)
    title = html.escape(story.title)
    genre = html.escape(genre_label(story.genre, story.language))
    author = html.escape(display_name or translator.t("app_name"))
    synopsis = html.escape(story.synopsis)
    css = _CSS_PATH.read_text(encoding="utf-8") if _CSS_PATH.exists() else ""

    cover_image_html = _cover_image(story, display_name)

    chapter_titles = [
        chapter.title or translator.t("chapter_label", number=index)
        for index, chapter in enumerate(chapters, start=1)
    ]
    toc_entries = "\n".join(
        f'<li><a href="#ch{index}"><span class="chapter-number">{index}.</span>'
        f"{html.escape(title_text)}</a></li>"
        for index, title_text in enumerate(chapter_titles, start=1)
    )
    chapter_blocks = "\n".join(
        render_chapter(index, chapter, chapter_titles[index - 1])
        for index, chapter in enumerate(chapters, start=1)
    )

    return f"""<!DOCTYPE html>
<html lang="{story.language.value}" dir="{direction}" class="{direction}">
<head>
<meta charset="utf-8">
<title>{title}</title>
<style>
{css}
</style>
</head>
<body>
<section class="cover">
  {cover_image_html}
  <h1>{title}</h1>
  <p class="genre">{genre}</p>
  <p class="author">{html.escape(translator.t("export_by"))} {author}</p>
</section>
<section class="toc title-page">
  <h1>{html.escape(translator.t("contents"))}</h1>
  <ol>{toc_entries}</ol>
</section>
{chapter_blocks}
<section class="back-matter">
  <h1>{html.escape(translator.t("the_end"))}</h1>
  {f"<p>{synopsis}</p>" if synopsis else ""}
  <p class="stats">{html.escape(translator.t("story_turns", turns=len(narrator)))}</p>
  <p class="stats">{html.escape(translator.t("story_words", words=word_count))}</p>
</section>
</body>
</html>
"""


def _cover_image(story: Story, display_name: str | None) -> str:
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
    return f'<img class="cover-image" src="data:image/png;base64,{encoded}" alt="">'


def render_chapter(index: int, chapter: Chapter, title: str) -> str:
    heading = html.escape(title)
    inner = '\n<hr class="scene-break">\n'.join(
        _paragraphs(section) for section in chapter.sections
    )
    return (
        f'<section class="chapter{" first" if index == 1 else ""}" id="ch{index}">\n'
        f"<h1>{heading}</h1>\n{inner}\n</section>"
    )
