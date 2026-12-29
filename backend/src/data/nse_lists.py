"""Two lists NSE publishes that the day-trading risk budget reads (src.engine.daytrade.risk_budget).

- The F&O ban list (`fo_secban.csv`): the securities whose open interest crossed 95% of the
  market-wide limit. No new derivative position may be opened in them on that trade date; closing
  ones and cash-market trades are allowed.
- The results calendar (NSE's event calendar): the companies whose board meets on a day to approve
  financial results. NSE companies often publish during market hours, so the orchestrator takes no
  new intraday entry in one on its results day.

Both are downloaded before the open (src.orchestration.market_data_scheduler) and kept by day in
`nse_daily_lists`. A download NSE refuses (it often refuses cloud addresses) is logged and leaves
the last list in place; the risk budget then reads an empty list for a day nobody downloaded, and
the Today screen's decision log says which lists were missing. A calendar that was read and has no
results meeting today is kept as an empty list for today, so it is not taken for a missing one.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.nse_daily_list import NseDailyList

logger = structlog.get_logger(__name__)

FO_BAN_URL = "https://nsearchives.nseindia.com/content/fo/fo_secban.csv"
EVENT_CALENDAR_HOME = "https://www.nseindia.com/companies-listing/corporate-filings-event-calendar"
EVENT_CALENDAR_URL = "https://www.nseindia.com/api/event-calendar"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
_SYMBOL = re.compile(r"^[A-Z0-9&\-]{1,20}$")
IST = ZoneInfo("Asia/Kolkata")


class NseListError(ValueError):
    """NSE's answer was not the list it should be; the message says how."""


@dataclass(frozen=True, slots=True)
class DayList:
    kind: str
    day: date
    symbols: tuple[str, ...]
    source: str


def parse_fo_ban(text: str) -> DayList:
    """`Securities in Ban For Trade Date 15-DEC-2026:` then one `n,SYMBOL` row each (or `NIL`)."""
    lines = [ln.strip() for ln in text.replace("\r", "").split("\n") if ln.strip()]
    if not lines:
        raise NseListError("the F&O ban file is empty")
    head = re.search(r"Trade Date\s+(\d{1,2}-[A-Za-z]{3}-\d{4})", lines[0])
    if not head:
        raise NseListError(
            f"the F&O ban file does not start with its trade date: {lines[0][:80]!r}"
        )
    day = datetime.strptime(head.group(1).title(), "%d-%b-%Y").date()
    symbols: list[str] = []
    for line in lines[1:]:
        cells = [c.strip().upper() for c in line.split(",")]
        name = cells[-1]
        if name in ("NIL", ""):
            continue
        if not _SYMBOL.match(name):
            raise NseListError(f"the F&O ban file has a row that is not a symbol: {line[:80]!r}")
        symbols.append(name)
    return DayList("fno_ban", day, tuple(sorted(set(symbols))), FO_BAN_URL)


def parse_results_calendar(rows: Iterable[dict[str, Any]]) -> list[DayList]:
    """NSE's event calendar rows -> one `results` list a day: the meetings whose purpose names
    financial results."""
    by_day: dict[date, set[str]] = {}
    for row in rows:
        purpose = f"{row.get('purpose') or ''} {row.get('bm_desc') or ''}".lower()
        if "financial result" not in purpose:
            continue
        symbol = str(row.get("symbol") or "").strip().upper()
        raw_day = str(row.get("date") or "").strip()
        if not symbol or not raw_day:
            continue
        try:
            day = datetime.strptime(raw_day.title(), "%d-%b-%Y").date()
        except ValueError:
            continue
        by_day.setdefault(day, set()).add(symbol)
    return [
        DayList("results", day, tuple(sorted(symbols)), EVENT_CALENDAR_URL)
        for day, symbols in sorted(by_day.items())
    ]


async def fetch_fo_ban(transport: httpx.AsyncBaseTransport | None = None) -> DayList:
    async with httpx.AsyncClient(
        transport=transport, timeout=30.0, headers={"User-Agent": USER_AGENT}
    ) as client:
        response = await client.get(FO_BAN_URL)
    if response.status_code != 200:
        raise NseListError(f"NSE answered {response.status_code} for the F&O ban list")
    return parse_fo_ban(response.text)


async def fetch_results_calendar(
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[DayList]:
    async with httpx.AsyncClient(
        transport=transport,
        timeout=30.0,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/html;q=0.9"},
    ) as client:
        await client.get(EVENT_CALENDAR_HOME)  # NSE's API wants the cookies this page sets
        response = await client.get(
            EVENT_CALENDAR_URL,
            params={"index": "equities"},
            headers={"Referer": EVENT_CALENDAR_HOME},
        )
    if response.status_code != 200:
        raise NseListError(f"NSE answered {response.status_code} for the event calendar")
    try:
        rows = response.json()
    except ValueError as exc:
        raise NseListError("NSE's event calendar was not JSON") from exc
    if isinstance(rows, dict):
        rows = rows.get("data") or []
    if not isinstance(rows, list):
        raise NseListError("NSE's event calendar was not a list of meetings")
    return parse_results_calendar(rows)


async def store(db: AsyncSession, lists: Iterable[DayList]) -> int:
    """Keeps each list, replacing an earlier download of the same kind and day. The caller
    commits."""
    n = 0
    for item in lists:
        stmt = pg_insert(NseDailyList).values(
            kind=item.kind, day=item.day, symbols=list(item.symbols), source=item.source
        )
        await db.execute(
            stmt.on_conflict_do_update(
                constraint="uq_nse_daily_lists_kind_day",
                set_={"symbols": stmt.excluded.symbols, "source": stmt.excluded.source,
                      "fetched_at": stmt.excluded.fetched_at},
            )
        )  # fmt: skip
        n += 1
    return n


async def _keep_a_quiet_day(db: AsyncSession, today: date) -> None:
    """An empty results list for `today`, unless an earlier download already kept one."""
    await db.execute(
        pg_insert(NseDailyList)
        .values(kind="results", day=today, symbols=[], source=EVENT_CALENDAR_URL)
        .on_conflict_do_nothing(constraint="uq_nse_daily_lists_kind_day")
    )


async def refresh(
    db: AsyncSession,
    transport: httpx.AsyncBaseTransport | None = None,
    *,
    today: date | None = None,
) -> dict[str, str]:
    """Downloads both lists and keeps them. One that fails is reported and does not stop the
    other."""
    today = today or datetime.now(IST).date()
    outcome: dict[str, str] = {}
    try:
        ban = await fetch_fo_ban(transport)
        await store(db, [ban])
        outcome["fno_ban"] = f"{len(ban.symbols)} in the ban on {ban.day}"
    except (NseListError, httpx.HTTPError) as exc:
        outcome["fno_ban"] = f"not downloaded: {exc}"
        logger.warning("nse_lists.fno_ban_failed", error=str(exc))
    try:
        results = await fetch_results_calendar(transport)
        await store(db, results)
        # with no results meeting on any day it is more likely NSE's answer that is empty
        if results and all(r.day != today for r in results):
            await _keep_a_quiet_day(db, today)
        outcome["results"] = (
            f"{sum(len(r.symbols) for r in results)} meetings on {len(results)} days"
        )
    except (NseListError, httpx.HTTPError) as exc:
        outcome["results"] = f"not downloaded: {exc}"
        logger.warning("nse_lists.results_failed", error=str(exc))
    await db.commit()
    return outcome


async def lists_for(db: AsyncSession, day: date) -> dict[str, frozenset[str] | None]:
    """The day's ban list and results list; None for one nobody downloaded for that day."""
    rows = (await db.execute(select(NseDailyList).where(NseDailyList.day == day))).scalars().all()
    found = {row.kind: frozenset(row.symbols) for row in rows}
    return {"fno_ban": found.get("fno_ban"), "results": found.get("results")}


NSE_LISTS_JOB_ID = "nse_lists_refresh"
NSE_LISTS_HOUR_IST, NSE_LISTS_MINUTE_IST = 8, 15


async def run_nse_lists_job(session_factory: Any) -> dict[str, str] | None:
    """Downloads both lists before the open; None while NSE downloads are off (`fo_universe_fetch`,
    the same switch the F&O universe uses; CI turns it off). Never raises."""
    from src.core.config import get_settings

    if get_settings().fo_universe_fetch != "on":
        return None
    try:
        async with session_factory() as db:
            outcome = await refresh(db)
        logger.info("nse_lists.refreshed", **outcome)
        return outcome
    except Exception:  # noqa: BLE001 - the last lists stay in place; the job runs again tomorrow
        logger.exception("nse_lists.refresh_failed")
        return None


# ---------------------------------------------------------------- corporate announcements

ANNOUNCEMENTS_HOME = "https://www.nseindia.com/companies-listing/corporate-filings-announcements"
ANNOUNCEMENTS_URL = "https://www.nseindia.com/api/corporate-announcements"


@dataclass(frozen=True, slots=True)
class Announcement:
    key: str  # NSE's own id for it, or its stamp and subject: what makes it "seen"
    symbol: str
    at: datetime | None  # IST, naive
    subject: str
    text: str
    link: str | None


def parse_announcements(rows: Iterable[dict[str, Any]]) -> list[Announcement]:
    """NSE's corporate-announcement rows -> announcements, oldest first. A row with no symbol is
    left out."""
    out: list[Announcement] = []
    for row in rows:
        symbol = str(row.get("symbol") or "").strip().upper()
        if not symbol:
            continue
        stamp = str(row.get("sort_date") or row.get("an_dt") or "").strip()
        at: datetime | None = None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%d-%b-%Y %H:%M:%S"):
            try:
                at = datetime.strptime(stamp.title() if "-" in stamp[:6] else stamp, fmt)
                break
            except ValueError:
                continue
        subject = " ".join(str(row.get("desc") or "").split())[:200]
        text = " ".join(str(row.get("attchmntText") or "").split())[:400]
        key = str(row.get("seq_id") or f"{symbol}|{stamp}|{subject}")
        link = row.get("attchmntFile") or None
        out.append(Announcement(key, symbol, at, subject, text, str(link) if link else None))
    out.sort(key=lambda a: a.at or datetime.min)
    return out


async def fetch_announcements(
    day: date, transport: httpx.AsyncBaseTransport | None = None
) -> list[Announcement]:
    stamp = f"{day:%d-%m-%Y}"
    async with httpx.AsyncClient(
        transport=transport,
        timeout=30.0,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/html;q=0.9"},
    ) as client:
        await client.get(ANNOUNCEMENTS_HOME)  # NSE's API wants the cookies this page sets
        response = await client.get(
            ANNOUNCEMENTS_URL,
            params={"index": "equities", "from_date": stamp, "to_date": stamp},
            headers={"Referer": ANNOUNCEMENTS_HOME},
        )
    if response.status_code != 200:
        raise NseListError(f"NSE answered {response.status_code} for the announcements")
    try:
        rows = response.json()
    except ValueError as exc:
        raise NseListError("NSE's announcements were not JSON") from exc
    if isinstance(rows, dict):
        rows = rows.get("data") or []
    if not isinstance(rows, list):
        raise NseListError("NSE's announcements were not a list")
    return parse_announcements(rows)
