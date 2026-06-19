import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from playwright.async_api import (
    BrowserContext,
    Playwright,
    TimeoutError as PWTimeout,
    async_playwright,
)
from .config import get_settings
from .models import InstagramPost

logger = logging.getLogger("igmonitor.instagram")


def _playwright_cache_dir() -> Path:
    return Path.home() / ".cache" / "ms-playwright"


def _find_fallback_chromium_executable() -> Optional[str]:
    candidates: list[tuple[int, Path]] = []
    patterns = (
        ("chromium_headless_shell-*", "chrome-headless-shell-linux64/chrome-headless-shell"),
        ("chromium-*", "chrome-linux64/chrome"),
    )

    for glob_pattern, relative_binary in patterns:
        for browser_dir in _playwright_cache_dir().glob(glob_pattern):
            match = re.search(r"-(\d+)$", browser_dir.name)
            if not match:
                continue
            executable = browser_dir / relative_binary
            if executable.is_file():
                candidates.append((int(match.group(1)), executable))

    if not candidates:
        return None

    candidates.sort(key=lambda item: item[0], reverse=True)
    return str(candidates[0][1])


async def _launch_browser_context(
    playwright: Playwright,
    user_data_dir: str,
    *,
    headless: bool = True,
    args: Optional[list[str]] = None,
) -> BrowserContext:
    launch_kwargs = {
        "user_data_dir": user_data_dir,
        "headless": headless,
        "args": args or [],
        "user_agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36"
        ),
        "viewport": {"width": 1920, "height": 1080},
        "locale": "en-US",
    }

    try:
        return await playwright.chromium.launch_persistent_context(**launch_kwargs)
    except Exception as exc:
        if "Executable doesn't exist" not in str(exc):
            raise

        fallback_executable = _find_fallback_chromium_executable()
        if not fallback_executable:
            raise

        logger.warning(
            "Playwright bundled Chromium is missing; falling back to %s",
            fallback_executable,
        )
        return await playwright.chromium.launch_persistent_context(
            **launch_kwargs,
            executable_path=fallback_executable,
        )


async def _check_logged_in(ctx: BrowserContext) -> bool:
    page = await ctx.new_page()
    try:
        await page.goto("https://www.instagram.com/", timeout=15000)
        await page.wait_for_timeout(2000)
        has_login = await page.locator('input[name="username"]').count() > 0
        return not has_login
    except Exception:
        return False
    finally:
        try:
            await page.close()
        except Exception:
            pass


def _parse_node(node: dict, username: str) -> InstagramPost:
    taken_at: Optional[datetime] = None
    ts = node.get("taken_at_timestamp")
    if ts:
        taken_at = datetime.fromtimestamp(ts, tz=timezone.utc)

    caption: Optional[str] = None
    caption_edges = node.get("edge_media_to_caption", {}).get("edges", [])
    if caption_edges:
        caption = caption_edges[0].get("node", {}).get("text")
        if caption:
            caption = caption[:2000]

    typename = node.get("__typename", "")
    if typename == "GraphVideo":
        media_type = "video"
    elif typename == "GraphSidecar":
        media_type = "carousel"
    else:
        media_type = "image"

    is_video = node.get("is_video", False)
    video_url = node.get("video_url")

    image_url = node.get("display_url") or node.get("thumbnail_src")

    children: Optional[list[dict]] = None
    if typename == "GraphSidecar":
        sidecar = node.get("edge_sidecar_to_children", {})
        child_edges = sidecar.get("edges", [])
        if child_edges:
            children = []
            for child_edge in child_edges:
                child = child_edge.get("node", {})
                children.append({
                    "display_url": child.get("display_url"),
                    "shortcode": child.get("shortcode"),
                    "is_video": child.get("is_video", False),
                    "video_url": child.get("video_url"),
                })

    return InstagramPost(
        username=username,
        shortcode=node["shortcode"],
        url=f"https://www.instagram.com/p/{node['shortcode']}/",
        taken_at=taken_at,
        caption=caption,
        media_type=media_type,
        thumbnail_url=image_url,
        is_video=is_video,
        video_url=video_url,
        children=children,
    )


class InstagramClient:
    def __init__(self) -> None:
        self._playwright: Optional[Playwright] = None
        self._ctx: Optional[BrowserContext] = None

    async def __aenter__(self) -> "InstagramClient":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    async def _get_ctx(self) -> BrowserContext:
        if self._ctx is None:
            settings = get_settings()
            browser_dir = Path(settings.database_path).parent / "browser-data"
            browser_dir.mkdir(parents=True, exist_ok=True)

            self._playwright = await async_playwright().start()
            try:
                self._ctx = await _launch_browser_context(
                    self._playwright,
                    str(browser_dir),
                    headless=True,
                    args=[
                        "--no-sandbox",
                        "--disable-dev-shm-usage",
                        "--disable-blink-features=AutomationControlled",
                    ],
                )
            except Exception:
                await self.close()
                raise

            if settings.instagram_login_username:
                logged_in = await _check_logged_in(self._ctx)
                if logged_in:
                    logger.info("Browser session is authenticated")
                else:
                    logger.info("Not authenticated - running without login")
        return self._ctx

    async def close(self) -> None:
        ctx = self._ctx
        self._ctx = None
        if ctx is not None:
            try:
                await ctx.close()
            except Exception:
                logger.exception("Failed to close Playwright browser context")

        playwright = self._playwright
        self._playwright = None
        if playwright is not None:
            try:
                await playwright.stop()
            except Exception:
                logger.exception("Failed to stop Playwright")

    async def fetch_latest_posts(
        self, username: str, count: int = 3
    ) -> list[InstagramPost]:
        username = username.strip().lower()
        logger.debug("Fetching up to %d posts for @%s", count, username)

        ctx = await self._get_ctx()
        page = await ctx.new_page()

        try:
            async with page.expect_response(
                lambda r: "/graphql/query" in r.url,
                timeout=15000,
            ) as resp_info:
                await page.goto(
                    f"https://www.instagram.com/{username}/",
                    timeout=20000,
                    wait_until="domcontentloaded",
                )

            response = await resp_info.value
            if response.status != 200:
                logger.warning(
                    "GraphQL API returned %d for @%s", response.status, username
                )
                return []
            data = await response.json()
        except PWTimeout:
            logger.warning("Timed out waiting for profile @%s API response", username)
            return []
        except Exception:
            logger.exception("Failed to fetch profile @%s", username)
            return []
        finally:
            try:
                await page.close()
            except Exception:
                pass

        user = data.get("data", {}).get("user")
        if not user:
            logger.warning("Profile @%s not found (no user in response)", username)
            return []

        edges = user.get("edge_owner_to_timeline_media", {}).get("edges", [])
        if not edges:
            is_private = user.get("is_private", False)
            if is_private:
                logger.warning("Profile @%s is private", username)
            else:
                logger.warning("No posts found for @%s", username)
            return []

        # Skip pinned posts — they appear first regardless of date
        unpinned = [e for e in edges if not e.get("node", {}).get("pinned_for_users")]

        posts: list[InstagramPost] = []
        for edge in unpinned[:count]:
            node = edge.get("node")
            if not node or "shortcode" not in node:
                continue
            try:
                posts.append(_parse_node(node, username))
            except Exception:
                logger.exception("Failed to parse post for @%s", username)

        return posts
