"""Runs the orchestrator's live loop: one tick every 5 seconds while the app is up.

Each tick reads the `orchestrator` operating value: off, the loop only keeps the clock for the
status (nothing is written and no broker is called). A tick that fails is logged and the next one
runs as usual: the loop never stops the app.
"""

from __future__ import annotations

from datetime import datetime

import structlog
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import get_settings
from src.orchestrator.loop import Orchestrator
from src.orchestrator.sources import IST, LiveScreenerSource

logger = structlog.get_logger(__name__)

TICK_SECONDS = 5
JOB_ID = "orchestrator_tick"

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
    orchestrator.mode = settings.orchestrator_mode
    now = datetime.now(IST).replace(tzinfo=None)
    try:
        await orchestrator.tick(now, enabled=settings.orchestrator == "on")
    except Exception:  # noqa: BLE001 - the next tick runs as usual
        logger.exception("orchestrator.tick_failed")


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
    scheduler.start()
    return scheduler
