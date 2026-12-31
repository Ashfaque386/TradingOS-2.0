"""Wires Phase 6's `BrokerCircuitBreaker` (src.engine.risk.circuit_breaker)
to real broker adapters (Build Spec §13): `ResilientBrokerAdapter` wraps
any `BrokerAdapter` and routes every network-calling method through one
breaker instance, so 3 consecutive `BrokerServerError`s (a 5xx) open the
circuit and further calls are refused for a 1-minute cooldown rather than
hammering a broker that's already down. `build_order_payload` is a pure,
local, no-network method and deliberately bypasses the breaker entirely
-- it can't fail against the broker at all, so counting it would be
meaningless.

This is the same `BrokerCircuitBreaker` class Phase 6 built and tested
against its own `FakeBrokerAdapter` -- nothing here reimplements the
open/cooldown/half-open state machine, only adapts the richer Phase 8
`BrokerAdapter` surface (nine network-calling methods, not just
`send_order`) onto that one breaker's generic `call(fn)`.
"""

import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import date
from typing import Any, TypeVar

from src.brokers import feed_health
from src.brokers.base import (
    QUOTE_BATCH_SIZE,
    BrokerAdapter,
    BrokerAuthError,
    BrokerOrder,
    BrokerOrderResult,
    BrokerPosition,
    BrokerQuote,
    Candle,
    CandleInterval,
    FuturesContract,
    MarginInfo,
    OptionChainEntry,
    OptionContract,
    OrderRequest,
    SymbolHit,
)
from src.core.config import get_settings
from src.engine.risk.circuit_breaker import BrokerCircuitBreaker
from src.observability import dispatch_latency
from src.observability.metrics import (
    order_dispatch_budget_breached_total,
    order_dispatch_latency_seconds,
)

T = TypeVar("T")


class ResilientBrokerAdapter:
    def __init__(self, adapter: BrokerAdapter, breaker: BrokerCircuitBreaker | None = None):
        self._adapter = adapter
        self._breaker = breaker if breaker is not None else BrokerCircuitBreaker()

    @property
    def broker_name(self) -> str:
        return self._adapter.broker_name

    @property
    def has_sandbox(self) -> bool:
        return self._adapter.has_sandbox

    @property
    def breaker(self) -> BrokerCircuitBreaker:
        return self._breaker

    def build_order_payload(self, order: OrderRequest) -> dict[str, Any]:
        return self._adapter.build_order_payload(order)

    async def place_order(self, order: OrderRequest) -> BrokerOrderResult:
        started = time.perf_counter()
        try:
            return await self._breaker.call(lambda: self._adapter.place_order(order))
        finally:
            elapsed_seconds = time.perf_counter() - started
            order_dispatch_latency_seconds.labels(broker=self._adapter.broker_name).observe(
                elapsed_seconds
            )
            budget_ms = get_settings().order_dispatch_latency_budget_ms
            over_budget = elapsed_seconds * 1000 > budget_ms
            if over_budget:
                order_dispatch_budget_breached_total.labels(broker=self._adapter.broker_name).inc()
            dispatch_latency.record(
                self._adapter.broker_name, elapsed_seconds, over_budget=over_budget
            )

    async def modify_order(
        self, broker_order_id: str, *, price: float | None = None, quantity: int | None = None
    ) -> BrokerOrderResult:
        return await self._breaker.call(
            lambda: self._adapter.modify_order(broker_order_id, price=price, quantity=quantity)
        )

    async def cancel_order(self, broker_order_id: str) -> BrokerOrderResult:
        return await self._breaker.call(lambda: self._adapter.cancel_order(broker_order_id))

    async def price_step(self, symbol: str) -> float:
        return await self._breaker.call(lambda: self._adapter.price_step(symbol))

    async def get_order_book(self) -> list[BrokerOrder]:
        return await self._breaker.call(self._adapter.get_order_book)

    async def get_margin(self) -> MarginInfo:
        return await self._breaker.call(self._adapter.get_margin)

    async def get_positions(self) -> list[BrokerPosition]:
        return await self._breaker.call(self._adapter.get_positions)

    async def get_quote(self, symbol: str) -> BrokerQuote:
        return await self._watched(lambda: self._adapter.get_quote(symbol))

    async def get_quotes(
        self, symbols: Sequence[str], *, batch_size: int = QUOTE_BATCH_SIZE
    ) -> dict[str, BrokerQuote]:
        return await self._watched(lambda: self._adapter.get_quotes(symbols, batch_size=batch_size))

    async def _watched(self, call: Callable[[], Awaitable[T]]) -> T:
        """A quote call through the breaker that also tells `feed_health` what the broker said of
        the stored credentials: a refusal is recorded (the engine-alert watcher raises it as a
        critical alert), and the next quote that works clears it. (Until December 2026 the older
        pipeline's tick job did this; quotes are the calls every session makes.)"""
        broker = self._adapter.broker_name
        try:
            result = await self._breaker.call(call)
        except BrokerAuthError as exc:
            feed_health.record_rejection(broker, status_code=exc.status_code, detail=str(exc))
            raise
        if feed_health.get_rejection(broker) is not None:
            feed_health.clear(broker)
        return result

    async def get_option_chain(self, underlying: str, expiry: str) -> list[OptionChainEntry]:
        return await self._breaker.call(lambda: self._adapter.get_option_chain(underlying, expiry))

    async def get_option_contracts(self, underlying: str) -> list[OptionContract]:
        return await self._breaker.call(lambda: self._adapter.get_option_contracts(underlying))

    async def get_futures_contracts(self, underlying: str) -> list[FuturesContract]:
        return await self._breaker.call(lambda: self._adapter.get_futures_contracts(underlying))

    async def get_expiries(self, underlying: str) -> list[str]:
        return await self._breaker.call(lambda: self._adapter.get_expiries(underlying))

    async def get_historical_candles(
        self, symbol: str, interval: CandleInterval, start: date, end: date
    ) -> list[Candle]:
        return await self._breaker.call(
            lambda: self._adapter.get_historical_candles(symbol, interval, start, end)
        )

    async def has_instrument(self, symbol: str) -> bool:
        return await self._breaker.call(lambda: self._adapter.has_instrument(symbol))

    async def stream_tokens(self, symbols: Sequence[str]) -> dict[str, int]:
        """The market-data WebSocket's instrument tokens (Zerodha only: another broker raises
        NotImplementedError, and the Screener keeps polling)."""
        method = getattr(self._adapter, "stream_tokens", None)
        if method is None:
            raise NotImplementedError(f"{self._adapter.broker_name} has no streaming feed here")
        tokens: dict[str, int] = await self._breaker.call(lambda: method(symbols))
        return tokens

    async def search_symbols(self, query: str, limit: int = 10) -> list[SymbolHit]:
        return await self._breaker.call(lambda: self._adapter.search_symbols(query, limit))
