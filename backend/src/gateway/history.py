"""Removing old Agent Gateway config versions (Settings > Agent Gateway Config > history).

Every apply writes a version (src.gateway.apply), and until 21 Nov 2026 every restart wrote a copy
of an unchanged file too, so the live history had 215 versions of which 194 repeated the one before
them. An administrator may now remove those repeats in one go, or delete one old version. A version
is never changed; the one in force (src.gateway.state) is never removed; and the audit trail keeps
its record of every apply whatever happens here. Removing runs under the same lock as an apply, so
it never races one.
"""

from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.audit.service import write_audit_entry
from src.gateway.state import get_state
from src.models.agent_config_version import AgentConfigVersion


class VersionNotFound(LookupError):
    """No config version has that id."""


class VersionInForce(ValueError):
    """The version asked for is the one the app runs on, so it stays."""


@dataclass(frozen=True, slots=True)
class Removed:
    ids: list[int]


def repeat_ids(rows: list[tuple[int, str]], keep: int | None) -> list[int]:
    """The ids, oldest first, whose text is the same as the version just before them; `keep`
    (the version in force) is never among them. `rows` is (id, text) in id order."""
    out: list[int] = []
    previous: str | None = None
    for version_id, text in rows:
        if text == previous and version_id != keep:
            out.append(version_id)
        previous = text
    return out


async def remove_repeats(db: AsyncSession, *, actor: str) -> Removed:
    """Deletes every version that repeats the one before it; the first of each run stays, so its
    date is the day that config was made, and so does the version in force."""
    from src.gateway.service import _config_lock

    async with _config_lock():
        rows = [
            (int(i), str(t))
            for i, t in (
                await db.execute(
                    select(AgentConfigVersion.id, AgentConfigVersion.raw_content).order_by(
                        AgentConfigVersion.id
                    )
                )
            ).all()
        ]
        ids = repeat_ids(rows, get_state().get_version_id())
        if ids:
            await db.execute(delete(AgentConfigVersion).where(AgentConfigVersion.id.in_(ids)))
            await write_audit_entry(
                db,
                actor=actor,
                action="agent_gateway.config_history_repeats_removed",
                entity_type="agent_config_version",
                details={"removed": len(ids), "first": ids[0], "last": ids[-1]},
            )
        await db.commit()
    return Removed(ids)


async def delete_version(db: AsyncSession, version_id: int, *, actor: str) -> None:
    """Deletes one old version. Not the one in force, and not one that is not there."""
    from src.gateway.service import _config_lock

    async with _config_lock():
        if version_id == get_state().get_version_id():
            raise VersionInForce(
                f"v{version_id} is the configuration in force; roll back to another one first "
                "if it should go."
            )
        row = await db.get(AgentConfigVersion, version_id)
        if row is None:
            raise VersionNotFound(f"No config version {version_id} exists.")
        await db.delete(row)
        await write_audit_entry(
            db,
            actor=actor,
            action="agent_gateway.config_version_deleted",
            entity_type="agent_config_version",
            entity_id=str(version_id),
            details={"source": row.source, "status": row.status.value},
        )
        await db.commit()
