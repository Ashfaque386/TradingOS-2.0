"""The shared broker limiter (src/brokers/rate_limit.py): every read waits for room in the broker's
published budget, concurrent callers never take more than it together, and orders never wait.

A fake clock stands in for time: `sleep` moves it forward, so a run that would take minutes of real
waiting finishes at once and every grant time is exact.
"""

import asyncio
from collections.abc import Iterator

import httpx
import pytest

from src.brokers.base import (
    MAX_QUOTE_BATCH_SIZE,
    BrokerCredentials,
    OrderRequest,
    OrderSide,
)
from src.brokers.rate_limit import (
    BROKER_LIMITS,
    SlidingWindowLimiter,
    Window,
    endpoint_class,
    limiter_for,
    limiter_waits,
    set_rate_limiting,
    wait_for_budget,
)
from src.brokers.zerodha import ZerodhaKiteAdapter

_CREDENTIALS = BrokerCredentials(api_key="k", access_token="t")


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds
        await asyncio.sleep(0)  # let other callers queue up, as a real sleep would


@pytest.fixture
def clock() -> Iterator[FakeClock]:
    fake = FakeClock()
    set_rate_limiting(True, clock=fake, sleep=fake.sleep)
    yield fake
    set_rate_limiting(False)


def _most_in_any_window(grants: list[float], seconds: float) -> int:
    return max(sum(1 for t in grants if start <= t < start + seconds) for start in grants)


async def _grants(limiter: SlidingWindowLimiter, clock: FakeClock, n: int) -> list[float]:
    times: list[float] = []

    async def one() -> None:
        await limiter.acquire()
        times.append(clock.now)

    await asyncio.gather(*(one() for _ in range(n)))
    return sorted(times)


# ---- the limiter on its own ----


async def test_one_a_second_lets_one_through_each_second():
    clock = FakeClock()
    limiter = SlidingWindowLimiter((Window(1, 1.0),), clock=clock, sleep=clock.sleep)

    assert await _grants(limiter, clock, 5) == [0.0, 1.0, 2.0, 3.0, 4.0]
    assert limiter.waited_seconds == pytest.approx(4.0)


async def test_concurrent_callers_together_never_exceed_the_limit_in_any_window():
    clock = FakeClock()
    limiter = SlidingWindowLimiter((Window(3, 1.0),), clock=clock, sleep=clock.sleep)

    grants = await _grants(limiter, clock, 30)

    assert len(grants) == 30
    assert _most_in_any_window(grants, 1.0) == 3
    assert grants[-1] == pytest.approx(9.0)  # 30 requests at 3 a second: none wasted either


async def test_upstox_three_windows_all_hold_at_once():
    clock = FakeClock()
    windows = BROKER_LIMITS[("upstox", "standard")]
    limiter = SlidingWindowLimiter(windows, clock=clock, sleep=clock.sleep)

    grants = await _grants(limiter, clock, 620)

    assert _most_in_any_window(grants, 1.0) == 50
    assert _most_in_any_window(grants, 60.0) == 500
    # the 501st waits for the first minute's first request to leave the window
    assert grants[500] == pytest.approx(60.0)


def test_a_window_needs_a_limit_and_a_length():
    with pytest.raises(ValueError):
        Window(0, 1.0)
    with pytest.raises(ValueError):
        Window(1, 0.0)
    with pytest.raises(ValueError):
        SlidingWindowLimiter(())


@pytest.mark.parametrize(
    ("broker", "path", "budget"),
    [
        ("zerodha", "/quote", "quote"),
        ("zerodha", "/quote/ltp", "quote"),
        ("zerodha", "/instruments/historical/408065/minute", "historical"),
        ("zerodha", "/instruments/NFO", "other"),
        ("zerodha", "/portfolio/positions", "other"),
        ("upstox", "/market-quote/quotes", "standard"),
        ("upstox", "/historical-candle/NSE_EQ|X/1minute/2026-12-04/2026-12-04", "standard"),
    ],
)
def test_each_path_spends_the_budget_its_broker_counts_it_against(broker, path, budget):
    assert endpoint_class(broker, path) == budget


# ---- through the shared registry and the adapters ----


async def test_orders_never_wait_and_reads_do(clock):
    for _ in range(3):
        await wait_for_budget("zerodha", "POST", "/orders/regular")
        await wait_for_budget("zerodha", "PUT", "/orders/regular/1")
        await wait_for_budget("zerodha", "DELETE", "/orders/regular/1")
    assert clock.now == 0.0

    for _ in range(3):
        await wait_for_budget("zerodha", "GET", "/quote")
    assert clock.now == pytest.approx(2.0)
    assert limiter_waits() == {"zerodha:quote": pytest.approx(2.0)}


async def test_a_quote_and_a_candle_request_spend_separate_budgets(clock):
    await wait_for_budget("zerodha", "GET", "/quote")
    for _ in range(3):
        await wait_for_budget("zerodha", "GET", "/instruments/historical/1/minute")
    assert clock.now == 0.0  # three candle calls fit their own 3/s, untouched by the quote


async def test_the_zerodha_adapter_waits_before_a_read_and_places_an_order_at_once(clock):
    seen: list[tuple[str, float]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, clock.now))
        if request.method == "POST":
            return httpx.Response(200, json={"data": {"order_id": "1"}})
        keys = request.url.params.get_list("i")
        return httpx.Response(200, json={"data": {k: {"last_price": 10.0} for k in keys}})

    adapter = ZerodhaKiteAdapter(_CREDENTIALS, transport=httpx.MockTransport(handler))
    await adapter.get_quotes(["INFY"])
    await adapter.get_quotes(["TCS"])
    await adapter.place_order(OrderRequest(symbol="INFY", side=OrderSide.BUY, quantity=1))

    assert seen == [("GET", 0.0), ("GET", 1.0), ("POST", 1.0)]


def test_with_limiting_off_there_is_no_limiter():
    set_rate_limiting(False)
    assert limiter_for("zerodha", "/quote") is None
    assert limiter_for("someother", "/x") is None


# ---- the Screener's bigger quote batch ----


async def test_a_caller_may_ask_for_the_documented_500_and_no_more():
    sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        keys = request.url.params.get_list("i")
        sizes.append(len(keys))
        return httpx.Response(200, json={"data": {k: {"last_price": 10.0} for k in keys}})

    adapter = ZerodhaKiteAdapter(_CREDENTIALS, transport=httpx.MockTransport(handler))
    symbols = [f"S{i}" for i in range(670)]

    quotes = await adapter.get_quotes(symbols, batch_size=MAX_QUOTE_BATCH_SIZE)

    assert sizes == [500, 170] and len(quotes) == 670
    with pytest.raises(ValueError):
        await adapter.get_quotes(symbols, batch_size=MAX_QUOTE_BATCH_SIZE + 1)
