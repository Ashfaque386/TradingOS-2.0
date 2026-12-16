"""How long orders have taken to reach the broker lately, kept in this process.

Every order the broker adapter sends (src.brokers.resilient.ResilientBrokerAdapter.place_order) is
recorded here with how long it took and whether that was over the budget
(`ORDER_DISPATCH_LATENCY_BUDGET_MS`). System vitals reads the percentiles over the last five
minutes, and the engine alert watcher raises a warning while any order in the last ten minutes was
over budget. (Until December 2026 both came from Prometheus; the app now keeps the few numbers it
needs itself.)

Only the last hour is kept, so memory stays bounded however many orders go out.
"""

import time
from collections import deque
from dataclasses import dataclass
from threading import Lock

KEEP_SECONDS = 3600
VITALS_WINDOW_SECONDS = 300
ALERT_WINDOW_SECONDS = 600


@dataclass(frozen=True, slots=True)
class _Dispatch:
    at: float  # time.monotonic()
    seconds: float
    broker: str
    over_budget: bool


_dispatches: deque[_Dispatch] = deque()
_lock = Lock()


def _trim(now: float) -> None:
    while _dispatches and now - _dispatches[0].at > KEEP_SECONDS:
        _dispatches.popleft()


def record(broker: str, seconds: float, *, over_budget: bool, now: float | None = None) -> None:
    moment = time.monotonic() if now is None else now
    with _lock:
        _dispatches.append(_Dispatch(moment, seconds, broker, over_budget))
        _trim(moment)


def _within(window_seconds: float, now: float | None) -> list[_Dispatch]:
    moment = time.monotonic() if now is None else now
    with _lock:
        _trim(moment)
        return [d for d in _dispatches if moment - d.at <= window_seconds]


def _percentile(sorted_values: list[float], fraction: float) -> float:
    """Nearest-rank percentile of an already sorted, non-empty list."""
    rank = max(1, -(-len(sorted_values) * fraction // 1))  # ceil without float surprises
    return sorted_values[int(rank) - 1]


def percentiles_ms(
    window_seconds: float = VITALS_WINDOW_SECONDS, *, now: float | None = None
) -> dict[str, float | None]:
    """p50 and p95 in milliseconds over the window; None for both when nothing was sent."""
    values = sorted(d.seconds * 1000 for d in _within(window_seconds, now))
    if not values:
        return {"order_dispatch_p50_ms": None, "order_dispatch_p95_ms": None}
    return {
        "order_dispatch_p50_ms": round(_percentile(values, 0.50), 2),
        "order_dispatch_p95_ms": round(_percentile(values, 0.95), 2),
    }


def over_budget_by_broker(
    window_seconds: float = ALERT_WINDOW_SECONDS, *, now: float | None = None
) -> dict[str, int]:
    """How many orders each broker took longer than the budget to accept, within the window."""
    counts: dict[str, int] = {}
    for dispatch in _within(window_seconds, now):
        if dispatch.over_budget:
            counts[dispatch.broker] = counts.get(dispatch.broker, 0) + 1
    return counts


def reset() -> None:
    """For tests."""
    with _lock:
        _dispatches.clear()
