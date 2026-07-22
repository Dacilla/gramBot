import argparse
import asyncio
import logging
import sys

from .config import get_settings
from .db import (
    init_db,
    add_profile,
    get_all_profiles,
    disable_profile,
    enable_profile,
    delete_profile,
)
from .instagram_client import InstagramAPIError, InstagramClient
from .logging_setup import setup_logging
from .monitor import check_all_profiles, preview_latest, retry_pending_notifications
from .scheduler import run_scheduler

logger = logging.getLogger("igmonitor")


def _cmd_init_db() -> None:
    init_db()
    logger.info("Database initialised successfully")


async def _fetch_baseline_shortcode(username: str) -> str | None:
    async with InstagramClient() as client:
        try:
            posts = await client.fetch_latest_posts(username, count=1)
        except InstagramAPIError as exc:
            logger.warning("Could not fetch baseline for @%s: %s", username, exc)
            return None
        if posts:
            return posts[0].shortcode
    return None


def _cmd_add_profile(username: str, baseline_latest: bool = False) -> None:
    username = username.strip().lower()
    if not username:
        logger.error("Username must not be empty")
        return

    baseline = None
    if baseline_latest:
        baseline = asyncio.run(_fetch_baseline_shortcode(username))
        if baseline:
            logger.info("Baseline set to %s", baseline)
        else:
            logger.warning("Could not fetch latest post for @%s, no baseline set", username)

    add_profile(username, baseline_shortcode=baseline)
    logger.info("Profile @%s added", username)


def _cmd_list_profiles() -> None:
    profiles = get_all_profiles()
    if not profiles:
        print("No profiles configured.")
        return
    for p in profiles:
        state = "+" if p.enabled else "-"
        disp = p.display_name or p.username
        last = p.last_success_at.strftime("%Y-%m-%d %H:%M") if p.last_success_at else "never"
        print(f"  [{state}] @{p.username}  ({disp})  last_ok={last}")
        if p.last_error:
            print(f"       err: {p.last_error[:80]}")


def _cmd_preview(username: str, target: str = "test") -> None:
    ok = asyncio.run(preview_latest(username, target=target))
    if ok:
        logger.info("Preview sent to %s", target)
    else:
        logger.error("Preview failed for @%s -> %s", username, target)


def _cmd_check_once(target: str = "main") -> None:
    results = asyncio.run(check_all_profiles(target=target))
    for user, status in results.items():
        print(f"  @{user}: {status}")


def _cmd_run() -> None:
    try:
        asyncio.run(run_scheduler())
    except KeyboardInterrupt:
        logger.info("Stopped by user")


def _cmd_remove_profile(username: str) -> None:
    delete_profile(username.strip().lower())
    logger.info("Profile @%s removed", username)


def _cmd_disable(username: str) -> None:
    disable_profile(username.strip().lower())
    logger.info("Profile @%s disabled", username)


def _cmd_enable(username: str) -> None:
    enable_profile(username.strip().lower())
    logger.info("Profile @%s enabled", username)


def _cmd_status() -> None:
    settings = get_settings()
    profiles = get_all_profiles()
    enabled = [p for p in profiles if p.enabled]
    print(f"Enabled profiles: {len(enabled)}/{len(profiles)}")
    print(f"Check interval: {settings.check_interval_minutes} min")
    print(f"Jitter:         {settings.check_jitter_minutes} min")
    print(f"Max posts/check:{settings.max_posts_per_profile_check}")
    print(f"Main webhook:   {'configured' if settings.discord_main_webhook_url else 'NOT SET'}")
    print(f"Test webhook:   {'configured' if settings.discord_test_webhook_url else 'NOT SET'}")
    print(f"Alert webhook:  {'configured' if settings.discord_alert_webhook_url else 'NOT SET'}")
    print()
    for p in profiles:
        state = "ENABLED" if p.enabled else "disabled"
        last_ok = p.last_success_at.strftime("%Y-%m-%d %H:%M") if p.last_success_at else "never"
        err = p.last_error or "-"
        print(f"  @{p.username}: {state}  last_ok={last_ok}  err={err[:60]}")


def _cmd_retry_pending() -> None:
    asyncio.run(retry_pending_notifications())
    logger.info("Retried pending notifications")


def main() -> None:
    setup_logging()

    parser = argparse.ArgumentParser(description="Instagram to Discord monitor")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("init-db", help="Create database tables")

    add_p = sub.add_parser("add-profile", help="Add a profile to monitor")
    add_p.add_argument("username", help="Instagram username")
    add_p.add_argument("--baseline-latest", action="store_true",
                       help="Fetch latest post as baseline (no notification)")

    sub.add_parser("list-profiles", help="List all monitored profiles")

    preview_p = sub.add_parser("preview", help="Preview latest post via webhook")
    preview_p.add_argument("username", help="Instagram username")
    preview_p.add_argument("--target", default="test", choices=("main", "test"),
                           help="Webhook target (default: test)")

    check_p = sub.add_parser("check-once", help="Run a single check cycle")
    check_p.add_argument("--target", default="main", choices=("main", "test"),
                         help="Webhook target (default: main)")
    sub.add_parser("run", help="Run the monitor in a continuous loop")

    rm_p = sub.add_parser("remove-profile", help="Remove a profile")
    rm_p.add_argument("username", help="Instagram username")

    disable_p = sub.add_parser("disable", help="Disable a profile")
    disable_p.add_argument("username", help="Instagram username")

    enable_p = sub.add_parser("enable", help="Enable a profile")
    enable_p.add_argument("username", help="Instagram username")

    sub.add_parser("status", help="Show monitor status")

    sub.add_parser("retry-pending", help="Retry pending notifications")

    args = parser.parse_args()

    if args.command == "init-db":
        _cmd_init_db()
    elif args.command == "add-profile":
        _cmd_add_profile(args.username, baseline_latest=args.baseline_latest)
    elif args.command == "list-profiles":
        _cmd_list_profiles()
    elif args.command == "preview":
        _cmd_preview(args.username, target=args.target)
    elif args.command == "check-once":
        _cmd_check_once(target=args.target)
    elif args.command == "run":
        _cmd_run()
    elif args.command == "remove-profile":
        _cmd_remove_profile(args.username)
    elif args.command == "disable":
        _cmd_disable(args.username)
    elif args.command == "enable":
        _cmd_enable(args.username)
    elif args.command == "status":
        _cmd_status()
    elif args.command == "retry-pending":
        _cmd_retry_pending()
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
