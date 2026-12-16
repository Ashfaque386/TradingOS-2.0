"""The nightly Postgres backup (src.data.pg_backup), and the way a person hears it did not happen.

One job, every day (weekends too: the database changes whether or not the market is open) at 22:45
IST, after the lake backup at 22:15. It dumps the database, prunes what retention no longer keeps,
and -- the part that matters at 3 a.m. -- tells someone when it fails: a failed backup opens an
engine alert (critical: until the next one succeeds there is nothing recent to restore from), which
closes by itself, with a "cleared" notice, the night a backup goes through.

The same function serves the manual "Back up now" (POST /system/postgres-backup), so what a person
triggers is exactly what the schedule runs. Only one backup runs at a time.
"""

import asyncio
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import structlog
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import get_settings
from src.data.backup import list_lake_backups
from src.data.backup_copy import CopyResult, CopySources, copy_off_machine
from src.data.pg_backup import (
    PostgresBackupError,
    PostgresBackupManifest,
    backup_is_stale,
    create_postgres_backup,
    list_backups,
    prune_backups,
)
from src.data.qdrant_snapshot import snapshot_collections
from src.data.wal_archive import (
    archive_problem,
    create_base_backup,
    list_base_backups,
    prune_base_backups,
    prune_wal,
    read_archive_status,
)
from src.engine.paper_trading.market_hours import IST
from src.observability.correlation import with_job_correlation_id
from src.observability.metrics import (
    backup_newest_ok_age_seconds,
    backup_stale,
    wal_archive_last_archived_age_seconds,
    wal_archive_problem,
)
from src.orchestration.engine_alerts import AlertCandidate, sync_conditions_safely
from src.orchestration.job_schedule import RUN_LATE_IF_MISSED
from src.security.key_custody import sync_custody_alert

logger = structlog.get_logger(__name__)

POSTGRES_BACKUP_JOB_ID = "postgres_backup"
BACKUP_ALERT_PREFIX = "backup:postgres"
BASE_BACKUP_DIR = "base"
WAL_ALERT_PREFIX = "wal:archive"
WAL_ARCHIVE_CHECK_JOB_ID = "wal_archive_check"
WAL_ARCHIVE_CHECK_INTERVAL_SECONDS = 300
QDRANT_SNAPSHOT_DIR = "qdrant"
COPY_ALERT_PREFIX = "backup:copy"
BACKUP_COPY_JOB_ID = "backup_copy"
BACKUP_COPY_INTERVAL_SECONDS = 300
CUSTODY_CHECK_JOB_ID = "encryption_key_custody_check"
CUSTODY_CHECK_INTERVAL_SECONDS = 3600

BACKUP_GAUGE_UPDATE_INTERVAL_SECONDS = 300

_running = False
_STARTED_AT = time.monotonic()


class BackupAlreadyRunningError(PostgresBackupError):
    """A backup is already being made; a second one would only slow it down."""


@dataclass(frozen=True, slots=True)
class BackupRun:
    manifest: PostgresBackupManifest
    pruned: list[str]


async def run_postgres_backup(
    session_factory: async_sessionmaker[AsyncSession], root: Path, *, database_url: str
) -> BackupRun:
    """Makes a backup, prunes by the retention settings, and keeps the engine alert in step with
    the outcome. Raises `PostgresBackupError` (after opening the alert) when it fails."""
    global _running
    if _running:
        raise BackupAlreadyRunningError("a backup is already running")
    _running = True
    settings = get_settings()
    try:
        try:
            manifest = await create_postgres_backup(
                session_factory,
                root,
                database_url=database_url,
                timeout_seconds=settings.postgres_backup_timeout_seconds,
            )
        except Exception as exc:
            logger.exception("pg_backup.failed")
            async with session_factory() as db:
                await sync_conditions_safely(
                    db,
                    source="event",
                    prefix=BACKUP_ALERT_PREFIX,
                    present=[
                        AlertCandidate(
                            key=f"{BACKUP_ALERT_PREFIX}:failed",
                            kind="postgres_backup_failed",
                            severity="critical",
                            title="The Postgres backup failed",
                            detail=(
                                f"{exc} Until a backup succeeds there is nothing recent to restore "
                                "the database from."
                            )[:2000],
                        )
                    ],
                )
            if isinstance(exc, PostgresBackupError):
                raise
            raise PostgresBackupError(f"the backup failed: {exc}") from exc
        pruned = prune_backups(
            root,
            keep_count=settings.postgres_backup_keep_count,
            retention_days=settings.postgres_backup_retention_days,
        )
        present: list[AlertCandidate] = []
        if settings.wal_archive_path:
            base_problem = await _base_backup_and_prune(session_factory, root)
            if base_problem is not None:
                present.append(base_problem)
        if settings.qdrant_url:
            qdrant_problem = await _snapshot_qdrant(root)
            if qdrant_problem is not None:
                present.append(qdrant_problem)
        async with session_factory() as db:
            await sync_conditions_safely(
                db, source="event", prefix=BACKUP_ALERT_PREFIX, present=present
            )
        return BackupRun(manifest=manifest, pruned=pruned)
    finally:
        _running = False


async def _base_backup_and_prune(
    session_factory: async_sessionmaker[AsyncSession], root: Path
) -> AlertCandidate | None:
    """After the dump: a base backup for the WAL archive to replay onto (src/data/wal_archive.py),
    then base backups and WAL nothing could replay any more are removed. The dump already
    succeeded, so a failure here is its own alert, not the backup's."""
    settings = get_settings()
    base_root = root / BASE_BACKUP_DIR
    try:
        await create_base_backup(
            session_factory,
            base_root,
            replication_url=settings.postgres_replication_url,
            timeout_seconds=settings.postgres_backup_timeout_seconds,
        )
    except Exception as exc:  # noqa: BLE001 - reported as an engine alert below
        logger.exception("pg_basebackup.failed")
        return AlertCandidate(
            key=f"{BACKUP_ALERT_PREFIX}:base_failed",
            kind="postgres_base_backup_failed",
            severity="critical",
            title="The nightly base backup failed",
            detail=(
                f"{exc} The dump was made, but the archived WAL has no new base backup to replay "
                "onto, so a restore to a moment after the last good base backup is not possible."
            )[:2000],
        )
    prune_base_backups(
        base_root,
        keep_count=settings.postgres_backup_keep_count,
        retention_days=settings.postgres_backup_retention_days,
    )
    kept = [b for b in list_base_backups(base_root) if b.status == "ok" and b.start_wal]
    if kept:
        oldest = min(b.start_wal for b in kept if b.start_wal)
        removed = prune_wal(Path(settings.wal_archive_path), oldest)
        logger.info("wal_archive.pruned", removed=len(removed), oldest_kept=oldest)
    return None


async def _snapshot_qdrant(root: Path) -> AlertCandidate | None:
    """The agents' memory, snapshotted beside the database backup (src/data/qdrant_snapshot.py)."""
    settings = get_settings()
    try:
        await snapshot_collections(
            settings.qdrant_url,
            root / QDRANT_SNAPSHOT_DIR,
            keep_count=settings.qdrant_snapshot_keep_count,
            api_key=settings.qdrant_api_key,
        )
    except Exception as exc:  # noqa: BLE001 - reported as an engine alert below
        logger.exception("qdrant_snapshot.failed")
        return AlertCandidate(
            key=f"{BACKUP_ALERT_PREFIX}:qdrant_failed",
            kind="qdrant_snapshot_failed",
            severity="warning",
            title="The agent-memory snapshot failed",
            detail=(
                f"{exc} The database was backed up; the agents' memory (Qdrant) was not, tonight."
            )[:2000],
        )
    return None


def copy_sources(root: Path) -> CopySources:
    settings = get_settings()
    return CopySources(
        postgres_root=root,
        base_root=root / BASE_BACKUP_DIR,
        wal_archive=Path(settings.wal_archive_path) if settings.wal_archive_path else None,
        qdrant_root=root / QDRANT_SNAPSHOT_DIR,
        audit_archive=Path(settings.audit_archive_path),
        secrets_dir=Path(settings.secrets_store_path).parent,
    )


async def run_backup_copy(
    session_factory: async_sessionmaker[AsyncSession], root: Path
) -> CopyResult | None:
    """One pass of the off-machine copy (src/data/backup_copy.py), when it is switched on. A pass
    that could not copy something keeps one engine alert open until a pass succeeds."""
    settings = get_settings()
    result: CopyResult | None = None
    present: list[AlertCandidate] = []
    if settings.backup_copy_path and settings.backup_copy_enabled == "on":
        result = await asyncio.to_thread(
            copy_off_machine,
            Path(settings.backup_copy_path),
            copy_sources(root),
            keep_count=settings.backup_copy_keep_count,
        )
        if result.problems:
            present.append(
                AlertCandidate(
                    key=f"{COPY_ALERT_PREFIX}:failed",
                    kind="backup_copy_failed",
                    severity="critical",
                    title="Backups are not being copied off this machine",
                    detail=("; ".join(result.problems))[:2000],
                )
            )
        if result.copied or result.removed:
            logger.info("backup_copy.pass", copied=len(result.copied), removed=len(result.removed))
    async with session_factory() as db:
        await sync_conditions_safely(db, source="event", prefix=COPY_ALERT_PREFIX, present=present)
    return result


async def run_custody_check(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as db:
        await sync_custody_alert(db)


async def run_postgres_backup_job(
    session_factory: async_sessionmaker[AsyncSession], root: Path, database_url: str
) -> None:
    run = await run_postgres_backup(session_factory, root, database_url=database_url)
    logger.info(
        "pg_backup.job_ran",
        backup_id=run.manifest.backup_id,
        size_bytes=run.manifest.size_bytes,
        pruned=run.pruned,
    )


def start_backup_scheduler(
    session_factory: async_sessionmaker[AsyncSession], *, root: Path, database_url: str
) -> AsyncIOScheduler:
    settings = get_settings()
    scheduler = AsyncIOScheduler(timezone=IST)
    scheduler.add_job(
        with_job_correlation_id(POSTGRES_BACKUP_JOB_ID, run_postgres_backup_job),
        CronTrigger(
            hour=settings.postgres_backup_hour_ist,
            minute=settings.postgres_backup_minute_ist,
            timezone=IST,
        ),
        args=[session_factory, root, database_url],
        id=POSTGRES_BACKUP_JOB_ID,
        replace_existing=True,
        **RUN_LATE_IF_MISSED,  # a night the host slept through is backed up when it wakes
    )
    if settings.backup_copy_path:
        scheduler.add_job(
            with_job_correlation_id(BACKUP_COPY_JOB_ID, run_backup_copy),
            IntervalTrigger(seconds=BACKUP_COPY_INTERVAL_SECONDS),
            args=[session_factory, root],
            id=BACKUP_COPY_JOB_ID,
            replace_existing=True,
            next_run_time=datetime.now(UTC),
        )
    scheduler.add_job(
        with_job_correlation_id(CUSTODY_CHECK_JOB_ID, run_custody_check),
        IntervalTrigger(seconds=CUSTODY_CHECK_INTERVAL_SECONDS),
        args=[session_factory],
        id=CUSTODY_CHECK_JOB_ID,
        replace_existing=True,
        next_run_time=datetime.now(UTC),
    )
    if settings.wal_archive_path:
        scheduler.add_job(
            with_job_correlation_id(WAL_ARCHIVE_CHECK_JOB_ID, check_wal_archive),
            IntervalTrigger(seconds=WAL_ARCHIVE_CHECK_INTERVAL_SECONDS),
            args=[session_factory],
            id=WAL_ARCHIVE_CHECK_JOB_ID,
            replace_existing=True,
            next_run_time=datetime.now(UTC),
        )
    scheduler.start()
    return scheduler


async def check_wal_archive(
    session_factory: async_sessionmaker[AsyncSession], *, now: datetime | None = None
) -> str | None:
    """Is Postgres archiving WAL and keeping up? Sets the gauges and keeps one engine alert open
    while it is not. Returns the problem, or None."""
    moment = now or datetime.now(UTC)
    async with session_factory() as db:
        status = await read_archive_status(db)
        problem = archive_problem(status, moment)
        if status.last_archived_at is not None:
            wal_archive_last_archived_age_seconds.set(
                max(0.0, (moment - status.last_archived_at).total_seconds())
            )
        wal_archive_problem.set(1 if problem else 0)
        present = (
            [
                AlertCandidate(
                    key=f"{WAL_ALERT_PREFIX}:problem",
                    kind="wal_archive_problem",
                    severity="critical",
                    title="WAL archiving is not keeping up",
                    detail=problem,
                )
            ]
            if problem
            else []
        )
        await sync_conditions_safely(db, source="event", prefix=WAL_ALERT_PREFIX, present=present)
    return problem


# A night the process was not running at 22:45 IST makes no backup, and APScheduler does not run a
# cron job for a time that passed while it was down. (A night the host slept through while the
# process kept running is covered by the job's own `RUN_LATE_IF_MISSED`.) So, once the app has
# finished starting, a backup more than a day old is made up for. With no backup at all nothing is
# owed: a fresh install makes its first one at the scheduled time (and the end-to-end tests start
# from nothing).
CATCH_UP_JOB_NAME = "postgres_backup_catch_up"
CATCH_UP_DELAY_SECONDS = 120.0
CATCH_UP_AFTER_SECONDS = 24 * 3600 + 300  # a day, and a few minutes for the dump's own length


def backup_is_owed(root: Path, now: datetime) -> bool:
    """Whether a scheduled night was missed: the newest usable backup is more than a day old."""
    newest = next((info for info in list_backups(root) if info.status == "ok"), None)
    if newest is None:
        return False
    return (now - newest.created_at).total_seconds() > CATCH_UP_AFTER_SECONDS


async def _catch_up(
    session_factory: async_sessionmaker[AsyncSession],
    root: Path,
    database_url: str,
    delay_seconds: float,
) -> None:
    await asyncio.sleep(delay_seconds)
    # Judged after the wait, not at boot: a backup made in between (by hand) settles it.
    if not await asyncio.to_thread(backup_is_owed, root, datetime.now(UTC)):
        return
    logger.info("pg_backup.catching_up_a_missed_night")
    try:
        await with_job_correlation_id(CATCH_UP_JOB_NAME, run_postgres_backup_job)(
            session_factory, root, database_url
        )
    except BackupAlreadyRunningError:
        return  # someone pressed "Back up now" first
    except Exception:  # noqa: BLE001 - the failure is already an engine alert; never crash startup
        logger.exception("pg_backup.catch_up_failed")


def backup_catch_up(
    session_factory: async_sessionmaker[AsyncSession],
    root: Path,
    *,
    database_url: str,
    delay_seconds: float = CATCH_UP_DELAY_SECONDS,
) -> asyncio.Task[None]:
    """Starts the one-off check described above; the caller cancels the task at shutdown."""
    return asyncio.create_task(_catch_up(session_factory, root, database_url, delay_seconds))


STALE_ALERT_PREFIX = "backup:stale:"
_STALE_TITLES = {
    "postgres": ("critical", "No recent database backup"),
    "lake": ("warning", "No recent data lake backup"),
}


def update_backup_gauges(
    postgres_root: Path, lake_root: Path, *, now: datetime | None = None
) -> dict[str, float]:
    """Sets the age and staleness gauges for both kinds of backup from what is on disk, and returns
    the stale kinds with how many hours they have gone without one. With no usable backup at all
    the system has gone without one for as long as this process has run, so a fresh install is not
    called stale until it has been up for the limit."""
    moment = now or datetime.now(UTC)
    limit = get_settings().backup_stale_after_hours
    stale: dict[str, float] = {}
    kinds = (("postgres", list_backups(postgres_root)), ("lake", list_lake_backups(lake_root)))
    for kind, infos in kinds:
        newest = next((info for info in infos if info.status == "ok"), None)
        if newest is None:
            try:
                backup_newest_ok_age_seconds.remove(kind)
            except KeyError:  # nothing was ever set for it
                pass
            judged = time.monotonic() - _STARTED_AT
        else:
            judged = max(0.0, (moment - newest.created_at).total_seconds())
            backup_newest_ok_age_seconds.labels(kind).set(judged)
        is_stale = backup_is_stale(judged, limit)
        backup_stale.labels(kind).set(1 if is_stale else 0)
        if is_stale:
            stale[kind] = judged / 3600
    return stale


def stale_backup_candidates(stale: dict[str, float]) -> list[AlertCandidate]:
    """An engine alert per kind of backup that is overdue: the night it never ran (the machine was
    off, the job stopped) raises nothing else, since a failed run raises its own alert."""
    limit = get_settings().backup_stale_after_hours
    candidates = []
    for kind, hours in sorted(stale.items()):
        severity, title = _STALE_TITLES[kind]
        candidates.append(
            AlertCandidate(
                key=f"{STALE_ALERT_PREFIX}{kind}",
                kind=f"{kind}_backup_stale",
                severity=severity,  # type: ignore[arg-type]
                title=title,
                detail=(
                    f"The newest good {kind} backup is {hours:.0f} hours old (the limit is "
                    f"{limit:.0f}). Settings > Backups can take one now."
                ),
            )
        )
    return candidates


async def _backup_gauge_loop(
    postgres_root: Path,
    lake_root: Path,
    session_factory: async_sessionmaker[AsyncSession] | None,
) -> None:
    while True:
        try:
            stale = await asyncio.to_thread(update_backup_gauges, postgres_root, lake_root)
            if session_factory is not None:
                async with session_factory() as db:
                    await sync_conditions_safely(
                        db,
                        source="event",
                        prefix=STALE_ALERT_PREFIX,
                        present=stale_backup_candidates(stale),
                    )
        except Exception:  # noqa: BLE001 - a metrics update must never crash the loop
            logger.exception("pg_backup.gauge_update_failed")
        await asyncio.sleep(BACKUP_GAUGE_UPDATE_INTERVAL_SECONDS)


def backup_gauge_updater(
    postgres_root: Path,
    lake_root: Path,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> asyncio.Task[None]:
    """Every five minutes: the backup age gauges, and (given a session factory) an engine alert
    for each kind of backup that is overdue."""
    return asyncio.create_task(_backup_gauge_loop(postgres_root, lake_root, session_factory))
