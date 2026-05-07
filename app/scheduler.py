import asyncio
import logging
import random
from datetime import timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from .config import get_settings
from .monitor import check_all_profiles

logger = logging.getLogger("igmonitor.scheduler")


async def run_scheduler() -> None:
    settings = get_settings()
    interval = settings.check_interval_minutes
    jitter = settings.check_jitter_minutes

    scheduler = AsyncIOScheduler(timezone=timezone.utc)

    @scheduler.scheduled_job("interval", minutes=interval, jitter=random.randint(0, int(jitter * 60)))
    async def _check_job() -> None:
        logger.debug("Scheduled check triggered")
        try:
            await check_all_profiles()
        except Exception:
            logger.exception("Scheduler job failed")

    scheduler.start()
    logger.info(
        "Scheduler started: every %d min (±%d min jitter)", interval, jitter
    )

    # Run an immediate check on startup
    first_delay = random.randint(5, 30)
    logger.info("First check in %d seconds...", first_delay)
    await asyncio.sleep(first_delay)
    logger.info("Running initial check")
    await check_all_profiles()

    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        scheduler.shutdown(wait=False)
        logger.info("Scheduler shut down")
