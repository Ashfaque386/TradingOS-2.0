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
up: `candidates`. Nothing here places anything.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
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


def candidates(structure: str, iv: float, realised: float | None) -> list[tuple[dv.Structure, int]]:
    """The option trades to try, first choice first, each with how many strikes apart its legs
    sit. A spread that is too big is tried one strike wide; `auto` also turns a bought option that
    is too big into a debit spread. A structure the operator picked stays that structure."""
    picked = dv.pick_structure(structure, iv, realised)  # type: ignore[arg-type]
    widths = (dv.SPREAD_STRIKES, 1)
    if picked != "long":
        return [(picked, w) for w in widths]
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
) -> Choice:
    """The first of the `candidates` that can be priced and whose one lot fits the money. `price`
    and `vol` raise `Unavailable` for a contract that has none."""
    try:
        near = dv.ladder_legs("long", direction, spot, strikes, 0)[0]
    except dv.DerivativeError as exc:
        raise Unavailable(f"{symbol}: {exc}") from exc
    iv = vol(near)
    why = ""
    for picked, width in candidates(structure, iv, realised):
        try:
            _check_iv(picked, iv, max_iv)
            legs = tuple(dv.ladder_legs(picked, direction, spot, strikes, width))
            prices = {leg.label(): price(leg) for leg in legs}
            vols = tuple(vol(leg) for leg in legs)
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
        too_big = money.refuses(loss, tied_up) if money else None
        if too_big is None:
            return Choice(picked, legs, prices, vols, loss, tied_up)
        why = f"one lot of {lot} ({leg_words(legs)}) {too_big}"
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

    def costs(self, spot: float, at: datetime, quantity: int, *, opening: bool, side: str) -> float:
        """India's charges for opening (or closing) `quantity` units at `spot` (src.engine.backtest.
        friction): intraday cash, futures, or each option leg on its premium and its bid-ask gap."""
        if self.kind == "option":
            prices = self.leg_prices(spot, at)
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


# ---------------------------------------------------------------- a past day


def _of_choice(
    symbol: str, choice: Choice, lot: int, expiry: date, rate: float, gap_pct: float, source: str
) -> Position:
    return Position(
        "option", _option_words(symbol, expiry, choice.legs), lot_size=lot, legs=choice.legs,
        expiry=expiry, vol=choice.vols[0], leg_vols=choice.vols, gap_pct=gap_pct, rate=rate,
        structure=choice.structure, price_source=source, modelled=True,
        entry_prices=choice.prices,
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
) -> Position:
    """An option trade on the strikes NSE listed, each at the volatility it closed at on `priced`
    (the session before), moved to this minute's price."""
    expiry = u.expiry_after(at.date(), min_days, options=True)
    if expiry is None:
        raise Unavailable(f"no {u.symbol} option had {min_days} days to run")
    _, vol = close_reader(u, priced, expiry, rate)
    years = dv.years_to(expiry, at)
    choice = choose_option(
        u.symbol, direction, spot, u.strikes(expiry), u.lot,
        price=lambda leg: dv.leg_price(leg, spot, years, vol(leg), rate), vol=vol,
        structure=structure, realised=realised, max_iv=max_iv, money=money, gap_pct=gap_pct,
    )  # fmt: skip
    return _of_choice(
        u.symbol, choice, u.lot, expiry, rate, gap_pct,
        f"modelled from NSE's closing prices of {priced:%d %b}: each strike at the volatility it "
        "closed at, moved to this minute's price by Black-Scholes",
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
) -> Position:
    """With no prices kept for the session before."""
    if not realised:
        raise Unavailable(f"too few past sessions of {symbol} to measure its volatility")
    vol = realised
    expiry = dv.pick_expiry(symbol, at.date(), is_trading_day, min_days)
    step = dv.model_strike_step(symbol, spot)
    atm = dv.atm_strike(spot, step)
    reach = range(-dv.SPREAD_STRIKES, dv.SPREAD_STRIKES + 1)
    years = dv.years_to(expiry, at)
    choice = choose_option(
        symbol, direction, spot, [round(atm + i * step, 4) for i in reach], lot,
        price=lambda leg: dv.leg_price(leg, spot, years, vol, rate), vol=lambda leg: vol,
        structure=structure, realised=vol, max_iv=max_iv, money=money, gap_pct=gap_pct,
    )  # fmt: skip
    return _of_choice(
        symbol, choice, lot, expiry, rate, gap_pct,
        f"modelled: Black-Scholes at {symbol}'s own realised volatility of {vol * 100:.0f}%, "
        f"strikes on a modelled {step:g}-point grid (no option prices are kept for the session "
        "before)",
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
    lot = next(c.lot_size for c in listed)
    choice = choose_option(
        symbol, direction, spot, strikes, lot,
        price=lambda leg: ltp(leg.option_type, leg.strike), vol=lambda leg: at_money,
        structure=structure, realised=realised, max_iv=max_iv, money=money, gap_pct=gap_pct,
    )  # fmt: skip
    legs, prices = choice.legs, choice.prices
    chain_value = sum(leg.sign * prices[leg.label()] for leg in legs)
    offset = chain_value - dv.value_at(legs, spot, years, iv, rate)
    return Position(
        "option", _option_words(symbol, expiry, legs), lot_size=lot, legs=legs, expiry=expiry,
        vol=iv, rate=rate, structure=choice.structure, offset=offset, gap_pct=gap_pct,
        price_source=f"the broker's option chain at entry; marked during the day by Black-Scholes "
        f"at the at-the-money option's implied volatility of {iv * 100:.0f}%",
        entry_prices=prices,
    )  # fmt: skip


def entry_value(position: Position, spot: float, at: datetime) -> float:
    """What one unit costs (or, negative, brings in) at entry: on a real day the chain's own
    prices, which `unit_value` gives back at entry through its offset."""
    return position.unit_value(spot, at)
