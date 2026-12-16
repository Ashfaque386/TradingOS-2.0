"""System Vitals (Phase 17 real-world testing pass): the JSON summary
behind `GET /api/v1/system/vitals`, replacing Phase 16 Follow-up E's
Prometheus-Counter-derived design (the old `build_vitals_summary`, since
removed) with one that reads each figure the way its own semantics
actually require, instead of forcing every number through a Counter's
since-process-start shape:

- **Host CPU/memory** are current-value gauges -- there is no "since
  start" question for a gauge, so these are read directly via `psutil`
  against the API process's own OS view. Never derived from a Prometheus
  metric: none of the five this app tracks (src.observability.metrics)
  are host-level.
- **LLM token usage "today"** is deliberately NOT derived from
  `tradingos_llm_token_usage_total` (a real Prometheus Counter, but
  cumulative since process start, not calendar-day-scoped). Instead,
  `src.agents.llm_router` writes a second, purpose-built running total
  here on every real completion -- a Redis key per provider per IST
  calendar day (`tokens:{provider}:{YYYY-MM-DD}`), expiring after a few
  days. The Prometheus counter is untouched and keeps serving
  Grafana/long-term monitoring unchanged; this is a second, small write
  path alongside it, not a replacement.
- **Order-dispatch latency** is the p50/p95 of the orders sent in the last
  five minutes, from the record the broker adapter keeps in this process
  (src.observability.dispatch_latency). It used to be queried from
  Prometheus; the app runs without one since December 2026. Nothing sent
  in the window reports both as `None`, never a fabricated `0.0`.

IST, not UTC, is the calendar this module uses for "today" -- same
convention Phase 16 Follow-up F's "today's realized P&L" established for
an Indian-markets operator, and the same `IST` zone
`src.engine.paper_trading.market_hours` already defines.
"""

from datetime import UTC, datetime
from typing import Any

import psutil
import structlog
from redis.asyncio import Redis

from src.engine.paper_trading.market_hours import IST, is_market_open_ist, next_market_event
from src.observability import dispatch_latency

logger = structlog.get_logger(__name__)

_PROCESS_STARTED_AT = datetime.now(UTC)

# A few days, per the resolution -- long enough that a slow day's figure
# doesn't vanish before anyone looks, short enough that stale per-day keys
# don't accumulate forever in Redis.
TOKEN_USAGE_KEY_TTL_SECONDS = 3 * 24 * 3600


def _token_usage_key(provider: str, *, today: str | None = None) -> str:
    day = today if today is not None else datetime.now(IST).date().isoformat()
    return f"tokens:{provider}:{day}"


async def record_token_usage_today(redis: Redis, provider: str, tokens: int) -> None:
    """Best-effort: a Redis failure here must never break an LLM call --
    the caller (src.agents.llm_router) already recorded the same tokens
    to the real Prometheus counter regardless of what happens here."""
    if tokens <= 0:
        return
    try:
        key = _token_usage_key(provider)
        await redis.incrby(key, tokens)
        await redis.expire(key, TOKEN_USAGE_KEY_TTL_SECONDS)
    except Exception as exc:  # noqa: BLE001 - never let a metrics write break the caller
        logger.warning("vitals.record_token_usage_failed", provider=provider, error=str(exc))


async def get_token_usage_today(redis: Redis, providers: list[str]) -> dict[str, int]:
    """Only returns entries for providers with a real, non-zero count
    today -- a provider nothing has called yet is honestly absent, never
    a fabricated `0`."""
    if not providers:
        return {}
    keys = [_token_usage_key(provider) for provider in providers]
    try:
        values = await redis.mget(keys)
    except Exception as exc:  # noqa: BLE001 - Redis unreachable -> honestly empty, not fabricated
        logger.warning("vitals.get_token_usage_failed", error=str(exc))
        return {}
    return {
        provider: int(value)
        for provider, value in zip(providers, values, strict=True)
        if value is not None
    }


def get_host_vitals() -> dict[str, Any]:
    memory = psutil.virtual_memory()
    return {
        "cpu_percent": psutil.cpu_percent(interval=None),
        "memory_percent": memory.percent,
        "memory_used_mb": round(memory.used / (1024 * 1024), 1),
        "uptime_seconds": round((datetime.now(UTC) - _PROCESS_STARTED_AT).total_seconds(), 1),
    }


async def build_system_vitals(
    *,
    redis: Redis,
    token_usage_providers: list[str],
    latency_budget_ms: float,
    active_provider: str | None,
    provider_health: list[dict[str, Any]],
) -> dict[str, Any]:
    now = datetime.now(UTC)
    token_usage_today = await get_token_usage_today(redis, token_usage_providers)
    latency = dispatch_latency.percentiles_ms()
    return {
        "host": get_host_vitals(),
        "llm": {
            "active_provider": active_provider,
            "token_usage_today": token_usage_today,
            "provider_health": provider_health,
        },
        "latency": {
            "order_dispatch_p50_ms": latency["order_dispatch_p50_ms"],
            "order_dispatch_p95_ms": latency["order_dispatch_p95_ms"],
            "window": "5m",
            "budget_ms": latency_budget_ms,
        },
        "market": {
            "is_open": is_market_open_ist(now),
            "next_event_at": next_market_event(now).isoformat(),
        },
        "as_of": now.isoformat(),
    }
