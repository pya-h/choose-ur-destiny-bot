# Destinies

An AI-narrated, open-ended interactive story bot for Telegram. You pick a genre,
the bot writes a scene, and you type whatever you want to do next. There are no
fixed choice lists and no "press 1 to attack": the narrator reacts to free-form
actions, one short section at a time.

**Live version:** <https://t.me/choose_ur_destiny_bot>

**Status: Phase 18 implemented.** The app includes the v0.2 features,
concurrency/rate-limit hardening, optional gameplay systems, Flash sections,
and confirmed story deletion. Offline checks use fake providers and temporary
databases. Live Telegram client and Docker image smoke checks still need a real
bot token and registry access.

## Requirements

- Python 3.12 or newer
- [uv](https://docs.astral.sh/uv/)
- Pango/Cairo system libraries for PDF export (WeasyPrint)

## Features

- Free-form actions with off-story actions rejected; one short section at a time.
- Story setup: pick a genre, optional premise, optional hero name, POV, tone,
  difficulty and section length (Flash 40–120, Short 120–220, Balanced
  220–350, Long 350–500 words), then choose optional gameplay systems. Survival
  starts at 100 health and zero health ends the story; inventory capacity is
  10 / 8 / 5 by difficulty; abilities are limited to two; maps are generated
  on demand (5 / 3 / 2 maps, with a 1 / 2 / 3-turn cooldown by difficulty).
  Feature choices are remembered.
  Fate dice are optional for balanced and brutal stories. **Random story**
  randomizes the narrative setup while preserving the feature toggles, with
  Reroll. Confirmation cards show every choice with one-tap edit buttons,
  generated story titles, and a shareable seed link
  (`t.me/<bot>?start=seed_…`) that reopens the same setup.
- Fate dice: an optional per-story d20 roll for balanced/brutal stories, shown
  under each section and stored with the turn.
- Hero status line: enabled health, location, inventory, companions and
  abilities are merged under each changed section and shown in full in Codex.
  Enabled maps can be requested from the in-story Map button and viewed again
  during the cooldown.
- Streaming: **Live** native Telegram drafts by default in private chats, with
  sentence-paced **Edit** fallback (and automatic fallback if drafts are
  unavailable), plus **Off** (final text only). Typing indicator in every mode.
  Native draft Stop and `/stop` cancel an active generation without saving partial
  text.
- Bounded, fair turns: queued generations and provider rate-limit waits show a
  localized waiting/retry status; waits are capped by
  `LLM_MAX_QUEUE_WAIT_SECONDS`, and a stalled provider cannot hold a session
  beyond `TURN_TIMEOUT_SECONDS`.
- State-synced persistent reply keyboard (menu / playing / finished shortcuts);
  in-story inline controls stay on the section: Recap, Undo, Retry, Suggest,
  Surprise, Codex, End story, with conditional Details and Map buttons.
- Suggest, Surprise me, Codex (canon facts and hero sheet), Recap ("Previously
  on…"), Undo, Retry last section.
- Typographic cover image (PNG; embedded in PDF/EPUB exports).
- Ending card: cover photo with title, ending type, turns, words, reading time,
  fate-roll summary, newly unlocked achievements and the seed link; abandoned
  stories get the text ending.
- Achievements: first story, first ending, genre explorer, 50 turns, 10k words,
  brutal survivor; `/achievements` lists them.
- Daily challenge (`/daily`): date-seeded genre and premise, one attempt per day,
  personal best-turn score.
- Quote card (`/quote`): render a chosen passage (or `/quote <text>`) as a styled
  PNG.
- Full-text search (`/search <words>`) across your stories; read matching stories
  from the results.
- What-if branch: from a story's view under My stories, pick any section
  and **Branch here** to copy it into a new active story.
- Story cleanup: delete one story after confirmation, or delete all finished
  stories from the My Stories list after a separate confirmation. Active stories
  are kept by the bulk action.
- Inline share: type `@<bot>` in any chat to share one of your finished stories
  or recent passages with a **Play your own** deep link (enable inline mode for
  the bot in BotFather first).
- Weekly digest: opt in under Settings → Weekly digest to get at most one
  message per week recapping an unfinished story with a Continue button and
  one-tap opt-out; off by default.
- Exports: PDF, EPUB, Markdown, TXT with localized labels, Unicode filenames,
  bundled Literata (Latin) and Vazirmatn (Persian), and correct RTL layout.
- Six languages (English, Persian, Dutch, Spanish, German, French); Persian is RTL.
- Provider fallback chain (Gemini, Groq, OpenRouter, Cloudflare, Ollama) with
  per-provider rate limits, health checks and reasoning-model reserves.

## Commands

| Command | What it does |
|---|---|
| `/start` | Onboarding or the main menu |
| `/menu` | Main menu (New story, Continue, My stories, Settings, Help, About) |
| `/new` | Start the new-story setup |
| `/random` | Start setup with a random genre and suggested premise |
| `/continue` | Resume the active story with a recap |
| `/stories` | Open story history |
| `/codex` | View the active story's canon facts |
| `/help` | How free-form play works |
| `/about` | About the bot, privacy note |
| `/language` | Change UI and story language |
| `/settings` | Defaults (POV, tone, difficulty, section length), model, streaming (Live/Edit/Off), export format, weekly digest, data export/delete |
| `/stats` | Stories started/finished, turns, words, favourite genre, streak |
| `/stop` | Stop an active generation, or end the current story (with confirmation) |
| `/export` | Export a story as PDF, EPUB, Markdown or TXT |
| `/cover` | Send the typographic cover as a PNG |
| `/achievements` | List achievements with unlocked/locked status |
| `/daily` | Play today's shared challenge (once per day) |
| `/quote` | Pick a recent passage (or `/quote <text>`) and render a quote card |
| `/search <words>` | Full-text search across your stories |
| `/cancel` | Cancel the current new-story flow |

The persistent reply keyboard mirrors the current mode (menu, playing, finished)
and its buttons trigger the same actions as the commands; inline buttons handle
setup choices, in-story controls, endings and pickers. Slash commands remain
available at all times.

## Quick start

```sh
cp .env.example .env    # fill in TELEGRAM_BOT_TOKEN and at least one provider key
uv sync
uv run python -m destinies --healthcheck   # verify config, keys, database
uv run python -m destinies                  # long polling
```

## Configuration

All configuration is environment variables (or a `.env` file). The most
important ones; `.env.example` documents every variable:

| Variable | Default | Purpose |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | — | Bot token from @BotFather (required to run) |
| `TELEGRAM_BOT_USERNAME` | empty | Optional bot username for deep links; if empty, taken from `bot.me()` at startup |
| `LLM_PROVIDERS` | all five | Comma-separated provider order |
| `LLM_PRIMARY` | `gemini` | Provider `Auto` tries first |
| `LLM_DISABLED` | empty | Providers to ignore without deleting their keys, e.g. `groq` |
| `GEMINI_API_KEY` / `GROQ_API_KEY` / `OPENROUTER_API_KEY` / `CLOUDFLARE_API_TOKEN` | empty | Provider keys; a provider without a key is not registered |
| `CLOUDFLARE_ACCOUNT_ID` | empty | Required for Cloudflare Workers AI |
| `OLLAMA_BASE_URL` / `OLLAMA_MODELS` | `http://127.0.0.1:11434/v1` / empty | Local models (no key needed) |
| `*_MODELS` | per provider | Comma-separated model list for that provider |
| `DATABASE_PATH` | `data/destinies.db` | SQLite file (created on first run) |
| `LOG_LEVEL` / `LOG_FORMAT` | `INFO` / `console` | `json` for production |
| `MAX_CONCURRENT_GENERATIONS` | `4` | Global concurrent stream slots; extra turns wait fairly and show a waiting status |
| `PER_USER_COOLDOWN_SECONDS` | `2` | Minimum delay between a user's actions (checked under the per-user lock) |
| `TURN_TIMEOUT_SECONDS` | `60` | Absolute turn deadline; expiry stops the turn and leaves the story unchanged |
| `DAILY_REQUEST_BUDGET` | `0` | Optional cap on accepted LLM requests per UTC day; 0 = off |
| `CONTEXT_TURNS` | `8` | Recent turns sent verbatim to the model |
| `MAX_OUTPUT_TOKENS` | `600` | Output reservation per turn |
| `STREAM_SENTENCES` | `2` | Complete sentences per stream update |
| `STREAM_MIN_INTERVAL_SECONDS` / `STREAM_MAX_INTERVAL_SECONDS` | `1.0` / `3.0` | Minimum and forced update intervals |
| `LLM_MAX_ATTEMPTS` / `LLM_*_TIMEOUT_SECONDS` | see `.env.example` | Retries, backoff, first-token/idle-stream and outer provider timeouts |
| `LLM_MAX_QUEUE_WAIT_SECONDS` / `LLM_RATE_LIMIT_RETRIES` | `30` / `2` | Bounded rate-limit wait budget and per-attempt 429 retries |
| `HEALTH_CACHE_SECONDS` / `HEALTH_PROBE_TIMEOUT_SECONDS` | `600` / `10` | Background health refresh interval/cache and probe timeout |
| `HEALTH_UNREACHABLE_COOLDOWN_SECONDS` | `20` | How long timeout/5xx provider pairs are skipped before retrying |
| `DROP_PENDING_UPDATES` | `false` | Drop queued updates on startup |
| `LLM_EXTRA_BODY_JSON` / `LLM_LIMITS_JSON` | empty | Per-provider request fields / limits overrides |

## Providers

The LLM layer is one OpenAI-compatible client; providers are configuration.

| Provider | Key | Notes |
|---|---|---|
| Gemini (Google AI Studio) | `GEMINI_API_KEY` | Best standing free tier; free-tier prompts may be used to improve Google products |
| Groq | `GROQ_API_KEY` | Fast, but a tight tokens/minute limit; good as a speed fallback |
| OpenRouter | `OPENROUTER_API_KEY` | Model variety; `:free` models have low daily limits |
| Cloudflare Workers AI | `CLOUDFLARE_API_TOKEN` + `CLOUDFLARE_ACCOUNT_ID` | Says it does not train on content; good privacy fallback |
| Ollama | none | Local and private, unlimited, but needs your machine/GPU |

`.env.example` lists every free chat model of each provider, so a model ID can
be copied into `.env`. `python -m destinies --list-models` fetches the current
list from each configured provider. **OpenCode Zen is not supported**: its free
models are reserved for the OpenCode app.

Reasoning models (gpt-oss, the Nemotron reasoning models, QwQ) get extra output
room for their hidden reasoning, and Groq's gpt-oss is asked for low effort.

`Auto` walks the provider order on 429/5xx/timeout and records which model
answered. A pinned model in Settings is tried first, then the chain once; the
pinned preference is never silently changed.

On a 429 the router first tries another usable provider. If none is available
it waits for `retry_after` within the bounded wait budget and retry count, and
shows a localized waiting status in the preview instead of failing the turn
immediately. Timeout, 5xx and stream failures put that provider pair into a
short unreachable cooldown; a 401/403 disables it until restart. Waiting/retry
statuses are never added to the story text or saved turn.

## Languages

English, Persian (فارسی, right-to-left), Dutch, Spanish, German and French. The
UI language and the story language are both stored per user; changing the
language affects the UI immediately and new stories, while existing stories stay
in the language they were written in.

### PDF notes

PDF export uses WeasyPrint, which needs Pango/Cairo/GObject system libraries
(`libpango`, `libcairo`, `libgobject`, plus `libraqm` for Pillow shaping in cover
and quote cards). If they are missing the bot reports a clear error and still
offers EPUB, Markdown and TXT. Both Literata (Latin) and Vazirmatn (Persian) are
bundled under `destinies/assets/fonts/`, so exported PDFs/EPUBs look the same on
every machine; Persian books use right-to-left pages, mirrored margins, Persian
numerals and no Latin drop caps. Labels in Markdown/TXT/EPUB/PDF are localized.

## Streaming modes

Settings → Streaming chooses how narration is delivered:

- **Live** (default): Telegram native `sendMessageDraft` in private chats, with a
  native Stop button. If drafts are unavailable for that chat, the bot falls back
  to Edit for that chat and remembers the fallback in a bounded cache.
- **Edit**: a placeholder message updated sentence by sentence (groups always use
  this).
- **Off**: only the completed section is sent.

Both Live and Edit flush after two new complete sentences (and at least one
second), force a flush after three seconds, and share a one-second per-chat
pacer; a typing indicator stays alive. Queue, capacity, rate-limit and retry
notices use the same preview and pacer without entering the prose buffer or
saved turn. If a turn exceeds `TURN_TIMEOUT_SECONDS`, the preview gets a
localized timeout footer and the story is left unchanged. `/stop` and End story
cancel an active generation, including Edit/Off, queue waits and Suggest/
Surprise waits; a cancelled generation is not persisted.

## Development

```sh
make fmt        # format and autofix
make lint       # formatter check + linter
make typecheck  # pyright strict
make test       # pytest, no network
make check      # lint + typecheck + test
```

Without Telegram or provider keys:

```sh
uv run python -m destinies --dry-run      # one scripted story against a fake provider
uv run python -m destinies --healthcheck  # config, provider key presence, DB read/write
uv run python -m destinies --list-models  # free chat model IDs from each configured provider
```

`--healthcheck` exits non-zero when a check fails, so it doubles as a deployment
smoke test. It never makes a paid request and never prints key values.

## Deployment

### Docker

```sh
docker build -t destinies .
docker run --env-file .env -v destinies-data:/app/data destinies
```

The image installs Pango/Cairo/GObject and `libraqm` for PDF export and image
shaping, and the bot runs as a non-root user with a pre-owned `/app/data`.
`--healthcheck` can be run against the same environment:
`docker run --env-file .env destinies --healthcheck`. The first build needs
access to Docker Hub (for the base image) and `ghcr.io` (for uv).

### systemd

See `deploy/destinies.service`. Logs go to stdout/journald; rotate them with
journald's own settings (`SystemMaxUse=`) or logrotate if you redirect to a file.

## First-run checklist

1. Create a bot with [@BotFather](https://t.me/BotFather) and copy the token.
2. Get at least one provider key (Gemini, Groq, OpenRouter, Cloudflare) or run Ollama locally.
3. `cp .env.example .env`, set `TELEGRAM_BOT_TOKEN` (and optionally
   `TELEGRAM_BOT_USERNAME`) and at least one provider key.
4. `uv sync && uv run python -m destinies --healthcheck` (must exit 0).
5. `uv run python -m destinies`, open the bot, `/start`, pick a language, play.

## Backup and restore

The database is a single SQLite file (`DATABASE_PATH`, WAL mode). To back it up
safely while the bot runs, checkpoint and copy with SQLite itself:

```sh
sqlite3 data/destinies.db "PRAGMA wal_checkpoint(TRUNCATE);"
sqlite3 data/destinies.db ".backup 'backup.db'"
```

To restore, stop the bot and replace `data/destinies.db` (and remove any
`-wal`/`-shm` files next to it) with the backup.

## Privacy and limitations

- **Free-tier prompts may be retained or used for product improvement by the
  provider.** Gemini's free tier may use prompts to improve Google products.
  Use Ollama (local) if you need private play. The bot never sends anything
  except story text and prompts to the configured provider.
- Model output can drift or contradict itself; the synopsis and canon facts
  reduce, not eliminate, that. The bot is a creative toy, not a reliable
  narrator.
- Story quality depends on the model; free tiers have rate limits and outages.
  The bot waits fairly within configurable bounds, falls back between providers
  and keeps stories resumable.
- **Run one bot process per token.** Per-user locks, session/keyboard state,
  cooldowns and rate-limit counters live in memory, so multiple replicas or
  workers against the same bot are unsupported. Duplicate Telegram updates are
  claimed in SQLite for idempotent redelivery, not for multi-process
  single-flight.
- Telegram messages are plain text; fonts and typography only apply to exported
  PDF/EPUB, the cover card and quote cards. Native Live drafts work only in
  private chats; groups use Edit.
- Inline sharing requires inline mode enabled for the bot in BotFather
  (`/setinline`).
- The weekly digest is opt-in, sent at most once per week per user, and uses no
  LLM call; the last-sent time is persisted.
- Only PDF, EPUB, Markdown and TXT exports are supported; there is no web UI,
  no voice, and no multiplayer.
- A user can only read, export or delete their own rows. Settings → Privacy
  offers a JSON export and deletion of all data.

## Layout

| Path | Purpose |
|---|---|
| `destinies/` | bot package |
| `destinies/bot/` | aiogram wiring, routers, draft/edit stream renderers |
| `destinies/llm/` | OpenAI-compatible streaming client and provider router |
| `destinies/story/` | story state, prompts, context, achievements, daily seed, seeds, branch, hero state |
| `destinies/db/` | SQLite connection, migrations, queries |
| `destinies/export/` | PDF, EPUB, Markdown, TXT, cover and quote cards, bundled fonts |
| `deploy/` | systemd unit example |
| `tests/` | unit and integration tests (network is blocked) |

## License

Not decided yet.
