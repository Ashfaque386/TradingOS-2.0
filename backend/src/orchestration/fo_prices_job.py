"""Keeps NSE's end-of-day futures and options prices (src.data.fo_prices): each session's in the
evening, once they are published, and the sessions before each recorded day, so the research can
price a past day's options from the market's own closes. After a new session's prices it checks
what fits the operator's limits (src.orchestrator.fit) and says so in the agents' log.

Runs in the evening, again in the morning for a day the machine was off, and shortly after
startup; only while NSE downloads are on (`fo_universe_fetch`). Never raises.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta
from pathlib import Path

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import get_settings
from src.data import fo_prices
from src.data.nse_calendar import is_nse_trading_day, previous_nse_trading_day
from src.engine.paper_trading.market_hours import IST

logger = structlog.get_logger(__name__)

FO_PRICES_JOB_ID = "fo_prices"
FO_PRICES_TIMES_IST = ((19, 30), (8, 25))
PUBLISHED_FROM = time(18, 30)  # NSE's file is out in the early evening

_lock = asyncio.Lock()  # a machine waking up runs both times at once: the second has nothing to do


def wanted_days(now: datetime, recorded: list[date]) -> list[date]:
    """The last session NSE should have published by `now`, and the session before every
    recorded day and before today."""
    today = now.astimezone(IST).date()
    days = {previous_nse_trading_day(d) for d in [*recorded, today]}
    if is_nse_trading_day(today) and now.astimezone(IST).time() >= PUBLISHED_FROM:
        days.add(today)
    return sorted(days)


def _recorded() -> list[date]:
    from src.orchestrator.replay import recorded_days

    return [date.fromisoformat(d["day"]) for d in recorded_days()]


def said(added: list[date], problem: str | None) -> str:
    newest = max(added)
    earlier = len(added) - 1
    more = f", and {earlier} earlier day{'s' if earlier > 1 else ''}" if earlier else ""
    words = f"Kept NSE's closing prices of every future and option for {newest:%d %B %Y}{more}."
    return words + (f" Stopped there: {problem}." if problem else "")


async def say_what_fits(
    session_factory: async_sessionmaker[AsyncSession] | None, lake: Path, day: date, now: datetime
) -> None:
    from src.orchestrator import agent_work, fit
    from src.orchestrator.trading import Limits

    lim = Limits.resolve()
    found = await asyncio.to_thread(fit.survey, lake, day + timedelta(days=1), lim)
    if found is None:
        return
    await agent_work.record(
        session_factory, "options-strategy-agent", "fit", "checked", fit.said(*found, lim),
        details=fit.counts(found[1]), now=now,
    )  # fmt: skip


async def run_fo_prices_job(
    session_factory: async_sessionmaker[AsyncSession] | None,
    *,
    fetch_day: fo_prices.Fetch = fo_prices.fetch,
    now: datetime | None = None,
    pause: float = fo_prices.PAUSE_SECONDS,
) -> list[date] | None:
    """The days it added; None while NSE downloads are off."""
    if get_settings().fo_universe_fetch != "on":
        return None
    async with _lock:
        return await _run(session_factory, fetch_day, now, pause)


async def _run(
    session_factory: async_sessionmaker[AsyncSession] | None,
    fetch_day: fo_prices.Fetch,
    now: datetime | None,
    pause: float,
) -> list[date]:
    try:
        moment = now or datetime.now(IST)
        lake = Path(get_settings().data_lake_path)
        had = max(fo_prices.kept_days(lake), default=None)
        added, problem = await fo_prices.keep_up(
            lake,
            wanted_days(moment, _recorded()),
            fetch_day=fetch_day,
            pause=pause,
        )
        if problem:
            logger.warning("fo_prices.stopped", problem=problem, added=len(added))
        if added:
            from src.orchestrator import agent_work

            await agent_work.record(
                session_factory, "data-ingestion-agent", "fo_prices", "kept",
                said(added, problem), details={"days": [d.isoformat() for d in added]}, now=moment,
            )  # fmt: skip
            if had is None or max(added) > had:
                await say_what_fits(session_factory, lake, max(added), moment)
        return added
    except Exception:  # noqa: BLE001 - tried again at the next run; the days kept stay
        logger.exception("fo_prices.job_failed")
        return []
