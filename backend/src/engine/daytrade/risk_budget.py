"""The day-trading risk budget: every proposed order gets PASS or BLOCK, with the reasons.

Ported from day-trader-skill's trader-risk/check.py (MIT, (c) 2026 Jake Schincariol). Its rules
and its one principle are kept: getting out must always be possible. An ENTRY opens or adds to a
position; an EXIT only reduces one. An exit is checked for a short sale only; every other rule
becomes a warning for it. Orders are checked in order as if each PASS had filled, so orders that
are fine one by one but break a limit together are caught.

Not ported: the Alpaca order-format checks and the US ticker and option-symbol rules (the app
builds its own orders), and the pattern-day-trader guard (no such rule in India). Added for
NSE, entries only:
  ban      a derivative on an underlying in the F&O ban period (only closing trades allowed)
  band     a buy at the upper price band, or a sell at the lower one (it may not fill, and a
           locked limit may not let the position out)
  results  an intraday entry in a company on its results day (NSE companies often publish
           during market hours)

What blocks an entry:
  blocked     the symbol is on the blocked list
  size        under the minimum order, over the maximum order
  position    the symbol would be over max_position_pct of the account
  cash        it would dip into the cash buffer, or need more than the cash on hand
  short       selling more than is held, unless shorts are allowed (exits too)
  duplicate   the same symbol and side twice in a batch, or already placed today
  daily limit max_orders_per_day orders placed today
  stop        no stop while one is required; a stop on the wrong side of the entry
  loss        quantity x risk a unit over max_loss_per_trade (the entry: the limit price, else
              the worse of the plan's entry and a fresh price, so a stale plan cannot understate it)
  reward:risk under min_reward_risk
  daily loss  the losses at the stops of today's entries plus this one over max_daily_loss
  trades      max_trades_per_day entries already placed today
  window      before no_entries_before, after no_entries_after, or the market is shut

This is a step of the app's risk gate (`orchestration/risk_gate.py`), after the kill switch,
compliance, the naked-options rule and the correlation limit: a block here is final.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, time
from typing import Any, Literal

from src.engine.daytrade.market import (
    NSE,
    NSE_NO_ENTRIES_AFTER,
    NSE_NO_ENTRIES_BEFORE,
    Market,
    Side,
    to_tick,
)

Segment = Literal["equity", "fno"]


@dataclass(frozen=True, slots=True)
class ProposedOrder:
    symbol: str
    side: Side
    quantity: int
    order_type: Literal["market", "limit"] = "market"
    limit_price: float | None = None
    stop: float | None = None
    target: float | None = None
    plan_entry: float | None = None
    segment: Segment = "equity"
    underlying: str | None = None
    capital_per_unit: float | None = None
    stop_at_broker: bool = True

    @property
    def company(self) -> str:
        return (self.underlying or self.symbol).upper()


@dataclass(frozen=True, slots=True)
class Holding:
    quantity: float  # negative for a short
    value: float  # its value now, a positive number for either side


@dataclass(frozen=True, slots=True)
class PlacedToday:
    symbol: str
    side: Side
    kind: Literal["entry", "exit"]
    max_loss: float | None = None


@dataclass(frozen=True, slots=True)
class RiskLimits:
    max_loss_per_trade: float | None = None
    max_daily_loss: float | None = None
    max_trades_per_day: int | None = None
    max_orders_per_day: int | None = None
    min_reward_risk: float | None = None
    require_stop: bool = True
    min_order_value: float = 0.0
    max_order_value: float | None = None
    max_position_pct: float | None = None
    cash_buffer_pct: float = 0.0
    allow_short: bool = False
    blocked: frozenset[str] = field(default_factory=frozenset)
    no_entries_before: time | None = NSE_NO_ENTRIES_BEFORE
    no_entries_after: time | None = NSE_NO_ENTRIES_AFTER


@dataclass(frozen=True, slots=True)
class MarketState:
    """What the gate knows about the market right now (exchange-local time)."""

    now: datetime
    closed_reason: str | None = None
    session_close: time | None = None
    fresh_prices: Mapping[str, float] = field(default_factory=dict)
    fno_ban: frozenset[str] = field(default_factory=frozenset)
    price_bands: Mapping[str, tuple[float, float]] = field(default_factory=dict)
    results_today: frozenset[str] = field(default_factory=frozenset)


def fingerprint(order: ProposedOrder) -> str:
    """The exact order that was checked: an approval is only good for this one."""
    blob = json.dumps(asdict(order), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def window_check(state: MarketState, limits: RiskLimits, market: Market) -> list[str]:
    """Reasons an entry cannot be placed now. Empty when the window is off."""
    before, after = limits.no_entries_before, limits.no_entries_after
    if before is None and after is None:
        return []
    now = state.now
    stamp = f"{now:%a %Y-%m-%d %H:%M}"
    if state.closed_reason:
        return [f"window: the market is closed today ({state.closed_reason}, {stamp})"]
    close = state.session_close or market.closes
    t = now.time().replace(second=0, microsecond=0)
    if t < market.opens or now.time() >= close:
        return [
            f"window: the market is closed ({stamp}; the session is {market.opens:%H:%M} to "
            f"{close:%H:%M})"
        ]
    if after is not None and close != market.closes:  # an early close moves the cutoff up
        shift = Market.minutes_between(close, market.closes)
        m = after.hour * 60 + after.minute - shift
        after = time(m // 60, m % 60)
    if before is not None and t < before:
        return [f"window: no new entries before {before:%H:%M} (it is {t:%H:%M})"]
    if after is not None and t > after:
        return [f"window: no new entries after {after:%H:%M} (it is {t:%H:%M})"]
    return []


def check(
    orders: Sequence[ProposedOrder],
    limits: RiskLimits,
    *,
    cash: float,
    holdings: Mapping[str, Holding] | None = None,
    placed_today: Sequence[PlacedToday] = (),
    state: MarketState,
    market: Market = NSE,
    tick: float = 0.05,
) -> dict[str, Any]:
    """Pure. Returns {"results": [...], "pass": n, "block": n, "warnings": [...]}."""
    held: dict[str, Holding] = dict(holdings or {})
    acct_cash = cash
    blocked = {b.upper() for b in limits.blocked}
    entries_today = [p for p in placed_today if p.kind == "entry"]
    top_warn: list[str] = []
    loss_today = 0.0
    for p in entries_today:
        if p.max_loss is None:
            top_warn.append(
                f"an entry placed today ({p.side} {p.symbol}) has no max loss recorded; not "
                "counted in the daily loss"
            )
        else:
            loss_today += p.max_loss
    placed_keys = {(p.symbol.upper(), p.side) for p in placed_today}
    win_reasons = window_check(state, limits, market)
    seen: set[tuple[str, str]] = set()
    results: list[dict[str, Any]] = []
    batch_entries, batch_loss = 0, 0.0

    for i, o in enumerate(orders, 1):
        reasons: list[str] = []
        warns: list[str] = []
        info: list[str] = []
        later: list[str] = []  # entry-only reasons, warnings for an exit
        sym = o.symbol.strip().upper()
        long = o.side == "buy"
        q = o.quantity
        if not sym:
            reasons.append("format: no symbol")
        if o.side not in ("buy", "sell"):
            reasons.append(f"format: the side must be buy or sell, got {o.side!r}")
        if q <= 0:
            reasons.append("format: the quantity must be above 0")
        if o.order_type == "limit" and o.limit_price is None:
            reasons.append("format: a limit order needs a limit price")

        # the reference price: what one unit costs to get in
        live = state.fresh_prices.get(sym)
        ref: float | None
        if o.order_type == "limit" and o.limit_price:
            ref, ref_from = o.limit_price, "the limit price"
        else:
            cands = [(p, w) for p, w in ((o.plan_entry, "the plan's entry"),
                                         (live, "the latest price")) if p]  # fmt: skip
            if cands:
                pick = max(cands, key=lambda x: x[0]) if long else min(cands, key=lambda x: x[0])
                ref, ref_from = to_tick(pick[0], tick), pick[1]
                if ref_from == "the latest price" and o.plan_entry:
                    info.append(
                        f"{sym} last {ref} is past the plan's entry {o.plan_entry}: the risk is "
                        f"measured from {ref}"
                    )
            else:
                ref, ref_from = None, None
        value = q * ref if ref else None

        # entry or exit
        h = held.get(sym, Holding(0.0, 0.0))
        exiting = (not long and h.quantity > 1e-9 and q <= h.quantity + 1e-9) or (
            long and h.quantity < -1e-9 and q <= -h.quantity + 1e-9
        )
        kind = "exit" if exiting else "entry"
        if kind == "entry" and value is None:
            later.append(f"price: no price for {sym} to size the order")

        if sym in blocked:
            later.append(f"blocked: {sym} is on the blocked list")
        if value is not None:
            if value < limits.min_order_value - 0.005:
                later.append(
                    f"size: {value:,.2f} is under the {limits.min_order_value:,g} minimum order"
                )
            if limits.max_order_value and value > limits.max_order_value + 0.005:
                later.append(
                    f"size: {value:,.2f} is over the {limits.max_order_value:,g} maximum order"
                )

        # account effects, simulated in order
        total = acct_cash + sum(x.value for x in held.values())
        buffer = total * limits.cash_buffer_pct / 100.0
        required = q * (o.capital_per_unit if o.capital_per_unit is not None else (ref or 0))
        if kind == "entry" and value is not None:
            after = acct_cash - required
            if after < -0.005:
                later.append(f"cash: needs {required:,.2f} but only {acct_cash:,.2f} is free")
            elif after < buffer - 0.005:
                later.append(
                    f"cash: leaves {max(after, 0):,.2f}, under the {limits.cash_buffer_pct:g}% "
                    "buffer "
                    f"of {buffer:,.2f}"
                )
            pos_after = h.value + value
            if limits.max_position_pct and total > 0:
                cap = total * limits.max_position_pct / 100.0
                if pos_after > cap + 0.005:
                    later.append(
                        f"position: {sym} would be {pos_after:,.2f}, "
                        f"{100 * pos_after / total:.1f}% "
                        f"of the {total:,.2f} account, over the {limits.max_position_pct:g}% cap"
                    )
        if not long and kind == "entry" and q > h.quantity + 1e-9 and not limits.allow_short:
            reasons.append(
                f"short: selling more {sym} than is held ({h.quantity:g}); short selling is off"
            )

        # NSE: the ban period, the price band and results day
        if kind == "entry":
            if o.segment == "fno" and o.company in state.fno_ban:
                later.append(
                    f"ban: {o.company} is in the F&O ban period: no new derivative position, only "
                    "closing ones"
                )
            band = state.price_bands.get(sym)
            if band and ref:
                lower, upper = band
                if long and ref >= upper - tick / 2:
                    later.append(
                        f"band: {sym} is at its upper price band {upper}: a buy may not fill"
                    )
                if not long and ref <= lower + tick / 2:
                    later.append(
                        f"band: {sym} is at its lower price band {lower}: a sell may not fill"
                    )
            if o.company in state.results_today:
                later.append(
                    f"results: {o.company} publishes its results today: no new intraday entry"
                )

        # the day trade: stop, loss, reward:risk, daily loss, trades, window
        max_loss = risk = rr = None
        if kind == "entry":
            if o.stop and not o.stop_at_broker:
                warns.append(
                    f"the stop {o.stop} is in the plan only, not at the broker: the engine must "
                    "watch it"
                )
            if not o.stop:
                if limits.require_stop:
                    later.append("stop: no stop. Every entry needs one")
                else:
                    warns.append("no stop: the loss is not capped, so it is not in the daily loss")
            elif ref:
                if (long and o.stop >= ref - tick / 2) or (not long and o.stop <= ref + tick / 2):
                    later.append(
                        f"stop: the stop {o.stop} must be {'below' if long else 'above'} the entry "
                        f"{ref} for a {o.side}"
                    )
                else:
                    risk = round(abs(ref - o.stop), 4)
                    max_loss = round(q * risk, 2)
                    loss_cap = limits.max_loss_per_trade
                    if loss_cap and max_loss > loss_cap + 0.005:
                        later.append(
                            f"loss: {q} x {risk:g} risk a unit = {max_loss:,.2f} at the stop, over "
                            f"the {loss_cap:,g} max loss per trade"
                        )
                    if o.target:
                        if (long and o.target <= ref + tick / 2) or (
                            not long and o.target >= ref - tick / 2
                        ):
                            later.append(
                                f"target: the target {o.target} must be "
                                f"{'above' if long else 'below'} the entry {ref}"
                            )
                        else:
                            rr = round(abs(o.target - ref) / risk, 2)
                            if limits.min_reward_risk and rr < limits.min_reward_risk - 1e-9:
                                later.append(
                                    f"reward:risk: {rr:.2f} (target {o.target}, entry {ref}, stop "
                                    f"{o.stop}) is under the minimum {limits.min_reward_risk:g}"
                                )
                    elif limits.min_reward_risk:
                        later.append("reward:risk: no target to measure it against")
            if limits.max_daily_loss and max_loss is not None:
                used = loss_today + batch_loss
                if used + max_loss > limits.max_daily_loss + 0.005:
                    later.append(
                        f"daily loss: {used:,.2f} already at risk today plus {max_loss:,.2f} for "
                        f"this one = {used + max_loss:,.2f}, over the {limits.max_daily_loss:,g} "
                        "daily loss limit"
                    )
            cap_t = limits.max_trades_per_day
            if cap_t and len(entries_today) + batch_entries >= cap_t:
                later.append(
                    f"trades: {len(entries_today)} entries placed today plus {batch_entries} "
                    "passed "
                    f"earlier in this batch; the limit is {cap_t} a day"
                )
            later.extend(win_reasons)
            if ref and risk:
                info.append(
                    f"entry {ref} ({ref_from}), stop {o.stop}, target {o.target or 'none'}: risk "
                    f"{risk:g} a unit, max loss {max_loss:,.2f}"
                )

        # duplicates and the daily order limit
        key = (sym, o.side)
        if key in seen:
            later.append(f"duplicate: a second {o.side} {sym} in this batch")
        if key in placed_keys:
            later.append(f"duplicate: a {o.side} {sym} was already placed today")
        passed = sum(1 for r in results if r["verdict"] == "PASS")
        cap_n = limits.max_orders_per_day
        if cap_n and len(placed_today) + passed >= cap_n:
            later.append(
                f"daily limit: {len(placed_today)} placed today plus {passed} passed earlier in "
                "this "
                f"batch; the limit is {cap_n} a day"
            )
        seen.add(key)

        if kind == "entry":
            reasons.extend(later)
        else:
            warns.extend("exit, not blocked: " + x for x in later)
        verdict = "BLOCK" if reasons else "PASS"
        if verdict == "PASS":
            sign = 1 if long else -1
            if kind == "entry":
                batch_entries += 1
                batch_loss += max_loss or 0.0
                acct_cash -= required
                held[sym] = Holding(h.quantity + sign * q, h.value + (value or 0.0))
            else:
                acct_cash += value or 0.0
                held[sym] = Holding(h.quantity + sign * q, max(h.value - (value or 0.0), 0.0))
        results.append(
            {
                "index": i,
                "symbol": sym,
                "side": o.side,
                "kind": kind,
                "quantity": q,
                "value": round(value, 2) if value is not None else None,
                "entry_ref": ref,
                "stop": o.stop,
                "target": o.target,
                "risk_per_unit": risk,
                "max_loss": max_loss,
                "reward_risk": rr,
                "fingerprint": fingerprint(o),
                "verdict": verdict,
                "reasons": reasons,
                "warnings": warns,
                "info": info,
            }
        )
    return {
        "now": f"{state.now:%Y-%m-%d %H:%M}",
        "results": results,
        "pass": sum(1 for r in results if r["verdict"] == "PASS"),
        "block": sum(1 for r in results if r["verdict"] == "BLOCK"),
        "warnings": top_warn,
        "cash_after": round(acct_cash, 2),
        "today": {
            "orders_placed": len(placed_today),
            "entries_placed": len(entries_today),
            "loss_at_risk": round(loss_today, 2),
        },
    }
