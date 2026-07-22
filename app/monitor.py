import logging
from datetime import datetime, timezone
from typing import Optional

from .config import get_settings
from .db import (
    get_enabled_profiles,
    update_profile_check,
    post_exists,
    insert_post,
    mark_notified_main,
    was_notified_main,
    get_pending_notifications,
)
from .instagram_client import (
    InstagramAPIError,
    InstagramAuthError,
    InstagramClient,
)
from .models import InstagramPost, MonitoredProfile, StoredPost
from .embed_builder import build_embeds
from .discord_webhook import send_webhook

logger = logging.getLogger("igmonitor.monitor")

_alerted_errors: set[tuple[str, str]] = set()

# Reset to False at the start of each `check_all_profiles` cycle. Limits
# auto-login attempts to at most one per cycle so we don't loop on a
# challenge page.
_auto_login_attempted = False

# True after the daemon's first `check_all_profiles` cycle completes. On
# startup the daemon backfills missed posts paginating backwards through
# the timeline until it reaches the last post it notified; after the
# first cycle we resume steady-state (only the first GraphQL page each
# tick) so we don't paginate every 45 min forever.
_backfill_done = False


async def _try_fetch_with_auto_login(
    client: "InstagramClient", username: str, count: int,
    backfill_to: Optional[str] = None,
) -> "list[InstagramPost]":
    """Call ``fetch_latest_posts``; on auth failure try ``auto_login`` once, then retry.

    Re-raises ``InstagramAuthError`` if auto-login isn't applicable (no
    credentials configured, already attempted this cycle, or login failed).
    """
    global _auto_login_attempted
    try:
        return await client.fetch_latest_posts(
            username, count=count, backfill_to=backfill_to
        )
    except InstagramAuthError:
        triggered = False
        if not _auto_login_attempted:
            settings = get_settings()
            if getattr(settings, "has_login_credentials", False):
                _auto_login_attempted = True
                triggered = True
                try:
                    ok = await client.auto_login()
                except Exception:
                    logger.exception(
                        "Auto-login attempt failed while checking @%s", username
                    )
                    ok = False
                if ok:
                    logger.info(
                        "Auto-login succeeded; re-fetching @%s", username
                    )
                    return await client.fetch_latest_posts(
                        username, count=count, backfill_to=backfill_to
                    )
        if triggered:
            logger.warning(
                "Auto-login did not result in an authenticated session for @%s",
                username,
            )
        raise


async def _maybe_alert_auth_failure(username: str, error_msg: str) -> None:
    settings = get_settings()
    if not settings.discord_alert_webhook_url:
        return
    key = (username, error_msg)
    if key in _alerted_errors:
        return
    _alerted_errors.add(key)

    payload = {
        "content": (
            f":warning: **Instagram monitor — session expired**\n"
            f"Profile: `@{username}`\n"
            f"Error: {error_msg}\n"
            f"Re-inject cookies via `login.py`, then the next check will resume."
        ),
        "allowed_mentions": {"parse": []},
    }
    ok = await send_webhook(payload, target="alert")
    if ok:
        logger.info("Sent auth-failure alert for @%s", username)
    else:
        logger.warning("Failed to send auth-failure alert for @%s", username)


async def check_all_profiles(target: str = "main") -> dict:
    global _auto_login_attempted, _backfill_done
    _auto_login_attempted = False

    settings = get_settings()
    profiles = get_enabled_profiles()
    max_posts = settings.max_posts_per_profile_check
    max_notif = settings.max_notifications_per_profile_per_check

    results: dict[str, str] = {}

    if not profiles:
        logger.info("No enabled profiles to check")
        return results

    is_backfill_cycle = not _backfill_done
    if is_backfill_cycle:
        logger.info(
            "Initial backfill cycle: paginating profiles to catch posts missed "
            "while the daemon was down."
        )

    async with InstagramClient() as client:
        for profile in profiles:
            username = profile.username
            backfill_to = profile.last_seen_shortcode if is_backfill_cycle else None
            try:
                new_posts = await _check_profile(
                    client,
                    profile,
                    max_posts,
                    max_notif,
                    target=target,
                    backfill_to=backfill_to,
                )
                results[username] = f"ok ({len(new_posts)} new)"
            except Exception:
                logger.exception("Failed to check profile @%s", username)
                update_profile_check(username, last_error="Check failed with exception")
                results[username] = "error"

    if is_backfill_cycle:
        _backfill_done = True
        logger.info("Backfill cycle complete; subsequent cycles are steady-state")

    return results


async def _check_profile(
    client: InstagramClient,
    profile: MonitoredProfile,
    max_posts: int,
    max_notif: int,
    target: str = "main",
    backfill_to: Optional[str] = None,
) -> list[InstagramPost]:
    username = profile.username
    logger.debug("Checking @%s (backfill_to=%r)", username, backfill_to)
    try:
        posts = await _try_fetch_with_auto_login(
            client, username, max_posts, backfill_to=backfill_to
        )
    except InstagramAPIError as exc:
        update_profile_check(username, last_error=str(exc), success=False)
        if isinstance(exc, InstagramAuthError):
            await _maybe_alert_auth_failure(username, str(exc))
        return []

    if not posts:
        update_profile_check(username, last_error="No posts returned")
        return []

    latest_shortcode = posts[0].shortcode
    latest_taken_at = posts[0].taken_at

    baseline = profile.last_seen_shortcode

    new_posts: list[InstagramPost] = []
    for post in posts:
        if baseline and post.shortcode == baseline:
            break
        if post_exists(post.shortcode):
            break
        new_posts.append(post)

    for post in new_posts:
        stored = StoredPost(
            shortcode=post.shortcode,
            username=post.username,
            post_url=post.url,
            taken_at=post.taken_at,
            caption=post.caption,
            media_type=post.media_type,
            thumbnail_url=post.thumbnail_url,
            is_video=post.is_video,
            first_seen_at=datetime.now(timezone.utc),
        )
        insert_post(stored)

    update_profile_check(
        username,
        last_seen_shortcode=latest_shortcode,
        last_seen_taken_at=latest_taken_at,
        success=True,
    )

    notified = 0
    already = 0
    # During the backfill cycle we lift the per-cycle notification cap so
    # all missed posts get delivered in one go (the per-profile backfill
    # cap in InstagramClient._fetch_pages already limits the total volume
    # fetched). In steady state the cap applies normally.
    notif_cap = len(new_posts) if backfill_to else max_notif
    for post in new_posts:
        if already >= notif_cap:
            break
        if target == "main" and was_notified_main(post.shortcode):
            already += 1
            continue

        for payload in build_embeds(post):
            ok = await send_webhook(payload, target=target)
            if not ok:
                logger.error("Failed to notify %s for @%s/%s", target, username, post.shortcode)
                break
        else:
            if target == "main":
                mark_notified_main(post.shortcode)
            notified += 1

    if notified:
        logger.info(
            "@%s: %d new posts, notified %d to %s", username, len(new_posts), notified, target
        )
    elif new_posts:
        logger.info(
            "@%s: %d new posts, couldn't notify (check webhook config)", username, len(new_posts)
        )

    return new_posts


async def preview_latest(username: str, target: str = "test") -> bool:
    async with InstagramClient() as client:
        try:
            posts = await _try_fetch_with_auto_login(client, username, 1)
        except InstagramAPIError as exc:
            logger.warning("Preview failed for @%s: %s", username, exc)
            return False
        if not posts:
            logger.warning("No posts returned for @%s", username)
            return False

        post = posts[0]
        for payload in build_embeds(post):
            ok = await send_webhook(payload, target=target)
            if not ok:
                logger.warning("Preview failed for @%s -> %s", username, target)
                return False
        year = post.taken_at.year if post.taken_at else "?"
        logger.info("Previewed @%s/%s (%s) -> %s", username, post.shortcode, year, target)
        return True


async def retry_pending_notifications() -> None:
    profiles = get_enabled_profiles()
    for profile in profiles:
        pending = get_pending_notifications(profile.username)
        for post in pending[:2]:
            if not was_notified_main(post.shortcode):
                post_obj = InstagramPost(
                    username=post.username,
                    shortcode=post.shortcode,
                    url=post.post_url,
                    taken_at=post.taken_at,
                    caption=post.caption,
                    media_type=post.media_type,
                    thumbnail_url=post.thumbnail_url,
                    is_video=post.is_video,
                )
                for payload in build_embeds(post_obj):
                    ok = await send_webhook(payload, target="main")
                    if not ok:
                        break
                else:
                    mark_notified_main(post.shortcode)
                    logger.info("Retried notification for @%s/%s", post.username, post.shortcode)
