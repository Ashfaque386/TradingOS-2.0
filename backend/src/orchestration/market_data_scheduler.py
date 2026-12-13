"""Autonomous scheduling for every Build Spec §14 pipeline: APScheduler
drives ingestion without any manual trigger, mirroring Phase 7/9's
scheduler shape -- daily IST cron jobs plus a market-hours-gated interval
job. The explicit fix this phase makes over a prior build: incremental
daily ingestion, corporate actions ingestion, instrument master sync, and
intraday minute-bar ingestion are all wired into this scheduler from the
start, not left manual/dormant.

**Symbol universe**: there is no separate "watchlist" concept in this
codebase -- the set of symbols worth ingesting is exactly the symbols
currently in active use, i.e. every distinct `symbol` across active
`PaperTradingSubscription` and `LiveTradingSubscription` rows. A fresh
install with no subscriptions yet simply has nothing to ingest; every job
below no-ops (skips, no provenance row) rather than erroring on an empty
symbol list.

**Timing**: the daily reference-data jobs (incremental OHLCV, corporate
actions, instrument master) run in the evening, *after* NSE close
(15:30 IST) -- ingesting "today" only makes sense once today's session has
actually happened. Phase 7/9's existing 08:00 IST daily-signal jobs then
read that data the next morning, already ingested the evening before.
Catalog refresh and backup run later still, after the day's writes are
done.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import structlog
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select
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
from src.models.live_trading_subscription import LiveTradingSubscription
from src.models.paper_trading_subscription import PaperTradingSubscription
from src.notifications.dispatch import notify
from src.notifications.types import AlertLevel
from src.observability.correlation import with_job_correlation_id
from src.orchestration import market_data as market_data_orch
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
INCREMENTAL_DAILY_JOB_ID = "market_data_incremental_daily"
CORPORATE_ACTIONS_JOB_ID = "market_data_corporate_actions"
INSTRUMENT_MASTER_JOB_ID = "market_data_instrument_master"
INTRADAY_INGESTION_JOB_ID = "market_data_intraday_ingestion"
CATALOG_REFRESH_JOB_ID = "market_data_catalog_refresh"
BACKUP_JOB_ID = "market_data_backup"


async def _active_symbols(session_factory: async_sessionmaker[AsyncSession]) -> list[str]:
    async with session_factory() as db:
        paper = await db.execute(
            select(PaperTradingSubscription.symbol).where(
                PaperTradingSubscription.is_active.is_(True)
            )
        )
        live = await db.execute(
            select(LiveTradingSubscription.symbol).where(
                LiveTradingSubscription.is_active.is_(True)
            )
        )
        symbols = {row[0] for row in paper.all()} | {row[0] for row in live.all()}
    return sorted(symbols)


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


async def run_history_gap_repair_job(
    session_factory: async_sessionmaker[AsyncSession], provider: AnyMarketDataProvider, root: Path
) -> None:
    """07:30 IST on a trading day: every active symbol has enough real history and yesterday's bar.
    A symbol that could not be fetched is reported through the notification channels -- its
    subscription will otherwise just sit at `awaiting_history`."""
    today = datetime.now(IST).date()
    if not is_nse_trading_day(today):
        return
    symbols = await _active_symbols(session_factory)
    if not symbols:
        return
    async with session_factory() as db:
        results = await market_data_orch.run_history_gap_repair(
            db, provider=provider, root=root, symbols=symbols, as_of=today
        )
    failed = [r for r in results if r.status == "failed"]
    logger.info("market_data.history_gap_repair_job_ran", symbols=len(symbols), failed=len(failed))
    if failed:
        lines = [f"{(r.details or {}).get('symbol', '?')}: {r.error_message}" for r in failed]
        await notify(
            AlertLevel.DAILY,
            title="Price history could not be fetched",
            body=("Subscriptions on these symbols cannot signal until it is: " + "; ".join(lines))[
                :900
            ],
        )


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
