"""An engine alert Prometheus raised is closed once Alertmanager no longer has it firing, even when
Alertmanager's "resolved" message never arrived (seen live on 2026-12-03: a stale-backup alert
stayed open for hours after a backup was made, across an Alertmanager restart)."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from src.models.engine_alert_event import EngineAlertEvent
from src.orchestration import alertmanager_reconcile as reconcile
from src.orchestration.alertmanager_reconcile import (
    CLOSE_AFTER_SECONDS,
    RECONCILE_JOB_ID,
    alertmanager_firing_fingerprints,
    reconcile_alertmanager_episodes,
)
from src.orchestration.engine_alert_watcher import start_engine_alert_watcher

T0 = datetime(2026, 12, 2, 17, 0, tzinfo=UTC)
SETTLE = timedelta(seconds=CLOSE_AFTER_SECONDS)


@pytest.fixture(autouse=True)
def _fresh_memory():
    reconcile.forget_missing()
    yield
    reconcile.forget_missing()


@pytest.fixture
def notices(monkeypatch):
    sent: list[str] = []

    async def _notify(level, *, title, body, details=None):
        sent.append(title)

    monkeypatch.setattr("src.orchestration.engine_alerts.notify", _notify)
    return sent


async def _episode(db_session_factory, fingerprint, *, source="alertmanager", opened=T0):
    async with db_session_factory() as db:
        row = EngineAlertEvent(
            key=f"alertmanager:{fingerprint}" if source == "alertmanager" else fingerprint,
            source=source,
            kind="PostgresBackupStale",
            severity="critical",
            title="The newest Postgres backup is too old",
            detail="",
            opened_at=opened,
            last_seen_at=opened,
            notified_at=opened,
        )
        db.add(row)
        await db.commit()
        return row.id


async def _resolved_at(db_session_factory, row_id):
    async with db_session_factory() as db:
        return (await db.get(EngineAlertEvent, row_id)).resolved_at


def _firing(*fingerprints):
    async def fetch():
        return set(fingerprints)

    return fetch


async def test_an_episode_missing_from_alertmanager_for_15_minutes_is_closed_and_announced(
    db_session_factory, notices
):
    row_id = await _episode(db_session_factory, "abc")
    first = T0 + SETTLE  # old enough, but this is the first look that misses it
    assert (
        await reconcile_alertmanager_episodes(db_session_factory, fetch_firing=_firing(), now=first)
        == 0
    )
    assert await _resolved_at(db_session_factory, row_id) is None

    almost = first + SETTLE - timedelta(seconds=1)
    assert (
        await reconcile_alertmanager_episodes(
            db_session_factory, fetch_firing=_firing(), now=almost
        )
        == 0
    )

    closed = await reconcile_alertmanager_episodes(
        db_session_factory, fetch_firing=_firing(), now=first + SETTLE
    )
    assert closed == 1
    assert await _resolved_at(db_session_factory, row_id) == first + SETTLE
    assert len(notices) == 1  # the same "cleared" notice the webhook sends


async def test_one_that_is_still_firing_or_comes_back_is_left_open(db_session_factory, notices):
    firing_id = await _episode(db_session_factory, "still")
    flapping_id = await _episode(db_session_factory, "back")
    now = T0 + SETTLE
    await reconcile_alertmanager_episodes(
        db_session_factory, fetch_firing=_firing("still"), now=now
    )
    # Listed again (Alertmanager caught up after a restart): its absence is forgotten.
    now += SETTLE
    await reconcile_alertmanager_episodes(
        db_session_factory, fetch_firing=_firing("still", "back"), now=now
    )
    now += SETTLE
    await reconcile_alertmanager_episodes(
        db_session_factory, fetch_firing=_firing("still"), now=now
    )

    assert await _resolved_at(db_session_factory, firing_id) is None
    assert await _resolved_at(db_session_factory, flapping_id) is None
    assert notices == []


async def test_a_fresh_episode_is_not_closed_before_alertmanager_has_had_time(db_session_factory):
    row_id = await _episode(db_session_factory, "new", opened=T0)
    for minutes in (0, 5, 10, 14):
        await reconcile_alertmanager_episodes(
            db_session_factory, fetch_firing=_firing(), now=T0 + timedelta(minutes=minutes)
        )
    assert await _resolved_at(db_session_factory, row_id) is None


async def test_nothing_is_closed_when_alertmanager_cannot_be_asked(db_session_factory):
    row_id = await _episode(db_session_factory, "abc")

    async def unreachable():
        return None

    for step in range(4):
        await reconcile_alertmanager_episodes(
            db_session_factory, fetch_firing=unreachable, now=T0 + SETTLE * (step + 1)
        )
    assert await _resolved_at(db_session_factory, row_id) is None


async def test_the_watchers_own_episodes_are_not_touched(db_session_factory):
    row_id = await _episode(db_session_factory, "watcher:stale-feed", source="watcher")
    for step in range(3):
        await reconcile_alertmanager_episodes(
            db_session_factory, fetch_firing=_firing(), now=T0 + SETTLE * (step + 1)
        )
    assert await _resolved_at(db_session_factory, row_id) is None


# ---- asking Alertmanager ----


def _transport(handler):
    return httpx.MockTransport(handler)


async def test_the_fingerprints_of_active_alerts_are_read_with_silenced_and_inhibited_ones():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json=[{"fingerprint": "a1"}, {"fingerprint": "b2"}])

    got = await alertmanager_firing_fingerprints(
        base_url="http://am:9093/", transport=_transport(handler)
    )
    assert got == {"a1", "b2"}
    assert seen["url"].startswith("http://am:9093/api/v2/alerts?")
    for flag in ("active=true", "silenced=true", "inhibited=true"):
        assert flag in seen["url"]


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(503, text="down"),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"alerts": []}),
        httpx.Response(200, json=[{"labels": {}}]),
    ],
)
async def test_an_error_or_an_unexpected_answer_is_none(response):
    got = await alertmanager_firing_fingerprints(
        base_url="http://am:9093", transport=_transport(lambda request: response)
    )
    assert got is None


async def test_no_alertmanager_configured_is_none():
    assert await alertmanager_firing_fingerprints(base_url="") is None


async def test_a_connection_failure_is_none():
    def handler(request):
        raise httpx.ConnectError("refused")

    got = await alertmanager_firing_fingerprints(
        base_url="http://am:9093", transport=_transport(handler)
    )
    assert got is None


async def test_the_watcher_scheduler_runs_the_reconcile_every_five_minutes(db_session_factory):
    scheduler = start_engine_alert_watcher(db_session_factory, redis=None, price_provider=None)  # type: ignore[arg-type]
    try:
        job = scheduler.get_job(RECONCILE_JOB_ID)
        assert job is not None
        assert job.trigger.interval == timedelta(seconds=300)
    finally:
        scheduler.shutdown(wait=False)


async def test_closed_rows_are_written(db_session_factory, notices):
    row_id = await _episode(db_session_factory, "abc")
    await reconcile_alertmanager_episodes(
        db_session_factory, fetch_firing=_firing(), now=T0 + SETTLE
    )
    await reconcile_alertmanager_episodes(
        db_session_factory, fetch_firing=_firing(), now=T0 + 2 * SETTLE
    )
    async with db_session_factory() as fresh:
        row = (
            await fresh.scalars(select(EngineAlertEvent).where(EngineAlertEvent.id == row_id))
        ).one()
    assert row.resolved_at is not None and row.resolution_notified_at is not None
