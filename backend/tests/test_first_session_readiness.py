"""Before the first live session: the checks the app makes for itself (gap G10).

A fresh test database fails most of them, which is the point: each says why and where to fix it.
Then each is put right in turn, the way an operator would, and the line turns.
"""

import secrets
from datetime import UTC, datetime

from cryptography.fernet import Fernet

from src.core.config import get_settings
from src.core.roles import Role
from src.core.security import invalidate_signing_key_cache
from src.models.jwt_signing_key import JwtSigningKey
from src.models.kill_switch_state import KillSwitchState
from src.orchestration.readiness import readiness_checks


async def _checks(db_session_factory) -> dict[str, bool]:
    async with db_session_factory() as db:
        return {c.key: c.ok for c in await readiness_checks(db)}


async def _login(client, make_user, role=Role.SYSTEM_ADMINISTRATOR, email="admin@example.com"):
    await make_user(email, "supersecret1", role)
    response = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "supersecret1"}
    )
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def test_every_line_says_why_and_where(client, make_user, monkeypatch):
    monkeypatch.setattr(get_settings(), "wal_archive_path", "")
    monkeypatch.setattr(get_settings(), "backup_copy_path", "")
    headers = await _login(client, make_user)

    body = (await client.get("/api/v1/system/first-session-readiness", headers=headers)).json()

    keys = [c["key"] for c in body["checks"]]
    assert keys == [
        "signing_key",
        "key_custody",
        "live_starting_capital",
        "broker_zerodha",
        "broker_upstox",
        "backup_recent",
        "backup_copied",
        "wal_archive",
        "holidays",
        "kill_switches",
        "alerts",
        "no_autonomous_trading",
    ]
    assert body["ready"] is False
    for check in body["checks"]:
        assert check["detail"] and check["where"], check["key"]
    failing = {c["key"] for c in body["checks"] if not c["ok"]}
    assert {"live_starting_capital", "broker_zerodha", "backup_recent", "wal_archive"} <= failing
    assert "no_autonomous_trading" not in failing  # nothing is switched on in a fresh database


async def test_putting_things_right_turns_the_lines(db_session_factory, monkeypatch):
    settings = get_settings()
    async with db_session_factory() as db:
        db.add(
            JwtSigningKey(
                key=secrets.token_urlsafe(48), created_at=datetime.now(UTC), created_by="test"
            )
        )
        db.add(KillSwitchState(mode="live", tripped=True))
        await db.commit()
    invalidate_signing_key_cache()
    monkeypatch.setattr(settings, "secrets_encryption_key", Fernet.generate_key().decode())

    before = await _checks(db_session_factory)
    monkeypatch.setattr(settings, "live_starting_capital", 500000.0)
    async with db_session_factory() as db:
        (await db.get(KillSwitchState, (await _switch_id(db)))).tripped = False
        await db.commit()
    after = await _checks(db_session_factory)

    assert before["signing_key"] is True
    assert (before["live_starting_capital"], after["live_starting_capital"]) == (False, True)
    assert (before["kill_switches"], after["kill_switches"]) == (False, True)
    assert before["key_custody"] is False  # a key is set, nobody has said it is kept elsewhere


async def _switch_id(db):
    from sqlalchemy import select

    return (await db.execute(select(KillSwitchState.id))).scalar_one()


async def test_the_checklist_is_for_administrators(client, make_user):
    headers = await _login(client, make_user, Role.RISK_MANAGER, "risk@example.com")

    response = await client.get("/api/v1/system/first-session-readiness", headers=headers)

    assert response.status_code == 403
