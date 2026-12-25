"""NSE trading-holiday calendar (Build Spec §14): replaces the weekend-only
approximation that `src.engine.backtest.freshness.previous_trading_day` and
`src.engine.paper_trading.market_hours` both explicitly documented as a
"Phase 10 data-ingestion concern" -- this is that real lookup.

**Two tiers, on purpose, never fabricated**: NSE's annual holiday list is
a mix of **fixed-date** national holidays (Republic Day, Ambedkar Jayanti,
Maharashtra Day, Independence Day, Gandhi Jayanti, Christmas -- same
calendar date every year, generated programmatically below for a fixed
year range rather than hand-transcribed) and **movable, lunisolar-calendar** holidays (Holi, Ram
Navami, Eid, Ganesh Chaturthi, Dussehra, Diwali, Guru Nanak Jayanti, Good
Friday, ...) whose exact date shifts every year and is only known once NSE
publishes that year's dated circular. Hardcoding invented movable-holiday
dates for a year this build has no verified circular for would silently
fabricate regulatory data -- the same class of dishonesty this codebase
refuses everywhere else (see e.g. `src.engine.backtest.comparison`'s
null-correlation rule, or every other "honest stub" in this build).
Instead, movable holidays are loaded from a plain JSON file
(`settings.nse_holidays_path`, default `config/nse_holidays.json`) that an
operator maintains against NSE's real published circular; this repo ships
that file is seeded from NSE's published circulars. A missing or unlisted
year simply falls back to the fixed-date holidays alone -- an honest,
documented gap, not a crash -- and `calendar_file_covers_year` says which
years the file has anything for, so the gap can be shown instead of found
by trading on a closed day.

Each entry in the file is either a bare "YYYY-MM-DD" string or an object
{"date": "YYYY-MM-DD", "name": "Holi"}; the name is only for display.

**Holidays from NSE, and those entered in Settings.** The app reads NSE's list every morning
(`src.data.nse_holiday_fetch`), and an administrator can add, change or remove a date in
Settings > NSE calendar. Both are kept in the `nse_holidays` table (`src.data.nse_holiday_store`)
and held here as an overlay, loaded at startup and after every change, that every reader below sees
together with the file's dates. A movable date a person removed is left out, the file's included.
"""

import json
import os
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, time, timedelta
from functools import lru_cache
from pathlib import Path

from src.core.config import get_settings

_FIXED_HOLIDAYS: tuple[tuple[int, int, str], ...] = (
    (1, 26, "Republic Day"),
    (4, 14, "Dr. Baba Saheb Ambedkar Jayanti"),
    (5, 1, "Maharashtra Day"),
    (8, 15, "Independence Day"),
    (10, 2, "Mahatma Gandhi Jayanti"),
    (12, 25, "Christmas"),
)

# Generated, not hand-transcribed, for a fixed year span: far enough ahead that the calendar does
# not quietly stop knowing about them (it stopped at 2030 until now; the movable holidays are the
# part that needs a yearly update, and `calendar_file_covers_year` shows when that is overdue).
_FIXED_HOLIDAY_YEARS = range(2020, 2041)

# backend/src/data/nse_calendar.py -> backend/ and the repository root above it.
_BACKEND_DIR = Path(__file__).resolve().parents[2]
_REPO_ROOT = _BACKEND_DIR.parent

SOURCE_FIXED = "built in (fixed date)"
SOURCE_CALENDAR_FILE = "calendar file"
SOURCE_SETTINGS = "added in Settings"
SOURCE_NSE = "from NSE"

# The holidays in the `nse_holidays` table, {date: name}, which of them were read from NSE, and the
# movable dates a person removed. Replaced whole by `set_settings_holidays`
# (src.data.nse_holiday_store loads them from the database).
_settings_holidays: dict[date, str] = {}
_from_nse: frozenset[date] = frozenset()
_left_out: frozenset[date] = frozenset()


@dataclass(frozen=True, slots=True)
class SpecialSession:
    """A session outside the regular hours, from an NSE circular (Muhurat trading ...), in IST."""

    day: date
    opens: time
    closes: time
    name: str


# The special sessions entered in Settings > NSE calendar. Replaced whole by
# `set_special_sessions` (src.data.nse_special_session_store loads it from the database). Both
# clocks read them, the Screener's (src.data.session_clock) and, since gap P5, the trading layer's
# market hours; `is_nse_trading_day` does not (a special session does not make a holiday a
# trading day: only its own hours are open).
_special_sessions: tuple[SpecialSession, ...] = ()


@dataclass(frozen=True, slots=True)
class Holiday:
    day: date
    name: str | None
    source: str

    @property
    def on_weekend(self) -> bool:
        return self.day.weekday() >= 5


@lru_cache(maxsize=1)
def _fixed_holiday_names() -> dict[date, str]:
    return {
        date(year, month, day): name
        for year in _FIXED_HOLIDAY_YEARS
        for month, day, name in _FIXED_HOLIDAYS
    }


@lru_cache(maxsize=1)
def _fixed_holidays() -> frozenset[date]:
    return frozenset(_fixed_holiday_names())


def set_settings_holidays(
    entries: dict[date, str],
    *,
    from_nse: Iterable[date] = (),
    left_out: Iterable[date] = (),
) -> None:
    """Replaces the overlay: the dates in the table, which of them NSE's list gave, and the dates a
    person removed."""
    global _settings_holidays, _from_nse, _left_out
    _settings_holidays = dict(entries)
    _from_nse = frozenset(from_nse)
    _left_out = frozenset(left_out)


def settings_holidays() -> dict[date, str]:
    """The holidays in the table, read from NSE or entered in Settings, {date: name}."""
    return dict(_settings_holidays)


def set_special_sessions(sessions: list[SpecialSession]) -> None:
    """Replaces the overlay of special sessions entered in Settings."""
    global _special_sessions
    _special_sessions = tuple(sorted(sessions, key=lambda s: (s.day, s.opens)))


def special_sessions(*, year: int | None = None, day: date | None = None) -> list[SpecialSession]:
    """The special sessions entered in Settings, by date and opening time; of one year or day."""
    return [
        session
        for session in _special_sessions
        if (year is None or session.day.year == year) and (day is None or session.day == day)
    ]


def fixed_holiday_name(day: date) -> str | None:
    """The name of the fixed-date holiday on `day` (Republic Day ...), or None."""
    return _fixed_holiday_names().get(day)


def load_extra_holiday_entries(path: str | Path | None = None) -> dict[date, str | None]:
    """The movable holidays as {date: name or None}: the file's less those a person removed, and
    those in the table (whose name wins for a date in both)."""
    entries: dict[date, str | None] = dict(load_file_holiday_entries(path))
    for day in _left_out:
        entries.pop(day, None)
    entries.update(_settings_holidays)
    return entries


def resolve_calendar_file(path: str | Path) -> Path | None:
    """Where the movable-holiday file is, or None if it is nowhere.

    A relative path is tried from the working directory first (the documented convention), then
    from backend/ and from the repository root. Without that, a process started somewhere else (a
    seed script run from backend/ with the default `config/nse_holidays.json`, the backend run from
    the repository root with `../config/...`) found no file, quietly treated every movable holiday
    as a trading day, and disagreed with the backend about which days the market was open.
    """
    target = Path(path)
    if target.is_absolute():
        return target if target.exists() else None
    for base in (Path(os.getcwd()), _BACKEND_DIR, _REPO_ROOT):
        candidate = base / target
        if candidate.exists():
            return candidate
    return None


def load_file_holiday_entries(path: str | Path | None = None) -> dict[date, str | None]:
    """Reads the movable-holiday JSON reference file as {date: name or None}. Returns an empty
    mapping (not an error) if the file is absent -- same "protocol swap, missing is fine" posture
    as every other optional data source in this codebase."""
    target = resolve_calendar_file(path if path is not None else get_settings().nse_holidays_path)
    if target is None:
        return {}
    payload = json.loads(target.read_text(encoding="utf-8"))
    entries: dict[date, str | None] = {}
    for item in payload.get("holidays", []):
        if isinstance(item, str):
            entries[date.fromisoformat(item)] = None
        else:
            entries[date.fromisoformat(item["date"])] = item.get("name")
    return entries


def load_extra_holidays(path: str | Path | None = None) -> frozenset[date]:
    """The dates in the movable-holiday file (see `load_extra_holiday_entries`)."""
    return frozenset(load_extra_holiday_entries(path))


def calendar_file_covers_year(year: int, *, path: str | Path | None = None) -> bool:
    """Whether the movable holidays (the file's, NSE's or those added in Settings) have anything for
    `year`. False means every movable holiday of that year (Holi, Eid, Diwali ...) is currently
    treated as a trading day."""
    return any(day.year == year for day in load_extra_holiday_entries(path))


def holidays_for_year(year: int, *, path: str | Path | None = None) -> list[Holiday]:
    """Every holiday the calendar knows for `year`, weekends included (flagged), by date."""
    holidays: dict[date, Holiday] = {}
    for day, name in load_extra_holiday_entries(path).items():
        if day.year == year:
            source = SOURCE_CALENDAR_FILE
            if day in _settings_holidays:
                source = SOURCE_NSE if day in _from_nse else SOURCE_SETTINGS
            holidays[day] = Holiday(day, name, source)
    for day, name in _fixed_holiday_names().items():
        if day.year == year:
            holidays[day] = Holiday(day, name, SOURCE_FIXED)
    return sorted(holidays.values(), key=lambda holiday: holiday.day)


def is_nse_trading_day(day: date, *, extra_holidays: frozenset[date] | None = None) -> bool:
    if day.weekday() >= 5:  # 5=Saturday, 6=Sunday
        return False
    holidays = extra_holidays if extra_holidays is not None else load_extra_holidays()
    return day not in _fixed_holidays() and day not in holidays


def previous_nse_trading_day(as_of: date, *, extra_holidays: frozenset[date] | None = None) -> date:
    holidays = extra_holidays if extra_holidays is not None else load_extra_holidays()
    day = as_of - timedelta(days=1)
    while not is_nse_trading_day(day, extra_holidays=holidays):
        day -= timedelta(days=1)
    return day
