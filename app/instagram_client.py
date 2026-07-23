import asyncio
import logging
import random
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from playwright.async_api import Page, TimeoutError as PWTimeout

try:
    from crawlee.browsers import BrowserPool, CrawleePage
    from crawlee.fingerprint_suite import (
        DefaultFingerprintGenerator,
        HeaderGeneratorOptions,
    )
    _CRAWLEE_AVAILABLE = True
except ImportError:  # pragma: no cover
    _CRAWLEE_AVAILABLE = False
    BrowserPool = None  # type: ignore[assignment, misc]
    CrawleePage = None  # type: ignore[assignment, misc]
    DefaultFingerprintGenerator = None  # type: ignore[assignment, misc]
    HeaderGeneratorOptions = None  # type: ignore[assignment, misc]

from .config import get_settings
from .models import InstagramPost

logger = logging.getLogger("igmonitor.instagram")


class InstagramAPIError(Exception):
    """Base class for Instagram API failures."""


class InstagramAuthError(InstagramAPIError):
    """Session is no longer authenticated (HTTP 401/403) or login form was shown."""


class InstagramNotFoundError(InstagramAPIError):
    """Profile does not exist or is unreachable."""


class InstagramPrivateError(InstagramAPIError):
    """Profile is private and not accessible to this session."""


GRAPHQL_PATH_RE = re.compile(r"/graphql/query")

# IG migrated mid-2026 from legacy web GraphQL (`edge_owner_to_timeline_media`)
# to the v1-API-wrapped-in-GraphQL shape: `xdt_api__v1__feed__user_timeline_graphql_connection`.
# The response now wraps the timeline under that key, with `xdt_viewer.user`
# holding the private/user-info fields. Robust detection: accept either shape
# and parse by inspection. Body-bytes content-match is used so we don't depend
# on URL ordering across the several GraphQL queries IG fires per profile page.
TIMELINE_MARKER_V1 = b"xdt_api__v1__feed__user_timeline_graphql_connection"
TIMELINE_MARKER_LEGACY = b"edge_owner_to_timeline_media"
TIMELINE_KEY_V1 = "xdt_api__v1__feed__user_timeline_graphql_connection"
TIMELINE_KEY_LEGACY = "edge_owner_to_timeline_media"
VIEWER_USER_KEY_V1 = "xdt_viewer"

# IG has renamed the login form fields more than once (username->email,
# password->pass). Detect the login form by the presence of *any*
# password-type input; fill by input type rather than by name.
LOGIN_FORM_DETECT_SELECTOR = 'input[type="password"]'
LOGIN_USERNAME_SELECTORS = (
    'input[name="username"]',
    'input[name="email"]',
    'input[type="text"]',
)
LOGIN_PASSWORD_SELECTORS = (
    'input[name="password"]',
    'input[name="pass"]',
    'input[type="password"]',
)
LOGIN_SUBMIT_SELECTORS = (
    'button[type="submit"]',
    'input[type="submit"]',
    'button:has-text("Log in")',
    'button:has-text("Sign up")',
)

# Instagram intercepts flagged / automated sessions with interstitials that are
# NOT the login form. If we only check for a login form we misreport these as
# "session expired" or "timed out". Detect them so we can surface an accurate,
# actionable error and stop trying to drive the (blocked) login form.
CHALLENGE_URL_MARKERS = (
    "/accounts/scraping_warning/",
    "/accounts/challenge/",
    "/challenge/",
    "/accounts/checkpoint/",
    "/suspicious/",
    "/accounts/login/two_factor/",
)

# Buttons on IG interstitials we best-effort dismiss: cookie/consent dialogs,
# the "we suspect automated behaviour" warning, and "save login info" prompts.
INTERSTITIAL_DISMISS_TEXTS = (
    "Dismiss",
    "I understand",
    "Continue",
    "Accept",
    "Allow all cookies",
    "Allow cookies",
    "Only allow essential cookies",
    "Not now",
    "Save info",
)

RETRY_BACKOFF_SECONDS = (5, 15, 30)
RESPONSE_TIMEOUT_SECONDS = 20
AUTH_PROBE_TIMEOUT_SECONDS = 20

# Pagination / backfill behaviour.
# When the monitor is restarted after being down for a while, it walks
# backwards through the timeline (one GraphQL page per scroll) until it
# either finds the last post it already notified, hits no more pages, or
# reaches the per-profile backfill cap. The cap protects against pathological
# accounts (e.g. an artist posting 5x/day for a year) flooding Discord.
BACKFILL_MAX_PAGES_PER_PROFILE = 15      # ~180 posts at 12/page
BACKFILL_MAX_POSTS_PER_PROFILE = 100     # safety valve against flooding Discord
PAGE_WAIT_SECONDS = 8                    # how long to wait for the next page
SCROLL_WAIT_SECONDS = 1.0                # pause between scrolls within a page

STEALTH_JS = r"""
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
if (!window.chrome) {
    window.chrome = { runtime: {}, loadTimes: () => ({}), csi: () => ({}), app: {} };
}
Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
const __pwPermissionsQuery = window.navigator.permissions && window.navigator.permissions.query;
if (__pwPermissionsQuery) {
    window.navigator.permissions.query = (p) =>
        p && p.name === 'notifications'
            ? Promise.resolve({ state: Notification.permission })
            : __pwPermissionsQuery(p);
}
"""


def _browser_launch_args(settings) -> list[str]:
    args = [
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--disable-blink-features=AutomationControlled",
    ]
    if getattr(settings, "instagram_proxy_url", ""):
        args.append(f"--proxy-server={settings.instagram_proxy_url}")
    return args


def _build_pool(settings) -> "BrowserPool":
    if not _CRAWLEE_AVAILABLE:
        raise RuntimeError(
            "crawlee-python is not installed. "
            "Run `pip install -r requirements.txt`."
        )

    browser_dir = Path(settings.database_path).parent / "browser-data"
    browser_dir.mkdir(parents=True, exist_ok=True)

    fingerprint_generator: Optional["DefaultFingerprintGenerator"] = None
    try:
        fingerprint_generator = DefaultFingerprintGenerator(
            header_options=HeaderGeneratorOptions(
                browsers=["chrome"],
                locales=["en-US", "en"],
            ),
        )
    except Exception:
        logger.exception("Could not initialise crawlee fingerprint generator")

    pool = BrowserPool.with_default_plugin(
        browser_type="chromium",
        user_data_dir=browser_dir,
        headless=settings.instagram_headless,
        use_incognito_pages=False,
        browser_launch_options={"args": _browser_launch_args(settings)},
        fingerprint_generator=fingerprint_generator,
    )

    _inject_stealth_js = STEALTH_JS

    @pool.post_page_create_hook
    async def _stealth(crawlee_page: "CrawleePage", _controller) -> None:  # noqa: ANN001
        try:
            await crawlee_page.page.context.add_init_script(_inject_stealth_js)
        except Exception:
            logger.exception("Failed to inject stealth init script")

    return pool


async def _first_visible(page: Page, selectors: tuple[str, ...], timeout: float = 15000):
    """Return the first locator among `selectors` that becomes visible.

    Returns None on timeout.
    """
    deadline = asyncio.get_event_loop().time() + timeout / 1000
    while asyncio.get_event_loop().time() < deadline:
        for sel in selectors:
            loc = page.locator(sel).first
            try:
                if await loc.count() > 0 and await loc.is_visible():
                    return loc
            except Exception:
                continue
        await asyncio.sleep(0.2)
    return None


async def login_form_present(page: Page) -> bool:
    """True if an IG login form (any password-type input) is visible on the page."""
    try:
        url = page.url
        if "/accounts/login" in url or "/login" in url:
            return True
        loc = page.locator(LOGIN_FORM_DETECT_SELECTOR).first
        if await loc.count() == 0:
            return False
        try:
            return await loc.is_visible()
        except Exception:
            return True
    except Exception:
        return False


def _is_challenge_url(url: str) -> bool:
    """True if the URL is an Instagram challenge / anti-automation interstitial."""
    return any(marker in (url or "") for marker in CHALLENGE_URL_MARKERS)


async def _dismiss_interstitials(page: Page) -> None:
    """Best-effort click of the first visible IG interstitial/dismiss button."""
    for text in INTERSTITIAL_DISMISS_TEXTS:
        try:
            btn = page.locator(f'button:has-text("{text}")')
            if await btn.count() > 0 and await btn.first.is_visible():
                await btn.first.click()
                await page.wait_for_timeout(1000)
                return
        except Exception:
            continue


async def _probe_logged_in(page: Page) -> bool:
    """Probe whether the persistent context still has a live Instagram session.

    Opens the IG home page. If IG redirects to /accounts/login/ or shows the
    login form, we treat the session as expired. We check by *input type*
    (password field presence) rather than by field name, so this keeps
    working through IG's periodic login-form field renames.
    """
    try:
        await page.goto(
            "https://www.instagram.com/",
            timeout=AUTH_PROBE_TIMEOUT_SECONDS * 1000,
            wait_until="domcontentloaded",
        )
        await page.wait_for_timeout(2500)
        await _dismiss_interstitials(page)
        if _is_challenge_url(page.url):
            return False
        return not await login_form_present(page)
    except Exception:
        logger.exception("Login probe failed")
        return False


async def _drive_login_form(page: Page, username: str, password: str) -> bool:
    """Fill and submit the IG login form. Returns True if login succeeds.

    Filling is done by *input type* rather than by `name`, because IG has
    renamed its login fields more than once (username->email, password->pass).
    We pick the first visible text input for the handle and the first visible
    password input for the password, then submit by whichever submit element
    is present (button OR input[type="submit"]).
    """
    try:
        # A stale/expired session cookie can make IG bounce /accounts/login/
        # to a challenge page that has no password field (so the login form
        # "never appears"). Clear cookies first so the real form is served.
        try:
            await page.context.clear_cookies()
        except Exception:
            logger.debug("Could not clear cookies before login")

        await page.goto(
            "https://www.instagram.com/accounts/login/",
            timeout=AUTH_PROBE_TIMEOUT_SECONDS * 1000,
            wait_until="domcontentloaded",
        )
        await page.wait_for_timeout(2500)

        # Cookie / consent dialogs (EU users). Best-effort dismissal.
        try:
            for text in ("Accept", "Allow all cookies", "Allow cookies", "Only allow essential cookies"):
                accept = page.locator(f'button:has-text("{text}")')
                if await accept.count() > 0 and await accept.first.is_visible():
                    await accept.first.click()
                    await page.wait_for_timeout(500)
                    break
        except Exception:
            pass

        # Wait for the password field as a signal that the form is rendered.
        await page.wait_for_selector(LOGIN_FORM_DETECT_SELECTOR, timeout=15000)

        username_field = await _first_visible(page, LOGIN_USERNAME_SELECTORS, timeout=5000)
        if username_field is None:
            raise InstagramAPIError(
                "Login form appeared but no username/email text input was visible"
            )
        await username_field.fill(username)

        password_field = await _first_visible(page, LOGIN_PASSWORD_SELECTORS, timeout=5000)
        if password_field is None:
            raise InstagramAPIError(
                "Login form appeared but no password input was visible"
            )
        await password_field.fill(password)

        submit = await _first_visible(page, LOGIN_SUBMIT_SELECTORS, timeout=5000)
        if submit is not None:
            await submit.click()
        else:
            # Fallback: submit the form by pressing Enter on the password field.
            await password_field.press("Enter")

        try:
            await page.wait_for_url(
                lambda url: "/accounts/login" not in url,
                timeout=20000,
            )
        except PWTimeout:
            pass
        await page.wait_for_timeout(3000)
        await _dismiss_interstitials(page)
        if _is_challenge_url(page.url):
            raise InstagramAuthError(
                "Instagram flagged this login as automated "
                f"({page.url}); log in manually via a real browser to clear "
                "the checkpoint before automated access can resume."
            )
        return await _probe_logged_in(page)
    except PWTimeout as exc:
        raise InstagramAPIError(f"Login form never appeared: {exc}") from exc
    except InstagramAPIError:
        raise
    except Exception as exc:
        logger.exception("Login form submission failed")
        raise InstagramAPIError(f"Login form submission failed: {exc}") from exc


def _pick_image_url(node: dict) -> Optional[str]:
    """Best image URL from a v1-shape node's `image_versions2.candidates`.

    The candidates list is sorted by the IG API; pick the highest-resolution
    by `width * height`. Falls back to `thumbnail_src`-style legacy fields
    when present. Returns None if nothing usable was found.
    """
    iv = node.get("image_versions2")
    if isinstance(iv, dict):
        cands = iv.get("candidates") or []
        if cands:
            best = max(
                cands,
                key=lambda c: (c.get("width") or 0) * (c.get("height") or 0),
            )
            url = best.get("url")
            if url:
                return url
    # Legacy web-GraphQL fallback paths
    return node.get("display_url") or node.get("thumbnail_src")


def _pick_video_url(node: dict) -> Optional[str]:
    """First (highest-quality) entry from `video_versions`, or legacy `video_url`."""
    vv = node.get("video_versions")
    if isinstance(vv, list) and vv:
        for entry in vv:
            if isinstance(entry, dict) and entry.get("url"):
                return entry["url"]
    return node.get("video_url")


def _caption_text(node: dict) -> Optional[str]:
    """Caption text from v1 (`caption.text`) or legacy (`edge_media_to_caption`)."""
    cap = node.get("caption")
    if isinstance(cap, dict) and cap.get("text"):
        return cap["text"][:2000]
    if cap is None and node.get("edge_media_to_caption"):
        edges = node["edge_media_to_caption"].get("edges", [])
        if edges:
            text = edges[0].get("node", {}).get("text")
            if text:
                return text[:2000]
    if isinstance(cap, str):
        return cap[:2000]
    return None


def _is_pinned(node: dict) -> bool:
    """Pinned-post detection across both response shapes.

    v1: `timeline_pinned_user_ids` is a non-empty list when the post is pinned
    by the viewer. Legacy: `pinned_for_users` is a non-empty list/truthy.
    """
    pin_ids = node.get("timeline_pinned_user_ids")
    if isinstance(pin_ids, list) and pin_ids:
        return True
    pinned_for = node.get("pinned_for_users")
    if pinned_for:
        return True
    return False


def _parse_node(node: dict, username: str) -> InstagramPost:
    # Shortcode: v1 uses `code` (string); legacy uses `shortcode`.
    shortcode = node.get("code") or node.get("shortcode")
    if not shortcode:
        raise InstagramAPIError(
            "Post node missing shortcode/code field — unexpected response shape"
        )

    taken_at: Optional[datetime] = None
    ts = node.get("taken_at") or node.get("taken_at_timestamp")
    if ts:
        try:
            taken_at = datetime.fromtimestamp(int(ts), tz=timezone.utc)
        except (TypeError, ValueError):
            taken_at = None

    caption = _caption_text(node)

    # v1 `media_type` is int: 1=image, 2=video, 8=carousel. Legacy uses
    # `__typename` strings "GraphImage"/"GraphVideo"/"GraphSidecar".
    media_type_int = node.get("media_type")
    typename = node.get("__typename", "")
    if media_type_int is not None:
        if media_type_int == 2:
            media_type: str = "video"
            is_video = True
        elif media_type_int == 8:
            media_type = "carousel"
            is_video = False
        else:
            media_type = "image"
            is_video = False
    elif typename:
        if typename == "GraphVideo":
            media_type = "video"
            is_video = True
        elif typename == "GraphSidecar":
            media_type = "carousel"
            is_video = False
        else:
            media_type = "image"
            is_video = False
    else:
        media_type = "image"
        is_video = bool(node.get("is_video", False))

    video_url = _pick_video_url(node) if is_video else node.get("video_url")
    image_url = _pick_image_url(node)

    children: Optional[list[dict]] = None
    if media_type == "carousel":
        raw_children = node.get("carousel_media")
        if isinstance(raw_children, list) and raw_children:
            children = []
            for child in raw_children:
                child_mt = child.get("media_type")
                child_is_video = child_mt == 2 if child_mt is not None else bool(child.get("is_video", False))
                children.append({
                    "display_url": _pick_image_url(child),
                    "shortcode": child.get("code") or child.get("shortcode"),
                    "is_video": child_is_video,
                    "video_url": _pick_video_url(child) if child_is_video else child.get("video_url"),
                })
        elif node.get("edge_sidecar_to_children"):
            # Legacy fallback
            child_edges = node["edge_sidecar_to_children"].get("edges", [])
            if child_edges:
                children = []
                for child_edge in child_edges:
                    child = child_edge.get("node", {})
                    children.append({
                        "display_url": child.get("display_url") or _pick_image_url(child),
                        "shortcode": child.get("shortcode") or child.get("code"),
                        "is_video": child.get("is_video", False),
                        "video_url": child.get("video_url") or _pick_video_url(child),
                    })

    return InstagramPost(
        username=username,
        shortcode=shortcode,
        url=f"https://www.instagram.com/p/{shortcode}/",
        taken_at=taken_at,
        caption=caption,
        media_type=media_type,
        thumbnail_url=image_url,
        is_video=is_video,
        video_url=video_url,
        children=children,
    )


class InstagramClient:
    """Long-lived Instagram client backed by a crawlee BrowserPool.

    Uses a persistent Chromium profile (cookies + localStorage at
    ``data/browser-data/``) and crawlee-python's fingerprint_suite so the
    browser looks like a real Chrome rather than an automation tool.
    """

    def __init__(self) -> None:
        self._pool: Optional["BrowserPool"] = None
        self._auth_state: Optional[bool] = None

    async def __aenter__(self) -> "InstagramClient":
        settings = get_settings()
        self._pool = _build_pool(settings)
        await self._pool.__aenter__()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    async def close(self) -> None:
        pool = self._pool
        self._pool = None
        self._auth_state = None
        if pool is not None:
            try:
                await pool.__aexit__(None, None, None)
            except Exception:
                logger.exception("Failed to shut down crawlee BrowserPool")

    async def _new_page(self) -> Page:
        pool = self._pool
        if pool is None:
            raise RuntimeError("InstagramClient used outside of `async with`")
        crawlee_page: "CrawleePage" = await pool.new_page()
        return crawlee_page.page

    async def fetch_latest_posts(
        self,
        username: str,
        count: int = 3,
        *,
        backfill_to: Optional[str] = None,
    ) -> list[InstagramPost]:
        """Fetch up to ``count`` latest posts for ``username``.

        If ``backfill_to`` is the shortcode of a previously-notified post,
        paginate backwards through the timeline (up to
        ``BACKFILL_MAX_PAGES_PER_PROFILE`` pages / ``BACKFILL_MAX_POSTS_PER_PROFILE``
        posts safety cap) until we either encounter that shortcode, exhaust
        the timeline (``has_next_page=false``), or hit the cap. When
        ``backfill_to`` is None (steady state), only the first page is fetched
        — same behaviour as before. The retried transient errors get the
        usual backoff; auth / not-found / private are not retried.
        """
        username = username.strip().lower()
        logger.debug(
            "Fetching up to %d posts for @%s (backfill_to=%r)",
            count, username, backfill_to,
        )

        last_exc: Optional[Exception] = None
        for attempt in range(len(RETRY_BACKOFF_SECONDS) + 1):
            try:
                return await self._fetch_pages(
                    username,
                    count=count,
                    backfill_to=backfill_to,
                )
            except InstagramAuthError:
                raise
            except (InstagramNotFoundError, InstagramPrivateError):
                raise
            except InstagramAPIError as exc:
                last_exc = exc
                if attempt < len(RETRY_BACKOFF_SECONDS):
                    delay = RETRY_BACKOFF_SECONDS[attempt] * (
                        0.5 + random.random()
                    )
                    logger.warning(
                        "Instagram fetch failed for @%s (attempt %d/%d): %s — retrying in %.1fs",
                        username,
                        attempt + 1,
                        len(RETRY_BACKOFF_SECONDS) + 1,
                        exc,
                        delay,
                    )
                    await asyncio.sleep(delay)
                else:
                    raise

        if last_exc is not None:
            raise last_exc
        raise InstagramAPIError("fetch_latest_posts: unreachable")

    async def _fetch_pages(
        self,
        username: str,
        count: int,
        backfill_to: Optional[str],
    ) -> list[InstagramPost]:
        """Open the profile, capture the first GraphQL timeline response,
        and (if ``backfill_to`` is set) scroll to load more pages until
        either that shortcode is found, no more pages remain, or the
        safety cap is hit.
        """
        page = await self._new_page()

        # Each entry: (status, edges_list_of_dicts, has_next_page, end_cursor_or_None)
        captured_pages: list[tuple[int, list[dict], bool, Optional[str]]] = []
        all_nodes: list[dict] = []          # flat ordered (pinned filtered, deduped)
        seen_shortcodes: set[str] = set()
        first_response_seen = asyncio.Event()
        # Deferred error from the first timeline response, surfaced after the
        # wait_for loop completes. Empty list = no error.
        deferred_error: list[Exception] = []

        async def _on_response(resp) -> None:  # noqa: ANN001
            if not GRAPHQL_PATH_RE.search(resp.url):
                return
            try:
                body = await resp.body()
            except Exception:
                return
            if TIMELINE_MARKER_V1 not in body and TIMELINE_MARKER_LEGACY not in body:
                return
            try:
                data = await resp.json()
            except Exception:
                logger.warning("Timeline GraphQL response was not JSON")
                return

            status = resp.status
            is_first = not captured_pages

            if status in (401, 403):
                captured_pages.append((status, [], False, None))
                if is_first:
                    first_response_seen.set()
                return
            if status in (404, 429) or status != 200:
                captured_pages.append((status, [], False, None))
                if is_first:
                    first_response_seen.set()
                return

            edges, has_next, end_cursor, is_private, user_present = (
                self._extract_timeline(data)
            )

            if is_first and not user_present:
                deferred_error.append(
                    InstagramNotFoundError(
                        f"Profile @{username} not found (no viewer in response)"
                    )
                )
                captured_pages.append((status, [], False, None))
                first_response_seen.set()
                return
            if is_first and not edges and is_private:
                deferred_error.append(
                    InstagramPrivateError(f"Profile @{username} is private")
                )
                captured_pages.append((status, [], False, None))
                first_response_seen.set()
                return

            # Dedupe shortcode across pages (IG occasionally resends a boundary post)
            new_edges: list[dict] = []
            for edge in edges:
                node = edge.get("node") or {}
                sc = node.get("code") or node.get("shortcode")
                if not sc or sc in seen_shortcodes:
                    continue
                if _is_pinned(node):
                    continue
                seen_shortcodes.add(sc)
                new_edges.append(node)
            captured_pages.append((status, new_edges, has_next, end_cursor))
            if is_first:
                first_response_seen.set()

        page.on("response", _on_response)

        try:
            await page.goto(
                f"https://www.instagram.com/{username}/",
                timeout=RESPONSE_TIMEOUT_SECONDS * 1000,
                wait_until="domcontentloaded",
            )

            # Wait for the first timeline page (or auth/login-wall response)
            try:
                await asyncio.wait_for(
                    first_response_seen.wait(),
                    timeout=RESPONSE_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError:
                pass  # fall through; grace window below

            # Grace window in case the timeline query arrived slightly after
            # domcontentloaded (sometimes observed on profile pages).
            if not captured_pages:
                await asyncio.sleep(3.0)

            if _is_challenge_url(page.url):
                logger.warning(
                    "Instagram is challenging the session for @%s (%s) — "
                    "account flagged for automated behaviour",
                    username, page.url,
                )
                raise InstagramAuthError(
                    f"Instagram is challenging this session for @{username} "
                    f"({page.url}); the account is flagged for automated "
                    f"behaviour — log in manually to clear the checkpoint."
                )

            if await login_form_present(page):
                logger.warning(
                    "Login form present after navigating to @%s — session expired",
                    username,
                )
                raise InstagramAuthError(
                    f"Instagram shows the login form for @{username}; "
                    f"session expired or revoked"
                )

            if not captured_pages:
                raise InstagramAPIError(
                    f"Timed out waiting for Instagram GraphQL timeline response "
                    f"for @{username}"
                )

            # Surface any deferred error from the first response (NotFound/Private).
            if deferred_error:
                raise deferred_error[0]

            # Inspect first-page HTTP status.
            first = captured_pages[0][0]
            if first in (401, 403):
                raise InstagramAuthError(
                    f"HTTP {first} from Instagram — session expired or revoked; "
                    f"re-inject cookies via login.py or set INSTAGRAM_LOGIN_PASSWORD"
                )
            if first == 404:
                raise InstagramNotFoundError(
                    f"HTTP 404 — profile @{username} not found"
                )
            if first == 429:
                raise InstagramAPIError("HTTP 429 from Instagram — rate limited")
            if first != 200:
                raise InstagramAPIError(
                    f"HTTP {first} from Instagram GraphQL for @{username}"
                )

            # Collect nodes from the first page
            for _status, edges, _has_next, _end_cursor in captured_pages:
                all_nodes.extend(edges)

            # Paginate to backfill if requested and there is more to fetch.
            # Stop conditions:
            #   - backfill_to shortcode found in `all_nodes`
            #   - no more pages (has_next=False on the last captured page)
            #   - hit BACKFILL_MAX_PAGES_PER_PROFILE pages
            #   - hit BACKFILL_MAX_POSTS_PER_PROFILE accumulated nodes
            if backfill_to:
                stop_backfill = self._has_shortcode(all_nodes, backfill_to)
                last_has_next = captured_pages[-1][2] if captured_pages else False

                while (
                    not stop_backfill
                    and last_has_next
                    and len(captured_pages) < BACKFILL_MAX_PAGES_PER_PROFILE
                    and len(all_nodes) < BACKFILL_MAX_POSTS_PER_PROFILE
                ):
                    prev_count = len(captured_pages)
                    try:
                        await page.evaluate(
                            "window.scrollTo(0, document.body.scrollHeight)"
                        )
                    except Exception:
                        logger.debug("Scroll-to-bottom failed mid-backfill")
                        break

                    give_up_at = asyncio.get_event_loop().time() + PAGE_WAIT_SECONDS
                    while (
                        len(captured_pages) == prev_count
                        and asyncio.get_event_loop().time() < give_up_at
                    ):
                        await asyncio.sleep(0.3)

                    if len(captured_pages) == prev_count:
                        logger.debug(
                            "Backfill for @%s: no new GraphQL page after scroll — stopping",
                            username,
                        )
                        break

                    # Append new nodes from the freshly captured page(s)
                    for _status, edges, has_next, _end_cursor in captured_pages[prev_count:]:
                        all_nodes.extend(edges)
                        last_has_next = has_next

                    stop_backfill = self._has_shortcode(all_nodes, backfill_to)

                if len(all_nodes) >= BACKFILL_MAX_POSTS_PER_PROFILE:
                    logger.warning(
                        "Backfill for @%s hit safety cap (%d posts) — older missed posts "
                        "will not be backfilled this run",
                        username, BACKFILL_MAX_POSTS_PER_PROFILE,
                    )

            if not all_nodes:
                # Empty profile with a real, public, post-less user.
                raise InstagramAPIError(f"No posts found for @{username}")

            posts: list[InstagramPost] = []
            # In backfill mode we return every collected node (the caller
            # decides how many to notify); otherwise trim to `count`.
            nodes_to_parse = all_nodes if backfill_to else all_nodes[:count]
            for node in nodes_to_parse:
                try:
                    posts.append(_parse_node(node, username))
                except Exception:
                    logger.exception("Failed to parse post for @%s", username)

            return posts
        finally:
            try:
                await page.close()
            except Exception:
                pass

    @staticmethod
    def _has_shortcode(nodes: list[dict], shortcode: str) -> bool:
        return any(
            n.get("code") == shortcode or n.get("shortcode") == shortcode
            for n in nodes
        )

    @staticmethod
    def _extract_timeline(data: dict) -> tuple[list[dict], bool, Optional[str], bool, bool]:
        """Returns (edges, has_next_page, end_cursor, is_private, user_present).
        Works against both v1 and legacy response shapes.
        """
        root = data.get("data", {}) if isinstance(data, dict) else {}
        timeline_v1 = root.get(TIMELINE_KEY_V1)
        if isinstance(timeline_v1, dict):
            edges = timeline_v1.get("edges", []) or []
            pi = timeline_v1.get("page_info", {}) or {}
            viewer = root.get(VIEWER_USER_KEY_V1) or {}
            viewer_user = viewer.get("user") if isinstance(viewer, dict) else None
            is_private = bool(viewer_user.get("is_private")) if isinstance(viewer_user, dict) else False
            user_present = bool(viewer_user)
            return edges, bool(pi.get("has_next_page")), pi.get("end_cursor"), is_private, user_present
        legacy = root.get("user")
        if isinstance(legacy, dict):
            tl = legacy.get(TIMELINE_KEY_LEGACY, {}) or {}
            return (
                tl.get("edges", []) or [],
                bool((tl.get("page_info") or {}).get("has_next_page")),
                (tl.get("page_info") or {}).get("end_cursor"),
                bool(legacy.get("is_private", False)),
                True,
            )
        return [], False, None, False, False

    async def check_authenticated(self) -> bool:
        """Probe IG once to determine if the persistent session is still valid."""
        if self._auth_state is not None:
            return self._auth_state
        page = await self._new_page()
        try:
            self._auth_state = await _probe_logged_in(page)
            if self._auth_state:
                logger.info("Browser session is authenticated")
            else:
                logger.warning(
                    "Instagram session is NOT authenticated — re-run login.py"
                )
            return self._auth_state
        finally:
            try:
                await page.close()
            except Exception:
                pass

    async def auto_login(self) -> bool:
        """Drive the IG login form with configured credentials.

        Returns True if the session is now authenticated.
        Raises InstagramAuthError if credentials are not configured.
        """
        settings = get_settings()
        if not settings.has_login_credentials:
            raise InstagramAuthError(
                "INSTAGRAM_LOGIN_USERNAME/PASSWORD not set — cannot auto-login"
            )

        logger.info(
            "Attempting automated login for @%s",
            settings.instagram_login_username,
        )
        page = await self._new_page()
        try:
            ok = await _drive_login_form(
                page,
                settings.instagram_login_username,
                settings.instagram_login_password,
            )
        finally:
            try:
                await page.close()
            except Exception:
                pass

        self._auth_state = ok
        if ok:
            logger.info("Auto-login succeeded — session refreshed")
        else:
            logger.warning(
                "Auto-login did not result in an authenticated session — IG may "
                "have challenged the login (SMS/email checkpoint) or the credentials "
                "are wrong"
            )
        return ok

    async def inject_cookies(self, cookies: list[dict]) -> bool:
        """Add cookies to the persistent context and verify the session.

        Used by ``login.py`` for the manual cookie-paste flow.
        """
        page = await self._new_page()
        try:
            try:
                await page.context.add_cookies(cookies)
            except Exception as exc:
                raise InstagramAPIError(f"Failed to set cookies: {exc}") from exc
            self._auth_state = await _probe_logged_in(page)
            return self._auth_state
        finally:
            try:
                await page.close()
            except Exception:
                pass