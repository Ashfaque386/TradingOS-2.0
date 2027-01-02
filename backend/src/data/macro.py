"""Macro data for the macro agent (gap G28): released figures, policy meetings, and the dates a
person adds.

- **Released figures**, from MOSPI's API (api.mospi.gov.in): all-India CPI inflation (combined,
  general index) and IIP growth (general index), each year on year, by month. MOSPI's API carries
  CPI only on the 2012 base, which ends at December 2025: the 2024-base series is not on it
  (2026-12-05). The figures are stored with their month, and `indicator_summary` says when the
  newest is old, so a stale figure is never read as this month's.
- **Past Monetary Policy Committee decisions**, from RBI's Monetary Policy Statements: the
  resolution of each meeting, dated its last day. The page lists the newest ten papers, which is
  the last two meetings or so; the older decisions are kept from the days they were on it.
- **Coming dates** (the next MPC meetings, CPI, IIP and GDP releases) are read from RBI's meeting
  schedule and MOSPI's release calendar by `src.data.macro_dates`; a person can add, change or
  remove one in Settings > Economic calendar.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.data.fundamentals import USER_AGENT
from src.data.official_calendars import not_rbi_page, words_of
from src.models.calendar_exclusion import CalendarExclusion
from src.models.macro import MACRO_EVENT_KINDS, MacroEvent, MacroIndicator
from src.models.market_data_provenance import MarketDataProvenance

logger = structlog.get_logger(__name__)

MOSPI_API = "https://api.mospi.gov.in/api"
RBI = "https://www.rbi.org.in"
RBI_STATEMENTS_PAGE = f"{RBI}/functions/monetary-policy/monetary-policy-statements"
MONTHS = {
    name: number
    for number, name in enumerate(
        (
            "january",
            "february",
            "march",
            "april",
            "may",
            "june",
            "july",
            "august",
            "september",
            "october",
            "november",
            "december",
        ),
        start=1,
    )
}
MOSPI_PAGE_SIZE = 200  # the most MOSPI's API gives per page
MOSPI_MAX_PAGES = 200  # a bound, in case its page count is ever wrong
CALENDAR = "macro"  # in calendar_exclusions
# A newest figure older than this (from its month's start) is called stale.
STALE_AFTER = timedelta(days=75)

_RESOLUTION = re.compile(
    r"Resolution of the Monetary Policy Committee(?: \(MPC\))?\s*,?\s*"
    r"(?P<m1>[A-Z][a-z]+)\s+(?P<d1>\d{1,2})\s*(?:to|-|–)\s*(?:(?P<m2>[A-Z][a-z]+)\s+)?"
    r"(?P<d2>\d{1,2}),\s*(?P<y>\d{4})"
)
# A link to a page of RBI's own (the PDF beside each paper is on another of its hosts).
_PAPER = re.compile(
    r"<a\b[^>]*?\bhref=[\"'](?P<path>/[^\"'\s]+)[\"'][^>]*>(?P<words>.*?)</a>", re.DOTALL
)


class MacroSourceError(Exception):
    """MOSPI or RBI did not answer as expected."""


@dataclass(frozen=True, slots=True)
class Reading:
    indicator: str
    period: date
    value: Decimal
    index_value: Decimal | None
    base_year: str


def _decimal(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None


def cpi_readings(rows: Iterable[dict[str, Any]]) -> list[Reading]:
    """All-India, combined (rural and urban), general-index CPI inflation from MOSPI's rows."""
    out: list[Reading] = []
    for row in rows:
        if (
            str(row.get("state", "")).lower() != "all india"
            or str(row.get("sector", "")).lower() != "combined"
            or str(row.get("group", "")).lower() != "general"
        ):
            continue
        month = MONTHS.get(str(row.get("month", "")).lower())
        value = _decimal(row.get("inflation"))
        if month is None or value is None:
            continue
        out.append(
            Reading(
                indicator="cpi_inflation",
                period=date(int(row["year"]), month, 1),
                value=value,
                index_value=_decimal(row.get("index")),
                base_year=str(row.get("baseyear") or ""),
            )
        )
    return out


def iip_readings(rows: Iterable[dict[str, Any]]) -> list[Reading]:
    """IIP growth for the general index from MOSPI's rows."""
    out: list[Reading] = []
    for row in rows:
        if (
            str(row.get("type", "")).lower() != "general"
            or str(row.get("category", "")).lower() != "general"
        ):
            continue
        month = MONTHS.get(str(row.get("month", "")).lower())
        value = _decimal(row.get("growth_rate"))
        if month is None or value is None:
            continue
        out.append(
            Reading(
                indicator="iip_growth",
                period=date(int(row["year"]), month, 1),
                value=value,
                index_value=_decimal(row.get("index")),
                base_year=str(row.get("base_year") or ""),
            )
        )
    return out


@dataclass(frozen=True, slots=True)
class PolicyMeeting:
    day: date
    title: str
    url: str | None


def policy_meetings(page: str) -> list[PolicyMeeting]:
    """The MPC resolutions on RBI's statements page, each dated the meeting's last day."""
    found: dict[date, PolicyMeeting] = {}
    for paper in _PAPER.finditer(page):
        match = _RESOLUTION.search(words_of(paper["words"]))
        if match is None:
            continue
        month = MONTHS.get((match.group("m2") or match.group("m1")).lower())
        if month is None:
            continue
        day = date(int(match.group("y")), month, int(match.group("d2")))
        found.setdefault(
            day, PolicyMeeting(day=day, title=match.group(0)[:160], url=RBI + paper["path"])
        )
    return sorted(found.values(), key=lambda m: m.day)


class MacroSources:
    """MOSPI's API and RBI's policy statements."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=30.0,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/html;q=0.9"},
        )

    async def __aenter__(self) -> "MacroSources":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._client.aclose()

    async def _mospi_page(
        self, path: str, params: dict[str, Any], page: int
    ) -> tuple[list[dict[str, Any]], int]:
        response = await self._client.get(
            f"{MOSPI_API}/{path}",
            params={**params, "limit": MOSPI_PAGE_SIZE, "page": page, "format": "json"},
        )
        if response.status_code != 200:
            raise MacroSourceError(f"MOSPI answered {response.status_code} for {path}")
        try:
            body = response.json()
        except ValueError as exc:
            raise MacroSourceError(f"MOSPI's answer for {path} was not JSON") from exc
        pages = int((body.get("meta_data") or {}).get("totalPages") or 1)
        return list(body.get("data") or []), pages

    async def cpi(self, year: int) -> list[Reading]:
        """A year's all-India CPI inflation (2012 base). MOSPI's API filters by year only, so a
        year is some 130 pages; paging stops once all twelve months are found."""
        found: dict[date, Reading] = {}
        page, pages = 1, 1
        while page <= min(pages, MOSPI_MAX_PAGES):
            rows, pages = await self._mospi_page(
                "cpi/getCPIIndex", {"base_year": 2012, "year": year}, page
            )
            for reading in cpi_readings(rows):
                found.setdefault(reading.period, reading)
            if not rows or len(found) == 12:
                break
            page += 1
        return sorted(found.values(), key=lambda r: r.period)

    async def iip(self, year: int) -> list[Reading]:
        """A year's IIP growth for the general index (a few pages)."""
        found: dict[date, Reading] = {}
        page, pages = 1, 1
        while page <= min(pages, MOSPI_MAX_PAGES):
            rows, pages = await self._mospi_page("iip/getIIPMonthly", {"year": year}, page)
            for reading in iip_readings(rows):
                found.setdefault(reading.period, reading)
            if not rows:
                break
            page += 1
        return sorted(found.values(), key=lambda r: r.period)

    async def policy_meetings(self) -> list[PolicyMeeting]:
        response = await self._client.get(RBI_STATEMENTS_PAGE)
        if response.status_code != 200:
            raise MacroSourceError(f"RBI answered {response.status_code} for its policy statements")
        if problem := not_rbi_page(RBI_STATEMENTS_PAGE, str(response.url), response.text):
            raise MacroSourceError(problem)
        meetings = policy_meetings(response.text)
        if not meetings:  # the newest ten papers have the last meeting's resolution among them
            raise MacroSourceError("RBI's policy statements list no decision that can be read")
        return meetings


@dataclass(frozen=True, slots=True)
class MacroRefreshResult:
    readings: int
    meetings: int
    failed: dict[str, str]


async def refresh_macro(
    db: AsyncSession, *, sources: MacroSources, today: date | None = None
) -> MacroRefreshResult:
    """Stores this year's and last year's CPI and IIP readings MOSPI has (a revised figure
    replaces the stored one) and RBI's past MPC decisions, and records the run in
    `market_data_provenance` (pipeline 'macro_data'). Last year's CPI, the costly one, is fetched
    only until all twelve months are held. One source failing does not stop the others."""
    started = datetime.now(UTC)
    year = (today or started.date()).year
    failed: dict[str, str] = {}
    readings: list[Reading] = []
    held_last_year = (
        await db.execute(
            select(MacroIndicator.period).where(
                MacroIndicator.indicator == "cpi_inflation",
                MacroIndicator.period >= date(year - 1, 1, 1),
                MacroIndicator.period < date(year, 1, 1),
            )
        )
    ).all()
    cpi_years = [year] if len(held_last_year) == 12 else [year - 1, year]
    for name, fetch, years in (
        ("cpi", sources.cpi, cpi_years),
        ("iip", sources.iip, [year - 1, year]),
    ):
        try:
            for one in years:
                readings += await fetch(one)
        except (MacroSourceError, httpx.HTTPError) as exc:
            failed[name] = str(exc)[:300] or type(exc).__name__
    for reading in readings:
        held = (
            await db.execute(
                select(MacroIndicator).where(
                    MacroIndicator.indicator == reading.indicator,
                    MacroIndicator.period == reading.period,
                )
            )
        ).scalar_one_or_none()
        if held is None:
            db.add(
                MacroIndicator(
                    indicator=reading.indicator,
                    period=reading.period,
                    value=reading.value,
                    index_value=reading.index_value,
                    base_year=reading.base_year,
                    source="mospi",
                )
            )
        elif (held.value, held.index_value) != (reading.value, reading.index_value):
            held.value, held.index_value = reading.value, reading.index_value
            held.fetched_at = datetime.now(UTC)
    meetings: list[PolicyMeeting] = []
    try:
        meetings = await sources.policy_meetings()
    except (MacroSourceError, httpx.HTTPError) as exc:
        failed["rbi"] = str(exc)[:300] or type(exc).__name__
    left_out = await exclusions(db)
    for meeting in meetings:
        held_event = (
            await db.execute(
                select(MacroEvent).where(
                    MacroEvent.day == meeting.day, MacroEvent.kind == "rbi_policy"
                )
            )
        ).scalars().first()  # fmt: skip
        if held_event is not None:
            # A meeting known from the schedule gets its resolution, once RBI has published it, and
            # one whose page RBI moved gets the new address.
            if held_event.source == "rbi":
                held_event.title, held_event.source_url = meeting.title, meeting.url
        elif (meeting.day, "rbi_policy") not in left_out:
            db.add(
                MacroEvent(
                    day=meeting.day,
                    kind="rbi_policy",
                    title=meeting.title,
                    source="rbi",
                    source_url=meeting.url,
                )
            )
    status = "success" if not failed else ("failed" if len(failed) == 3 else "partial")
    db.add(
        MarketDataProvenance(
            pipeline="macro_data",
            source="mospi+rbi",
            status=status,
            symbols_processed=3 - len(failed),
            rows_ingested=len(readings) + len(meetings),
            error_message=("; ".join(f"{s}: {e}" for s, e in failed.items()))[:1024] or None,
            details={"failed": sorted(failed)} if failed else None,
            started_at=started,
        )
    )
    await db.commit()
    return MacroRefreshResult(readings=len(readings), meetings=len(meetings), failed=failed)


@dataclass(frozen=True, slots=True)
class IndicatorSummary:
    indicator: str
    period: date
    value: Decimal
    base_year: str
    stale: bool


async def indicator_summary(db: AsyncSession, today: date) -> list[IndicatorSummary]:
    """The newest reading of each indicator, and whether it is old."""
    out: list[IndicatorSummary] = []
    for indicator in ("cpi_inflation", "iip_growth"):
        row = (
            await db.execute(
                select(MacroIndicator)
                .where(MacroIndicator.indicator == indicator)
                .order_by(MacroIndicator.period.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is not None:
            out.append(
                IndicatorSummary(
                    indicator=indicator,
                    period=row.period,
                    value=row.value,
                    base_year=row.base_year,
                    stale=today - row.period > STALE_AFTER,
                )
            )
    return out


async def calendar(db: AsyncSession, *, start: date, end: date) -> list[MacroEvent]:
    return list(
        (
            await db.execute(
                select(MacroEvent)
                .where(MacroEvent.day >= start, MacroEvent.day <= end)
                .order_by(MacroEvent.day, MacroEvent.kind)
            )
        )
        .scalars()
        .all()
    )


class MacroEventError(ValueError):
    """An entry Settings cannot take."""


async def exclusions(db: AsyncSession) -> dict[tuple[date, str], CalendarExclusion]:
    """The dates a person took out of the calendar, by day and kind."""
    rows = await db.execute(
        select(CalendarExclusion)
        .where(CalendarExclusion.calendar == CALENDAR)
        .order_by(CalendarExclusion.day)
    )
    return {(row.day, row.kind): row for row in rows.scalars()}


async def _checked(
    db: AsyncSession, day: date, kind: str, title: str, *, but: MacroEvent | None = None
) -> str:
    """The title as kept, once the calendar can take the entry."""
    title = re.sub(r"\s+", " ", title).strip()
    if kind not in MACRO_EVENT_KINDS:
        raise MacroEventError(f"kind must be one of {', '.join(MACRO_EVENT_KINDS)}")
    if not 3 <= len(title) <= 160:
        raise MacroEventError("the title must be 3 to 160 characters")
    clash = (
        await db.execute(
            select(MacroEvent.id).where(
                MacroEvent.day == day, MacroEvent.kind == kind, MacroEvent.title == title
            )
        )
    ).scalar_one_or_none()
    if clash is not None and (but is None or clash != but.id):
        raise MacroEventError("that entry is already in the calendar")
    return title


async def add_event(
    db: AsyncSession, *, day: date, kind: str, title: str, added_by: str
) -> MacroEvent:
    """Adds a date, or puts back one a person had removed (then it is the source's again)."""
    title = await _checked(db, day, kind, title)
    event = MacroEvent(day=day, kind=kind, title=title, source="settings", added_by=added_by)
    left_out = (await exclusions(db)).get((day, kind))
    if left_out is not None:
        if left_out.name == title:
            event.source, event.source_url = left_out.source, left_out.source_url
            event.added_by = None
        await db.delete(left_out)
    db.add(event)
    await db.flush()
    return event


async def _leave_out(db: AsyncSession, event: MacroEvent, removed_by: str) -> None:
    """Writes down that a date read from RBI or MOSPI is not wanted, so no fetch brings it back."""
    if event.source != "settings" and (event.day, event.kind) not in await exclusions(db):
        db.add(
            CalendarExclusion(
                calendar=CALENDAR,
                day=event.day,
                kind=event.kind,
                name=event.title,
                source=event.source,
                source_url=event.source_url,
                removed_by=removed_by[:64],
            )
        )


async def change_event(
    db: AsyncSession, event_id: Any, *, day: date, kind: str, title: str, changed_by: str
) -> MacroEvent | None:
    """Changes a date; it is the person's from then on. None when there is no such date."""
    event = await db.get(MacroEvent, event_id)
    if event is None:
        return None
    title = await _checked(db, day, kind, title, but=event)
    if (day, kind) != (event.day, event.kind):
        await _leave_out(db, event, changed_by)
    event.day, event.kind, event.title = day, kind, title
    event.source, event.added_by = "settings", changed_by[:64]
    await db.flush()
    return event


async def remove_event(db: AsyncSession, event_id: Any, *, removed_by: str) -> MacroEvent | None:
    """Removes a date. Returns what was removed, or None."""
    event = await db.get(MacroEvent, event_id)
    if event is None:
        return None
    await _leave_out(db, event, removed_by)
    await db.delete(event)
    await db.flush()
    return event
