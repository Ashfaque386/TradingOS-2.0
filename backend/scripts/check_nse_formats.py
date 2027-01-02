"""Whether the live files the app reads still read the way it reads them (gap D4, weekly in CI).

The F&O universe comes from two published files, downloaded daily by the app: NSE's
fo_mktlots.csv (the listed underlyings and their lot sizes) and NSE Indices' Nifty Total Market
list (each stock's sector). The parsers refuse a file whose layout drifted and the app says so
in its own words, but only on the day the download runs. This downloads both, the same way the
app does (`NseUniverseSources`), and runs the same parsers, so a change of layout is seen the
week it happens rather than on a busy morning.

The calendars that keep themselves up to date are checked the same way: NSE's holiday list, RBI's
meeting schedule and MOSPI's release calendar.

- A file that no longer parses, or parses into too few rows to be the real list: exit 1 (the
  `nse-formats` job fails, which is how it is noticed).
- A file that could not be downloaded (NSE often refuses cloud addresses): a warning, exit 0.
  A refused download says nothing about the format, and is not the change this looks for.

Usage (from backend/): python scripts/check_nse_formats.py
"""

import asyncio
import os
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date

import httpx

# Run as `python scripts/check_nse_formats.py`, only scripts/ is on the path: add the backend root.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from src.data.calendar_sources import (  # noqa: E402
    MOSPI_CALENDAR_API,
    NSE_HOLIDAY_PAGE,
    RBI_POLICY_PAGE,
    CalendarSourceError,
    CalendarSources,
)
from src.data.fo_universe import (  # noqa: E402
    FO_MKTLOTS_URL,
    TOTAL_MARKET_URL,
    NseUniverseSources,
    UniverseFetchError,
    UniverseFormatError,
    parse_fo_mktlots,
    parse_sector_file,
)
from src.data.official_calendars import (  # noqa: E402
    CalendarFormatError,
    pdf_text,
    read_holiday_master,
    read_mospi_calendar,
    read_rbi_schedule,
)

# Far fewer rows than either list has ever had (about 200 F&O stocks, about 750 index members):
# a file that parses into fewer is a changed file, not the list.
MIN_STOCKS = 100
MIN_SECTORS = 300
# NSE shuts for 12 to 16 weekdays a year; CPI and IIP each come out every month, GDP each quarter.
MIN_HOLIDAYS = 8
MIN_RELEASES = 20
MIN_MEETINGS = 4  # RBI must hold at least four policy meetings a year; it holds six


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    url: str
    outcome: str  # "ok" | "changed" | "unreachable"
    detail: str


async def _one[T](
    name: str,
    url: str,
    fetch: Callable[[], Awaitable[T]],
    parse: Callable[[T], int],
    least: int,
) -> Check:
    try:
        got = await fetch()
    except (UniverseFetchError, CalendarSourceError) as exc:
        return Check(name, url, "unreachable", str(exc))
    try:
        rows = parse(got)
    except (UniverseFormatError, CalendarFormatError) as exc:
        return Check(name, url, "changed", str(exc))
    if rows < least:
        return Check(
            name,
            url,
            "changed",
            f"parsed into {rows} rows, fewer than the {least} the real list has",
        )
    return Check(name, url, "ok", f"{rows} rows read")


async def run(transport: httpx.AsyncBaseTransport | None = None) -> list[Check]:
    async with NseUniverseSources(transport=transport) as sources:
        return [
            await _one(
                "F&O underlyings (fo_mktlots.csv)",
                FO_MKTLOTS_URL,
                sources.lot_file,
                lambda t: sum(1 for u in parse_fo_mktlots(t) if u.kind == "stock"),
                MIN_STOCKS,
            ),
            await _one(
                "Sectors (Nifty Total Market)",
                TOTAL_MARKET_URL,
                sources.sector_file,
                lambda t: len(parse_sector_file(t)),
                MIN_SECTORS,
            ),
        ]


async def run_calendars(
    transport: httpx.AsyncBaseTransport | None = None, *, pause_seconds: float = 5.0
) -> list[Check]:
    async with CalendarSources(transport, pause_seconds=pause_seconds) as sources:
        return [
            await _one(
                "NSE's trading holidays",
                NSE_HOLIDAY_PAGE,
                sources.nse_holidays,
                lambda payload: len(read_holiday_master(payload).holidays),
                MIN_HOLIDAYS,
            ),
            await _one(
                "RBI's meeting schedule",
                RBI_POLICY_PAGE,
                sources.rbi_policy_page,
                lambda page: len(read_rbi_schedule(page)),
                MIN_MEETINGS,
            ),
            # From a day long past, so that the whole year's releases are counted.
            await _one(
                "MOSPI's release calendar",
                MOSPI_CALENDAR_API,
                sources.mospi_calendar,
                lambda got: len(read_mospi_calendar(pdf_text(got[0]), today=date(2000, 1, 1))),
                MIN_RELEASES,
            ),
        ]


async def run_all() -> list[Check]:
    return [*await run(), *await run_calendars()]


def report(checks: list[Check]) -> int:
    lines = []
    for c in checks:
        level = {"ok": "notice", "changed": "error", "unreachable": "warning"}[c.outcome]
        print(f"::{level}::{c.name}: {c.detail} ({c.url})")
        lines.append(f"- **{c.name}**: {c.outcome}, {c.detail}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as out:
            out.write("### Live file formats\n\n" + "\n".join(lines) + "\n")
    return 1 if any(c.outcome == "changed" for c in checks) else 0


def main() -> int:
    return report(asyncio.run(run_all()))


if __name__ == "__main__":
    raise SystemExit(main())
