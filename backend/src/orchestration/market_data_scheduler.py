"""Autonomous scheduling for every Build Spec §14 pipeline: APScheduler
drives ingestion without any manual trigger, mirroring Phase 7/9's
scheduler shape -- daily IST cron jobs plus a market-hours-gated interval
job. The explicit fix this phase makes over a prior build: incremental
daily ingestion, corporate actions ingestion, instrument master sync, and
intraday minute-bar ingestion are all wired into this scheduler from the
start, not left manual/dormant.

**Symbol universe**: the stocks the orchestrator's playbooks traded, on paper or live, in the
last 30 days (src.orchestrator.trading.recent_symbols). A fresh install that has traded nothing
yet simply has nothing to ingest; every job below no-ops (skips, no provenance row) rather than
erroring on an empty symbol list. (Until December 2026 it was the older pipeline's active paper
and live subscriptions.)

**Timing**: the daily reference-data jobs (incremental OHLCV, corporate
actions, instrument master) run in the evening, *after* NSE close
(15:30 IST) -- ingesting "today" only makes sense once today's session has
actually happened. Phase 7/9's existing 08:00 IST daily-signal jobs then
read that data the next morning, already ingested the evening before.
Catalog refresh and backup run later still, after the day's writes are
done.
"""

import asyncio
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import structlog
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import get_settings
from src.data.broker_recordings import RECORDINGS_DIR, record_if_needed
from src.data.nse_calendar import is_nse_trading_day
from src.data.nse_lists import (
    NSE_LISTS_HOUR_IST,
    NSE_LISTS_JOB_ID,
    NSE_LISTS_MINUTE_IST,
    run_nse_lists_job,
)
from src.data.providers import AnyMarketDataProvider
from src.engine.paper_trading.market_hours import IST, is_market_open_ist
from src.notifications.dispatch import notify
from src.notifications.types import AlertLevel
from src.observability.correlation import with_job_correlation_id
from src.orchestration import market_data as market_data_orch
from src.orchestration.calendar_jobs import (
    NSE_CALENDAR_HOUR_IST,
    NSE_CALENDAR_JOB_ID,
    NSE_CALENDAR_MINUTE_IST,
    run_nse_calendar_job,
)
from src.orchestration.fo_prices_job import (
    FO_PRICES_JOB_ID,
    FO_PRICES_TIMES_IST,
    run_fo_prices_job,
)
from src.orchestration.fo_universe_job import (
    FO_UNIVERSE_HOUR_IST,
    FO_UNIVERSE_JOB_ID,
    FO_UNIVERSE_MINUTE_IST,
    run_fo_universe_job,
)
from src.orchestration.fundamentals_jobs import (
    FUNDAMENTALS_HOUR_IST,
    FUNDAMENTALS_JOB_ID,
    FUNDAMENTALS_MINUTE_IST,
    MACRO_HOUR_IST,
    MACRO_JOB_ID,
    MACRO_MINUTE_IST,
    run_fundamentals_job,
    run_macro_job,
)
from src.orchestration.holiday_reminder import HOLIDAY_REMINDER_JOB_ID, run_holiday_reminder_job
from src.orchestration.job_schedule import RUN_LATE_IF_MISSED
from src.orchestration.minute_history_job import EVERY_MINUTES as MINUTE_HISTORY_EVERY
from src.orchestration.minute_history_job import MINUTE_HISTORY_JOB_ID, run_minute_history_job
from src.security.secrets_store import SecretsStoreError, get_secrets_store

logger = structlog.get_logger(__name__)

INCREMENTAL_DAILY_HOUR_IST = 18
HISTORY_GAP_REPAIR_HOUR_IST = 7  # 07:30 IST: before the 08:00 daily signals
HISTORY_GAP_REPAIR_MINUTE_IST = 30
CORPORATE_ACTIONS_HOUR_IST = 18
CORPORATE_ACTIONS_MINUTE_IST = 5
INSTRUMENT_MASTER_HOUR_IST = 18
INSTRUMENT_MASTER_MINUTE_IST = 10
CATALOG_REFRESH_HOUR_IST = 22
BACKUP_HOUR_IST = 22
BACKUP_MINUTE_IST = 15
INTRADAY_INGESTION_INTERVAL_SECONDS = 300
HOLIDAY_REMINDER_HOUR_IST = 9
BROKER_RECORDING_JOB_ID = "broker_quote_recording"
# Upstox's quote answer with the market open, and after the close (src/data/broker_recordings.py).
BROKER_RECORDING_TIMES_IST = ((10, 30), (15, 50))
CORPORATE_ACTIONS_LOOKBACK_DAYS = 400

HISTORY_GAP_REPAIR_JOB_ID = "market_data_history_gap_repair"
# The 07:30 repair needs a broker, and a Zerodha token dies at 06:00: on 21, 22 and 23 Dec 2026
# every symbol failed with "no broker is connected" because the operator signs in later. So from
# 07:30 to the close the repair is tried every few minutes (and at once after a sign-in) until it
# has fetched for the day; it waits quietly while no broker is connected.
HISTORY_GAP_RETRY_JOB_ID = "market_data_history_gap_repair_retry"
HISTORY_GAP_RETRY_SECONDS = 300
HISTORY_GAP_WINDOW_IST = (time(7, 30), time(15, 30))
# Until this time the repair waits for the broker each symbol's history comes from.
HISTORY_GAP_WAIT_UNTIL_IST = time(9, 0)
HISTORY_GAP_MAX_FAILED_TRIES = 3  # a broker that is connected but refuses: stop for the day
INCREMENTAL_DAILY_JOB_ID = "market_data_incremental_daily"
CORPORATE_ACTIONS_JOB_ID = "market_data_corporate_actions"
INSTRUMENT_MASTER_JOB_ID = "market_data_instrument_master"
INTRADAY_INGESTION_JOB_ID = "market_data_intraday_ingestion"
CATALOG_REFRESH_JOB_ID = "market_data_catalog_refresh"
BACKUP_JOB_ID = "market_data_backup"


async def _active_symbols(session_factory: async_sessionmaker[AsyncSession]) -> list[str]:
    from src.orchestrator.trading import recent_symbols

    async with session_factory() as db:
        return await recent_symbols(db)


async def run_incremental_daily_job(
    session_factory: async_sessionmaker[AsyncSession], provider: AnyMarketDataProvider, root: Path
) -> None:
    symbols = await _active_symbols(session_factory)
    if not symbols:
        return
    as_of = datetime.now(IST).date()
    async with session_factory() as db:
        result = await market_data_orch.run_incremental_daily_ingestion(
            db, provider=provider, root=root, symbols=symbols, as_of=as_of
        )
    logger.info("market_data.incremental_daily_job_ran", status=result.status, symbols=len(symbols))
    from src.orchestrator import agent_work

    await agent_work.record(
        session_factory, "data-ingestion-agent", "data", str(result.status),
        f"Today's daily bars for {len(symbols)} traded symbol(s): {result.status}.",
    )  # fmt: skip


class HistoryRepairFailed(RuntimeError):
    """Every symbol failed with a broker connected: the run is recorded as failed, not done."""


@dataclass
class _RepairDay:
    day: date | None = None
    done: bool = False
    failed_tries: int = 0
    notified: bool = False


_repair_day = _RepairDay()
_repair_lock = asyncio.Lock()  # the 07:30 run and a retry never fetch at the same time


def broker_ready() -> bool:
    """Whether a broker can serve history now: stored, with a token that has not expired
    (src.data.market_data_factory.connected_adapters). The synthetic stack always can."""
    if get_settings().paper_trading_synthetic:
        return True
    from src.data.market_data_factory import connected_adapters

    return bool(connected_adapters())


def brokers_awaited(root: Path, symbols: list[str]) -> list[str]:
    """The brokers some of the symbols' history is pinned to (src.data.lake) that are not
    connected: another broker cannot fetch those, so signing in to it first (Upstox at 7:37:03 and
    Zerodha at 7:37:23 on 29 Dec 2026) failed them all and sent a false alert."""
    if get_settings().paper_trading_synthetic:
        return []
    from src.brokers.factory import KNOWN_BROKERS
    from src.data import lake
    from src.data.market_data_factory import connected_adapters

    sources = {lake.pinned_source(root, symbol) for symbol in symbols}
    pinned = [broker for broker in KNOWN_BROKERS if broker in sources]
    if not pinned:
        return []
    connected = {adapter.broker_name for adapter in connected_adapters()}
    return [broker for broker in pinned if broker not in connected]


async def run_history_gap_repair_job(
    session_factory: async_sessionmaker[AsyncSession], provider: AnyMarketDataProvider, root: Path
) -> None:
    """From 07:30 IST on a trading day, until it has fetched: every active symbol has enough real
    history and yesterday's bar. It waits while no broker is connected, and until 09:00 for the
    broker each symbol's history comes from; then it runs with what is there. A symbol that could
    not be fetched is reported once a day through the notification channels; a run where every
    symbol failed is raised as a failure so the jobs page shows it."""
    if _repair_lock.locked():
        return
    async with _repair_lock:
        await _repair_once(session_factory, provider, root)


async def _repair_once(
    session_factory: async_sessionmaker[AsyncSession], provider: AnyMarketDataProvider, root: Path
) -> None:
    now = datetime.now(IST)
    today = now.date()
    if not is_nse_trading_day(today):
        return
    opens, closes = HISTORY_GAP_WINDOW_IST
    if not opens <= now.time() <= closes:
        return
    state = _repair_day
    if state.day != today:
        state.day, state.done, state.failed_tries, state.notified = today, False, 0, False
    if state.done or state.failed_tries >= HISTORY_GAP_MAX_FAILED_TRIES:
        return
    if not broker_ready():
        logger.info("market_data.history_gap_repair_waiting_for_a_broker")
        return
    symbols = await _active_symbols(session_factory)
    if not symbols:
        state.done = True
        return
    if now.time() < HISTORY_GAP_WAIT_UNTIL_IST:
        awaited = await asyncio.to_thread(brokers_awaited, root, symbols)
        if awaited:
            logger.info("market_data.history_gap_repair_waiting_for_a_broker", brokers=awaited)
            return
    async with session_factory() as db:
        results = await market_data_orch.run_history_gap_repair(
            db, provider=provider, root=root, symbols=symbols, as_of=today
        )
    failed = [r for r in results if r.status == "failed"]
    logger.info("market_data.history_gap_repair_job_ran", symbols=len(symbols), failed=len(failed))
    from src.orchestrator import agent_work

    fetched = len(results) - len(failed)
    await agent_work.record(
        session_factory, "data-ingestion-agent", "data", "repaired" if fetched else "failed",
        f"Checked the price history of {len(results)} symbol(s) before the session (the last "
        f"{market_data_orch.REPAIR_WINDOW_DAYS} days read again): {fetched} fetched"
        + (f", {len(failed)} failed." if failed else "."),
    )  # fmt: skip
    if len(failed) < len(results):
        state.done = True
    else:
        state.failed_tries += 1
    if failed and not state.notified:
        state.notified = True
        lines = [f"{(r.details or {}).get('symbol', '?')}: {r.error_message}" for r in failed]
        await notify(
            AlertLevel.DAILY,
            title="Price history could not be fetched",
            body=("Subscriptions on these symbols cannot signal until it is: " + "; ".join(lines))[
                :900
            ],
        )
    if results and len(failed) == len(results):
        raise HistoryRepairFailed(
            f"all {len(failed)} symbols failed, the first with: {failed[0].error_message}"
        )


def wake_history_repair() -> None:
    """Runs the repair's next try now (after a broker sign-in); nothing if it is not scheduled."""
    from src.observability.scheduler_registry import get_all_schedulers

    for scheduler in get_all_schedulers().values():
        job = scheduler.get_job(HISTORY_GAP_RETRY_JOB_ID)
        if job is not None:
            job.modify(next_run_time=datetime.now(UTC))


async def run_corporate_actions_job(
    session_factory: async_sessionmaker[AsyncSession], provider: AnyMarketDataProvider
) -> None:
    symbols = await _active_symbols(session_factory)
    if not symbols:
        return
    since = datetime.now(IST).date() - timedelta(days=CORPORATE_ACTIONS_LOOKBACK_DAYS)
    async with session_factory() as db:
        result = await market_data_orch.run_corporate_actions_ingestion(
            db, provider=provider, symbols=symbols, since=since
        )
    logger.info("market_data.corporate_actions_job_ran", status=result.status, symbols=len(symbols))


async def run_instrument_master_job(
    session_factory: async_sessionmaker[AsyncSession], provider: AnyMarketDataProvider
) -> None:
    symbols = await _active_symbols(session_factory)
    if not symbols:
        return
    async with session_factory() as db:
        result = await market_data_orch.run_instrument_master_sync(
            db, provider=provider, symbols=symbols
        )
    logger.info("market_data.instrument_master_job_ran", status=result.status, symbols=len(symbols))


async def run_intraday_ingestion_job(
    session_factory: async_sessionmaker[AsyncSession], provider: AnyMarketDataProvider, root: Path
) -> None:
    if not is_market_open_ist():
        return
    symbols = await _active_symbols(session_factory)
    if not symbols:
        return
    day = datetime.now(IST).date()
    async with session_factory() as db:
        result = await market_data_orch.run_intraday_ingestion(
            db, provider=provider, root=root, symbols=symbols, day=day
        )
    logger.info(
        "market_data.intraday_ingestion_job_ran", status=result.status, symbols=len(symbols)
    )


async def run_catalog_refresh_job(
    session_factory: async_sessionmaker[AsyncSession], root: Path
) -> None:
    async with session_factory() as db:
        result = await market_data_orch.run_catalog_refresh(db, root=root)
    logger.info(
        "market_data.catalog_refresh_job_ran",
        daily_rows=result.details.get("ohlcv_daily_rows") if result.details else None,
        intraday_rows=result.details.get("ohlcv_intraday_rows") if result.details else None,
    )


async def run_backup_job(
    session_factory: async_sessionmaker[AsyncSession], root: Path, backup_root: Path
) -> None:
    async with session_factory() as db:
        result = await market_data_orch.run_nightly_backup(db, root=root, backup_root=backup_root)
    if result.status != "success":
        logger.warning("market_data.backup_job_failed_validation", error=result.error_message)
    else:
        logger.info("market_data.backup_job_ran", files=result.symbols_processed)


def start_market_data_scheduler(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    provider: AnyMarketDataProvider,
    root: Path,
    backup_root: Path,
) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler(timezone=IST)

    scheduler.add_job(
        with_job_correlation_id(HISTORY_GAP_REPAIR_JOB_ID, run_history_gap_repair_job),
        CronTrigger(
            hour=HISTORY_GAP_REPAIR_HOUR_IST,
            minute=HISTORY_GAP_REPAIR_MINUTE_IST,
            timezone=IST,
            day_of_week="mon-fri",
        ),
        args=[session_factory, provider, root],
        id=HISTORY_GAP_REPAIR_JOB_ID,
        replace_existing=True,
    )
    scheduler.add_job(
        with_job_correlation_id(HISTORY_GAP_RETRY_JOB_ID, run_history_gap_repair_job),
        "interval",
        seconds=HISTORY_GAP_RETRY_SECONDS,
        args=[session_factory, provider, root],
        id=HISTORY_GAP_RETRY_JOB_ID,
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    scheduler.add_job(
        with_job_correlation_id(INCREMENTAL_DAILY_JOB_ID, run_incremental_daily_job),
        CronTrigger(hour=INCREMENTAL_DAILY_HOUR_IST, minute=0, timezone=IST),
        args=[session_factory, provider, root],
        id=INCREMENTAL_DAILY_JOB_ID,
        replace_existing=True,
    )
    scheduler.add_job(
        with_job_correlation_id(CORPORATE_ACTIONS_JOB_ID, run_corporate_actions_job),
        CronTrigger(
            hour=CORPORATE_ACTIONS_HOUR_IST, minute=CORPORATE_ACTIONS_MINUTE_IST, timezone=IST
        ),
        args=[session_factory, provider],
        id=CORPORATE_ACTIONS_JOB_ID,
        replace_existing=True,
    )
    scheduler.add_job(
        with_job_correlation_id(INSTRUMENT_MASTER_JOB_ID, run_instrument_master_job),
        CronTrigger(
            hour=INSTRUMENT_MASTER_HOUR_IST, minute=INSTRUMENT_MASTER_MINUTE_IST, timezone=IST
        ),
        args=[session_factory, provider],
        id=INSTRUMENT_MASTER_JOB_ID,
        replace_existing=True,
    )
    scheduler.add_job(
        with_job_correlation_id(INTRADAY_INGESTION_JOB_ID, run_intraday_ingestion_job),
        "interval",
        seconds=INTRADAY_INGESTION_INTERVAL_SECONDS,
        args=[session_factory, provider, root],
        id=INTRADAY_INGESTION_JOB_ID,
        replace_existing=True,
    )
    scheduler.add_job(
        with_job_correlation_id(CATALOG_REFRESH_JOB_ID, run_catalog_refresh_job),
        CronTrigger(hour=CATALOG_REFRESH_HOUR_IST, minute=0, timezone=IST),
        args=[session_factory, root],
        id=CATALOG_REFRESH_JOB_ID,
        replace_existing=True,
        **RUN_LATE_IF_MISSED,  # housekeeping: still worth doing if the host slept through it
    )
    scheduler.add_job(
        with_job_correlation_id(BACKUP_JOB_ID, run_backup_job),
        CronTrigger(hour=BACKUP_HOUR_IST, minute=BACKUP_MINUTE_IST, timezone=IST),
        args=[session_factory, root, backup_root],
        id=BACKUP_JOB_ID,
        replace_existing=True,
        **RUN_LATE_IF_MISSED,  # housekeeping: still worth doing if the host slept through it
    )
    # Whether a year's movable holidays are missing (src/orchestration/holiday_reminder.py): once a
    # day, and once now, so a stack started in December says so at once.
    scheduler.add_job(
        with_job_correlation_id(HOLIDAY_REMINDER_JOB_ID, run_holiday_reminder_job),
        CronTrigger(hour=HOLIDAY_REMINDER_HOUR_IST, minute=0, timezone=IST),
        args=[session_factory],
        id=HOLIDAY_REMINDER_JOB_ID,
        replace_existing=True,
        next_run_time=datetime.now(UTC),
        **RUN_LATE_IF_MISSED,
    )

    # NSE's own holiday list, read every morning before the desk's day (src/orchestration/
    # calendar_jobs.py) and shortly after startup; the work is done only when it is due.
    scheduler.add_job(
        with_job_correlation_id(NSE_CALENDAR_JOB_ID, run_nse_calendar_job),
        CronTrigger(hour=NSE_CALENDAR_HOUR_IST, minute=NSE_CALENDAR_MINUTE_IST, timezone=IST),
        args=[session_factory],
        id=NSE_CALENDAR_JOB_ID,
        replace_existing=True,
        next_run_time=datetime.now(UTC) + timedelta(minutes=2),
        **RUN_LATE_IF_MISSED,
    )

    # Data for the fundamentals, valuation and macro agents (src/orchestration/fundamentals_jobs):
    # looked at daily and at startup, fetched only when due, so a missed day is made up.
    scheduler.add_job(
        with_job_correlation_id(FUNDAMENTALS_JOB_ID, run_fundamentals_job),
        CronTrigger(hour=FUNDAMENTALS_HOUR_IST, minute=FUNDAMENTALS_MINUTE_IST, timezone=IST),
        args=[session_factory, _active_symbols],
        id=FUNDAMENTALS_JOB_ID,
        replace_existing=True,
        next_run_time=datetime.now(UTC) + timedelta(minutes=3),
        **RUN_LATE_IF_MISSED,
    )
    scheduler.add_job(
        with_job_correlation_id(MACRO_JOB_ID, run_macro_job),
        CronTrigger(hour=MACRO_HOUR_IST, minute=MACRO_MINUTE_IST, timezone=IST),
        args=[session_factory],
        id=MACRO_JOB_ID,
        replace_existing=True,
        next_run_time=datetime.now(UTC) + timedelta(minutes=4),
        **RUN_LATE_IF_MISSED,
    )

    # The Screener's F&O universe and sectors (src/orchestration/fo_universe_job.py): daily before
    # the open, and once shortly after startup so a new stack has its list the same day.
    scheduler.add_job(
        with_job_correlation_id(FO_UNIVERSE_JOB_ID, run_fo_universe_job),
        CronTrigger(hour=FO_UNIVERSE_HOUR_IST, minute=FO_UNIVERSE_MINUTE_IST, timezone=IST),
        args=[session_factory],
        id=FO_UNIVERSE_JOB_ID,
        replace_existing=True,
        next_run_time=datetime.now(UTC) + timedelta(minutes=5),
        **RUN_LATE_IF_MISSED,
    )

    # NSE's F&O ban list and results calendar (src/data/nse_lists.py), for the day-trading risk
    # budget: before the open, and once shortly after startup.
    scheduler.add_job(
        with_job_correlation_id(NSE_LISTS_JOB_ID, run_nse_lists_job),
        CronTrigger(hour=NSE_LISTS_HOUR_IST, minute=NSE_LISTS_MINUTE_IST, timezone=IST),
        args=[session_factory],
        id=NSE_LISTS_JOB_ID,
        replace_existing=True,
        next_run_time=datetime.now(UTC) + timedelta(minutes=6),
        **RUN_LATE_IF_MISSED,
    )

    # NSE's closing prices of every future and option (src/orchestration/fo_prices_job.py): in the
    # evening once they are out, in the morning for a day the machine was off, and shortly after
    # startup, which also fetches the past days the research plays.
    for n, (hour, minute) in enumerate(FO_PRICES_TIMES_IST):
        job_id = FO_PRICES_JOB_ID if n == 0 else f"{FO_PRICES_JOB_ID}_morning"
        soon = {"next_run_time": datetime.now(UTC) + timedelta(minutes=7)} if n == 0 else {}
        scheduler.add_job(
            with_job_correlation_id(job_id, run_fo_prices_job),
            CronTrigger(hour=hour, minute=minute, timezone=IST),
            args=[session_factory],
            id=job_id,
            replace_existing=True,
            **soon,
            **RUN_LATE_IF_MISSED,
        )

    # Years of one-minute prices for the rule tests (src/orchestration/minute_history_job.py): it
    # looks often and works only in the evening, after the day's study.
    scheduler.add_job(
        with_job_correlation_id(MINUTE_HISTORY_JOB_ID, run_minute_history_job),
        IntervalTrigger(minutes=MINUTE_HISTORY_EVERY),
        args=[session_factory],
        id=MINUTE_HISTORY_JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )

    for hour, minute in BROKER_RECORDING_TIMES_IST:
        job_id = f"{BROKER_RECORDING_JOB_ID}_{hour:02d}{minute:02d}"
        scheduler.add_job(
            with_job_correlation_id(job_id, run_broker_recording_job),
            CronTrigger(day_of_week="mon-fri", hour=hour, minute=minute, timezone=IST),
            id=job_id,
            replace_existing=True,
        )

    scheduler.start()
    return scheduler


async def run_broker_recording_job() -> None:
    """Records Upstox's quote answer while one of that kind (open, after the close) is still
    missing and Upstox is connected; nothing otherwise. Never raises."""
    try:
        credentials = get_secrets_store().get_credentials("upstox")
    except SecretsStoreError:
        credentials = None
    root = Path(get_settings().postgres_backup_path) / RECORDINGS_DIR
    try:
        await record_if_needed(root, credentials)
    except Exception:  # noqa: BLE001 - tried again at the next time
        logger.exception("broker_recordings.failed")
