"""The scheduled look that turns what the brokers say into engine alerts: stored credentials being
refused, and orders taking longer than their budget to reach the broker.

Every minute it hands the candidates to `engine_alerts.sync_watched`, which opens, announces and
resolves episodes. A refused credential is critical whatever the time; slow orders are a warning,
looked for only while the market is open. (Until December 2026 it also ran the Paper Desk's
attention rules over the older pipeline's paper subscriptions, which went with that pipeline, and
slow orders were a Prometheus rule.)

It runs in its own scheduler, not in the heartbeat loop (src.agents.heartbeat), whose isolation
from the trading code is pinned by a test.
"""

import time
from datetime import UTC, datetime, timedelta

import structlog
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.brokers import feed_health
from src.core.config import get_settings
from src.engine.paper_trading.market_hours import IST, is_market_open_ist
from src.models.engine_alert_event import EngineAlertEvent
from src.observability import dispatch_latency
from src.observability.correlation import with_job_correlation_id
from src.observability.metrics import (
    engine_alert_watch_last_success_timestamp_seconds,
    engine_alerts_open,
)
from src.orchestration.engine_alerts import (
    SEVERITY_RANK,
    AlertCandidate,
    WatchResult,
    sync_watched,
)

logger = structlog.get_logger(__name__)

WATCH_INTERVAL_SECONDS = 60
FIRST_LOOK_DELAY_SECONDS = 5
WATCH_JOB_ID = "engine_alert_watch"

BROKER_KEY_PREFIX = "broker:"
DISPATCH_KEY_PREFIX = "dispatch:"


def broker_rejection_candidates() -> list[AlertCandidate]:
    """One critical alert per broker whose stored credentials are being refused. It lasts as long
    as the refusal does, and the registry clears it the moment a call succeeds again or the
    credentials change."""
    candidates = []
    for broker, rejection in sorted(feed_health.all_rejections().items()):
        candidates.append(
            AlertCandidate(
                key=f"{BROKER_KEY_PREFIX}{broker}:rejected",
                kind="broker_rejected",
                severity="critical",
                title=f"{broker} rejected the stored credentials",
                detail=(
                    f"HTTP {rejection.status_code} since {rejection.at.astimezone(IST):%H:%M} IST. "
                    "No prices are coming from it. Reconnect the broker in Settings > Brokers."
                ),
            )
        )
    return candidates


def slow_dispatch_candidates() -> list[AlertCandidate]:
    """A warning per broker that took longer than the latency budget to accept an order in the last
    ten minutes. It clears once ten minutes pass with every order inside the budget."""
    budget_ms = get_settings().order_dispatch_latency_budget_ms
    minutes = dispatch_latency.ALERT_WINDOW_SECONDS // 60
    return [
        AlertCandidate(
            key=f"{DISPATCH_KEY_PREFIX}{broker}:slow",
            kind="order_dispatch_slow",
            severity="warning",
            title=f"Orders to {broker} are slow",
            detail=(
                f"{count} order{'s' if count != 1 else ''} in the last {minutes} minutes took "
                f"longer than {budget_ms:.0f} ms to reach {broker}. A stop or an exit may fill "
                "later than planned."
            ),
        )
        for broker, count in sorted(dispatch_latency.over_budget_by_broker().items())
    ]


async def refresh_gauges(db: AsyncSession) -> None:
    """The open count by severity, across every source, for Prometheus and Grafana."""
    counts: dict[str, int] = {
        severity: count
        for severity, count in (
            await db.execute(
                select(EngineAlertEvent.severity, func.count())
                .where(EngineAlertEvent.resolved_at.is_(None))
                .group_by(EngineAlertEvent.severity)
            )
        ).all()
    }
    for severity in SEVERITY_RANK:
        engine_alerts_open.labels(severity=severity).set(counts.get(severity, 0))


async def run_engine_alert_watch(
    session_factory: async_sessionmaker[AsyncSession],
    redis: Redis | None = None,
    *,
    now: datetime | None = None,
) -> WatchResult:
    now = now or datetime.now(UTC)
    settings = get_settings()
    market_open = is_market_open_ist(now)
    async with session_factory() as db:
        candidates = broker_rejection_candidates() + slow_dispatch_candidates()
        result = await sync_watched(
            db,
            candidates,
            scope=frozenset({"critical", "warning"}) if market_open else frozenset({"critical"}),
            confirm_seconds={"critical": 0.0, "warning": settings.engine_alert_confirm_seconds},
            now=now,
        )
        await refresh_gauges(db)
    engine_alert_watch_last_success_timestamp_seconds.set(time.time())
    if result.opened or result.resolved:
        logger.info(
            "engine_alerts.watch",
            opened=result.opened,
            announced=result.announced,
            resolved=result.resolved,
        )
    return result


def start_engine_alert_watcher(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    redis: Redis | None = None,
) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler(timezone=IST)
    scheduler.add_job(
        with_job_correlation_id(WATCH_JOB_ID, run_engine_alert_watch),
        "interval",
        seconds=WATCH_INTERVAL_SECONDS,
        args=[session_factory, redis],
        id=WATCH_JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        # The first look comes soon after a start, not a full interval later.
        next_run_time=datetime.now(UTC) + timedelta(seconds=FIRST_LOOK_DELAY_SECONDS),
    )
    scheduler.start()
    return scheduler
