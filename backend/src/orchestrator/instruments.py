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
day (a model of the marks, said so). A replayed day starts from NSE's closing prices of the session
before it (src.data.fo_prices): the strikes that were listed, their lots, the future's basis, and
each strike at the volatility it closed at, moved to the minute's price by Black-Scholes. With no
such prices kept it models both: the future at the stock's price, the options at the stock's own
realised volatility on a modelled strike grid. Either way the trade says it is modelled.

**What fits.** One lot is the least that can be traded, so a contract is taken only when one lot of
it is within the operator's `Money`: what it can lose with costs, and what it ties up (a future
counts at its whole value). An option trade that is too big is tried narrower before it is given
up: `candidates`. One that would lose money after costs even at its setup's target is not taken.

**A bought index option** (NIFTY, BANKNIFTY) is judged as shares and futures are: by what one lot
loses at the setup's stop, costs both ways and the day's loss of time value included, and by what it
costs to buy (`Money.option_cost`). The nearest strike is tried first, then the ones further out,
which cost and lose less. On a real day it is bought at the broker's asking price and valued at what
buyers bid. Its whole price can only be lost while nobody watches the stop, which is why live
trading takes none. Nothing here places anything.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time
from typing import TYPE_CHECKING, Any, Literal, Protocol

from src.brokers.base import BrokerQuote, FuturesContract, OptionChainEntry, OptionContract
from src.engine.backtest.friction import (
    compute_futures_leg_costs,
    compute_leg_costs,
    compute_option_leg_costs,
)
from src.engine.daytrade import derivatives as dv
from src.engine.options_pricing import implied_volatility

if TYPE_CHECKING:
    from src.data.fo_prices import Underlying

Kind = Literal["equity", "future", "option"]
Instrument = Literal["cash", "futures", "options"]
KINDS: dict[str, Kind] = {"cash": "equity", "futures": "future", "options": "option"}
# What an index setup is tried with, in order: `fits` takes the first whose one lot fits.
INDEX_KINDS: dict[str, tuple[Kind, ...]] = {
    "futures": ("future",), "options": ("option",), "fits": ("future", "option"),
}  # fmt: skip
OUT_REACH = 6  # how many strikes further out a bought index option may sit


class Unavailable(Exception):
    """The instrument cannot be had for this setup; the message says why."""


def rupees(x: float) -> str:
    """Whole rupees, grouped as they are in India: ₹16,45,137."""
    digits = f"{abs(x):.0f}"
    groups, rest = [digits[-3:]], digits[:-3]
    while rest:
        groups.insert(0, rest[-2:])
        rest = rest[:-2]
    return f"{'-' if x < 0 else ''}₹{','.join(groups)}"


@dataclass(frozen=True, slots=True)
class Money:
    """What one trade may take, from the operator's limits."""

    capital: float
    max_loss: float  # the most a trade may lose, costs included
    position_pct: float  # the largest position, % of the capital
    option_cost: float | None = None  # the most a bought index option may cost

    @property
    def position(self) -> float:
        return self.capital * self.position_pct / 100

    def refuses(self, loss: float, tied_up: float) -> str | None:
        """Why a lot that can lose `loss` and ties up `tied_up` is too big; None when it fits."""
        if loss > self.max_loss:
            most = rupees(self.max_loss)
            return f"can lose {rupees(loss)} with costs, over the {most} a trade may lose"
        if tied_up > self.position:
            return (
                f"ties up {rupees(tied_up)}, over the {rupees(self.position)} a position may hold"
            )
        return None

    @property
    def dearest_option(self) -> float:
        """The most a bought index option may cost."""
        return self.position if self.option_cost is None else min(self.position, self.option_cost)

    def refuses_price(self, paid: float) -> str | None:
        """Why an option that costs `paid` is too dear, where its loss is judged at the stop."""
        if paid > self.dearest_option:
            most = rupees(self.dearest_option)
            return f"costs {rupees(paid)} to buy, over the {most} an option trade may cost"
        return None


@dataclass(frozen=True, slots=True)
class Levels:
    """A setup's plan on the underlying: what an option trade is judged on."""

    entry: float
    stop: float
    target: float
    at: datetime
    flat_by: time

    @property
    def late(self) -> datetime:
        """The day's last minute for the trade, when a bought option has lost the most time."""
        return datetime.combine(self.at.date(), self.flat_by)


def option_costs(
    legs: Sequence[dv.Leg], prices: Sequence[float], quantity: int, *, opening: bool, gap_pct: float
) -> float:
    """India's charges on each leg's premium, and `gap_pct` % of it for crossing the gap between
    what buyers bid and sellers ask."""
    total = 0.0
    for leg, price in zip(legs, prices, strict=True):
        turnover = price * quantity
        buying = (leg.action == "buy") == opening
        total += compute_option_leg_costs(turnover=turnover, is_buy=buying).total
        total += turnover * gap_pct / 100
    return total


def option_lot(
    legs: Sequence[dv.Leg], value: float, lot: int, round_trip: float
) -> tuple[float, float]:
    """(the most one lot can lose, costs included; what it ties up), for a structure worth `value`
    a unit at entry (negative: a credit)."""
    per_unit = dv.max_loss_per_unit(legs, value)
    return per_unit * lot + round_trip, (value if value > 0 else per_unit) * lot


def candidates(
    structure: str, iv: float, realised: float | None, *, at_stop: bool = False
) -> list[tuple[dv.Structure, int]]:
    """The option trades to try, first choice first, each with how many strikes apart its legs
    sit (a bought option's: how many strikes out it is). A spread that is too big is tried one
    strike wide; `auto` also turns a bought option that is too big into a debit spread. A structure
    the operator picked stays that structure. `at_stop`, an index: `auto` buys one option, whatever
    its volatility, at the nearest strike or up to `OUT_REACH` further out."""
    if at_stop and structure == "auto":
        picked: dv.Structure = "long"
    else:
        picked = dv.pick_structure(structure, iv, realised)  # type: ignore[arg-type]
    widths = (dv.SPREAD_STRIKES, 1)
    if picked != "long":
        return [(picked, w) for w in widths]
    if at_stop:
        return [("long", out) for out in range(OUT_REACH + 1)]
    spreads: list[tuple[dv.Structure, int]] = [("debit_spread", w) for w in widths]
    return [("long", 0), *(spreads if structure == "auto" else [])]


@dataclass(frozen=True, slots=True)
class Choice:
    """An option trade picked for a setup, with one lot's money."""

    structure: dv.Structure
    legs: tuple[dv.Leg, ...]
    prices: dict[str, float]
    vols: tuple[float, ...]
    loss: float
    tied_up: float


def choose_option(
    symbol: str,
    direction: dv.Direction,
    spot: float,
    strikes: Sequence[float],
    lot: int,
    *,
    price: Callable[[dv.Leg], float],
    vol: Callable[[dv.Leg], float],
    structure: str,
    realised: float | None,
    max_iv: float,
    money: Money | None,
    gap_pct: float,
    at_stop: bool = False,
    judge: Callable[[Choice], str | None] | None = None,
) -> Choice:
    """The first of the `candidates` that can be priced and whose one lot fits the money. `price`
    and `vol` raise `Unavailable` for a contract that has none. `at_stop`: a bought option is held
    to what it costs here, and to what it loses at the setup's stop by `judge`, which says why a
    trade is not worth taking at the setup's own levels."""
    try:
        near = dv.ladder_legs("long", direction, spot, strikes, 0)[0]
    except dv.DerivativeError as exc:
        raise Unavailable(f"{symbol}: {exc}") from exc
    iv = vol(near)
    why = first = ""
    for picked, width in candidates(structure, iv, realised, at_stop=at_stop):
        try:
            _check_iv(picked, iv, max_iv)
            legs = tuple(dv.ladder_legs(picked, direction, spot, strikes, width))
            prices = {leg.label(): price(leg) for leg in legs}
            vols = tuple(vol(leg) for leg in legs)
            _check_iv(picked, vols[0], max_iv)
        except (Unavailable, dv.DerivativeError) as exc:
            why = why or str(exc)
            continue
        paid = [prices[leg.label()] for leg in legs]
        value = sum(leg.sign * p for leg, p in zip(legs, paid, strict=True))
        round_trip = 2 * option_costs(legs, paid, lot, opening=True, gap_pct=gap_pct)
        loss, tied_up = option_lot(legs, value, lot, round_trip)
        if picked != "long":
            taken = -value if picked == "credit_spread" else value
            if not 0 < taken < abs(legs[0].strike - legs[1].strike):
                why = why or f"{leg_words(legs)} has no sensible price ({value:,.2f})"
                continue
        choice = Choice(picked, legs, prices, vols, loss, tied_up)
        refused = None
        if money:
            by_price = at_stop and picked == "long"
            refused = money.refuses_price(tied_up) if by_price else money.refuses(loss, tied_up)
        if refused is None and judge:
            refused = judge(choice)
        if refused is None:
            return choice
        why = f"one lot of {lot} ({leg_words(legs)}) {refused}"
        first = first or why
    if at_stop and first and first != why:
        # every strike was tried: the nearest one's reason says the most
        raise Unavailable(f"{first}; no other strike fits")
    raise Unavailable(why or f"no {symbol} option trade could be built")


def leg_words(legs: Sequence[dv.Leg]) -> str:
    return ", ".join(f"{leg.action} {leg.strike:g} {leg.option_type}" for leg in legs)


def future_fits(symbol: str, price: float, lot: int, money: Money | None) -> None:
    """Raises `Unavailable` when one lot of the future, at its whole value, is over the largest
    position: what it can lose is its stop's distance, which the size step judges."""
    worth = price * lot
    if money and worth > money.position:
        raise Unavailable(
            f"one lot of the {symbol} future ({lot}) is worth {rupees(worth)}, over the "
            f"{rupees(money.position)} a position may hold"
        )


@dataclass(frozen=True)
class Position:
    kind: Kind
    contract: str  # what is traded, in words
    lot_size: int = 1
    legs: tuple[dv.Leg, ...] = ()
    expiry: date | None = None
    vol: float | None = None  # options: the volatility the marks use
    leg_vols: tuple[float, ...] = ()  # each leg's own, where its own price is known
    gap_pct: float = 0.0  # options: what crossing the bid-ask gap costs, % of a leg's price
    basis: float = 0.0  # futures: the future over the spot, at entry
    offset: float = 0.0  # a real day's options: the chain's price over the model's, at entry
    rate: float = 0.07
    structure: str | None = None
    price_source: str = ""
    modelled: bool = False
    entry_prices: dict[str, float] = field(default_factory=dict)  # options: each leg's price
    at_stop: bool = False  # a bought index option: its loss is what it loses at the setup's stop
    quote_symbol: str = ""  # a real day's bought index option: what the broker calls the contract
    fill: float | None = None  # what a unit was bought at, where that is a real asking price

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
        prices = self.leg_prices(spot, at)
        value = sum(leg.sign * p for leg, p in zip(self.legs, prices, strict=True))
        return value + self.offset

    def leg_prices(self, spot: float, at: datetime) -> list[float]:
        assert self.expiry is not None and self.vol is not None
        years = dv.years_to(self.expiry, at)
        vols = self.leg_vols or (self.vol,) * len(self.legs)
        return [
            dv.leg_price(leg, spot, years, vol, self.rate)
            for leg, vol in zip(self.legs, vols, strict=True)
        ]

    def costs(
        self, spot: float, at: datetime, quantity: int, *, opening: bool, side: str,
        value: float | None = None,
    ) -> float:  # fmt: skip
        """India's charges for opening (or closing) `quantity` units at `spot` (src.engine.backtest.
        friction): intraday cash, futures, or each option leg on its premium and its bid-ask gap.
        `value`: what one bought option really traded at, where that is known."""
        if self.kind == "option":
            paid = self.fill if opening and value is None else value
            one = paid is not None and len(self.legs) == 1
            prices = [float(paid or 0.0)] if one else self.leg_prices(spot, at)
            return option_costs(self.legs, prices, quantity, opening=opening, gap_pct=self.gap_pct)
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


# ---------------------------------------------------------------- an option at a setup's levels


def lot_result(position: Position, levels: Levels, price: float) -> float:
    """What one lot makes (or, negative, loses) after costs when the underlying is at `price` at
    the end of the trade's day: bought and sold, or opened and closed, once each."""
    lot = position.lot_size
    paid = entry_value(position, levels.entry, levels.at)
    worth = position.unit_value(price, levels.late)
    costs = position.costs(levels.entry, levels.at, lot, opening=True, side="buy")
    costs += position.costs(price, levels.late, lot, opening=False, side="buy")
    return (worth - paid) * lot - costs


def lot_loss_at_stop(position: Position, levels: Levels) -> float:
    """What one lot of a bought option loses at the setup's stop: never less than its costs."""
    lot = position.lot_size
    least = 2 * position.costs(levels.entry, levels.at, lot, opening=True, side="buy")
    return max(-lot_result(position, levels, levels.stop), least)


def not_worth_taking(position: Position, levels: Levels, money: Money | None) -> str | None:
    """Why one lot of an option trade is not taken at the setup's levels; None when it is. It must
    make money at the target, and a bought index option may not lose more than a trade may at the
    stop."""
    if position.at_stop and money:
        lost = lot_loss_at_stop(position, levels)
        if lost > money.max_loss:
            return (
                f"can lose {rupees(lost)} at the stop with costs, over the "
                f"{rupees(money.max_loss)} a trade may lose"
            )
    won = lot_result(position, levels, levels.target)
    if won <= 0:
        return f"would lose {rupees(-won)} after costs even at its target"
    return None


# ---------------------------------------------------------------- a past day


def _of_choice(
    symbol: str, choice: Choice, lot: int, expiry: date, rate: float, gap_pct: float, source: str,
    at_stop: bool = False,
) -> Position:  # fmt: skip
    return Position(
        "option", _option_words(symbol, expiry, choice.legs), lot_size=lot, legs=choice.legs,
        expiry=expiry, vol=choice.vols[0], leg_vols=choice.vols, gap_pct=gap_pct, rate=rate,
        structure=choice.structure, price_source=source, modelled=True,
        entry_prices=choice.prices, at_stop=at_stop and choice.structure == "long",
    )  # fmt: skip


def market_future(
    u: Underlying, priced: date, spot: float, day: date, min_days: int, money: Money | None = None
) -> Position:
    """The future as the session before left it: its lot, its expiry, its basis."""
    expiry = u.expiry_after(day, min_days, options=False)
    if expiry is None:
        raise Unavailable(f"no {u.symbol} future had {min_days} days to run")
    basis = u.futures[expiry].close - u.spot
    future_fits(u.symbol, spot + basis, u.lot, money)
    return Position(
        "future", f"{u.symbol} {expiry:%d %b} future", lot_size=u.lot, expiry=expiry, basis=basis,
        price_source=f"modelled: the underlying's price and the future's basis of {basis:+,.2f} at "
        f"NSE's close of {priced:%d %b}",
        modelled=True,
    )  # fmt: skip


def close_reader(
    u: Underlying, priced: date, expiry: date, rate: float
) -> tuple[Callable[[dv.Leg], float], Callable[[dv.Leg], float]]:
    """(price, volatility) of a contract at the close of `priced`. Only for one that somebody
    traded that day: an untraded contract's close is an older day's."""
    quotes = u.options.get(expiry, {})
    years = dv.years_to(expiry, datetime.combine(priced, dv.EXPIRY_CLOSE))

    def price(leg: dv.Leg) -> float:
        quote = quotes.get((leg.option_type, leg.strike))
        if quote is None or quote.volume < 1:
            raise Unavailable(
                f"nobody traded the {u.symbol} {leg.strike:g} {leg.option_type} on {priced:%d %b}"
            )
        return quote.close

    def vol(leg: dv.Leg) -> float:
        iv = implied_volatility(
            option_type=leg.option_type, market_price=price(leg), spot=u.spot, strike=leg.strike,
            time_to_expiry=years, rate=rate,
        )  # fmt: skip
        if iv is None:
            raise Unavailable(
                f"the {u.symbol} {leg.strike:g} {leg.option_type}'s close on {priced:%d %b} gives "
                "no volatility"
            )
        return iv

    return price, vol


def market_option(
    u: Underlying,
    priced: date,
    direction: dv.Direction,
    spot: float,
    at: datetime,
    realised: float | None,
    *,
    structure: str,
    max_iv: float,
    min_days: int,
    rate: float,
    money: Money | None = None,
    gap_pct: float = 0.0,
    levels: Levels | None = None,
) -> Position:
    """An option trade on the strikes NSE listed, each at the volatility it closed at on `priced`
    (the session before), moved to this minute's price."""
    expiry = u.expiry_after(at.date(), min_days, options=True)
    if expiry is None:
        raise Unavailable(f"no {u.symbol} option had {min_days} days to run")
    _, vol = close_reader(u, priced, expiry, rate)
    years = dv.years_to(expiry, at)
    at_stop = levels is not None and u.is_index

    def built(choice: Choice) -> Position:
        return _of_choice(
            u.symbol, choice, u.lot, expiry, rate, gap_pct,
            f"modelled from NSE's closing prices of {priced:%d %b}: each strike at the volatility "
            "it closed at, moved to this minute's price by Black-Scholes",
            at_stop=at_stop,
        )  # fmt: skip

    return built(
        choose_option(
            u.symbol, direction, spot, u.strikes(expiry), u.lot,
            price=lambda leg: dv.leg_price(leg, spot, years, vol(leg), rate), vol=vol,
            structure=structure, realised=realised, max_iv=max_iv, money=money, gap_pct=gap_pct,
            at_stop=at_stop,
            judge=(lambda c: not_worth_taking(built(c), levels, money)) if levels else None,
        )
    )  # fmt: skip


def model_future(
    symbol: str,
    lot: int,
    spot: float,
    day: date,
    min_days: int,
    is_trading_day: dv.TradingDay,
    money: Money | None = None,
) -> Position:
    """With no prices kept for the session before."""
    expiry = dv.pick_expiry(symbol, day, is_trading_day, min_days)
    future_fits(symbol, spot, lot, money)
    return Position(
        "future", f"{symbol} {expiry:%d %b} future", lot_size=lot, expiry=expiry,
        price_source="modelled: the future at the underlying's own price (no futures prices are "
        "kept for the session before, so no basis)",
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
    money: Money | None = None,
    gap_pct: float = 0.0,
    levels: Levels | None = None,
) -> Position:
    """With no prices kept for the session before."""
    if not realised:
        raise Unavailable(f"too few past sessions of {symbol} to measure its volatility")
    vol = realised
    expiry = dv.pick_expiry(symbol, at.date(), is_trading_day, min_days)
    step = dv.model_strike_step(symbol, spot)
    atm = dv.atm_strike(spot, step)
    at_stop = levels is not None and symbol in dv.INDICES
    wide = OUT_REACH if at_stop else dv.SPREAD_STRIKES
    reach = range(-wide, wide + 1)
    years = dv.years_to(expiry, at)

    def built(choice: Choice) -> Position:
        return _of_choice(
            symbol, choice, lot, expiry, rate, gap_pct,
            f"modelled: Black-Scholes at {symbol}'s own realised volatility of {vol * 100:.0f}%, "
            f"strikes on a modelled {step:g}-point grid (no option prices are kept for the session "
            "before)",
            at_stop=at_stop,
        )  # fmt: skip

    return built(
        choose_option(
            symbol, direction, spot, [round(atm + i * step, 4) for i in reach], lot,
            price=lambda leg: dv.leg_price(leg, spot, years, vol, rate), vol=lambda leg: vol,
            structure=structure, realised=vol, max_iv=max_iv, money=money, gap_pct=gap_pct,
            at_stop=at_stop,
            judge=(lambda c: not_worth_taking(built(c), levels, money)) if levels else None,
        )
    )  # fmt: skip


def _check_iv(structure: str, vol: float, max_iv: float) -> None:
    if structure in ("long", "debit_spread") and vol * 100 > max_iv:
        raise Unavailable(
            f"the options' volatility of {vol * 100:.0f}% is over the {max_iv:g}% most a bought "
            "option may cost"
        )


def _option_words(symbol: str, expiry: date, legs: Sequence[dv.Leg]) -> str:
    return f"{symbol} {expiry:%d %b}: {leg_words(legs)}"


# ---------------------------------------------------------------- a real day: the broker's prices


class DerivativesReader(Protocol):
    """The broker reads a real day's instrument needs. No order method."""

    async def get_quote(self, symbol: str) -> BrokerQuote: ...

    async def get_futures_contracts(self, underlying: str) -> list[FuturesContract]: ...

    async def get_option_contracts(self, underlying: str) -> list[OptionContract]: ...

    async def get_option_chain(self, underlying: str, expiry: str) -> list[OptionChainEntry]: ...


async def live_future(
    reader: DerivativesReader,
    symbol: str,
    spot: float,
    day: date,
    min_days: int,
    money: Money | None = None,
) -> Position:
    contracts = [
        c
        for c in await reader.get_futures_contracts(symbol)
        if (c.expiry - day).days >= max(1, min_days)
    ]
    if not contracts:
        raise Unavailable(f"the broker lists no {symbol} future with {min_days} days to run")
    c = min(contracts, key=lambda x: x.expiry)
    future_fits(symbol, spot, c.lot_size, money)  # before asking the broker for its price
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
    money: Money | None = None,
    gap_pct: float = 0.0,
    levels: Levels | None = None,
) -> Position:
    """An option trade from the broker's chain. A bought index option is then quoted on its own:
    bought at what sellers ask, and valued from there on at what buyers bid."""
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
    if len(strikes) < 2:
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
    at_money = iv
    at_stop = levels is not None and symbol in dv.INDICES
    lot = next(c.lot_size for c in listed)

    def own_vol(leg: dv.Leg) -> float:
        """A strike's own volatility: a call well above the price is not marked at the nearest
        one's."""
        found = implied_volatility(
            option_type=leg.option_type, market_price=ltp(leg.option_type, leg.strike), spot=spot,
            strike=leg.strike, time_to_expiry=years, rate=rate,
        )  # fmt: skip
        return found if found is not None else at_money

    def built(choice: Choice) -> Position:
        legs, prices = choice.legs, choice.prices
        one = at_stop and choice.structure == "long"
        used = choice.vols[0] if one else at_money
        chain_value = sum(leg.sign * prices[leg.label()] for leg in legs)
        whose = "its own" if one else "the at-the-money option's"
        return Position(
            "option", _option_words(symbol, expiry, legs), lot_size=lot, legs=legs, expiry=expiry,
            vol=used, rate=rate, structure=choice.structure, gap_pct=gap_pct,
            offset=chain_value - dv.value_at(legs, spot, years, used, rate),
            price_source="the broker's option chain at entry; marked during the day by "
            f"Black-Scholes at {whose} implied volatility of {used * 100:.0f}%",
            entry_prices=prices, at_stop=one,
        )  # fmt: skip

    turned_down: dict[float, str] = {}  # the strikes refused at their real price, with why

    def price(leg: dv.Leg) -> float:
        if leg.strike in turned_down:
            raise Unavailable(turned_down[leg.strike])
        return ltp(leg.option_type, leg.strike)

    while True:
        position = built(
            choose_option(
                symbol, direction, spot, strikes, lot, price=price,
                vol=own_vol if at_stop else lambda leg: at_money,
                structure=structure, realised=realised, max_iv=max_iv, money=money,
                gap_pct=gap_pct, at_stop=at_stop,
                judge=(lambda c: not_worth_taking(built(c), levels, money)) if levels else None,
            )
        )  # fmt: skip
        if levels is None or not position.at_stop:
            return position
        leg = position.legs[0]
        contract = next(
            c.symbol for c in listed if (c.option_type, c.strike) == (leg.option_type, leg.strike)
        )
        try:
            return await _at_the_brokers_quote(reader, position, contract, levels, money)
        except Unavailable as exc:  # the next strike out may still fit at its own price
            turned_down[leg.strike] = str(exc)


async def _at_the_brokers_quote(
    reader: DerivativesReader,
    position: Position,
    contract: str,
    levels: Levels,
    money: Money | None,
) -> Position:
    """A bought option at its own quote: paid at the ask, worth the bid, so the gap between them is
    a real cost and none is assumed. Judged again, for the ask is what is really paid. With no bid
    and ask it stays at the chain's last price and the assumed gap."""
    position = replace(position, quote_symbol=contract)
    try:
        quote = await reader.get_quote(contract)
        bid, ask = quote.bid or 0.0, quote.ask or 0.0
    except Exception:  # noqa: BLE001 - the chain has priced it already
        bid = ask = 0.0
    if not 0 < bid <= ask:
        return replace(
            position, price_source=f"{position.price_source}; the broker gave no bid and ask for it"
        )
    leg = position.legs[0]
    real = replace(
        position, fill=ask, gap_pct=0.0,
        offset=position.offset + bid - position.unit_value(levels.entry, levels.at),
        entry_prices={leg.label(): ask},
        price_source=f"bought at the broker's asking price of {ask:,.2f} (buyers bid {bid:,.2f}); "
        "valued during the day at what buyers bid",
    )  # fmt: skip
    lot = position.lot_size
    refused = money.refuses_price(ask * lot) if money else None
    refused = refused or not_worth_taking(real, levels, money)
    if refused:
        raise Unavailable(f"one lot of {lot} ({leg_words(position.legs)}) {refused}")
    return real


def entry_value(position: Position, spot: float, at: datetime) -> float:
    """What one unit costs (or, negative, brings in) at entry: the asking price it was bought at, or
    on a real day the chain's own prices, which `unit_value` gives back at entry through its
    offset."""
    return position.fill if position.fill is not None else position.unit_value(spot, at)
