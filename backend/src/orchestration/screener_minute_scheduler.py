"""Jobs of the minute Screener (src.orchestration.screener_minute): a sweep every 5 seconds, the
boards five seconds after each minute, and the session's bars kept after the close.

Every job checks for itself, each time, whether it has anything to do: the `screener_minute`
operating value (off by default), the session clock (regular hours and any special session in
Settings; holidays have none), and a connected broker with a valid token. Outside all of those a
firing costs nothing and calls no broker. The scheduler is registered for the scheduled-jobs view
but, unlike the daily jobs, keeps no run history: 4,500 sweeps a session would bury it.

After each minute's board the `scanner` alerts are worked out and sent
(src.orchestration.screener_alerts): a stock entering a board's top N, a watched stock's price
reaching an order block. A failure there is logged and never stops the board.

After the day's final board, and only if the operator turned on `screener_handoff`, the top
setups go to the strategy agents (src.orchestration.screener_handoff): strategies in Ideation,
nothing traded; a bearish setup's real option legs are read from the same broker. A failure
there is logged and never stops the close.

Nightly at 18:20 IST, the per-minute snapshot files older than `screener_snapshot_keep_days`
are removed; the kept sessions (the baselines' history) never are, and are in the lake backup.

Separate from the daily Screener job (07:30, screener_scheduler.py), which is unchanged.
"""

from datetime import UTC, datetime, timedelta
from typing import Any, cast

import structlog
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.brokers.base import BrokerCredentials
from src.core.config import get_settings
from src.engine.screener.bar_builder import IST
from src.observability.correlation import with_job_correlation_id
from src.orchestration.screener_alerts import run_alerts
from src.orchestration.screener_handoff import OptionChainReader, run_handoff
from src.orchestration.screener_minute import (
    QuoteReader,
    get_minute_screener,
    run_close,
    run_minute,
    run_sweep,
)

logger = structlog.get_logger(__name__)

SWEEP_SECONDS = 5
MINUTE_JOB_SECOND = 5
SWEEP_JOB_ID = "screener_minute_sweep"
MINUTE_JOB_ID = "screener_minute_board"
CLOSE_JOB_ID = "screener_minute_close"
PRUNE_JOB_ID = "screener_snapshot_prune"
PRUNE_HOUR_IST, PRUNE_MINUTE_IST = 18, 20


class _CachedReader:
    """One broker adapter for as long as the stored credentials stay the same (its circuit
    breaker and instrument caches carry over between sweeps); a new one once they change."""

    def __init__(self) -> None:
        self._fingerprint: tuple[tuple[str, BrokerCredentials], ...] | None = None
        self._reader: QuoteReader | None = None

    def __call__(self) -> QuoteReader | None:
        from src.brokers.factory import build_configured_adapter, configured_broker_fingerprint

        fingerprint = configured_broker_fingerprint()
        if self._reader is None or fingerprint != self._fingerprint:
            self._fingerprint = fingerprint
            self._reader = build_configured_adapter() if fingerprint else None
        return self._reader


reader_factory = _CachedReader()


async def sweep_job(session_factory: async_sessionmaker[AsyncSession]) -> None:
    try:
        await run_sweep(session_factory, reader_factory)
    except Exception as exc:  # one failed sweep is a gap in the bars, not a stopped Screener
        logger.warning("screener.sweep_failed", error=str(exc))


async def minute_job(
    redis: Any, session_factory: async_sessionmaker[AsyncSession] | None = None
) -> None:
    snapshot = await run_minute(redis)
    if snapshot is None or session_factory is None:
        return
    try:
        await run_alerts(snapshot, get_minute_screener().analyses, session_factory, redis=redis)
    except Exception as exc:  # an alert is a side channel: the board is already published
        logger.warning("screener.alerts_failed", error=str(exc))


async def close_job(
    redis: Any, session_factory: async_sessionmaker[AsyncSession] | None = None
) -> None:
    """Once the day's last session (regular hours, or a special session after them) has closed."""
    try:
        final = await run_close(redis, reader_factory, session_factory=session_factory)
    except Exception as exc:  # tried again at the next firing; the session's bars stay in memory
        logger.warning("screener.close_failed", error=str(exc))
        return
    if final is None or session_factory is None:
        return
    try:
        # The same configured adapter, held for its two option-chain reads (a bearish setup's
        # real legs); it is a full broker adapter, so it has them.
        chain_reader = cast(OptionChainReader | None, reader_factory())
        await run_handoff(final, session_factory, reader=chain_reader)
    except Exception as exc:  # the final board is kept and published; the hand-off is optional
        logger.warning("screener.handoff_failed", error=str(exc))


async def prune_job(now: datetime | None = None) -> int:
    """Nightly: the per-minute snapshot files older than `screener_snapshot_keep_days`."""
    keep = get_settings().screener_snapshot_keep_days
    today = (now or datetime.now(UTC)).astimezone(IST).date()
    try:
        removed = get_minute_screener().store.prune_snapshots(today - timedelta(days=keep))
    except OSError as exc:  # tried again tomorrow; a full disk is the engine alerts' to report
        logger.warning("screener.prune_failed", error=str(exc))
        return 0
    logger.info("screener.snapshots_pruned", removed=removed, keep_days=keep)
    return removed


def start_screener_minute_scheduler(
    session_factory: async_sessionmaker[AsyncSession], *, redis: Any
) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler(timezone=IST)
    common = {"coalesce": True, "max_instances": 1, "replace_existing": True}
    scheduler.add_job(
        with_job_correlation_id(SWEEP_JOB_ID, sweep_job),
        IntervalTrigger(seconds=SWEEP_SECONDS, timezone=IST),
        args=[session_factory],
        id=SWEEP_JOB_ID,
        **common,
    )
    scheduler.add_job(
        with_job_correlation_id(MINUTE_JOB_ID, minute_job),
        CronTrigger(second=MINUTE_JOB_SECOND, timezone=IST),
        args=[redis, session_factory],
        id=MINUTE_JOB_ID,
        **common,
    )
    scheduler.add_job(
        with_job_correlation_id(CLOSE_JOB_ID, close_job),
        CronTrigger(minute="*/5", timezone=IST),
        args=[redis, session_factory],
        id=CLOSE_JOB_ID,
        **common,
    )
    scheduler.add_job(
        with_job_correlation_id(PRUNE_JOB_ID, prune_job),
        CronTrigger(hour=PRUNE_HOUR_IST, minute=PRUNE_MINUTE_IST, timezone=IST),
        id=PRUNE_JOB_ID,
        **common,
    )
    scheduler.start()
    return scheduler
