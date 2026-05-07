# CLAUDE.md

This file provides guidance to Claude when working with code in this repository.

## Project overview

gramBot is a Python webhook-only service that monitors public Instagram profiles and posts new uploads to Discord via webhooks. No Discord bot account is required. The core service runs as a daemon with APScheduler-based polling.

## Build and test commands

```bash
# Install dependencies
pip install -r requirements.txt

# Run all tests
python -m pytest tests/ -v

# Lint
python -m ruff check app/ tests/

# Run the monitor (needs .env with webhook URLs)
cp .env.example .env   # edit .env first
python -m app.main init-db
python -m app.main run
```

## Architecture

```
app/main.py                  CLI entry point — argparse subcommands
app/config.py                pydantic-settings from .env
app/models.py                Shared dataclasses (InstagramPost, MonitoredProfile, StoredPost)
app/db.py                    SQLite CRUD — profiles table, posts table, settings table
app/instagram_client.py      Instaloader wrapper — wraps Post objects in InstagramPost dataclass
app/embed_builder.py         InstagramPost → Discord embed dict (caption truncation, media type)
app/discord_webhook.py       aiohttp → Discord webhook POST with 429 retry
app/monitor.py               Core loop: fetch posts, dedupe by shortcode, notify, update DB
app/scheduler.py             APScheduler with configurable interval + jitter
app/logging_setup.py         Structured stdout logger ("igmonitor")
```

## Key design decisions

- **Shortcode as dedupe key.** Instagram shortcodes are globally unique. The `posts` table prevents double-notification by `shortcode` primary key.
- **Plain dataclasses over ORM.** `InstagramPost`, `MonitoredProfile`, `StoredPost` are `@dataclass`. No SQLAlchemy. The Instaloader layer is fully abstracted behind `InstagramClient` → `InstagramPost`.
- **Bootstrap behavior.** `add-profile --baseline-latest` fetches the current latest post and stores its shortcode as `last_seen_shortcode`. No notification is sent. Only posts newer than the baseline trigger notifications.
- **Sequential checks, not concurrent.** Profiles are checked one at a time to keep request volume low.
- **No secrets in logs.** `discord_webhook.py` redacts webhook URLs with a regex before logging.
- **WAL mode.** SQLite uses WAL journal mode so a future Discord commands bot can read concurrently.

## Database tables

- `monitored_profiles` — one row per tracked username, with enable state, last-check timestamps, last error
- `posts` — every seen post by shortcode, with `notified_main_at` / `notified_test_at` timestamps
- `settings` — key-value store (reserved for future use)

## Testing approach

- `tests/conftest.py` — fixtures for temp SQLite DBs and mocked settings
- `tests/test_db.py` — CRUD operations, duplicate inserts, notification tracking
- `tests/test_embed_builder.py` — caption formatting, embed structure, edge cases
- Instagram and Discord I/O are not tested directly (network-dependent)

## Adding commands to the CLI

Edit `app/main.py`:
1. Add a new subparser in `main()`
2. Write a `_cmd_*` handler function
3. Wire it in the `if/elif` chain

## Phase 3 plans (Discord slash commands)

When adding `discord.py` slash commands later:
- The commands bot runs as a separate process (separate systemd unit)
- It reads/writes the same SQLite DB (WAL mode supports concurrent readers)
- Commands are admin-only, guild-scoped
- The bot never sends main-channel notifications — that stays with the monitor service
