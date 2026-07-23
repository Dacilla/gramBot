# CLAUDE.md

This file provides guidance to Claude when working with code in this repository.

## Project overview

gramBot is a Python webhook-only service that monitors public Instagram profiles and posts new uploads to Discord via webhooks. No Discord bot account is required. The core service runs as a daemon with APScheduler-based polling.

Instagram data is fetched via a headless Chromium browser orchestrated by [crawlee-python](https://github.com/apify/crawlee-python), which provides browser-fingerprint generation (via `browserforge`'s `DefaultFingerprintGenerator`), persistent-context management, and session/cookie helpers. The client intercepts GraphQL responses fired by IG's own page JavaScript and selects the one whose body contains the timeline key — either the v1 shape `xdt_api__v1__feed__user_timeline_graphql_connection` (current) or the legacy `edge_owner_to_timeline_media`. Response-shape matching (rather than URL-substring matching) is required because IG fires several `/graphql/query` requests per profile page in unpredictable order, so a URL match alone would occasionally grab the wrong query.

## Build and test commands

```bash
# Install dependencies (crawlee-python pulls Playwright; Chromium is required too)
pip install -r requirements.txt
playwright install chromium   # crawlee-python uses Playwright under the hood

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
app/instagram_client.py      crawlee-python + Playwright async Instagram client — fingerprinted persistent Chromium context, response-shape GraphQL matching, retries, auto-login
app/embed_builder.py         InstagramPost → Discord embed(s) — carousel, video, image
app/discord_webhook.py       aiohttp → Discord webhook POST with 429 retry
app/monitor.py               Core loop: fetch posts, dedupe by shortcode, notify, update DB, auto-login orchestrator
app/scheduler.py             APScheduler with configurable interval + jitter
app/logging_setup.py         Structured stdout logger ("igmonitor")

login.py                     One-shot auth setup — `python login.py` (cookie paste) or `python login.py --form` (drive IG login form using INSTAGRAM_LOGIN_USERNAME/PASSWORD)
```

## Key design decisions

- **crawlee-python over raw Playwright.** The persistent Chromium context is managed by `crawlee.browsers.BrowserPool.with_default_plugin(...)`. A `DefaultFingerprintGenerator` (via `browserforge`) produces an internally-consistent Chrome fingerprint (UA + viewport + locale + navigator + headers), masking the playwright/automation tells that IG blocks. Cookies persist in `data/browser-data/` (Playwright persistent-context semantics survive via crawlee's `user_data_dir` option). Requires `playwright install chromium`.
- **GraphQL response-shape matching, not URL matching.** The client registers `page.on('response', ...)` and inspects every `/graphql/query` response, keeping the one whose body contains the timeline key — either the v1 shape `xdt_api__v1__feed__user_timeline_graphql_connection` (current) or the legacy `edge_owner_to_timeline_media`. IG fires multiple GraphQL queries on profile pages in unpredictable order; a URL-substring match alone could grab the wrong query (timeline vs user-info vs pinned-collection). The `_parse_node` parser works against the timeline node structure regardless of which GraphQL query delivered it. The parser also supports both response shapes (v1 and legacy) so a future or partial rollout of either doesn't break us.
- **Stealth via init script.** A `post_page_create_hook` on the BrowserPool injects `STEALTH_JS` (`navigator.webdriver` removal, fake `window.chrome`, fake plugins, etc.) once per persistent context.
- **Retries with backoff.** `fetch_latest_posts` retries transient `InstagramAPIError`s up to 3 times (5s / 15s / 30s with jitter). Auth/NotFound/Private errors are not retried (would just keep failing the same way).
- **Session keepalive via daemon usage.** Instagram's `sessionid` is refreshed server-side on every use; it dies only after ~90 days of *inactivity*, not 90 days absolute. The daemon polling every 35–55 min keeps the session warm indefinitely; the only failure mode is the daemon being down for weeks. On session death: alert to Discord; if `INSTAGRAM_LOGIN_USERNAME` + `INSTAGRAM_LOGIN_PASSWORD` are set, attempt `client.auto_login()` once per `check_all_profiles` cycle (limited by `_auto_login_attempted` reset each cycle) and retry the failed profile. `auto_login` itself clears any stale/expired session cookies before driving the form (so IG serves the real login form rather than bouncing to a challenge page), best-effort dismisses IG interstitials (cookie-consent dialogs and the "we suspect automated behaviour" warning), and detects challenge pages. If IG serves a scraping-warning / checkpoint page (`_is_challenge_url`) instead of the login form, `auto_login` raises a clear `InstagramAuthError` and the monitor alerts that the account is flagged and needs a manual login — it no longer misreports a blocked login as a successful session refresh. IG still frequently challenges automated logins (SMS/email checkpoint, anti-automation flag); see README for caveats.
- **Persistent browser context.** Cookies stored in `data/browser-data/`. On first run, authenticate by running `login.py` to inject your Instagram cookies from a real browser session (or use `login.py --form` with credentials in `.env`).
- **Shortcode as dedupe key.** Instagram shortcodes are globally unique. The `posts` table prevents double-notification by `shortcode` primary key.
- **Baseline enforcement.** `add-profile --baseline-latest` fetches the current latest non-pinned post and stores its shortcode as `last_seen_shortcode`. On the first check, posts at or before the baseline are skipped — no notification spam.
- **Pinned post filtering.** Instagram returns pinned posts first in the timeline. The client filters them out so baselines and notifications always target the actual most recent post.
- **Carousel support.** Multi-image posts (GraphSidecar) send one embed per image, up to 10 per Discord message. Albums with >10 images are split across multiple webhook messages, with a "X more on Instagram" note.
- **Video handling.** Video posts (GraphVideo) get a "New Instagram video" title and full-width thumbnail image. Footer indicates media type.
- **Sequential checks, not concurrent.** Profiles are checked one at a time to keep request volume low.
- **No secrets in logs.** `discord_webhook.py` redacts webhook URLs with a regex before logging.
- **WAL mode.** SQLite uses WAL journal mode so a future Discord commands bot can read concurrently.

## Database tables

- `monitored_profiles` — one row per tracked username, with enable state, last-check timestamps, last error, baseline shortcode
- `posts` — every seen post by shortcode, with `notified_main_at` / `notified_test_at` timestamps
- `settings` — key-value store (reserved for future use)

## Testing approach

- `tests/conftest.py` — fixtures for temp SQLite DBs and mocked settings
- `tests/test_db.py` — CRUD operations, duplicate inserts, notification tracking
- `tests/test_embed_builder.py` — caption formatting, embed structure, edge cases
- Instagram and Discord I/O are not tested directly (network-dependent); the `InstagramClient` itself is integration-tested only via mocked `BrowserPool` fixtures in `tests/test_instagram_client.py`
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
