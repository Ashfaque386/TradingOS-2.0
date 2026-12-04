"""Startup replaces a signing key anyone could know.

The live stack was seeded, before bootstrap learned to refuse it, with the public placeholder this
repository ships; the database row wins over `.env` for good, so only a rotation removes it. Startup
now does that rotation itself: every session ends once, the audit log says who (`system:startup`)
and why, and a key that is fine is left alone.
"""

import secrets
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select

from src.core import signing_key_rotation
from src.core.roles import Role
from src.core.security import (
    PLACEHOLDER_SIGNING_KEY,
    get_current_signing_key,
    invalidate_signing_key_cache,
    signing_key_weakness,
)
from src.core.signing_key_rotation import (
    ROTATED_ACTION,
    STARTUP_ACTOR,
    rotate_if_signing_key_weak,
)
from src.models.audit_log import AuditLog
from src.models.jwt_signing_key import JwtSigningKey
from src.models.refresh_token import RefreshToken


async def _store_key(db_session_factory, key: str) -> None:
    async with db_session_factory() as db:
        db.add(JwtSigningKey(key=key, created_at=datetime.now(UTC), created_by="env-seed"))
        await db.commit()
    invalidate_signing_key_cache()


async def _rotations(db_session_factory) -> list[AuditLog]:
    async with db_session_factory() as db:
        return list(
            (await db.execute(select(AuditLog).where(AuditLog.action == ROTATED_ACTION)))
            .scalars()
            .all()
        )


class _Warnings:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def warning(self, event: str, **fields: Any) -> None:
        self.events.append((event, fields))


async def test_a_weak_stored_key_is_replaced_and_every_session_ends(
    client, make_user, db_session_factory, monkeypatch
):
    log = _Warnings()
    monkeypatch.setattr(signing_key_rotation, "logger", log)
    await make_user("admin@example.com", "supersecret1", Role.SYSTEM_ADMINISTRATOR)
    await _store_key(db_session_factory, PLACEHOLDER_SIGNING_KEY)
    login = await client.post(
        "/api/v1/auth/login", json={"email": "admin@example.com", "password": "supersecret1"}
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 200

    async with db_session_factory() as db:
        rotation = await rotate_if_signing_key_weak(db)

    assert rotation is not None and rotation.rotated_by == STARTUP_ACTOR
    assert rotation.sessions_revoked >= 1
    async with db_session_factory() as db:
        key = await get_current_signing_key(db)
        newest = (
            (await db.execute(select(JwtSigningKey).order_by(JwtSigningKey.created_at.desc())))
            .scalars()
            .first()
        )
        live_refresh = await db.scalar(
            select(func.count()).select_from(RefreshToken).where(RefreshToken.revoked_at.is_(None))
        )
    assert newest is not None and newest.created_by == STARTUP_ACTOR
    assert key == newest.key and signing_key_weakness(key) is None
    assert live_refresh == 0
    # The session signed with the placeholder is over.
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 401

    (entry,) = await _rotations(db_session_factory)
    assert entry.actor == STARTUP_ACTOR
    assert "placeholder" in entry.details["reason"]
    assert entry.details["sessions_revoked"] == rotation.sessions_revoked
    ((event, fields),) = log.events
    assert event == "security.jwt_signing_key_rotated_at_startup"
    assert fields["replaced_key_created_by"] == "env-seed"
    assert newest.key not in repr(fields) and PLACEHOLDER_SIGNING_KEY not in repr(fields)


async def test_a_strong_key_is_left_alone(db_session_factory, monkeypatch):
    log = _Warnings()
    monkeypatch.setattr(signing_key_rotation, "logger", log)
    strong = secrets.token_urlsafe(48)
    await _store_key(db_session_factory, strong)

    async with db_session_factory() as db:
        assert await rotate_if_signing_key_weak(db) is None
        assert await get_current_signing_key(db) == strong
        rows = await db.scalar(select(func.count()).select_from(JwtSigningKey))

    assert rows == 1
    assert await _rotations(db_session_factory) == []
    assert log.events == []


async def test_a_second_start_after_the_rotation_changes_nothing(db_session_factory):
    await _store_key(db_session_factory, PLACEHOLDER_SIGNING_KEY)
    async with db_session_factory() as db:
        assert await rotate_if_signing_key_weak(db) is not None
    async with db_session_factory() as db:
        assert await rotate_if_signing_key_weak(db) is None

    assert len(await _rotations(db_session_factory)) == 1


async def test_the_rotate_button_still_names_the_administrator(
    client, make_user, db_session_factory
):
    """The route and startup share one rotation; the route's audit row keeps its actor and has no
    startup reason in it."""
    await make_user("admin@example.com", "supersecret1", Role.SYSTEM_ADMINISTRATOR)
    login = await client.post(
        "/api/v1/auth/login", json={"email": "admin@example.com", "password": "supersecret1"}
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    response = await client.post("/api/v1/system/jwt-signing-key/rotate", headers=headers)

    assert response.status_code == 200
    assert response.json()["rotated_by"] == "admin@example.com"
    (entry,) = await _rotations(db_session_factory)
    assert entry.actor == "admin@example.com" and "reason" not in entry.details
