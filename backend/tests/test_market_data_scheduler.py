"""APScheduler wiring tests for Build Spec §14's pipelines: symbols are
the stocks the playbooks really traded lately (never a fabricated universe), an
empty symbol set no-ops every job cleanly, the intraday job is
market-hours gated the same way Phase 7/9's tick jobs are, and the daily
ingestion job genuinely skips an NSE holiday end-to-end through the
scheduler's own entry point (not just the orchestration function it
calls).
"""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.data import lake
from src.data.nse_calendar import is_nse_trading_day
from src.data.providers import FakeMarketDataProvider
from src.models.dataset_freshness_record import DatasetFreshnessRecord
from src.models.orchestrator_trade import OrchestratorTrade
from src.orchestration import market_data_scheduler as scheduler_module

# The daily job ingests "today in IST" (`datetime.now(IST).date()`) and, correctly,
# does nothing on a day NSE is closed. A test that lets the real clock decide
# whether anything gets ingested passes on weekdays and fails every weekend and
# exchange holiday -- so these tests pin the scheduler's "today" instead.
_TRADING_DAY = date(2026, 9, 16)  # a Wednesday, not on config/nse_holidays.json
_WEEKEND_DAY = date(2026, 9, 19)  # a Saturday


def _freeze_scheduler_today(monkeypatch: pytest.MonkeyPatch, day: date) -> None:
    class _FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(day.year, day.month, day.day, 19, 0, tzinfo=tz)

    monkeypatch.setattr(scheduler_module, "datetime", _FrozenDatetime)


async def _traded(db_session_factory, symbol: str, *, mode: str = "paper", days_ago: int = 0):
    """A closed playbook trade in `symbol`, `days_ago` days back."""
    at = datetime.now(UTC) - timedelta(days=days_ago)
    async with db_session_factory() as db:
        db.add(
            OrchestratorTrade(
                day=at.date(),
                mode=mode,
                playbook="orb",
                symbol=symbol,
                side="buy",
                quantity=1,
                entry_at=at,
                entry_price=100.0,
                stop=99.0,
                target=102.0,
                flat_by="15:10",
                status="closed",
            )
        )
        await db.commit()


async def test_active_symbols_is_empty_with_no_trades(
    db_session_factory: async_sessionmaker[AsyncSession],
):
    symbols = await scheduler_module._active_symbols(db_session_factory)
    assert symbols == []


async def test_active_symbols_are_what_the_playbooks_traded_in_the_last_30_days(
    db_session_factory: async_sessionmaker[AsyncSession],
):
    await _traded(db_session_factory, "PAPERSTOCK")
    await _traded(db_session_factory, "LIVESTOCK", mode="live", days_ago=3)
    await _traded(db_session_factory, "REPLAYSTOCK", mode="replay")
    await _traded(db_session_factory, "OLDSTOCK", days_ago=40)

    symbols = await scheduler_module._active_symbols(db_session_factory)
    assert symbols == ["LIVESTOCK", "PAPERSTOCK"]


async def test_daily_job_no_ops_with_no_active_symbols(
    db_session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
):
    provider = FakeMarketDataProvider()
    await scheduler_module.run_incremental_daily_job(
        db_session_factory, provider, tmp_path / "lake"
    )
    assert lake.all_parquet_files(tmp_path / "lake") == []


async def test_daily_job_ingests_for_the_traded_symbols(
    db_session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    assert is_nse_trading_day(_TRADING_DAY), "fixture date must be a real NSE trading day"
    _freeze_scheduler_today(monkeypatch, _TRADING_DAY)
    await _traded(db_session_factory, "DEMOSTOCK")
    provider = FakeMarketDataProvider()
    root = tmp_path / "lake"

    await scheduler_module.run_incremental_daily_job(db_session_factory, provider, root)

    async with db_session_factory() as db:
        result = await db.execute(
            select(DatasetFreshnessRecord).where(DatasetFreshnessRecord.symbol == "DEMOSTOCK")
        )
        rows = result.scalars().all()
    assert len(rows) == 1


async def test_daily_job_ingests_nothing_on_a_day_nse_is_closed(
    db_session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """The behaviour that made the test above date-dependent: on a weekend
    (or exchange holiday) the job runs, records that it skipped, and writes no
    freshness rows -- never a fabricated bar for a day that had no session."""
    assert not is_nse_trading_day(_WEEKEND_DAY)
    _freeze_scheduler_today(monkeypatch, _WEEKEND_DAY)
    await _traded(db_session_factory, "DEMOSTOCK")
    root = tmp_path / "lake"

    await scheduler_module.run_incremental_daily_job(
        db_session_factory, FakeMarketDataProvider(), root
    )

    async with db_session_factory() as db:
        rows = (await db.execute(select(DatasetFreshnessRecord))).scalars().all()
    assert rows == []
    assert lake.all_parquet_files(root) == []


async def test_intraday_job_skips_when_market_closed(
    db_session_factory: async_sessionmaker[AsyncSession], tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(scheduler_module, "is_market_open_ist", lambda: False)
    await _traded(db_session_factory, "DEMOSTOCK")
    root = tmp_path / "lake"

    await scheduler_module.run_intraday_ingestion_job(
        db_session_factory, FakeMarketDataProvider(), root
    )

    assert lake.all_parquet_files(root) == []


async def test_intraday_job_ingests_when_market_open(
    db_session_factory: async_sessionmaker[AsyncSession], tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(scheduler_module, "is_market_open_ist", lambda: True)
    await _traded(db_session_factory, "DEMOSTOCK")
    root = tmp_path / "lake"

    await scheduler_module.run_intraday_ingestion_job(
        db_session_factory, FakeMarketDataProvider(), root
    )

    assert len(lake.all_parquet_files(root)) == 1


async def test_daily_job_skips_nse_holiday_via_real_calendar(
    db_session_factory: async_sessionmaker[AsyncSession], tmp_path: Path, monkeypatch
):
    await _traded(db_session_factory, "DEMOSTOCK")
    root = tmp_path / "lake"

    # Freeze "today" (as the job computes it) to a real fixed-date NSE
    # holiday (Republic Day) so this exercises the scheduler's own IST
    # "as_of = now" computation, not just the orchestration function with
    # an explicit date passed in.
    class _FrozenDatetime:
        @staticmethod
        def now(tz=None):
            import datetime as dt

            return dt.datetime(2026, 1, 26, 10, 0, tzinfo=tz)

    monkeypatch.setattr(scheduler_module, "datetime", _FrozenDatetime)

    await scheduler_module.run_incremental_daily_job(
        db_session_factory, FakeMarketDataProvider(), root
    )

    assert lake.all_parquet_files(root) == []


# ---- the morning history repair: waits for a broker, runs once it can, until it has fetched ----


class _Provenance:
    def __init__(self, symbol: str, status: str, error: str | None = None):
        self.status, self.error_message, self.details = status, error, {"symbol": symbol}


@pytest.fixture
def repair(monkeypatch: pytest.MonkeyPatch, db_session_factory):
    """The repair job with its clock at 08:00 IST on a trading day, its broker, results and
    messages under the test's control."""

    class _At:
        hour, minute = 8, 0

    class _FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            d = _TRADING_DAY
            return datetime(d.year, d.month, d.day, _At.hour, _At.minute, tzinfo=tz)

    monkeypatch.setattr(scheduler_module, "datetime", _FrozenDatetime)
    monkeypatch.setattr(scheduler_module, "_repair_day", scheduler_module._RepairDay())
    state = {"ready": False, "results": [_Provenance("DEMOSTOCK", "success")], "runs": 0}
    sent: list[str] = []

    async def fake_repair(db, *, provider, root, symbols, as_of):
        state["runs"] += 1
        return state["results"]

    async def fake_notify(level, *, title, body, details=None):
        sent.append(body)
        return []

    async def symbols(_factory):
        return ["DEMOSTOCK"]

    monkeypatch.setattr(scheduler_module, "broker_ready", lambda: state["ready"])
    monkeypatch.setattr(scheduler_module.market_data_orch, "run_history_gap_repair", fake_repair)
    monkeypatch.setattr(scheduler_module, "notify", fake_notify)
    monkeypatch.setattr(scheduler_module, "_active_symbols", symbols)

    async def run():
        await scheduler_module.run_history_gap_repair_job(
            db_session_factory, FakeMarketDataProvider(), Path("lake")
        )

    return state, sent, run, _At


async def test_the_repair_waits_quietly_until_a_broker_is_connected(repair):
    """21-23 Dec 2026: the 07:30 run found no broker (the token died at 06:00) and every symbol
    failed. Now it waits, says nothing, and runs at the first try after the sign-in."""
    state, sent, run, _ = repair
    await run()
    assert state["runs"] == 0 and sent == []
    state["ready"] = True
    await run()
    assert state["runs"] == 1


async def test_the_repair_runs_once_a_day_after_it_has_fetched(repair):
    state, _, run, _ = repair
    state["ready"] = True
    await run()
    await run()
    assert state["runs"] == 1


async def test_the_repair_stays_inside_its_morning_to_close_window(repair):
    state, _, run, at = repair
    state["ready"] = True
    at.hour, at.minute = 7, 0
    await run()
    at.hour, at.minute = 15, 45
    await run()
    assert state["runs"] == 0


async def test_a_repair_where_every_symbol_failed_is_a_failure_and_says_so_once(repair):
    state, sent, run, _ = repair
    state["ready"] = True
    state["results"] = [_Provenance("DEMOSTOCK", "failed", "HTTP 500")]
    for _ in range(scheduler_module.HISTORY_GAP_MAX_FAILED_TRIES):
        with pytest.raises(scheduler_module.HistoryRepairFailed, match="HTTP 500"):
            await run()
    await run()  # a broker that keeps refusing: left alone for the rest of the day
    assert state["runs"] == scheduler_module.HISTORY_GAP_MAX_FAILED_TRIES
    assert len(sent) == 1 and "DEMOSTOCK: HTTP 500" in sent[0]


async def test_a_repair_with_some_symbols_fetched_is_done_and_names_the_rest(repair):
    state, sent, run, _ = repair
    state["ready"] = True
    state["results"] = [_Provenance("A", "success"), _Provenance("B", "failed", "no data")]
    await run()
    await run()
    assert state["runs"] == 1 and len(sent) == 1 and "B: no data" in sent[0]


async def test_the_repair_waits_until_nine_for_the_broker_the_history_comes_from(
    repair, monkeypatch
):
    """29 Dec 2026: Upstox was signed in to at 7:37:03 and Zerodha, which all 22 stocks' history
    comes from, at 7:37:23. The run between them failed for every one and sent a false alert."""
    state, sent, run, at = repair
    state["ready"] = True
    awaited = ["zerodha"]
    monkeypatch.setattr(scheduler_module, "brokers_awaited", lambda root, symbols: awaited)
    await run()
    assert state["runs"] == 0 and sent == []
    awaited.clear()
    await run()
    assert state["runs"] == 1


async def test_the_repair_runs_at_nine_with_the_brokers_there_are(repair, monkeypatch):
    state, sent, run, at = repair
    state["ready"] = True
    state["results"] = [_Provenance("A", "success"), _Provenance("B", "failed", "pinned")]
    monkeypatch.setattr(scheduler_module, "brokers_awaited", lambda root, symbols: ["zerodha"])
    at.hour, at.minute = 8, 59
    await run()
    assert state["runs"] == 0
    at.hour, at.minute = 9, 0
    await run()
    assert state["runs"] == 1 and "B: pinned" in sent[0]


def test_only_a_broker_that_history_comes_from_is_waited_for(monkeypatch, tmp_path):
    from src.core.config import get_settings
    from src.data import market_data_factory

    class _Broker:
        def __init__(self, name: str) -> None:
            self.broker_name = name

    pins = {"INFY": "zerodha", "TCS": "zerodha", "NEW": None}
    connected = [_Broker("upstox")]
    monkeypatch.setattr(get_settings(), "paper_trading_synthetic", False)
    monkeypatch.setattr(lake, "pinned_source", lambda root, symbol: pins[symbol])
    monkeypatch.setattr(market_data_factory, "connected_adapters", lambda: connected)
    assert scheduler_module.brokers_awaited(tmp_path, ["INFY", "TCS", "NEW"]) == ["zerodha"]
    assert scheduler_module.brokers_awaited(tmp_path, ["NEW"]) == []
    connected.append(_Broker("zerodha"))
    assert scheduler_module.brokers_awaited(tmp_path, ["INFY"]) == []
    connected.clear()
    monkeypatch.setattr(get_settings(), "paper_trading_synthetic", True)
    assert scheduler_module.brokers_awaited(tmp_path, ["INFY"]) == []


@pytest.fixture
def paused(monkeypatch: pytest.MonkeyPatch):
    """The scheduler starts paused: its start-up jobs (the holiday reminder runs at once) must not
    run here with no session factory and reach the app's own database engine."""
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    start = AsyncIOScheduler.start
    monkeypatch.setattr(
        AsyncIOScheduler, "start", lambda self, paused=False: start(self, paused=True)
    )


async def test_the_repair_retries_every_five_minutes_beside_the_0730_run(tmp_path: Path, paused):
    scheduler = scheduler_module.start_market_data_scheduler(
        None,  # type: ignore[arg-type]
        provider=FakeMarketDataProvider(),
        root=tmp_path,
        backup_root=tmp_path,
    )
    try:
        retry = scheduler.get_job(scheduler_module.HISTORY_GAP_RETRY_JOB_ID)
        assert retry is not None and retry.trigger.interval.total_seconds() == 300
        assert scheduler.get_job(scheduler_module.HISTORY_GAP_REPAIR_JOB_ID) is not None
    finally:
        scheduler.shutdown(wait=False)


async def test_a_sign_in_brings_the_next_try_forward(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paused
):
    from src.observability import scheduler_registry

    scheduler = scheduler_module.start_market_data_scheduler(
        None,  # type: ignore[arg-type]
        provider=FakeMarketDataProvider(),
        root=tmp_path,
        backup_root=tmp_path,
    )
    monkeypatch.setattr(scheduler_registry, "_SCHEDULERS", {"market_data": scheduler})
    try:
        before = scheduler.get_job(scheduler_module.HISTORY_GAP_RETRY_JOB_ID).next_run_time
        scheduler_module.wake_history_repair()
        after = scheduler.get_job(scheduler_module.HISTORY_GAP_RETRY_JOB_ID).next_run_time
        assert after < before
    finally:
        scheduler.shutdown(wait=False)
