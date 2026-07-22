"""Set up an authenticated Instagram session for the monitor.

Two modes:

1. Cookie paste (default):
   Extract these three cookies from your logged-in browser (DevTools →
   Application → Cookies → instagram.com) and paste them when prompted:
     - sessionid
     - csrftoken
     - ds_user_id

   python login.py

2. Username / password form fill (--form):
   Requires INSTAGRAM_LOGIN_USERNAME and INSTAGRAM_LOGIN_PASSWORD in .env.
   Drives the real Instagram login form with Playwright. Useful when you
   don't have easy browser access. IG may challenge this kind of automated
   login (SMS/email checkpoint), so re-authenticate via the cookie paste
   flow if --form fails.

   python login.py --form

Both modes write the resulting session to data/browser-data/ (the persistent
Chromium context the monitor also uses).
"""

import argparse
import asyncio
import getpass

from app.config import get_settings
from app.instagram_client import (
    InstagramClient,
    InstagramAPIError,
    InstagramAuthError,
)


async def _inject_cookies(cookies: list[dict]) -> bool:
    async with InstagramClient() as client:
        try:
            return await client.inject_cookies(cookies)
        except InstagramAPIError as exc:
            print(f"Cookie injection failed: {exc}")
            return False


async def _login_with_credentials() -> bool:
    settings = get_settings()
    if not settings.has_login_credentials:
        print(
            "INSTAGRAM_LOGIN_USERNAME and INSTAGRAM_LOGIN_PASSWORD must be set "
            "in .env to use --form."
        )
        return False
    async with InstagramClient() as client:
        try:
            return await client.auto_login()
        except InstagramAuthError as exc:
            print(f"Auto-login failed: {exc}")
            return False
        except InstagramAPIError as exc:
            print(f"Auto-login failed: {exc}")
            return False


def _cookie_mode() -> None:
    print("Paste your three Instagram cookies:")
    sessionid = getpass.getpass("  sessionid: ")
    csrftoken = getpass.getpass("  csrftoken:  ")
    ds_user_id = getpass.getpass("  ds_user_id: ")

    cookies = [
        {"name": "sessionid", "value": sessionid, "domain": ".instagram.com",
         "path": "/", "secure": True, "httpOnly": True},
        {"name": "csrftoken", "value": csrftoken, "domain": ".instagram.com",
         "path": "/", "secure": True, "httpOnly": False},
        {"name": "ds_user_id", "value": ds_user_id, "domain": ".instagram.com",
         "path": "/", "secure": True, "httpOnly": False},
    ]

    ok = asyncio.run(_inject_cookies(cookies))
    if ok:
        print("Session saved — authenticated successfully.")
    else:
        print("Cookies rejected — session may be expired, or the login form is shown.")


def _form_mode() -> None:
    ok = asyncio.run(_login_with_credentials())
    if ok:
        print("Auto-login succeeded — session saved.")
    else:
        print("Auto-login unsuccessful — see warnings above. Re-run with the "
              "cookie-paste flow (python login.py) if the form mode keeps "
              "getting challenged.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Set up an authenticated Instagram session for the monitor."
    )
    parser.add_argument(
        "--form",
        action="store_true",
        help="Drive the IG login form using INSTAGRAM_LOGIN_USERNAME and "
             "INSTAGRAM_LOGIN_PASSWORD from .env (default: cookie paste mode).",
    )
    args = parser.parse_args()

    if args.form:
        _form_mode()
    else:
        _cookie_mode()


if __name__ == "__main__":
    main()