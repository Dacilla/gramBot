import logging
from datetime import datetime, timezone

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
from .instagram_client import InstagramClient
from .models import InstagramPost, StoredPost
from .embed_builder import build_embed
from .discord_webhook import send_webhook

logger = logging.getLogger("igmonitor.monitor")


async def check_all_profiles() -> dict:
    settings = get_settings()
    profiles = get_enabled_profiles()
    max_posts = settings.max_posts_per_profile_check
    max_notif = settings.max_notifications_per_profile_per_check

    results: dict[str, str] = {}

    if not profiles:
        logger.info("No enabled profiles to check")
        return results

    client = InstagramClient()

    for profile in profiles:
        username = profile.username
        try:
            new_posts = await _check_profile(client, username, max_posts, max_notif)
            results[username] = f"ok ({len(new_posts)} new)"
        except Exception:
            logger.exception("Failed to check profile @%s", username)
            update_profile_check(username, last_error="Check failed with exception")
            results[username] = "error"

    return results


async def _check_profile(
    client: InstagramClient,
    username: str,
    max_posts: int,
    max_notif: int,
) -> list[InstagramPost]:
    logger.debug("Checking @%s", username)
    posts = client.fetch_latest_posts(username, count=max_posts)

    if not posts:
        update_profile_check(username, last_error="No posts returned")
        return []

    latest_shortcode = posts[0].shortcode
    latest_taken_at = posts[0].taken_at

    new_posts: list[InstagramPost] = []
    for post in posts:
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
    for post in new_posts:
        if already >= max_notif:
            break
        if was_notified_main(post.shortcode):
            already += 1
            continue

        embed = build_embed(post)
        ok = await send_webhook(embed, target="main")
        if ok:
            mark_notified_main(post.shortcode)
            notified += 1
        else:
            logger.error("Failed to notify main for @%s/%s", username, post.shortcode)

    if notified:
        logger.info(
            "@%s: %d new posts, notified %d to main", username, len(new_posts), notified
        )
    elif new_posts:
        logger.info(
            "@%s: %d new posts, couldn't notify (check webhook config)", username, len(new_posts)
        )

    return new_posts


async def preview_latest(username: str, target: str = "test") -> bool:
    client = InstagramClient()
    posts = client.fetch_latest_posts(username, count=1)
    if not posts:
        logger.warning("No posts returned for @%s", username)
        return False

    post = posts[0]
    embed = build_embed(post)
    ok = await send_webhook(embed, target=target)
    if ok:
        year = post.taken_at.year if post.taken_at else "?"
        logger.info("Previewed @%s/%s (%s) -> %s", username, post.shortcode, year, target)
    return ok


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
                embed = build_embed(post_obj)
                ok = await send_webhook(embed, target="main")
                if ok:
                    mark_notified_main(post.shortcode)
                    logger.info("Retried notification for @%s/%s", post.username, post.shortcode)
