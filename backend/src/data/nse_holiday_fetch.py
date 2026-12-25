"""Keeps the trading calendar in step with NSE's own list, every morning.

NSE (the exchange, not SEBI) publishes the trading holidays: the current year's on its holiday
page, and the next year's as a circular in December. Both are read here, checked
(`src.data.official_calendars`) and brought into the `nse_holidays` table. No model is involved.

The rules, in order:

- **A list is taken whole or not at all.** One date whose weekday does not match, a repeated or a
  missing line, an odd number of dates: nothing changes and an engine alert says why.
- **A person's word stands.** A date somebody entered, changed or removed in Settings is never
  touched. Where NSE says otherwise, the Settings page shows the difference.
- **Only what the fetch added may the fetch change.** Dates from NSE are renamed or dropped when
  its list changes; more than `MOST_DROPPED` coming dates gone at once is taken for a broken list.
- **The past is left alone.** Only today and later is changed: a backtest of last March must not
  see its calendar move.
- The dates that are built in or in the calendar file are never changed; if NSE's list lacks a
  coming one on a weekday, an engine alert says so.

Each run is one `market_data_provenance` row (pipeline `nse_calendar`). Its details carry the lists
as NSE has them, the last change made, and are what Settings > NSE calendar shows.
"""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.audit.service import write_audit_entry
from src.data.calendar_sources import (
    NSE_CIRCULAR_FILE,
    NSE_HOLIDAY_PAGE,
    CalendarSourceError,
)
from src.data.nse_calendar import fixed_holiday_name, load_file_holiday_entries
from src.data.nse_holiday_store import (
    ADDED_BY_NSE,
    SOURCE_NSE,
    exclusions,
    load_into_calendar,
)
from src.data.official_calendars import (
    CalendarFormatError,
    HolidayList,
    holiday_circular_file,
    pdf_text,
    read_holiday_circular,
    read_holiday_master,
)
from src.models.market_data_provenance import MarketDataProvenance
from src.models.nse_holiday import NseHoliday
from src.orchestration.engine_alerts import AlertCandidate, sync_conditions_safely

logger = structlog.get_logger(__name__)

PIPELINE = "nse_calendar"
SOURCE = "NSE"
ALERT_PREFIX = "calendar:nse"
CIRCULAR_FROM_MONTH = 12  # NSE publishes the next year's list in December
MOST_DROPPED = 3
# NSE's site turns requests away now and then; that is worth a message only once it goes on.
UNREACHABLE_AFTER = timedelta(days=3)


class HolidaySources(Protocol):
    async def nse_holidays(self) -> Any: ...
    async def nse_circulars(self, first: date, last: date) -> Any: ...
    async def nse_circular(self, name: str) -> bytes: ...


@dataclass(frozen=True, slots=True)
class Change:
    day: date
    name: str
    what: str  # added | renamed | dropped

    def as_details(self) -> dict[str, str]:
        return {"day": self.day.isoformat(), "name": self.name, "what": self.what}


@dataclass(slots=True)
class HolidayRefresh:
    """What a run did. `refused` are lists that could not be trusted, `unreachable` sites that did
    not answer; `years` are the ones whose list was read this time."""

    years: list[int] = field(default_factory=list)
    changes: list[Change] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    unreachable: list[str] = field(default_factory=list)

    @property
    def problems(self) -> list[str]:
        return self.refused + self.unreachable


async def last_run(db: AsyncSession, *, succeeded: bool = False) -> MarketDataProvenance | None:
    """The newest run, or the newest one that read a list."""
    query = select(MarketDataProvenance).where(MarketDataProvenance.pipeline == PIPELINE)
    if succeeded:
        query = query.where(MarketDataProvenance.status.in_(("success", "partial")))
    return (
        await db.execute(query.order_by(MarketDataProvenance.completed_at.desc()).limit(1))
    ).scalar_one_or_none()


async def _not_read_since(db: AsyncSession, before: MarketDataProvenance | None) -> datetime | None:
    """When a list was last read; on a stack that never read one, when it first tried."""
    if before is not None:
        return before.completed_at
    first = select(func.min(MarketDataProvenance.completed_at)).where(
        MarketDataProvenance.pipeline == PIPELINE
    )
    return (await db.execute(first)).scalar_one_or_none()


def lists_of(run: MarketDataProvenance | None) -> dict[int, dict[str, Any]]:
    """NSE's lists as of `run`, by year: {"days": {iso: name}, "muhurat": iso or None, "url",
    "file"}."""
    details = (run.details or {}) if run is not None else {}
    return {int(year): entry for year, entry in (details.get("lists") or {}).items()}


async def listed_by_nse(db: AsyncSession, day: date) -> bool:
    """Whether NSE's list, as last read, has `day`."""
    held = lists_of(await last_run(db, succeeded=True)).get(day.year)
    return held is not None and day.isoformat() in held["days"]


async def _apply(db: AsyncSession, listed: HolidayList, url: str, today: date) -> list[Change]:
    """Brings the table in step with one year's list. Raises `CalendarFormatError`, with nothing
    changed, when too many of the dates it added before are gone from it."""
    named = {h.day: h.name for h in listed.holidays if h.day >= today}
    rows = {
        row.day: row
        for row in (
            await db.execute(
                select(NseHoliday).where(
                    NseHoliday.day >= max(today, date(listed.year, 1, 1)),
                    NseHoliday.day <= date(listed.year, 12, 31),
                )
            )
        ).scalars()
    }
    gone = [row for day, row in rows.items() if row.source == SOURCE_NSE and day not in named]
    if len(gone) > MOST_DROPPED:
        raise CalendarFormatError(
            f"NSE's list for {listed.year} no longer has {len(gone)} dates it had before"
        )
    in_file = load_file_holiday_entries()
    left_out = await exclusions(db)
    changes: list[Change] = []
    for day, name in sorted(named.items()):
        row = rows.get(day)
        if row is not None:
            if row.source == SOURCE_NSE and row.name != name:
                changes.append(Change(day, name, "renamed"))
                row.name = name
            continue
        if fixed_holiday_name(day) is not None or day in in_file or day in left_out:
            continue
        db.add(
            NseHoliday(day=day, name=name, added_by=ADDED_BY_NSE, source=SOURCE_NSE, source_url=url)
        )
        changes.append(Change(day, name, "added"))
    for row in gone:
        changes.append(Change(row.day, row.name, "dropped"))
        await db.delete(row)
    await db.flush()
    return changes


def _entry(listed: HolidayList, url: str, file: str | None) -> dict[str, Any]:
    return {
        "days": {h.day.isoformat(): h.name for h in listed.holidays},
        "muhurat": listed.muhurat.isoformat() if listed.muhurat else None,
        "url": url,
        "file": file,
    }


async def _read_page(source: HolidaySources, today: date) -> HolidayList | None:
    """The list on NSE's page, or None when it is still last year's (around New Year)."""
    listed = read_holiday_master(await source.nse_holidays())
    if listed.year == today.year - 1:
        return None
    if listed.year not in (today.year, today.year + 1):
        raise CalendarFormatError(f"NSE's holiday page has a list for {listed.year}")
    return listed


async def _read_circular(
    source: HolidaySources, year: int, today: date, known_file: str | None
) -> tuple[HolidayList, str] | None:
    """Next year's list from its circular, or None while it is not out or already read."""
    file = holiday_circular_file(
        await source.nse_circulars(date(year - 1, 12, 1), today), year=year
    )
    if file is None or file == known_file:
        return None
    return read_holiday_circular(pdf_text(await source.nse_circular(file)), year=year), file


def differences(
    lists: dict[int, dict[str, Any]], today: date, *, taken_out: frozenset[date] = frozenset()
) -> list[tuple[date, str]]:
    """The coming weekday holidays that are built in or in the calendar file and NSE's list does not
    have, for the years it was read for. (`taken_out` are the file's dates a person removed.)"""
    known: dict[date, str] = {}
    for year in lists:
        for day, name in load_file_holiday_entries().items():
            if day.year == year and day not in taken_out:
                known[day] = name or "a holiday"
        for month_day in _fixed_days(year):
            known[month_day] = fixed_holiday_name(month_day) or "a holiday"
    return [
        (day, name)
        for day, name in sorted(known.items())
        if day >= today and day.weekday() < 5 and day.isoformat() not in lists[day.year]["days"]
    ]


def _fixed_days(year: int) -> list[date]:
    first = date(year, 1, 1)
    days = (first + timedelta(days=n) for n in range(366))
    return [d for d in days if d.year == year and fixed_holiday_name(d) is not None]


def _alerts(
    outcome: HolidayRefresh,
    lists: dict[int, dict[str, Any]],
    unreachable_since: datetime | None,
    today: date,
    taken_out: frozenset[date],
    now: datetime,
) -> list[AlertCandidate]:
    present: list[AlertCandidate] = []
    if outcome.refused:
        present.append(
            AlertCandidate(
                key=f"{ALERT_PREFIX}:refused",
                kind="nse_calendar_refused",
                severity="warning",
                title="NSE's holiday list could not be trusted",
                detail=(
                    "; ".join(outcome.refused)[:900] + ". Nothing in the calendar was changed. "
                    "Compare it with NSE's own page, and correct it in Settings > NSE calendar if "
                    "needed."
                ),
            )
        )
    long_gone = unreachable_since is not None and now - unreachable_since >= UNREACHABLE_AFTER
    if outcome.unreachable and not outcome.years and long_gone:
        present.append(
            AlertCandidate(
                key=f"{ALERT_PREFIX}:unreachable",
                kind="nse_calendar_not_checked",
                severity="warning",
                title="NSE's holiday list has not been read lately",
                detail=(
                    "; ".join(outcome.unreachable)[:900] + ". The calendar keeps the dates it has "
                    "and the app tries again every day. A new date can be added in Settings > NSE "
                    "calendar meanwhile."
                ),
            )
        )
    unlisted = differences(lists, today, taken_out=taken_out)
    if unlisted:
        named = ", ".join(f"{day.day} {day:%b %Y} ({name})" for day, name in unlisted[:8])
        present.append(
            AlertCandidate(
                key=f"{ALERT_PREFIX}:difference",
                kind="nse_calendar_difference",
                severity="warning",
                title="The calendar has a holiday NSE does not list",
                detail=(
                    f"{named}. The app treats it as a holiday until somebody removes it in "
                    "Settings > NSE calendar."
                ),
            )
        )
    return present


async def refresh_nse_holidays(
    db: AsyncSession, *, source: HolidaySources, today: date, now: datetime | None = None
) -> HolidayRefresh:
    """Reads NSE's lists and brings the calendar in step. Commits. A site that does not answer or a
    list that cannot be trusted is in the outcome, never an exception."""
    moment = now or datetime.now(UTC)
    outcome = HolidayRefresh()
    before = await last_run(db, succeeded=True)
    lists = {y: entry for y, entry in lists_of(before).items() if y >= today.year}
    following = today.year + 1

    async def take(listed: HolidayList, url: str, file: str | None) -> None:
        async with db.begin_nested():
            changes = await _apply(db, listed, url, today)
        outcome.changes += changes
        outcome.years.append(listed.year)
        lists[listed.year] = _entry(listed, url, file)

    try:
        listed = await _read_page(source, today)
        if listed is not None:
            await take(listed, NSE_HOLIDAY_PAGE, None)
    except CalendarSourceError as exc:
        outcome.unreachable.append(str(exc))
    except CalendarFormatError as exc:
        outcome.refused.append(str(exc))

    if today.month >= CIRCULAR_FROM_MONTH and following not in outcome.years:
        known = lists.get(following, {}).get("file")
        try:
            circular = await _read_circular(source, following, today, known)
            if circular is not None:
                await take(circular[0], NSE_CIRCULAR_FILE + circular[1], circular[1])
        except CalendarSourceError as exc:
            outcome.unreachable.append(str(exc))
        except CalendarFormatError as exc:
            outcome.refused.append(str(exc))

    changed = [change.as_details() for change in outcome.changes]
    if changed:
        await write_audit_entry(
            db,
            actor="system",
            action="nse_holiday.updated_from_nse",
            entity_type="nse_holiday",
            entity_id=",".join(str(y) for y in sorted(outcome.years)),
            details={"changes": changed},
        )
    last_change = (before.details or {}).get("last_change") if before is not None else None
    problems = outcome.problems
    status = "success" if not problems else ("partial" if outcome.years else "failed")
    db.add(
        MarketDataProvenance(
            pipeline=PIPELINE,
            source=SOURCE,
            status=status,
            symbols_processed=len(outcome.years),
            rows_ingested=sum(len(lists[y]["days"]) for y in outcome.years),
            error_message="; ".join(problems)[:1024] or None,
            details={
                "lists": {str(y): entry for y, entry in sorted(lists.items())},
                "last_change": (
                    {"at": moment.isoformat(), "changes": changed} if changed else last_change
                ),
            },
            started_at=moment,
        )
    )
    await db.commit()
    await load_into_calendar(db)
    taken_out = frozenset(await exclusions(db))
    await sync_conditions_safely(
        db,
        source="event",
        prefix=ALERT_PREFIX,
        present=_alerts(
            outcome,
            lists,
            await _not_read_since(db, before),
            today,
            taken_out,
            moment,
        ),
    )
    logger.info(
        "nse_calendar.refreshed",
        years=outcome.years,
        changes=len(outcome.changes),
        problems=len(problems),
    )
    return outcome
