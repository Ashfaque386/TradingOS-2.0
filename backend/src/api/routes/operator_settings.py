"""The operating values: what the operator sets in the app's own Settings pages.

They are `Settings` fields (src.core.operator_settings) that used to be settable only as
environment variables. Everyone can read them; only a System Administrator changes them, and each
change is written to the audit log with what it was before.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.schemas import (
    OperatingValueResponse,
    OperatingValuesResponse,
    SetOperatingValueRequest,
)
from src.audit.service import write_audit_entry
from src.core import operator_settings as ops
from src.core.db import get_db
from src.core.rbac import Role, register_policy, require_role
from src.models.operator_setting import OperatorSetting
from src.models.user import User

router = APIRouter(prefix="/settings", tags=["settings"])

register_policy("GET", "/api/v1/settings/operating-values", roles=list(Role))
register_policy("PUT", "/api/v1/settings/operating-values/{key}", roles=[Role.SYSTEM_ADMINISTRATOR])
register_policy(
    "DELETE", "/api/v1/settings/operating-values/{key}", roles=[Role.SYSTEM_ADMINISTRATOR]
)


def _response(entry: ops.OperatingValue, row: OperatorSetting | None) -> OperatingValueResponse:
    return OperatingValueResponse(
        key=entry.key,
        page=entry.page,
        heading=entry.heading,
        advanced=entry.advanced,
        label=entry.label,
        help=entry.help,
        kind=entry.kind,
        unit=entry.unit,
        minimum=entry.minimum,
        maximum=entry.maximum,
        choices=list(entry.choices),
        choice_labels=list(entry.choice_labels),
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
