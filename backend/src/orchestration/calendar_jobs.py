"""The daily checks that keep the calendars up to date: NSE's holidays, and the economic dates.

- **NSE calendar**, 07:50 and shortly after startup (src/data/nse_holiday_fetch.py), while
  "Check NSE's holiday list every day" is on. Before the desk's day begins, so a holiday NSE
  announced overnight is known in time.
- **Economic dates** (src/data/macro_dates.py), with the released figures at 08:05
  (`fundamentals_jobs.run_macro_job`), while the company and economic fetch is on.

Both do the work only when it is due, so an app started five times a day asks each site once, and
a day the machine was off is made up the next time it is on. What was done is said under the macro
agent's name. "Check now" in Settings runs the same functions.
"""

import asyncio
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import get_settings
from src.data import macro_dates, nse_holiday_fetch
from src.data.calendar_sources import CalendarSources
from src.data.fundamentals import last_success
from src.data.macro_dates import DateSources, DatesRefresh, refresh_dates
from src.data.nse_holiday_fetch import HolidayRefresh, HolidaySources, refresh_nse_holidays
from src.engine.paper_trading.market_hours import IST
from src.orchestration.holiday_reminder import sync_holiday_reminders

logger = structlog.get_logger(__name__)

NSE_CALENDAR_JOB_ID = "nse_calendar_refresh"
NSE_CALENDAR_HOUR_IST, NSE_CALENDAR_MINUTE_IST = 7, 50
CALENDAR_AGENT = "macro-agent"
DUE_AFTER = timedelta(hours=20)
# "Check now" while the morning check is still at it waits its turn, and then finds nothing to do.
_one_at_a_time = asyncio.Lock()
_DID = {"added": "added", "dropped": "took out", "renamed": "renamed"}


def _changes_in_words(changes: Sequence[dict[str, str]]) -> str:
    """`added Holi on 22 Mar 2027 and Diwali on 29 Oct 2027`, at most six of them by name."""
    named = []
    for change in changes[:6]:
        day = date.fromisoformat(change["day"])
        named.append(f"{_DID[change['what']]} {change['name']} on {day.day} {day:%b %Y}")
    more = f", and {len(changes) - 6} more" if len(changes) > 6 else ""
    return ", ".join(named) + more


def holidays_in_words(outcome: HolidayRefresh) -> str:
    years = " and ".join(str(y) for y in sorted(outcome.years))
    if not outcome.years:
        if outcome.problems:
            return f"Could not use NSE's holiday list: {'; '.join(outcome.problems)}."
        return "NSE has not put up this year's holiday list yet; the calendar is unchanged."
    changes = [c.as_details() for c in outcome.changes]
    said = _changes_in_words(changes) if changes else "nothing to change"
    problem = f" Not everything could be read: {'; '.join(outcome.problems)}." * bool(
        outcome.problems
    )
    return f"Read NSE's holiday list for {years}: {said}.{problem}"


def dates_in_words(outcome: DatesRefresh) -> str:
    names = [macro_dates.SOURCE_NAMES[s] for s in outcome.listed]
    if not names:
        return f"Could not read the economic dates: {'; '.join(outcome.failed.values())}."
    said = _changes_in_words(outcome.changes) if outcome.changes else "nothing to change"
    problem = f" Not everything could be read: {'; '.join(outcome.failed.values())}." * bool(
        outcome.failed
    )
    return f"Read the coming economic dates from {' and '.join(names)}: {said}.{problem}"


async def _credit(
    session_factory: async_sessionmaker[AsyncSession] | None, verdict: str, reason: str
) -> None:
    from src.orchestrator import agent_work

    await agent_work.record(session_factory, CALENDAR_AGENT, "calendar", verdict, reason)


async def check_nse_calendar(
    db: AsyncSession,
    source: HolidaySources,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None,
    now: datetime | None = None,
) -> HolidayRefresh:
    """Reads NSE's list now, brings the calendar and the missing-year reminders in step, and says
    so under the macro agent."""
    moment = now or datetime.now(UTC)
    today = moment.astimezone(IST).date()
    async with _one_at_a_time:
        outcome = await refresh_nse_holidays(db, source=source, today=today, now=moment)
        await sync_holiday_reminders(db, today=today)
    verdict = "changed" if outcome.changes else ("failed" if not outcome.years else "checked")
    if not outcome.years and not outcome.problems:
        verdict = "checked"
    await _credit(session_factory, verdict, holidays_in_words(outcome))
    return outcome


async def check_economic_dates(
    db: AsyncSession,
    sources: DateSources,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None,
    now: datetime | None = None,
) -> DatesRefresh:
    """Reads RBI's and MOSPI's coming dates now, and says so under the macro agent."""
    moment = now or datetime.now(UTC)
    async with _one_at_a_time:
        outcome = await refresh_dates(
            db, sources=sources, today=moment.astimezone(IST).date(), now=moment
        )
    verdict = "changed" if outcome.changes else ("checked" if outcome.listed else "failed")
    await _credit(session_factory, verdict, dates_in_words(outcome))
    return outcome


async def _due(db: AsyncSession, pipeline: str, moment: datetime) -> bool:
    last = await last_success(db, pipeline)
    return last is None or moment - last >= DUE_AFTER


async def run_nse_calendar_job(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    source: HolidaySources | None = None,
    now: datetime | None = None,
) -> HolidayRefresh | None:
    """The daily check; None when it is switched off or not due. Never raises."""
    if get_settings().nse_calendar_fetch != "on":
        return None
    moment = now or datetime.now(UTC)
    try:
        async with session_factory() as db:
            if not await _due(db, nse_holiday_fetch.PIPELINE, moment):
                return None
            if source is not None:
                return await check_nse_calendar(
                    db, source, session_factory=session_factory, now=moment
                )
            async with CalendarSources() as live:
                return await check_nse_calendar(
                    db, live, session_factory=session_factory, now=moment
                )
    except Exception:  # noqa: BLE001 - tried again tomorrow; the calendar keeps what it has
        logger.exception("nse_calendar.job_failed")
        return None


async def run_economic_dates(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    sources: DateSources | None = None,
    now: datetime | None = None,
) -> DatesRefresh | None:
    """The daily look at RBI's and MOSPI's dates; None when it is not due. Never raises."""
    moment = now or datetime.now(UTC)
    try:
        async with session_factory() as db:
            if not await _due(db, macro_dates.PIPELINE, moment):
                return None
            if sources is not None:
                return await check_economic_dates(
                    db, sources, session_factory=session_factory, now=moment
                )
            async with CalendarSources() as live:
                return await check_economic_dates(
                    db, live, session_factory=session_factory, now=moment
                )
    except Exception:  # noqa: BLE001 - tried again tomorrow; the calendar keeps what it has
        logger.exception("macro_dates.job_failed")
        return None
