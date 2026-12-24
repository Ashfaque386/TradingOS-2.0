"""Autonomous scheduling for the audit archive (Build Spec §19): a frequent
archival sweep (append any new `audit_log` rows to the WORM file) and a
less frequent chain-divergence verification, mirroring every other
phase's APScheduler shape (Phase 7/9/10). Both run unconditionally --
unlike the market-data/paper/live-trading schedulers, nothing here is
market-hours-gated, since audit activity (and the need to catch tampering)
doesn't stop when NSE closes.

A divergence finding is itself written back as an audit entry
(`audit.divergence_detected`) via `write_audit_entry` -- the one
self-referential case in this codebase where the audit system audits
itself: if the *live DB* was somehow tampered (a superuser dropping and
later restoring the append-only trigger to sneak an `UPDATE` through, for
instance), that new entry still lands after the tampering, in the clear,
forming a permanent "we caught it and when" marker in the timeline going
forward -- exactly what a real incident response needs.
"""

from pathlib import Path

import structlog
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.audit.archive import run_archival_sweep, verify_archive_chain_divergence
from src.audit.service import write_audit_entry
from src.observability.correlation import with_job_correlation_id
from src.observability.metrics import audit_archive_failing
from src.orchestration.engine_alerts import AlertCandidate, sync_conditions_safely

logger = structlog.get_logger(__name__)

ARCHIVAL_SWEEP_INTERVAL_SECONDS = 300
DIVERGENCE_CHECK_INTERVAL_SECONDS = 3600

ARCHIVAL_SWEEP_JOB_ID = "audit_archival_sweep"
DIVERGENCE_CHECK_JOB_ID = "audit_divergence_check"


async def run_archival_sweep_job(
    session_factory: async_sessionmaker[AsyncSession], archive_root: Path
) -> None:
    try:
        async with session_factory() as db:
            result = await run_archival_sweep(db, archive_root)
            if result.torn_tail_bytes_removed:
                # The repair changes the archive file, so it is recorded like any other change.
                await write_audit_entry(
                    db,
                    actor="system",
                    action="audit.archive_torn_tail_repaired",
                    entity_type="audit_log",
                    details={"bytes_removed": result.torn_tail_bytes_removed},
                )
                await db.commit()
    except Exception as exc:
        audit_archive_failing.labels("sweep").set(1)
        await _sync_alert(session_factory, "sweep", _sweep_failed(exc))
        raise
    audit_archive_failing.labels("sweep").set(0)
    await _sync_alert(session_factory, "sweep", None)
    if result.entries_archived:
        logger.info("audit.archival_sweep_ran", entries_archived=result.entries_archived)


async def run_divergence_check_job(
    session_factory: async_sessionmaker[AsyncSession], archive_root: Path
) -> None:
    try:
        diverged = await _check_divergence(session_factory, archive_root)
    except Exception as exc:
        audit_archive_failing.labels("divergence").set(1)
        await _sync_alert(session_factory, "divergence", _check_failed(exc))
        raise
    await _sync_alert(session_factory, "divergence", _diverged() if diverged else None)
    await _credit_check(session_factory, diverged)


_checked_on: list[object] = [None]  # the IST day the audit agent last said the chain was checked


async def _credit_check(session_factory: async_sessionmaker[AsyncSession], diverged: bool) -> None:
    """The audit agent's line: once a day that the chain held, and every time it did not."""
    from datetime import datetime

    from src.engine.paper_trading.market_hours import IST
    from src.orchestrator import agent_work

    today = datetime.now(IST).date()
    if not diverged and _checked_on[0] == today:
        return
    _checked_on[0] = today
    await agent_work.record(
        session_factory, "audit-agent", "audit", "diverged" if diverged else "intact",
        "Checked the audit log against its archive: "
        + ("an entry no longer matches its archived copy (an engine alert is open)."
           if diverged else "every archived entry still matches."),
    )  # fmt: skip


AUDIT_ALERT_PREFIX = "audit_archive:"


def _sweep_failed(exc: Exception) -> AlertCandidate:
    return AlertCandidate(
        key=f"{AUDIT_ALERT_PREFIX}sweep",
        kind="audit_archive_sweep_failing",
        severity="warning",
        title="The audit log is not being archived",
        detail=(
            f"{type(exc).__name__}: {exc}"[:1000]
            + " The audit log stays complete in the database; its archived copy is falling behind."
        ),
    )


# The check that could not run and the check that found a difference are two alerts under one job:
# one key would keep the first one's words open when the second came.
def _check_failed(exc: Exception) -> AlertCandidate:
    return AlertCandidate(
        key=f"{AUDIT_ALERT_PREFIX}divergence:check",
        kind="audit_archive_check_failing",
        severity="critical",
        title="The audit archive could not be checked",
        detail=f"{type(exc).__name__}: {exc}"[:1000],
    )


def _diverged() -> AlertCandidate:
    return AlertCandidate(
        key=f"{AUDIT_ALERT_PREFIX}divergence:diverged",
        kind="audit_archive_diverged",
        severity="critical",
        title="The audit log and its archive disagree",
        detail=(
            "An entry in the database no longer matches its archived copy: the record may have "
            "been changed. The audit log entry 'audit.divergence_detected' says where."
        ),
    )


async def _sync_alert(
    session_factory: async_sessionmaker[AsyncSession], job: str, candidate: AlertCandidate | None
) -> None:
    async with session_factory() as db:
        await sync_conditions_safely(
            db,
            source="event",
            prefix=f"{AUDIT_ALERT_PREFIX}{job}",
            present=[candidate] if candidate else [],
        )


async def _check_divergence(
    session_factory: async_sessionmaker[AsyncSession], archive_root: Path
) -> bool:
    async with session_factory() as db:
        result = await verify_archive_chain_divergence(db, archive_root)
        audit_archive_failing.labels("divergence").set(1 if result.diverged else 0)
        if result.diverged:
            logger.error(
                "audit.chain_divergence_detected",
                first_diverged_sequence=result.first_diverged_sequence,
                reason=result.reason,
            )
            await write_audit_entry(
                db,
                actor="system",
                action="audit.divergence_detected",
                entity_type="audit_log",
                entity_id=str(result.first_diverged_sequence),
                details={
                    "archive_internally_valid": result.archive_internally_valid,
                    "live_db_matches_archive": result.live_db_matches_archive,
                    "reason": result.reason,
                },
            )
            await db.commit()
        else:
            logger.info("audit.divergence_check_clean")
        return result.diverged


def start_audit_scheduler(
    session_factory: async_sessionmaker[AsyncSession], *, archive_root: Path
) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler()

    scheduler.add_job(
        with_job_correlation_id(ARCHIVAL_SWEEP_JOB_ID, run_archival_sweep_job),
        IntervalTrigger(seconds=ARCHIVAL_SWEEP_INTERVAL_SECONDS),
        args=[session_factory, archive_root],
        id=ARCHIVAL_SWEEP_JOB_ID,
        replace_existing=True,
    )
    scheduler.add_job(
        with_job_correlation_id(DIVERGENCE_CHECK_JOB_ID, run_divergence_check_job),
        IntervalTrigger(seconds=DIVERGENCE_CHECK_INTERVAL_SECONDS),
        args=[session_factory, archive_root],
        id=DIVERGENCE_CHECK_JOB_ID,
        replace_existing=True,
    )

    scheduler.start()
    return scheduler
