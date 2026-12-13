"""The Trading Day Orchestrator's API (src.orchestrator): where the day stands, its decision log,
turning it on or off, and replaying a recorded session.

Turning it on or off is the same operating value as Settings > Operating values ("Run the
trading day"), saved the same way and written to the audit log; the decision log also notes who
turned it on or off. A portfolio manager may do it from the Today screen as well as an
administrator. A replay places nothing: anyone who may read the desk may watch one, and a risk
manager or portfolio manager may start one.
"""

import uuid
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.api.schemas import (
    OrchestratorControlRequest,
    OrchestratorDecisionResponse,
    OrchestratorReplayRequest,
    OrchestratorReplayResponse,
    OrchestratorStatusResponse,
    RecordedDayResponse,
)
from src.audit.service import write_audit_entry
from src.core import operator_settings as ops
from src.core.config import get_settings
from src.core.db import get_db, get_session_factory
from src.core.rbac import Role, register_policy, require_role
from src.data.session_clock import sessions_on
from src.models.orchestrator_decision import OrchestratorDecision
from src.models.user import User
from src.orchestrator.loop import Orchestrator
from src.orchestrator.replay import recorded_days, replay_day, store_for
from src.orchestrator.scheduler import get_orchestrator
from src.orchestrator.sources import IST, LiveScreenerSource
from src.orchestrator.states import state_at

router = APIRouter(prefix="/orchestrator", tags=["orchestrator"])

_CONTROL_ROLES = [Role.SYSTEM_ADMINISTRATOR, Role.PORTFOLIO_MANAGER]
_REPLAY_ROLES = [Role.SYSTEM_ADMINISTRATOR, Role.PORTFOLIO_MANAGER, Role.RISK_MANAGER]

register_policy("GET", "/api/v1/orchestrator/status", roles=list(Role))
register_policy("GET", "/api/v1/orchestrator/decisions", roles=list(Role))
register_policy("PUT", "/api/v1/orchestrator/control", roles=_CONTROL_ROLES)
register_policy("GET", "/api/v1/orchestrator/replays/days", roles=list(Role))
register_policy("POST", "/api/v1/orchestrator/replays", roles=_REPLAY_ROLES)


def _now() -> datetime:
    return datetime.now(IST).replace(tzinfo=None)


def _status() -> OrchestratorStatusResponse:
    """The live loop's own status after its last tick; before its first, worked out now."""
    settings = get_settings()
    enabled = settings.orchestrator == "on"
    orch = get_orchestrator()
    if orch is not None and orch.status:
        status = dict(orch.status, enabled=enabled)
        return OrchestratorStatusResponse(**status)
    probe = orch or Orchestrator(
        get_session_factory(), LiveScreenerSource(), mode=settings.orchestrator_mode
    )
    now = _now()
    probe._update_status(now, state_at(now, probe.sessions(now.date())), enabled)
    return OrchestratorStatusResponse(**probe.status)


def _decision(row: OrchestratorDecision) -> OrchestratorDecisionResponse:
    return OrchestratorDecisionResponse(
        id=str(row.id),
        at=row.at.astimezone(IST).replace(tzinfo=None).isoformat(timespec="seconds"),
        day=row.day.isoformat(),
        mode=row.mode,
        run_id=str(row.run_id) if row.run_id else None,
        state=row.state,
        step=row.step,
        verdict=row.verdict,
        agent=row.agent,
        symbol=row.symbol,
        playbook=row.playbook,
        reason=row.reason,
        details=row.details or {},
    )


@router.get("/status")
async def orchestrator_status(
    _current_user: User = Depends(require_role),
) -> OrchestratorStatusResponse:
    return _status()


@router.get("/decisions")
async def orchestrator_decisions(
    day: date | None = None,
    run_id: uuid.UUID | None = None,
    limit: int = Query(default=200, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role),
) -> list[OrchestratorDecisionResponse]:
    """Newest first. A replay's decisions by its `run_id`; otherwise one day's real ones (today
    by default), never a replay's."""
    query = select(OrchestratorDecision)
    if run_id is not None:
        query = query.where(OrchestratorDecision.run_id == run_id)
    else:
        query = query.where(
            OrchestratorDecision.day == (day or _now().date()),
            OrchestratorDecision.mode != "replay",
        )
    rows = (
        await db.execute(
            query.order_by(
                OrchestratorDecision.at.desc(), OrchestratorDecision.recorded_at.desc()
            ).limit(limit)
        )
    ).scalars()
    return [_decision(r) for r in rows]


@router.put("/control")
async def orchestrator_control(
    body: OrchestratorControlRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> OrchestratorStatusResponse:
    """Turns the trading day on or off: saved like the operating value, and audited."""
    old = ops.current_value("orchestrator")
    if body.orchestrator != old:
        await ops.save_value(db, "orchestrator", body.orchestrator, updated_by=current_user.email)
        await write_audit_entry(
            db,
            actor=current_user.email,
            action="operator_setting.changed",
            entity_type="operator_setting",
            entity_id="orchestrator",
            details={"old": old, "new": body.orchestrator, "from": "orchestrator control"},
        )
        now = _now()
        st = state_at(now, sessions_on(now.date()))
        db.add(
            OrchestratorDecision(
                at=now.replace(tzinfo=IST),
                day=now.date(),
                mode=get_settings().orchestrator_mode,
                state=st.state.value,
                step="control",
                verdict=body.orchestrator,
                agent=None,
                reason=f"Turned {body.orchestrator} by {current_user.email}.",
                details={"by": current_user.email},
            )
        )
        await db.commit()
        ops.apply_value("orchestrator", body.orchestrator)
    return _status()


@router.get("/replays/days")
async def orchestrator_replay_days(
    _current_user: User = Depends(require_role),
) -> list[RecordedDayResponse]:
    return [RecordedDayResponse(**d) for d in recorded_days()]


@router.post("/replays")
async def orchestrator_replay(
    body: OrchestratorReplayRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> OrchestratorReplayResponse:
    """Plays a recorded session through the loop, minute by minute. Places nothing."""
    store = store_for(body.day)
    if store is None:
        raise HTTPException(status_code=404, detail=f"No recorded session for {body.day}.")
    result = await replay_day(session_factory, store, body.day, watch_count=body.watch_count)
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="orchestrator.replayed",
        entity_type="orchestrator_replay",
        entity_id=result["run_id"],
        details={"day": result["day"], "decisions": result["decisions"]},
    )
    await db.commit()
    return OrchestratorReplayResponse(**result)
