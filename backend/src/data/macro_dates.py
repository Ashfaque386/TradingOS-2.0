"""The coming economic dates, read from the people who set them.

- **RBI policy decisions**: the meeting schedule on RBI's Monetary Policy overview, a financial year
  at a time (April to February), put up in March.
- **CPI, IIP and GDP releases**: MOSPI's Advance Release Calendar, a PDF for the financial year,
  brought up to date every month.

Plain parsing (`src.data.official_calendars`); no model guesses a date. The dates only add a note
to the trading day's plan ("a day the market can move on the news"): nothing trades differently.

A date a person added, changed or removed in Settings > Economic calendar is never touched. A date
the source moved is moved: what this module added before and the source no longer has goes, and the
new date comes. Each run is one `market_data_provenance` row (pipeline `macro_dates`).
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Protocol

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.data.calendar_sources import RBI_POLICY_PAGE, CalendarSourceError
from src.data.macro import exclusions
from src.data.nse_calendar import is_nse_trading_day
from src.data.official_calendars import (
    CalendarFormatError,
    ComingDate,
    pdf_text,
    read_mospi_calendar,
    read_rbi_schedule,
)
from src.models.macro import MacroEvent
from src.models.market_data_provenance import MarketDataProvenance

logger = structlog.get_logger(__name__)

PIPELINE = "macro_dates"
SOURCE_NAMES = {"rbi": "RBI", "mospi": "MOSPI"}


class DateSources(Protocol):
    async def rbi_policy_page(self) -> str: ...
    async def mospi_calendar(self) -> tuple[bytes, str]: ...


@dataclass(slots=True)
class DatesRefresh:
    """What a run did. `listed` is how many coming dates each source gave."""

    listed: dict[str, int] = field(default_factory=dict)
    changes: list[dict[str, str]] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)


async def _apply(
    db: AsyncSession, source: str, coming: list[ComingDate], url: str, today: date
) -> list[dict[str, str]]:
    """Brings the coming dates of one source in step with what it lists."""
    if not coming:  # the year's last date is past and the next year's are not out: nothing to do
        return []
    held = (await db.execute(select(MacroEvent).where(MacroEvent.day >= today))).scalars().all()
    wanted = {(c.day, c.kind): c for c in coming if c.day >= today}
    left_out = await exclusions(db)
    changes: list[dict[str, str]] = []

    def note(what: str, day: date, title: str) -> None:
        changes.append({"what": what, "day": day.isoformat(), "name": title})

    for event in held:
        # Today's stays whatever the list says: a list drops a date once it is out.
        if event.source == source and event.day > today and (event.day, event.kind) not in wanted:
            note("dropped", event.day, event.title)
            await db.delete(event)
    known = {(event.day, event.kind) for event in held}
    for key, date_ in sorted(wanted.items()):
        if key in known or key in left_out:
            continue
        db.add(
            MacroEvent(
                day=date_.day, kind=date_.kind, title=date_.title, source=source, source_url=url
            )
        )
        note("added", date_.day, date_.title)
    await db.flush()
    return changes


async def refresh_dates(
    db: AsyncSession,
    *,
    sources: DateSources,
    today: date,
    now: datetime | None = None,
    is_working_day: Callable[[date], bool] = is_nse_trading_day,
) -> DatesRefresh:
    """Reads both sources and brings the calendar in step. Commits. One source failing does not
    stop the other, and leaves the dates it gave before."""
    moment = now or datetime.now(UTC)
    outcome = DatesRefresh()

    async def rbi() -> tuple[list[ComingDate], str]:
        coming = read_rbi_schedule(await sources.rbi_policy_page())
        return [c for c in coming if c.day >= today], RBI_POLICY_PAGE

    async def mospi() -> tuple[list[ComingDate], str]:
        content, url = await sources.mospi_calendar()
        text = pdf_text(content)
        return read_mospi_calendar(text, today=today, is_working_day=is_working_day), url

    for name, read in (("rbi", rbi), ("mospi", mospi)):
        try:
            coming, url = await read()
            async with db.begin_nested():
                outcome.changes += await _apply(db, name, coming, url, today)
            outcome.listed[name] = len(coming)
        except (CalendarSourceError, CalendarFormatError) as exc:
            outcome.failed[name] = str(exc)[:300]
    status = "success" if not outcome.failed else ("partial" if outcome.listed else "failed")
    db.add(
        MarketDataProvenance(
            pipeline=PIPELINE,
            source="+".join(SOURCE_NAMES),
            status=status,
            symbols_processed=len(outcome.listed),
            rows_ingested=sum(outcome.listed.values()),
            error_message=("; ".join(outcome.failed.values()))[:1024] or None,
            details={
                "listed": outcome.listed,
                "failed": outcome.failed,
                "changes": outcome.changes,
            },
            started_at=moment,
        )
    )
    await db.commit()
    logger.info(
        "macro_dates.refreshed",
        listed=outcome.listed,
        changes=len(outcome.changes),
        failed=sorted(outcome.failed),
    )
    return outcome
