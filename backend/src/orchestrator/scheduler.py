"""Runs the orchestrator's live loop: one tick every 5 seconds while the app is up.

Each tick reads the `orchestrator` operating value: off, the loop only keeps the clock for the
status (nothing is written and no broker is called). A tick that fails is logged and the next one
runs as usual: the loop never stops the app.
"""

from __future__ import annotations

from datetime import datetime

import structlog
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import get_settings
from src.orchestrator import alerts, news, reports, research, rule_tests
from src.orchestrator.loop import Orchestrator
from src.orchestrator.sources import IST, LiveScreenerSource

logger = structlog.get_logger(__name__)

TICK_SECONDS = 5
JOB_ID = "orchestrator_tick"
NEWS_JOB_ID = "orchestrator_news"
DAILY_REPORT_JOB_ID = "orchestrator_daily_report"
WEEKLY_REPORT_JOB_ID = "orchestrator_weekly_report"
RESEARCH_JOB_ID = "orchestrator_research"
RULE_TESTS_JOB_ID = "orchestrator_rule_tests"

_orchestrator: Orchestrator | None = None


def get_orchestrator() -> Orchestrator | None:
    return _orchestrator


def build_orchestrator(session_factory: async_sessionmaker[AsyncSession]) -> Orchestrator:
    global _orchestrator
    _orchestrator = Orchestrator(
        session_factory,
        LiveScreenerSource(),
        mode=get_settings().orchestrator_mode,
        watch_count=lambda: get_settings().orchestrator_watch_count,
        playbooks=lambda: get_settings().orchestrator_playbooks == "on",
    )
    return _orchestrator


async def tick_job(orchestrator: Orchestrator) -> None:
    settings = get_settings()
    now = datetime.now(IST).replace(tzinfo=None)
    book = orchestrator.trader.book
    if book is None or book.day != now.date():  # the mode is read when a session starts
        orchestrator.mode = settings.orchestrator_mode
    try:
        decisions = await orchestrator.tick(now, enabled=settings.orchestrator == "on")
    except Exception:  # noqa: BLE001 - the next tick runs as usual
        logger.exception("orchestrator.tick_failed")
        return
    alerts.dispatch(decisions)  # the live loop is a real day: replays never come through here


async def news_job(orchestrator: Orchestrator) -> None:
    """NSE's announcements about the day's stocks, while the orchestrator is on (news.py)."""
    if get_settings().orchestrator != "on":
        return
    try:
        found = await news.look(orchestrator, datetime.now(IST).replace(tzinfo=None))
    except Exception:  # noqa: BLE001 - the next look runs as usual
        logger.exception("orchestrator.news_failed")
        return
    alerts.dispatch(found)


def start_orchestrator_scheduler(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIOScheduler:
    orchestrator = build_orchestrator(session_factory)
    scheduler = AsyncIOScheduler(timezone="Asia/Kolkata")
    scheduler.add_job(
        tick_job,
        IntervalTrigger(seconds=TICK_SECONDS),
        args=[orchestrator],
        id=JOB_ID,
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(IST),
    )
    scheduler.add_job(
        news_job,
        IntervalTrigger(minutes=news.NEWS_MINUTES),
        args=[orchestrator],
        id=NEWS_JOB_ID,
        max_instances=1,
        coalesce=True,
    )
    # The reports (reports.py): the day's after the close, the week's on Saturday morning.
    scheduler.add_job(
        reports.run_daily_report_job,
        CronTrigger(hour=reports.DAILY_HOUR, minute=reports.DAILY_MINUTE, timezone=IST),
        args=[session_factory],
        id=DAILY_REPORT_JOB_ID,
        replace_existing=True,
        misfire_grace_time=3 * 3600,
    )
    scheduler.add_job(
        reports.run_weekly_report_job,
        CronTrigger(day_of_week=reports.WEEKLY_DAY, hour=reports.WEEKLY_HOUR, timezone=IST),
        args=[session_factory],
        id=WEEKLY_REPORT_JOB_ID,
        replace_existing=True,
        misfire_grace_time=12 * 3600,
    )
    # Off-day research (research.py): looks every 30 minutes; runs once a day when it is due.
    scheduler.add_job(
        research.run_research_job,
        IntervalTrigger(minutes=30),
        args=[session_factory],
        id=RESEARCH_JOB_ID,
        max_instances=1,
        coalesce=True,
    )
    # New rules on years of prices (rule_tests.py): after the study, once the prices are there.
    scheduler.add_job(
        rule_tests.run_rule_tests_job,
        IntervalTrigger(minutes=30),
        args=[session_factory],
        id=RULE_TESTS_JOB_ID,
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
    return scheduler
