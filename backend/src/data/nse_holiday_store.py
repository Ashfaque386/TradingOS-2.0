"""The holidays an administrator enters in Settings > NSE holidays: the database half.

The calendar itself is `src.data.nse_calendar`; this module keeps the `nse_holidays` rows and
loads them into its overlay at startup and after every change, so every reader of the calendar
(the backtest gate, the Paper Desk's clock, the schedulers, the order checks) sees a new date at
once. Dates the calendar already has, fixed-date or from the file, cannot be entered again, and
only dates entered here can be removed here.
"""

from datetime import date

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.data.nse_calendar import (
    fixed_holiday_name,
    load_file_holiday_entries,
    set_settings_holidays,
)
from src.models.nse_holiday import NseHoliday

FIRST_YEAR = 2020
LAST_YEAR = 2040
NAME_MAX_LENGTH = 80


class HolidayRefused(Exception):
    """A change the calendar does not take; `status_code` is the HTTP answer, the message why."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


async def load_into_calendar(db: AsyncSession) -> int:
    """Replaces the calendar's overlay with the rows; returns how many there are."""
    rows = (await db.execute(select(NseHoliday))).scalars().all()
    set_settings_holidays({row.day: row.name for row in rows})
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


async def add_holiday(db: AsyncSession, day: date, name: str, *, added_by: str) -> NseHoliday:
    """Adds a holiday. The caller commits, then `load_into_calendar`."""
    cleaned = _clean_name(name)
    if not FIRST_YEAR <= day.year <= LAST_YEAR:
        raise HolidayRefused(
            422,
            f"The calendar covers {FIRST_YEAR} to {LAST_YEAR}; {day.isoformat()} is outside it.",
        )
    fixed = fixed_holiday_name(day)
    if fixed is not None:
        raise HolidayRefused(
            409, f"{day.isoformat()} is already a holiday: {fixed}, which the calendar always has."
        )
    in_file = load_file_holiday_entries()
    if day in in_file:
        listed = in_file[day] or "a holiday"
        raise HolidayRefused(
            409, f"{day.isoformat()} is already a holiday ({listed}) in the calendar file."
        )
    if await db.get(NseHoliday, day) is not None:
        raise HolidayRefused(409, f"{day.isoformat()} has already been added.")
    row = NseHoliday(day=day, name=cleaned, added_by=added_by[:64])
    db.add(row)
    await db.flush()
    return row


async def remove_holiday(db: AsyncSession, day: date) -> str:
    """Removes a holiday entered in Settings; returns its name. The caller commits, then
    `load_into_calendar`."""
    row = await db.get(NseHoliday, day)
    if row is None:
        if fixed_holiday_name(day) is not None or day in load_file_holiday_entries():
            raise HolidayRefused(
                409,
                f"{day.isoformat()} is not one added in Settings: the calendar has it built in or "
                "from its file, so it cannot be removed here.",
            )
        raise HolidayRefused(404, f"No holiday was added for {day.isoformat()}.")
    name = row.name
    await db.execute(delete(NseHoliday).where(NseHoliday.day == day))
    return name
