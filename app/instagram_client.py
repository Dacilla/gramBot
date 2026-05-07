import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from playwright.async_api import async_playwright, BrowserContext, TimeoutError as PWTimeout
from .config import get_settings
from .models import InstagramPost

logger = logging.getLogger("igmonitor.instagram")

_PLAYWRIGHT = None
_BROWSER_CONTEXT: Optional[BrowserContext] = None


async def _ensure_browser() -> BrowserContext:
    global _PLAYWRIGHT, _BROWSER_CONTEXT
    if _BROWSER_CONTEXT is not None:
        return _BROWSER_CONTEXT

    settings = get_settings()
    browser_dir = Path(settings.database_path).parent / "browser-data"
    browser_dir.mkdir(parents=True, exist_ok=True)

    _PLAYWRIGHT = await async_playwright().start()
    _BROWSER_CONTEXT = await _PLAYWRIGHT.chromium.launch_persistent_context(
        user_data_dir=str(browser_dir),
        headless=True,
        args=[
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-blink-features=AutomationControlled",
        ],
        user_agent=(
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36"
        ),
        viewport={"width": 1920, "height": 1080},
        locale="en-US",
    )

    if settings.instagram_login_username:
        logged_in = await _check_logged_in()
        if logged_in:
            logger.info("Browser session is authenticated")
        else:
            logger.info("Not authenticated — running without login")

    return _BROWSER_CONTEXT


async def _check_logged_in() -> bool:
    page = await _BROWSER_CONTEXT.new_page()
    try:
        await page.goto("https://www.instagram.com/", timeout=15000)
        await page.wait_for_timeout(2000)
        has_login = await page.locator('input[name="username"]').count() > 0
        await page.close()
        return not has_login
    except Exception:
        await page.close()
        return False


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
        self._ctx: Optional[BrowserContext] = None

    async def _get_ctx(self) -> BrowserContext:
        if self._ctx is None:
            self._ctx = await _ensure_browser()
        return self._ctx

    async def fetch_latest_posts(
        self, username: str, count: int = 3
    ) -> list[InstagramPost]:
        username = username.strip().lower()
        logger.debug("Fetching up to %d posts for @%s", count, username)

        ctx = await self._get_ctx()
        page = await ctx.new_page()

        try:
            async with page.expect_response(
                lambda r: "web_profile_info" in r.url and username in r.url,
                timeout=15000,
            ) as resp_info:
                await page.goto(
                    f"https://www.instagram.com/{username}/",
                    timeout=20000,
                    wait_until="domcontentloaded",
                )

            response = await resp_info.value
            data = await response.json()
        except PWTimeout:
            logger.warning("Timed out waiting for profile @%s API response", username)
            await page.close()
            return []
        except Exception:
            logger.exception("Failed to fetch profile @%s", username)
            await page.close()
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
