"""Settings > Operating values and Settings > NSE holidays: what the operator sets in the app.

Operating values are `Settings` fields (src.core.operator_settings) that used to be settable only
as environment variables; NSE holidays are a new year's movable holidays, entered from NSE's
circular (src.data.nse_holiday_store), and the special sessions NSE announces outside its regular
hours (src.data.nse_special_session_store), which only the Screener's session clock reads.
Everyone can read them; only a System Administrator
changes them, and each change is written to the audit log with what it was before.
"""

from datetime import date, time

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.schemas import (
    AddNseHolidayRequest,
    AddNseSpecialSessionRequest,
    NseHolidayChangeResponse,
    NseSpecialSessionChangeResponse,
    OperatingValueResponse,
    OperatingValuesResponse,
    SetOperatingValueRequest,
)
from src.audit.service import write_audit_entry
from src.core import operator_settings as ops
from src.core.db import get_db
from src.core.rbac import Role, register_policy, require_role
from src.data.nse_holiday_store import (
    HolidayRefused,
    add_holiday,
    load_into_calendar,
    remove_holiday,
)
from src.data.nse_special_session_store import add_session, remove_session
from src.data.nse_special_session_store import load_into_calendar as load_sessions_into_calendar
from src.models.nse_special_session import NseSpecialSession
from src.models.operator_setting import OperatorSetting
from src.models.user import User
from src.orchestration.holiday_reminder import sync_holiday_reminders

router = APIRouter(prefix="/settings", tags=["settings"])

register_policy("GET", "/api/v1/settings/operating-values", roles=list(Role))
register_policy("PUT", "/api/v1/settings/operating-values/{key}", roles=[Role.SYSTEM_ADMINISTRATOR])
register_policy(
    "DELETE", "/api/v1/settings/operating-values/{key}", roles=[Role.SYSTEM_ADMINISTRATOR]
)
register_policy("POST", "/api/v1/settings/nse-holidays", roles=[Role.SYSTEM_ADMINISTRATOR])
register_policy("DELETE", "/api/v1/settings/nse-holidays/{day}", roles=[Role.SYSTEM_ADMINISTRATOR])
register_policy("POST", "/api/v1/settings/nse-special-sessions", roles=[Role.SYSTEM_ADMINISTRATOR])
register_policy(
    "DELETE",
    "/api/v1/settings/nse-special-sessions/{day}/{opens}",
    roles=[Role.SYSTEM_ADMINISTRATOR],
)


def _response(entry: ops.OperatingValue, row: OperatorSetting | None) -> OperatingValueResponse:
    return OperatingValueResponse(
        key=entry.key,
        group=entry.group,
        group_label=ops.GROUP_LABELS[entry.group],
        label=entry.label,
        help=entry.help,
        kind=entry.kind,
        unit=entry.unit,
        minimum=entry.minimum,
        maximum=entry.maximum,
        choices=list(entry.choices),
        nullable=entry.nullable,
        value=ops.current_value(entry.key),
        default=ops.default_of(entry.key),
        overridden=row is not None,
        updated_by=row.updated_by if row is not None else None,
        updated_at=row.updated_at.isoformat() if row is not None else None,
    )


def _entry_or_404(key: str) -> ops.OperatingValue:
    try:
        return ops.entry_for(key)
    except KeyError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"{key!r} is not an operating value."
        ) from None


@router.get("/operating-values")
async def list_operating_values(
    _current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> OperatingValuesResponse:
    rows = await ops.stored_rows(db)
    return OperatingValuesResponse(
        values=[_response(entry, rows.get(entry.key)) for entry in ops.OPERATING_VALUES]
    )


@router.put("/operating-values/{key}")
async def set_operating_value(
    key: str,
    body: SetOperatingValueRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> OperatingValueResponse:
    """Saves the value and applies it at once: the next read of the setting sees it."""
    entry = _entry_or_404(key)
    try:
        value = ops.validate(key, body.value)
    except ops.OperatingValueRefused as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    if key == "orchestrator_mode" and value == "live":
        # live only on the go-live gate's evidence and a second person's sign-off
        from src.orchestrator.go_live import live_refused

        refused = await live_refused(db)
        if refused:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Live is not allowed yet: " + "; ".join(refused) + ".",
            )
    old = ops.current_value(key)
    await ops.save_value(db, key, value, updated_by=current_user.email)
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="operator_setting.changed",
        entity_type="operator_setting",
        entity_id=key,
        details={"old": old, "new": value},
    )
    await db.commit()
    ops.apply_value(key, value)
    rows = await ops.stored_rows(db)
    return _response(entry, rows.get(key))


@router.delete("/operating-values/{key}")
async def restore_operating_value(
    key: str,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> OperatingValueResponse:
    """Forgets the saved value and puts the default back. 409 when nothing was saved."""
    entry = _entry_or_404(key)
    old = ops.current_value(key)
    if not await ops.delete_value(db, key):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{entry.label} is already on its default; there is nothing to restore.",
        )
    default = ops.default_of(key)
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="operator_setting.restored",
        entity_type="operator_setting",
        entity_id=key,
        details={"old": old, "new": default},
    )
    await db.commit()
    ops.apply_value(key, default)
    return _response(entry, None)


@router.post("/nse-holidays", status_code=status.HTTP_201_CREATED)
async def add_nse_holiday(
    body: AddNseHolidayRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> NseHolidayChangeResponse:
    """Adds a trading holiday from NSE's circular. The calendar has it at once."""
    try:
        row = await add_holiday(db, body.date, body.name, added_by=current_user.email)
    except HolidayRefused as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="nse_holiday.added",
        entity_type="nse_holiday",
        entity_id=row.day.isoformat(),
        details={"name": row.name},
    )
    await db.commit()
    await load_into_calendar(db)
    await sync_holiday_reminders(db)  # a year that is now covered stops being reminded of
    return NseHolidayChangeResponse(date=row.day.isoformat(), name=row.name)


@router.delete("/nse-holidays/{day}")
async def remove_nse_holiday(
    day: date,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> NseHolidayChangeResponse:
    """Removes a holiday entered in Settings; the calendar treats the day as trading again."""
    try:
        name = await remove_holiday(db, day)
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
    await db.commit()
    await load_into_calendar(db)
    await sync_holiday_reminders(db)  # a year that is now covered stops being reminded of
    return NseHolidayChangeResponse(date=day.isoformat(), name=name)


def _session_response(row: NseSpecialSession) -> NseSpecialSessionChangeResponse:
    return NseSpecialSessionChangeResponse(
        date=row.day.isoformat(),
        opens=row.opens.strftime("%H:%M"),
        closes=row.closes.strftime("%H:%M"),
        name=row.name,
    )


@router.post("/nse-special-sessions", status_code=status.HTTP_201_CREATED)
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


@router.delete("/nse-special-sessions/{day}/{opens}")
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
