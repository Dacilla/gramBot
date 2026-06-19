# gramBot

> Instagram-to-Discord artist upload monitor

A small self-hosted Python service that monitors a fixed set of public Instagram profiles and posts newly detected uploads into a Discord server using webhooks.

Uses a headless Chromium browser (Playwright) to fetch profile data — no GraphQL hash chasing, no API rate-limiting cat-and-mouse.

## Features

- Detects new Instagram posts/reels/carousels by shortcode deduplication
- Full carousel album support — every image gets its own embed, up to 10 per message
- Video posts get "New Instagram video" title with full-width thumbnail
- Pinned posts are automatically filtered out so baselines and notifications target the real most recent post
- Sends clean Discord embeds with captions, media type, timestamp, and full-width image
- Separate main and test webhooks for safe previewing
- SQLite storage with WAL mode for safe concurrent access
- APScheduler with configurable interval and jitter
- Per-profile error isolation — one failed profile never stops the rest
- 429 retry handling for Discord rate limits
- URL redaction in logs (never logs full webhook URLs)
- Authenticated access via browser cookies with Playwright persistent context

## Quick start

```bash
git clone https://github.com/Dacilla/gramBot.git
cd gramBot

python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
playwright install chromium

cp .env.example .env
# Edit .env with your Discord webhook URLs and Instagram login username

python -m app.main init-db

# Inject Instagram cookies for authenticated access (run once)
python login.py
# Paste your sessionid, csrftoken, and ds_user_id from your browser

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
| `add-profile USERNAME --baseline-latest` | Add a profile (baselines the latest non-pinned post, no spam) |
| `remove-profile USERNAME` | Remove a profile and its post history |
| `list-profiles` | List all profiles with last-check status |
| `enable USERNAME` | Enable a profile |
| `disable USERNAME` | Soft-disable a profile (keeps history) |
| `preview USERNAME --target test` | Fetch latest post and send embed to test (or main) webhook |
| `check-once --target test` | Run a single polling cycle (default: main webhook) |
| `run` | Run continuously on a schedule |
| `status` | Show config, webhooks, and per-profile health |
| `retry-pending` | Retry any posts that failed to notify |

## Authentication

The monitor uses a persistent Chromium browser session for Instagram access. Cookies are stored in `data/browser-data/`.

### Initial authentication

To authenticate, extract these three cookies from your logged-in browser session (DevTools → Application → Cookies → instagram.com):
- `sessionid`
- `csrftoken`
- `ds_user_id`

Then run `python login.py` and paste them when prompted. The session is persisted across restarts.

### Cookie expiration

Instagram sessions periodically expire (typically every few weeks). If the monitor reports "401" errors or "Profile not found" for all profiles, the cookies are stale. Delete `data/browser-data/` and re-run `python login.py` with fresh cookies from a live browser session.

Set `INSTAGRAM_LOGIN_USERNAME` in `.env` to the username associated with the cookies.

## Configuration

Copy `.env.example` to `.env` and set:

| Variable | Default | Description |
|---|---|---|
| `DISCORD_MAIN_WEBHOOK_URL` | — | Main Discord webhook for notifications |
| `DISCORD_TEST_WEBHOOK_URL` | — | Test webhook for previews |
| `CHECK_INTERVAL_MINUTES` | `45` | Minutes between poll cycles |
| `CHECK_JITTER_MINUTES` | `10` | Random jitter per cycle (actual interval: 35–55 min) |
| `MAX_POSTS_PER_PROFILE_CHECK` | `3` | Max posts fetched per profile per check |
| `MAX_NOTIFICATIONS_PER_PROFILE_PER_CHECK` | `2` | Max notifications sent per profile per check |
| `LOG_LEVEL` | `INFO` | Python log level |
| `INSTAGRAM_LOGIN_USERNAME` | — | Instagram username (for session validation) |

## Architecture

```
app/
  main.py               CLI entry point
  config.py             pydantic-settings from .env
  models.py             InstagramPost, MonitoredProfile, StoredPost dataclasses
  db.py                 SQLite CRUD (profiles, posts, notifications)
  instagram_client.py   Playwright-based async Instagram client
  embed_builder.py      InstagramPost → Discord embed payload(s)
  discord_webhook.py    aiohttp webhook sender with 429 retry
  monitor.py            Core detection and notification logic
  scheduler.py          APScheduler with jitter
  logging_setup.py      Structured stdout logging
login.py                One-shot cookie injection for Instagram auth
tests/
systemd/
```

Instagram data is fetched by intercepting the GraphQL query (`/graphql/query`) response on profile pages. Instagram deprecated the REST `web_profile_info` endpoint in mid-2026. Carousel posts include `edge_sidecar_to_children` which provides all child images.

## Systemd deployment

```bash
# Edit systemd/ig-monitor.service to match your install path and user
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
