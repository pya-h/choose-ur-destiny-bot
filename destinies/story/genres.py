"""Genre catalogue, localized labels and prompt hints."""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping
from enum import StrEnum

from destinies.story.models import Language
from destinies.story.text import MAX_CUSTOM_GENRE_LENGTH, clean_user_text


class Genre(StrEnum):
    FANTASY = "fantasy"
    SCIENCE_FICTION = "science_fiction"
    MYSTERY = "mystery"
    HORROR = "horror"
    HISTORICAL = "historical"
    ROMANCE = "romance"
    ADVENTURE = "adventure"
    CYBERPUNK = "cyberpunk"
    WESTERN = "western"
    SUPERNATURAL = "supernatural"
    COMEDY = "comedy"
    LITERARY = "literary"
    THRILLER = "thriller"
    DYSTOPIAN = "dystopian"
    SLICE_OF_LIFE = "slice_of_life"
    FAIRY_TALE = "fairy_tale"
    STEAMPUNK = "steampunk"
    POST_APOCALYPTIC = "post_apocalyptic"

    @property
    def prompt_hint(self) -> str:
        return _PROMPT_HINTS[self]

    def display_name(self, language: Language) -> str:
        return _DISPLAY_NAMES[language][self]


_PROMPT_HINTS: Mapping[Genre, str] = {
    Genre.FANTASY: "wide-eyed fantasy: magic, myth and invented worlds",
    Genre.SCIENCE_FICTION: "speculative science, future technology and its consequences",
    Genre.MYSTERY: "a puzzle to solve: clues, secrets and an earned reveal",
    Genre.HORROR: "dread and tension; fear and the uncanny are central",
    Genre.HISTORICAL: "a grounded historical era with convincing period detail",
    Genre.ROMANCE: "relationships, longing and emotional stakes at the centre",
    Genre.ADVENTURE: "travel, danger and discovery drive the plot",
    Genre.CYBERPUNK: "high tech and low life: corporate power and neon cities",
    Genre.WESTERN: "frontier justice, dust and survival",
    Genre.SUPERNATURAL: "ghosts, curses and forces beyond the ordinary",
    Genre.COMEDY: "warm humour, wit and careful comic timing",
    Genre.LITERARY: "quiet, character-driven realism with lyrical prose",
    Genre.THRILLER: "mounting suspense, urgent stakes and twists that feel earned",
    Genre.DYSTOPIAN: "a repressive future society and the cost of resisting it",
    Genre.SLICE_OF_LIFE: "ordinary days, small choices and quiet human connections",
    Genre.FAIRY_TALE: "timeless wonder, moral tests and enchanted logic with a fresh edge",
    Genre.STEAMPUNK: "brass gears, airships and industrial magic in an alternate age",
    Genre.POST_APOCALYPTIC: "survival, scavenging and rebuilding after a fallen world",
}

_DISPLAY_NAMES: Mapping[Language, Mapping[Genre, str]] = {
    Language.EN: {
        Genre.FANTASY: "Fantasy",
        Genre.SCIENCE_FICTION: "Science fiction",
        Genre.MYSTERY: "Mystery",
        Genre.HORROR: "Horror",
        Genre.HISTORICAL: "Historical",
        Genre.ROMANCE: "Romance",
        Genre.ADVENTURE: "Adventure",
        Genre.CYBERPUNK: "Cyberpunk",
        Genre.WESTERN: "Western",
        Genre.SUPERNATURAL: "Supernatural",
        Genre.COMEDY: "Comedy",
        Genre.LITERARY: "Literary",
        Genre.THRILLER: "Thriller",
        Genre.DYSTOPIAN: "Dystopian",
        Genre.SLICE_OF_LIFE: "Slice of life",
        Genre.FAIRY_TALE: "Fairy tale",
        Genre.STEAMPUNK: "Steampunk",
        Genre.POST_APOCALYPTIC: "Post-apocalyptic",
    },
    Language.FA: {
        Genre.FANTASY: "فانتزی",
        Genre.SCIENCE_FICTION: "علمی تخیلی",
        Genre.MYSTERY: "معمایی",
        Genre.HORROR: "ترسناک",
        Genre.HISTORICAL: "تاریخی",
        Genre.ROMANCE: "عاشقانه",
        Genre.ADVENTURE: "ماجراجویی",
        Genre.CYBERPUNK: "سایبرپانک",
        Genre.WESTERN: "وسترن",
        Genre.SUPERNATURAL: "ماوراء طبیعی",
        Genre.COMEDY: "کمدی",
        Genre.LITERARY: "ادبی",
        Genre.THRILLER: "دلهره‌آور",
        Genre.DYSTOPIAN: "دیستوپیایی",
        Genre.SLICE_OF_LIFE: "برشی از زندگی",
        Genre.FAIRY_TALE: "قصه‌ی پریان",
        Genre.STEAMPUNK: "استیم‌پانک",
        Genre.POST_APOCALYPTIC: "آخرالزمانی",
    },
    Language.NL: {
        Genre.FANTASY: "Fantasy",
        Genre.SCIENCE_FICTION: "Sciencefiction",
        Genre.MYSTERY: "Mysterie",
        Genre.HORROR: "Horror",
        Genre.HISTORICAL: "Historisch",
        Genre.ROMANCE: "Romance",
        Genre.ADVENTURE: "Avontuur",
        Genre.CYBERPUNK: "Cyberpunk",
        Genre.WESTERN: "Western",
        Genre.SUPERNATURAL: "Bovennatuurlijk",
        Genre.COMEDY: "Komedie",
        Genre.LITERARY: "Literair",
        Genre.THRILLER: "Thriller",
        Genre.DYSTOPIAN: "Dystopisch",
        Genre.SLICE_OF_LIFE: "Slice of life",
        Genre.FAIRY_TALE: "Sprookje",
        Genre.STEAMPUNK: "Steampunk",
        Genre.POST_APOCALYPTIC: "Post-apocalyptisch",
    },
    Language.ES: {
        Genre.FANTASY: "Fantasía",
        Genre.SCIENCE_FICTION: "Ciencia ficción",
        Genre.MYSTERY: "Misterio",
        Genre.HORROR: "Terror",
        Genre.HISTORICAL: "Histórico",
        Genre.ROMANCE: "Romance",
        Genre.ADVENTURE: "Aventura",
        Genre.CYBERPUNK: "Ciberpunk",
        Genre.WESTERN: "Western",
        Genre.SUPERNATURAL: "Sobrenatural",
        Genre.COMEDY: "Comedia",
        Genre.LITERARY: "Literario",
        Genre.THRILLER: "Thriller",
        Genre.DYSTOPIAN: "Distopía",
        Genre.SLICE_OF_LIFE: "Vida cotidiana",
        Genre.FAIRY_TALE: "Cuento de hadas",
        Genre.STEAMPUNK: "Steampunk",
        Genre.POST_APOCALYPTIC: "Post-apocalíptico",
    },
    Language.DE: {
        Genre.FANTASY: "Fantasy",
        Genre.SCIENCE_FICTION: "Science-Fiction",
        Genre.MYSTERY: "Krimi",
        Genre.HORROR: "Horror",
        Genre.HISTORICAL: "Historisch",
        Genre.ROMANCE: "Romanze",
        Genre.ADVENTURE: "Abenteuer",
        Genre.CYBERPUNK: "Cyberpunk",
        Genre.WESTERN: "Western",
        Genre.SUPERNATURAL: "Übernatürlich",
        Genre.COMEDY: "Komödie",
        Genre.LITERARY: "Literarisch",
        Genre.THRILLER: "Thriller",
        Genre.DYSTOPIAN: "Dystopie",
        Genre.SLICE_OF_LIFE: "Alltagsgeschichte",
        Genre.FAIRY_TALE: "Märchen",
        Genre.STEAMPUNK: "Steampunk",
        Genre.POST_APOCALYPTIC: "Postapokalyptisch",
    },
    Language.FR: {
        Genre.FANTASY: "Fantasy",
        Genre.SCIENCE_FICTION: "Science-fiction",
        Genre.MYSTERY: "Mystère",
        Genre.HORROR: "Horreur",
        Genre.HISTORICAL: "Historique",
        Genre.ROMANCE: "Romance",
        Genre.ADVENTURE: "Aventure",
        Genre.CYBERPUNK: "Cyberpunk",
        Genre.WESTERN: "Western",
        Genre.SUPERNATURAL: "Surnaturel",
        Genre.COMEDY: "Comédie",
        Genre.LITERARY: "Littéraire",
        Genre.THRILLER: "Thriller",
        Genre.DYSTOPIAN: "Dystopie",
        Genre.SLICE_OF_LIFE: "Tranche de vie",
        Genre.FAIRY_TALE: "Conte de fées",
        Genre.STEAMPUNK: "Steampunk",
        Genre.POST_APOCALYPTIC: "Post-apocalyptique",
    },
}


def all_genres() -> tuple[Genre, ...]:
    return tuple(Genre)


def random_genre(rng: Callable[[], float] | None = None) -> Genre:
    choice = rng or random.random
    position = int(choice() * len(Genre))
    return list(Genre)[max(0, min(len(Genre) - 1, position))]


def sanitize_custom_genre(value: str) -> str | None:
    """Return a safe stored value for a user-supplied genre, or None if it is empty."""
    cleaned = clean_user_text(value, MAX_CUSTOM_GENRE_LENGTH)
    return cleaned or None


def genre_hint(value: str) -> str:
    """Build the prompt description for a stored genre value (built-in or custom)."""
    try:
        return Genre(value).prompt_hint
    except ValueError:
        return f"a {_quote_data(value)} story in the style the player described"


def genre_label(value: str, language: Language) -> str:
    """Localized label for a built-in genre; custom values are shown as stored."""
    try:
        return Genre(value).display_name(language)
    except ValueError:
        return value


def _quote_data(value: str) -> str:
    cleaned = clean_user_text(value, MAX_CUSTOM_GENRE_LENGTH)
    return f"“{cleaned}”" if cleaned else "unspecified"
