"""Durable run-history for the real APScheduler jobs this app runs (Phase
22, docs/phase20-old-vs-new-comparison.md item 20). APScheduler itself
forgets a firing the moment it completes -- `attach_run_history_listener`
subscribes to each scheduler's `EVENT_JOB_EXECUTED`/`EVENT_JOB_ERROR`
events (fired synchronously on the same asyncio loop the scheduler runs
on -- true for every `AsyncIOScheduler` this app starts) and writes one
real `ScheduledJobRun` row per firing, which
`GET /api/v1/system/scheduled-jobs/{scheduler}/{job_id}/history` then
reads back.
"""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED, JobExecutionEvent
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import delete, select

from src.models.scheduled_job_run import ScheduledJobRun, ScheduledJobRunStatus

logger = structlog.get_logger(__name__)

# The most recent N firings per (scheduler, job_id) are kept, and a failed one for two weeks: a job
# that runs every five minutes fills N in four hours, and on 31 December 2026 a crash at 1:08 PM was
# gone from System > Health the same evening. MAX_FAILURES bounds a job that fails every time.
_MAX_RUNS_PER_JOB = 50
FAILURES_KEPT_FOR = timedelta(days=14)
MAX_FAILURES = 100


async def _record_run(
    db_session_factory: Callable[..., Any], scheduler_name: str, event: JobExecutionEvent
) -> None:
    status = ScheduledJobRunStatus.FAILED if event.exception else ScheduledJobRunStatus.SUCCEEDED
    error = str(event.exception) if event.exception else None
    async with db_session_factory() as db:
        db.add(
            ScheduledJobRun(
                scheduler=scheduler_name,
                job_id=event.job_id,
                scheduled_run_time=event.scheduled_run_time,
                finished_at=datetime.now(UTC),
                status=status,
                error=error,
            )
        )
        await db.flush()  # this run counts among the newest
        past_the_newest = (
            await db.execute(
                select(
                    ScheduledJobRun.id, ScheduledJobRun.status, ScheduledJobRun.scheduled_run_time
                )
                .where(
                    ScheduledJobRun.scheduler == scheduler_name,
                    ScheduledJobRun.job_id == event.job_id,
                )
                .order_by(ScheduledJobRun.scheduled_run_time.desc())
                .offset(_MAX_RUNS_PER_JOB)
            )
        ).all()
        since = datetime.now(UTC) - FAILURES_KEPT_FOR
        failures = [
            row.id
            for row in past_the_newest
            if row.status == ScheduledJobRunStatus.FAILED and row.scheduled_run_time >= since
        ]
        kept = set(failures[:MAX_FAILURES])
        stale_ids = [row.id for row in past_the_newest if row.id not in kept]
        if stale_ids:
            await db.execute(delete(ScheduledJobRun).where(ScheduledJobRun.id.in_(stale_ids)))
        await db.commit()


def attach_run_history_listener(
    scheduler: AsyncIOScheduler, scheduler_name: str, db_session_factory: Callable[..., Any]
) -> None:
    def _on_event(event: JobExecutionEvent) -> None:
        task = asyncio.create_task(_record_run(db_session_factory, scheduler_name, event))
        task.add_done_callback(
            lambda t: t.exception()
            and logger.error(
                "scheduled_job_history.write_failed",
                scheduler=scheduler_name,
                job_id=event.job_id,
                error=str(t.exception()),
            )
        )

    scheduler.add_listener(_on_event, EVENT_JOB_EXECUTED | EVENT_JOB_ERROR)
