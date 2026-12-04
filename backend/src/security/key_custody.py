"""Whether the key that seals the credential stores is kept somewhere other than this machine.

`SECRETS_ENCRYPTION_KEY` opens the encrypted broker, LLM and notification stores. It is not in any
backup, on purpose: a backup that held it would hand over every credential with it. So if this
machine is lost and nobody kept the key elsewhere, those credentials are gone whatever is restored.
Nothing in the app can do the keeping; what it can do is ask, once per key, and remember who said
it was done (Settings > Security). Until then an engine alert stays open.

The key is named by a fingerprint, the first 16 hex characters of its SHA-256: enough to tell keys
apart, nothing that helps guess one. A backup's manifest records the fingerprint of the key in use
when it was made, so a restore can tell when it is being paired with a different key.
"""

import hashlib
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import get_settings
from src.models.encryption_key_custody import EncryptionKeyCustody
from src.orchestration.engine_alerts import AlertCandidate, sync_conditions_safely

CUSTODY_ALERT_PREFIX = "custody:key"


def key_fingerprint(key: str | None = None) -> str | None:
    """The fingerprint of `key`, or of the configured key; None when there is none."""
    value = key if key is not None else get_settings().secrets_encryption_key
    if not value:
        return None
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


async def custody_of(db: AsyncSession, fingerprint: str) -> EncryptionKeyCustody | None:
    return (
        await db.execute(
            select(EncryptionKeyCustody).where(EncryptionKeyCustody.fingerprint == fingerprint)
        )
    ).scalar_one_or_none()


async def confirm_custody(db: AsyncSession, fingerprint: str, *, confirmed_by: str) -> None:
    """Records that the key with this fingerprint is kept elsewhere. Not committed."""
    db.add(
        EncryptionKeyCustody(
            fingerprint=fingerprint, confirmed_by=confirmed_by, confirmed_at=datetime.now(UTC)
        )
    )


async def sync_custody_alert(db: AsyncSession) -> None:
    """Keeps one engine alert open while a configured key has not been confirmed as kept elsewhere.
    Commits, never raises."""
    fingerprint = key_fingerprint()
    present: list[AlertCandidate] = []
    if fingerprint is not None and await custody_of(db, fingerprint) is None:
        present.append(
            AlertCandidate(
                key=f"{CUSTODY_ALERT_PREFIX}:{fingerprint}",
                kind="encryption_key_custody",
                severity="warning",
                title="Keep a copy of the encryption key off this machine",
                detail=(
                    "SECRETS_ENCRYPTION_KEY (in .env on this machine) seals the saved broker, LLM "
                    "and notification credentials, and no backup holds it. Store it in a password "
                    "manager, then confirm in Settings > Security. Its fingerprint is "
                    f"{fingerprint}."
                ),
            )
        )
    await sync_conditions_safely(db, source="event", prefix=CUSTODY_ALERT_PREFIX, present=present)
