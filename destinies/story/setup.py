"""Random story setup helpers shared by the bot flows."""

from __future__ import annotations

import random
from dataclasses import dataclass

from destinies.story.genres import all_genres
from destinies.story.models import POV, Difficulty, SectionLength, Tone

# short curated premises; random can seed the prompt without committing the player
RANDOM_PREMISES: tuple[str, ...] = (
    "A letter arrives that seems to be addressed to your childhood self.",
    "A map appears on your pillow naming streets that do not exist.",
    "Someone returns an object you lost years ago, with no explanation.",
    "A storm forces you into a town where every resident insists you are expected.",
    "A tiny key is delivered in a parcel with your name and no sender.",
    "Your shadow takes one step in the opposite direction.",
    "A room in your home has a door you are sure was not there yesterday.",
    "A song you have never heard plays from every screen in the city.",
    "A stranger asks for your help finding someone named exactly like you.",
    "The last train on the line stops at a platform for a vanished village.",
    "A diary in your handwriting describes events that have not happened.",
    "A cat brings you something that looks like evidence.",
)


@dataclass(frozen=True, slots=True)
class RandomSetup:
    genre: str
    premise: str
    pov: POV
    tone: Tone
    difficulty: Difficulty
    section_length: SectionLength
    fate_dice: bool = False


def random_setup(rng: random.Random) -> RandomSetup:
    """Pick a complete story setup; the rng is injected so tests stay deterministic."""
    difficulty = rng.choice(list(Difficulty))
    return RandomSetup(
        genre=rng.choice(all_genres()).value,
        premise=rng.choice(RANDOM_PREMISES),
        pov=rng.choice(list(POV)),
        tone=rng.choice(list(Tone)),
        difficulty=difficulty,
        section_length=rng.choice(list(SectionLength)),
        fate_dice=difficulty is Difficulty.BRUTAL,
    )
