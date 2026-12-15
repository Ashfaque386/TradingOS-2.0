"""What a mode's account is worth, and the history of it (Phase 3).

Equity is built only from numbers this system holds itself: the capital the account started with,
what it has realized (net of costs), and what its open positions are worth at the latest price it
has seen. When any of those cannot be known -- an open position nobody has priced, or (live) no
starting capital configured -- the reading is NULL with a note saying why. It is never filled in
with a zero or a guess, because the automatic kill switch acts on these readings: a gap that
looked like a loss would stop trading for nothing, and one that looked like a recovery would hide
a real loss.

Both are the orchestrator's (src.orchestrator.trading): paper starts from the playbooks' capital,
live from the live starting capital. The drawdown peak is taken only over readings on the same
capital base (`peak_equity_since`), so changing the capital is never read as a gain or a loss.
(Until December 2026 paper also counted the older pipeline's paper subscriptions and live its
position ledger; those went with that pipeline.)
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.brokers.base import BrokerAdapter
from src.brokers.factory import build_configured_adapter, is_broker_configured
from src.core.config import get_settings
from src.engine.risk.kill_switch import KillSwitchMode
from src.models.equity_snapshot import EquitySnapshot

__all__ = [
    "EquitySample",
    "QuoteFn",
    "adapter_quote",
    "configured_live_quote",
    "measure_equity",
    "measure_live_equity",
    "measure_paper_equity",
    "paper_price_source",
    "peak_equity_since",
    "record_snapshot",
]

PriceSource = Literal["real", "synthetic", "none"]

# The latest price for a symbol, or None when it cannot be had.
QuoteFn = Callable[[str], Awaitable[float | None]]


def paper_price_source() -> PriceSource:
    """Where paper positions are priced from right now: a connected broker's quotes, the
    generated demo walk when that is switched on, or nothing."""
    if is_broker_configured():
        return "real"
    return "synthetic" if get_settings().paper_trading_synthetic else "none"


@dataclass(frozen=True, slots=True)
class EquitySample:
    """One measurement, before it is stored. `equity` is None when it could not be measured."""

    mode: KillSwitchMode
    equity: float | None
    capital_base: float | None
    realized_net: float | None
    unrealized: float | None
    open_positions: int
    unpriced_positions: int
    price_source: PriceSource
    note: str | None


async def measure_paper_equity(
    db: AsyncSession, redis: Redis, *, price_source: PriceSource
) -> EquitySample:
    """The playbooks' capital + realized net of costs + their open trades at their last mark (the
    orchestrator marks each open trade every minute). An open trade with no mark makes the equity
    unknown."""
    # The orchestrator's playbooks trade their own paper account (src.orchestrator.trading).
    from src.orchestrator.trading import paper_account

    capital, realized_net, book_open = await paper_account(db)
    unpriced = 0
    unrealized = 0.0
    for trade in book_open:
        if trade.instrument != "equity":
            # a future or an option structure: its own value a unit at the last minute's mark
            if trade.mark_value is None or trade.entry_value is None:
                unpriced += 1
                continue
            sign = 1 if trade.instrument == "option" or trade.side == "buy" else -1
            unrealized += (trade.mark_value - trade.entry_value) * trade.quantity * sign
            unrealized -= trade.costs
            continue
        price = trade.mark_price
        if price is None:
            unpriced += 1
            continue
        sign = 1 if trade.side == "buy" else -1
        unrealized += (price - trade.entry_price) * trade.quantity * sign - trade.costs
    open_count = len(book_open)

    if float(capital) <= 0:
        return EquitySample(
            mode="paper",
            equity=None,
            capital_base=float(capital),
            realized_net=realized_net,
            unrealized=None,
            open_positions=open_count,
            unpriced_positions=unpriced,
            price_source=price_source,
            note="the playbooks have no capital, so there is nothing to measure against",
        )
    if unpriced:
        return EquitySample(
            mode="paper",
            equity=None,
            capital_base=float(capital),
            realized_net=realized_net,
            unrealized=None,
            open_positions=open_count,
            unpriced_positions=unpriced,
            price_source=price_source,
            note=f"{unpriced} open position(s) have no price, so the equity is unknown",
        )
    return EquitySample(
        mode="paper",
        equity=float(capital) + realized_net + unrealized,
        capital_base=float(capital),
        realized_net=realized_net,
        unrealized=unrealized,
        open_positions=open_count,
        unpriced_positions=0,
        price_source=price_source,
        note=None,
    )


async def peak_equity_since(
    db: AsyncSession,
    mode: KillSwitchMode,
    since: datetime | None,
    *,
    capital_base: float | None = None,
) -> float | None:
    """The highest equity recorded for `mode` since `since` (None: ever). A human reset of the
    kill switch re-bases the peak: the monitor passes the reset time, so the drawdown that tripped
    the switch does not trip it again the moment it is re-armed.

    With `capital_base`, only readings on that same capital count: equity measured against another
    starting capital is not comparable, and a lowered capital is not a loss (seen December 2026,
    when the older pipeline's ₹1,00,000 of paper capital left the paper equity)."""
    query = select(func.max(EquitySnapshot.equity)).where(
        EquitySnapshot.mode == mode, EquitySnapshot.equity.is_not(None)
    )
    if since is not None:
        query = query.where(EquitySnapshot.taken_at >= since)
    if capital_base is not None:
        query = query.where(EquitySnapshot.capital_base == capital_base)
    return (await db.execute(query)).scalar_one()


def record_snapshot(
    db: AsyncSession,
    sample: EquitySample,
    *,
    peak_equity: float | None,
    drawdown_pct: float | None,
    taken_at: datetime | None = None,
) -> EquitySnapshot:
    """Add the reading to the session (the caller commits, in the same transaction as whatever
    the monitor decided from it)."""
    snapshot = EquitySnapshot(
        mode=sample.mode,
        taken_at=taken_at or datetime.now(UTC),
        equity=sample.equity,
        capital_base=sample.capital_base,
        realized_net=sample.realized_net,
        unrealized=sample.unrealized,
        open_positions=sample.open_positions,
        unpriced_positions=sample.unpriced_positions,
        price_source=sample.price_source,
        peak_equity=peak_equity,
        drawdown_pct=drawdown_pct,
        note=sample.note,
    )
    db.add(snapshot)
    return snapshot


def adapter_quote(adapter: BrokerAdapter | None) -> QuoteFn:
    """Price live positions at the broker's own quote. No broker, or a quote that fails, is "no
    price" -- never a guess."""

    async def quote(symbol: str) -> float | None:
        if adapter is None:
            return None
        try:
            return float((await adapter.get_quote(symbol)).last_price)
        except Exception:  # noqa: BLE001 - any failure to quote is simply an unpriced position
            return None

    return quote


def configured_live_quote() -> QuoteFn:
    """A quote function for whichever broker is connected right now (resolved at each call, so a
    broker connected or disconnected later takes effect at the next reading)."""
    return adapter_quote(build_configured_adapter(sandbox=False))


async def measure_live_equity(
    db: AsyncSession, *, starting_capital: float | None, quote: QuoteFn
) -> EquitySample:
    """The starting capital plus the orchestrator's live trades (src.orchestrator.live): realized
    after costs at the broker's fills, and each open one at the broker's quote less what it cost to
    open. Without a starting capital, or with an open trade that cannot be priced, the equity is
    unknown."""
    from src.orchestrator.trading import live_account

    realized_net, book_open = await live_account(db)

    if starting_capital is None or starting_capital <= 0:
        return EquitySample(
            mode="live",
            equity=None,
            capital_base=None,
            realized_net=realized_net,
            unrealized=None,
            open_positions=len(book_open),
            unpriced_positions=0,
            price_source="none",
            note=(
                "The live starting capital is not set (Settings > Operating values), so live "
                "equity has nothing to be measured against"
            ),
        )

    unrealized = 0.0
    unpriced = 0
    for trade in book_open:
        price = await quote(trade.symbol)
        if price is None:
            unpriced += 1
            continue
        sign = 1 if trade.side == "buy" else -1
        unrealized += (price - trade.entry_price) * trade.quantity * sign - trade.costs
    open_rows_count = len(book_open)

    if unpriced:
        return EquitySample(
            mode="live",
            equity=None,
            capital_base=starting_capital,
            realized_net=realized_net,
            unrealized=None,
            open_positions=open_rows_count,
            unpriced_positions=unpriced,
            price_source="real",
            note=f"{unpriced} open live position(s) could not be priced, so the equity is unknown",
        )
    return EquitySample(
        mode="live",
        equity=starting_capital + realized_net + unrealized,
        capital_base=starting_capital,
        realized_net=realized_net,
        unrealized=unrealized,
        open_positions=open_rows_count,
        unpriced_positions=0,
        price_source="real",
        note=None,
    )


async def measure_equity(
    db: AsyncSession, redis: Redis, mode: KillSwitchMode, *, live_quote: QuoteFn | None = None
) -> EquitySample:
    """The current reading for `mode`. Live positions are priced with `live_quote` (the connected
    broker's quote when none is given)."""
    if mode == "paper":
        return await measure_paper_equity(db, redis, price_source=paper_price_source())
    return await measure_live_equity(
        db,
        starting_capital=get_settings().live_starting_capital,
        quote=live_quote or configured_live_quote(),
    )
