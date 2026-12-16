"""GET /api/v1/engine-alerts and the test alert (src.api.routes.engine_alerts)."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from src.api.routes import engine_alerts as engine_alerts_route
from src.core.roles import Role
from src.models.engine_alert_event import EngineAlertEvent
from src.orchestration import engine_alerts
from src.orchestration.engine_alerts import TEST_ALERT_NAME

T0 = datetime(2026, 11, 2, 4, 0, tzinfo=UTC)


async def _login(client, make_user, role=Role.READ_ONLY_AUDITOR):
    await make_user("who@example.com", "supersecret1", role)
    resp = await client.post(
        "/api/v1/auth/login", json={"email": "who@example.com", "password": "supersecret1"}
    )
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _seed(db_session_factory, *rows):
    async with db_session_factory() as db:
        db.add_all(rows)
        await db.commit()


def _event(key, *, minutes=0, resolved=False, severity="warning", source="watcher", title=None):
    opened = T0 + timedelta(minutes=minutes)
    return EngineAlertEvent(
        key=key,
        source=source,
        kind="halted",
        severity=severity,
        title=title or key,
        detail="why",
        opened_at=opened,
        last_seen_at=opened,
        resolved_at=opened + timedelta(minutes=5) if resolved else None,
    )


# ---- the list ----


async def test_the_list_needs_a_signed_in_user(client):
    assert (await client.get("/api/v1/engine-alerts")).status_code == 401


async def test_every_role_may_read_it(client, make_user, db_session_factory):
    headers = await _login(client, make_user, Role.READ_ONLY_AUDITOR)

    resp = await client.get("/api/v1/engine-alerts", headers=headers)

    assert resp.status_code == 200
    assert resp.json() == {"open_count": 0, "critical_open_count": 0, "alerts": []}


async def test_open_alerts_come_first_then_the_newest(client, make_user, db_session_factory):
    await _seed(
        db_session_factory,
        _event("old-open", minutes=0),
        _event("new-open", minutes=30),
        _event("resolved-newest", minutes=60, resolved=True),
        _event("resolved-older", minutes=10, resolved=True),
    )
    headers = await _login(client, make_user)

    body = (await client.get("/api/v1/engine-alerts", headers=headers)).json()

    assert [a["key"] for a in body["alerts"]] == [
        "new-open",
        "old-open",
        "resolved-newest",
        "resolved-older",
    ]


async def test_the_state_filter_narrows_the_list_but_not_the_count(
    client, make_user, db_session_factory
):
    await _seed(
        db_session_factory,
        _event("open-1", minutes=1, severity="critical"),
        _event("open-2", minutes=2),
        _event("done", minutes=3, resolved=True),
    )
    headers = await _login(client, make_user)

    open_only = (await client.get("/api/v1/engine-alerts?state=open", headers=headers)).json()
    resolved = (await client.get("/api/v1/engine-alerts?state=resolved", headers=headers)).json()

    assert sorted(a["key"] for a in open_only["alerts"]) == ["open-1", "open-2"]
    assert [a["key"] for a in resolved["alerts"]] == ["done"]
    assert (open_only["open_count"], open_only["critical_open_count"]) == (2, 1)
    assert (resolved["open_count"], resolved["critical_open_count"]) == (2, 1)


async def test_the_count_is_the_real_number_whatever_the_limit(
    client, make_user, db_session_factory
):
    await _seed(db_session_factory, *[_event(f"k{n}", minutes=n) for n in range(5)])
    headers = await _login(client, make_user)

    body = (await client.get("/api/v1/engine-alerts?limit=2", headers=headers)).json()

    assert len(body["alerts"]) == 2
    assert body["open_count"] == 5


@pytest.mark.parametrize("query", ["state=bogus", "limit=0", "limit=501"])
async def test_a_bad_query_is_refused(client, make_user, query):
    headers = await _login(client, make_user)

    assert (await client.get(f"/api/v1/engine-alerts?{query}", headers=headers)).status_code == 422


async def test_an_alert_is_described_in_full(client, make_user, db_session_factory):
    await _seed(
        db_session_factory, _event("k", severity="critical", source="alertmanager", title="T")
    )
    headers = await _login(client, make_user)

    (alert,) = (await client.get("/api/v1/engine-alerts", headers=headers)).json()["alerts"]

    assert alert["key"] == "k"
    assert alert["source"] == "alertmanager"
    assert alert["kind"] == "halted"
    assert alert["severity"] == "critical"
    assert alert["title"] == "T"
    assert alert["detail"] == "why"
    assert alert["subscription_id"] is None
    assert alert["resolved_at"] is None
    assert alert["notified_at"] is None
    assert alert["opened_at"].startswith("2026-11-02T04:00:00")


# ---- the test alert ----


@pytest.fixture
def channels(monkeypatch):
    """Which channels take engine alerts, and what was sent to them."""
    configured: list[str] = ["telegram"]
    sent: list[dict] = []

    async def fake_notify(level, *, title, body, details=None):
        sent.append({"level": level, "title": title, "body": body})

    monkeypatch.setattr(engine_alerts_route, "engine_alert_channels", lambda: list(configured))
    monkeypatch.setattr(engine_alerts, "notify", fake_notify)
    return configured, sent


async def test_the_test_alert_goes_through_the_engine_alert_path(
    client, make_user, db_session_factory, channels
):
    configured, sent = channels
    headers = await _login(client, make_user, Role.SYSTEM_ADMINISTRATOR)

    resp = await client.post("/api/v1/engine-alerts/test", headers=headers)

    assert resp.status_code == 200
    assert resp.json()["channels"] == ["telegram"]
    assert [m["title"] for m in sent] == ["Test alert from Settings"]
    async with db_session_factory() as db:
        row = (
            await db.execute(
                select(EngineAlertEvent).where(EngineAlertEvent.kind == TEST_ALERT_NAME)
            )
        ).scalar_one()
    assert row.notified_at is not None and row.resolved_at is not None
    status_body = (await client.get("/api/v1/engine-alerts/test", headers=headers)).json()
    assert status_body["engine_channels"] == ["telegram"]
    assert status_body["last_test_delivered_at"] is not None


async def test_with_no_channel_taking_engine_alerts_nothing_is_sent(client, make_user, channels):
    configured, sent = channels
    configured.clear()
    headers = await _login(client, make_user, Role.SYSTEM_ADMINISTRATOR)

    resp = await client.post("/api/v1/engine-alerts/test", headers=headers)

    assert resp.status_code == 409
    assert sent == []


async def test_only_an_administrator_sends_one(client, make_user, channels):
    headers = await _login(client, make_user, Role.READ_ONLY_AUDITOR)

    assert (await client.post("/api/v1/engine-alerts/test", headers=headers)).status_code == 403
    assert (await client.get("/api/v1/engine-alerts/test", headers=headers)).status_code == 200
