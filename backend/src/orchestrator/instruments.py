"""What a setup is traded with (Phase 4): the stock itself, its future, or an option structure.

Every playbook plans on the underlying: its stop, its target and its odds are the underlying's,
and its exits are triggered by the underlying's minute bars. The position is what those levels
are traded through, and is valued off the underlying's price:

- cash: the price itself;
- a future: the price plus the basis (the future over the spot) taken at entry and held for the
  day;
- an option structure (a long call or put, a debit spread, a credit spread): Black-Scholes at a
  volatility, leg by leg.

A real day takes its prices from the broker: the future's own last price for the basis, and the
option chain's prices for the legs, whose implied volatility then marks the position during the
day (a model of the marks, said so). A past day has no futures or option prices kept, so a replay
models both, and says so on every trade: the future at the stock's price (no basis), the options
at the stock's own realised volatility on a modelled strike grid (src.engine.daytrade.derivatives).
Lot sizes are NSE's (the F&O universe, `fo_underlyings`). Nothing here places anything.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal, Protocol

from src.brokers.base import BrokerQuote, FuturesContract, OptionChainEntry, OptionContract
from src.engine.backtest.friction import (
    compute_futures_leg_costs,
    compute_leg_costs,
    compute_option_leg_costs,
)
from src.engine.daytrade import derivatives as dv
from src.engine.options_pricing import implied_volatility

Kind = Literal["equity", "future", "option"]
Instrument = Literal["cash", "futures", "options"]
KINDS: dict[str, Kind] = {"cash": "equity", "futures": "future", "options": "option"}


class Unavailable(Exception):
    """The instrument cannot be had for this setup; the message says why."""


@dataclass(frozen=True)
class Position:
    kind: Kind
    contract: str  # what is traded, in words
    lot_size: int = 1
    legs: tuple[dv.Leg, ...] = ()
    expiry: date | None = None
    vol: float | None = None  # options: the volatility the marks use
    basis: float = 0.0  # futures: the future over the spot, at entry
    offset: float = 0.0  # a real day's options: the chain's price over the model's, at entry
    rate: float = 0.07
    structure: str | None = None
    price_source: str = ""
    modelled: bool = False
    entry_prices: dict[str, float] = field(default_factory=dict)  # options: each leg's price

    def side_sign(self, side: str) -> int:
        """+1 when the position gains as its value rises: an option structure is always held
        (its direction is in its legs); cash and futures follow the trade's side."""
        if self.kind == "option":
            return 1
        return 1 if side == "buy" else -1

    def unit_value(self, spot: float, at: datetime) -> float:
        if self.kind == "equity":
            return spot
        if self.kind == "future":
            return spot + self.basis
        assert self.expiry is not None and self.vol is not None
        modelled = dv.value_at(self.legs, spot, dv.years_to(self.expiry, at), self.vol, self.rate)
        return modelled + self.offset

    def leg_prices(self, spot: float, at: datetime) -> list[float]:
        assert self.expiry is not None and self.vol is not None
        years = dv.years_to(self.expiry, at)
        return [dv.leg_price(leg, spot, years, self.vol, self.rate) for leg in self.legs]

    def costs(self, spot: float, at: datetime, quantity: int, *, opening: bool, side: str) -> float:
        """India's charges for opening (or closing) `quantity` units at `spot` (src.engine.backtest.
        friction): intraday cash, futures, or each option leg on its premium."""
        if self.kind == "option":
            total = 0.0
            for leg, price in zip(self.legs, self.leg_prices(spot, at), strict=True):
                buying = (leg.action == "buy") == opening
                total += compute_option_leg_costs(turnover=price * quantity, is_buy=buying).total
            return total
        value = self.unit_value(spot, at) * quantity
        buying = (side == "buy") == opening
        if self.kind == "future":
            return compute_futures_leg_costs(turnover=value, is_buy=buying).total
        return compute_leg_costs(turnover=value, is_buy=buying, is_delivery=False).total

    def legs_json(self) -> list[dict[str, Any]]:
        return [
            {"option_type": leg.option_type, "strike": leg.strike, "action": leg.action,
             "entry_price": self.entry_prices.get(leg.label())}
            for leg in self.legs
        ]  # fmt: skip


def equity(symbol: str) -> Position:
    return Position("equity", symbol, price_source="the stock's own price")


# ---------------------------------------------------------------- a past day: modelled


def model_future(
    symbol: str, lot: int, day: date, min_days: int, is_trading_day: dv.TradingDay
) -> Position:
    expiry = dv.pick_expiry(symbol, day, is_trading_day, min_days)
    return Position(
        "future", f"{symbol} {expiry:%d %b} future", lot_size=lot, expiry=expiry,
        price_source="modelled: the future at the underlying's own price (no futures prices are "
        "kept for a past day, so no basis)",
        modelled=True,
    )  # fmt: skip


def model_option(
    symbol: str,
    direction: dv.Direction,
    spot: float,
    at: datetime,
    lot: int,
    realised: float | None,
    *,
    structure: str,
    max_iv: float,
    min_days: int,
    rate: float,
    is_trading_day: dv.TradingDay,
) -> Position:
    if not realised:
        raise Unavailable(f"too few past sessions of {symbol} to measure its volatility")
    expiry = dv.pick_expiry(symbol, at.date(), is_trading_day, min_days)
    picked = dv.pick_structure(structure, realised, realised)  # type: ignore[arg-type]
    _check_iv(picked, realised, max_iv)
    step = dv.model_strike_step(symbol, spot)
    legs = tuple(dv.structure_legs(picked, direction, spot, step))
    years = dv.years_to(expiry, at)
    prices = {leg.label(): dv.leg_price(leg, spot, years, realised, rate) for leg in legs}
    return Position(
        "option", _option_words(symbol, expiry, legs), lot_size=lot, legs=legs, expiry=expiry,
        vol=realised, rate=rate, structure=picked,
        price_source=f"modelled: Black-Scholes at {symbol}'s own realised volatility of "
        f"{realised * 100:.0f}%, strikes on a modelled {step:g}-point grid (no option prices are "
        "kept for a past day)",
        modelled=True, entry_prices=prices,
    )  # fmt: skip


def _check_iv(structure: str, vol: float, max_iv: float) -> None:
    if structure in ("long", "debit_spread") and vol * 100 > max_iv:
        raise Unavailable(
            f"the options' volatility of {vol * 100:.0f}% is over the {max_iv:g}% most a bought "
            "option may cost"
        )


def _option_words(symbol: str, expiry: date, legs: Sequence[dv.Leg]) -> str:
    return f"{symbol} {expiry:%d %b}: " + ", ".join(
        f"{leg.action} {leg.strike:g} {leg.option_type}" for leg in legs
    )


# ---------------------------------------------------------------- a real day: the broker's prices


class DerivativesReader(Protocol):
    """The broker reads a real day's instrument needs. No order method."""

    async def get_quote(self, symbol: str) -> BrokerQuote: ...

    async def get_futures_contracts(self, underlying: str) -> list[FuturesContract]: ...

    async def get_option_contracts(self, underlying: str) -> list[OptionContract]: ...

    async def get_option_chain(self, underlying: str, expiry: str) -> list[OptionChainEntry]: ...


async def live_future(
    reader: DerivativesReader, symbol: str, spot: float, day: date, min_days: int
) -> Position:
    contracts = [
        c
        for c in await reader.get_futures_contracts(symbol)
        if (c.expiry - day).days >= max(1, min_days)
    ]
    if not contracts:
        raise Unavailable(f"the broker lists no {symbol} future with {min_days} days to run")
    c = min(contracts, key=lambda x: x.expiry)
    quote = await reader.get_quote(c.symbol)
    if not quote.last_price or quote.last_price <= 0:
        raise Unavailable(f"the broker has no price for {c.symbol}")
    basis = quote.last_price - spot
    return Position(
        "future", f"{symbol} {c.expiry:%d %b} future", lot_size=c.lot_size, expiry=c.expiry,
        basis=basis,
        price_source=f"the broker's last price for the future ({quote.last_price:,.2f}, a basis of "
        f"{basis:+,.2f} held for the day)",
    )  # fmt: skip


async def live_option(
    reader: DerivativesReader,
    symbol: str,
    direction: dv.Direction,
    spot: float,
    at: datetime,
    realised: float | None,
    *,
    structure: str,
    max_iv: float,
    min_days: int,
    rate: float,
) -> Position:
    day = at.date()
    contracts = [
        c
        for c in await reader.get_option_contracts(symbol)
        if (c.expiry - day).days >= max(1, min_days)
    ]
    if not contracts:
        raise Unavailable(f"the broker lists no {symbol} options with {min_days} days to run")
    expiry = min(c.expiry for c in contracts)
    listed = [c for c in contracts if c.expiry == expiry]
    strikes = sorted({c.strike for c in listed})
    step = dv.listed_step(strikes)
    if step is None:
        raise Unavailable(f"the broker lists one {symbol} strike only")
    chain = {e.strike: e for e in await reader.get_option_chain(symbol, expiry.isoformat())}

    def ltp(option_type: str, strike: float) -> float:
        e = chain.get(strike)
        price = (e.call_ltp if option_type == "CE" else e.put_ltp) if e else None
        if not price or price <= 0:
            raise Unavailable(f"the chain quotes no price for {symbol} {strike:g} {option_type}")
        return price

    atm = min(strikes, key=lambda k: (abs(k - spot), k))
    atm_type = "CE" if direction == "up" else "PE"
    years = dv.years_to(expiry, at)
    iv = implied_volatility(option_type=atm_type, market_price=ltp(atm_type, atm), spot=spot,
                            strike=atm, time_to_expiry=years, rate=rate)  # fmt: skip
    if iv is None:
        raise Unavailable(f"no implied volatility could be solved from {symbol} {atm:g} {atm_type}")
    picked = dv.pick_structure(structure, iv, realised)  # type: ignore[arg-type]
    _check_iv(picked, iv, max_iv)
    legs = tuple(dv.structure_legs(picked, direction, atm, step))
    missing = [leg.label() for leg in legs if leg.strike not in chain]
    if missing:
        raise Unavailable(f"the broker lists no {', '.join(missing)}")
    prices = {leg.label(): ltp(leg.option_type, leg.strike) for leg in legs}
    lot = next(c.lot_size for c in listed)
    chain_value = sum(leg.sign * prices[leg.label()] for leg in legs)
    offset = chain_value - dv.value_at(legs, spot, years, iv, rate)
    return Position(
        "option", _option_words(symbol, expiry, legs), lot_size=lot, legs=legs, expiry=expiry,
        vol=iv, rate=rate, structure=picked, offset=offset,
        price_source=f"the broker's option chain at entry; marked during the day by Black-Scholes "
        f"at the at-the-money option's implied volatility of {iv * 100:.0f}%",
        entry_prices=prices,
    )  # fmt: skip


def entry_value(position: Position, spot: float, at: datetime) -> float:
    """What one unit costs (or, negative, brings in) at entry: on a real day the chain's own
    prices, which `unit_value` gives back at entry through its offset."""
    return position.unit_value(spot, at)
