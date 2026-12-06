"""The special sessions an administrator enters in Settings > NSE holidays: the database half.

Mirrors `src.data.nse_holiday_store`: rows in `nse_special_sessions`, loaded into the calendar's
overlay (`src.data.nse_calendar.set_special_sessions`) at startup and after every change. Only the
Screener's session clock (`src.data.session_clock`) reads the overlay.

A session is refused, in words, when it has no name, ends before it starts, falls outside the
years the calendar covers, overlaps the regular session of a trading day (the exchange is open
then anyway), or overlaps another special session on the same day.
"""

from datetime import date, time

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.data.nse_calendar import SpecialSession, is_nse_trading_day, set_special_sessions
from src.data.nse_holiday_store import FIRST_YEAR, LAST_YEAR, NAME_MAX_LENGTH, HolidayRefused
from src.engine.paper_trading.market_hours import MARKET_CLOSE_IST, MARKET_OPEN_IST
from src.models.nse_special_session import NseSpecialSession

# The same refusal as for a holiday: an HTTP status and the reason, in words.
SessionRefused = HolidayRefused


async def load_into_calendar(db: AsyncSession) -> int:
    """Replaces the calendar's overlay with the rows; returns how many there are."""
    rows = (await db.execute(select(NseSpecialSession))).scalars().all()
    set_special_sessions([SpecialSession(r.day, r.opens, r.closes, r.name) for r in rows])
    return len(rows)


async def load_at_startup(session_factory: async_sessionmaker[AsyncSession]) -> int:
    async with session_factory() as db:
        return await load_into_calendar(db)


def _hhmm(moment: time) -> str:
    return moment.strftime("%H:%M")


def _overlaps(opens: time, closes: time, other_opens: time, other_closes: time) -> bool:
    return opens < other_closes and other_opens < closes


async def add_session(
    db: AsyncSession, day: date, opens: time, closes: time, name: str, *, added_by: str
) -> NseSpecialSession:
    """Adds a special session. The caller commits, then `load_into_calendar`."""
    cleaned = " ".join(name.split())
    if not cleaned:
        raise SessionRefused(422, "Give the session its name, as NSE's circular has it.")
    if len(cleaned) > NAME_MAX_LENGTH:
        raise SessionRefused(422, f"A session's name is at most {NAME_MAX_LENGTH} characters.")
    if not FIRST_YEAR <= day.year <= LAST_YEAR:
        raise SessionRefused(
            422,
            f"The calendar covers {FIRST_YEAR} to {LAST_YEAR}; {day.isoformat()} is outside it.",
        )
    opens, closes = opens.replace(second=0, microsecond=0), closes.replace(second=0, microsecond=0)
    if closes <= opens:
        raise SessionRefused(
            422, f"A session must end after it starts ({_hhmm(opens)} to {_hhmm(closes)})."
        )
    if is_nse_trading_day(day) and _overlaps(opens, closes, MARKET_OPEN_IST, MARKET_CLOSE_IST):
        raise SessionRefused(
            409,
            f"{day.isoformat()} is a trading day and the exchange is open from "
            f"{_hhmm(MARKET_OPEN_IST)} to {_hhmm(MARKET_CLOSE_IST)} anyway; a special session "
            "on it must fall outside those hours.",
        )
    same_day = (
        (await db.execute(select(NseSpecialSession).where(NseSpecialSession.day == day)))
        .scalars()
        .all()
    )
    for other in same_day:
        if _overlaps(opens, closes, other.opens, other.closes):
            raise SessionRefused(
                409,
                f"{day.isoformat()} already has {other.name} from {_hhmm(other.opens)} to "
                f"{_hhmm(other.closes)}, which overlaps it.",
            )
    row = NseSpecialSession(
        day=day, opens=opens, closes=closes, name=cleaned, added_by=added_by[:64]
    )
    db.add(row)
    await db.flush()
    return row


async def remove_session(db: AsyncSession, day: date, opens: time) -> NseSpecialSession:
    """Removes a special session; returns what it was. The caller commits, then
    `load_into_calendar`."""
    opens = opens.replace(second=0, microsecond=0)
    row = await db.get(NseSpecialSession, (day, opens))
    if row is None:
        raise SessionRefused(
            404, f"No special session was added for {day.isoformat()} at {_hhmm(opens)}."
        )
    removed = NseSpecialSession(
        day=row.day, opens=row.opens, closes=row.closes, name=row.name, added_by=row.added_by
    )
    await db.execute(
        delete(NseSpecialSession).where(
            NseSpecialSession.day == day, NseSpecialSession.opens == opens
        )
    )
    return removed
