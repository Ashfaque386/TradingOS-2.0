"""A known email no longer locks its owner out.

Wrong passwords used to count only against the account, so anyone who knew the address could lock it
for the lockout period. A browser that has signed in before now carries a device cookie; its
attempts are judged on its own failures (src.core.trusted_devices). Two clients stand for two
browsers: `client` (the owner's, once signed in) and `stranger` (never signed in).
"""

from collections.abc import AsyncIterator

import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from src.core.roles import Role
from src.core.trusted_devices import DEVICE_COOKIE_NAME, MAX_DEVICES_PER_USER, token_hash
from src.main import app
from src.models.audit_log import AuditLog
from src.models.trusted_device import TrustedDevice
from src.models.user import User

EMAIL = "owner@example.com"
PASSWORD = "correct-horse-1"
LIMIT = 5  # settings.login_max_failed_attempts


async def _attempt(client: AsyncClient, password: str = "wrong-password", email: str = EMAIL):
    return await client.post("/api/v1/auth/login", json={"email": email, "password": password})


async def _wrong(client: AsyncClient, times: int, email: str = EMAIL) -> list[int]:
    return [(await _attempt(client, email=email)).status_code for _ in range(times)]


@pytest_asyncio.fixture
async def owner(make_user):
    return await make_user(EMAIL, PASSWORD, Role.PORTFOLIO_MANAGER)


@pytest_asyncio.fixture
async def stranger(client) -> AsyncIterator[AsyncClient]:
    """A second browser, with its own cookie jar (the `client` fixture's overrides apply)."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as other:
        yield other


async def _devices(db_session_factory) -> list[TrustedDevice]:
    async with db_session_factory() as db:
        return list((await db.execute(select(TrustedDevice))).scalars().all())


async def test_signing_in_marks_the_browser_and_keeps_only_a_hash(
    client, owner, db_session_factory
):
    response = await _attempt(client, PASSWORD)

    assert response.status_code == 200
    header = next(
        h for h in response.headers.get_list("set-cookie") if h.startswith(DEVICE_COOKIE_NAME)
    )
    assert "HttpOnly" in header and "Path=/api/v1/auth" in header
    token = client.cookies.get(DEVICE_COOKIE_NAME)
    (device,) = await _devices(db_session_factory)
    assert device.token_hash == token_hash(token) and token not in device.token_hash

    # The same browser signing in again is the same device: no second row, no new cookie.
    again = await _attempt(client, PASSWORD)
    assert not any(h.startswith(DEVICE_COOKIE_NAME) for h in again.headers.get_list("set-cookie"))
    assert len(await _devices(db_session_factory)) == 1


async def test_a_stranger_locking_the_account_does_not_lock_out_the_owners_browser(
    client, stranger, owner, db_session_factory
):
    assert (await _attempt(client, PASSWORD)).status_code == 200

    statuses = await _wrong(stranger, LIMIT)
    assert statuses[-1] == 423
    assert (await _attempt(stranger, PASSWORD)).status_code == 423  # the account is locked

    response = await _attempt(client, PASSWORD)

    assert response.status_code == 200


async def test_the_owners_own_wrong_passwords_lock_that_browser_only(
    client, stranger, owner, db_session_factory
):
    assert (await _attempt(client, PASSWORD)).status_code == 200

    statuses = await _wrong(client, LIMIT)

    assert statuses == [401] * (LIMIT - 1) + [423]
    locked = await _attempt(client, PASSWORD)
    assert locked.status_code == 423
    assert locked.json()["detail"].startswith("Sign-in from this browser is locked")
    async with db_session_factory() as db:
        user = (await db.execute(select(User).where(User.email == EMAIL))).scalar_one()
        (entry,) = (
            await db.execute(select(AuditLog).where(AuditLog.action == "auth.device_locked"))
        ).scalars()
    assert user.locked_until is None and user.failed_login_attempts == 0
    assert entry.details["device_id"]
    # Another browser is not affected.
    assert (await _attempt(stranger, PASSWORD)).status_code == 200


async def test_a_made_up_or_borrowed_cookie_counts_as_none(
    client, stranger, owner, make_user, db_session_factory
):
    await make_user("other@example.com", PASSWORD, Role.PORTFOLIO_MANAGER)
    assert (await _attempt(stranger, PASSWORD, email="other@example.com")).status_code == 200
    borrowed = stranger.cookies.get(DEVICE_COOKIE_NAME)

    for cookie in ("made-up-token", borrowed):
        client.cookies.set(DEVICE_COOKIE_NAME, cookie, path="/api/v1/auth")
        assert await _wrong(client, 1) == [401]

    async with db_session_factory() as db:
        user = (await db.execute(select(User).where(User.email == EMAIL))).scalar_one()
    assert user.failed_login_attempts == 2  # counted on the account


async def _admin_headers(client: AsyncClient, make_user) -> dict[str, str]:
    await make_user("admin@example.com", PASSWORD, Role.SYSTEM_ADMINISTRATOR)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as admin:
        response = await _attempt(admin, PASSWORD, email="admin@example.com")
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def test_an_administrator_unlocks_a_locked_browser_too(client, owner, make_user):
    headers = await _admin_headers(client, make_user)
    assert (await _attempt(client, PASSWORD)).status_code == 200
    await _wrong(client, LIMIT)

    unlocked = await client.post(f"/api/v1/admin/users/{owner.id}/unlock", headers=headers)

    assert unlocked.status_code == 200
    assert (await _attempt(client, PASSWORD)).status_code == 200
    again = await client.post(f"/api/v1/admin/users/{owner.id}/unlock", headers=headers)
    assert again.status_code == 409


async def test_revoking_sessions_forgets_the_users_browsers(
    client, owner, make_user, db_session_factory
):
    headers = await _admin_headers(client, make_user)
    assert (await _attempt(client, PASSWORD)).status_code == 200
    first = client.cookies.get(DEVICE_COOKIE_NAME)

    revoked = await client.post(f"/api/v1/admin/users/{owner.id}/revoke-sessions", headers=headers)

    assert revoked.status_code == 200
    owners = [d for d in await _devices(db_session_factory) if d.user_id == owner.id]
    assert owners == []
    # The browser is a new one next time.
    assert (await _attempt(client, PASSWORD)).status_code == 200
    assert client.cookies.get(DEVICE_COOKIE_NAME) != first


async def test_only_the_newest_browsers_are_kept(owner, client, db_session_factory):
    for _ in range(MAX_DEVICES_PER_USER + 2):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as one:
            assert (await _attempt(one, PASSWORD)).status_code == 200

    async with db_session_factory() as db:
        count = await db.scalar(select(func.count()).select_from(TrustedDevice))
    assert count == MAX_DEVICES_PER_USER
