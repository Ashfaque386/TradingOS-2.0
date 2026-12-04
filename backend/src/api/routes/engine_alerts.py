"""What the trading engine has needed a person for (Phase 5): the episodes the watcher, the engine's
own events and Alertmanager recorded (src.orchestration.engine_alerts), open ones first.

Read-only for every role. Nothing here acknowledges or dismisses an alert: an episode resolves when
the condition it describes is gone, so there is no way to silence one that is still true.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

import httpx
import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.schemas import (
    AlertmanagerStatusResponse,
    AlertmanagerTestResponse,
    EngineAlertListResponse,
    EngineAlertResponse,
)
from src.audit.service import write_audit_entry
from src.core.config import get_settings
from src.core.db import get_db
from src.core.rbac import Role, register_policy, require_role
from src.models.engine_alert_event import EngineAlertEvent
from src.models.user import User
from src.notifications.alertmanager_config import render
from src.notifications.alertmanager_token import read_token
from src.notifications.channel_store import (
    NotificationChannelStoreError,
    get_notification_channel_store,
)
from src.notifications.types import NotificationChannel

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/engine-alerts", tags=["engine-alerts"])

register_policy("GET", "/api/v1/engine-alerts", roles=list(Role))
register_policy("GET", "/api/v1/engine-alerts/alertmanager", roles=list(Role))
register_policy(
    "POST", "/api/v1/engine-alerts/alertmanager/test", roles=[Role.SYSTEM_ADMINISTRATOR]
)


async def get_alertmanager_http_client() -> AsyncIterator[httpx.AsyncClient]:
    """A dependency so tests can hand in a client on an `httpx.MockTransport`."""
    async with httpx.AsyncClient(timeout=3.0) as client:
        yield client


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


TEST_ALERT_NAME = "TradingOSTestAlert"
TEST_ALERT_SECONDS = 60


def _direct_channels() -> list[str]:
    """The channels that receive direct alerts, as the configuration renders them now; none when
    the channel store cannot be read (no encryption key)."""
    settings = get_settings()
    try:
        store = get_notification_channel_store()
        channels = {channel: store.get_config(channel) for channel in NotificationChannel}
    except NotificationChannelStoreError:
        return []
    token_name = Path(settings.alertmanager_token_path).name
    return list(render(channels, token_file_name=token_name).direct_channels)


@router.get("/alertmanager")
async def alertmanager_status_endpoint(
    db: AsyncSession = Depends(get_db),
    client: httpx.AsyncClient = Depends(get_alertmanager_http_client),
    _current_user: User = Depends(require_role),
) -> AlertmanagerStatusResponse:
    """Whether Prometheus's alerts can reach a person: is Alertmanager up, does the webhook token
    exist, when did an alert last come through it, which channels hear straight from Alertmanager,
    and when a test alert last made the round trip."""
    settings = get_settings()
    token_ready = read_token(settings.alertmanager_token_path) is not None
    last = (
        await db.execute(
            select(func.max(EngineAlertEvent.last_seen_at)).where(
                EngineAlertEvent.source == "alertmanager"
            )
        )
    ).scalar_one()
    last_test = (
        await db.execute(
            select(func.max(EngineAlertEvent.notified_at)).where(
                EngineAlertEvent.source == "alertmanager",
                EngineAlertEvent.kind == TEST_ALERT_NAME,
            )
        )
    ).scalar_one()
    common: dict[str, Any] = {
        "token_ready": token_ready,
        "last_alert_received_at": last,
        "direct_channels": _direct_channels(),
        "last_test_delivered_at": last_test,
    }
    if not settings.alertmanager_url:
        return AlertmanagerStatusResponse(
            configured=False,
            reachable=None,
            detail="This deployment has no Alertmanager (ALERTMANAGER_URL is not set).",
            **common,
        )
    try:
        response = await client.get(f"{settings.alertmanager_url.rstrip('/')}/-/healthy")
    except httpx.HTTPError as exc:
        return AlertmanagerStatusResponse(
            configured=True,
            reachable=False,
            detail=f"Could not reach Alertmanager: {type(exc).__name__}",
            **common,
        )
    reachable = response.status_code == 200
    return AlertmanagerStatusResponse(
        configured=True,
        reachable=reachable,
        detail="Alertmanager is up."
        if reachable
        else f"Alertmanager answered {response.status_code}.",
        **common,
    )


@router.post("/alertmanager/test")
async def send_test_alert_endpoint(
    db: AsyncSession = Depends(get_db),
    client: httpx.AsyncClient = Depends(get_alertmanager_http_client),
    current_user: User = Depends(require_role),
) -> AlertmanagerTestResponse:
    """Sends Alertmanager an alert that ends by itself a minute later, so the whole path is seen
    working: Alertmanager -> the backend's webhook -> an engine-alert episode -> the `engine`
    channels, and, labelled `delivery: direct`, Alertmanager -> the channels with no backend in
    between. Each channel therefore hears it twice, then that it cleared."""
    settings = get_settings()
    if not settings.alertmanager_url:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "This deployment has no Alertmanager (ALERTMANAGER_URL is not set).",
        )
    sent_at = datetime.now(UTC)
    resolves_at = sent_at + timedelta(seconds=TEST_ALERT_SECONDS)
    alert = {
        "labels": {"alertname": TEST_ALERT_NAME, "severity": "info", "delivery": "direct"},
        "annotations": {
            "summary": "Test alert from Settings",
            "description": (
                f"Sent by {current_user.email} to check that alerts reach this channel. It comes "
                "twice: straight from Alertmanager, and through the backend. It clears by itself "
                "in about a minute."
            ),
        },
        "startsAt": sent_at.isoformat(),
        "endsAt": resolves_at.isoformat(),
    }
    url = f"{settings.alertmanager_url.rstrip('/')}/api/v2/alerts"
    try:
        response = await client.post(url, json=[alert])
    except httpx.HTTPError as exc:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, f"Could not reach Alertmanager: {type(exc).__name__}"
        ) from exc
    if response.status_code != 200:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            f"Alertmanager refused the test alert ({response.status_code}).",
        )
    direct = _direct_channels()
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="engine_alerts.test_alert_sent",
        entity_type="alertmanager",
        details={"resolves_at": resolves_at.isoformat(), "direct_channels": direct},
    )
    await db.commit()
    return AlertmanagerTestResponse(
        sent_at=sent_at, resolves_at=resolves_at, direct_channels=direct
    )
