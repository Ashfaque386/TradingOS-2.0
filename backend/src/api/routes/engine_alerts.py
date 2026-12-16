"""What the trading engine has needed a person for (Phase 5): the episodes the watcher and the
engine's own events and jobs recorded (src.orchestration.engine_alerts), open ones first, and the
test alert that checks they reach a person.

Read-only for every role. Nothing here acknowledges or dismisses an alert: an episode resolves when
the condition it describes is gone, so there is no way to silence one that is still true.
"""

from datetime import UTC, datetime
from typing import Annotated, Literal

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.schemas import (
    EngineAlertListResponse,
    EngineAlertResponse,
    TestAlertResponse,
    TestAlertStatusResponse,
)
from src.audit.service import write_audit_entry
from src.core.db import get_db
from src.core.rbac import Role, register_policy, require_role
from src.models.engine_alert_event import EngineAlertEvent
from src.models.user import User
from src.orchestration.engine_alerts import (
    TEST_ALERT_NAME,
    AlertCandidate,
    engine_alert_channels,
    record_event,
)

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/engine-alerts", tags=["engine-alerts"])

register_policy("GET", "/api/v1/engine-alerts", roles=list(Role))
register_policy("GET", "/api/v1/engine-alerts/test", roles=list(Role))
register_policy("POST", "/api/v1/engine-alerts/test", roles=[Role.SYSTEM_ADMINISTRATOR])


def _response(row: EngineAlertEvent) -> EngineAlertResponse:
    return EngineAlertResponse(
        id=row.id,
        key=row.key,
        source=row.source,  # type: ignore[arg-type]
        kind=row.kind,
        severity=row.severity,  # type: ignore[arg-type]
        title=row.title,
        detail=row.detail,
        subscription_id=row.subscription_id,
        opened_at=row.opened_at,
        last_seen_at=row.last_seen_at,
        resolved_at=row.resolved_at,
        notified_at=row.notified_at,
    )


@router.get("")
async def list_engine_alerts_endpoint(
    state: Literal["open", "resolved", "all"] = "all",
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role),
) -> EngineAlertListResponse:
    """The newest `limit` episodes, the ones still happening first, then by when they began."""
    query = select(EngineAlertEvent)
    if state == "open":
        query = query.where(EngineAlertEvent.resolved_at.is_(None))
    elif state == "resolved":
        query = query.where(EngineAlertEvent.resolved_at.is_not(None))
    rows = (
        (
            await db.execute(
                query.order_by(
                    EngineAlertEvent.resolved_at.is_not(None),  # open (false) before resolved
                    EngineAlertEvent.opened_at.desc(),
                ).limit(limit)
            )
        )
        .scalars()
        .all()
    )
    counts: dict[str, int] = {
        severity: count
        for severity, count in (
            await db.execute(
                select(EngineAlertEvent.severity, func.count())
                .where(EngineAlertEvent.resolved_at.is_(None))
                .group_by(EngineAlertEvent.severity)
            )
        ).all()
    }
    return EngineAlertListResponse(
        open_count=sum(counts.values()),
        critical_open_count=counts.get("critical", 0),
        alerts=[_response(row) for row in rows],
    )


async def _last_test_delivered(db: AsyncSession) -> datetime | None:
    return (
        await db.execute(
            select(func.max(EngineAlertEvent.notified_at)).where(
                EngineAlertEvent.kind == TEST_ALERT_NAME
            )
        )
    ).scalar_one()


@router.get("/test")
async def test_alert_status_endpoint(
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role),
) -> TestAlertStatusResponse:
    """Which channels take engine alerts, and when a test alert last went out to them."""
    return TestAlertStatusResponse(
        engine_channels=engine_alert_channels(),
        last_test_delivered_at=await _last_test_delivered(db),
    )


@router.post("/test")
async def send_test_alert_endpoint(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role),
) -> TestAlertResponse:
    """Sends a test engine alert through the same path a real one takes (an episode, then the
    channels subscribed to engine alerts), so a person sees that alerts reach them. It is over the
    moment it is sent: there is nothing to clear."""
    channels = engine_alert_channels()
    if not channels:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "No channel takes engine alerts yet: turn on \u201cEngine alerts\u201d for one above.",
        )
    sent_at = datetime.now(UTC)
    await record_event(
        db,
        AlertCandidate(
            key=f"{TEST_ALERT_NAME}:{sent_at.isoformat()}",
            kind=TEST_ALERT_NAME,
            severity="info",
            title="Test alert from Settings",
            detail=f"Sent by {current_user.email} to check that engine alerts reach this channel.",
        ),
        now=sent_at,
    )
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="engine_alerts.test_alert_sent",
        entity_type="engine_alert",
        details={"channels": channels},
    )
    await db.commit()
    return TestAlertResponse(sent_at=sent_at, channels=channels)
