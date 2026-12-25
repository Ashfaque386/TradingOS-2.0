"""fundamentals-read, valuation-read and macro-calendar-read (gap G28): what the fundamentals,
valuation and macro agents read.

Each returns only what is stored from a real source (src/data/fundamentals.py,
src/data/macro.py), with that source named, and says in `gap` what is missing and why instead of
filling it in. Numbers are strings, as the filing or MOSPI gave them, so nothing is rounded on the
way to an agent.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import src.core.db as db_module
from src.core.config import get_settings
from src.data.fundamentals import quarters_for, valuation_for
from src.data.macro import calendar, indicator_summary

# Defined here, not imported from the engine: the heartbeat loads these skills and must load
# nothing under src.engine (tests/test_agents_heartbeat.py).
IST = ZoneInfo("Asia/Kolkata")
QUARTERS_SHOWN = 8
CALENDAR_DAYS_AHEAD = 60
CALENDAR_DAYS_BACK = 45


def session_factory() -> async_sessionmaker[AsyncSession]:
    """The sessions a skill reads with (a test replaces this)."""
    return db_module.get_session_factory()


def _text(value: Decimal | date | datetime | None) -> str | None:
    return (
        None
        if value is None
        else (format(value, "f") if isinstance(value, Decimal) else value.isoformat())
    )


def _symbol(params: dict[str, Any]) -> str | None:
    symbol = str(params.get("symbol") or "").strip().upper()
    return symbol or None


async def fundamentals_read(params: dict[str, Any]) -> dict[str, Any]:
    symbol = _symbol(params)
    if symbol is None:
        return {"symbol": None, "quarters": [], "gap": "no symbol was given"}
    async with session_factory()() as db:
        quarters = await quarters_for(db, symbol)
    return {
        "symbol": symbol,
        "quarters": [
            {
                "period_start": _text(q.period_start),
                "period_end": _text(q.period_end),
                "consolidated": q.consolidated,
                "revenue_inr": _text(q.revenue),
                "revenue_basis": q.revenue_basis,
                "net_profit_inr": _text(q.net_profit),
                "eps_basic_inr": _text(q.eps_basic),
                "share_count": _text(q.share_count),
                "audited": q.audited,
                "filed_at": _text(q.filed_at),
                "source": q.source,
                "filing_url": q.filing_url,
            }
            for q in quarters[:QUARTERS_SHOWN]
        ],
        "gap": None
        if quarters
        else f"no results are held for {symbol}: it has no subscription, or NSE has not served "
        "its filings yet",
    }


async def valuation_read(params: dict[str, Any]) -> dict[str, Any]:
    symbol = _symbol(params)
    if symbol is None:
        return {"symbol": None, "pe": None, "gap": "no symbol was given"}
    async with session_factory()() as db:
        valuation = await valuation_for(db, symbol, lake_root=Path(get_settings().data_lake_path))
    return {
        "symbol": symbol,
        "close_inr": _text(valuation.close),
        "close_date": _text(valuation.close_date),
        "trailing_eps_inr": _text(valuation.trailing_eps),
        "eps_quarters": [_text(d) for d in valuation.eps_quarters],
        "pe": _text(valuation.pe),
        "earnings_yield_pct": _text(valuation.earnings_yield_pct),
        "basis": "close from the data lake; trailing EPS is the sum of the last four reported "
        "quarters' basic EPS",
        "gap": valuation.gap,
        "note": valuation.note,
    }


async def macro_calendar_read(params: dict[str, Any]) -> dict[str, Any]:
    try:
        ahead = max(1, min(int(params.get("days_ahead", CALENDAR_DAYS_AHEAD)), 366))
    except (TypeError, ValueError):
        ahead = CALENDAR_DAYS_AHEAD
    async with session_factory()() as db:
        return await macro_snapshot(db, days_ahead=ahead)


async def macro_snapshot(
    db: AsyncSession, *, days_ahead: int = CALENDAR_DAYS_AHEAD, today: date | None = None
) -> dict[str, Any]:
    """The macro calendar around today and the newest released figures, as the skill and the
    pipeline's market-analysis step both see them."""
    today = today or datetime.now(IST).date()
    events = await calendar(
        db, start=today - timedelta(days=CALENDAR_DAYS_BACK), end=today + timedelta(days=days_ahead)
    )
    indicators = await indicator_summary(db, today)
    upcoming = [e for e in events if e.day >= today]
    gaps = []
    if not upcoming:
        gaps.append(
            "no upcoming macro dates are entered: RBI and MOSPI do not publish them in a form the "
            "app can read, so they are added in Settings > Economic calendar"
        )
    gaps += [
        f"the newest {i.indicator.replace('_', ' ')} figure is for {i.period:%B %Y}, which is old"
        for i in indicators
        if i.stale
    ]
    return {
        "today": _text(today),
        "events": [
            {
                "day": _text(e.day),
                "kind": e.kind,
                "title": e.title,
                "source": e.source,
                "upcoming": e.day >= today,
            }
            for e in events
        ],
        "indicators": [
            {
                "indicator": i.indicator,
                "month": i.period.strftime("%Y-%m"),
                "value_pct": _text(i.value),
                "base_year": i.base_year,
                "stale": i.stale,
                "source": "mospi",
            }
            for i in indicators
        ],
        "gap": "; ".join(gaps) or None,
    }
