"""Position sizing for one day trade: the budget and the max loss per trade decide the size.

Ported from day-trader-skill's trader-budget/size.py (MIT, (c) 2026 Jake Schincariol), its
plan mode. (Its weights mode, for copying a portfolio, is not ported.) Changed: a sell side;
quantities in whole lots (a lot of 1 for shares); trading costs counted in the loss at the stop;
and a per-unit capital figure, so futures and intraday margin size against the margin they tie
up rather than the full price.

    quantity = the smallest of, rounded down to whole lots:
      max loss       max_loss_per_trade / (risk a unit + costs a unit)
      position cap   budget x max_position_pct / the entry
      max order      max_order_value / the entry
      cash           (budget, or the cash on hand, minus the cash buffer) / capital a unit

The entry it sizes at: a limit order's price; for a market order the plan's entry, or a fresh
price when that is worse for the trade (higher for a buy, lower for a sell), because a price
that ran since the plan means a bigger loss at the same stop. A quantity of zero is a plain
refusal, and so is a reward:risk under the minimum (the price ran toward the target).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_FLOOR
from typing import Any

from src.engine.daytrade.market import Side, dec, to_tick


class SizeError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class BudgetLimits:
    """The operator's budget rules (Settings > Operating values), in the account's currency."""

    budget: float
    max_loss_per_trade: float | None = None
    max_position_pct: float | None = None
    max_order_value: float | None = None
    min_order_value: float = 0.0
    cash_buffer_pct: float = 0.0
    min_reward_risk: float | None = None
    blocked: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True, slots=True)
class Sizing:
    symbol: str
    side: Side
    entry: float
    entry_from: str
    stop: float
    target: float
    risk_per_unit: float
    reward_risk: float
    quantity: int
    lots: int
    lot_size: int
    bound_by: str
    limits: list[dict[str, Any]]
    value: float
    max_loss: float
    max_loss_with_costs: float
    cash_available: float
    refusal: str | None

    @property
    def ok(self) -> bool:
        return self.refusal is None and self.quantity > 0


def _units(amount: float, per_unit: float, lot: int) -> int:
    """Whole lots of units that fit in `amount` at `per_unit` each, counted exactly."""
    if amount <= 0 or per_unit <= 0:
        return 0
    units = int((dec(round(amount, 2)) / dec(round(per_unit, 6))).to_integral_value(ROUND_FLOOR))
    return units - units % lot


def size_trade(
    symbol: str,
    side: Side,
    entry: float,
    stop: float,
    target: float,
    limits: BudgetLimits,
    *,
    tick: float = 0.05,
    lot_size: int = 1,
    limit_price: float | None = None,
    fresh_price: float | None = None,
    cash: float | None = None,
    cost_per_unit: float = 0.0,
    capital_per_unit: float | None = None,
) -> Sizing:
    """One plan plus the operator's limits -> the size. The quantity may be 0, with the reason
    in `refusal`. `capital_per_unit` is what one unit ties up (a futures margin a unit, or the
    intraday margin); the price when not given."""
    sym = symbol.strip().upper()
    if not sym:
        raise SizeError("the plan has no symbol")
    if side not in ("buy", "sell"):
        raise SizeError(f"the side is buy or sell, got {side!r}")
    if lot_size < 1:
        raise SizeError("the lot size must be at least 1")
    for name, v in (("entry", entry), ("stop", stop), ("target", target)):
        if v is None or v <= 0:
            raise SizeError(f"the plan needs a positive {name}")
    if sym in {b.upper() for b in limits.blocked}:
        raise SizeError(f"{sym} is on the blocked list")
    if limits.budget <= 0:
        raise SizeError("no budget: set it in Settings > Operating values")
    if not 0 <= limits.cash_buffer_pct < 100:
        raise SizeError("the cash buffer must be between 0 and 100 %")
    long = side == "buy"

    if limit_price is not None:
        ref, ref_from = to_tick(limit_price, tick), "limit"
    elif fresh_price is not None and (
        (long and to_tick(fresh_price, tick) > to_tick(entry, tick))
        or (not long and to_tick(fresh_price, tick) < to_tick(entry, tick))
    ):
        ref, ref_from = to_tick(fresh_price, tick), "price"
    else:
        ref, ref_from = to_tick(entry, tick), "plan"
    stop, target = to_tick(stop, tick), to_tick(target, tick)
    if (long and stop >= ref) or (not long and stop <= ref):
        raise SizeError(
            f"the stop {stop} is not {'below' if long else 'above'} the entry {ref}; a "
            f"{'buy' if long else 'sell'} needs its stop {'underneath' if long else 'above'}"
        )
    if (long and target <= ref) or (not long and target >= ref):
        raise SizeError(
            f"the target {target} is not {'above' if long else 'below'} the entry {ref}: the move "
            "has already happened. Skip it or make a new plan."
        )
    risk = float(abs(dec(ref) - dec(stop)))
    reward = float(abs(dec(target) - dec(ref)))

    cash_buffer = round(limits.budget * limits.cash_buffer_pct / 100.0, 2)
    available = limits.budget - cash_buffer
    cash_from = "the budget less the cash buffer"
    if cash is not None and cash - cash_buffer < available - 0.005:
        available = cash - cash_buffer
        cash_from = "the cash on hand less the cash buffer"
    available = max(round(available, 2), 0.0)
    per_capital = capital_per_unit if capital_per_unit is not None else ref

    rows: list[dict[str, Any]] = []
    if limits.max_loss_per_trade:
        per = risk + cost_per_unit
        rows.append(
            {
                "name": "max loss",
                "amount": limits.max_loss_per_trade,
                "per_unit": round(per, 4),
                "units": _units(limits.max_loss_per_trade, per, lot_size),
            }
        )
    if limits.max_position_pct:
        cap = round(limits.budget * limits.max_position_pct / 100.0, 2)
        rows.append(
            {"name": "position cap", "amount": cap, "per_unit": ref,
             "units": _units(cap, ref, lot_size)}
        )  # fmt: skip
    if limits.max_order_value:
        rows.append(
            {"name": "max order", "amount": limits.max_order_value, "per_unit": ref,
             "units": _units(limits.max_order_value, ref, lot_size)}
        )  # fmt: skip
    rows.append(
        {"name": "cash", "amount": available, "per_unit": per_capital,
         "units": _units(available, per_capital, lot_size), "from": cash_from}
    )  # fmt: skip

    qty = max(0, min(r["units"] for r in rows))
    bound = next(r["name"] for r in rows if r["units"] == qty)
    for r in rows:
        r["binds"] = r["name"] == bound
    value = round(qty * ref, 2)
    loss = round(qty * risk, 2)
    loss_costs = round(qty * (risk + cost_per_unit), 2)
    rr = round(reward / risk, 2)
    refusal = None
    if qty == 0:
        if bound == "max loss":
            refusal = (
                f"one {'lot' if lot_size > 1 else 'unit'} risks "
                f"{(risk + cost_per_unit) * lot_size:.2f} (entry {ref} to stop {stop}"
                f"{', with costs' if cost_per_unit else ''}), more than the "
                f"{limits.max_loss_per_trade:g} max loss per trade. No order: skip it, or plan a "
                "closer stop."
            )
        else:
            unit = "lot" if lot_size > 1 else "unit"
            refusal = f"one {unit} of {sym} is over the {bound} limit. No order."
    elif limits.min_reward_risk and reward < limits.min_reward_risk * risk - 1e-9:
        refusal = (
            f"reward:risk {reward / risk:.2f} (target {target}, entry {ref}, stop {stop}) is under "
            f"the minimum {limits.min_reward_risk:g}. No order: skip it, or make a new plan."
        )
    elif value < limits.min_order_value - 0.005:
        refusal = (
            f"{qty} of {sym} is {value:.2f}, under the {limits.min_order_value:g} minimum order."
        )
    return Sizing(
        symbol=sym,
        side=side,
        entry=ref,
        entry_from=ref_from,
        stop=stop,
        target=target,
        risk_per_unit=round(risk, 4),
        reward_risk=rr,
        quantity=qty,
        lots=qty // lot_size,
        lot_size=lot_size,
        bound_by=bound,
        limits=rows,
        value=value,
        max_loss=loss,
        max_loss_with_costs=loss_costs,
        cash_available=available,
        refusal=refusal,
    )
