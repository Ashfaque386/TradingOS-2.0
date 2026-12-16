"""WAL archiving and base backups (src/data/wal_archive.py), as far as they can be checked without a
Postgres of the test's own: WAL positions and names, when the archive counts as not keeping up,
base backups on disk and their retention, which WAL may go, which base backup a restore starts
from, and the backup job's handling of a base backup that fails.

The archive command, pg_basebackup and a real point-in-time restore were run end to end in a
throwaway container built from the backend image (docs/runbooks/pitr-restore.md).
"""

import gzip
import json
import os
import subprocess
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from src.core.config import get_settings
from src.data import wal_archive
from src.data.wal_archive import (
    MANIFEST_NAME,
    ArchiveStatus,
    BaseBackupManifest,
    archive_problem,
    archive_span,
    bytes_waiting,
    choose_base_backup,
    list_base_backups,
    parse_lsn,
    prune_base_backups,
    prune_wal,
    restore_command,
    segment_end,
    segment_name,
    verify_base_backup,
    wal_range,
)
from src.models.engine_alert_event import EngineAlertEvent
from src.orchestration import backup_scheduler
from src.orchestration.backup_scheduler import (
    BACKUP_ALERT_PREFIX,
    WAL_ALERT_PREFIX,
    check_wal_archive,
)

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
SEG_1 = "000000010000000000000002"


def test_a_wal_position_names_its_segment():
    assert parse_lsn("0/2000028") == 0x2000028
    assert segment_name(1, parse_lsn("0/2000028")) == SEG_1
    assert segment_name(1, parse_lsn("16/B374D848")) == "0000000100000016000000B3"
    assert segment_name(2, parse_lsn("16/FFFFFFFF")) == "0000000200000016000000FF"
    assert segment_end(SEG_1) == 0x3000000
    assert segment_end("0000000100000016000000FF") == parse_lsn("17/0")


def test_pg_basebackups_own_manifest_gives_the_wal_range():
    manifest = {"WAL-Ranges": [{"Timeline": 1, "Start-LSN": "0/2000028", "End-LSN": "0/2000100"}]}
    assert wal_range(manifest) == (1, "0/2000028", "0/2000100")


def _status(**over) -> ArchiveStatus:
    base = ArchiveStatus(
        archive_mode="on",
        archived_count=10,
        last_archived_wal=SEG_1,
        last_archived_at=NOW - timedelta(minutes=2),
        failed_count=0,
        last_failed_wal=None,
        last_failed_at=None,
        current_lsn="0/3000028",  # the next segment, nothing in it yet
    )
    return replace(base, **over)


def test_an_archive_keeping_up_is_fine():
    assert archive_problem(_status(), NOW) is None


def test_an_idle_database_archives_nothing_and_that_is_fine():
    """Right after a segment is archived Postgres is in the next one; with no changes since,
    however long ago that was, nothing is waiting."""
    idle = _status(last_archived_at=NOW - timedelta(hours=6))

    assert bytes_waiting(idle) == 0x28
    assert archive_problem(idle, NOW) is None


def test_changes_waiting_long_after_the_last_archive_are_a_problem():
    stuck = _status(last_archived_at=NOW - timedelta(minutes=40), current_lsn="0/3400000")

    problem = archive_problem(stuck, NOW)

    assert problem is not None and "40 minutes" in problem and "4096 KB" in problem
    # The same changes, archived recently: the next segment just has not closed yet.
    assert archive_problem(replace(stuck, last_archived_at=NOW - timedelta(minutes=3)), NOW) is None


def test_archiving_off_or_failing_is_a_problem():
    off = archive_problem(_status(archive_mode="off"), NOW)
    failing = archive_problem(
        _status(failed_count=3, last_failed_wal="000000010000000000000003", last_failed_at=NOW),
        NOW,
    )

    assert off is not None and "archive_mode is off" in off
    assert failing is not None and "000000010000000000000003" in failing and "3 failed" in failing
    # A failure that a later success has followed is over.
    recovered = _status(
        failed_count=3, last_failed_at=NOW - timedelta(minutes=10), last_archived_at=NOW
    )
    assert archive_problem(recovered, NOW) is None


def _base_backup(root: Path, backup_id: str, *, start_wal: str, finished: datetime) -> Path:
    folder = root / f"base-{backup_id}"
    folder.mkdir(parents=True)
    (folder / "base.tar.gz").write_bytes(b"data " + backup_id.encode())
    manifest = BaseBackupManifest(
        backup_id=backup_id,
        started_at=(finished - timedelta(minutes=1)).isoformat(),
        finished_at=finished.isoformat(),
        timeline=1,
        start_lsn="0/2000028",
        end_lsn="0/2000100",
        start_wal=start_wal,
        end_wal=start_wal,
        files={
            "base.tar.gz": {
                "sha256": wal_archive._sha256(folder / "base.tar.gz"),
                "size_bytes": (folder / "base.tar.gz").stat().st_size,
            }
        },
        alembic_revision="b3e8f1a6c2d4",
        audit_tip_sequence=1,
        audit_tip_hash="h",
        server_version="16.6",
    )
    (folder / MANIFEST_NAME).write_text(json.dumps(asdict(manifest)), encoding="utf-8")
    return folder


def _three(root: Path) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    for days, seg in (
        (3, "0000000100000000000000A0"),
        (2, "0000000100000000000000B0"),
        (1, "0000000100000000000000C0"),
    ):
        moment = now - timedelta(days=days)
        _base_backup(root, moment.strftime("%Y%m%dT%H%M%SZ"), start_wal=seg, finished=moment)


def test_base_backups_are_listed_newest_first_and_an_unfinished_one_is_no_backup(tmp_path):
    _three(tmp_path)
    (tmp_path / "base-20261201T000000Z.partial").mkdir()

    found = list_base_backups(tmp_path)

    assert [b.status for b in found][:3] == ["ok", "ok", "ok"]
    assert found[0].start_wal == "0000000100000000000000C0"
    assert [b for b in found if b.status == "incomplete"][0].note == "did not finish"
    assert verify_base_backup(found[0]) == []
    (found[0].path / "base.tar.gz").write_bytes(b"tampered")
    assert verify_base_backup(found[0]) == ["base.tar.gz does not match its checksum"]


def test_retention_keeps_the_newest_and_wal_goes_only_before_the_oldest_kept(tmp_path):
    base, archive = tmp_path / "base", tmp_path / "wal"
    _three(base)
    archive.mkdir()
    for name in (
        "00000001000000000000009F",
        "0000000100000000000000A0",
        "0000000100000000000000AF.00000028.backup",
        "0000000100000000000000B0",
        "0000000100000000000000C1",
        "00000002.history",
    ):
        (archive / name).write_bytes(b"x")

    removed = prune_base_backups(base, keep_count=2, retention_days=30)
    kept = [b for b in list_base_backups(base) if b.status == "ok"]
    gone = prune_wal(archive, min(b.start_wal for b in kept if b.start_wal))

    assert len(removed) == 1 and len(kept) == 2
    assert gone == [
        "00000001000000000000009F",
        "0000000100000000000000A0",
        "0000000100000000000000AF.00000028.backup",
    ]
    assert sorted(p.name for p in archive.iterdir()) == [
        "0000000100000000000000B0",
        "0000000100000000000000C1",
        "00000002.history",
    ]
    span = archive_span(archive)
    assert (span.segments, span.oldest, span.newest) == (
        2,
        "0000000100000000000000B0",
        "0000000100000000000000C1",
    )


def test_gzipped_segments_are_counted_pruned_and_named_without_the_suffix(tmp_path):
    for name in (
        "00000001000000000000009F",
        "0000000100000000000000A0.gz",
        "0000000100000000000000B0.gz",
        "0000000100000000000000B1.gz.partial",
        "00000002.history",
    ):
        (tmp_path / name).write_bytes(b"x")

    gone = prune_wal(tmp_path, "0000000100000000000000B0")
    span = archive_span(tmp_path)

    assert gone == ["00000001000000000000009F", "0000000100000000000000A0.gz"]
    assert (span.segments, span.oldest, span.newest) == (
        1,
        "0000000100000000000000B0",
        "0000000100000000000000B0",
    )


def test_the_restore_command_unpacks_a_gzipped_segment_or_copies_a_plain_one(tmp_path):
    archive, out = tmp_path / "archive", tmp_path / "out"
    archive.mkdir()
    out.mkdir()
    (archive / "0000000100000000000000B0.gz").write_bytes(gzip.compress(b"zipped segment"))
    (archive / "0000000100000000000000B1").write_bytes(b"plain segment")
    (archive / "00000002.history").write_bytes(b"history")
    command = restore_command(archive)

    for name, expected in (
        ("0000000100000000000000B0", b"zipped segment"),
        ("0000000100000000000000B1", b"plain segment"),
        ("00000002.history", b"history"),
    ):
        target = out / name
        filled = command.replace("%f", name).replace("%p", str(target))
        subprocess.run(["sh", "-c", filled], check=True)  # noqa: S603, S607
        assert target.read_bytes() == expected

    missing = command.replace("%f", "0000000100000000000000C0").replace("%p", str(out / "x"))
    assert subprocess.run(["sh", "-c", missing], capture_output=True).returncode != 0  # noqa: S603, S607


def test_the_archive_script_gzips_segments_and_accepts_the_same_one_twice(tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts" / "archive-wal.sh"
    archive = tmp_path / "archive"
    archive.mkdir()
    segment = tmp_path / "0000000100000000000000B0"
    segment.write_bytes(b"\x00" * 4096 + b"changes")
    history = tmp_path / "00000002.history"
    history.write_bytes(b"history")
    env = {**os.environ, "WAL_ARCHIVE_DIR": str(archive)}

    def archive_it(path: Path) -> int:
        return subprocess.run(  # noqa: S603, S607
            ["sh", str(script), str(path), path.name], env=env, capture_output=True
        ).returncode

    assert archive_it(segment) == 0
    assert archive_it(history) == 0
    assert archive_it(segment) == 0  # Postgres retrying the same segment
    assert sorted(p.name for p in archive.iterdir()) == [
        "0000000100000000000000B0.gz",
        "00000002.history",
    ]
    assert gzip.decompress((archive / "0000000100000000000000B0.gz").read_bytes()) == (
        segment.read_bytes()
    )

    segment.write_bytes(b"different")
    assert archive_it(segment) != 0


def test_the_newest_base_backup_is_never_removed(tmp_path):
    _three(tmp_path)

    prune_base_backups(tmp_path, keep_count=1, retention_days=0)

    assert len([b for b in list_base_backups(tmp_path) if b.status == "ok"]) == 1


def test_a_restore_starts_from_the_newest_base_backup_finished_by_then(tmp_path):
    _three(tmp_path)
    backups = list_base_backups(tmp_path)
    newest, middle, oldest = backups

    assert choose_base_backup(backups, datetime.now(UTC)) == newest
    assert choose_base_backup(backups, middle.finished_at + timedelta(hours=1)) == middle
    assert choose_base_backup(backups, oldest.finished_at - timedelta(seconds=1)) is None


# ---- the scheduler ----


async def _open(db_session_factory) -> dict[str, str]:
    async with db_session_factory() as db:
        rows = (await db.execute(select(EngineAlertEvent))).scalars().all()
    return {row.key: row.title for row in rows if row.resolved_at is None}


async def test_the_archive_check_opens_an_alert_and_closes_it(db_session_factory, monkeypatch):
    statuses = iter([_status(archive_mode="off"), _status()])

    async def fake_status(db):
        return next(statuses)

    monkeypatch.setattr(backup_scheduler, "read_archive_status", fake_status)

    assert await check_wal_archive(db_session_factory, now=NOW) is not None
    assert await _open(db_session_factory) == {
        f"{WAL_ALERT_PREFIX}:problem": "WAL archiving is not keeping up"
    }
    assert await check_wal_archive(db_session_factory, now=NOW) is None
    assert await _open(db_session_factory) == {}


async def test_the_real_test_database_is_read(db_session_factory):
    """The status query runs against a real Postgres (the test one does not archive)."""
    async with db_session_factory() as db:
        status = await wal_archive.read_archive_status(db)

    assert status.archive_mode in {"on", "off", "always"}
    assert status.current_lsn is not None


async def test_a_failed_base_backup_is_its_own_alert_and_the_dump_still_counts(
    db_session_factory, monkeypatch, tmp_path
):
    async def fake_dump(session_factory, root, *, database_url, timeout_seconds):
        return "manifest"

    async def failing_base(*args, **kwargs):
        raise RuntimeError("pg_basebackup: could not connect")

    monkeypatch.setattr(backup_scheduler, "create_postgres_backup", fake_dump)
    monkeypatch.setattr(backup_scheduler, "prune_backups", lambda root, **kw: [])
    monkeypatch.setattr(backup_scheduler, "create_base_backup", failing_base)
    monkeypatch.setattr(get_settings(), "wal_archive_path", str(tmp_path / "wal"))

    run = await backup_scheduler.run_postgres_backup(
        db_session_factory, tmp_path, database_url="unused"
    )

    assert run.manifest == "manifest"
    assert await _open(db_session_factory) == {
        f"{BACKUP_ALERT_PREFIX}:base_failed": "The nightly base backup failed"
    }


@pytest.mark.parametrize("archiving", [False, True])
async def test_the_archive_check_runs_only_where_archiving_is_configured(
    db_session_factory, monkeypatch, tmp_path, archiving
):
    monkeypatch.setattr(
        get_settings(), "wal_archive_path", str(tmp_path / "wal") if archiving else ""
    )
    scheduler = backup_scheduler.start_backup_scheduler(
        db_session_factory, root=tmp_path, database_url="unused"
    )
    try:
        has_check = scheduler.get_job(backup_scheduler.WAL_ARCHIVE_CHECK_JOB_ID) is not None
    finally:
        scheduler.shutdown(wait=False)

    assert has_check is archiving
