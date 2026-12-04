"""Replacing the key that signs every session.

One function does it, for both callers: an administrator pressing Settings > Security > Rotate
(`POST /system/jwt-signing-key/rotate`) and startup, which replaces a key that must not be trusted
(the public placeholder this repository ships, or one too short to be a key) without waiting for
anyone to press anything. Either way every session ends: access tokens signed with the old key stop
validating on the next request, and every outstanding refresh token is revoked in the same
transaction so none can mint a new access token under the new key. The new key is never returned
or logged.
"""

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

import structlog
from sqlalchemy import CursorResult, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.audit.service import write_audit_entry
from src.core.security import get_signing_key_status, invalidate_signing_key_cache
from src.models.jwt_signing_key import JwtSigningKey
from src.models.refresh_token import RefreshToken

logger = structlog.get_logger(__name__)

ROTATED_ACTION = "system.jwt_signing_key_rotated"
STARTUP_ACTOR = "system:startup"


@dataclass(frozen=True, slots=True)
class SigningKeyRotation:
    rotated_at: datetime
    rotated_by: str
    sessions_revoked: int


async def rotate_signing_key(
    db: AsyncSession, *, actor: str, reason: str | None = None
) -> SigningKeyRotation:
    """Stores a fresh key, revokes every refresh token, audits it, commits, and only then makes this
    process use the new key (a failed commit leaves the old, still-valid key in use)."""
    now = datetime.now(UTC)
    db.add(JwtSigningKey(key=secrets.token_urlsafe(48), created_at=now, created_by=actor))

    revoked_result = await db.execute(
        update(RefreshToken).where(RefreshToken.revoked_at.is_(None)).values(revoked_at=now)
    )
    # An UPDATE's execute() returns a CursorResult at runtime; Result[Any] is only what the
    # signature can say statically.
    revoked = cast(CursorResult[Any], revoked_result).rowcount

    details: dict[str, Any] = {"sessions_revoked": revoked}
    if reason is not None:
        details["reason"] = reason
    await write_audit_entry(
        db, actor=actor, action=ROTATED_ACTION, entity_type="jwt_signing_key", details=details
    )
    await db.commit()
    invalidate_signing_key_cache()
    return SigningKeyRotation(rotated_at=now, rotated_by=actor, sessions_revoked=revoked)


async def rotate_if_signing_key_weak(db: AsyncSession) -> SigningKeyRotation | None:
    """Startup: a stored key anyone could know is replaced at once, and the log says so. Nothing
    happens to a key that is fine."""
    status = await get_signing_key_status(db)
    if status.weakness is None:
        return None
    rotation = await rotate_signing_key(
        db, actor=STARTUP_ACTOR, reason=f"the stored key was weak: {status.weakness}"
    )
    logger.warning(
        "security.jwt_signing_key_rotated_at_startup",
        reason=status.weakness,
        replaced_key_created_by=status.created_by,
        sessions_revoked=rotation.sessions_revoked,
    )
    return rotation
