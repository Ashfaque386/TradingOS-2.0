"""The trading holidays kept in the database: NSE's, read every morning, and a person's own.

The calendar itself is `src.data.nse_calendar`; this module keeps the `nse_holidays` rows and
loads them into its overlay at startup and after every change, so every reader of the calendar
(the backtest gate, the trading desk's clock, the schedulers, the order checks) sees a new date at
once.

What a person may do in Settings > NSE calendar: add a date, change one's name or day, remove any
movable date, and put a removed one back. The six fixed-date holidays (Republic Day ...) are always
in the calendar. A removed date that NSE's list or the calendar file has is written down as left
out (`calendar_exclusions`), so the next fetch does not bring it back; a date a person changed
becomes theirs, and no fetch touches it again.
"""

from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.data.nse_calendar import (
    fixed_holiday_name,
    load_file_holiday_entries,
    set_settings_holidays,
)
from src.models.calendar_exclusion import CalendarExclusion
from src.models.nse_holiday import NseHoliday

FIRST_YEAR = 2020
LAST_YEAR = 2040
NAME_MAX_LENGTH = 80
CALENDAR = "nse"  # in calendar_exclusions
SOURCE_NSE = "nse"
SOURCE_SETTINGS = "settings"
SOURCE_FILE = "file"
ADDED_BY_NSE = "NSE"


class HolidayRefused(Exception):
    """A change the calendar does not take; `status_code` is the HTTP answer, the message why."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


async def exclusions(db: AsyncSession) -> dict[date, CalendarExclusion]:
    """The dates a person took out of the calendar, by day."""
    rows = await db.execute(
        select(CalendarExclusion)
        .where(CalendarExclusion.calendar == CALENDAR)
        .order_by(CalendarExclusion.day)
    )
    return {row.day: row for row in rows.scalars()}


async def load_into_calendar(db: AsyncSession) -> int:
    """Replaces the calendar's overlay with the rows; returns how many there are."""
    rows = (await db.execute(select(NseHoliday))).scalars().all()
    set_settings_holidays(
        {row.day: row.name for row in rows},
        from_nse=[row.day for row in rows if row.source == SOURCE_NSE],
        left_out=await exclusions(db),
    )
    return len(rows)


async def load_at_startup(session_factory: async_sessionmaker[AsyncSession]) -> int:
    async with session_factory() as db:
        return await load_into_calendar(db)


def _clean_name(name: str) -> str:
    cleaned = " ".join(name.split())
    if not cleaned:
        raise HolidayRefused(422, "Give the holiday its name, as NSE's circular has it.")
    if len(cleaned) > NAME_MAX_LENGTH:
        raise HolidayRefused(422, f"A holiday's name is at most {NAME_MAX_LENGTH} characters.")
    return cleaned


def _spoken(day: date) -> str:
    return f"{day.day} {day:%b %Y}"


def _check_in_range(day: date) -> None:
    if not FIRST_YEAR <= day.year <= LAST_YEAR:
        raise HolidayRefused(
            422, f"The calendar covers {FIRST_YEAR} to {LAST_YEAR}; {_spoken(day)} is outside it."
        )


async def _check_free(db: AsyncSession, day: date) -> None:
    """Refuses a day that already is a holiday."""
    fixed = fixed_holiday_name(day)
    if fixed is not None:
        raise HolidayRefused(
            409, f"{_spoken(day)} is already a holiday: {fixed}, which the calendar always has."
        )
    row = await db.get(NseHoliday, day)
    if row is not None:
        raise HolidayRefused(409, f"{_spoken(day)} has already been added ({row.name}).")
    in_file = load_file_holiday_entries()
    if day in in_file and day not in await exclusions(db):
        raise HolidayRefused(
            409,
            f"{_spoken(day)} is already a holiday ({in_file[day] or 'no name'}) in the calendar "
            "file.",
        )


async def add_holiday(db: AsyncSession, day: date, name: str, *, added_by: str) -> str:
    """Adds a holiday, or puts back one a person had removed; returns its name. The caller commits,
    then `load_into_calendar`."""
    cleaned = _clean_name(name)
    _check_in_range(day)
    await _check_free(db, day)
    source, url, by = SOURCE_SETTINGS, None, added_by[:64]
    left_out = (await exclusions(db)).get(day)
    if left_out is not None:
        await db.delete(left_out)
        if cleaned == left_out.name:  # put back as it was, so the daily check looks after it again
            if left_out.source == SOURCE_FILE:
                await db.flush()
                return cleaned
            if left_out.source == SOURCE_NSE:
                source, url, by = SOURCE_NSE, left_out.source_url, ADDED_BY_NSE
    db.add(NseHoliday(day=day, name=cleaned, added_by=by, source=source, source_url=url))
    await db.flush()
    return cleaned


async def remove_holiday(
    db: AsyncSession, day: date, *, removed_by: str, listed_by_nse: bool = False
) -> str:
    """Removes a movable holiday; returns its name. One that the calendar file has, or NSE's list
    (`listed_by_nse`, as of the last fetch), is also written down as left out, so it stays removed.
    The caller commits, then `load_into_calendar`."""
    fixed = fixed_holiday_name(day)
    if fixed is not None:
        raise HolidayRefused(
            409, f"{_spoken(day)} is {fixed}, which the calendar always has: it cannot be removed."
        )
    row = await db.get(NseHoliday, day)
    in_file = load_file_holiday_entries()
    left_out = await exclusions(db)
    if row is None and (day not in in_file or day in left_out):
        raise HolidayRefused(404, f"{_spoken(day)} is not a holiday in the calendar.")
    name = row.name if row is not None else in_file[day] or "Holiday"
    source = SOURCE_NSE if listed_by_nse else SOURCE_FILE
    if row is not None:
        if row.source == SOURCE_NSE:
            source = SOURCE_NSE
        await db.delete(row)
    comes_back = day in in_file or source == SOURCE_NSE
    if comes_back and day not in left_out:
        db.add(
            CalendarExclusion(
                calendar=CALENDAR,
                day=day,
                kind="",
                name=name,
                source=source,
                source_url=row.source_url if row is not None else None,
                removed_by=removed_by[:64],
            )
        )
    await db.flush()
    return name


async def change_holiday(
    db: AsyncSession,
    day: date,
    *,
    new_day: date,
    name: str,
    changed_by: str,
    listed_by_nse: bool = False,
) -> str:
    """Changes a movable holiday's name, or moves it to another day. It is the person's from then
    on: the daily fetch leaves it alone. Returns the name as kept. The caller commits, then
    `load_into_calendar`."""
    cleaned = _clean_name(name)
    if new_day != day:
        _check_in_range(new_day)
        await _check_free(db, new_day)
        await remove_holiday(db, day, removed_by=changed_by, listed_by_nse=listed_by_nse)
        await add_holiday(db, new_day, cleaned, added_by=changed_by)
        return cleaned
    fixed = fixed_holiday_name(day)
    if fixed is not None:
        raise HolidayRefused(
            409, f"{_spoken(day)} is {fixed}, which the calendar always has: it cannot be changed."
        )
    row = await db.get(NseHoliday, day)
    if row is None:
        if day not in load_file_holiday_entries() or day in await exclusions(db):
            raise HolidayRefused(404, f"{_spoken(day)} is not a holiday in the calendar.")
        row = NseHoliday(day=day, name=cleaned, added_by=changed_by[:64], source=SOURCE_SETTINGS)
        db.add(row)
    row.name, row.added_by, row.source = cleaned, changed_by[:64], SOURCE_SETTINGS
    await db.flush()
    return cleaned
