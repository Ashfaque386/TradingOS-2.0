"""Deleting backups by hand, from Settings > Backups.

The nightly job prunes the database backups by the retention settings; the data lake's were never
pruned, so that list only grew. A System Administrator can delete one, or everything older than the
newest few. What stands between a click and having nothing to restore from:

- the newest `PROTECTED` usable backups of each kind are never deleted, whatever is asked;
- a backup that is not finished is not touched for a day: it may be the one being written;
- only ids found in the folder are deleted, so nothing else in it (the base backups the WAL archive
  needs, the recordings) can be named.

The copies in the OneDrive folder are not touched either (src/data/backup_copy.py counts its own).
"""

import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

import structlog

from src.data.backup import LakeBackupInfo, list_lake_backups
from src.data.pg_backup import BackupInfo, dump_path, list_backups, manifest_path

logger = structlog.get_logger(__name__)

Kind = Literal["postgres", "lake"]
AnyBackup = BackupInfo | LakeBackupInfo

PROTECTED = 3
UNFINISHED_LEFT_ALONE = timedelta(hours=24)
_WHAT = {"postgres": "database", "lake": "data lake"}


class DeletionRefused(Exception):
    """A deletion that is not done; `status_code` is the HTTP answer, the message why."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class Deleted:
    ids: list[str]
    freed_bytes: int


def backups_of(kind: Kind, root: Path) -> list[AnyBackup]:
    """Every backup of one kind, newest first."""
    found: Sequence[AnyBackup] = (
        list_backups(root) if kind == "postgres" else list_lake_backups(root)
    )
    return list(found)


def protected_ids(backups: Sequence[AnyBackup]) -> frozenset[str]:
    """The newest `PROTECTED` usable backups (of a newest-first list)."""
    return frozenset([b.backup_id for b in backups if b.status == "ok"][:PROTECTED])


def _may_be_running(backup: AnyBackup, now: datetime) -> bool:
    return backup.status != "ok" and now - backup.created_at < UNFINISHED_LEFT_ALONE


def _delete(kind: Kind, root: Path, backup: AnyBackup) -> None:
    if kind == "postgres":
        # The manifest first: a dump without one is never taken for a backup.
        manifest_path(root, backup.backup_id).unlink(missing_ok=True)
        dump_path(root, backup.backup_id).unlink(missing_ok=True)
    else:
        shutil.rmtree(root / backup.backup_id)


def delete_one(kind: Kind, root: Path, backup_id: str, *, now: datetime | None = None) -> Deleted:
    """Deletes one backup."""
    backups = backups_of(kind, root)
    backup = next((b for b in backups if b.backup_id == backup_id), None)
    if backup is None:
        raise DeletionRefused(404, f"There is no {_WHAT[kind]} backup {backup_id}.")
    if backup_id in protected_ids(backups):
        raise DeletionRefused(
            409, f"The newest {PROTECTED} {_WHAT[kind]} backups are always kept; this is one."
        )
    if _may_be_running(backup, now or datetime.now(UTC)):
        raise DeletionRefused(
            409, "This backup is less than a day old and not finished: it may still be running."
        )
    _delete(kind, root, backup)
    logger.info("backups.deleted", kind=kind, ids=[backup_id])
    return Deleted([backup_id], backup.size_bytes)


def delete_older(kind: Kind, root: Path, *, keep: int, now: datetime | None = None) -> Deleted:
    """Deletes every backup older than the newest `keep` usable ones."""
    if keep < PROTECTED:
        raise DeletionRefused(422, f"Keep at least {PROTECTED} backups.")
    moment = now or datetime.now(UTC)
    backups = backups_of(kind, root)
    usable = [b for b in backups if b.status == "ok"]
    if len(usable) <= keep:
        return Deleted([], 0)
    oldest_kept = usable[keep - 1].backup_id
    going = [b for b in backups if b.backup_id < oldest_kept and not _may_be_running(b, moment)]
    for backup in going:
        _delete(kind, root, backup)
    logger.info("backups.deleted", kind=kind, ids=[b.backup_id for b in going])
    return Deleted([b.backup_id for b in going], sum(b.size_bytes for b in going))
