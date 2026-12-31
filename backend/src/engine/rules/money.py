"""What a rule's trades would have made: the size the desk's limits allow, India's charges, and an
allowance for the gap between what buyers bid and sellers ask.

Every trade is counted on its own, as if the money were always free: this asks whether a rule has
an edge, not what an account would have earned.

An index trade is one bought option. NSE's own option prices do not go back far enough by the
minute, so the option is priced by Black-Scholes from the India VIX of the day before: a model, and
the page says so.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from src.engine.backtest.friction import (
    FrictionModel,
    compute_leg_costs,
    compute_option_leg_costs,
)
from src.engine.daytrade import derivatives as dv
from src.engine.rules.grid import Floats, Grid, Ints
from src.engine.rules.multi_day import Held
from src.engine.rules.walk import Entries, Exits

GAP_SHARE = 0.0003  # of the turnover of one side: what crossing the bid-ask gap costs a round trip
DEMAT_CHARGE = 15.34  # Zerodha's and CDSL's charge for shares sold out of the demat account
IV_OVER_VIX = 1.15  # what an option buyer pays, against the VIX (30-31 Dec 2026 broker quotes)
DAYS_LEFT = {"NIFTY": 5, "BANKNIFTY": 18}  # to the expiry, on average
OUT_REACH = 6  # strikes further out than the nearest that may be bought instead
RATE = 0.065
MODEL = FrictionModel()


@dataclass(frozen=True)
class Money:
    """The desk's limits a trade is sized to."""

    max_loss: float
    position: float
    option_cost: float
    option_gap_pct: float = 0.5  # crossing an index option's bid-ask gap, % of its price a side
    lots: Mapping[str, int] | None = None


@dataclass(frozen=True)
class Results:
    """One row a trade."""

    day: Ints  # the day it was entered, days since 1970
    net: Floats  # rupees after costs
    risk: Floats  # rupees lost at the stop, before costs
    gross: Floats
    held: Floats | None = None  # rupees the whole list would have made with the same money
    block: Ints | None = None  # trades that shared the same days count as one (multi-day)
    left_out: int = 0  # setups one share or one lot of which was too big

    def __len__(self) -> int:
        return len(self.day)


def _intraday(turnover: Floats, *, is_buy: bool) -> Floats:
    """`compute_leg_costs` for many trades at once: only the brokerage's cap is not a plain share
    of the turnover."""
    unit = compute_leg_costs(turnover=1.0, is_buy=is_buy, is_delivery=False, model=MODEL)
    plain = unit.total - unit.brokerage * (1 + MODEL.gst_pct)
    fee = np.minimum(turnover * MODEL.intraday_brokerage_pct, MODEL.intraday_brokerage_cap)
    return np.asarray(turnover * plain + fee * (1 + MODEL.gst_pct))


def _delivery(turnover: Floats, *, is_buy: bool) -> Floats:
    unit = compute_leg_costs(turnover=1.0, is_buy=is_buy, is_delivery=True, model=MODEL)
    return np.asarray(turnover * unit.total)


def _quantity(price: Floats, risk: Floats, money: Money) -> Floats:
    return np.asarray(np.floor(np.minimum(money.max_loss / risk, money.position / price)))


def shares(grid: Grid, e: Entries, x: Exits, money: Money) -> Results:
    """A stock's same-day trades, in shares."""
    size = _quantity(e.price, e.risk, money)
    fits = size >= 1
    size, price, out, side = size[fits], e.price[fits], x.price[fits], e.side[fits]
    gross = (out - price) * side * size
    paid, got = price * size, out * size
    bought, sold = np.where(side > 0, paid, got), np.where(side > 0, got, paid)
    costs = _intraday(bought, is_buy=True) + _intraday(sold, is_buy=False) + paid * GAP_SHARE
    return Results(
        grid.days[e.row[fits]], gross - costs, e.risk[fits] * size, gross,
        left_out=int((~fits).sum()),
    )  # fmt: skip


def index_option(
    grid: Grid, e: Entries, x: Exits, vix: Mapping[int, float], money: Money
) -> Results:
    """An index's same-day trades, each as one lot of a bought option: the strike nearest the price,
    or the first further out that fits the limits. A day without a VIX before it is left out."""
    lot = (money.lots or {}).get(grid.symbol, 0)
    step = dv.INDEX_STEPS[grid.symbol]
    rows: list[tuple[int, float, float, float]] = []
    left_out = 0
    for n in range(len(e)):
        level = vix.get(int(grid.days[e.row[n]]))
        if level is None or lot < 1:
            left_out += 1
            continue
        vol = level / 100 * IV_OVER_VIX
        up = e.side[n] > 0
        start = (DAYS_LEFT[grid.symbol] - e.at[n] / 1440) / 365
        end = (DAYS_LEFT[grid.symbol] - x.at[n] / 1440) / 365
        for out in range(OUT_REACH + 1):
            strike = dv.atm_strike(float(e.price[n]), step) + (1 if up else -1) * out * step
            leg = dv.Leg("CE" if up else "PE", strike, "buy")
            paid, got, worst = (
                dv.leg_price(leg, float(spot), years, vol, RATE)
                for spot, years in ((e.price[n], start), (x.price[n], end), (e.stop[n], end))
            )
            loss = (paid - worst) * lot
            costs = sum(
                compute_option_leg_costs(turnover=p * lot, is_buy=buying, model=MODEL).total
                + p * lot * money.option_gap_pct / 100
                for p, buying in ((paid, True), (got, False))
            )
            dear = paid * lot > min(money.option_cost, money.position)
            if dear or loss + costs > money.max_loss or loss <= 0:
                continue
            gross = (got - paid) * lot
            rows.append((int(grid.days[e.row[n]]), gross - costs, loss, gross))
            break
        else:
            left_out += 1
    day, net, risk, gross_ = zip(*rows, strict=True) if rows else ((), (), (), ())
    return Results(
        np.array(day, dtype=np.int64), np.array(net, dtype=np.float64),
        np.array(risk, dtype=np.float64), np.array(gross_, dtype=np.float64), left_out=left_out,
    )  # fmt: skip


def delivery(days: Ints, h: Held, market: Floats, held_days: int, money: Money) -> Results:
    """Shares kept for days. `market`: what the whole list returned over each trade's own days."""
    risk = h.price - h.stop
    size = _quantity(h.price, risk, money)
    fits = size >= 1
    size, paid, got = size[fits], h.price[fits] * size[fits], h.exit[fits] * size[fits]
    gross = got - paid
    costs = _delivery(paid, is_buy=True) + _delivery(got, is_buy=False)
    costs = costs + DEMAT_CHARGE + paid * GAP_SHARE
    return Results(
        days[h.bought[fits]], gross - costs, risk[fits] * size, gross, held=market[fits] * paid,
        block=h.bought[fits] // max(1, held_days), left_out=int((~fits).sum()),
    )  # fmt: skip


def together(parts: Sequence[Results]) -> Results:
    """One rule's trades over all its names."""
    if not parts:
        none = np.array([], dtype=np.float64)
        return Results(np.array([], dtype=np.int64), none, none, none)

    def joined(name: str) -> Floats | None:
        found = [getattr(p, name) for p in parts]
        return None if any(f is None for f in found) else np.concatenate(found)

    day, net, risk, gross = (joined(n) for n in ("day", "net", "risk", "gross"))
    assert day is not None and net is not None and risk is not None and gross is not None
    block = joined("block")
    return Results(
        day.astype(np.int64), net, risk, gross, held=joined("held"),
        block=None if block is None else block.astype(np.int64),
        left_out=sum(p.left_out for p in parts),
    )  # fmt: skip
