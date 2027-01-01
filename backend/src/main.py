import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from src.agents.scheduler import start_heartbeat_loop
from src.api.paging import TOTAL_COUNT_HEADER
from src.api.router import api_router
from src.api.routes.health import router as health_router
from src.core.config import get_settings
from src.core.db import AsyncSessionLocal
from src.core.operator_settings import apply_stored as apply_stored_operating_values
from src.core.redis_client import get_redis
from src.core.security import warn_if_signing_key_weak
from src.core.signing_key_rotation import rotate_if_signing_key_weak
from src.data.market_data_factory import get_market_data_provider
from src.data.nse_holiday_store import load_at_startup as load_settings_holidays
from src.data.nse_special_session_store import load_at_startup as load_special_sessions
from src.gateway.apply import apply_config_from_file
from src.gateway.watcher import ConfigWatcher
from src.memory.service import get_memory_service
from src.memory.settings_store import source_from_factory
from src.models.agent_config_version import ConfigVersionStatus
from src.observability.audit_middleware import AuditLoggingMiddleware
from src.observability.correlation import CorrelationIdMiddleware
from src.observability.logging import configure_logging
from src.observability.metrics import trading_holiday_gauge_updater
from src.observability.rate_limit_middleware import RateLimitMiddleware
from src.observability.request_metrics import RequestMetricsMiddleware
from src.observability.scheduled_job_history import attach_run_history_listener
from src.observability.scheduler_registry import (
    get_all_schedulers,
    register_scheduler,
    unregister_all,
)
from src.observability.security_headers import SecurityHeadersMiddleware
from src.orchestration.audit_scheduler import start_audit_scheduler
from src.orchestration.backup_scheduler import (
    backup_catch_up,
    backup_gauge_updater,
    start_backup_scheduler,
)
from src.orchestration.engine_alert_watcher import start_engine_alert_watcher
from src.orchestration.investor_reporting_scheduler import (
    investor_report_catch_up,
    start_investor_reporting_scheduler,
)
from src.orchestration.job_schedule import keep_schedulers_awake
from src.orchestration.job_schedule_store import apply_stored_overrides
from src.orchestration.market_data_scheduler import start_market_data_scheduler
from src.orchestration.notification_scheduler import start_notification_scheduler
from src.orchestration.risk_monitor_scheduler import start_risk_monitor_scheduler
from src.orchestration.screener_minute_scheduler import start_screener_minute_scheduler
from src.orchestrator.lessons import catch_up as lessons_catch_up
from src.orchestrator.scheduler import start_orchestrator_scheduler

configure_logging()

settings = get_settings()
logger = structlog.get_logger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    config_path = Path(settings.agent_gateway_config_path)

    async with AsyncSessionLocal() as session:
        result = await apply_config_from_file(session, config_path, source="startup")

    if result.status == ConfigVersionStatus.ACTIVE:
        logger.info("agent_gateway.startup_config_applied", version=result.version_id)
    else:
        # Never crash the app over a bad seed config — it starts with no
        # gateway state loaded (matches hot-reload's "keep running" rule).
        logger.warning(
            "agent_gateway.startup_config_rejected",
            version=result.version_id,
            errors=result.errors,
        )

    # What the operator set in Settings (operating values, NSE holidays) goes on before any
    # scheduler starts, since they read it. Neither may stop the app starting: the values then stay
    # on their defaults, and the log says why.
    try:
        applied_values = await apply_stored_operating_values(AsyncSessionLocal)
        if applied_values:
            logger.info("operator_settings.applied", keys=applied_values)
    except Exception:  # noqa: BLE001 - the defaults apply instead
        logger.exception("operator_settings.not_applied")
    try:  # the orchestrator's money limits, changed in Settings > Risk limits
        from src.orchestration.risk_limits import apply_stored_limits

        async with AsyncSessionLocal() as limits_db:
            applied_limits = await apply_stored_limits(limits_db)
        if applied_limits:
            logger.info("risk_limits.applied", names=applied_limits)
    except Exception:  # noqa: BLE001 - the defaults apply instead
        logger.exception("risk_limits.not_applied")
    try:  # what the evening research may test (Strategy > Research), after the limits it obeys
        from src.orchestrator.research_ranges import apply_stored as apply_stored_ranges

        await apply_stored_ranges(AsyncSessionLocal)
    except Exception:  # noqa: BLE001 - the ranges the code starts with apply instead
        logger.exception("research_ranges.not_applied")
    try:
        await load_settings_holidays(AsyncSessionLocal)
    except Exception:  # noqa: BLE001 - the calendar keeps its fixed and file holidays
        logger.exception("nse_holidays.not_loaded")
    try:
        await load_special_sessions(AsyncSessionLocal)
    except Exception:  # noqa: BLE001 - the Screener then knows the regular session only
        logger.exception("nse_special_sessions.not_loaded")

    try:  # a study or a backtest the last stop cut off, before a job could start a new one
        from src.orchestrator.research import close_cut_off

        await close_cut_off(AsyncSessionLocal)
    except Exception:  # noqa: BLE001 - it then still says "running"; the next start tries again
        logger.exception("orchestrator.cut_off_not_closed")

    # The memory's saved model, for the jobs that write to it without a request (the daily report's
    # lesson): until 1 Jan 2027 only opening the Memory page connected it, and no lesson was kept.
    get_memory_service().bind_override_source(source_from_factory(AsyncSessionLocal))

    # A stored signing key anyone could know (the public placeholder) is replaced here, before the
    # first request: every session ends once, and the audit log and the log say so. If that fails,
    # the old warning still says where the fix is; neither may stop the app starting.
    try:
        async with AsyncSessionLocal() as session:
            await rotate_if_signing_key_weak(session)
    except Exception:  # noqa: BLE001 - the warning below takes over
        logger.exception("security.jwt_signing_key_rotation_failed")
        try:
            async with AsyncSessionLocal() as session:
                await warn_if_signing_key_weak(session)
        except Exception:  # noqa: BLE001 - a diagnostic must never stop the app starting
            logger.warning("security.jwt_signing_key_check_failed")

    watcher = ConfigWatcher(config_path)
    watcher.start()

    redis = get_redis()
    heartbeat_task = start_heartbeat_loop(AsyncSessionLocal)

    # Market Data & Data Lake (Build Spec §14): the daily bars, NSE's lists and their backups.
    data_lake_root = Path(settings.data_lake_path)
    market_data_scheduler = start_market_data_scheduler(
        AsyncSessionLocal,
        provider=get_market_data_provider(),
        root=data_lake_root,
        backup_root=Path(settings.data_lake_backup_path),
    )

    # Audit archive + chain-divergence verification (Build Spec §19).
    audit_scheduler = start_audit_scheduler(
        AsyncSessionLocal, archive_root=Path(settings.audit_archive_path)
    )
    trading_holiday_task = trading_holiday_gauge_updater()

    # Nightly Postgres backup (Phase 7): a dump and a manifest on a volume of its own, retention,
    # and an engine alert the night it fails.
    backup_scheduler = start_backup_scheduler(
        AsyncSessionLocal,
        root=Path(settings.postgres_backup_path),
        database_url=settings.database_url,
    )
    # What notices a night the job never ran (an engine alert while a backup is overdue); a failed
    # run raises its own.
    backup_gauge_task = backup_gauge_updater(
        Path(settings.postgres_backup_path),
        Path(settings.data_lake_backup_path),
        AsyncSessionLocal,
    )
    # A night the machine was off made no backup; once started, a backup over a day old is made up.
    backup_catch_up_task = backup_catch_up(
        AsyncSessionLocal,
        Path(settings.postgres_backup_path),
        database_url=settings.database_url,
    )

    # Automatic kill switch (Phase 3): reads each mode's equity every minute while the market is
    # open and once at the close, and trips the switch when the drawdown reaches the applied limit.
    risk_monitor_scheduler = start_risk_monitor_scheduler(AsyncSessionLocal, redis=redis)

    # Engine alerts: a minute-by-minute look at what the brokers say about the stored credentials.
    engine_alert_scheduler = start_engine_alert_watcher(AsyncSessionLocal, redis=redis)

    # Daily summary alert (Build Spec §18) -- the one alert level with no
    # single triggering event; kill-switch/sign-off/go-live fire
    # synchronously from the real code paths that produce them instead.
    notification_scheduler = start_notification_scheduler(AsyncSessionLocal)

    # The minute Screener (analytics only; off until switched on in Settings > Screener).
    screener_minute_scheduler = start_screener_minute_scheduler(AsyncSessionLocal, redis=redis)
    register_scheduler("screener_minute", screener_minute_scheduler)  # no run history: 5 s jobs
    # The Trading Day Orchestrator (off until switched on in Settings or on the Today screen).
    orchestrator_scheduler = start_orchestrator_scheduler(AsyncSessionLocal)
    register_scheduler("orchestrator", orchestrator_scheduler)  # no run history: 5 s ticks
    investor_reporting_scheduler = start_investor_reporting_scheduler(AsyncSessionLocal)
    # A Monday the machine was off made no report; once started, the missed weeks are written.
    investor_report_catch_up_task = investor_report_catch_up(AsyncSessionLocal)

    # A lesson the memory could not take on its evening is stored now.
    lessons_catch_up_task = lessons_catch_up(AsyncSessionLocal)

    # Phase 19 (docs/phase19-audit.md Part 1.2): registers every real
    # APScheduler instance so GET /api/v1/system/scheduled-jobs can read
    # their live next_run_time -- the audit's own finding was that no
    # cadence for any of these was surfaced anywhere in the UI.
    for name, scheduler in (
        ("market_data", market_data_scheduler),
        ("audit", audit_scheduler),
        ("backups", backup_scheduler),
        ("risk_monitor", risk_monitor_scheduler),
        ("engine_alerts", engine_alert_scheduler),
        ("notification", notification_scheduler),
        ("investor_reporting", investor_reporting_scheduler),
    ):
        register_scheduler(name, scheduler)
        # Phase 22 (docs/phase20-old-vs-new-comparison.md item 20): a
        # durable record of each job's real firings, since APScheduler
        # itself keeps none once a firing completes.
        attach_run_history_listener(scheduler, name, AsyncSessionLocal)

    # Every scheduler looks at the wall clock again each minute, so a host that slept runs what is
    # due on waking instead of hours later (src.orchestration.job_schedule).
    scheduler_wake_task = asyncio.create_task(keep_schedulers_awake(get_all_schedulers))

    # A schedule an administrator chose in the console is kept, and applied here on top of the
    # code's own (which is remembered first, so "restore the default" has something to restore). It
    # must never stop the app starting: the jobs then run on the code's schedule, and the log says
    # why.
    try:
        applied_schedules = await apply_stored_overrides(AsyncSessionLocal, get_all_schedulers())
        if applied_schedules:
            logger.info("scheduled_job_overrides.applied", jobs=applied_schedules)
    except Exception:  # noqa: BLE001 - the jobs run on the code's schedule instead
        logger.exception("scheduled_job_overrides.not_applied")

    yield

    heartbeat_task.cancel()
    trading_holiday_task.cancel()
    backup_gauge_task.cancel()
    scheduler_wake_task.cancel()
    backup_catch_up_task.cancel()
    investor_report_catch_up_task.cancel()
    lessons_catch_up_task.cancel()
    market_data_scheduler.shutdown(wait=False)
    audit_scheduler.shutdown(wait=False)
    backup_scheduler.shutdown(wait=False)
    risk_monitor_scheduler.shutdown(wait=False)
    engine_alert_scheduler.shutdown(wait=False)
    notification_scheduler.shutdown(wait=False)
    screener_minute_scheduler.shutdown(wait=False)
    orchestrator_scheduler.shutdown(wait=False)
    investor_reporting_scheduler.shutdown(wait=False)
    unregister_all()
    watcher.stop()


# /docs, /redoc and /openapi.json describe every route to anyone who can reach the port, so they
# exist only when API_DOCS_ENABLED is set. (`app.openapi()`, which the test suite and the wiring
# guard use, still works.)
app = FastAPI(
    title="TradingOS 2.0 API",
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/docs" if settings.api_docs_enabled else None,
    redoc_url="/redoc" if settings.api_docs_enabled else None,
    openapi_url="/openapi.json" if settings.api_docs_enabled else None,
)

# Read by src.observability.audit_middleware.AuditLoggingMiddleware, which
# runs as pure ASGI middleware outside FastAPI's dependency-injection graph
# and so can't use Depends(get_session_factory)/dependency_overrides the
# way route handlers do; tests override this attribute directly instead
# (see tests/conftest.py's db_session_factory fixture).
app.state.db_session_factory = AsyncSessionLocal

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # Readable by the console (a browser hides other headers from a cross-origin page): how long to
    # wait after a 429 (the rate limiter sets the same on its own responses), and how many rows a
    # paged list matches in all.
    expose_headers=["Retry-After", TOTAL_COUNT_HEADER],
)
# Middleware wraps in reverse registration order -- CorrelationIdMiddleware
# (added last) is outermost, so a correlation ID is bound before anything
# else runs; AuditLoggingMiddleware (added just before it) sees that same
# ID via write_audit_entry's automatic contextvar pickup. RateLimitMiddleware
# sits between the two so a 429 it returns still carries a correlation ID
# (needs CorrelationIdMiddleware to have already run) but is rejected
# before AuditLoggingMiddleware or any route does real work.
app.add_middleware(AuditLoggingMiddleware)
app.add_middleware(RateLimitMiddleware)
# Times every request, the rate-limited ones included (it wraps RateLimitMiddleware).
app.add_middleware(RequestMetricsMiddleware)
app.add_middleware(CorrelationIdMiddleware)
# Outermost, so even a response built by a middleware inside it (the rate limiter's 429) carries
# them.
app.add_middleware(SecurityHeadersMiddleware)

app.include_router(health_router)
app.include_router(api_router)
