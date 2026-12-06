"""One request budget per broker and endpoint class, shared by every caller in the process.

Before this module the adapters had a circuit breaker but no limiter: paper trading's quote poll,
the option chains and the Screener's sweeps each spent the broker's budget on their own, and
nothing stopped them adding up past it (docs/orderblock-analysis.md, section 4.4). Each adapter's
`_request` now waits here before a **read** (GET) reaches the broker.

Orders never wait here. Placing, modifying and cancelling go straight to the broker, so this
module can neither delay nor stop an order: that stays the safety layer's job alone
(docs/CLAUDE.md, rule 1).

The limits are the brokers' published ones, read 2026-12-05:
- Kite Connect (https://kite.trade/docs/connect/v3/exceptions/): quote endpoints 1 request/s,
  historical candles 3/s, everything else 10/s.
- Upstox (https://upstox.com/developer/api-documentation/rate-limiting/): standard APIs, which
  include quotes and historical candles, 50/s, 500/min and 2,000 per 30 minutes.

**A sliding-window log, not a token bucket.** Each window keeps the times of the requests it let
through; a request waits until every window has room. Unlike a token bucket, which lets a full
bucket out at once, this never lets more than the limit through in *any* window of that length,
which is how the brokers count. The log is per process: a deployment runs one backend process, and
a second one would need its own share of the budget (not built).
"""

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

Clock = Callable[[], float]
Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class Window:
    """At most `limit` requests in any `seconds`-long stretch."""

    limit: int
    seconds: float

    def __post_init__(self) -> None:
        if self.limit < 1 or self.seconds <= 0:
            raise ValueError("a window needs a limit of at least 1 and a positive length")


# (broker, endpoint class) -> windows. The endpoint class comes from `endpoint_class`.
BROKER_LIMITS: dict[tuple[str, str], tuple[Window, ...]] = {
    ("zerodha", "quote"): (Window(1, 1.0),),
    ("zerodha", "historical"): (Window(3, 1.0),),
    ("zerodha", "other"): (Window(10, 1.0),),
    ("upstox", "standard"): (Window(50, 1.0), Window(500, 60.0), Window(2000, 1800.0)),
}


def endpoint_class(broker: str, path: str) -> str:
    """Which of the broker's budgets a GET to `path` spends."""
    if broker == "zerodha":
        if path.startswith("/quote"):
            return "quote"
        if path.startswith("/instruments/historical"):
            return "historical"
        return "other"
    return "standard"


class SlidingWindowLimiter:
    """Waits until a request fits every window, then records it. Safe for concurrent callers:
    one lock orders them, so two callers can never both take the last place in a window."""

    def __init__(
        self,
        windows: tuple[Window, ...],
        *,
        clock: Clock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
    ):
        if not windows:
            raise ValueError("a limiter needs at least one window")
        self.windows = windows
        self._clock = clock
        self._sleep = sleep
        self._granted: deque[float] = deque()
        self._longest = max(w.seconds for w in windows)
        self._lock = asyncio.Lock()
        self.waited_seconds = 0.0  # total time callers spent waiting, for the status route

    def _wait_needed(self, now: float) -> float:
        while self._granted and now - self._granted[0] >= self._longest:
            self._granted.popleft()
        wait = 0.0
        for window in self.windows:
            recent = [t for t in self._granted if now - t < window.seconds]
            if len(recent) >= window.limit:
                # room opens when the oldest request that still counts leaves the window
                oldest = recent[len(recent) - window.limit]
                wait = max(wait, oldest + window.seconds - now)
        return wait

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = self._clock()
                wait = self._wait_needed(now)
                if wait <= 0:
                    self._granted.append(now)
                    return
                self.waited_seconds += wait
                await self._sleep(wait)


_limiters: dict[tuple[str, str], SlidingWindowLimiter] = {}
_enabled = True
_clock: Clock = time.monotonic
_sleep: Sleep = asyncio.sleep


def limiter_for(broker: str, path: str) -> SlidingWindowLimiter | None:
    """The shared limiter a GET to `path` on `broker` waits on, or None for a broker with no
    published limits here (or while limiting is off, as in the test suite)."""
    if not _enabled:
        return None
    key = (broker, endpoint_class(broker, path))
    windows = BROKER_LIMITS.get(key)
    if windows is None:
        return None
    limiter = _limiters.get(key)
    if limiter is None:
        limiter = _limiters[key] = SlidingWindowLimiter(windows, clock=_clock, sleep=_sleep)
    return limiter


async def wait_for_budget(broker: str, method: str, path: str) -> None:
    """Called by an adapter before every request; only reads wait."""
    if method.upper() != "GET":
        return
    limiter = limiter_for(broker, path)
    if limiter is not None:
        await limiter.acquire()


def set_rate_limiting(
    enabled: bool, *, clock: Clock = time.monotonic, sleep: Sleep = asyncio.sleep
) -> None:
    """Off in the test suite (tests/conftest.py), where mocked brokers answer at once and a real
    wait would only slow the run; the limiter's own tests turn it on with a fake clock."""
    global _enabled, _clock, _sleep
    _enabled = enabled
    _clock = clock
    _sleep = sleep
    _limiters.clear()


def limiter_waits() -> dict[str, float]:
    """Seconds callers have spent waiting per budget ("zerodha:quote") since the process began."""
    return {f"{b}:{c}": round(lim.waited_seconds, 3) for (b, c), lim in _limiters.items()}
