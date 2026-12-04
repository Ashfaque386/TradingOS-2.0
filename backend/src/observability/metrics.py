"""Prometheus metrics (Build Spec §19): "WS latency, agent node duration,
order dispatch latency, LLM token usage, trading-holiday gauge" -- exactly
those five, each wired at the one real choke point every corresponding
Phase 6/3/8/3/10 subsystem already funnels through, so no call site
outside this module needs to know a metric exists.

`GET /metrics` (src/api/routes/health.py) exposes these in the standard
Prometheus text exposition format, unauthenticated -- the conventional
posture for a scrape endpoint (network-level access control, not
app-level RBAC, is how a real deployment would restrict it; Build Spec
§20's RBAC table has no role for "metrics scraper" and inventing one would
be over-engineering for a self-hosted, solo-operator deployment).
"""

import asyncio
from datetime import datetime

import structlog
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

from src.data.nse_calendar import is_nse_trading_day
from src.engine.paper_trading.market_hours import IST

logger = structlog.get_logger(__name__)

# How long each HTTP request took, by route template (never the raw path, so an id in a URL does
# not become a new series; requests that matched no route are one "unmatched" series). Recorded by
# src.observability.request_metrics.RequestMetricsMiddleware. Added after the 2026-11-21 review:
# until then API latency could only be read off a browser's network panel.
http_request_duration_seconds = Histogram(
    "tradingos_http_request_duration_seconds",
    "HTTP request duration, by method, route template and status class",
    ["method", "route", "status_class"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)

# WebSocket / tick-relay latency (Build Spec §8's WebSocketLatencyGuard,
# 100ms default threshold -- see src.engine.risk.latency_guard).
ws_latency_seconds = Histogram(
    "tradingos_ws_latency_seconds",
    "Observed WebSocket/tick-relay latency",
    buckets=(0.01, 0.025, 0.05, 0.075, 0.1, 0.15, 0.2, 0.5, 1.0),
)

# Paper-trading tick pipeline, measured stage by stage (quotes are polled, not streamed): how long
# the batched broker quote call takes, how old the exchange says a quote was when it arrived, how
# old a tick is when the drain job reaches it, and how long until its processing finished. These
# are what decides whether polling is fast enough, or a broker WebSocket feed is worth building.
paper_quote_fetch_seconds = Histogram(
    "tradingos_paper_quote_fetch_seconds",
    "Duration of one batched broker quote call",
    labelnames=("broker", "outcome"),
    buckets=(0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0),
)
paper_quote_exchange_lag_seconds = Histogram(
    "tradingos_paper_quote_exchange_lag_seconds",
    "Age of a quote's own exchange timestamp when it was received (brokers that send one)",
    labelnames=("broker",),
    buckets=(0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0, 300.0, 900.0, 3600.0),
)
paper_quote_exchange_lag_unusable_total = Counter(
    "tradingos_paper_quote_exchange_lag_unusable_total",
    "Quotes whose exchange timestamp was missing, unreadable, or in the future",
    labelnames=("broker", "reason"),
)
paper_quotes_refused_exchange_stale_total = Counter(
    "tradingos_paper_quotes_refused_exchange_stale_total",
    "Quotes refused because the exchange's own stamp on them was from a previous day, or older "
    "than PAPER_QUOTE_MAX_EXCHANGE_AGE_SECONDS",
    labelnames=("broker",),
)
paper_tick_age_seconds = Histogram(
    "tradingos_paper_tick_age_seconds",
    "Age of a tick (time since it was fetched) when the drain job reached it",
    buckets=(0.5, 1.0, 2.0, 3.0, 5.0, 8.0, 10.0, 15.0, 20.0, 30.0, 60.0, 120.0),
)
paper_tick_to_decision_seconds = Histogram(
    "tradingos_paper_tick_to_decision_seconds",
    "Time from a tick being fetched to its processing (any resulting orders) finishing",
    buckets=(0.5, 1.0, 2.0, 3.0, 5.0, 8.0, 10.0, 15.0, 20.0, 30.0, 60.0, 120.0),
)
paper_ticks_skipped_stale_total = Counter(
    "tradingos_paper_ticks_skipped_stale_total",
    "Ticks not acted on because they were older than PAPER_TICK_MAX_AGE_SECONDS",
)

# LangGraph node execution duration (Build Spec §7.2's 13-node pipeline),
# labeled by node name -- src.agents.graph.build_graph's per-node wrapper
# is the single place every node call passes through.
agent_node_duration_seconds = Histogram(
    "tradingos_agent_node_duration_seconds",
    "LangGraph node execution duration",
    labelnames=("node",),
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0),
)

# Order dispatch latency (tick -> broker handoff), measured against
# settings.order_dispatch_latency_budget_ms -- src.brokers.resilient.
# ResilientBrokerAdapter.place_order is the one function every order
# submission (Phase 8 Shadow Mode, Phase 9 live trading) goes through.
order_dispatch_latency_seconds = Histogram(
    "tradingos_order_dispatch_latency_seconds",
    "Broker order dispatch latency (tick to broker handoff)",
    labelnames=("broker",),
    buckets=(0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 2.0, 5.0),
)
order_dispatch_budget_breached_total = Counter(
    "tradingos_order_dispatch_budget_breached_total",
    "Order dispatches that exceeded the documented latency budget",
    labelnames=("broker",),
)

# LLM token usage (Build Spec §7.1's multi-provider router), labeled by
# provider and prompt/completion -- src.agents.llm_router.LlmRouter.complete
# is the single choke point every agent's LLM call passes through.
llm_token_usage_total = Counter(
    "tradingos_llm_token_usage_total",
    "LLM tokens consumed, by provider and token type",
    labelnames=("provider", "token_type"),
)

# 1 when today is NOT an NSE trading day (weekend or holiday), 0 when it
# is -- named to match Build Spec §19's literal "trading-holiday gauge",
# not a generic "market open" gauge (see src.data.nse_calendar for what
# "trading day" means here, honest calendar gaps included).
trading_holiday_gauge = Gauge(
    "tradingos_trading_holiday",
    "1 if today is not an NSE trading day (weekend or known holiday), else 0",
)

TRADING_HOLIDAY_GAUGE_UPDATE_INTERVAL_SECONDS = 300

# Engine alerts (src.orchestration.engine_alerts): what the engine currently needs a person for,
# and proof that the watcher which looks for it is alive. The watcher's own staleness is a
# Prometheus rule (EngineAlertWatcherStalled), so a stopped watcher does not look like a quiet day.
engine_alerts_open = Gauge(
    "tradingos_engine_alerts_open",
    "Engine alert episodes currently open, by severity",
    labelnames=("severity",),
)
engine_alerts_opened_total = Counter(
    "tradingos_engine_alerts_opened_total",
    "Engine alert episodes opened, by who raised them and how serious",
    labelnames=("source", "severity"),
)
engine_alert_watch_last_success_timestamp_seconds = Gauge(
    "tradingos_engine_alert_watch_last_success_timestamp_seconds",
    "Unix time the engine-alert watcher last completed a look (0 until its first)",
)

# Backups (src.orchestration.backup_scheduler): the age of the newest usable backup of each kind
# ("postgres", "lake") and whether that is older than BACKUP_STALE_AFTER_HOURS. The job's own
# failure raises an engine alert; this is what notices a job that never ran at all.
backup_newest_ok_age_seconds = Gauge(
    "tradingos_backup_newest_ok_age_seconds",
    "Age of the newest usable backup, by kind (absent while there is none)",
    labelnames=("kind",),
)
backup_stale = Gauge(
    "tradingos_backup_stale",
    "1 if the newest usable backup is older than BACKUP_STALE_AFTER_HOURS, or none has been made "
    "since this process started that long ago, by kind",
    labelnames=("kind",),
)
wal_archive_last_archived_age_seconds = Gauge(
    "tradingos_wal_archive_last_archived_age_seconds",
    "Seconds since Postgres last archived a WAL segment (absent before the first)",
)
wal_archive_problem = Gauge(
    "tradingos_wal_archive_problem",
    "1 when WAL archiving is off, failing, or not keeping up while changes wait",
)


# Audit archive (src.orchestration.audit_scheduler): 1 while the job's last run failed, 0 after
# it succeeds; for the divergence check, a run that finds the archive and the database apart
# also sets 1. Without it, a stuck archive is only visible in the backend log (2026-11-20 to
# 2026-12-03, a torn write made both jobs fail every run and nothing alerted).
audit_archive_failing = Gauge(
    "tradingos_audit_archive_failing",
    "1 if the audit archive job's last run failed (or, for the divergence check, found a "
    "divergence), 0 if it succeeded, by job (sweep, divergence)",
    labelnames=("job",),
)


def render_latest_metrics() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST


def _update_trading_holiday_gauge() -> None:
    today = datetime.now(IST).date()  # the market's calendar day, not UTC's
    trading_holiday_gauge.set(0 if is_nse_trading_day(today) else 1)


async def _trading_holiday_gauge_loop() -> None:
    while True:
        try:
            _update_trading_holiday_gauge()
        except Exception:  # noqa: BLE001 - a metrics-update failure must never crash the loop
            logger.exception("metrics.trading_holiday_gauge_update_failed")
        await asyncio.sleep(TRADING_HOLIDAY_GAUGE_UPDATE_INTERVAL_SECONDS)


def trading_holiday_gauge_updater() -> asyncio.Task[None]:
    _update_trading_holiday_gauge()  # set an immediate value at startup, don't wait a full interval
    return asyncio.create_task(_trading_holiday_gauge_loop())
