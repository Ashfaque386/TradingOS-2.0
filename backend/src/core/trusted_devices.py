"""A browser that has signed in to an account before gets a lockout of its own.

The account lock (src.core.login_lockout) stops guessing at one account, but it lets anyone who
knows the email address lock its owner out. After a successful sign-in the browser is given a
random device token in an HttpOnly cookie (OWASP's "device cookie"); the server keeps only its
SHA-256 (`trusted_devices`). A later attempt that presents a token belonging to that account is
judged on that browser's own failures, not the account's. Without one -- a new browser, or someone
who only knows the address -- the account's count applies as before. A token that is unknown, or
belongs to another account, counts as no token.

The token is not a credential: the password is still checked every time. It ends when the user's
sessions are revoked by an administrator, and the newest few per account are kept.
"""

import hashlib
import secrets
import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from src.core.config import get_settings
from src.core.login_lockout import SignInState
from src.core.web_session import REFRESH_COOKIE_PATH, cookie_is_secure
from src.models.trusted_device import TrustedDevice

DEVICE_COOKIE_NAME = "tradingos_device"
DEVICE_COOKIE_MAX_AGE_SECONDS = 365 * 24 * 3600
MAX_DEVICES_PER_USER = 10


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def find_device(
    db: AsyncSession, user_id: uuid.UUID, token: str | None
) -> TrustedDevice | None:
    """This account's device for the presented token, locked for update; None for no token, an
    unknown one, or one that belongs to another account."""
    if not token:
        return None
    return (
        await db.execute(
            select(TrustedDevice)
            .where(TrustedDevice.token_hash == token_hash(token), TrustedDevice.user_id == user_id)
            .with_for_update()
        )
    ).scalar_one_or_none()


def device_state(device: TrustedDevice) -> SignInState:
    return SignInState(
        device.failed_login_attempts, device.last_failed_login_at, device.locked_until
    )


def store_device_state(device: TrustedDevice, state: SignInState) -> None:
    device.failed_login_attempts = state.failed_attempts
    device.last_failed_login_at = state.last_failed_at
    device.locked_until = state.locked_until


async def remember_device(
    db: AsyncSession, user_id: uuid.UUID, device: TrustedDevice | None, now: datetime
) -> str | None:
    """After a successful sign-in: the known device is stamped, or a new one is made and its token
    returned for the cookie (None when the browser already had one). Keeps the newest few."""
    if device is not None:
        device.last_success_at = now
        return None
    token = secrets.token_urlsafe(32)
    db.add(TrustedDevice(user_id=user_id, token_hash=token_hash(token), last_success_at=now))
    await db.flush()
    keep = (
        select(TrustedDevice.id)
        .where(TrustedDevice.user_id == user_id)
        .order_by(TrustedDevice.last_success_at.desc())
        .limit(MAX_DEVICES_PER_USER)
    )
    await db.execute(
        delete(TrustedDevice).where(
            TrustedDevice.user_id == user_id, TrustedDevice.id.not_in(keep.scalar_subquery())
        )
    )
    return token


async def forget_devices(db: AsyncSession, user_id: uuid.UUID) -> int:
    """Every device of this account (an administrator revoking its sessions). Not committed."""
    result = await db.execute(delete(TrustedDevice).where(TrustedDevice.user_id == user_id))
    return int(getattr(result, "rowcount", 0) or 0)


async def locked_devices(
    db: AsyncSession, user_id: uuid.UUID, now: datetime
) -> list[TrustedDevice]:
    return list(
        (
            await db.execute(
                select(TrustedDevice).where(
                    TrustedDevice.user_id == user_id, TrustedDevice.locked_until > now
                )
            )
        )
        .scalars()
        .all()
    )


def set_device_cookie(response: Response, scope: Mapping[str, Any], token: str) -> None:
    """Sent only to the sign-in routes, never readable by the page."""
    response.set_cookie(
        DEVICE_COOKIE_NAME,
        token,
        max_age=DEVICE_COOKIE_MAX_AGE_SECONDS,
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        secure=cookie_is_secure(scope),
        samesite=get_settings().refresh_cookie_samesite,
    )
