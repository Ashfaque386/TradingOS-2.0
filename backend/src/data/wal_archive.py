"""Postgres's write-ahead log kept outside the database, and the base backups it replays onto, so
the database can be brought back to any moment, not only to last night's dump.

**What is archived.** With `archive_mode = on` (backend/scripts/container-entrypoint.sh writes it
on every start) Postgres hands each finished 16 MB WAL segment to `scripts/archive-wal.sh`, which
gzips it into the archive volume (`<segment>.gz`) under a temporary name and renames it. Segments
archived before December 2026 are plain; everything here reads both. `archive_timeout = 300`
closes a segment at least every five minutes when anything was written, so at most about five
minutes of changes exist only in the database.

**Base backups.** Each night, after the `pg_dump` (src/data/pg_backup.py), `pg_basebackup` copies
the data directory as compressed tar files with no WAL of its own (`-X none`): the archive supplies
it. Beside the files goes a manifest (where the copy starts and ends in the WAL, checksums, the
schema revision and the audit log's tip when it began). A base backup is restorable to any moment
from its end to the newest archived segment.

**Retention.** Base backups follow the same keep-count and age as the dumps (Settings > Operating
values), never removing the newest complete one, and WAL older than the oldest kept base backup is
removed: nothing could replay it.

**Restoring** is `scripts/restore_pitr.py`: a base backup unpacked into a scratch directory, a
second Postgres replaying the archive to the chosen moment, and checks on the result. It never
touches the live cluster (docs/runbooks/pitr-restore.md says how to swap one in).
"""

import hashlib
import json
import os
import re
import shutil
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.data.pg_backup import PostgresBackupError, _connection_env, _run

logger = structlog.get_logger(__name__)

SEGMENT_BYTES = 16 * 1024 * 1024
SEGMENTS_PER_XLOGID = 0x100000000 // SEGMENT_BYTES
_SEGMENT_NAME = re.compile(r"^[0-9A-F]{24}(\.gz)?$")
GZ_SUFFIX = ".gz"
_BACKUP_HISTORY = re.compile(r"^[0-9A-F]{24}\.[0-9A-F]{8}\.backup$")
BASE_PREFIX = "base-"
PARTIAL_SUFFIX = ".partial"
MANIFEST_NAME = "tradingos-manifest.json"
_ID_FORMAT = "%Y%m%dT%H%M%SZ"
STALE_AFTER = timedelta(minutes=15)


# ---- WAL positions ----


def parse_lsn(lsn: str) -> int:
    """`16/B374D848` -> the byte position it names."""
    high, _, low = lsn.strip().partition("/")
    return (int(high, 16) << 32) | int(low, 16)


def segment_name(timeline: int, lsn: int) -> str:
    """The file name of the WAL segment holding `lsn` on `timeline` (16 MB segments)."""
    segment = lsn // SEGMENT_BYTES
    return f"{timeline:08X}{segment // SEGMENTS_PER_XLOGID:08X}{segment % SEGMENTS_PER_XLOGID:08X}"


def is_segment(name: str) -> bool:
    """A WAL segment's file name, gzipped (`<name>.gz`) or plain."""
    return bool(_SEGMENT_NAME.match(name))


def restore_command(archive: Path | str) -> str:
    """Postgres's restore_command for this archive: a gzipped segment is unpacked, anything else
    (a plain segment from before compression, a timeline history file) is copied."""
    return (
        f"if [ -f {archive}/%f{GZ_SUFFIX} ]; then gzip -dc {archive}/%f{GZ_SUFFIX} > %p; "
        f"else cp {archive}/%f %p; fi"
    )


# ---- is the archive keeping up ----


@dataclass(frozen=True, slots=True)
class ArchiveStatus:
    archive_mode: str
    archived_count: int
    last_archived_wal: str | None
    last_archived_at: datetime | None
    failed_count: int
    last_failed_wal: str | None
    last_failed_at: datetime | None
    # Where Postgres is writing now (an LSN); None when it cannot say (during recovery).
    current_lsn: str | None


async def read_archive_status(db: AsyncSession) -> ArchiveStatus:
    mode = str((await db.execute(text("SHOW archive_mode"))).scalar_one())
    row = (
        await db.execute(
            text(
                "SELECT archived_count, last_archived_wal, last_archived_time, failed_count, "
                "last_failed_wal, last_failed_time FROM pg_stat_archiver"
            )
        )
    ).one()
    current: str | None
    try:
        current = (await db.execute(text("SELECT pg_current_wal_lsn()::text"))).scalar_one()
    except Exception:  # noqa: BLE001 - a server in recovery cannot say
        await db.rollback()
        current = None
    return ArchiveStatus(
        archive_mode=mode,
        archived_count=int(row[0] or 0),
        last_archived_wal=row[1],
        last_archived_at=row[2],
        failed_count=int(row[3] or 0),
        last_failed_wal=row[4],
        last_failed_at=row[5],
        current_lsn=str(current) if current else None,
    )


def segment_end(name: str) -> int:
    """The LSN just past the end of the WAL segment with this file name."""
    number = int(name[8:16], 16) * SEGMENTS_PER_XLOGID + int(name[16:24], 16)
    return (number + 1) * SEGMENT_BYTES


# Bytes Postgres writes at the start of a fresh segment (its page header) with nothing in it yet.
_EMPTY_SEGMENT_SLACK = 8192


def bytes_waiting(status: ArchiveStatus) -> int | None:
    """How much WAL has been written past the end of the last archived segment: changes the archive
    does not have yet. None when it cannot be told."""
    if status.current_lsn is None or status.last_archived_wal is None:
        return None
    if not is_segment(status.last_archived_wal[:24]):
        return None
    return max(0, parse_lsn(status.current_lsn) - segment_end(status.last_archived_wal[:24]))


def archive_problem(
    status: ArchiveStatus, now: datetime, *, stale_after: timedelta = STALE_AFTER
) -> str | None:
    """Why the archive is not keeping up, or None. An idle database archives nothing and that is
    fine: "stale" needs changes written since the last archived segment ended. (Right after a
    segment is archived Postgres is already in the next one, so "a newer segment" alone is not it.)
    """
    if status.archive_mode != "on":
        return (
            f"WAL archiving is off in Postgres (archive_mode is {status.archive_mode}), so the "
            "database can only be restored to its last nightly backup. Restart the backend "
            "container: its entrypoint turns archiving on."
        )
    if status.last_failed_at is not None and (
        status.last_archived_at is None or status.last_failed_at > status.last_archived_at
    ):
        return (
            f"Postgres could not archive WAL segment {status.last_failed_wal} "
            f"({status.failed_count} failed attempts so far). Changes since the last archived "
            "segment exist only in the database. Check the archive volume (space, permissions) "
            "and the Postgres log."
        )
    waiting = bytes_waiting(status)
    if status.last_archived_at is not None and waiting is not None:
        age = now - status.last_archived_at
        if age > stale_after and waiting > _EMPTY_SEGMENT_SLACK:
            minutes = int(age.total_seconds() // 60)
            return (
                f"Nothing has been archived for {minutes} minutes although {waiting // 1024} KB "
                f"of changes are waiting (the last segment archived is "
                f"{status.last_archived_wal}). Check the Postgres log for the archive command."
            )
    return None


# ---- base backups ----


@dataclass(frozen=True, slots=True)
class BaseBackupManifest:
    backup_id: str
    started_at: str
    finished_at: str
    timeline: int
    start_lsn: str
    end_lsn: str
    start_wal: str
    end_wal: str
    files: dict[str, dict[str, Any]]
    alembic_revision: str | None
    audit_tip_sequence: int | None
    audit_tip_hash: str | None
    server_version: str


@dataclass(frozen=True, slots=True)
class BaseBackupInfo:
    backup_id: str
    status: str  # ok | incomplete
    path: Path
    started_at: datetime
    finished_at: datetime | None = None
    size_bytes: int = 0
    start_wal: str | None = None
    end_wal: str | None = None
    note: str | None = None
    manifest: BaseBackupManifest | None = field(default=None, repr=False)


def _id_time(backup_id: str) -> datetime:
    return datetime.strptime(backup_id, _ID_FORMAT).replace(tzinfo=UTC)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def wal_range(backup_manifest: dict[str, Any]) -> tuple[int, str, str]:
    """(timeline, start LSN, end LSN) from pg_basebackup's own `backup_manifest`."""
    ranges = backup_manifest.get("WAL-Ranges") or []
    if not ranges:
        raise PostgresBackupError("pg_basebackup's backup_manifest names no WAL range")
    first, last = ranges[0], ranges[-1]
    return int(first["Timeline"]), str(first["Start-LSN"]), str(last["End-LSN"])


def list_base_backups(root: Path) -> list[BaseBackupInfo]:
    """Newest first. A directory with no readable manifest is reported as incomplete."""
    if not root.is_dir():
        return []
    found: list[BaseBackupInfo] = []
    for entry in root.iterdir():
        if not entry.is_dir() or not entry.name.startswith(BASE_PREFIX):
            continue
        backup_id = entry.name.removeprefix(BASE_PREFIX).removesuffix(PARTIAL_SUFFIX)
        try:
            started = _id_time(backup_id)
        except ValueError:
            continue
        size = sum(f.stat().st_size for f in entry.iterdir() if f.is_file())
        if entry.name.endswith(PARTIAL_SUFFIX):
            found.append(
                BaseBackupInfo(
                    backup_id, "incomplete", entry, started, size_bytes=size, note="did not finish"
                )
            )
            continue
        try:
            raw = json.loads((entry / MANIFEST_NAME).read_text(encoding="utf-8"))
            manifest = BaseBackupManifest(**raw)
        except (OSError, ValueError, TypeError) as exc:
            found.append(
                BaseBackupInfo(
                    backup_id,
                    "incomplete",
                    entry,
                    started,
                    size_bytes=size,
                    note=f"no readable manifest: {type(exc).__name__}",
                )
            )
            continue
        found.append(
            BaseBackupInfo(
                backup_id,
                "ok",
                entry,
                started,
                finished_at=datetime.fromisoformat(manifest.finished_at),
                size_bytes=size,
                start_wal=manifest.start_wal,
                end_wal=manifest.end_wal,
                manifest=manifest,
            )
        )
    return sorted(found, key=lambda info: info.started_at, reverse=True)


async def _facts(db: AsyncSession) -> tuple[str | None, int | None, str | None, str]:
    revision: str | None = None
    if (await db.execute(text("SELECT to_regclass('public.alembic_version')"))).scalar_one():
        revision = (await db.execute(text("SELECT version_num FROM alembic_version"))).scalar()
    tip = (
        await db.execute(
            text("SELECT sequence, hash FROM audit_log ORDER BY sequence DESC LIMIT 1")
        )
    ).first()
    server = str((await db.execute(text("SHOW server_version"))).scalar_one())
    return revision, int(tip[0]) if tip else None, str(tip[1]) if tip else None, server


async def create_base_backup(
    session_factory: async_sessionmaker[AsyncSession],
    root: Path,
    *,
    replication_url: str,
    timeout_seconds: float,
    now: datetime | None = None,
) -> BaseBackupManifest:
    """Takes one base backup into `root/base-<id>/`. The directory carries `.partial` until the
    files are checksummed and the manifest is written, so an interrupted run is never mistaken
    for a backup."""
    started = (now or datetime.now(UTC)).replace(microsecond=0)
    backup_id = started.strftime(_ID_FORMAT)
    root.mkdir(parents=True, exist_ok=True)
    partial = root / f"{BASE_PREFIX}{backup_id}{PARTIAL_SUFFIX}"
    final = root / f"{BASE_PREFIX}{backup_id}"
    if partial.exists():
        shutil.rmtree(partial)
    async with session_factory() as db:
        revision, tip_sequence, tip_hash, server = await _facts(db)
    env = _connection_env(replication_url)
    try:
        await _run(
            [
                "pg_basebackup",
                "--pgdata",
                str(partial),
                "--format=tar",
                "--gzip",
                "--wal-method=none",
                "--checkpoint=fast",
                "--no-password",
            ],
            env=env,
            timeout=timeout_seconds,
            what="base backup",
        )
        raw = json.loads((partial / "backup_manifest").read_text(encoding="utf-8"))
        timeline, start_lsn, end_lsn = wal_range(raw)
        files = {
            f.name: {"sha256": _sha256(f), "size_bytes": f.stat().st_size}
            for f in sorted(partial.iterdir())
            if f.is_file()
        }
        manifest = BaseBackupManifest(
            backup_id=backup_id,
            started_at=started.isoformat(),
            finished_at=datetime.now(UTC).replace(microsecond=0).isoformat(),
            timeline=timeline,
            start_lsn=start_lsn,
            end_lsn=end_lsn,
            start_wal=segment_name(timeline, parse_lsn(start_lsn)),
            end_wal=segment_name(timeline, parse_lsn(end_lsn)),
            files=files,
            alembic_revision=revision,
            audit_tip_sequence=tip_sequence,
            audit_tip_hash=tip_hash,
            server_version=server,
        )
        (partial / MANIFEST_NAME).write_text(json.dumps(asdict(manifest), indent=2), "utf-8")
        os.chmod(partial, 0o700)
        os.replace(partial, final)
    except Exception:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    logger.info("pg_basebackup.created", backup_id=backup_id, start_wal=manifest.start_wal)
    return manifest


def verify_base_backup(info: BaseBackupInfo) -> list[str]:
    """What is wrong with a base backup's files, by its manifest; empty when nothing is."""
    if info.manifest is None:
        return [info.note or "no manifest"]
    problems: list[str] = []
    for name, expected in info.manifest.files.items():
        path = info.path / name
        if not path.is_file():
            problems.append(f"{name} is missing")
        elif _sha256(path) != expected["sha256"]:
            problems.append(f"{name} does not match its checksum")
    return problems


def prune_base_backups(root: Path, *, keep_count: int, retention_days: float) -> list[str]:
    """Removes base backups beyond the newest `keep_count` and older than `retention_days`, and
    interrupted ones; the newest complete one always stays. Returns the ids removed."""
    backups = list_base_backups(root)
    complete = [b for b in backups if b.status == "ok"]
    newest = complete[0].backup_id if complete else None
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    removed: list[str] = []
    for index, info in enumerate(complete):
        if info.backup_id == newest:
            continue
        if index >= keep_count or info.started_at < cutoff:
            shutil.rmtree(info.path, ignore_errors=True)
            removed.append(info.backup_id)
    for info in backups:
        if info.status != "ok" and info.started_at < datetime.now(UTC) - timedelta(hours=24):
            shutil.rmtree(info.path, ignore_errors=True)
            removed.append(info.backup_id)
    return removed


def prune_wal(archive: Path, oldest_needed: str) -> list[str]:
    """Removes archived segments (and backup history files) before `oldest_needed`, the first
    segment of the oldest base backup kept. Timeline history files always stay."""
    if not archive.is_dir():
        return []
    removed: list[str] = []
    for entry in archive.iterdir():
        name = entry.name
        if not entry.is_file():
            continue
        if (is_segment(name) or _BACKUP_HISTORY.match(name)) and name[:24] < oldest_needed:
            entry.unlink()
            removed.append(name)
    return sorted(removed)


@dataclass(frozen=True, slots=True)
class ArchiveSpan:
    segments: int
    oldest: str | None
    newest: str | None
    newest_at: datetime | None
    size_bytes: int


def archive_span(archive: Path) -> ArchiveSpan:
    """What the archive holds: how many segments, the oldest and newest, when the newest came."""
    if not archive.is_dir():
        return ArchiveSpan(0, None, None, None, 0)
    segments = [e for e in archive.iterdir() if e.is_file() and is_segment(e.name)]
    if not segments:
        return ArchiveSpan(0, None, None, None, 0)
    segments.sort(key=lambda e: e.name)
    newest = segments[-1]
    return ArchiveSpan(
        segments=len(segments),
        oldest=segments[0].name[:24],
        newest=newest.name[:24],
        newest_at=datetime.fromtimestamp(newest.stat().st_mtime, UTC),
        size_bytes=sum(e.stat().st_size for e in segments),
    )


def choose_base_backup(backups: list[BaseBackupInfo], target: datetime) -> BaseBackupInfo | None:
    """The newest complete base backup that had finished by `target`: the one to replay from."""
    for info in backups:  # newest first
        if info.status == "ok" and info.finished_at is not None and info.finished_at <= target:
            return info
    return None


# ---- checking a point-in-time restore ----


@dataclass(frozen=True, slots=True)
class PointInTimeVerification:
    ok: bool
    problems: tuple[str, ...] = ()
    lines: tuple[str, ...] = ()


async def verify_point_in_time(
    restored_url: str, *, target: datetime, live_url: str | None
) -> PointInTimeVerification:
    """Checks a database restored to `target`: its audit chain verifies and is append-only, it
    holds nothing audited after `target`, and its newest audit entry is the live database's entry at
    the same sequence (the restore is the beginning of the live history, not another one)."""
    from sqlalchemy.ext.asyncio import create_async_engine

    from src.audit.service import verify_db_chain

    problems: list[str] = []
    lines: list[str] = []
    engine = create_async_engine(restored_url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            revision, tip_sequence, tip_hash, _ = await _facts(db)
            lines.append(f"Schema revision: {revision or 'none recorded'}")
            chain = await verify_db_chain(db)
            if chain.valid:
                lines.append(f"Audit chain: {chain.entries_checked} entries verify")
            else:
                problems.append(f"the audit chain does not verify: {chain.reason}")
            trigger = (
                await db.execute(
                    text("SELECT 1 FROM pg_trigger WHERE tgname = 'audit_log_append_only'")
                )
            ).first()
            if trigger is None:
                problems.append("the audit log's append-only trigger is missing")
            newest_at: datetime | None = (
                await db.execute(text("SELECT max(created_at) FROM audit_log"))
            ).scalar_one()
            if newest_at is not None:
                lines.append(f"Newest audit entry: #{tip_sequence} at {newest_at.isoformat()}")
                if newest_at > target:
                    problems.append(
                        f"it holds an audit entry from {newest_at.isoformat()}, after the moment "
                        "asked for"
                    )
    finally:
        await engine.dispose()

    if live_url is not None and tip_sequence is not None:
        live = create_async_engine(live_url)
        try:
            async with async_sessionmaker(live, expire_on_commit=False)() as db:
                live_hash = (
                    await db.execute(
                        text("SELECT hash FROM audit_log WHERE sequence = :s"), {"s": tip_sequence}
                    )
                ).scalar()
        finally:
            await live.dispose()
        if live_hash is None:
            problems.append(f"the live database has no audit entry #{tip_sequence}")
        elif live_hash != tip_hash:
            problems.append(f"audit entry #{tip_sequence} differs from the live database's")
        else:
            lines.append(f"Live database has the same audit entry #{tip_sequence}")
    return PointInTimeVerification(not problems, tuple(problems), tuple(lines))
