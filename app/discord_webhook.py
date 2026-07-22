import asyncio
import logging
import re

import aiohttp

from .config import get_settings

logger = logging.getLogger("igmonitor.discord")

_webhook_url_re = re.compile(r"https://(?:discord|discordapp)\.com/api/webhooks/\d+/[\w-]+")


def _sanitize_url(url: str) -> str:
    return _webhook_url_re.sub("https://discord.com/api/webhooks/<redacted>", url)


async def send_webhook(payload: dict, target: str = "main") -> bool:
    settings = get_settings()
    if target == "alert":
        url = settings.discord_alert_webhook_url
    elif target == "main":
        url = settings.discord_main_webhook_url
    else:
        url = settings.discord_test_webhook_url

    if not url:
        logger.warning("No webhook URL configured for target=%s, skipping send", target)
        return False

    safe_url = _sanitize_url(url)
    logger.debug("Sending webhook to %s (%s)", target, safe_url)

    async with aiohttp.ClientSession() as session:
        for attempt in range(1, 4):
            try:
                async with session.post(url, json=payload) as resp:
                    if resp.status == 429:
                        retry_after = _parse_retry_after(resp)
                        logger.warning(
                            "Discord 429 for %s, retrying after %.1fs (attempt %d/3)",
                            target,
                            retry_after,
                            attempt,
                        )
                        await asyncio.sleep(retry_after)
                        continue
                    if 200 <= resp.status < 300:
                        logger.debug("Webhook sent to %s successfully", target)
                        return True
                    body = await resp.text()
                    logger.error(
                        "Discord webhook %s returned status %d: %s",
                        target,
                        resp.status,
                        body[:300],
                    )
                    return False
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                logger.warning(
                    "Discord webhook %s attempt %d/3 failed: %s",
                    target,
                    attempt,
                    e,
                )
                if attempt < 3:
                    await asyncio.sleep(2 ** attempt)
                else:
                    return False
    return False


def _parse_retry_after(response: aiohttp.ClientResponse) -> float:
    val = response.headers.get("Retry-After")
    if val is not None:
        try:
            return float(val)
        except (ValueError, TypeError):
            pass
    return 5.0
