import json
from pathlib import Path

from destinies.bot.i18n import available_keys, translator_for
from destinies.story.models import Language

I18N_DIR = Path(__file__).resolve().parents[1] / "destinies" / "assets" / "i18n"
LANGUAGES = [language.value for language in Language]


def test_i18n_key_parity_across_all_languages() -> None:
    key_sets = {
        lang: set(json.loads((I18N_DIR / f"{lang}.json").read_text(encoding="utf-8")))
        for lang in LANGUAGES
    }
    reference = key_sets["en"]
    assert reference == available_keys()
    for lang, keys in key_sets.items():
        assert keys == reference, f"{lang} key mismatch: {keys ^ reference}"


def test_translation_renders_params_and_falls_back_to_english() -> None:
    tr = translator_for(Language.FA)
    assert tr.t("welcome_back", name="Mara") == translator_for(Language.FA).t(
        "welcome_back", name="Mara"
    )
    assert tr.t("welcome_back", name="Mara").startswith("خوش برگشتی")
    assert tr.t("welcome_back", name="Mara").find("Mara") >= 0
    assert tr.t("no_such_key") == "no_such_key"
    assert tr.t("bad_param_placeholder") == translator_for(Language.EN).t("bad_param_placeholder")
    missing = tr.t("welcome_back")
    assert missing  # missing param renders template harmlessly


def test_rtl_flag() -> None:
    assert translator_for(Language.FA).rtl is True
    assert translator_for(Language.FA).direction == "rtl"
    assert translator_for(Language.EN).rtl is False
    assert translator_for(Language.EN).direction == "ltr"
