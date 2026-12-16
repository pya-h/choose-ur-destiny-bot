# Destinies

An AI-narrated, open-ended interactive story bot for Telegram. You pick a genre,
the bot writes a scene, and you type whatever you want to do next. There are no
fixed choice lists and no "press 1 to attack": the narrator reacts to free-form
actions, one short section at a time.

**Status: playable.** Phases 0-14 are complete; the v0.2 improvement plan is
in progress.

## Requirements

- Python 3.12 or newer
- [uv](https://docs.astral.sh/uv/)
- Pango/Cairo system libraries for PDF export (WeasyPrint)

## Features

- Free-form actions with off-story actions rejected; one short section at a time.
- Live story drafts in private chats, with sentence-paced edit fallback and a
  final-only mode; undo and recap ("Previously on…"). Live is the default;
  Telegram draft Stop and `/stop` cancel an active generation.
- Suggest, Surprise me, Codex.
- A persistent keyboard that follows the chat: menu shortcuts, in-story Recap/Codex/End
  story, and Export/Cover/New story after an ending.
- Typographic cover image (PNG; embedded in PDF/EPUB exports).
- Achievements: first story, first ending, genre explorer, 50 turns, 10k words,
  brutal survivor; `/achievements` lists them.
- Daily challenge (`/daily`): date-seeded genre and premise, one attempt per day,
  personal best-turn score.
- Quote card (`/quote`): render a chosen passage (or `/quote <text>`) as a styled
  PNG.
- Full-text search (`/search <words>`) across your stories; read matching stories
  from the results.
- Exports: PDF, EPUB, Markdown, TXT.
- Six languages (English, Persian, Dutch, Spanish, German, French); Persian is RTL.
- Provider fallback chain (Gemini, Groq, OpenRouter, Cloudflare, Ollama) with
  per-provider rate limits and health checks.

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
| `/settings` | Defaults (POV, tone, difficulty, section length), model, streaming, export format, data export/delete |
| `/stats` | Stories started/finished, turns, words, favourite genre, streak |
| `/stop` | Stop an active generation, or end the current story (with confirmation) |
| `/export` | Export a story as PDF, EPUB, Markdown or TXT |
| `/cover` | Send the typographic cover as a PNG |
| `/achievements` | List achievements with unlocked/locked status |
| `/daily` | Play today's shared challenge (once per day) |
| `/quote` | Pick a recent passage (or `/quote <text>`) and render a quote card |
| `/search <words>` | Full-text search across your stories |
| `/cancel` | Cancel the current new-story flow |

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
| `LLM_PROVIDERS` | all five | Comma-separated provider order |
| `LLM_PRIMARY` | `gemini` | Provider `Auto` tries first |
| `LLM_DISABLED` | empty | Providers to ignore without deleting their keys, e.g. `groq` |
| `GEMINI_API_KEY` / `GROQ_API_KEY` / `OPENROUTER_API_KEY` / `CLOUDFLARE_API_TOKEN` | empty | Provider keys; a provider without a key is not registered |
| `CLOUDFLARE_ACCOUNT_ID` | empty | Required for Cloudflare Workers AI |
| `OLLAMA_BASE_URL` / `OLLAMA_MODELS` | `http://127.0.0.1:11434/v1` / empty | Local models (no key needed) |
| `*_MODELS` | per provider | Comma-separated model list for that provider |
| `DATABASE_PATH` | `data/destinies.db` | SQLite file (created on first run) |
| `LOG_LEVEL` / `LOG_FORMAT` | `INFO` / `console` | `json` for production |
| `MAX_CONCURRENT_GENERATIONS` | `4` | Global generation semaphore |
| `PER_USER_COOLDOWN_SECONDS` | `2` | Minimum delay between a user's actions |
| `DAILY_REQUEST_BUDGET` | `0` | Optional cap on accepted LLM requests per UTC day; 0 = off |
| `CONTEXT_TURNS` | `8` | Recent turns sent verbatim to the model |
| `MAX_OUTPUT_TOKENS` | `600` | Output reservation per turn |
| `STREAM_SENTENCES` | `2` | Complete sentences per stream update |
| `STREAM_MIN_INTERVAL_SECONDS` / `STREAM_MAX_INTERVAL_SECONDS` | `1.0` / `3.0` | Minimum and forced update intervals |
| `LLM_MAX_ATTEMPTS` / `LLM_*_TIMEOUT_SECONDS` | see `.env.example` | Retries, backoff and timeouts |
| `HEALTH_CACHE_SECONDS` / `HEALTH_PROBE_TIMEOUT_SECONDS` | `600` / `10` | Health probe cache and timeout |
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

## Languages

English, Persian (فارسی, right-to-left), Dutch, Spanish, German and French. The
UI language and the story language are both stored per user; changing the
language affects the UI immediately and new stories, while existing stories stay
in the language they were written in.

### PDF notes

PDF export uses WeasyPrint, which needs Pango/Cairo/GObject system libraries
(`libpango`, `libcairo`, `libgobject`). If they are missing the bot reports a
clear error and still offers EPUB, Markdown and TXT. Latin text uses Literata
when the system has it, Persian uses the bundled Vazirmatn.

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

The image installs Pango/Cairo for PDF export. `--healthcheck` can be run against
the same environment: `docker run --env-file .env destinies --healthcheck`.

### systemd

See `deploy/destinies.service`. Logs go to stdout/journald; rotate them with
journald's own settings (`SystemMaxUse=`) or logrotate if you redirect to a file.

## First-run checklist

1. Create a bot with [@BotFather](https://t.me/BotFather) and copy the token.
2. Get at least one provider key (Gemini, Groq, OpenRouter, Cloudflare) or run Ollama locally.
3. `cp .env.example .env`, set `TELEGRAM_BOT_TOKEN` and the provider key.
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
  The bot falls back between providers and keeps stories resumable.
- Telegram messages are plain text; fonts and typography only apply to exported
  PDF/EPUB and the cover/quote images.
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
| `destinies/story/` | story state, prompts, context assembly, achievements, daily seed |
| `destinies/db/` | SQLite connection, migrations, queries |
| `destinies/export/` | PDF, EPUB, Markdown, TXT, cover and quote cards |
| `deploy/` | systemd unit example |
| `tests/` | unit and integration tests (network is blocked) |

## License

Not decided yet.
