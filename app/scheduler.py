"""Daily scrape job. APScheduler's BackgroundScheduler runs in its own thread, so the job only
asks the runner to start (which spawns the real worker thread) and returns immediately."""

import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.scraping import runner
from app.settings import Settings

logger = logging.getLogger(__name__)


def _scheduled_run(settings: Settings) -> None:
    # Same single-flight lock as POST /api/runs: a manual run in progress just skips the tick.
    if not runner.start_background(settings, "scheduled"):
        logger.warning("scheduled run skipped, another run is in progress")


def create_scheduler(settings: Settings) -> BackgroundScheduler:
    """Build (not start) the scheduler. Raises ValueError on a malformed SCRAPE_CRON, so a typo
    fails startup loudly instead of silently never scraping."""
    trigger = CronTrigger.from_crontab(settings.scrape_cron, timezone=settings.tz)
    scheduler = BackgroundScheduler(timezone=settings.tz)
    scheduler.add_job(
        _scheduled_run,
        trigger,
        args=[settings],
        id="scrape",
        max_instances=1,
        coalesce=True,  # after downtime run once, not once per missed day
        misfire_grace_time=3600,
    )
    return scheduler
