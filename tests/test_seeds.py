from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from aiogram.filters.command import CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from destinies.bot.callbacks import encode
from destinies.bot.i18n import translator_for
from destinies.bot.routers.onboarding import on_language, start
from destinies.bot.routers.story_setup import (
    NewStory,
    _seed_from_data,  # pyright: ignore[reportPrivateUsage]
    on_features_continue,
    on_random_command,
)
from destinies.bot.session import PlaySession
from destinies.db.repository import Repository
from destinies.story.genres import all_genres
from destinies.story.models import (
    POV,
    Difficulty,
    Language,
    SectionLength,
    Tone,
    User,
    UserPreferences,
)
from destinies.story.seeds import (
    MAX_START_PAYLOAD,
    SEED_PREFIX,
    SeedSetup,
    _legacy_seed_code,  # pyright: ignore[reportPrivateUsage]
    make_seed_setup,
    resolve_seed,
    seed_code,
    seed_link,
    seed_payload_json,
    seed_setup_from_json,
    start_payload,
    store_seed,
)
from destinies.story.setup import RANDOM_PREMISES
from tests.bot_support import make_callback, make_message

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)
TR = translator_for(Language.EN)


def _setup(
    *,
    genre: str = "mystery",
    premise: str | None = RANDOM_PREMISES[0],
    protagonist: str | None = None,
    pov: POV = POV.THIRD,
    tone: Tone = Tone.MYSTERIOUS,
    difficulty: Difficulty = Difficulty.BRUTAL,
    section_length: SectionLength = SectionLength.LONG,
    fate_dice: bool = True,
    survival: bool = False,
    inventory: bool = False,
    abilities: bool = False,
    map: bool = False,
) -> SeedSetup:
    return make_seed_setup(
        genre=genre,
        premise=premise,
        protagonist=protagonist,
        pov=pov,
        tone=tone,
        difficulty=difficulty,
        section_length=section_length,
        fate_dice=fate_dice,
        survival=survival,
        inventory=inventory,
        abilities=abilities,
        map=map,
    )


def _user(*, onboarded: bool = True) -> User:
    return User(
        user_id=1,
        username="player",
        first_name="Player",
        preferences=UserPreferences(language=Language.EN),
        created_at=NOW,
        last_seen_at=NOW,
        onboarded=onboarded,
    )


def _state() -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=1, user_id=1))


def _command(args: str) -> CommandObject:
    return CommandObject(command="start", prefix="/", args=args)


async def test_encode_decode_round_trip_for_builtin_and_custom_setups(
    repository: Repository,
) -> None:
    builtin = _setup()
    custom = _setup(
        genre="noir pulp",
        premise="A clock stops at dawn.",
        protagonist="Mara Vale",
        pov=POV.FIRST,
        tone=Tone.DARK,
        difficulty=Difficulty.BALANCED,
        section_length=SectionLength.SHORT,
        fate_dice=False,
    )

    assert len(seed_code(builtin)) == 5
    assert len(seed_code(custom)) == 13
    assert seed_code(builtin) != seed_code(replace(builtin, pov=POV.FIRST))
    assert seed_code(builtin) != seed_code(replace(builtin, fate_dice=False))
    assert seed_code(builtin) != seed_code(replace(builtin, premise=RANDOM_PREMISES[1]))
    assert seed_code(builtin) != seed_code(replace(builtin, genre="horror"))
    assert len({seed_code(replace(builtin, genre=genre.value)) for genre in all_genres()}) == len(
        all_genres()
    )
    assert len({seed_code(replace(builtin, tone=tone)) for tone in Tone}) == len(Tone)

    feature_codes = {
        seed_code(
            replace(
                builtin,
                survival=bool(mask & 8),
                inventory=bool(mask & 4),
                abilities=bool(mask & 2),
                map=bool(mask & 1),
            )
        )
        for mask in range(16)
    }
    assert len(feature_codes) == 16

    for setup in (builtin, custom):
        payload = start_payload(setup)
        assert await resolve_seed(repository, payload) is None
        await store_seed(repository, setup, created_at=NOW)
        resolved = await resolve_seed(repository, payload)
        assert resolved == setup
        assert resolved == seed_setup_from_json(seed_payload_json(setup))


def test_start_payload_and_link_stay_within_telegram_limits() -> None:
    custom = _setup(
        genre="custom genre",
        premise="A custom premise that is not in the built-in list.",
        protagonist="Mara",
    )
    payload = start_payload(custom)

    assert payload.startswith(SEED_PREFIX)
    assert len(payload) <= MAX_START_PAYLOAD
    link = seed_link("destinies_bot", custom)
    assert link == f"https://t.me/destinies_bot?start={payload}"
    assert seed_link("@destinies_bot", custom) == link
    # a 32-character username plus a full custom payload must still fit the start limit
    long_username = "a" * 32
    long_link = seed_link(long_username, custom)
    assert long_link is not None
    assert long_link.endswith(payload)
    assert len(payload) <= 64
    assert seed_link("bad name", custom) is None
    assert seed_link("", custom) is None


async def test_invalid_or_tampered_codes_are_rejected(repository: Repository) -> None:
    setup = _setup(premise="A custom premise.")
    await store_seed(repository, setup, created_at=NOW)
    valid_code = seed_code(setup)

    assert await resolve_seed(repository, "") is None
    assert await resolve_seed(repository, "other_" + valid_code) is None
    assert await resolve_seed(repository, SEED_PREFIX + "!!!!") is None
    assert await resolve_seed(repository, SEED_PREFIX + "AAAAA") is None
    assert await resolve_seed(repository, SEED_PREFIX + valid_code + "A") is None
    assert await resolve_seed(repository, SEED_PREFIX + "A" * 80) is None
    assert await resolve_seed(repository, " " + start_payload(setup) + " ") == setup

    await repository.save_seed_code("BBBBB", "not json", created_at=NOW)
    assert await resolve_seed(repository, "seed_BBBBB") is None
    await repository.save_seed_code(
        "CCCCC",
        '{"genre":"mystery","premise":null,"protagonist":null,"pov":"third",'
        '"tone":"balanced","difficulty":"balanced","section_length":"short","fate_dice":false}',
        created_at=NOW,
    )
    assert await resolve_seed(repository, "seed_CCCCC") is None
    assert seed_setup_from_json("[]") is None
    assert seed_setup_from_json("not json") is None
    assert seed_setup_from_json('{"genre":5}') is None
    assert (
        seed_setup_from_json(
            '{"genre":"mystery","premise":null,"protagonist":null,"pov":"nope",'
            '"tone":"balanced","difficulty":"balanced","section_length":"short","fate_dice":false}'
        )
        is None
    )


async def test_legacy_seed_payloads_remain_resolvable(repository: Repository) -> None:
    cases = (
        (_setup(premise=RANDOM_PREMISES[0], tone=Tone.MYSTERIOUS), "ABMVA"),
        (_setup(genre="post_apocalyptic", premise=None, tone=Tone.SURREAL), "AI3VY"),
        (
            _setup(genre="noir pulp", premise="A custom premise.", tone=Tone.FRIENDLY),
            "AH6V2PRER23NB",
        ),
    )
    for setup, expected_code in cases:
        code = _legacy_seed_code(setup)
        assert code is not None
        assert code == expected_code
        legacy_json = json.dumps(
            {
                "genre": setup.genre,
                "premise": setup.premise,
                "protagonist": setup.protagonist,
                "pov": setup.pov.value,
                "tone": setup.tone.value,
                "difficulty": setup.difficulty.value,
                "section_length": setup.section_length.value,
                "fate_dice": setup.fate_dice,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        await repository.save_seed_code(code, legacy_json, created_at=NOW)

        assert await resolve_seed(repository, f"{SEED_PREFIX}{code}") == setup


async def test_confirm_card_shows_a_link_that_resolves_to_the_same_setup(
    repository: Repository,
) -> None:
    state = _state()
    message, sent = make_message()

    await on_random_command(
        message, _user(), TR, state, repository=repository, bot_username="destinies_bot"
    )
    continue_callback, _ = make_callback(encode("feat_continue"), message=message)
    await on_features_continue(continue_callback, TR, state, repository)

    data = await state.get_data()
    setup = _seed_from_data(data)
    rendered = str(sent[-1]["text"])
    match = re.search(r"https://t\.me/destinies_bot\?start=(seed_[A-Z2-7]+)", rendered)
    assert match is not None
    assert await resolve_seed(repository, match.group(1)) == setup
    assert TR.t("ns_confirm_title") in rendered


async def test_start_with_seed_opens_the_confirm_card_with_that_setup(
    repository: Repository,
) -> None:
    setup = _setup(
        genre="mystery",
        premise="A custom premise from a friend.",
        protagonist="Mara",
        fate_dice=True,
    )
    await store_seed(repository, setup, created_at=NOW)
    user = _user()
    state = _state()
    message, sent = make_message(text=f"/start {start_payload(setup)}")

    await start(
        message,
        user,
        repository,
        TR,
        _command(start_payload(setup)),
        state,
        PlaySession(),
        bot_username="destinies_bot",
    )

    assert await state.get_state() == NewStory.CONFIRM
    data = await state.get_data()
    assert data["genre"] == setup.genre
    assert data["premise"] == setup.premise
    assert data["protagonist"] == setup.protagonist
    assert data["pov"] == setup.pov.value
    assert data["tone"] == setup.tone.value
    assert data["difficulty"] == setup.difficulty.value
    assert data["section_length"] == setup.section_length.value
    assert data["fate_dice"] is True
    confirm = next(
        item for item in sent if "https://t.me/destinies_bot?start=seed_" in str(item["text"])
    )
    assert setup.premise is not None
    assert setup.premise in str(confirm["text"])
    assert encode("ns_confirm") in _callbacks(confirm)


async def test_start_with_invalid_seed_is_rejected(repository: Repository) -> None:
    user = _user()
    state = _state()
    message, sent = make_message(text="/start seed_ZZZZZ")

    await start(
        message,
        user,
        repository,
        TR,
        _command("seed_ZZZZZ"),
        state,
        PlaySession(),
        bot_username="destinies_bot",
    )

    assert await state.get_state() is None
    assert any(TR.t("seed_invalid") in str(item["text"]) for item in sent)


async def test_new_user_with_seed_sees_the_confirm_card_after_choosing_a_language(
    repository: Repository,
) -> None:
    setup = _setup()
    await store_seed(repository, setup, created_at=NOW)
    await repository.upsert_user(1, "player", "Player", NOW)
    user = _user(onboarded=False)
    state = _state()
    message, sent = make_message(text=f"/start {start_payload(setup)}")

    await start(
        message,
        user,
        repository,
        TR,
        _command(start_payload(setup)),
        state,
        PlaySession(),
        bot_username="destinies_bot",
    )
    assert (await state.get_data())["pending_seed"] == start_payload(setup)

    callback, _ = make_callback(encode("lang", "fa"), message=message)
    await on_language(
        callback,
        user,
        repository,
        state,
        PlaySession(),
        bot_username="destinies_bot",
    )

    assert await state.get_state() == NewStory.CONFIRM
    assert any("https://t.me/destinies_bot?start=seed_" in str(item["text"]) for item in sent)
    updated = await repository.get_user(1)
    assert updated is not None
    assert updated.preferences.language is Language.FA
    assert updated.onboarded is True


def _callbacks(message: dict[str, Any]) -> list[str]:
    markup = message["reply_markup"]
    assert markup is not None
    buttons = [button for row in markup.inline_keyboard for button in row]
    return [str(button.callback_data) for button in buttons]
