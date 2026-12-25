"""The scheduled fetches behind the fundamentals, valuation and macro agents (gap G28).

Both jobs are looked at once a day (and once at startup), but do the work only when it is due, so
a day the machine was off is made up the next time it is on without anyone hitting NSE or MOSPI
more often than needed:

- fundamentals: weekly, or at once for a subscribed symbol that has none yet. Results come out
  once a quarter, within weeks of its end; a week's delay is of no consequence to an agent.
- macro: daily. MOSPI and RBI publish on their own dates; once a day is cheap. The coming dates
  (src/orchestration/calendar_jobs.py) are looked at straight after the released figures.
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import get_settings
from src.data.fundamentals import NseFilings, last_success, refresh_fundamentals
from src.data.macro import MacroSources, refresh_macro
from src.data.macro_dates import DateSources
from src.models.company_fundamentals import CompanyFundamentals
from src.orchestration.calendar_jobs import run_economic_dates

logger = structlog.get_logger(__name__)

FUNDAMENTALS_JOB_ID = "fundamentals_refresh"
MACRO_JOB_ID = "macro_refresh"
FUNDAMENTALS_HOUR_IST, FUNDAMENTALS_MINUTE_IST = 7, 45
MACRO_HOUR_IST, MACRO_MINUTE_IST = 8, 5
FUNDAMENTALS_DUE_AFTER = timedelta(days=6, hours=20)
MACRO_DUE_AFTER = timedelta(hours=20)

# The symbols worth fetching: those with a paper or live subscription (market_data_scheduler).
SymbolSource = Callable[[async_sessionmaker[AsyncSession]], Awaitable[list[str]]]


async def fundamentals_due(db: AsyncSession, symbols: list[str], now: datetime) -> list[str]:
    """The symbols to fetch now: all of them when the last run is a week old, else only those
    with no quarter held yet."""
    last = await last_success(db, "fundamentals")
    if last is None or now - last >= FUNDAMENTALS_DUE_AFTER:
        return symbols
    held = set((await db.execute(select(CompanyFundamentals.symbol).distinct())).scalars().all())
    return [s for s in symbols if s not in held]


async def run_fundamentals_job(
    session_factory: async_sessionmaker[AsyncSession],
    active_symbols: SymbolSource,
    *,
    filings: NseFilings | None = None,
    now: datetime | None = None,
) -> None:
    if get_settings().company_data_fetch != "on":
        return
    symbols = await active_symbols(session_factory)
    if not symbols:
        return
    async with session_factory() as db:
        due = await fundamentals_due(db, symbols, now or datetime.now(UTC))
        if not due:
            return
        source = filings or NseFilings()
        try:
            result = await refresh_fundamentals(db, due, source=source)
        finally:
            if filings is None:
                await source.__aexit__(None, None, None)
    logger.info(
        "fundamentals.job_ran",
        symbols=result.symbols,
        stored=result.stored,
        failed=len(result.failed),
    )


async def run_macro_job(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    sources: MacroSources | None = None,
    dates: DateSources | None = None,
    now: datetime | None = None,
) -> None:
    if get_settings().company_data_fetch != "on":
        return
    moment = now or datetime.now(UTC)
    await _refresh_figures(session_factory, sources, moment)
    await run_economic_dates(session_factory, sources=dates, now=moment)


async def _refresh_figures(
    session_factory: async_sessionmaker[AsyncSession],
    sources: MacroSources | None,
    moment: datetime,
) -> None:
    async with session_factory() as db:
        last = await last_success(db, "macro_data")
        if last is not None and moment - last < MACRO_DUE_AFTER:
            return
        source = sources or MacroSources()
        try:
            result = await refresh_macro(db, sources=source, today=moment.date())
        finally:
            if sources is None:
                await source.__aexit__(None, None, None)
    logger.info(
        "macro.job_ran",
        readings=result.readings,
        meetings=result.meetings,
        failed=sorted(result.failed),
    )
