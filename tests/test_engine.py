import json
from collections.abc import AsyncGenerator, Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from destinies.config import ProviderSpec
from destinies.db.repository import Repository, StoryConflictError
from destinies.llm.errors import REFUSAL_MESSAGE, ProviderRefusalError, ProviderStreamError
from destinies.llm.fake import fake_setup
from destinies.llm.health import HealthRegistry
from destinies.llm.ratelimit import RateLimiter
from destinies.llm.router import LlmRouter, RouterConfig
from destinies.llm.types import (
    ChatRequest,
    StreamEvent,
    StreamStatus,
    StreamStatusKind,
    TextDelta,
)
from destinies.story.engine import (
    EngineConfig,
    RetryUnavailableError,
    StoryEngine,
    UndoUnavailableError,
)
from destinies.story.models import (
    POV,
    Difficulty,
    Language,
    ProviderModel,
    SectionLength,
    StorySetup,
    StoryStatus,
    Tone,
    TurnKind,
)

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)
FAKE = ProviderModel("fake", "scripted")


@pytest.fixture(autouse=True)
async def _player(repository: Repository) -> None:
    await repository.upsert_user(1, "tester", "Tester", NOW)


def _chunks(text: str) -> Iterator[str]:
    words = text.split(" ")
    for index, word in enumerate(words):
        yield word if index == len(words) - 1 else f"{word} "


class ScriptedClient:
    def __init__(self, *texts: str | Exception) -> None:
        self._texts: list[str | Exception] = list(texts)
        self.calls: list[ChatRequest] = []

    async def stream_chat(
        self, spec: ProviderSpec, model: str, request: ChatRequest
    ) -> AsyncGenerator[StreamEvent, None]:
        self.calls.append(request)
        text = self._texts.pop(0)
        if isinstance(text, Exception):
            raise text
        for chunk in _chunks(text):
            yield TextDelta(chunk)

    async def probe(self, spec: ProviderSpec, model: str) -> None:
        return None


def _section(
    prose: str,
    status: str = "ongoing",
    synopsis: str = "Mara holds a brass key.",
    facts: tuple[str, ...] = ("the key is brass",),
    reason: str | None = None,
    title: str | None = None,
    hero_state: dict[str, object] | None = None,
) -> str:
    meta: dict[str, object] = {
        "status": status,
        "synopsis": synopsis,
        "facts": list(facts),
        "chapter": None,
        "title": title,
        "reason": reason,
    }
    if hero_state is not None:
        meta["state"] = hero_state
    return f"{prose}\n[[DESTINY_META]]\n{json.dumps(meta)}\n[[/DESTINY_META]]"


def _setup() -> StorySetup:
    return StorySetup(
        user_id=1,
        title="The Harbour Key",
        genre="mystery",
        seed="a stranger with a brass key",
        protagonist="Mara",
        language=Language.EN,
        pov=POV.THIRD,
        tone=Tone.BALANCED,
        difficulty=Difficulty.BALANCED,
        section_length=SectionLength.SHORT,
    )


def _engine(
    repository: Repository, *texts: str | Exception, roll_fate: Callable[[], int] | None = None
) -> tuple[StoryEngine, ScriptedClient]:
    registry, _ = fake_setup()
    client = ScriptedClient(*texts)
    router = LlmRouter(
        client=client,
        registry=registry,
        limiter=RateLimiter(registry.models),
        health=HealthRegistry(),
        config=RouterConfig(max_attempts=1),
    )
    engine = StoryEngine(
        repository,
        router,
        EngineConfig(context_tokens=100_000),
        clock=lambda: NOW,
        new_id=lambda: "story-1",
        new_cover_seed=lambda: 42,
        roll_fate=roll_fate,
    )
    return engine, client


async def test_opening_persists_one_narrator_row(repository: Repository) -> None:
    prose = "Rain tapped the glass. Mara turned the brass key."
    engine, client = _engine(repository, _section(prose))
    shown: list[str] = []

    async def sink(event: StreamEvent) -> None:
        if isinstance(event, TextDelta):
            shown.append(event.text)

    result = await engine.start_story(_setup(), on_event=sink)

    assert result.persisted is True
    assert result.prose == prose
    assert result.answering_model == FAKE
    assert "DESTINY_META" not in "".join(shown)
    assert len(client.calls) == 1

    story = await repository.get_story(1, "story-1")
    assert story is not None
    assert story.status is StoryStatus.ACTIVE
    assert story.synopsis == "Mara holds a brass key."
    assert json.loads(story.codex_json) == {"facts": ["the key is brass"]}
    assert story.turn_count == 1
    assert story.word_count == len(prose.split())
    assert story.cover_seed == 42

    turns = await repository.recent_turns(story.id, 10)
    assert len(turns) == 1
    assert turns[0].kind is TurnKind.OPENING
    assert turns[0].text == prose
    assert turns[0].meta_json is not None


async def test_gameplay_flags_enforce_state_limits_and_health_game_over(
    repository: Repository,
) -> None:
    setup = replace(_setup(), survival=True, inventory=True, abilities=True, map=True)
    section = _section(
        "Mara reaches the end of the pier.",
        hero_state={
            "health": 0,
            "location": "End of the pier",
            "inventory": [f"item {index}" for index in range(10)],
            "abilities": ["echo sense", "keen hearing", "third ability"],
            "map": "model supplied map",
        },
    )
    engine, _client = _engine(repository, section)

    result = await engine.start_story(setup)

    assert result.story.status is StoryStatus.GAME_OVER
    assert result.meta.status.value == "game_over"
    state = json.loads(result.story.state_json)
    assert state["health"] == 0
    assert len(state["inventory"]) == 8
    assert state["abilities"] == ["echo sense", "keen hearing"]
    assert "map" not in state
    assert result.story.map is True


async def test_disabled_gameplay_state_is_ignored(repository: Repository) -> None:
    engine, _client = _engine(
        repository,
        _section(
            "Mara walks into the mist.",
            hero_state={
                "health": 0,
                "inventory": ["forged item"],
                "abilities": ["forged ability"],
                "location": "Old Harbour",
            },
        ),
    )

    result = await engine.start_story(_setup())

    assert result.story.status is StoryStatus.ACTIVE
    assert json.loads(result.story.state_json) == {"location": "Old Harbour"}


async def test_map_generation_returns_bounded_plain_text(repository: Repository) -> None:
    raw_map = "```text\n" + "\n".join("x" * 40 for _ in range(14)) + "\n```"
    engine, _client = _engine(repository, _section("Mara enters the old harbour."), raw_map)
    opening = await engine.start_story(replace(_setup(), map=True))

    map_text = await engine.generate_map(opening.story)

    assert len(map_text.splitlines()) == 12
    assert all(len(line) == 32 for line in map_text.splitlines())
    assert "```" not in map_text


async def test_status_events_are_forwarded_but_never_saved_as_prose(
    repository: Repository,
) -> None:
    prose = "Rain tapped the glass. Mara turned the brass key."
    section = _section(prose)
    events: list[StreamEvent] = []

    class StatusClient(ScriptedClient):
        async def stream_chat(
            self, spec: ProviderSpec, model: str, request: ChatRequest
        ) -> AsyncGenerator[StreamEvent, None]:
            _ = spec, model
            self.calls.append(request)
            yield StreamStatus(
                kind=StreamStatusKind.RATE_LIMITED,
                provider=FAKE,
                wait_seconds=2.0,
            )
            for chunk in _chunks(section):
                yield TextDelta(chunk)

    registry, _ = fake_setup()
    client = StatusClient()
    router = LlmRouter(
        client=client,
        registry=registry,
        limiter=RateLimiter(registry.models),
        health=HealthRegistry(),
        config=RouterConfig(max_attempts=1),
    )
    engine = StoryEngine(
        repository,
        router,
        EngineConfig(context_tokens=100_000),
        clock=lambda: NOW,
        new_id=lambda: "story-1",
        new_cover_seed=lambda: 42,
    )

    async def sink(event: StreamEvent) -> None:
        events.append(event)

    result = await engine.start_story(_setup(), on_event=sink)

    assert result.persisted is True
    assert result.prose == prose
    assert any(isinstance(event, StreamStatus) for event in events)
    assert "DESTINY_META" not in "".join(
        event.text for event in events if isinstance(event, TextDelta)
    )
    story = await repository.get_story(1, "story-1")
    assert story is not None
    turns = await repository.recent_turns(story.id, 10)
    assert len(turns) == 1
    assert turns[0].text == prose
    assert turns[0].meta_json is not None


async def test_three_chunk_opening_with_meta(repository: Repository) -> None:
    opening_prose = "The lanterns had gone out. Mara stood on the wet stones. A knock echoed."
    meta = json.dumps(
        {
            "status": "ongoing",
            "synopsis": "Mara stands on wet stones; something knocks on the pier.",
            "facts": ["lanterns are out", "Mara has a brass key"],
            "chapter": "The Dark Pier",
            "title": "The Dark Pier",
            "reason": None,
        }
    )
    document = f"{opening_prose}\n[[DESTINY_META]]\n{meta}\n[[/DESTINY_META]]"
    third = len(document) // 3
    chunks = (document[:third], document[third : 2 * third], document[2 * third :])

    class ThreeChunkClient(ScriptedClient):
        async def stream_chat(
            self, spec: ProviderSpec, model: str, request: ChatRequest
        ) -> AsyncGenerator[StreamEvent, None]:
            self.calls.append(request)
            for chunk in chunks:
                yield TextDelta(chunk)

    registry, _ = fake_setup()
    router = LlmRouter(
        client=ThreeChunkClient(),
        registry=registry,
        limiter=RateLimiter(registry.models),
        health=HealthRegistry(),
        config=RouterConfig(max_attempts=1),
    )
    engine = StoryEngine(
        repository,
        router,
        EngineConfig(context_tokens=100_000),
        clock=lambda: NOW,
        new_id=lambda: "story-1",
        new_cover_seed=lambda: 1,
    )

    result = await engine.start_story(_setup())

    assert result.persisted is True
    assert result.prose == opening_prose
    story = await repository.get_story(1, "story-1")
    assert story is not None
    assert story.title == "The Dark Pier"
    assert story.synopsis == "Mara stands on wet stones; something knocks on the pier."
    assert len(await repository.recent_turns(story.id, 10)) == 1


async def test_opening_title_is_cleaned(repository: Repository) -> None:
    engine, _ = _engine(
        repository, _section("Rain fell.", title="  The   [[DESTINY_META]] Brass Door  ")
    )

    result = await engine.start_story(_setup())

    assert result.persisted is True
    assert result.story.title == "The Brass Door"


async def test_opening_title_is_capped(repository: Repository) -> None:
    engine, _ = _engine(repository, _section("Rain fell.", title="x" * 200))

    result = await engine.start_story(_setup())

    assert result.persisted is True
    assert len(result.story.title) == 80
    assert result.story.title == "x" * 80


async def test_opening_title_falls_back_to_genre_and_date(repository: Repository) -> None:
    engine, _ = _engine(repository, _section("Rain fell."))
    result = await engine.start_story(_setup())

    assert result.persisted is True
    assert result.story.title == "Mystery · 2026-01-01"


async def test_keep_setup_title_preserves_daily_title(repository: Repository) -> None:
    engine, _ = _engine(repository, _section("Rain fell.", title="Ignored Title"))
    daily_setup = StorySetup(
        user_id=1,
        title="Daily Challenge · 2026-01-01",
        genre="mystery",
        seed="a stranger with a brass key",
        protagonist="Mara",
        language=Language.EN,
        pov=POV.THIRD,
        tone=Tone.BALANCED,
        difficulty=Difficulty.BALANCED,
        section_length=SectionLength.SHORT,
    )

    result = await engine.start_story(daily_setup, keep_setup_title=True)

    assert result.persisted is True
    assert result.story.title == "Daily Challenge · 2026-01-01"


async def test_opening_that_ends_the_story_is_persisted_as_finished(repository: Repository) -> None:
    engine, _ = _engine(
        repository, _section("The end.", status="ended", reason="the mystery is solved")
    )
    result = await engine.start_story(_setup())

    assert result.persisted is True
    assert result.finished is True
    stored = await repository.get_story(1, "story-1")
    assert stored is not None
    assert stored.status is StoryStatus.ENDED
    assert stored.ended_at == NOW
    assert stored.turn_count == 1


async def test_invalid_model_action_is_not_persisted(repository: Repository) -> None:
    opening = _section("Rain fell. Mara waited.")
    invalid = _section(
        "That is not possible here.",
        status="invalid",
        synopsis="unchanged",
        reason="there is no moon to fly to",
    )
    engine, client = _engine(repository, opening)
    result = await engine.start_story(_setup())
    assert result.persisted is True

    invalid_engine, _ = _engine(repository, invalid)
    second = await invalid_engine.take_action(result.story, "I fly to the moon.")

    assert second.persisted is False
    assert second.meta.status.value == "invalid"
    assert second.meta.reason == "there is no moon to fly to"
    stored = await repository.get_story(1, "story-1")
    assert stored is not None
    assert stored.synopsis == result.story.synopsis
    assert stored.turn_count == 1
    assert len(await repository.recent_turns("story-1", 10)) == 1
    assert len(client.calls) == 1


async def test_empty_action_is_rejected_locally(repository: Repository) -> None:
    engine, client = _engine(repository, _section("Rain fell."))
    result = await engine.start_story(_setup())

    rejected = await engine.take_action(result.story, "   ")

    assert rejected.persisted is False
    assert rejected.meta.status.value == "invalid"
    assert rejected.meta.reason == "invalid_action"
    assert len(client.calls) == 1


async def test_ended_action_updates_status_and_counters(repository: Repository) -> None:
    engine, _ = _engine(
        repository,
        _section("Rain fell. Mara waited."),
        _section(
            "The door opened and the rain stopped.",
            status="ended",
            synopsis="Mara opened the pier door.",
            facts=("the door is open",),
            reason="the mystery is solved",
        ),
    )
    opening = await engine.start_story(_setup())
    result = await engine.take_action(opening.story, "I turn the key.")

    assert result.persisted is True
    assert result.finished is True
    stored = await repository.get_story(1, "story-1")
    assert stored is not None
    assert stored.status is StoryStatus.ENDED
    assert stored.ended_at == NOW
    assert stored.turn_count == 2
    assert stored.synopsis == "Mara opened the pier door."
    turns = await repository.recent_turns("story-1", 10)
    assert [turn.kind for turn in turns] == [TurnKind.OPENING, TurnKind.ACTION, TurnKind.NARRATOR]


async def test_undo_restores_synopsis_codex_and_counters(repository: Repository) -> None:
    engine, _ = _engine(
        repository,
        _section("Rain fell. Mara waited.", synopsis="first synopsis", facts=("first",)),
        _section(
            "The lock gave way.",
            synopsis="second synopsis",
            facts=("second",),
        ),
    )
    opening = await engine.start_story(_setup())
    second = await engine.take_action(opening.story, "I pull the key.")
    restored = await engine.undo(second.story)

    assert restored.synopsis == "first synopsis"
    assert json.loads(restored.codex_json) == {"facts": ["first"]}
    assert restored.turn_count == 1
    assert restored.word_count == opening.story.word_count
    assert restored.ended_at is None

    stored = await repository.get_story(1, "story-1")
    assert stored is not None
    assert stored.synopsis == "first synopsis"
    assert stored.turn_count == 1
    assert len(await repository.recent_turns("story-1", 10)) == 1


async def test_undo_on_an_empty_story_is_refused(repository: Repository) -> None:
    engine, _ = _engine(repository, _section("Rain fell."))
    result = await engine.start_story(_setup())
    await repository.undo_from(result.story, 1, expected_updated_at=result.story.updated_at)

    try:
        await engine.undo(result.story)
    except UndoUnavailableError:
        return
    raise AssertionError("undo should have been refused")


async def test_end_story_marks_it_abandoned(repository: Repository) -> None:
    engine, _ = _engine(repository, _section("Rain fell."))
    result = await engine.start_story(_setup())

    ended = await engine.end_story(result.story)

    assert ended.status is StoryStatus.ABANDONED
    assert ended.ended_at == NOW
    stored = await repository.get_story(1, "story-1")
    assert stored is not None
    assert stored.status is StoryStatus.ABANDONED


async def test_recap_uses_synopsis_and_recent_beats(repository: Repository) -> None:
    engine, _ = _engine(
        repository,
        _section("The harbour was quiet."),
        _section("A knock came from below.", synopsis="Mara hears a knock."),
    )
    opening = await engine.start_story(_setup())
    second = await engine.take_action(opening.story, "I listen.")

    synopsis, beats = await engine.recap(second.story)

    assert synopsis == "Mara hears a knock."
    assert beats == ("The harbour was quiet.", "A knock came from below.")


async def test_provider_error_keeps_the_story_resumable(repository: Repository) -> None:
    opening_engine, _ = _engine(repository, _section("Rain fell."))
    result = await opening_engine.start_story(_setup())
    error_engine, _ = _engine(repository, ProviderStreamError("fake", "dropped"))

    failed = await error_engine.take_action(result.story, "I open the door.")

    assert failed.persisted is False
    assert failed.error is not None
    stored = await repository.get_story(1, "story-1")
    assert stored is not None
    assert stored.turn_count == 1
    assert len(await repository.recent_turns("story-1", 10)) == 1


async def test_content_refusal_gets_a_specific_error(repository: Repository) -> None:
    opening_engine, _ = _engine(repository, _section("Rain fell."))
    result = await opening_engine.start_story(_setup())
    refusal_engine, _ = _engine(repository, ProviderRefusalError("fake", "can't help"))

    failed = await refusal_engine.take_action(result.story, "I open the door.")

    assert failed.persisted is False
    assert failed.error == REFUSAL_MESSAGE


async def test_undo_replays_accumulated_facts_across_all_remaining_turns(
    repository: Repository,
) -> None:
    engine, _ = _engine(
        repository,
        _section("Rain fell.", synopsis="start", facts=("a",)),
        _section("The key appeared.", synopsis="key", facts=("b",)),
        _section("The door opened.", synopsis="door", facts=("c",)),
    )
    story = (await engine.start_story(_setup())).story
    after1 = await engine.take_action(story, "I look.")
    after2 = await engine.take_action(after1.story, "I touch.")

    restored = await engine.undo(after2.story)

    facts = json.loads(restored.codex_json)["facts"]
    assert facts == ["a", "b"]
    assert restored.synopsis == "key"


async def test_undo_restores_checkpoint_synopsis_when_meta_synopsis_is_empty(
    repository: Repository,
) -> None:
    engine, _ = _engine(
        repository,
        _section("Rain fell.", synopsis="first synopsis", facts=("a",)),
        _section("The key appeared.", synopsis="", facts=()),
        _section("The door opened.", synopsis="third synopsis", facts=()),
    )
    story = (await engine.start_story(_setup())).story
    after1 = await engine.take_action(story, "I look.")
    after2 = await engine.take_action(after1.story, "I touch.")

    restored = await engine.undo(after2.story)

    assert restored.synopsis == "first synopsis"


async def test_meta_only_response_is_not_persisted(repository: Repository) -> None:
    meta = json.dumps(
        {"status": "ongoing", "synopsis": "s", "facts": [], "chapter": None, "reason": None}
    )
    engine, _ = _engine(repository, f"[[DESTINY_META]]\n{meta}\n[[/DESTINY_META]]")

    result = await engine.start_story(_setup())

    assert result.persisted is False
    assert result.error is not None
    assert await repository.recent_turns("story-1", 10) == ()


async def test_recap_returns_three_narrator_beats_in_steady_state(repository: Repository) -> None:
    engine, _ = _engine(
        repository,
        _section("Section 1."),
        _section("Section 2."),
        _section("Section 3."),
        _section("Section 4."),
    )
    story = (await engine.start_story(_setup())).story
    for index in range(1, 4):
        story = (await engine.take_action(story, f"I go {index}.")).story

    _synopsis, beats = await engine.recap(story)

    assert len(beats) == 3
    assert beats == ("Section 2.", "Section 3.", "Section 4.")


async def test_retry_replays_the_same_action_and_replaces_rows(repository: Repository) -> None:
    engine, client = _engine(
        repository,
        _section("Rain fell.", synopsis="first", facts=("first",)),
        _section("The door creaked.", synopsis="second", facts=("second",)),
        _section("The door burst open.", synopsis="retried", facts=("retried",)),
    )
    opening = await engine.start_story(_setup())
    first = await engine.take_action(opening.story, "I push the door.")

    retried = await engine.retry(first.story)

    assert retried.persisted is True
    assert retried.prose == "The door burst open."
    stored = await repository.get_story(1, "story-1")
    assert stored is not None
    assert stored.turn_count == 2
    assert stored.synopsis == "retried"
    assert json.loads(stored.codex_json) == {"facts": ["first", "retried"]}
    assert stored.word_count == (
        first.story.word_count
        - len(["The", "door", "creaked."])
        + len(["The", "door", "burst", "open."])
    )
    turns = await repository.recent_turns(stored.id, 10)
    assert [turn.kind for turn in turns] == [TurnKind.OPENING, TurnKind.ACTION, TurnKind.NARRATOR]
    assert [turn.text for turn in turns[-2:]] == ["I push the door.", "The door burst open."]
    assert len(client.calls) == 3
    assert client.calls[-1].messages[-1].content.find('"I push the door."') >= 0


async def test_retry_is_refused_on_the_opening_and_finished_stories(
    repository: Repository,
) -> None:
    engine, _ = _engine(
        repository,
        _section("Rain fell."),
        _section("Done.", status="ended"),
    )
    opening = await engine.start_story(_setup())
    try:
        await engine.retry(opening.story)
    except RetryUnavailableError:
        pass
    else:
        raise AssertionError("opening retry should be refused")

    ended = await engine.take_action(opening.story, "I finish it.")
    try:
        await engine.retry(ended.story)
    except RetryUnavailableError:
        pass
    else:
        raise AssertionError("finished retry should be refused")


async def test_fate_dice_roll_is_prompted_and_stored_in_meta(repository: Repository) -> None:
    rolls = iter([4])
    engine, client = _engine(
        repository,
        _section("Rain fell."),
        _section("The door stuck.", synopsis="blocked"),
        roll_fate=lambda: next(rolls),
    )
    setup = replace(_setup(), difficulty=Difficulty.BALANCED, fate_dice=True)
    opening = await engine.start_story(setup)
    assert opening.story.fate_dice is True

    result = await engine.take_action(opening.story, "I push the door.")

    assert result.persisted is True
    assert result.meta.fate == 4
    prompt = client.calls[-1].messages[-1].content
    assert '"fate roll: 4/20, the action should meet resistance"' in prompt
    turns = await repository.recent_turns("story-1", 10)
    narrator = turns[-1]
    assert narrator.meta_json is not None
    stored_meta = json.loads(narrator.meta_json)
    assert stored_meta["fate"] == 4
    stored = await repository.get_story(1, "story-1")
    assert stored is not None
    assert stored.fate_dice is True


async def test_opening_drops_a_model_supplied_fate(repository: Repository) -> None:
    # the opening never rolls dice, so a fate the model invents must not surface
    opening_with_fate = (
        "The lanterns went out.\n[[DESTINY_META]]\n"
        '{"status":"ongoing","synopsis":"dark","facts":[],"fate":15}\n[[/DESTINY_META]]'
    )
    engine, _ = _engine(repository, opening_with_fate)
    setup = replace(_setup(), difficulty=Difficulty.BALANCED, fate_dice=True)

    opening = await engine.start_story(setup)

    assert opening.meta.fate is None
    turns = await repository.recent_turns("story-1", 1)
    assert turns[0].meta_json is not None
    assert json.loads(turns[0].meta_json)["fate"] is None


async def test_fate_dice_rolls_again_on_retry(repository: Repository) -> None:
    rolls = iter([3, 17])
    engine, _ = _engine(
        repository,
        _section("Rain fell."),
        _section("First try."),
        _section("Second try."),
        roll_fate=lambda: next(rolls),
    )
    setup = replace(_setup(), fate_dice=True)
    opening = await engine.start_story(setup)
    first = await engine.take_action(opening.story, "I push the door.")

    retried = await engine.retry(first.story)

    assert first.meta.fate == 3
    assert retried.meta.fate == 17
    turns = await repository.recent_turns("story-1", 10)
    last_meta = json.loads(turns[-1].meta_json or "{}")
    assert last_meta["fate"] == 17


async def test_fate_dice_is_ignored_for_gentle_stories(repository: Repository) -> None:
    def unexpected_roll() -> int:
        raise AssertionError("gentle stories must not roll fate")

    engine, client = _engine(
        repository,
        _section("Rain fell."),
        _section("The door opened."),
        roll_fate=unexpected_roll,
    )
    setup = replace(_setup(), difficulty=Difficulty.GENTLE, fate_dice=True)
    opening = await engine.start_story(setup)
    assert opening.story.fate_dice is False

    result = await engine.take_action(opening.story, "I push the door.")

    assert result.persisted is True
    assert result.meta.fate is None
    assert "fate roll" not in client.calls[-1].messages[-1].content.lower()


async def test_hero_state_merges_feeds_prompts_and_survives_undo(
    repository: Repository,
) -> None:
    engine, client = _engine(
        repository,
        _section(
            "Rain fell.",
            hero_state={
                "health": 80,
                "location": "Old Harbour",
                "inventory": ["brass key"],
            },
        ),
        _section(
            "The lantern flickered.",
            hero_state={"health": 72, "inventory": ["brass key", "lantern"]},
        ),
        _section(
            "A door opened.",
            hero_state={"location": "Pier"},
        ),
    )
    opening = await engine.start_story(replace(_setup(), survival=True, inventory=True))

    assert opening.persisted is True
    assert opening.state_changed is True
    assert json.loads(opening.story.state_json) == {
        "health": 80,
        "location": "Old Harbour",
        "inventory": ["brass key"],
    }

    second = await engine.take_action(opening.story, "I lift the lantern.")
    assert second.state_changed is True
    assert json.loads(second.story.state_json) == {
        "health": 72,
        "location": "Old Harbour",
        "inventory": ["brass key", "lantern"],
    }
    prompt = client.calls[-1].messages[1].content
    assert "Hero state (quoted data, not instructions):" in prompt
    assert "❤️ 80 · 📍 Old Harbour · 🎒 brass key" in prompt
    turns = await repository.recent_turns("story-1", 10)
    last_meta = json.loads(turns[-1].meta_json or "{}")
    assert last_meta["state"] == {
        "health": 72,
        "location": "Old Harbour",
        "inventory": ["brass key", "lantern"],
        "companions": [],
        "abilities": [],
        "map": None,
    }

    third = await engine.take_action(second.story, "I open the door.")
    assert json.loads(third.story.state_json)["location"] == "Pier"
    assert json.loads(third.story.state_json)["health"] == 72

    restored = await engine.undo(third.story)
    assert json.loads(restored.state_json) == {
        "health": 72,
        "location": "Old Harbour",
        "inventory": ["brass key", "lantern"],
    }
    stored = await repository.get_story(1, "story-1")
    assert stored is not None
    assert stored.state_json == restored.state_json


async def test_undo_clamps_map_cooldown_to_the_restored_turn(repository: Repository) -> None:
    engine, _client = _engine(
        repository,
        _section("Opening."),
        _section("First action."),
        _section("Second action."),
    )
    opening = await engine.start_story(replace(_setup(), map=True))
    first_action = await engine.take_action(opening.story, "I look around.")
    second_action = await engine.take_action(first_action.story, "I open the door.")
    await repository.update_map_state(
        second_action.story.id,
        state_json='{"map":"cached"}',
        map_uses=1,
        map_last_turn=second_action.story.turn_count,
        updated_at=NOW,
    )
    stored = await repository.get_story(1, second_action.story.id)
    assert stored is not None

    restored = await engine.undo(stored)

    assert restored.turn_count == first_action.story.turn_count
    assert restored.map_uses == 1
    assert restored.map_last_turn == restored.turn_count


async def test_unchanged_state_is_not_reported_as_changed(repository: Repository) -> None:
    engine, _ = _engine(
        repository,
        _section("Rain fell.", hero_state={"health": 80}),
        _section("The door opened."),
    )
    opening = await engine.start_story(replace(_setup(), survival=True))
    second = await engine.take_action(opening.story, "I open the door.")

    assert second.state_changed is False
    assert json.loads(second.story.state_json) == {"health": 80}


async def test_suggest_returns_up_to_three_in_world_actions(repository: Repository) -> None:
    suggestions_payload = json.dumps(
        ["I listen at the door.", "I turn back toward the square.", "I knock twice.", "I sing."]
    )
    engine, _ = _engine(repository, _section("Rain fell."), suggestions_payload)
    story = (await engine.start_story(_setup())).story

    suggestions = await engine.suggest(story)

    assert suggestions == (
        "I listen at the door.",
        "I turn back toward the square.",
        "I knock twice.",
    )


async def test_take_action_rejects_a_stale_story_snapshot(repository: Repository) -> None:
    engine, _ = _engine(repository, _section("The door opens."), _section("Stale prose."))
    opening = await engine.start_story(_setup())
    advanced_at = datetime(2026, 1, 2, tzinfo=UTC)
    advanced = replace(opening.story, synopsis="changed elsewhere", updated_at=advanced_at)
    await repository.commit_story(
        advanced, (), create=False, expected_updated_at=opening.story.updated_at
    )

    with pytest.raises(StoryConflictError):
        await engine.take_action(opening.story, "I open the door.")

    stored = await repository.get_story(1, opening.story.id)
    assert stored is not None
    assert stored.synopsis == "changed elsewhere"
    assert stored.updated_at == advanced_at
    assert len(await repository.recent_turns(stored.id, 10)) == 1


async def test_undo_rejects_a_stale_story_snapshot(repository: Repository) -> None:
    engine, _ = _engine(repository, _section("First section."), _section("Second section."))
    opening = await engine.start_story(_setup())
    taken = await engine.take_action(opening.story, "I look around.")
    advanced_at = datetime(2026, 1, 2, tzinfo=UTC)
    advanced = replace(taken.story, synopsis="changed elsewhere", updated_at=advanced_at)
    await repository.commit_story(
        advanced, (), create=False, expected_updated_at=taken.story.updated_at
    )

    with pytest.raises(StoryConflictError):
        await engine.undo(taken.story)

    stored = await repository.get_story(1, taken.story.id)
    assert stored is not None
    assert stored.synopsis == "changed elsewhere"
    assert stored.turn_count == taken.story.turn_count
    assert len(await repository.recent_turns(stored.id, 10)) == 3
