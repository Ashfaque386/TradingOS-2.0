"""The NSE trading calendar: what it has, where each date came from, and changing it.

The app reads NSE's own list every morning (src/orchestration/calendar_jobs.py). Everyone can see
the calendar; a System Administrator can check NSE now, add a date, change or remove a movable one
and put a removed one back, and enter the special sessions NSE announces outside its regular hours
(src/data/nse_special_session_store.py), which only the Screener's session clock and the desk's
market hours read. Each change is written to the audit log.
"""

from collections.abc import AsyncIterator
from datetime import date, datetime, time

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.api.schemas import (
    AddNseHolidayRequest,
    AddNseSpecialSessionRequest,
    CalendarChangeResponse,
    CalendarCheckResponse,
    HolidayEntryResponse,
    HolidaysResponse,
    LeftOutHolidayResponse,
    NseCalendarStateResponse,
    NseHolidayChangeResponse,
    NseSpecialSessionChangeResponse,
    SpecialSessionEntryResponse,
)
from src.audit.service import write_audit_entry
from src.core.config import get_settings
from src.core.db import get_db, get_session_factory
from src.core.rbac import Role, register_policy, require_role
from src.data.calendar_sources import CalendarSources
from src.data.nse_calendar import (
    SOURCE_CALENDAR_FILE,
    SOURCE_FIXED,
    SOURCE_NSE,
    calendar_file_covers_year,
    holidays_for_year,
    is_nse_trading_day,
    special_sessions,
)
from src.data.nse_holiday_fetch import HolidaySources, last_run, listed_by_nse, lists_of
from src.data.nse_holiday_store import (
    HolidayRefused,
    add_holiday,
    change_holiday,
    exclusions,
    load_into_calendar,
    remove_holiday,
)
from src.data.nse_special_session_store import add_session, remove_session
from src.data.nse_special_session_store import load_into_calendar as load_sessions_into_calendar
from src.engine.paper_trading.market_hours import IST
from src.models.nse_special_session import NseSpecialSession
from src.models.user import User
from src.orchestration.calendar_jobs import check_nse_calendar, holidays_in_words
from src.orchestration.holiday_reminder import sync_holiday_reminders

router = APIRouter(tags=["nse-calendar"])

_ADMIN = [Role.SYSTEM_ADMINISTRATOR]
register_policy("GET", "/api/v1/market-data/holidays", roles=list(Role))
register_policy("POST", "/api/v1/settings/nse-holidays", roles=_ADMIN)
register_policy("POST", "/api/v1/settings/nse-holidays/check", roles=_ADMIN)
register_policy("PUT", "/api/v1/settings/nse-holidays/{day}", roles=_ADMIN)
register_policy("DELETE", "/api/v1/settings/nse-holidays/{day}", roles=_ADMIN)
register_policy("POST", "/api/v1/settings/nse-special-sessions", roles=_ADMIN)
register_policy("DELETE", "/api/v1/settings/nse-special-sessions/{day}/{opens}", roles=_ADMIN)

_ORIGINS = {SOURCE_FIXED: "built_in", SOURCE_CALENDAR_FILE: "file", SOURCE_NSE: "nse"}


async def get_holiday_sources() -> AsyncIterator[HolidaySources]:
    """NSE's site, asked quickly because somebody is waiting; tests put saved answers here."""
    async with CalendarSources(timeout_seconds=20.0, tries=2, pause_seconds=2.0) as sources:
        yield sources


async def _state(db: AsyncSession, year: int) -> tuple[NseCalendarStateResponse, dict[str, str]]:
    """How the daily check is doing, and NSE's own list for `year` ({} when it was never read)."""
    newest = await last_run(db)
    good = await last_run(db, succeeded=True)
    held = lists_of(good).get(year)
    changed = (good.details or {}).get("last_change") if good is not None else None
    return NseCalendarStateResponse(
        enabled=get_settings().nse_calendar_fetch == "on",
        checked_at=newest.completed_at.isoformat() if newest is not None else None,
        read_at=good.completed_at.isoformat() if good is not None else None,
        problem=newest.error_message if newest is not None else None,
        list_url=held["url"] if held is not None else None,
        muhurat=held["muhurat"] if held is not None else None,
        changed_at=changed["at"] if changed else None,
        changes=[CalendarChangeResponse(**c) for c in changed["changes"]] if changed else [],
    ), (held["days"] if held is not None else {})


@router.get("/market-data/holidays")
async def holidays_endpoint(
    year: int | None = Query(default=None, ge=2000, le=2100),
    _current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> HolidaysResponse:
    """The trading holidays the calendar knows for a year (default: this IST year), where each came
    from, and whether it has any movable holiday for that year at all."""
    target_year = year if year is not None else datetime.now(IST).year
    covered = calendar_file_covers_year(target_year)
    state, listed = await _state(db, target_year)

    def on_list(day: date) -> bool | None:
        return day.isoformat() in listed if listed else None

    return HolidaysResponse(
        year=target_year,
        holidays=[
            HolidayEntryResponse(
                date=holiday.day.isoformat(),
                weekday=holiday.day.strftime("%A"),
                name=holiday.name,
                source=holiday.source,
                origin=_ORIGINS.get(holiday.source, "settings"),
                on_nse_list=on_list(holiday.day),
                on_weekend=holiday.on_weekend,
            )
            for holiday in holidays_for_year(target_year)
        ],
        special_sessions=[
            SpecialSessionEntryResponse(
                date=session.day.isoformat(),
                weekday=session.day.strftime("%A"),
                opens=session.opens.strftime("%H:%M"),
                closes=session.closes.strftime("%H:%M"),
                name=session.name,
                on_closed_day=not is_nse_trading_day(session.day),
            )
            for session in special_sessions(year=target_year)
        ],
        left_out=[
            LeftOutHolidayResponse(
                date=day.isoformat(),
                weekday=day.strftime("%A"),
                name=row.name,
                removed_by=row.removed_by,
                on_nse_list=on_list(day),
            )
            for day, row in (await exclusions(db)).items()
            if day.year == target_year
        ],
        nse=state,
        calendar_file_covers_year=covered,
        warning=None
        if covered
        else (
            f"No movable holidays are in the calendar for {target_year}: Holi, Eid, Diwali and the "
            "others are being treated as trading days. Check NSE's list, or add them, in "
            "Settings > NSE calendar."
        ),
    )


async def _applied(db: AsyncSession) -> None:
    """Commits, and lets every reader of the calendar see the change at once."""
    await db.commit()
    await load_into_calendar(db)
    await sync_holiday_reminders(db)  # a year that is now covered stops being reminded of


@router.post("/settings/nse-holidays/check")
async def check_nse_holidays(
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
    sources: HolidaySources = Depends(get_holiday_sources),
) -> CalendarCheckResponse:
    """Reads NSE's list now instead of waiting for the morning."""
    outcome = await check_nse_calendar(db, sources, session_factory=session_factory)
    changes = [c.as_details() for c in outcome.changes]
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="nse_holiday.checked",
        entity_type="nse_holiday",
        entity_id="check",
        details={"changes": len(changes), "problems": outcome.problems},
    )
    await db.commit()
    return CalendarCheckResponse(
        ok=not outcome.problems,
        summary=holidays_in_words(outcome),
        changes=[CalendarChangeResponse(**c) for c in changes],
    )


@router.post("/settings/nse-holidays", status_code=status.HTTP_201_CREATED)
async def add_nse_holiday(
    body: AddNseHolidayRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> NseHolidayChangeResponse:
    """Adds a trading holiday, or puts back one that was removed. The calendar has it at once."""
    try:
        name = await add_holiday(db, body.date, body.name, added_by=current_user.email)
    except HolidayRefused as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="nse_holiday.added",
        entity_type="nse_holiday",
        entity_id=body.date.isoformat(),
        details={"name": name},
    )
    await _applied(db)
    return NseHolidayChangeResponse(date=body.date.isoformat(), name=name)


@router.put("/settings/nse-holidays/{day}")
async def change_nse_holiday(
    day: date,
    body: AddNseHolidayRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> NseHolidayChangeResponse:
    """Changes a movable holiday's name or day. The daily check leaves it alone from then on."""
    try:
        name = await change_holiday(
            db,
            day,
            new_day=body.date,
            name=body.name,
            changed_by=current_user.email,
            listed_by_nse=await listed_by_nse(db, day),
        )
    except HolidayRefused as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="nse_holiday.changed",
        entity_type="nse_holiday",
        entity_id=day.isoformat(),
        details={"day": body.date.isoformat(), "name": name},
    )
    await _applied(db)
    return NseHolidayChangeResponse(date=body.date.isoformat(), name=name)


@router.delete("/settings/nse-holidays/{day}")
async def remove_nse_holiday(
    day: date,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> NseHolidayChangeResponse:
    """Removes a movable holiday; the calendar treats the day as trading again, and the daily check
    does not bring it back."""
    try:
        name = await remove_holiday(
            db, day, removed_by=current_user.email, listed_by_nse=await listed_by_nse(db, day)
        )
    except HolidayRefused as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="nse_holiday.removed",
        entity_type="nse_holiday",
        entity_id=day.isoformat(),
        details={"name": name},
    )
    await _applied(db)
    return NseHolidayChangeResponse(date=day.isoformat(), name=name)


def _session_response(row: NseSpecialSession) -> NseSpecialSessionChangeResponse:
    return NseSpecialSessionChangeResponse(
        date=row.day.isoformat(),
        opens=row.opens.strftime("%H:%M"),
        closes=row.closes.strftime("%H:%M"),
        name=row.name,
    )


@router.post("/settings/nse-special-sessions", status_code=status.HTTP_201_CREATED)
async def add_nse_special_session(
    body: AddNseSpecialSessionRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> NseSpecialSessionChangeResponse:
    """Adds a session outside the regular hours, from NSE's circular. The Screener's session clock
    has it at once; the trading layer's market hours do not change."""
    try:
        row = await add_session(
            db, body.date, body.opens, body.closes, body.name, added_by=current_user.email
        )
    except HolidayRefused as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    response = _session_response(row)
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="nse_special_session.added",
        entity_type="nse_special_session",
        entity_id=f"{response.date}T{response.opens}",
        details={"name": response.name, "opens": response.opens, "closes": response.closes},
    )
    await db.commit()
    await load_sessions_into_calendar(db)
    return response


@router.delete("/settings/nse-special-sessions/{day}/{opens}")
async def remove_nse_special_session(
    day: date,
    opens: time,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> NseSpecialSessionChangeResponse:
    """Removes a special session entered in Settings."""
    try:
        row = await remove_session(db, day, opens)
    except HolidayRefused as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    response = _session_response(row)
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="nse_special_session.removed",
        entity_type="nse_special_session",
        entity_id=f"{response.date}T{response.opens}",
        details={"name": response.name, "opens": response.opens, "closes": response.closes},
    )
    await db.commit()
    await load_sessions_into_calendar(db)
    return response
