"""What a scheduled job's schedule may be changed to, and the code's own schedule it can go back to.

The rules are the ones the route has always had (an interval job takes `seconds`; a cron job takes
`hour` and `minute` and keeps every other field of its expression), now stated once so the route and
the restart apply the same ones. No database here: reading and saving the stored choice is
`src.orchestration.job_schedule_store`.
"""

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.base import BaseTrigger
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

TriggerKind = Literal["interval", "cron"]


RUN_LATE_GRACE_SECONDS = 23 * 3600

# APScheduler skips a run whose time passed more than a second ago ("was missed by ..."), which is
# what happens to every nightly job when the host sleeps through it: the process keeps running, so
# the start-up catch-up never fires either. A job that does the night's housekeeping (a backup, the
# catalog refresh) is still worth doing late, so it runs once on waking -- `coalesce` folds several
# missed nights into one run. A report over a closed past period (the weekly investor report, whose
# week is anchored on that week's Monday) is the same however late it runs, so it qualifies too. Not
# for anything that reads "today" (ingestion, signals, the daily review and summary) or acts on the
# market: run late, those would act on the wrong day or in the middle of a session.
# A schedule change (`job.reschedule`) replaces only the trigger, so these options survive it.
RUN_LATE_IF_MISSED: dict[str, int | bool] = {
    "misfire_grace_time": RUN_LATE_GRACE_SECONDS,
    "coalesce": True,
}


# A scheduler whose jobs are all daily sleeps on one long event-loop timer, and that timer runs on
# the Docker VM's monotonic clock, which stands still while the Windows host sleeps. On 24 Dec 2026
# the notification scheduler, asleep since 09:00 the day before, woke at 11:39 and dropped its
# 08:30 and 09:00 reminders as missed. A wake-up every minute makes each scheduler look at the wall
# clock again, so a resumed host runs what is due within a minute. `wakeup` adds no job, so the
# jobs page and the run history stay as they are.
SCHEDULER_WAKE_SECONDS = 60


async def keep_schedulers_awake(
    schedulers: Callable[[], Mapping[str, AsyncIOScheduler]],
    *,
    interval_seconds: float = SCHEDULER_WAKE_SECONDS,
) -> None:
    """Wakes every running scheduler every `interval_seconds`, until cancelled."""
    while True:
        await asyncio.sleep(interval_seconds)
        for scheduler in schedulers().values():
            if scheduler.running:
                scheduler.wakeup()


class ScheduleRefused(ValueError):
    """The schedule asked for cannot be used; the message says why."""


@dataclass(frozen=True, slots=True)
class ScheduleSpec:
    """A schedule to set: `seconds` for an interval job, `hour` and `minute` for a cron one."""

    seconds: int | None = None
    hour: int | None = None
    minute: int | None = None


def trigger_kind(trigger: BaseTrigger) -> TriggerKind:
    if isinstance(trigger, IntervalTrigger):
        return "interval"
    if isinstance(trigger, CronTrigger):
        return "cron"
    raise ScheduleRefused(f"Unsupported trigger type: {type(trigger).__name__}")


def check_schedule(kind: TriggerKind, spec: ScheduleSpec) -> ScheduleSpec:
    """Returns `spec` if it fits a job of this kind; otherwise raises `ScheduleRefused`."""
    if kind == "interval":
        if spec.hour is not None or spec.minute is not None:
            raise ScheduleRefused(
                "This job runs on a fixed interval; supply 'seconds', not hour/minute."
            )
        if spec.seconds is None or spec.seconds < 1:
            raise ScheduleRefused("seconds must be a positive integer")
        return spec
    if spec.seconds is not None:
        raise ScheduleRefused("This job runs on a cron schedule; supply hour/minute, not seconds.")
    if spec.hour is None or spec.minute is None:
        raise ScheduleRefused("Both hour and minute are required")
    if not (0 <= spec.hour <= 23) or not (0 <= spec.minute <= 59):
        raise ScheduleRefused("hour must be 0-23 and minute must be 0-59")
    return spec


def trigger_for(current: BaseTrigger, spec: ScheduleSpec) -> BaseTrigger:
    """The trigger a job would run on with `spec`: a cron job keeps every other field of its
    expression (day of the week, month...), so a change of hour cannot drop `day_of_week="mon"`."""
    kind = trigger_kind(current)
    check_schedule(kind, spec)
    if kind == "interval":
        assert spec.seconds is not None
        return IntervalTrigger(seconds=spec.seconds)
    assert isinstance(current, CronTrigger) and spec.hour is not None and spec.minute is not None
    fields: dict[str, str | int] = {field.name: str(field) for field in current.fields}
    fields["hour"] = spec.hour
    fields["minute"] = spec.minute
    return CronTrigger(**fields, timezone=current.timezone)


# The schedule each job was registered with by the code, remembered before any stored choice is
# applied, so "restore the default" has something to restore.
_DEFAULTS: dict[tuple[str, str], BaseTrigger] = {}


def remember_defaults(schedulers: Mapping[str, AsyncIOScheduler]) -> None:
    """Records every job's current trigger as its default. Call it once the schedulers are
    registered and before `apply_stored_overrides`; a job already remembered keeps its first."""
    for name, scheduler in schedulers.items():
        for job in scheduler.get_jobs():
            _DEFAULTS.setdefault((name, job.id), job.trigger)


def remember_default(scheduler_name: str, job_id: str, trigger: BaseTrigger) -> BaseTrigger:
    """The job's default, remembering `trigger` as it if none is recorded yet."""
    return _DEFAULTS.setdefault((scheduler_name, job_id), trigger)


def default_for(scheduler_name: str, job_id: str) -> BaseTrigger | None:
    return _DEFAULTS.get((scheduler_name, job_id))


def forget_defaults() -> None:
    _DEFAULTS.clear()
