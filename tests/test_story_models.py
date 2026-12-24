import pytest

from destinies.story.models import (
    POV,
    Difficulty,
    Language,
    ProviderModel,
    SectionLength,
    StoryStatus,
    Tone,
    UserPreferences,
)


def test_language_metadata() -> None:
    assert Language.FA.is_rtl is True
    assert Language.FA.native_name == "فارسی"
    assert Language.EN.is_rtl is False
    assert [language.value for language in Language] == ["en", "fa", "nl", "es", "de", "fr"]


def test_section_length_ranges() -> None:
    assert SectionLength.SHORT.word_range == (120, 220)
    assert SectionLength.BALANCED.word_range == (220, 350)
    assert SectionLength.LONG.word_range == (350, 500)
    assert SectionLength.FLASH.word_range == (40, 120)
    assert SectionLength.SHORT.prompt_hint == "120-220 words"
    assert SectionLength.FLASH.prompt_hint == "40-120 words"


def test_story_status_finished() -> None:
    assert StoryStatus.ACTIVE.is_finished is False
    assert StoryStatus.ENDED.is_finished is True
    assert StoryStatus.GAME_OVER.is_finished is True
    assert StoryStatus.ABANDONED.is_finished is True


def test_provider_model_round_trip() -> None:
    ref = ProviderModel.parse("ollama:qwen3.5:9b")

    assert ref.provider == "ollama"
    assert ref.model == "qwen3.5:9b"
    assert str(ref) == "ollama:qwen3.5:9b"
    assert ProviderModel.parse(str(ref)) == ref


@pytest.mark.parametrize("value", ["gemini", ":model", "provider:", ""])
def test_provider_model_rejects_malformed_input(value: str) -> None:
    with pytest.raises(ValueError, match="provider:model"):
        ProviderModel.parse(value)


def test_preferences_require_both_model_fields() -> None:
    with pytest.raises(ValueError, match="together"):
        UserPreferences(preferred_provider="gemini")

    preferences = UserPreferences(preferred_provider="gemini", preferred_model="flash")
    assert preferences.preferred == ProviderModel("gemini", "flash")
    assert UserPreferences().preferred is None


def test_enum_values_match_schema() -> None:
    assert [pov.value for pov in POV] == ["first", "third"]
    assert [tone.value for tone in Tone] == [
        "balanced",
        "cinematic",
        "dark",
        "light",
        "mysterious",
        "epic",
        "friendly",
        "conversational",
        "literary",
        "romantic",
        "satirical",
        "surreal",
    ]
    assert [difficulty.value for difficulty in Difficulty] == ["gentle", "balanced", "brutal"]
