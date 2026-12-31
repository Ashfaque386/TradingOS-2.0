"""Fetches the years of one-minute prices the rule tests need (src.data.minute_history), in the
evening after the day's study and never while the market is open.

It looks every 20 minutes and does nothing until it may: not on a trading day between 8 AM and
7 PM, not before the day's study has been written, not while a study or a rule test is running.
It goes on until everything is up to the last session, and stops by itself when one of those comes
up. Never raises: what it could not fetch is tried again at the next look.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, time
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import get_settings
from src.data import minute_history
from src.data.nse_calendar import is_nse_trading_day
from src.engine.paper_trading.market_hours import IST
from src.models.fo_underlying import FoUnderlying

logger = structlog.get_logger(__name__)

MINUTE_HISTORY_JOB_ID = "minute_history"
EVERY_MINUTES = 20
DESK_FROM, DESK_UNTIL = time(8, 0), time(19, 0)

_lock = asyncio.Lock()
_last: dict[str, Any] = {}  # what the last run said, for the page


async def symbols(session_factory: async_sessionmaker[AsyncSession]) -> list[str]:
    """The listed F&O stocks, the two indices the desk trades, and India VIX."""
    async with session_factory() as db:
        rows = await db.execute(
            select(FoUnderlying.symbol).where(FoUnderlying.kind == "stock", FoUnderlying.listed)
        )
        stocks = sorted(rows.scalars())
    return [*minute_history.INDICES, minute_history.VIX, *stocks] if stocks else []


def desk_hours(now: datetime) -> str | None:
    """Why the evening's work may not run now, or None."""
    if is_nse_trading_day(now.date()) and DESK_FROM <= now.time() < DESK_UNTIL:
        return "trading days are kept for trading until 7 PM"
    return None


async def why_not_now(
    session_factory: async_sessionmaker[AsyncSession], now: datetime
) -> str | None:
    from src.orchestrator import research

    if get_settings().minute_history_years < 1:
        return "it is switched off (Settings > Trading desk)"
    if (why := desk_hours(now)) is not None:
        return why
    if research.busy():
        return "a study, a backtest or a rule test is running"
    if await research.due(session_factory, now):
        return "the day's study runs first"
    return None


async def run_minute_history_job(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    reader: minute_history.Reader | None = None,
    now: datetime | None = None,
) -> minute_history.Progress | None:
    """What it did, or None when it was not its time or everything was there."""
    from src.brokers.factory import build_configured_adapter
    from src.orchestrator import research

    if _lock.locked():
        return None
    async with _lock:
        at = now or datetime.now(IST)
        try:
            if (why := await why_not_now(session_factory, at)) is not None:
                _last.update(note=why)
                return None
            wanted = await symbols(session_factory)
            last = minute_history.last_finished_session(at)
            root, years = Path(get_settings().data_lake_path), get_settings().minute_history_years
            now_at = await asyncio.to_thread(minute_history.standing, root, wanted, last, years)
            if now_at["complete"] >= now_at["wanted"]:
                _last.update(note=None, failed={})
                return None
            source = reader or build_configured_adapter()
            if source is None:
                _last.update(note="no broker is connected")
                return None

            def stop() -> str | None:
                if (why := desk_hours(now or datetime.now(IST))) is not None:
                    return why
                return "a study or a test started" if research.busy() else None

            done = await minute_history.update(source, root, wanted, last, years=years, stop=stop)
            _last.update(
                at=datetime.now(IST).isoformat(timespec="seconds"),
                note=done.stopped,
                failed=dict(sorted(done.failed.items())[:20]),
            )
            logger.info(
                "minute_history.updated", updated=len(done.updated), complete=done.complete,
                wanted=done.wanted, failed=len(done.failed), stopped=done.stopped,
            )  # fmt: skip
            return done
        except Exception:  # noqa: BLE001 - tried again at the next look
            logger.exception("minute_history.failed")
            _last.update(note="it failed; the next look tries again")
            return None


def last_run() -> dict[str, Any]:
    return {"at": _last.get("at"), "note": _last.get("note"), "failed": _last.get("failed") or {}}


async def status(
    session_factory: async_sessionmaker[AsyncSession], now: datetime | None = None
) -> dict[str, Any]:
    """How far the history has come and what the last run said (Strategy > Research)."""
    at = now or datetime.now(IST)
    settings = get_settings()
    wanted = await symbols(session_factory)
    standing = await asyncio.to_thread(
        minute_history.standing, Path(settings.data_lake_path), wanted,
        minute_history.last_finished_session(at), settings.minute_history_years,
    )  # fmt: skip
    return {**standing, **last_run(), "running": _lock.locked()}
