"""The dates NSE, RBI and MOSPI publish, read from their own pages.

Plain parsing: no model reads or guesses a date. Each reader takes what the source sent and gives
the dates in it, or raises `CalendarFormatError` saying what was wrong, in words a person can act
on. A list is taken whole or not at all: one date whose weekday does not match means the page has
changed or was misread, and then nothing in it can be trusted.

- **NSE, this year**: the JSON behind its holiday page (`/api/holiday-master?type=trading`), whose
  `CM` part is the cash market's list.
- **NSE, next year**: the circular "Trading holidays for the calendar year ...", a PDF, out in
  December.
- **RBI**: the meeting schedule on its Monetary Policy overview, a financial year at a time.
- **MOSPI**: the Advance Release Calendar, a PDF, for CPI, IIP and GDP.
"""

import html
import io
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MONTHS = (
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
)
# NSE lists 14 to 20 holidays a year, weekends included. Far outside that, the page was misread.
FEWEST_HOLIDAYS, MOST_HOLIDAYS = 8, 35


class CalendarFormatError(ValueError):
    """The source answered, but not with a list this app can trust; the message says why."""


@dataclass(frozen=True, slots=True)
class ListedHoliday:
    day: date
    name: str


@dataclass(frozen=True, slots=True)
class HolidayList:
    """A year's holidays as NSE lists them. `muhurat` is the day it says has a Muhurat session."""

    year: int
    holidays: tuple[ListedHoliday, ...]
    muhurat: date | None = None


def _month(word: str) -> int | None:
    """`Dec`, `December`, `Sept` -> 12, 12, 9; None for anything that names no month."""
    lowered = word.strip(". ").lower()
    if len(lowered) < 3:
        return None
    for number, name in enumerate(MONTHS, start=1):
        if name.startswith(lowered) or lowered == "sept" and name == "september":
            return number
    return None


def _day(year: int, month: int | None, day: int, what: str) -> date:
    if month is None:
        raise CalendarFormatError(f"{what} names no month")
    try:
        return date(year, month, day)
    except ValueError:
        raise CalendarFormatError(f"{what} is not a date") from None


def _clean(name: str) -> str:
    return re.sub(r"\s+", " ", name).strip(" *")


def _checked(rows: Iterable[tuple[date, str, str]], year: int, source: str) -> HolidayList:
    """The rows as a year's list, once every one of them holds up."""
    seen: dict[date, ListedHoliday] = {}
    for day, weekday, name in rows:
        actual = WEEKDAYS[day.weekday()]
        if weekday.strip().lower() != actual:
            raise CalendarFormatError(
                f"{source} gives {day:%d %b %Y} as a {weekday}; it is a {actual.capitalize()}"
            )
        if day.year != year:
            raise CalendarFormatError(f"{source} for {year} has a date in {day.year}")
        if not _clean(name):
            raise CalendarFormatError(f"{source} gives {day:%d %b %Y} no name")
        if day in seen:
            raise CalendarFormatError(f"{source} lists {day:%d %b %Y} twice")
        seen[day] = ListedHoliday(day, _clean(name)[:80])
    if not FEWEST_HOLIDAYS <= len(seen) <= MOST_HOLIDAYS:
        raise CalendarFormatError(
            f"{source} for {year} has {len(seen)} holidays, which cannot be right"
        )
    return HolidayList(year, tuple(seen[d] for d in sorted(seen)))


def read_holiday_master(payload: Any, *, segment: str = "CM") -> HolidayList:
    """The trading holidays in the JSON behind NSE's holiday page. The year is the list's own: NSE
    turns the page over to the next one around New Year, not on a known day."""
    source = "NSE's holiday page"
    rows = payload.get(segment) if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows:
        raise CalendarFormatError(f"{source} has no {segment} list")
    found: list[tuple[date, str, str]] = []
    for row in rows:
        try:
            day = datetime.strptime(str(row["tradingDate"]), "%d-%b-%Y").date()
            found.append((day, str(row["weekDay"]), str(row["description"])))
        except (KeyError, TypeError, ValueError):
            raise CalendarFormatError(f"{source} has a row that cannot be read") from None
    listed = _checked(found, found[0][0].year, source)
    starred = [day for day, _, name in found if name.strip().endswith("*")]
    muhurat = starred[0] if len(starred) == 1 else None  # the page stars the Muhurat day
    return HolidayList(listed.year, listed.holidays, muhurat)


_CIRCULAR_FILE = re.compile(r"^CMTR\d{3,8}\.pdf$")


def holiday_circular_file(payload: Any, *, year: int) -> str | None:
    """The file name of the cash market's holiday circular for `year` in NSE's list of circulars, or
    None while it is not out. Only the name is taken from the answer, never the address it gives:
    the file is then fetched from NSE's own archive."""
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise CalendarFormatError("NSE's list of circulars cannot be read")
    wanted = re.compile(rf"\btrading holidays?\b.*\b{year}\b", re.IGNORECASE)
    for row in rows:
        if isinstance(row, dict) and wanted.search(str(row.get("sub", ""))):
            name = str(row.get("circFilename", ""))
            if _CIRCULAR_FILE.match(name):
                return name
    return None


_CIRCULAR_ROW = re.compile(
    r"^\s*(?P<n>\d{1,2})\s+(?P<month>[A-Z][a-z]+)\s+(?P<day>\d{1,2})\s*,\s*(?P<year>\d{4})\s+"
    r"(?P<weekday>[A-Z][a-z]+day)\s+(?P<name>\S.*?)\s*$",
    re.MULTILINE,
)
_MUHURAT = re.compile(
    r"Muhurat Trading will be conducted on\s+\w+,\s*(?P<month>[A-Z][a-z]+)\s+(?P<day>\d{1,2})"
    r"\s*,\s*(?P<year>\d{4})"
)


def read_holiday_circular(text: str, *, year: int) -> HolidayList:
    """Next year's trading holidays from the text of NSE's circular: its table of weekday closures
    and its table of the ones that fall on a weekend, each numbered from 1 without a gap."""
    source = "NSE's holiday circular"
    rows = list(_CIRCULAR_ROW.finditer(text))
    numbers = [int(m["n"]) for m in rows]
    expected: list[int] = []
    for number in numbers:  # each table counts from 1; a missed line would leave a gap
        expected.append(1 if number == 1 else (expected[-1] + 1 if expected else 1))
    if numbers != expected:
        raise CalendarFormatError(f"{source} has a line that could not be read")
    listed = _checked(
        (
            (
                _day(int(m["year"]), _month(m["month"]), int(m["day"]), source),
                m["weekday"],
                m["name"],
            )
            for m in rows
        ),
        year,
        source,
    )
    muhurat = _MUHURAT.search(text)
    day = (
        _day(int(muhurat["year"]), _month(muhurat["month"]), int(muhurat["day"]), source)
        if muhurat
        else None
    )
    return HolidayList(listed.year, listed.holidays, day)


@dataclass(frozen=True, slots=True)
class ComingDate:
    """A date a figure or a decision is due. `title` says what, as the source has it."""

    day: date
    kind: str
    title: str


RBI_SCHEDULE = "Meeting Schedule of the Monetary Policy Committee"
# The table right under that heading. RBI's page carries the same schedule once more in the data for
# its own scripts, where no tag is written as a tag: that copy is never read.
_SCHEDULE_TABLE = re.compile(
    re.escape(RBI_SCHEDULE) + r"(?:(?!<h\d|<table).)*<table(?P<rows>.*?)</table>",
    re.DOTALL | re.IGNORECASE,
)


def words_of(markup: str) -> str:
    """What a piece of a page says, without its tags."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", markup))).strip()


def not_rbi_page(asked: str, answered: str, page: str) -> str | None:
    """What RBI sent instead of the Monetary Policy page at `asked`, in words; None when it is that
    page. `answered` is the address the answer came from. When RBI's website was replaced on
    1 January 2027, the old page's address sent a request on to the home page, or answered "Request
    Rejected"; both came as an ordinary answer (200), and read as a page with nothing new on it."""
    if urlsplit(answered).path.rstrip("/") != urlsplit(asked).path:
        return "RBI's Monetary Policy page is no longer at its address"
    if "Monetary Policy" not in page:
        return "RBI turned the request away"
    return None


def _meeting(text: str) -> list[date]:
    """The days of one meeting: `April 6, 7 and 8, 2026`, `September 29, 30 and October 1, 2025`."""
    source = "RBI's meeting schedule"
    unreadable = CalendarFormatError(f"{source} has a meeting that cannot be read")
    *words, year = re.findall(r"[A-Za-z]+|\d+", text)
    if not re.fullmatch(r"20\d\d", year):
        raise unreadable
    days: list[date] = []
    month: int | None = None
    for word in words:
        if word.isdigit():
            days.append(_day(int(year), month, int(word), source))
        elif word.lower() not in ("and", "to"):
            month = _month(word)
            if month is None:
                raise unreadable
    if not days or days != sorted(set(days)) or (days[-1] - days[0]).days > 6:
        raise unreadable
    return days


def read_rbi_schedule(page: str) -> list[ComingDate]:
    """The policy decision days in RBI's meeting schedule: the last day of each meeting. The page
    has one financial year's (April to February), the coming one's from March."""
    found: dict[date, ComingDate] = {}
    for table in _SCHEDULE_TABLE.finditer(page):
        for row in re.split(r"<tr\b", table["rows"], flags=re.IGNORECASE)[1:]:
            text = words_of("<tr" + row)
            if not re.search(r"\d", text):  # a heading
                continue
            days = _meeting(text)
            day = days[-1]
            if day.weekday() >= 5:
                raise CalendarFormatError(
                    f"RBI's meeting schedule ends a meeting on {day:%A %d %b %Y}, a weekend"
                )
            first = f"{MONTHS[days[0].month - 1].capitalize()} {days[0].day}"
            found[day] = ComingDate(
                day, "rbi_policy", f"RBI policy decision (meeting from {first})"
            )
    if not found:
        raise CalendarFormatError("RBI's meeting schedule has no meeting that can be read")
    return [found[d] for d in sorted(found)]


_RELEASE_BLOCK = re.compile(
    r"^\s*\d{1,2}\s+(?P<month>[A-Z][a-z]{2,8})\s+(?P<year>20\d{2})\s*$", re.MULTILINE
)
_RELEASE_ROW = re.compile(
    r"^[ \t]*(?P<day>\d{1,2})(?:st|nd|rd|th)[ \t]*\n?[ \t]*(?P<month>[A-Z][a-z]{2,8})\b"
    r"(?P<what>.*?)"
    r"(?=^[ \t]*\d{1,2}(?:st|nd|rd|th)[ \t]*\n?[ \t]*[A-Z][a-z]{2,8}\b|\Z)",
    re.MULTILINE | re.DOTALL,
)
_PAGE_HEAD = re.compile(
    r"Advance Release Calendar \d{4}-\d{2}/ Page \d+ of \d+"
    r"|S\.\s*\n?no\s*\n?Mont\s*\n?h\s*\n?Date of\s*\n?release\*\s*\n?"
    r"Data Release / Publication Press Release Link"
)
_FIGURES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("cpi", re.compile(r"Consumer Price Index", re.IGNORECASE), "CPI inflation"),
    (
        "iip",
        re.compile(r"Index of Industrial\s+Production", re.IGNORECASE),
        "IIP, industrial production",
    ),
    (
        "gdp",
        re.compile(r"Estimates? of\s+(?:Gross Domestic Product|GDP)", re.IGNORECASE),
        "GDP estimates",
    ),
)


def read_mospi_calendar(
    text: str, *, today: date, is_working_day: Callable[[date], bool] = lambda d: d.weekday() < 5
) -> list[ComingDate]:
    """The coming CPI, IIP and GDP releases in MOSPI's Advance Release Calendar. A release planned
    for a holiday moves to the next working day, as the calendar's own footnote says."""
    title = re.search(r"ADVANCE RELEASE CALENDAR\s*\((?P<first>20\d{2})-(?P<last>\d{2})\)", text)
    if title is None:
        raise CalendarFormatError("MOSPI's release calendar has no year on it")
    first_year = int(title["first"])
    if int(title["last"]) != (first_year + 1) % 100:
        raise CalendarFormatError("MOSPI's release calendar names a year that cannot be right")
    body = _PAGE_HEAD.sub("\n", text[title.end() :]).split("*In case of holidays")[0]
    found: dict[tuple[date, str], ComingDate] = {}
    for row in _RELEASE_ROW.finditer(body):
        month = _month(row["month"])
        if month is None:
            continue
        year = first_year if month >= 4 else first_year + 1  # April to March
        planned = _day(year, month, int(row["day"]), "MOSPI's release calendar")
        for kind, figure, name in _FIGURES:
            if not figure.search(row["what"]):
                continue
            day = planned
            while not is_working_day(day):
                day += timedelta(days=1)
            if day >= today:
                found[(day, kind)] = ComingDate(day, kind, name)
    return [found[k] for k in sorted(found)]


def pdf_text(content: bytes, *, most_pages: int = 40) -> str:
    """The text of a PDF, page by page. Raises `CalendarFormatError` for one that cannot be read."""
    from pypdf import PdfReader  # only these two calendars need it
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(content))
        if len(reader.pages) > most_pages:
            raise CalendarFormatError(
                f"the PDF has {len(reader.pages)} pages, which is not a calendar"
            )
        return "\n".join(page.extract_text() for page in reader.pages)
    except (PyPdfError, ValueError, KeyError, TypeError) as exc:
        if isinstance(exc, CalendarFormatError):
            raise
        raise CalendarFormatError(f"the PDF cannot be read ({type(exc).__name__})") from None
