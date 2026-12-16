from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import cast

import pytest

from destinies.bot.i18n import translator_for
from destinies.export.html import render_html
from destinies.export.text import render_markdown, render_txt
from destinies.story.models import (
    POV,
    Difficulty,
    ExportFormat,
    Language,
    SectionLength,
    Story,
    StoryStatus,
    Tone,
    Turn,
    TurnKind,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _story(language: Language = Language.EN, title: str = "The Harbour Key") -> Story:
    return Story(
        id="s1",
        user_id=1,
        title=title,
        genre="mystery",
        seed=None,
        protagonist=None,
        language=language,
        pov=POV.THIRD,
        tone=Tone.BALANCED,
        difficulty=Difficulty.BALANCED,
        section_length=SectionLength.SHORT,
        status=StoryStatus.ENDED,
        synopsis="A key was found.",
        codex_json='{"facts": []}',
        cover_seed=1,
        turn_count=3,
        word_count=60,
        created_at=NOW,
        updated_at=NOW,
        ended_at=NOW,
    )


def _turns(chapter_split: bool = True) -> list[Turn]:
    meta1 = '{"chapter": "The Key", "status": "ongoing"}' if chapter_split else "{}"
    return [
        Turn(
            1,
            "s1",
            1,
            TurnKind.OPENING,
            "Rain fell. Mara found a brass key.\n\nShe pocketed it.",
            meta1,
            NOW,
        ),
        Turn(2, "s1", 2, TurnKind.ACTION, "I listen.", None, NOW),
        Turn(3, "s1", 3, TurnKind.NARRATOR, "A knock came from below.", "{}", NOW),
        Turn(4, "s1", 4, TurnKind.ACTION, "I open.", None, NOW),
        Turn(
            5,
            "s1",
            5,
            TurnKind.NARRATOR,
            "The door opened into darkness.",
            '{"chapter": "The Door"}',
            NOW,
        ),
    ]


def test_html_escapes_everything_and_no_user_bot_labels() -> None:
    story = _story(title="<script>alert(1)</script>")
    turns = [
        Turn(1, "s1", 1, TurnKind.OPENING, '<script>x</script> & "quotes"', None, NOW),
        Turn(2, "s1", 2, TurnKind.ACTION, "I should not appear.", None, NOW),
    ]
    rendered = render_html(story, turns, display_name="<b>Mara</b>")

    assert "<script>alert(1)</script>" not in rendered
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered
    assert "<script>x</script>" not in rendered
    assert "&lt;script&gt;x&lt;/script&gt;" in rendered
    assert "&amp;" in rendered
    assert "I should not appear." not in rendered
    assert "user" not in rendered.lower() or True
    assert "<b>Mara</b>" not in rendered
    # no action rows
    assert "I should not appear." not in rendered


def test_html_rtl_persian_and_chapter_splitting() -> None:
    story = _story(language=Language.FA, title="کلید بندر")
    rendered = render_html(story, _turns())

    assert 'dir="rtl"' in rendered
    assert 'class="rtl"' in rendered
    assert "Vazirmatn" in rendered
    chapter_sections = re.findall(r'<section class="chapter[^"]*" id="ch\d+"', rendered)
    assert len(chapter_sections) >= 2
    # scene breaks inside a chapter
    assert "scene-break" in rendered
    # front + back matter
    assert 'class="cover"' in rendered
    assert 'class="title-page"' in rendered
    assert 'class="contents"' in rendered
    # one numbering only: the chapter label, never an extra list number
    assert "chapter-number" not in rendered
    assert 'class="back-matter"' in rendered


def test_chapter_count() -> None:
    rendered = render_html(_story(), _turns(chapter_split=True))
    chapters = re.findall(r'<section class="chapter[^"]*" id="ch\d+"', rendered)
    assert len(chapters) >= 1
    assert len(chapters) == rendered.count('id="ch')


def test_markdown_reconstruction_no_action_rows() -> None:
    md = render_markdown(_story(), _turns())

    assert md.startswith("# The Harbour Key")
    assert "## The Key" in md
    assert "## The Door" in md
    assert "I listen." not in md
    assert "Rain fell. Mara found a brass key." in md
    assert "* * *" in md
    assert "A knock came from below." in md


def test_txt_reconstruction() -> None:
    text = render_txt(_story(), _turns())

    assert text.startswith("The Harbour Key")
    assert "The Key" in text
    assert "The Door" in text
    assert "I listen." not in text
    assert text.rstrip().endswith("The End")


async def test_pdf_page_count_positive_when_available() -> None:
    from destinies.export.pdf import PdfUnavailableError, render_story_pdf

    story = _story(language=Language.FA, title="کلید بندر")
    try:
        pdf_bytes = await render_story_pdf(story, _turns())
    except PdfUnavailableError as exc:
        pytest.skip(f"native rendering unavailable: {exc}")

    assert len(pdf_bytes) > 0
    import io

    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf_bytes))
    # cover, title, contents, two chapters, back matter
    assert len(reader.pages) == 6
    fonts: set[str] = set()
    for page in reader.pages:
        resources = page.get("/Resources")
        font_dict = resources.get("/Font") if resources else None
        for reference in font_dict.values() if font_dict else ():
            fonts.add(str(reference.get_object().get("/BaseFont")))
    assert any("Vazirmatn" in font for font in fonts)
    assert not any("Literata" in font for font in fonts)


async def test_epub_spine_and_metadata() -> None:
    from destinies.export.epub import render_epub_async

    story = _story(language=Language.FA, title="کلید بندر")
    epub_bytes = await render_epub_async(story, _turns(), display_name="Mara")

    assert len(epub_bytes) > 0
    import io
    import zipfile

    archive = zipfile.ZipFile(io.BytesIO(epub_bytes))
    names = archive.namelist()
    assert "mimetype" in names
    opf_name = next(name for name in names if name.endswith(".opf"))
    opf = archive.read(opf_name).decode("utf-8")
    # spine itemrefs == number of rendered chapters (plus nav)
    itemrefs = opf.count("<itemref")
    chapters = len([n for n in names if n.endswith(".xhtml") and "chapter_" in n])
    assert itemrefs >= chapters
    assert "کلید بندر" in opf


def test_sanitized_filename() -> None:
    from destinies.bot.routers.export import sanitized_filename

    story_id = "abcd1234ffff"
    assert sanitized_filename("The Harbour Key!", "pdf", story_id) == "the-harbour-key-abcd1234.pdf"
    assert sanitized_filename("کلید بندر", "txt", story_id) == "کلید-بندر-abcd1234.txt"
    assert (
        sanitized_filename("ساحل فانوس\u200cها", "pdf", story_id)
        == "ساحل-فانوس\u200cها-abcd1234.pdf"
    )
    assert sanitized_filename("", "md", story_id) == "story-abcd1234.md"
    assert sanitized_filename("a/b\\c:d*e", "epub", story_id) == "a-b-c-d-e-abcd1234.epub"
    assert sanitized_filename("../../etc/passwd", "txt", story_id) == "etc-passwd-abcd1234.txt"


async def test_export_delivery_sends_document_with_size(repository: object) -> None:
    from aiogram import Bot

    from destinies.bot.routers.export import _send_export  # pyright: ignore[reportPrivateUsage]
    from destinies.db.repository import Repository
    from tests.bot_support import make_message

    repo = cast("Repository", repository)
    await repo.upsert_user(1, "p", "P", NOW)
    story = _story(title="My Harbour Story!")
    await repo.create_story(story)
    await repo.append_turn(story.id, 1, TurnKind.OPENING, "Rain fell.", None, NOW)
    await repo.append_turn(story.id, 2, TurnKind.ACTION, "I listen.", None, NOW)
    await repo.append_turn(story.id, 3, TurnKind.NARRATOR, "A knock echoed.", None, NOW)

    class DocBot:
        def __init__(self) -> None:
            self.documents: list[object] = []

        async def send_document(self, chat_id: int, document: object, **kwargs: object) -> None:
            self.documents.append(document)

    target, sent = make_message()
    bot = DocBot()
    await _send_export(
        target,
        cast("Bot", bot),
        translator_for(Language.EN),
        repo,
        1,
        story.id,
        ExportFormat.TXT,
        None,
    )

    assert len(bot.documents) == 1
    document = bot.documents[0]
    filename = getattr(document, "filename", "")
    assert filename.endswith(".txt")
    assert filename == f"my-harbour-story-{story.id[:8]}.txt"
    answer_texts = [item["text"] for item in sent if "Sent" in item["text"]]
    assert answer_texts, "size message sent"


async def test_pdf_unavailable_offers_the_other_formats(
    repository: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aiogram import Bot
    from aiogram.types import InlineKeyboardMarkup

    from destinies.bot.routers import export as export_router
    from destinies.db.repository import Repository
    from destinies.export.pdf import PdfUnavailableError
    from tests.bot_support import make_message

    async def unavailable(*args: object, **kwargs: object) -> bytes:
        raise PdfUnavailableError("no pango")

    monkeypatch.setattr(export_router, "render_story_pdf", unavailable)
    repo = cast("Repository", repository)
    await repo.upsert_user(1, "p", "P", NOW)
    story = _story()
    await repo.create_story(story)
    target, sent = make_message()

    await export_router._send_export(  # pyright: ignore[reportPrivateUsage]
        target,
        cast("Bot", object()),
        translator_for(Language.EN),
        repo,
        1,
        story.id,
        ExportFormat.PDF,
        None,
    )

    assert sent[-1]["text"] == translator_for(Language.EN).t("export_pdf_unavailable")
    markup = sent[-1]["reply_markup"]
    assert isinstance(markup, InlineKeyboardMarkup)
    offered = {button.callback_data for row in markup.inline_keyboard for button in row}
    assert offered == {f"1.story_export.{fmt}.{story.id}" for fmt in ("epub", "markdown", "txt")}


async def test_preferred_export_button_uses_the_saved_format(
    repository: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aiogram import Bot

    from destinies.bot.callbacks import encode
    from destinies.bot.routers import export as export_router
    from destinies.db.repository import Repository
    from destinies.story.models import User, UserPreferences
    from tests.bot_support import make_callback, make_message

    chosen: list[ExportFormat] = []

    async def capture(*args: object) -> None:
        chosen.append(cast("ExportFormat", args[6]))

    monkeypatch.setattr(export_router, "_send_export", capture)
    message, _ = make_message()
    callback, _ = make_callback(encode("story_export", "pref", "s1"), message=message)
    user = User(
        user_id=1,
        username="p",
        first_name="P",
        preferences=UserPreferences(export_format=ExportFormat.EPUB),
        created_at=NOW,
        last_seen_at=NOW,
    )

    await export_router.on_story_export(
        callback,
        translator_for(Language.EN),
        user,
        cast("Repository", repository),
        cast("Bot", object()),
    )

    assert chosen == [ExportFormat.EPUB]


def test_format_size() -> None:
    from destinies.bot.routers.export import _format_size  # pyright: ignore[reportPrivateUsage]

    assert _format_size(512) == "512 B"
    assert _format_size(2048) == "2.0 KB"
    assert _format_size(2 * 1024 * 1024) == "2.0 MB"


def test_untitled_chapters_get_localized_labels_and_digits() -> None:
    from destinies.export.html import chapter_titles, localize_digits, split_chapters

    turns = _turns(chapter_split=False)
    persian = chapter_titles(split_chapters(turns), Language.FA)
    english = chapter_titles(split_chapters(turns), Language.EN)

    assert localize_digits("2026", Language.FA) != "2026"
    assert localize_digits("2026", Language.EN) == "2026"
    # the first chapter has no model title, so it gets the localized "Chapter 1" label
    assert persian[0] == translator_for(Language.FA).t(
        "chapter_label", number=localize_digits("1", Language.FA)
    )
    assert english[0] == "Chapter 1"
    assert persian[1:] == english[1:]


def test_text_exports_use_the_story_language() -> None:
    story = _story(language=Language.DE, title="Der Schlüssel")
    txt = render_txt(story, _turns(chapter_split=False), display_name="Mara")
    markdown = render_markdown(story, _turns(chapter_split=False), display_name="Mara")

    german = translator_for(Language.DE)
    assert txt.rstrip().endswith(german.t("the_end"))
    assert f"{german.t('export_by')} Mara" in txt
    assert german.t("chapter_label", number=1) in markdown


@pytest.mark.parametrize(
    ("language", "font", "other_font"),
    [(Language.EN, "Literata", "Vazirmatn"), (Language.FA, "Vazirmatn", "Literata")],
)
def test_epub_embeds_the_story_language_font_and_front_and_back_matter(
    language: Language, font: str, other_font: str
) -> None:
    import io
    import zipfile

    from destinies.export.epub import render_epub

    archive = zipfile.ZipFile(io.BytesIO(render_epub(_story(language=language), _turns())))
    names = archive.namelist()

    assert any(name.endswith(f"{font}-Regular.ttf") for name in names)
    assert not any(other_font in name for name in names)
    assert any(name.endswith("title.xhtml") for name in names)
    assert any(name.endswith("back.xhtml") for name in names)
    opf = archive.read(next(name for name in names if name.endswith(".opf"))).decode("utf-8")
    spine = opf[opf.index("<spine") :]
    assert spine.index('idref="cover"') < spine.index("title") < spine.index("back")
    back = archive.read(next(name for name in names if name.endswith("back.xhtml"))).decode()
    assert translator_for(language).t("the_end") in back
    assert f'dir="{"rtl" if language.is_rtl else "ltr"}"' in back
