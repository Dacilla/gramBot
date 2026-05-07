# gramBot

> Instagram-to-Discord artist upload monitor

A small self-hosted Python service that monitors a fixed set of public Instagram artist profiles and posts newly detected uploads into a Discord server using webhooks.

Designed for ~6 profiles, conservative polling, and bare-metal Linux deployment. No bot account required for the core monitor.

## Features

- Detects new Instagram posts/reels/carousels by shortcode deduplication
- Sends clean Discord embeds with captions, media type, timestamp, and optional thumbnail
- Separate main and test webhooks for safe previewing
- SQLite storage with WAL mode for safe concurrent access
- APScheduler with configurable interval and jitter
- Per-profile error isolation — one failed profile never stops the rest
- 429 retry handling for Discord rate limits
- URL redaction in logs (never logs full webhook URLs)
- Optional Instaloader session file support (anonymous works by default)

## Quick start

```bash
git clone https://github.com/Dacilla/gramBot.git
cd gramBot

python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# Edit .env with your Discord webhook URLs

python -m app.main init-db
python -m app.main add-profile artist_username --baseline-latest
python -m app.main preview artist_username --target test
python -m app.main run
```

## CLI

```
python -m app.main
```

| Command | Description |
|---|---|
| `init-db` | Create SQLite tables |
| `add-profile USERNAME --baseline-latest` | Add a profile (sets baseline to latest post, no spam) |
| `remove-profile USERNAME` | Remove a profile and its post history |
| `list-profiles` | List all profiles with last-check status |
| `enable USERNAME` | Enable a profile |
| `disable USERNAME` | Soft-disable a profile (keeps history) |
| `preview USERNAME --target test` | Fetch latest post and send embed to test webhook |
| `check-once` | Run a single polling cycle across all enabled profiles |
| `run` | Run continuously on a schedule |
| `status` | Show config, webhooks, and per-profile health |
| `retry-pending` | Retry any posts that failed to notify |

## Configuration

Copy `.env.example` to `.env` and set:

| Variable | Default | Description |
|---|---|---|
| `DISCORD_MAIN_WEBHOOK_URL` | — | Main Discord webhook for notifications |
| `DISCORD_TEST_WEBHOOK_URL` | — | Test webhook for previews |
| `CHECK_INTERVAL_MINUTES` | `45` | Minutes between poll cycles |
| `CHECK_JITTER_MINUTES` | `10` | Random jitter per cycle |
| `MAX_POSTS_PER_PROFILE_CHECK` | `3` | Max posts fetched per profile per check |
| `MAX_NOTIFICATIONS_PER_PROFILE_PER_CHECK` | `2` | Max notifications sent per profile per check |
| `LOG_LEVEL` | `INFO` | Python log level |
| `INSTAGRAM_LOGIN_USERNAME` | — | Optional — enables session-based access |
| `INSTAGRAM_SESSION_FILE` | `./data/instaloader-session` | Path to saved Instaloader session |

## Architecture

```
app/
  main.py               CLI entry point
  config.py             pydantic-settings from .env
  models.py             InstagramPost, MonitoredProfile, StoredPost dataclasses
  db.py                 SQLite CRUD (profiles, posts, notifications)
  instagram_client.py   Instaloader wrapper (anonymous + optional session)
  embed_builder.py      InstagramPost -> Discord embed payload
  discord_webhook.py    aiohttp webhook sender with 429 retry
  monitor.py            Core detection and notification logic
  scheduler.py          APScheduler with jitter
  logging_setup.py      Structured stdout logging
tests/
systemd/
```

All Instagram objects are wrapped in plain dataclasses so the rest of the app is decoupled from Instaloader.

## Systemd deployment

```bash
sudo cp systemd/ig-monitor.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ig-monitor
```

## Testing

```bash
python -m pytest tests/ -v
```

## Linting

```bash
python -m ruff check app/ tests/
```

## Intentional non-goals

- No mass scraping or story monitoring
- No private account tracking
- No login-wall bypassing
- No media downloading or rehosting
- No public multi-server SaaS bot
