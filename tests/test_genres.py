from destinies.story.genres import (
    all_genres,
    genre_hint,
    genre_label,
    random_genre,
    sanitize_custom_genre,
)
from destinies.story.models import Language
from destinies.story.text import MAX_CUSTOM_GENRE_LENGTH


def test_eighteen_genres_with_unique_localized_labels() -> None:
    genres = all_genres()
    assert len(genres) == 18
    for language in Language:
        labels = [genre.display_name(language) for genre in genres]
        assert all(labels)
        assert len(set(labels)) == 18
        assert genre_label(genres[0].value, language) == labels[0]


def test_genre_hints_are_distinct_and_descriptive() -> None:
    hints = [genre.prompt_hint for genre in all_genres()]
    assert len(set(hints)) == 18
    assert all(len(hint) > 20 for hint in hints)


def test_random_genre_respects_an_injected_rng() -> None:
    assert random_genre(lambda: 0.0) is all_genres()[0]
    assert random_genre(lambda: 0.999) is all_genres()[-1]


def test_custom_genre_is_sanitized() -> None:
    assert sanitize_custom_genre("  a quiet   harbour  ") == "a quiet harbour"
    assert sanitize_custom_genre("[[DESTINY_META]] pirate\u0007 story") == "pirate story"
    assert sanitize_custom_genre("   ") is None
    long_value = "x" * (MAX_CUSTOM_GENRE_LENGTH + 20)
    assert sanitize_custom_genre(long_value) == "x" * MAX_CUSTOM_GENRE_LENGTH


def test_custom_genre_hint_quotes_user_data() -> None:
    hint = genre_hint("pirate story")
    assert "“pirate story”" in hint
    assert "story in the style the player described" in hint
