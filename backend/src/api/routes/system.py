"""System Vitals API (Phase 17 real-world testing pass): `GET
/api/v1/system/vitals`, replacing Phase 16 Follow-up E's
Prometheus-Counter-derived `/api/v1/observability/vitals` (since removed)
with a design where each figure is read the way its own semantics
actually require -- see `src.observability.vitals`'s module docstring for
the full reasoning behind the host/llm/latency split.

Same authenticated-read RBAC posture as every other read surface in this
codebase (not `/metrics`'s unauthenticated Prometheus scrape convention).
"""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from apscheduler.job import Job
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.llm_router import active_llm_provider, llm_provider_health_vitals
from src.agents.scheduler import DEFAULT_HEARTBEAT_INTERVAL_SECONDS
from src.api.schemas import (
    BackupCopyResponse,
    BackupEntryResponse,
    BackupKindResponse,
    BackupsDeletedResponse,
    BackupsResponse,
    BaseBackupEntryResponse,
    EncryptionKeyStatusResponse,
    FirstSessionReadinessResponse,
    JwtSigningKeyRotateResponse,
    JwtSigningKeyStatusResponse,
    PostgresBackupRunResponse,
    PruneBackupsRequest,
    ReadinessCheckResponse,
    SystemVitalsResponse,
    WalArchiveResponse,
)
from src.audit.service import write_audit_entry
from src.core.config import get_settings
from src.core.db import get_db, get_session_factory
from src.core.rbac import Role, register_policy, require_role
from src.core.redis_client import get_redis
from src.core.security import get_signing_key_status
from src.core.signing_key_rotation import rotate_signing_key
from src.data.backup import LakeBackupInfo, list_lake_backups
from src.data.backup_copy import read_copy_status
from src.data.backup_deletion import (
    PROTECTED,
    Deleted,
    DeletionRefused,
    delete_older,
    delete_one,
    protected_ids,
)
from src.data.backup_deletion import Kind as BackupKind
from src.data.pg_backup import BackupInfo, PostgresBackupError, backup_is_stale, list_backups
from src.data.wal_archive import (
    archive_problem,
    archive_span,
    list_base_backups,
    read_archive_status,
)
from src.gateway.schema import LlmProvider
from src.models.scheduled_job_run import ScheduledJobRun
from src.models.user import User
from src.observability.scheduler_registry import get_all_schedulers
from src.observability.vitals import build_system_vitals
from src.orchestration.backup_scheduler import (
    BASE_BACKUP_DIR,
    BackupAlreadyRunningError,
    run_postgres_backup,
)
from src.orchestration.job_schedule import (
    ScheduleRefused,
    ScheduleSpec,
    default_for,
    remember_default,
    trigger_for,
)
from src.orchestration.job_schedule_store import delete_override, overrides_by_job, save_override
from src.orchestration.readiness import readiness_checks
from src.security.key_custody import (
    confirm_custody,
    custody_of,
    key_fingerprint,
    sync_custody_alert,
)

router = APIRouter(prefix="/system", tags=["system"])

register_policy("GET", "/api/v1/system/vitals", roles=list(Role))
register_policy("GET", "/api/v1/system/scheduled-jobs", roles=list(Role))
register_policy(
    "GET", "/api/v1/system/scheduled-jobs/{scheduler_name}/{job_id}/history", roles=list(Role)
)
register_policy(
    "POST",
    "/api/v1/system/scheduled-jobs/{scheduler_name}/{job_id}/run-now",
    roles=[Role.SYSTEM_ADMINISTRATOR],
)
register_policy(
    "PUT",
    "/api/v1/system/scheduled-jobs/{scheduler_name}/{job_id}/schedule",
    roles=[Role.SYSTEM_ADMINISTRATOR],
)
register_policy(
    "DELETE",
    "/api/v1/system/scheduled-jobs/{scheduler_name}/{job_id}/schedule",
    roles=[Role.SYSTEM_ADMINISTRATOR],
)
register_policy("GET", "/api/v1/system/backups", roles=[Role.SYSTEM_ADMINISTRATOR])
register_policy("POST", "/api/v1/system/postgres-backup", roles=[Role.SYSTEM_ADMINISTRATOR])
register_policy(
    "DELETE", "/api/v1/system/backups/{kind}/{backup_id}", roles=[Role.SYSTEM_ADMINISTRATOR]
)
register_policy("POST", "/api/v1/system/backups/{kind}/prune", roles=[Role.SYSTEM_ADMINISTRATOR])
register_policy("GET", "/api/v1/system/jwt-signing-key", roles=[Role.SYSTEM_ADMINISTRATOR])
register_policy("GET", "/api/v1/system/encryption-key", roles=[Role.SYSTEM_ADMINISTRATOR])
register_policy("GET", "/api/v1/system/first-session-readiness", roles=[Role.SYSTEM_ADMINISTRATOR])
register_policy("POST", "/api/v1/system/encryption-key/custody", roles=[Role.SYSTEM_ADMINISTRATOR])
register_policy("POST", "/api/v1/system/jwt-signing-key/rotate", roles=[Role.SYSTEM_ADMINISTRATOR])


class ScheduledJobResponse(BaseModel):
    scheduler: str
    job_id: str
    trigger: str
    next_run_time: str | None
    # An administrator chose this schedule: it is kept across a restart, and `default_trigger` is
    # the one the code registered the job with, which "restore the default" puts back.
    overridden: bool = False
    default_trigger: str | None = None


class ScheduledJobsResponse(BaseModel):
    jobs: list[ScheduledJobResponse]
    # Heartbeat (src.agents.scheduler.start_heartbeat_loop) is a plain
    # asyncio loop, not an APScheduler job -- it has no next_run_time to
    # report, only a fixed interval, listed separately and honestly
    # rather than forced into the same shape as the real APScheduler jobs
    # above.
    heartbeat_interval_seconds: int


@router.get("/scheduled-jobs")
async def scheduled_jobs_endpoint(
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role),
) -> ScheduledJobsResponse:
    """Phase 19 (docs/phase19-audit.md Part 1.2): every real scheduled job
    this app runs, with its real live next-run time -- read straight off
    the running APScheduler instances (`src.observability.scheduler_registry`),
    never a hardcoded cadence string."""
    stored = await overrides_by_job(db)
    jobs: list[ScheduledJobResponse] = []
    for scheduler_name, scheduler in sorted(get_all_schedulers().items()):
        for job in scheduler.get_jobs():
            overridden = (scheduler_name, job.id) in stored
            default = default_for(scheduler_name, job.id)
            jobs.append(
                ScheduledJobResponse(
                    scheduler=scheduler_name,
                    job_id=job.id,
                    trigger=str(job.trigger),
                    next_run_time=job.next_run_time.isoformat() if job.next_run_time else None,
                    overridden=overridden,
                    default_trigger=str(default) if overridden and default is not None else None,
                )
            )
    return ScheduledJobsResponse(
        jobs=jobs, heartbeat_interval_seconds=DEFAULT_HEARTBEAT_INTERVAL_SECONDS
    )


class RunScheduledJobNowResponse(BaseModel):
    scheduler: str
    job_id: str
    next_run_time: str | None


class UpdateScheduledJobRequest(BaseModel):
    # Interval jobs (this codebase currently has exactly one:
    # market_data's intraday ingestion) take `seconds`. Cron jobs (every
    # other job) take `hour`/`minute`; any other field of the job's cron
    # expression (day_of_week, etc.) is preserved unchanged from its
    # current trigger rather than exposed here, since no job in this app
    # was registered with a UI to edit those and guessing a replacement
    # would silently change when the job runs.
    seconds: int | None = None
    hour: int | None = None
    minute: int | None = None


class UpdateScheduledJobResponse(BaseModel):
    scheduler: str
    job_id: str
    trigger: str
    next_run_time: str | None


class ScheduledJobRunHistoryEntry(BaseModel):
    scheduled_run_time: str
    finished_at: str
    status: str
    error: str | None


class ScheduledJobHistoryResponse(BaseModel):
    runs: list[ScheduledJobRunHistoryEntry]


def _get_scheduler_and_job(scheduler_name: str, job_id: str) -> tuple[AsyncIOScheduler, Job]:
    scheduler = get_all_schedulers().get(scheduler_name)
    if scheduler is None:
        raise HTTPException(status_code=404, detail=f"No such scheduler: {scheduler_name}")
    job = scheduler.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"No such job: {job_id}")
    return scheduler, job


@router.post("/scheduled-jobs/{scheduler_name}/{job_id}/run-now")
async def run_scheduled_job_now_endpoint(
    scheduler_name: str,
    job_id: str,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> RunScheduledJobNowResponse:
    """Fires `job_id` immediately by moving its next firing to now
    (`Job.modify`), the idiomatic APScheduler way to force an out-of-band
    run without disturbing its regular trigger: an interval trigger's
    NEXT next_run_time is computed from this firing, and a cron trigger's
    next match is computed fresh from the cron expression either way, so
    the job's normal cadence is unaffected afterward."""
    scheduler, job = _get_scheduler_and_job(scheduler_name, job_id)
    tz = getattr(job.trigger, "timezone", None) or UTC
    job.modify(next_run_time=datetime.now(tz))
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="scheduled_job.run_now",
        entity_type="scheduled_job",
        entity_id=f"{scheduler_name}/{job_id}",
    )
    await db.commit()
    return RunScheduledJobNowResponse(
        scheduler=scheduler_name,
        job_id=job_id,
        next_run_time=job.next_run_time.isoformat() if job.next_run_time else None,
    )


@router.put("/scheduled-jobs/{scheduler_name}/{job_id}/schedule")
async def update_scheduled_job_schedule_endpoint(
    scheduler_name: str,
    job_id: str,
    payload: UpdateScheduledJobRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> UpdateScheduledJobResponse:
    """Reschedules a live job in place (`Job.reschedule`) and keeps the choice, so a restart applies
    it again instead of putting the code's schedule back. Only the fields that make sense for the
    job's actual trigger type are accepted -- an interval job's `seconds`, or a cron job's
    `hour`/`minute` -- and every other field of a cron job's expression (day_of_week, day, month,
    ...) is read off its CURRENT trigger and carried over unchanged, so e.g. investor_reporting's
    `day_of_week="mon"` can't be silently dropped by an edit that only meant to change the hour."""
    _scheduler, job = _get_scheduler_and_job(scheduler_name, job_id)
    old_trigger = str(job.trigger)
    spec = ScheduleSpec(seconds=payload.seconds, hour=payload.hour, minute=payload.minute)
    try:
        new_trigger = trigger_for(job.trigger, spec)
    except ScheduleRefused as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # The code's own schedule, before the first change replaces it: what "restore" puts back.
    remember_default(scheduler_name, job_id, job.trigger)
    job.reschedule(trigger=new_trigger)
    await save_override(db, scheduler_name, job_id, spec, updated_by=current_user.email[:64])
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="scheduled_job.reschedule",
        entity_type="scheduled_job",
        entity_id=f"{scheduler_name}/{job_id}",
        details={"old_trigger": old_trigger, "new_trigger": str(job.trigger), "kept": True},
    )
    await db.commit()
    return UpdateScheduledJobResponse(
        scheduler=scheduler_name,
        job_id=job_id,
        trigger=str(job.trigger),
        next_run_time=job.next_run_time.isoformat() if job.next_run_time else None,
    )


@router.delete("/scheduled-jobs/{scheduler_name}/{job_id}/schedule")
async def restore_scheduled_job_schedule_endpoint(
    scheduler_name: str,
    job_id: str,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> UpdateScheduledJobResponse:
    """Puts the job back on the schedule the code registered it with and forgets the stored choice.
    A job that is already on its own schedule is a 409: there is nothing to restore."""
    _scheduler, job = _get_scheduler_and_job(scheduler_name, job_id)
    stored = await overrides_by_job(db)
    default = default_for(scheduler_name, job_id)
    if (scheduler_name, job_id) not in stored or default is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "This job is already on the schedule the code gave it; there is nothing to restore."
            ),
        )
    old_trigger = str(job.trigger)
    job.reschedule(trigger=default)
    await delete_override(db, scheduler_name, job_id)
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="scheduled_job.restore_schedule",
        entity_type="scheduled_job",
        entity_id=f"{scheduler_name}/{job_id}",
        details={"old_trigger": old_trigger, "new_trigger": str(job.trigger)},
    )
    await db.commit()
    return UpdateScheduledJobResponse(
        scheduler=scheduler_name,
        job_id=job_id,
        trigger=str(job.trigger),
        next_run_time=job.next_run_time.isoformat() if job.next_run_time else None,
    )


@router.get("/scheduled-jobs/{scheduler_name}/{job_id}/history")
async def scheduled_job_history_endpoint(
    scheduler_name: str,
    job_id: str,
    _current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> ScheduledJobHistoryResponse:
    """Real past firings of this job, most recent first -- written by
    `src.observability.scheduled_job_history`'s listener as each firing
    completes. Does not require the scheduler/job to currently exist (a
    renamed or removed job's history should still be readable), unlike
    run-now/schedule above which act on the live job."""
    rows = (
        (
            await db.execute(
                select(ScheduledJobRun)
                .where(
                    ScheduledJobRun.scheduler == scheduler_name,
                    ScheduledJobRun.job_id == job_id,
                )
                .order_by(ScheduledJobRun.scheduled_run_time.desc())
                .limit(200)  # the writer keeps at most 150: the newest, and two weeks of failures
            )
        )
        .scalars()
        .all()
    )
    return ScheduledJobHistoryResponse(
        runs=[
            ScheduledJobRunHistoryEntry(
                scheduled_run_time=row.scheduled_run_time.isoformat(),
                finished_at=row.finished_at.isoformat(),
                status=row.status.value,
                error=row.error,
            )
            for row in rows
        ]
    )


@router.get("/vitals")
async def system_vitals_endpoint(
    _current_user: User = Depends(require_role),
    redis: Redis = Depends(get_redis),
) -> SystemVitalsResponse:
    settings = get_settings()
    payload = await build_system_vitals(
        redis=redis,
        token_usage_providers=[p.value for p in LlmProvider],
        latency_budget_ms=settings.order_dispatch_latency_budget_ms,
        active_provider=active_llm_provider(),
        provider_health=llm_provider_health_vitals(),
    )
    return SystemVitalsResponse(**payload)


_BASE_BACKUPS_SHOWN = 10


def _backup_entry(
    info: BackupInfo | LakeBackupInfo, now: datetime, protected: frozenset[str] = frozenset()
) -> BackupEntryResponse:
    common: dict[str, Any] = dict(
        backup_id=info.backup_id,
        status=info.status,
        created_at=info.created_at,
        age_seconds=max(0.0, (now - info.created_at).total_seconds()),
        size_bytes=info.size_bytes,
        protected=info.backup_id in protected,
        sha256=info.sha256,
        note=info.note,
    )
    if isinstance(info, LakeBackupInfo):
        return BackupEntryResponse(**common, files=info.files, total_rows=info.total_rows)
    return BackupEntryResponse(
        **common,
        alembic_revision=info.alembic_revision,
        audit_tip_sequence=info.audit_tip_sequence,
        audit_tip_hash=info.audit_tip_hash,
        table_count=info.table_count,
        total_rows=info.total_rows,
    )


def _backup_kind(
    kind: str,
    directory: str,
    infos: list[BackupInfo] | list[LakeBackupInfo],
    stale_after_hours: float,
) -> BackupKindResponse:
    now = datetime.now(UTC)
    protected = protected_ids(infos)
    entries = [_backup_entry(info, now, protected) for info in infos]
    newest_ok = next((e.age_seconds for e in entries if e.status == "ok"), None)
    return BackupKindResponse(
        kind=kind,  # type: ignore[arg-type]
        directory=directory,
        backups=entries,
        total_bytes=sum(entry.size_bytes for entry in entries),
        newest_ok_age_seconds=newest_ok,
        stale=backup_is_stale(newest_ok, stale_after_hours),
    )


async def _wal_archive_response(db: AsyncSession) -> WalArchiveResponse | None:
    settings = get_settings()
    if not settings.wal_archive_path:
        return None
    now = datetime.now(UTC)
    status_now = await read_archive_status(db)
    base_root = Path(settings.postgres_backup_path) / BASE_BACKUP_DIR
    bases, span = await asyncio.gather(
        asyncio.to_thread(list_base_backups, base_root),
        asyncio.to_thread(archive_span, Path(settings.wal_archive_path)),
    )
    oldest_ok = next((b for b in reversed(bases) if b.status == "ok"), None)
    return WalArchiveResponse(
        problem=archive_problem(status_now, now),
        last_archived_wal=status_now.last_archived_wal,
        last_archived_at=status_now.last_archived_at,
        segments=span.segments,
        size_bytes=span.size_bytes,
        restorable_from=oldest_ok.finished_at if oldest_ok else None,
        restorable_to=span.newest_at if oldest_ok else None,
        base_backups=[
            BaseBackupEntryResponse(
                backup_id=b.backup_id,
                status=b.status,
                finished_at=b.finished_at,
                size_bytes=b.size_bytes,
                start_wal=b.start_wal,
                note=b.note,
            )
            for b in bases[:_BASE_BACKUPS_SHOWN]
        ],
    )


def _copy_response() -> BackupCopyResponse | None:
    settings = get_settings()
    if not settings.backup_copy_path:
        return None
    copy_status = read_copy_status(Path(settings.backup_copy_path))
    return BackupCopyResponse(
        enabled=settings.backup_copy_enabled == "on",
        mounted=copy_status.mounted,
        last_pass_at=copy_status.finished_at,
        problems=copy_status.problems,
    )


@router.get("/backups")
async def list_backups_endpoint(
    _current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> BackupsResponse:
    """What backups exist, of the database and of the data lake: when, how big, their checksum, and
    whether the newest is older than it should be. Reads the folders and the manifests only; it does
    not re-read the dumps (the backup run verifies each one as it is made)."""
    settings = get_settings()
    postgres, lake = await asyncio.gather(
        asyncio.to_thread(list_backups, Path(settings.postgres_backup_path)),
        asyncio.to_thread(list_lake_backups, Path(settings.data_lake_backup_path)),
    )
    return BackupsResponse(
        stale_after_hours=settings.backup_stale_after_hours,
        keep_count=settings.postgres_backup_keep_count,
        retention_days=settings.postgres_backup_retention_days,
        protected_count=PROTECTED,
        schedule=(
            f"Postgres every day at {settings.postgres_backup_hour_ist:02d}:"
            f"{settings.postgres_backup_minute_ist:02d} IST; the data lake every day at 22:15 IST"
        ),
        postgres=_backup_kind(
            "postgres", settings.postgres_backup_path, postgres, settings.backup_stale_after_hours
        ),
        lake=_backup_kind(
            "lake", settings.data_lake_backup_path, lake, settings.backup_stale_after_hours
        ),
        wal_archive=await _wal_archive_response(db),
        off_machine_copy=_copy_response(),
    )


@router.post("/postgres-backup")
async def run_postgres_backup_endpoint(
    _current_user: User = Depends(require_role),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> PostgresBackupRunResponse:
    """Backs the database up now, exactly as the nightly job does (dump, check, retention). Takes as
    long as the dump does. A failure is reported here and also opens the engine alert."""
    settings = get_settings()
    root = Path(settings.postgres_backup_path)
    try:
        run = await run_postgres_backup(session_factory, root, database_url=settings.database_url)
    except BackupAlreadyRunningError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except PostgresBackupError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    made = next(i for i in list_backups(root) if i.backup_id == run.manifest.backup_id)
    return PostgresBackupRunResponse(
        backup=_backup_entry(made, datetime.now(UTC)), pruned=run.pruned
    )


def _backup_root(kind: BackupKind) -> Path:
    settings = get_settings()
    return Path(
        settings.postgres_backup_path if kind == "postgres" else settings.data_lake_backup_path
    )


async def _record_deletion(
    db: AsyncSession, user: User, kind: BackupKind, deleted: Deleted, keep: int | None = None
) -> BackupsDeletedResponse:
    if deleted.ids:
        await write_audit_entry(
            db,
            actor=user.email,
            action="backup.deleted",
            entity_type=f"{kind}_backup",
            entity_id=deleted.ids[0] if len(deleted.ids) == 1 else f"{len(deleted.ids)} backups",
            details={"ids": deleted.ids, "freed_bytes": deleted.freed_bytes}
            | ({"kept_newest": keep} if keep is not None else {}),
        )
        await db.commit()
    return BackupsDeletedResponse(deleted=deleted.ids, freed_bytes=deleted.freed_bytes)


@router.post("/backups/{kind}/prune")
async def delete_older_backups_endpoint(
    kind: BackupKind,
    body: PruneBackupsRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> BackupsDeletedResponse:
    """Deletes every backup of this kind older than the newest `keep`. The base backups the WAL
    archive needs and the copies in the OneDrive folder are not touched."""
    try:
        deleted = await asyncio.to_thread(delete_older, kind, _backup_root(kind), keep=body.keep)
    except DeletionRefused as exc:
        raise HTTPException(exc.status_code, detail=str(exc)) from None
    return await _record_deletion(db, current_user, kind, deleted, body.keep)


@router.delete("/backups/{kind}/{backup_id}")
async def delete_backup_endpoint(
    kind: BackupKind,
    backup_id: str,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> BackupsDeletedResponse:
    """Deletes one backup. The newest few of each kind cannot be."""
    try:
        deleted = await asyncio.to_thread(delete_one, kind, _backup_root(kind), backup_id)
    except DeletionRefused as exc:
        raise HTTPException(exc.status_code, detail=str(exc)) from None
    return await _record_deletion(db, current_user, kind, deleted)


async def _key_status(db: AsyncSession) -> EncryptionKeyStatusResponse:
    fingerprint = key_fingerprint()
    custody = await custody_of(db, fingerprint) if fingerprint else None
    return EncryptionKeyStatusResponse(
        configured=fingerprint is not None,
        fingerprint=fingerprint,
        confirmed_by=custody.confirmed_by if custody else None,
        confirmed_at=custody.confirmed_at if custody else None,
    )


@router.get("/encryption-key")
async def get_encryption_key_status_endpoint(
    _current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> EncryptionKeyStatusResponse:
    """Whether the key that seals the credential stores is set and is known to be kept off this
    machine. Never the key itself: only a fingerprint."""
    return await _key_status(db)


@router.post("/encryption-key/custody")
async def confirm_encryption_key_custody_endpoint(
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> EncryptionKeyStatusResponse:
    """An administrator's word that the current key is stored somewhere other than this machine.
    Once per key; a new key asks again. Closes the engine alert that asks for it."""
    fingerprint = key_fingerprint()
    if fingerprint is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "No encryption key is set, so there is none to keep."
        )
    if await custody_of(db, fingerprint) is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This key has already been confirmed as kept elsewhere."
        )
    await confirm_custody(db, fingerprint, confirmed_by=current_user.email)
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="system.encryption_key_custody_confirmed",
        entity_type="encryption_key",
        entity_id=fingerprint,
    )
    await db.commit()
    await sync_custody_alert(db)
    return await _key_status(db)


@router.get("/first-session-readiness")
async def first_session_readiness_endpoint(
    _current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> FirstSessionReadinessResponse:
    """Before the first live session (docs/runbooks/first-session.md): each thing the app can check
    for itself, whether it holds, and where to put it right. The session itself is the
    operator's."""
    checks = await readiness_checks(db)
    return FirstSessionReadinessResponse(
        ready=all(c.ok for c in checks),
        checks=[
            ReadinessCheckResponse(
                key=c.key, label=c.label, ok=c.ok, detail=c.detail, where=c.where
            )
            for c in checks
        ],
    )


@router.get("/jwt-signing-key")
async def get_jwt_signing_key_status_endpoint(
    _current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> JwtSigningKeyStatusResponse:
    """Whether the key that signs every session can be trusted -- a database
    row seeded from the public placeholder is the case this exists to show.
    Read-only, and never returns the key (same write-only posture as the
    rotate endpoint and every other credential store)."""
    status = await get_signing_key_status(db)
    return JwtSigningKeyStatusResponse(
        created_at=status.created_at.isoformat(),
        created_by=status.created_by,
        weak=status.weakness is not None,
        weakness=status.weakness,
    )


@router.post("/jwt-signing-key/rotate")
async def rotate_jwt_signing_key_endpoint(
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> JwtSigningKeyRotateResponse:
    """Phase 21 (docs/phase20-old-vs-new-comparison.md item 11): generates
    a fresh signing key and switches this process to it immediately (see
    `src.core.security`'s `get_current_signing_key`/
    `invalidate_signing_key_cache` for why that no longer needs a
    restart). Deliberately disruptive, matching the operational reality
    this exists for ("the key may be compromised, end every session now"),
    not a routine maintenance action: every access token issued under the
    old key stops validating on this process's very next request (a hard
    cutover, not a grace period -- `decode_token`'s own docstring explains
    why), and every outstanding refresh token is revoked in the same
    transaction so nothing can silently mint a new access token under the
    new key either. The new key value itself is never returned -- same
    write-only posture as every other credential store in this codebase.
    Startup does the same through the same function when the stored key is
    weak (`src.core.signing_key_rotation`).
    """
    rotation = await rotate_signing_key(db, actor=current_user.email)

    return JwtSigningKeyRotateResponse(
        rotated_at=rotation.rotated_at.isoformat(),
        rotated_by=rotation.rotated_by,
        sessions_revoked=rotation.sessions_revoked,
    )
