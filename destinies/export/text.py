"""Markdown and plain-text reconstruction from narrator rows."""

from __future__ import annotations

from destinies.bot.i18n import translator_for
from destinies.export.html import chapter_titles, split_chapters
from destinies.story.genres import genre_label
from destinies.story.models import Story, Turn

_SCENE_BREAK = "\n\n* * *\n\n"


def render_markdown(story: Story, turns: list[Turn], *, display_name: str | None = None) -> str:
    translator = translator_for(story.language)
    chapters = split_chapters(turns)
    titles = chapter_titles(chapters, story.language)
    byline = f"*{genre_label(story.genre, story.language)}*"
    if display_name:
        byline += f" · {translator.t('export_by')} {display_name}"
    parts = [f"# {story.title}", "", byline, ""]
    if story.synopsis:
        parts.extend([f"> {story.synopsis}", ""])
    for title, chapter in zip(titles, chapters, strict=True):
        parts.extend([f"## {title}", "", _SCENE_BREAK.join(chapter.sections), ""])
    parts.extend(["---", "", f"**{translator.t('the_end')}**", ""])
    return "\n".join(parts).strip() + "\n"


def render_txt(story: Story, turns: list[Turn], *, display_name: str | None = None) -> str:
    translator = translator_for(story.language)
    chapters = split_chapters(turns)
    titles = chapter_titles(chapters, story.language)
    header = [story.title]
    if display_name:
        header.append(f"{translator.t('export_by')} {display_name}")
    if story.synopsis:
        header.extend(["", story.synopsis])
    blocks = ["\n".join(header)]
    blocks.extend(
        f"{title}\n\n{_SCENE_BREAK.join(chapter.sections)}"
        for title, chapter in zip(titles, chapters, strict=True)
    )
    blocks.append(translator.t("the_end"))
    return "\n\n".join(blocks).strip() + "\n"
