"""The scheduled look at what the brokers say about the stored credentials
(src.orchestration.engine_alert_watcher): what it opens, what it clears, and how it runs.
(Until December 2026 it also ran the Paper Desk's attention rules over the older pipeline's paper
subscriptions; those went with that pipeline.)
"""

import time
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from src.brokers import feed_health
from src.core.config import get_settings
from src.models.engine_alert_event import EngineAlertEvent
from src.observability import dispatch_latency
from src.observability.metrics import engine_alert_watch_last_success_timestamp_seconds
from src.observability.metrics import engine_alerts_open as open_gauge
from src.orchestration import engine_alerts
from src.orchestration.engine_alert_watcher import (
    broker_rejection_candidates,
    run_engine_alert_watch,
    slow_dispatch_candidates,
)

# Monday 2 Nov 2026, 09:30 IST: the market is open. A Sunday is shut.
OPEN = datetime(2026, 11, 2, 4, 0, tzinfo=UTC)
SHUT = datetime(2026, 11, 1, 4, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _clean_feed_health():
    feed_health.clear()
    yield
    feed_health.clear()


@pytest.fixture
def sent(monkeypatch):
    calls = []

    async def fake_notify(level, *, title, body, details=None):
        calls.append((level, title, body, details))
        return []

    monkeypatch.setattr(engine_alerts, "notify", fake_notify)
    return calls


async def _watch(db_session_factory, now):
    return await run_engine_alert_watch(db_session_factory, None, now=now)


async def _rows(db_session_factory):
    async with db_session_factory() as db:
        return (
            (await db.execute(select(EngineAlertEvent).order_by(EngineAlertEvent.opened_at)))
            .scalars()
            .all()
        )


async def test_a_broker_refusing_the_credentials_is_one_critical_alert_until_it_stops(
    db_session_factory, sent
):
    feed_health.record_rejection("zerodha", status_code=403, detail="token expired")

    first = await _watch(db_session_factory, OPEN)
    second = await _watch(db_session_factory, OPEN + timedelta(minutes=1))
    feed_health.clear("zerodha")
    third = await _watch(db_session_factory, OPEN + timedelta(minutes=2))

    assert [(r.opened, r.announced, r.resolved) for r in (first, second, third)] == [
        (1, 1, 0),
        (0, 0, 0),
        (0, 0, 1),
    ]
    assert [c[1] for c in sent] == [
        "zerodha rejected the stored credentials",
        "Cleared: zerodha rejected the stored credentials",
    ]
    (row,) = await _rows(db_session_factory)
    assert (row.key, row.severity, row.kind) == (
        "broker:zerodha:rejected",
        "critical",
        "broker_rejected",
    )
    assert row.subscription_id is None


async def test_a_refusal_is_judged_whatever_the_time(db_session_factory, sent):
    feed_health.record_rejection("upstox", status_code=401, detail="invalid token")

    result = await _watch(db_session_factory, SHUT)

    assert (result.opened, result.announced) == (1, 1)


def test_the_broker_alert_says_what_is_wrong_and_what_to_do():
    feed_health.record_rejection("upstox", status_code=401, detail="invalid token")

    (candidate,) = broker_rejection_candidates()

    assert candidate.title == "upstox rejected the stored credentials"
    assert candidate.detail.startswith("HTTP 401 since ")
    assert candidate.detail.endswith(
        " IST. No prices are coming from it. Reconnect the broker in Settings > Brokers."
    )


def test_no_rejection_is_no_candidate():
    assert broker_rejection_candidates() == []


def test_brokers_are_listed_in_name_order():
    feed_health.record_rejection("zerodha", status_code=403, detail="x")
    feed_health.record_rejection("upstox", status_code=401, detail="x")

    assert [c.key for c in broker_rejection_candidates()] == [
        "broker:upstox:rejected",
        "broker:zerodha:rejected",
    ]


def test_orders_slower_than_the_budget_are_one_warning_per_broker(monkeypatch):
    monkeypatch.setattr(get_settings(), "order_dispatch_latency_budget_ms", 1500.0)
    dispatch_latency.record("zerodha", 2.0, over_budget=True)
    dispatch_latency.record("zerodha", 3.0, over_budget=True)
    dispatch_latency.record("upstox", 1.8, over_budget=True)
    dispatch_latency.record("dhan", 0.2, over_budget=False)  # inside the budget: no alert

    upstox, zerodha = slow_dispatch_candidates()

    assert (zerodha.key, zerodha.kind, zerodha.severity, zerodha.title) == (
        "dispatch:zerodha:slow", "order_dispatch_slow", "warning", "Orders to zerodha are slow",
    )  # fmt: skip
    assert zerodha.detail == (
        "2 orders in the last 10 minutes took longer than 1500 ms to reach zerodha. A stop or an "
        "exit may fill later than planned."
    )
    assert upstox.key == "dispatch:upstox:slow" and upstox.detail.startswith("1 order in the last")


def test_slow_orders_older_than_ten_minutes_raise_nothing():
    dispatch_latency.record("zerodha", 2.0, over_budget=True, now=time.monotonic() - 601)
    assert slow_dispatch_candidates() == []


async def test_the_watch_raises_slow_orders_while_the_market_is_open(db_session_factory, sent):
    dispatch_latency.record("zerodha", 2.0, over_budget=True)

    await _watch(db_session_factory, OPEN)

    (row,) = await _rows(db_session_factory)
    assert (row.key, row.severity, row.resolved_at) == ("dispatch:zerodha:slow", "warning", None)


async def test_a_look_reports_the_open_count_and_proves_it_ran(db_session_factory, sent):
    feed_health.record_rejection("zerodha", status_code=403, detail="x")
    engine_alert_watch_last_success_timestamp_seconds.set(0)

    await _watch(db_session_factory, OPEN)

    assert open_gauge.labels(severity="critical")._value.get() == 1
    assert open_gauge.labels(severity="warning")._value.get() == 0
    assert open_gauge.labels(severity="info")._value.get() == 0
    assert engine_alert_watch_last_success_timestamp_seconds._value.get() > 0


async def test_the_gauges_go_back_to_zero_when_everything_clears(db_session_factory, sent):
    feed_health.record_rejection("zerodha", status_code=403, detail="x")
    await _watch(db_session_factory, OPEN)
    feed_health.clear()

    await _watch(db_session_factory, OPEN + timedelta(minutes=1))

    assert open_gauge.labels(severity="critical")._value.get() == 0


async def test_the_watcher_is_one_job_a_minute_that_never_overlaps_itself(db_session_factory):
    from src.orchestration.engine_alert_watcher import (
        WATCH_INTERVAL_SECONDS,
        WATCH_JOB_ID,
        start_engine_alert_watcher,
    )

    scheduler = start_engine_alert_watcher(db_session_factory, redis=None)
    try:
        assert {job.id for job in scheduler.get_jobs()} == {WATCH_JOB_ID}
        job = scheduler.get_job(WATCH_JOB_ID)
        assert job.id == WATCH_JOB_ID == "engine_alert_watch"
        assert job.trigger.interval.total_seconds() == WATCH_INTERVAL_SECONDS == 60
        assert job.max_instances == 1  # a slow look is not started again on top of itself
        assert job.coalesce is True  # and a backlog of missed looks is one look
    finally:
        scheduler.shutdown(wait=False)
