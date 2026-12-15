"""WeasyPrint rendering in a worker thread behind a semaphore; cleanup."""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from destinies.export.html import render_html
from destinies.story.models import Story, Turn

_FONTS_DIR = Path(__file__).resolve().parents[1] / "assets" / "fonts"
_render_semaphore = asyncio.Semaphore(2)


class PdfUnavailableError(Exception):
    """Raised when WeasyPrint cannot render because native libraries are missing."""


def render_pdf_bytes(html_content: str) -> bytes:
    """Render HTML to PDF bytes; synchronous (call in a thread)."""
    try:
        from weasyprint import HTML  # type: ignore[reportMissingTypeStubs]  # no stubs
    except (ImportError, OSError) as exc:
        raise PdfUnavailableError(
            "PDF rendering needs WeasyPrint with its native libraries (Pango, Cairo, GObject); "
            "see https://doc.courtbouillon.org/weasyprint/stable/first_steps.html"
        ) from exc
    try:
        document = HTML(string=html_content, base_url=_FONTS_DIR.as_uri() + "/")
        rendered = document.render()  # type: ignore[reportUnknownMemberType]  # no stubs
        # render to a temp file; always cleaned up
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "story.pdf"
            rendered.write_pdf(target)  # type: ignore[reportUnknownMemberType]  # no stubs
            return target.read_bytes()
    except OSError as exc:
        raise PdfUnavailableError(f"PDF rendering failed: {exc}") from exc


def _render_story_pdf(story: Story, turns: list[Turn], display_name: str | None) -> bytes:
    return render_pdf_bytes(render_html(story, turns, display_name=display_name))


async def render_story_pdf(
    story: Story, turns: list[Turn], *, display_name: str | None = None
) -> bytes:
    """Build the novel HTML (cover included) and the PDF off the event loop."""
    async with _render_semaphore:
        return await asyncio.to_thread(_render_story_pdf, story, turns, display_name)
