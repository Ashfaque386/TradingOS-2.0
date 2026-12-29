"""Futures and options for the day-trading playbooks (Phase 4): NSE's expiries, the strike grid,
the option structures a setup's direction picks, their value and their most-possible loss.

Pure: no network, no files, no clock. The calendar is a parameter (`is_trading_day`), and so is
every price. Two things here are models, and say so wherever they are used:

- `model_strike_step`: NSE sets each stock's strike interval itself; for a past day, with no
  contract list kept, the step is taken as about 1% of the price on NSE's usual intervals. A live
  day uses the broker's listed strikes instead.
- `value_at`: an option's price from Black-Scholes at a volatility. A replay takes it from the
  market's own closes of the session before (src.data.fo_prices), or, with none kept, from the
  stock's realised volatility (`realised_vol`); a live day prices the entry from the broker's
  chain and marks the position at the entry's implied volatility (src.orchestrator.instruments).

Expiries (NSE, from 1 September 2025): every equity derivative expires on a Tuesday, moved to the
trading day before when that Tuesday is a holiday. Stock and BANKNIFTY contracts are monthly (the
month's last Tuesday); NIFTY also has weekly contracts, every Tuesday.
"""

from __future__ import annotations

import calendar
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Literal

from src.engine.options_pricing import black_scholes_price

INDICES = ("NIFTY", "BANKNIFTY")
WEEKLY = frozenset({"NIFTY"})
INDEX_STEPS = {"NIFTY": 50.0, "BANKNIFTY": 100.0}
EXPIRY_CLOSE = time(15, 30)
STEPS = (0.5, 1.0, 2.5, 5.0, 10.0, 20.0, 50.0, 100.0, 250.0, 500.0)
SPREAD_STRIKES = 2  # a spread's far leg sits this many strikes from the near one
YEAR_SECONDS = 365 * 24 * 3600

Structure = Literal["long", "debit_spread", "credit_spread"]
Direction = Literal["up", "down"]
TradingDay = Callable[[date], bool]


class DerivativeError(ValueError):
    """The instrument cannot be built; the message says why."""


# ---------------------------------------------------------------- expiries


def last_tuesday(year: int, month: int) -> date:
    last = date(year, month, calendar.monthrange(year, month)[1])
    return last - timedelta(days=(last.weekday() - 1) % 7)


def _settle(d: date, is_trading_day: TradingDay) -> date:
    """A Tuesday that is a holiday moves to the trading day before it."""
    for _ in range(10):
        if is_trading_day(d):
            return d
        d -= timedelta(days=1)
    raise DerivativeError(f"no trading day in the ten days before {d}")


def expiries(underlying: str, day: date, is_trading_day: TradingDay, months: int = 3) -> list[date]:
    """The contract expiries on or after `day`, soonest first: the next `months` monthly ones, and
    for NIFTY every weekly Tuesday before the last of them."""
    out: set[date] = set()
    y, m = day.year, day.month
    while len(out) < months:
        e = _settle(last_tuesday(y, m), is_trading_day)
        if e >= day:
            out.add(e)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    if underlying.upper() in WEEKLY:
        last = max(out)
        tue = day + timedelta(days=(1 - day.weekday()) % 7)
        while tue <= last:
            e = _settle(tue, is_trading_day)
            if e >= day:
                out.add(e)
            tue += timedelta(days=7)
    return sorted(out)


def pick_expiry(underlying: str, day: date, is_trading_day: TradingDay, min_days: int) -> date:
    """The soonest expiry with at least `min_days` calendar days to run: never today's (no new
    position on its own expiry day), and with `min_days` > 0 never the last few days of one."""
    for e in expiries(underlying, day, is_trading_day):
        if (e - day).days >= max(1, min_days):
            return e
    raise DerivativeError(f"no {underlying} expiry with {min_days} days to run")


def years_to(expiry: date, now: datetime) -> float:
    """Time to the expiry's close, in years (365-day, as src.engine.options_pricing counts)."""
    seconds = (datetime.combine(expiry, EXPIRY_CLOSE) - now).total_seconds()
    return max(seconds, 0.0) / YEAR_SECONDS


# ---------------------------------------------------------------- strikes and volatility


def model_strike_step(underlying: str, price: float) -> float:
    """The strike interval: an index's own, or for a stock about 1% of its price on NSE's usual
    intervals (a model: NSE sets each stock's interval itself)."""
    if underlying.upper() in INDEX_STEPS:
        return INDEX_STEPS[underlying.upper()]
    if price <= 0:
        raise DerivativeError("the price must be positive")
    fits = [s for s in STEPS if s <= price * 0.012]
    return fits[-1] if fits else STEPS[0]


def atm_strike(price: float, step: float) -> float:
    """The strike nearest the price (the lower when it sits halfway)."""
    k = math.floor(price / step + 0.5 - 1e-9)
    return round(k * step, 4)


def realised_vol(daily_closes: Sequence[float]) -> float | None:
    """Annualised volatility of the closes' log returns (252 sessions); None under 10 returns."""
    closes = [c for c in daily_closes if c > 0]
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:], strict=False)]
    if len(rets) < 10:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var) * math.sqrt(252)


# ---------------------------------------------------------------- structures


@dataclass(frozen=True, slots=True)
class Leg:
    option_type: Literal["CE", "PE"]
    strike: float
    action: Literal["buy", "sell"]

    @property
    def sign(self) -> int:
        return 1 if self.action == "buy" else -1

    def label(self) -> str:
        return f"{self.action} {self.strike:g} {self.option_type}"


def structure_legs(
    structure: Structure,
    direction: Direction,
    spot: float,
    step: float,
    width: int = SPREAD_STRIKES,
) -> list[Leg]:
    """The legs on an even grid of strikes: a long option is the at-the-money call (up) or put
    (down); a debit spread buys that and sells the one `width` strikes further out; a credit
    spread sells the at-the-money option on the other side and buys the one further out as its
    hedge (a bull put spread for up, a bear call spread for down). One unit of each."""
    atm = atm_strike(spot, step)
    ladder = [round(atm + i * step, 4) for i in range(-width, width + 1)]
    return ladder_legs(structure, direction, atm, ladder, 0 if structure == "long" else width)


def ladder_legs(
    structure: Structure, direction: Direction, spot: float, strikes: Sequence[float], width: int
) -> list[Leg]:
    """`structure_legs` on the strikes that are really listed, with the far leg `width` of them
    away: NSE's ladders are not always evenly spaced. A long option is the strike `width` out from
    the nearest one: higher for a call, lower for a put, so cheaper."""
    if structure not in ("long", "debit_spread", "credit_spread"):
        raise DerivativeError(f"unknown structure {structure!r}")
    ladder = sorted(set(strikes))
    if not ladder:
        raise DerivativeError("no strikes are listed")
    near = min(range(len(ladder)), key=lambda i: (abs(ladder[i] - spot), ladder[i]))
    call = (direction == "up") == (structure != "credit_spread")
    side: Literal["CE", "PE"] = "CE" if call else "PE"
    far = near + width if call else near - width
    if not 0 <= far < len(ladder):
        raise DerivativeError(f"no strike is listed {width} from {ladder[near]:g}")
    if structure == "long":
        return [Leg(side, ladder[far], "buy")]
    first, second = ("sell", "buy") if structure == "credit_spread" else ("buy", "sell")
    return [Leg(side, ladder[near], first), Leg(side, ladder[far], second)]  # type: ignore[arg-type]


def leg_price(leg: Leg, spot: float, years: float, vol: float, rate: float) -> float:
    """One leg's Black-Scholes price; at or past the expiry, its intrinsic value."""
    if years <= 0 or vol <= 0:
        intrinsic = spot - leg.strike if leg.option_type == "CE" else leg.strike - spot
        return max(intrinsic, 0.0)
    return black_scholes_price(
        option_type=leg.option_type, spot=spot, strike=leg.strike, time_to_expiry=years,
        rate=rate, vol=vol,
    )  # fmt: skip


def value_at(legs: Sequence[Leg], spot: float, years: float, vol: float, rate: float) -> float:
    """The position's value a unit: what it would sell for (negative for a credit spread, what it
    would cost to buy back)."""
    return sum(leg.sign * leg_price(leg, spot, years, vol, rate) for leg in legs)


def max_loss_per_unit(legs: Sequence[Leg], entry_value: float) -> float:
    """The most a unit can lose: the debit paid for a long option or a debit spread; the spread's
    width less the credit taken for a credit spread."""
    if entry_value >= 0:
        return entry_value
    strikes = sorted(leg.strike for leg in legs)
    return (strikes[-1] - strikes[0]) + entry_value


def pick_structure(
    chosen: Literal["auto", "long", "debit_spread", "credit_spread"],
    iv: float,
    realised: float | None,
    rich: float = 1.25,
) -> Structure:
    """`auto`: a long option, or a debit spread when the options are rich (their volatility at
    least `rich` times the stock's realised volatility), so the sold leg pays for part of it."""
    if chosen != "auto":
        return chosen
    if realised and iv >= rich * realised:
        return "debit_spread"
    return "long"
