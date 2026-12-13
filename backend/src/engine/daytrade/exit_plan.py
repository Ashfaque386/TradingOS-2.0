"""The exit planner: sets the stop and the target BEFORE the entry, so the way out is known.

Ported from day-trader-skill's trader-exit/exit.py (MIT, (c) 2026 Jake Schincariol). Its stop
and target rules and its refusals are kept. Changed: prices round to the instrument's tick (not
the cent), and a sell side (its stop above the entry, its target below).

Stops, rounded away from the entry to the tick:
  or_mid   the opening-range midpoint (the default for an opening-range breakout)
  or_far   the far side of the range: its low for a buy, its high for a sell
  price    a given price
  pct      a percentage beyond the entry
  atr      k x the 14-bar ATR of the session's bars up to the entry
Targets, rounded to the nearest tick: an R multiple (entry +/- R x risk), or a price.

Refused, with the reason: a stop on the wrong side of the entry, a target on the wrong side, and
a risk under 0.05 % of the price (too tight to survive the spread). A stop is a plan, not a
guarantee: a gap or a fast market can fill past it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import time
from decimal import Decimal
from typing import Literal

from src.engine.daytrade.market import Bar, Side, away_from_entry, dec, to_tick

StopRule = Literal["or_mid", "or_far", "price", "pct", "atr"]
TargetRule = Literal["r", "price"]
ATR_BARS = 14
MIN_RISK_PCT = Decimal("0.05")
NOTE = "A stop is a plan, not a guarantee: a gap or a fast market can fill past it."


class PlanError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ExitPlan:
    side: Side
    entry: float
    stop: float
    stop_label: str
    target: float
    target_r: float
    reward_risk: float
    risk: float
    flat_by: time | None = None
    note: str = NOTE


def atr_of(bars: Sequence[Bar], n: int = ATR_BARS) -> tuple[float, int]:
    """Average true range of the last n bars (all of them when fewer). The session's first bar
    uses its own high - low (no overnight gap)."""
    if not bars:
        raise PlanError("an ATR needs at least one bar")
    trs: list[float] = []
    prev: float | None = None
    for b in bars:
        tr = b.high - b.low
        if prev is not None:
            tr = max(tr, abs(b.high - prev), abs(b.low - prev))
        trs.append(tr)
        prev = b.close
    use = trs[-n:]
    return sum(use) / len(use), len(use)


def plan_exit(
    entry: float,
    *,
    side: Side = "buy",
    tick: float = 0.05,
    stop_rule: StopRule = "or_mid",
    stop_param: float | None = None,
    target_rule: TargetRule = "r",
    target_param: float = 2.0,
    or_high: float | None = None,
    or_low: float | None = None,
    atr: float | None = None,
    entry_time: time | None = None,
    flat_by: time | None = None,
) -> ExitPlan:
    """The stop, the target and the risk, on the tick grid. Raises PlanError with the reason."""
    long = side == "buy"
    e = to_tick(entry, tick)
    if e <= 0:
        raise PlanError("the entry price must be above 0")
    if stop_rule in ("or_mid", "or_far"):
        if or_high is None or or_low is None:
            raise PlanError("an opening-range stop needs the range's high and low")
        oh, ol = to_tick(or_high, tick), to_tick(or_low, tick)
        if oh <= ol:
            raise PlanError(f"the opening-range high {oh} must be above its low {ol}")
        if stop_rule == "or_mid":
            raw: Decimal = (dec(oh) + dec(ol)) / 2
            label = "opening-range midpoint"
        else:
            raw = dec(ol if long else oh)
            label = "opening-range low" if long else "opening-range high"
    elif stop_param is None or stop_param <= 0:
        raise PlanError(f"a {stop_rule} stop needs a number above 0")
    elif stop_rule == "price":
        raw, label = dec(stop_param), "the given price"
    elif stop_rule == "pct":
        if stop_param >= 100:
            raise PlanError("a percentage stop must be under 100")
        frac = dec(stop_param) / 100
        raw = dec(e) * (1 - frac if long else 1 + frac)
        label = f"{stop_param:g}% {'under' if long else 'over'} the entry"
    elif stop_rule == "atr":
        if atr is None:
            raise PlanError("an ATR stop needs the session's ATR")
        a = dec(round(atr, 6))
        raw = dec(e) - dec(stop_param) * a if long else dec(e) + dec(stop_param) * a
        label = f"{stop_param:g} x ATR {'under' if long else 'over'} the entry"
    else:
        raise PlanError(f"unknown stop rule {stop_rule!r}")
    stop = away_from_entry(raw, tick, side)
    if (long and stop >= e) or (not long and stop <= e):
        raise PlanError(
            f"the stop {stop} ({label}) is on the wrong side of the entry {e}: a "
            f"{'buy' if long else 'sell'}'s stop goes {'under' if long else 'over'} it"
        )
    if stop <= 0:
        raise PlanError(f"the stop works out to {stop}: pick a stop above 0")
    risk = dec(e) - dec(stop) if long else dec(stop) - dec(e)
    floor_risk = dec(e) * MIN_RISK_PCT / 100
    if risk < floor_risk:
        raise PlanError(
            f"the stop is {risk} from the entry, less than 0.05% of the price: too tight to "
            "survive "
            "the spread, normal wiggle would stop it out. Widen it."
        )
    if target_rule == "r":
        if target_param <= 0:
            raise PlanError("the target needs an R multiple above 0, like 1R or 2R")
        move = dec(target_param) * risk
        target = to_tick(dec(e) + move if long else dec(e) - move, tick)
    else:
        target = to_tick(target_param, tick)
    if (long and target <= e) or (not long and target >= e):
        raise PlanError(
            f"the target {target} is on the wrong side of the entry {e}: a "
            f"{'buy' if long else 'sell'}'s target goes {'above' if long else 'below'} it"
        )
    reward = dec(target) - dec(e) if long else dec(e) - dec(target)
    rr = float((reward / risk).quantize(Decimal("0.01")))
    if entry_time and flat_by and entry_time >= flat_by:
        raise PlanError(
            f"the entry at {entry_time:%H:%M} is at or after the flat-by {flat_by:%H:%M}: there is "
            "no time left to hold it"
        )
    return ExitPlan(
        side=side,
        entry=e,
        stop=stop,
        stop_label=label,
        target=target,
        target_r=float(target_param) if target_rule == "r" else rr,
        reward_risk=rr,
        risk=float(risk),
        flat_by=flat_by,
    )
