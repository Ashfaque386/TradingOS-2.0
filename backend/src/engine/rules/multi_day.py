"""The multi-day rules: shares only, bought at the next day's open, held 1 to 10 days.

A rule reads the daily prices up to and with a day's close and buys at the next open. A trade ends
at its stop (at the open when the day opened below it), at the rule's own signal at a day's close,
or at the close of its last day. One a stock at a time.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from src.engine.rules.grid import Bools, Floats, Ints, Panel, before, rolling_mean


@dataclass(frozen=True)
class Held:
    """The finished trades."""

    stock: Ints  # the panel's column
    bought: Ints  # the row it was bought at the open of
    sold: Ints  # the row it ended in
    price: Floats
    stop: Floats
    exit: Floats
    stopped: Bools

    def __len__(self) -> int:
        return len(self.stock)


def _highest(values: Floats, n: int) -> Floats:
    """The highest of the `n` rows before each one."""
    out = np.full_like(values, np.nan)
    for i in range(n, len(values)):
        with np.errstate(invalid="ignore"):
            window = values[i - n : i]
            whole = ~np.isnan(window).any(axis=0)
            out[i] = np.where(whole, np.max(window, axis=0), np.nan)
    return out


def hold(
    p: Panel, wanted: Bools, days: int, stop_atr: float, out_when: Bools | None = None
) -> Held:
    """Buys each `wanted` (day, stock) at the next open. `out_when`: sold at the close of a day it
    is true on. A trade still open when the prices end is left out."""
    found: list[tuple[int, int, int, float, float, float, bool]] = []
    last = len(p.days) - 1
    for j in range(len(p.symbols)):
        free = 0  # the first row this stock may be bought in again
        for i in np.flatnonzero(wanted[:, j]):
            buy = int(i) + 1
            if buy < free or buy > last:
                continue
            price, atr = p.open[buy, j], p.atr[i, j]
            if not (np.isfinite(price) and np.isfinite(atr)) or atr <= 0:
                continue
            stop = price - stop_atr * atr
            if stop <= 0:
                continue
            for day in range(buy, min(buy + days, last + 1)):
                low, close = p.low[day, j], p.close[day, j]
                if low <= stop:
                    opened = p.open[day, j] if day > buy else stop
                    found.append((j, buy, day, price, stop, min(opened, stop), True))
                    break
                signal = out_when is not None and bool(out_when[day, j])
                if np.isfinite(close) and (signal or day == buy + days - 1):
                    found.append((j, buy, day, price, stop, close, False))
                    break
            else:
                free = buy + days  # no price on its last day, or the prices ended: not a result
                continue
            free = found[-1][2] + 1
    stock, bought, sold, price_, stop_, exit_, stopped = (
        [row[n] for row in found] for n in range(7)
    )
    return Held(
        np.array(stock, dtype=np.int64), np.array(bought, dtype=np.int64),
        np.array(sold, dtype=np.int64), np.array(price_, dtype=np.float64),
        np.array(stop_, dtype=np.float64), np.array(exit_, dtype=np.float64),
        np.array(stopped, dtype=np.bool_),
    )  # fmt: skip


def new_high(p: Panel, lookback: int = 20, days: int = 10, stop_atr: float = 2.0) -> Held:
    """A close above the highest price of the last `lookback` days, the first such close."""
    with np.errstate(invalid="ignore"):
        above = p.close > _highest(p.high, lookback)
    again = np.zeros_like(above)
    again[1:] = above[:-1]
    return hold(p, above & ~again, days, stop_atr)


def dip(p: Panel, trend: int = 100, falls: int = 3, days: int = 5, stop_atr: float = 2.0) -> Held:
    """A stock above its `trend`-day average that closed lower `falls` days in a row, sold at the
    first close above the day before's high."""
    with np.errstate(invalid="ignore"):
        lower = p.close < before(p.close)
        rising = p.close > rolling_mean(p.close, trend)
        bounced = p.close > before(p.high)
    run = lower.copy()
    for k in range(1, falls):
        run[k:] &= lower[:-k]
        run[:k] = False
    return hold(p, run & rising, days, stop_atr, bounced)


def strongest(
    p: Panel, lookback: int = 60, top: int = 5, days: int = 10, stop_atr: float = 3.0
) -> Held:
    """Every `days` sessions, the `top` stocks that rose most over the last `lookback`."""
    wanted = np.zeros_like(p.close, dtype=np.bool_)
    for i in range(lookback, len(p.days) - 1, days):
        with np.errstate(invalid="ignore", divide="ignore"):
            rose = p.close[i] / p.close[i - lookback] - 1
        known = np.flatnonzero(np.isfinite(rose) & (rose > 0))
        best = known[np.argsort(-rose[known], kind="stable")][:top]
        wanted[i, best] = True
    return hold(p, wanted, days, stop_atr)


def simply_held(p: Panel, trades: Held) -> Floats:
    """What the whole list, equally, returned over each trade's own days (bought at the open, valued
    at the close): a buy-only rule on today's list must beat this, because the list has only the
    stocks that did well enough to stay on it."""
    out = np.zeros(len(trades))
    known: dict[tuple[int, int], float] = {}
    for n, (i, k) in enumerate(zip(trades.bought, trades.sold, strict=True)):
        pair = (int(i), int(k))
        if pair not in known:
            with np.errstate(invalid="ignore"):
                each = p.close[pair[1]] / p.open[pair[0]] - 1
            each = each[np.isfinite(each)]
            known[pair] = float(each.mean()) if len(each) else 0.0
        out[n] = known[pair]
    return out
