import asyncio
import contextlib
import logging
import random
import signal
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
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _request_shutdown() -> None:
        if stop_event.is_set():
            return
        logger.info("Shutdown signal received")
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, _request_shutdown)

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
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=first_delay)
    except asyncio.TimeoutError:
        logger.info("Running initial check")
        await check_all_profiles()
    else:
        logger.info("Shutdown requested before initial check")

    try:
        await stop_event.wait()
    finally:
        scheduler.shutdown(wait=False)
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.remove_signal_handler(sig)
        logger.info("Scheduler shut down")
