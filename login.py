"""Inject Instagram cookies from a logged-in browser session.

Extract these three cookies from your browser (DevTools → Application →
Cookies → instagram.com) and paste them when prompted:
  - sessionid
  - csrftoken
  - ds_user_id

The cookies are saved to data/browser-data/ and reused by the monitor.
"""

import asyncio
import getpass
from pathlib import Path

from playwright.async_api import async_playwright

from app.config import get_settings
from app.instagram_client import _launch_browser_context


async def inject(cookies: list[dict]) -> None:
    settings = get_settings()
    browser_dir = Path(settings.database_path).parent / "browser-data"

    async with async_playwright() as p:
        browser = await _launch_browser_context(
            p,
            str(browser_dir),
            headless=True,
            args=["--no-sandbox"],
        )
        await browser.add_cookies(cookies)

        page = await browser.new_page()
        await page.goto("https://www.instagram.com/", timeout=15000)
        await page.wait_for_timeout(2000)
        has_login = await page.locator('input[name="username"]').count() > 0

        if has_login:
            print("Cookies rejected — session may be expired.")
        else:
            print("Session saved — authenticated successfully.")

        await browser.close()


def main() -> None:
    print("Paste your three Instagram cookies:")
    sessionid = getpass.getpass("  sessionid: ")
    csrftoken = getpass.getpass("  csrftoken:  ")
    ds_user_id = getpass.getpass("  ds_user_id: ")

    cookies = [
        {"name": "sessionid", "value": sessionid, "domain": ".instagram.com", "path": "/",
         "secure": True, "httpOnly": True},
        {"name": "csrftoken", "value": csrftoken, "domain": ".instagram.com", "path": "/",
         "secure": True, "httpOnly": False},
        {"name": "ds_user_id", "value": ds_user_id, "domain": ".instagram.com", "path": "/",
         "secure": True, "httpOnly": False},
    ]

    asyncio.run(inject(cookies))


if __name__ == "__main__":
    main()
