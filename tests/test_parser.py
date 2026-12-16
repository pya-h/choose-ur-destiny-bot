import json

from destinies.llm.parser import (
    DestinyMeta,
    MetaParser,
    MetaStatus,
    parse_section,
)

PROSE = "Rain tapped the glass. The key felt heavier than it looked."

META = (
    '{"status":"ongoing","synopsis":"A stranger holds a brass key by the harbour.",'
    '"facts":["the key opens the pier door","the knocks come from below"],'
    '"chapter":null,"reason":null}'
)


def test_parse_section_strips_the_trailer() -> None:
    section = parse_section(f"{PROSE}\n[[DESTINY_META]]\n{META}\n[[/DESTINY_META]]")

    assert section.prose == PROSE
    assert section.had_marker is True
    assert section.meta.status is MetaStatus.ONGOING
    assert section.meta.synopsis.startswith("A stranger")
    assert section.meta.facts == ["the key opens the pier door", "the knocks come from below"]


def test_chunked_stream_never_flashes_the_marker() -> None:
    text = f"{PROSE} [[DESTINY_META]] {META} [[/DESTINY_META]] tail prose"
    parser = MetaParser()
    shown: list[str] = []
    for index in range(0, len(text), 5):
        shown.append(parser.feed(text[index : index + 5]))
    section = parser.finalize()

    visible = "".join(shown)
    assert "DESTINY_META" not in visible
    assert "status" not in visible
    assert "tail prose" not in visible
    assert visible.startswith(PROSE)
    assert section.prose.startswith(PROSE)


def test_marker_split_across_chunks_is_detected() -> None:
    parser = MetaParser()
    first = parser.feed("Hello [[DESTINY_ME")
    second = parser.feed("TA]]" + META + "[[/DESTINY_META]]")

    assert "DESTINY_ME" not in first + second
    assert parser.finalize().meta.status is MetaStatus.ONGOING


def test_trailing_comma_and_code_fence_are_repaired() -> None:
    raw = '```json\n{"status":"ended","facts":["one",],"reason":"the end",}\n```'
    section = parse_section(f"{PROSE}\n[[DESTINY_META]]\n{raw}\n[[/DESTINY_META]]")

    assert section.meta.status is MetaStatus.ENDED
    assert section.meta.facts == ["one"]
    assert section.meta.reason == "the end"


def test_malformed_meta_falls_back_to_ongoing_and_keeps_prose() -> None:
    section = parse_section(f"{PROSE}\n[[DESTINY_META]]\n{{not json}}\n[[/DESTINY_META]]")

    assert section.prose == PROSE
    assert section.meta == DestinyMeta()


def test_missing_meta_keeps_all_prose() -> None:
    section = parse_section(PROSE)

    assert section.had_marker is False
    assert section.prose == PROSE
    assert section.meta.status is MetaStatus.ONGOING


def test_invalid_and_game_over_statuses() -> None:
    invalid = parse_section(
        'Wait. [[DESTINY_META]] {"status":"invalid","reason":"no"} [[/DESTINY_META]]'
    )
    game_over = parse_section('Dark. [[DESTINY_META]] {"status":"game_over"} [[/DESTINY_META]]')

    assert invalid.meta.status is MetaStatus.INVALID
    assert game_over.meta.status is MetaStatus.GAME_OVER


def test_facts_and_text_fields_are_capped() -> None:
    facts = [f"fact {index}" for index in range(9)]
    raw = json.dumps({"status": "ongoing", "facts": facts, "synopsis": "x" * 3_000})
    meta = parse_section(f"P. [[DESTINY_META]] {raw} [[/DESTINY_META]]").meta

    assert len(meta.facts) == 5
    assert len(meta.synopsis) <= 2_000


def test_title_is_parsed_and_capped() -> None:
    raw = json.dumps({"status": "ongoing", "title": "T" * 120})
    meta = parse_section(f"P. [[DESTINY_META]] {raw} [[/DESTINY_META]]").meta

    assert meta.title == "T" * 80
    blank = parse_section('P. [[DESTINY_META]] {"title":"   "} [[/DESTINY_META]]').meta
    assert blank.title is None


def test_marker_variants_are_hidden_and_parsed() -> None:
    parser = MetaParser()
    visible = "".join(
        parser.feed(chunk)
        for chunk in (
            "The door opens. [",
            "[ destiny_meta ",
            "]]",
            '{"status":"ended"}[[/DESTINY_META]]',
        )
    )
    section = parser.finalize()

    assert "[" not in visible
    assert section.prose == "The door opens."
    assert section.meta.status is MetaStatus.ENDED


def test_a_lone_bracket_in_prose_is_not_held_forever() -> None:
    parser = MetaParser()
    visible = parser.feed("She wrote [redacted] in the margin and left.")

    assert visible == "She wrote [redacted] in the margin and left."
