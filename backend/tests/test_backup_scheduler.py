"""The nightly Postgres backup job (src.orchestration.backup_scheduler): what it keeps, and how a
person hears it did not happen.

`create_postgres_backup` is replaced by a fake that writes the same files; the real dump is
exercised in test_pg_backup.py.
"""

import asyncio
import json
import time
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from prometheus_client import REGISTRY
from sqlalchemy import select

from src.core.config import get_settings
from src.data.backup_copy import CopyResult
from src.data.pg_backup import (
    PostgresBackupError,
    PostgresBackupManifest,
    dump_path,
    list_backups,
    manifest_path,
)
from src.models.engine_alert_event import EngineAlertEvent
from src.notifications.types import AlertLevel
from src.orchestration import backup_scheduler, engine_alerts
from src.orchestration.backup_scheduler import (
    BACKUP_ALERT_PREFIX,
    POSTGRES_BACKUP_JOB_ID,
    BackupAlreadyRunningError,
    backup_catch_up,
    backup_gauge_updater,
    backup_is_owed,
    run_postgres_backup,
    run_postgres_backup_job,
    stale_backup_candidates,
    start_backup_scheduler,
    update_backup_gauges,
)
from src.orchestration.engine_alerts import wait_for_announcements
from src.security.key_custody import CUSTODY_ALERT_PREFIX


def _manifest_for(backup_id: str) -> PostgresBackupManifest:
    return PostgresBackupManifest(
        backup_id=backup_id,
        created_at="x",
        dump_file=f"postgres-{backup_id}.dump",
        size_bytes=15,
        sha256="ab" * 32,
        alembic_revision="rev1",
        audit_tip_sequence=7,
        audit_tip_hash="cd" * 32,
        tables={"users": 2},
        toc_entries=40,
        toc_sha256="ef" * 32,
        pg_dump_version="pg_dump (PostgreSQL) 16.3",
        server_version="16.3",
    )


def _write_backup(root: Path, backup_id: str) -> PostgresBackupManifest:
    root.mkdir(parents=True, exist_ok=True)
    manifest = _manifest_for(backup_id)
    dump_path(root, backup_id).write_bytes(b"not a real dump")
    manifest_path(root, backup_id).write_text(
        json.dumps(asdict(manifest)),
        encoding="utf-8",
    )
    return manifest


def _stamp(days_ago: int) -> str:
    moment = datetime.now(UTC) - timedelta(days=days_ago, minutes=1)
    return moment.strftime("%Y%m%dT%H%M%SZ")


@pytest.fixture
def sent(monkeypatch):
    calls = []

    async def fake_notify(level, *, title, body, details=None):
        calls.append((level, title, body, details))
        return []

    monkeypatch.setattr(engine_alerts, "notify", fake_notify)
    return calls


@pytest.fixture(autouse=True)
def _retention(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "postgres_backup_keep_count", 2)
    monkeypatch.setattr(settings, "postgres_backup_retention_days", 3)
    monkeypatch.setattr(settings, "postgres_backup_timeout_seconds", 99.0)


def _make_backups(monkeypatch, fail_with: Exception | None = None, *, delay: float = 0.0):
    """Replaces the dump: makes (or fails to make) a backup file set, and records how it was
    called."""
    calls: list[dict] = []

    async def fake_create(session_factory, root, *, database_url, timeout_seconds):
        calls.append({"root": root, "database_url": database_url, "timeout": timeout_seconds})
        if delay:
            await asyncio.sleep(delay)
        if fail_with is not None:
            raise fail_with
        return _write_backup(root, _stamp(0))

    monkeypatch.setattr(backup_scheduler, "create_postgres_backup", fake_create)
    return calls


async def _events(db_session_factory):
    async with db_session_factory() as db:
        return (
            (await db.execute(select(EngineAlertEvent).order_by(EngineAlertEvent.opened_at)))
            .scalars()
            .all()
        )


async def test_a_run_makes_a_backup_with_the_settings_and_prunes_what_retention_drops(
    db_session_factory, tmp_path, monkeypatch, sent
):
    calls = _make_backups(monkeypatch)
    old = {days: _stamp(days) for days in (5, 6, 7, 8)}  # four old ones; the new one makes five
    for stamp in old.values():
        _write_backup(tmp_path, stamp)

    run = await run_postgres_backup(db_session_factory, tmp_path, database_url="postgresql://x/y")

    assert calls == [{"root": tmp_path, "database_url": "postgresql://x/y", "timeout": 99.0}]
    assert run.manifest.backup_id == list_backups(tmp_path)[0].backup_id
    # the newest 2 are kept (the new one and the 5-day-old); nothing else is under 3 days old
    assert sorted(run.pruned) == sorted([old[6], old[7], old[8]])
    assert [b.backup_id for b in list_backups(tmp_path)] == [run.manifest.backup_id, old[5]]
    assert sent == []
    assert await _events(db_session_factory) == []


async def test_a_failed_backup_opens_a_critical_alert_and_says_so_to_the_caller(
    db_session_factory, tmp_path, monkeypatch, sent
):
    _make_backups(monkeypatch, PostgresBackupError("backup: pg_dump exited with 1: disk full"))

    with pytest.raises(PostgresBackupError, match="disk full"):
        await run_postgres_backup(db_session_factory, tmp_path, database_url="x")
    await wait_for_announcements()

    [event] = await _events(db_session_factory)
    assert (event.key, event.kind, event.severity, event.source) == (
        f"{BACKUP_ALERT_PREFIX}:failed",
        "postgres_backup_failed",
        "critical",
        "event",
    )
    assert event.title == "The Postgres backup failed"
    assert "disk full" in event.detail
    assert event.detail.endswith("there is nothing recent to restore the database from.")
    assert event.resolved_at is None
    assert [(level, title) for level, title, _, _ in sent] == [
        (AlertLevel.ENGINE, "The Postgres backup failed")
    ]


async def test_an_error_that_is_not_ours_is_reported_as_a_failed_backup(
    db_session_factory, tmp_path, monkeypatch, sent
):
    _make_backups(monkeypatch, OSError("no space left on device"))

    with pytest.raises(PostgresBackupError, match="the backup failed: no space left on device"):
        await run_postgres_backup(db_session_factory, tmp_path, database_url="x")

    [event] = await _events(db_session_factory)
    assert "no space left on device" in event.detail


async def test_the_same_failure_two_nights_running_is_one_alert_announced_once(
    db_session_factory, tmp_path, monkeypatch, sent
):
    _make_backups(monkeypatch, PostgresBackupError("backup: disk full"))

    for _ in range(2):
        with pytest.raises(PostgresBackupError):
            await run_postgres_backup(db_session_factory, tmp_path, database_url="x")
        await wait_for_announcements()

    assert len(await _events(db_session_factory)) == 1
    assert len(sent) == 1


async def test_the_next_good_backup_closes_the_alert_with_a_cleared_notice(
    db_session_factory, tmp_path, monkeypatch, sent
):
    _make_backups(monkeypatch, PostgresBackupError("backup: disk full"))
    with pytest.raises(PostgresBackupError):
        await run_postgres_backup(db_session_factory, tmp_path, database_url="x")
    await wait_for_announcements()

    _make_backups(monkeypatch)
    await run_postgres_backup(db_session_factory, tmp_path, database_url="x")
    await wait_for_announcements()

    [event] = await _events(db_session_factory)
    assert event.resolved_at is not None
    assert [title for _, title, _, _ in sent] == [
        "The Postgres backup failed",
        "Cleared: The Postgres backup failed",
    ]


async def test_a_detail_that_is_very_long_is_cut_to_fit(
    db_session_factory, tmp_path, monkeypatch, sent
):
    _make_backups(monkeypatch, PostgresBackupError("x" * 5000))

    with pytest.raises(PostgresBackupError):
        await run_postgres_backup(db_session_factory, tmp_path, database_url="x")

    [event] = await _events(db_session_factory)
    assert len(event.detail) == 2000


async def test_a_second_backup_while_one_is_running_is_refused_and_leaves_the_first_alone(
    db_session_factory, tmp_path, monkeypatch, sent
):
    _make_backups(monkeypatch, delay=0.2)

    first = asyncio.ensure_future(
        run_postgres_backup(db_session_factory, tmp_path, database_url="x")
    )
    await asyncio.sleep(0.05)
    with pytest.raises(BackupAlreadyRunningError, match="a backup is already running"):
        await run_postgres_backup(db_session_factory, tmp_path, database_url="x")
    await first

    assert await _events(db_session_factory) == []  # the refusal is not a failed backup
    again = await run_postgres_backup(db_session_factory, tmp_path, database_url="x")  # free again
    assert again.manifest.backup_id


async def test_a_failure_does_not_leave_the_lock_held(
    db_session_factory, tmp_path, monkeypatch, sent
):
    _make_backups(monkeypatch, PostgresBackupError("backup: disk full"))
    with pytest.raises(PostgresBackupError, match="disk full"):
        await run_postgres_backup(db_session_factory, tmp_path, database_url="x")

    _make_backups(monkeypatch, PostgresBackupError("backup: still full"))
    with pytest.raises(PostgresBackupError, match="still full"):  # not BackupAlreadyRunningError
        await run_postgres_backup(db_session_factory, tmp_path, database_url="x")


async def test_the_job_runs_one_backup_and_lets_a_failure_reach_the_scheduler(
    db_session_factory, tmp_path, monkeypatch, sent
):
    _make_backups(monkeypatch)
    await run_postgres_backup_job(db_session_factory, tmp_path, "x")
    assert len(list_backups(tmp_path)) == 1

    _make_backups(monkeypatch, PostgresBackupError("backup: disk full"))
    with pytest.raises(PostgresBackupError):  # APScheduler records the failed run in its history
        await run_postgres_backup_job(db_session_factory, tmp_path, "x")


async def test_the_schedule_is_every_day_at_the_configured_ist_time(db_session_factory, tmp_path):
    scheduler = start_backup_scheduler(db_session_factory, root=tmp_path, database_url="x")
    try:
        # Beside it run the encryption-key custody check and, where configured, the WAL archive
        # check and the off-machine copy (each tested on its own).
        job = scheduler.get_job(POSTGRES_BACKUP_JOB_ID)
        fields = {f.name: str(f) for f in job.trigger.fields}
        assert (fields["hour"], fields["minute"]) == ("22", "45")
        assert fields["day_of_week"] == "*"  # weekends too: the database changes either way
        assert str(job.trigger.timezone) == "Asia/Kolkata"
        assert job.args == (db_session_factory, tmp_path, "x")
        assert job.next_run_time is not None
    finally:
        scheduler.shutdown(wait=False)


# ---- the gauges Prometheus reads, for a night the job never ran ----


def _sample(name: str, kind: str):
    return REGISTRY.get_sample_value(name, {"kind": kind})


def _lake_backup(root: Path, hours_ago: float) -> None:
    moment = datetime.now(UTC) - timedelta(hours=hours_ago)
    directory = root / moment.strftime("%Y%m%dT%H%M%S%fZ")
    directory.mkdir(parents=True)
    entry = {"relative_path": "a.parquet", "sha256": "11" * 32, "row_count": 1, "size_bytes": 9}
    (directory / "manifest.json").write_text(
        json.dumps({"backup_id": directory.name, "created_at": "x", "files": [entry]}),
        encoding="utf-8",
    )


def _hours_ago(hours: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours)).strftime("%Y%m%dT%H%M%SZ")


def test_the_gauges_say_how_old_the_newest_backup_of_each_kind_is_and_whether_that_is_too_old(
    tmp_path,
):
    _write_backup(tmp_path / "pg", _hours_ago(3))
    _write_backup(tmp_path / "pg", _hours_ago(70))
    _lake_backup(tmp_path / "lake", 50)

    update_backup_gauges(tmp_path / "pg", tmp_path / "lake")

    assert _sample("tradingos_backup_newest_ok_age_seconds", "postgres") == pytest.approx(
        3 * 3600, abs=60
    )
    assert _sample("tradingos_backup_stale", "postgres") == 0
    assert _sample("tradingos_backup_newest_ok_age_seconds", "lake") == pytest.approx(
        50 * 3600, abs=60
    )
    assert _sample("tradingos_backup_stale", "lake") == 1  # over the 36 hours, on its own


def test_the_limit_is_the_setting_not_a_number_in_the_rule(tmp_path, monkeypatch):
    _write_backup(tmp_path / "pg", _hours_ago(10))
    monkeypatch.setattr(get_settings(), "backup_stale_after_hours", 8.0)

    update_backup_gauges(tmp_path / "pg", tmp_path / "lake")

    assert _sample("tradingos_backup_stale", "postgres") == 1


def test_an_unfinished_backup_is_not_the_newest_one(tmp_path):
    _write_backup(tmp_path / "pg", _hours_ago(30))
    dump_path(tmp_path / "pg", _hours_ago(1)).write_bytes(b"half")  # no manifest

    update_backup_gauges(tmp_path / "pg", tmp_path / "lake")

    assert _sample("tradingos_backup_newest_ok_age_seconds", "postgres") == pytest.approx(
        30 * 3600, abs=60
    )


def test_with_no_backup_a_fresh_start_is_not_stale_but_a_long_run_is(tmp_path, monkeypatch):
    update_backup_gauges(tmp_path / "pg", tmp_path / "lake")

    assert _sample("tradingos_backup_newest_ok_age_seconds", "postgres") is None  # nothing to age
    assert _sample("tradingos_backup_stale", "postgres") == 0  # just started: not yet late
    assert _sample("tradingos_backup_stale", "lake") == 0

    monkeypatch.setattr(backup_scheduler, "_STARTED_AT", time.monotonic() - 40 * 3600)
    update_backup_gauges(tmp_path / "pg", tmp_path / "lake")

    assert _sample("tradingos_backup_stale", "postgres") == 1  # up for 40 hours, never backed up
    assert _sample("tradingos_backup_stale", "lake") == 1


def test_a_backup_made_after_a_stale_spell_clears_the_gauge_and_gives_back_an_age(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(backup_scheduler, "_STARTED_AT", time.monotonic() - 40 * 3600)
    update_backup_gauges(tmp_path / "pg", tmp_path / "lake")
    assert _sample("tradingos_backup_stale", "postgres") == 1

    _write_backup(tmp_path / "pg", _hours_ago(0.01))
    update_backup_gauges(tmp_path / "pg", tmp_path / "lake")

    assert _sample("tradingos_backup_stale", "postgres") == 0
    assert _sample("tradingos_backup_newest_ok_age_seconds", "postgres") is not None


async def test_the_updater_sets_the_gauges_on_start_and_survives_a_failed_update(
    tmp_path, monkeypatch
):
    _write_backup(tmp_path / "pg", _hours_ago(2))
    task = backup_gauge_updater(tmp_path / "pg", tmp_path / "lake")
    try:
        await asyncio.sleep(0.3)
    finally:
        task.cancel()
    assert _sample("tradingos_backup_newest_ok_age_seconds", "postgres") == pytest.approx(
        2 * 3600, abs=60
    )

    calls = []

    def failing(*args, **kwargs):
        calls.append(1)
        raise OSError("the volume is not there")

    monkeypatch.setattr(backup_scheduler, "update_backup_gauges", failing)
    monkeypatch.setattr(backup_scheduler, "BACKUP_GAUGE_UPDATE_INTERVAL_SECONDS", 0.01)
    again = backup_gauge_updater(tmp_path / "pg", tmp_path / "lake")
    try:
        await asyncio.sleep(0.3)
    finally:
        again.cancel()
    assert len(calls) >= 2  # it kept going after the first failure


def test_the_gauges_give_back_the_stale_kinds_with_their_hours(tmp_path):
    _write_backup(tmp_path / "pg", _hours_ago(3))
    _lake_backup(tmp_path / "lake", 50)

    stale = update_backup_gauges(tmp_path / "pg", tmp_path / "lake")

    assert list(stale) == ["lake"] and stale["lake"] == pytest.approx(50, abs=0.1)


def test_an_overdue_backup_is_an_alert_of_its_own_kind(monkeypatch):
    monkeypatch.setattr(get_settings(), "backup_stale_after_hours", 36)

    lake, postgres = stale_backup_candidates({"postgres": 40.4, "lake": 66.2})

    assert (postgres.key, postgres.kind, postgres.severity, postgres.title) == (
        "backup:stale:postgres", "postgres_backup_stale", "critical", "No recent database backup",
    )  # fmt: skip
    assert postgres.detail == (
        "The newest good postgres backup is 40 hours old (the limit is 36). Settings > Backups "
        "can take one now."
    )
    assert (lake.key, lake.severity, lake.title) == (
        "backup:stale:lake", "warning", "No recent data lake backup",
    )  # fmt: skip
    assert stale_backup_candidates({}) == []


async def test_the_updater_opens_an_overdue_alert_and_clears_it_after_a_backup(
    db_session_factory, tmp_path, sent
):
    _write_backup(tmp_path / "pg", _hours_ago(2))
    _lake_backup(tmp_path / "lake", 50)
    task = backup_gauge_updater(tmp_path / "pg", tmp_path / "lake", db_session_factory)
    try:
        await asyncio.sleep(0.5)
    finally:
        task.cancel()
    await wait_for_announcements()
    [event] = await _events(db_session_factory)
    assert (event.key, event.severity, event.resolved_at) == (
        "backup:stale:lake", "warning", None,
    )  # fmt: skip

    _lake_backup(tmp_path / "lake", 1)
    again = backup_gauge_updater(tmp_path / "pg", tmp_path / "lake", db_session_factory)
    try:
        await asyncio.sleep(0.5)
    finally:
        again.cancel()
    await wait_for_announcements()
    [event] = await _events(db_session_factory)
    assert event.resolved_at is not None
    assert [title for _, title, _, _ in sent] == [
        "No recent data lake backup", "Cleared: No recent data lake backup",
    ]  # fmt: skip


# ---- making up a night the machine was off ----


def _stamp_hours(hours_ago: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours_ago)).strftime("%Y%m%dT%H%M%SZ")


def test_a_backup_is_owed_only_when_the_newest_good_one_is_more_than_a_day_old(tmp_path):
    now = datetime.now(UTC)
    assert backup_is_owed(tmp_path / "none-yet", now) is False  # a fresh install owes nothing

    _write_backup(tmp_path, _stamp_hours(23))
    assert backup_is_owed(tmp_path, now) is False  # last night's: tonight's run is still ahead

    old = tmp_path / "old"
    _write_backup(old, _stamp_hours(4 * 24))
    assert backup_is_owed(old, now) is True


def test_an_unfinished_newer_backup_does_not_settle_what_is_owed(tmp_path):
    _write_backup(tmp_path, _stamp_hours(3 * 24))
    dump_path(tmp_path, _stamp_hours(1)).write_bytes(b"a dump with no manifest")

    assert backup_is_owed(tmp_path, datetime.now(UTC)) is True


async def test_after_start_a_missed_night_is_made_up_with_one_backup(
    db_session_factory, tmp_path, monkeypatch, sent
):
    calls = _make_backups(monkeypatch)
    _write_backup(tmp_path, _stamp_hours(4 * 24))

    await backup_catch_up(db_session_factory, tmp_path, database_url="x", delay_seconds=0)

    assert len(calls) == 1
    assert backup_is_owed(tmp_path, datetime.now(UTC)) is False


@pytest.mark.parametrize("newest_hours_ago", [None, 2.0])
async def test_nothing_is_made_when_nothing_is_owed(
    db_session_factory, tmp_path, monkeypatch, newest_hours_ago
):
    calls = _make_backups(monkeypatch)
    if newest_hours_ago is not None:
        _write_backup(tmp_path, _stamp_hours(newest_hours_ago))

    await backup_catch_up(db_session_factory, tmp_path, database_url="x", delay_seconds=0)

    assert calls == []


async def test_a_failed_catch_up_is_an_alert_and_never_an_error_at_startup(
    db_session_factory, tmp_path, monkeypatch, sent
):
    _make_backups(monkeypatch, fail_with=PostgresBackupError("pg_dump exited with 1"))
    _write_backup(tmp_path, _stamp_hours(4 * 24))

    await backup_catch_up(db_session_factory, tmp_path, database_url="x", delay_seconds=0)

    async with db_session_factory() as db:
        [alert] = (await db.execute(select(EngineAlertEvent))).scalars().all()
    assert alert.key == f"{BACKUP_ALERT_PREFIX}:failed" and alert.severity == "critical"


async def test_a_backup_already_running_is_left_to_finish(
    db_session_factory, tmp_path, monkeypatch
):
    calls = _make_backups(monkeypatch, delay=0.2)
    _write_backup(tmp_path, _stamp_hours(4 * 24))
    by_hand = asyncio.create_task(
        run_postgres_backup(db_session_factory, tmp_path, database_url="x")
    )
    await asyncio.sleep(0.05)

    await backup_catch_up(db_session_factory, tmp_path, database_url="x", delay_seconds=0)
    await by_hand

    assert len(calls) == 1


# ---- what the nightly run does after the dump, and the jobs beside it ----


async def _open_alerts(db_session_factory) -> dict[str, str]:
    return {e.key: e.severity for e in await _events(db_session_factory) if e.resolved_at is None}


async def test_after_the_dump_a_base_backup_is_taken_and_wal_nothing_can_replay_is_dropped(
    db_session_factory, monkeypatch, tmp_path
):
    _make_backups(monkeypatch)
    wal = tmp_path / "wal"
    monkeypatch.setattr(get_settings(), "wal_archive_path", str(wal))
    taken, pruned_base, pruned_wal = [], [], []

    async def fake_base(session_factory, base_root, *, replication_url, timeout_seconds):
        taken.append((base_root, timeout_seconds))

    def kept(start_wal, status="ok"):
        return SimpleNamespace(status=status, start_wal=start_wal)

    monkeypatch.setattr(backup_scheduler, "create_base_backup", fake_base)
    monkeypatch.setattr(
        backup_scheduler, "prune_base_backups", lambda root, **kw: pruned_base.append(kw)
    )
    monkeypatch.setattr(
        backup_scheduler,
        "list_base_backups",
        lambda root: [
            kept("00000001000000010000000E"),
            kept("00000001000000010000000A"),
            kept("000000010000000100000001", status="incomplete"),  # not one to replay onto
        ],
    )
    monkeypatch.setattr(
        backup_scheduler, "prune_wal", lambda path, oldest: pruned_wal.append((path, oldest)) or []
    )

    await run_postgres_backup(db_session_factory, tmp_path, database_url="x")

    assert taken == [(tmp_path / backup_scheduler.BASE_BACKUP_DIR, 99.0)]
    assert pruned_base == [{"keep_count": 2, "retention_days": 3}]
    # Everything before the oldest base backup that is kept is past replaying onto.
    assert pruned_wal == [(wal, "00000001000000010000000A")]
    assert await _open_alerts(db_session_factory) == {}


async def test_with_no_good_base_backup_kept_no_wal_is_dropped(
    db_session_factory, monkeypatch, tmp_path
):
    _make_backups(monkeypatch)
    monkeypatch.setattr(get_settings(), "wal_archive_path", str(tmp_path / "wal"))

    async def fake_base(*args, **kwargs):
        return None

    monkeypatch.setattr(backup_scheduler, "create_base_backup", fake_base)
    monkeypatch.setattr(backup_scheduler, "list_base_backups", lambda root: [])
    monkeypatch.setattr(
        backup_scheduler, "prune_wal", lambda *a: pytest.fail("WAL pruned with nothing to keep")
    )

    await run_postgres_backup(db_session_factory, tmp_path, database_url="x")

    assert await _open_alerts(db_session_factory) == {}


async def test_a_failed_memory_snapshot_is_a_warning_of_its_own_and_clears_the_next_night(
    db_session_factory, monkeypatch, tmp_path
):
    _make_backups(monkeypatch)
    settings = get_settings()
    monkeypatch.setattr(settings, "wal_archive_path", "")
    monkeypatch.setattr(settings, "qdrant_url", "http://qdrant:6333")
    monkeypatch.setattr(settings, "qdrant_snapshot_keep_count", 4)
    calls = []
    failing = [True]

    async def fake_snapshot(url, root, *, keep_count, api_key):
        calls.append((url, root, keep_count))
        if failing[0]:
            raise RuntimeError("qdrant: connection refused")

    monkeypatch.setattr(backup_scheduler, "snapshot_collections", fake_snapshot)

    run = await run_postgres_backup(db_session_factory, tmp_path, database_url="x")
    assert run.manifest is not None  # the database backup still counts
    assert await _open_alerts(db_session_factory) == {
        f"{BACKUP_ALERT_PREFIX}:qdrant_failed": "warning"
    }

    failing[0] = False
    await run_postgres_backup(db_session_factory, tmp_path, database_url="x")

    assert calls[0] == ("http://qdrant:6333", tmp_path / backup_scheduler.QDRANT_SNAPSHOT_DIR, 4)
    assert await _open_alerts(db_session_factory) == {}


async def test_a_copy_pass_hands_over_every_source_and_the_keep_count(
    db_session_factory, monkeypatch, tmp_path
):
    settings = get_settings()
    dest = tmp_path / "onedrive"
    monkeypatch.setattr(settings, "backup_copy_path", str(dest))
    monkeypatch.setattr(settings, "backup_copy_enabled", "on")
    monkeypatch.setattr(settings, "backup_copy_keep_count", 5)
    monkeypatch.setattr(settings, "wal_archive_path", str(tmp_path / "wal"))
    monkeypatch.setattr(settings, "audit_archive_path", str(tmp_path / "audit"))
    monkeypatch.setattr(settings, "secrets_store_path", str(tmp_path / "secrets" / "x.enc"))
    seen = []

    def fake_copy(target, sources, *, keep_count):
        seen.append((target, sources, keep_count))
        return CopyResult(copied=["postgres/a.dump"], removed=["postgres/old.dump"])

    monkeypatch.setattr(backup_scheduler, "copy_off_machine", fake_copy)

    result = await backup_scheduler.run_backup_copy(db_session_factory, tmp_path / "backups")

    assert result == CopyResult(copied=["postgres/a.dump"], removed=["postgres/old.dump"])
    target, sources, keep_count = seen[0]
    assert (target, keep_count) == (dest, 5)
    assert sources.postgres_root == tmp_path / "backups"
    assert sources.base_root == tmp_path / "backups" / backup_scheduler.BASE_BACKUP_DIR
    assert sources.qdrant_root == tmp_path / "backups" / backup_scheduler.QDRANT_SNAPSHOT_DIR
    assert sources.wal_archive == tmp_path / "wal"
    assert sources.audit_archive == tmp_path / "audit"
    assert sources.secrets_dir == tmp_path / "secrets"
    assert await _open_alerts(db_session_factory) == {}


async def test_the_custody_job_opens_the_alert_while_a_key_is_unconfirmed(
    db_session_factory, monkeypatch
):
    monkeypatch.setattr(get_settings(), "secrets_encryption_key", Fernet.generate_key().decode())

    await backup_scheduler.run_custody_check(db_session_factory)

    opened = await _open_alerts(db_session_factory)
    assert opened and all(key.startswith(CUSTODY_ALERT_PREFIX) for key in opened)


@pytest.mark.parametrize("copy_path", ["", "/copies"])
async def test_the_copy_job_runs_only_where_a_copy_folder_is_set(
    db_session_factory, monkeypatch, tmp_path, copy_path
):
    monkeypatch.setattr(get_settings(), "backup_copy_path", copy_path)
    scheduler = start_backup_scheduler(db_session_factory, root=tmp_path, database_url="x")
    try:
        copy_job = scheduler.get_job(backup_scheduler.BACKUP_COPY_JOB_ID)
        custody_job = scheduler.get_job(backup_scheduler.CUSTODY_CHECK_JOB_ID)
    finally:
        scheduler.shutdown(wait=False)

    assert custody_job is not None  # the key is checked wherever the app runs
    assert (copy_job is not None) is bool(copy_path)
    if copy_job is not None:
        assert copy_job.trigger.interval.total_seconds() == (
            backup_scheduler.BACKUP_COPY_INTERVAL_SECONDS
        )
        assert copy_job.args == (db_session_factory, tmp_path)
