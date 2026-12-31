"""One symbol's one-minute prices laid out by day (a row) and minute of the session (a column)."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property

import numpy as np
import pandas as pd
from numpy.typing import NDArray

Floats = NDArray[np.float64]
Ints = NDArray[np.int64]
Bools = NDArray[np.bool_]

MINUTES = 375  # 09:15 to 15:30
LEAST_MINUTES = 360  # a session with fewer is a short one, or has holes: no same-day rule plays it
OPENING = 15  # and these first minutes must all be there
RANGE_DAYS = 14


@dataclass(frozen=True)
class Grid:
    """Prices in rupees. A minute without a trade repeats the close before it; minutes before the
    day's first trade are not a number."""

    symbol: str
    days: Ints  # days since 1970, oldest first
    open: Floats
    high: Floats
    low: Floats
    close: Floats
    volume: Floats
    whole: Bools  # the days a same-day rule may play

    @cached_property
    def day_open(self) -> Floats:
        first = np.argmax(~np.isnan(self.open), axis=1)
        return np.asarray(self.open[np.arange(len(self.days)), first])

    @cached_property
    def day_high(self) -> Floats:
        return np.asarray(np.nanmax(self.high, axis=1))

    @cached_property
    def day_low(self) -> Floats:
        return np.asarray(np.nanmin(self.low, axis=1))

    @cached_property
    def day_close(self) -> Floats:
        return np.asarray(self.close[:, -1])

    @cached_property
    def usual_range(self) -> Floats:
        """The average day's high to low over the `RANGE_DAYS` before each day, as a share of its
        close. Never the day itself: at the open nobody knows it."""
        shares = (self.day_high - self.day_low) / self.day_close
        return before(rolling_mean(shares, RANGE_DAYS))

    @cached_property
    def average_price(self) -> Floats:
        """The day's average price up to and with each minute: by volume, or by the minutes for an
        index, which has none."""
        typical = np.nan_to_num((self.high + self.low + self.close) / 3)
        weights = np.where(np.isnan(self.close), 0.0, self.volume)
        no_volume = weights.sum(axis=1) <= 0
        weights[no_volume] = np.where(np.isnan(self.close[no_volume]), 0.0, 1.0)
        total = np.cumsum(weights, axis=1)
        with np.errstate(invalid="ignore", divide="ignore"):
            return np.asarray(np.cumsum(typical * weights, axis=1) / total)


def before(values: Floats) -> Floats:
    """Each day's value as it stood the day before."""
    out = np.full_like(values, np.nan)
    out[1:] = values[:-1]
    return out


def rolling_mean(values: Floats, n: int) -> Floats:
    """The mean of the last `n` rows, column by column; not a number until there are `n`."""
    out = np.full_like(values, np.nan)
    if len(values) >= n:
        total = np.cumsum(np.nan_to_num(values), axis=0)
        known = np.cumsum(~np.isnan(values), axis=0)
        first = np.zeros_like(total[:1])
        sums = total[n - 1 :] - np.concatenate([first, total[:-n]])
        counts = known[n - 1 :] - np.concatenate([np.zeros_like(known[:1]), known[:-n]])
        out[n - 1 :] = np.where(counts == n, sums / n, np.nan)
    return out


def build(symbol: str, frame: pd.DataFrame) -> Grid:
    """From what src.data.minute_history keeps (`day`, `minute`, prices in paise)."""
    days, rows = np.unique(np.asarray(frame["day"], dtype=np.int64), return_inverse=True)
    minutes = np.asarray(frame["minute"], dtype=np.int64)
    shape = (len(days), MINUTES)

    def laid(column: str, empty: float) -> Floats:
        out = np.full(shape, empty)
        out[rows, minutes] = np.asarray(frame[column], dtype=np.float64)
        return out

    close = laid("close", np.nan) / 100
    traded = ~np.isnan(close)
    # the column of the last minute that traded, for each minute: what a quiet one repeats
    last = np.maximum.accumulate(np.where(traded, np.arange(MINUTES), -1), axis=1)
    held = np.where(last >= 0, np.take_along_axis(close, np.maximum(last, 0), axis=1), np.nan)

    def filled(column: str) -> Floats:
        return np.asarray(np.where(traded, laid(column, np.nan) / 100, held))

    whole = traded[:, :OPENING].all(axis=1) & (traded.sum(axis=1) >= LEAST_MINUTES)
    return Grid(
        symbol, days, filled("open"), filled("high"), filled("low"), held, laid("volume", 0.0),
        np.asarray(whole),
    )  # fmt: skip


@dataclass(frozen=True)
class Panel:
    """The daily prices of many stocks side by side: a row a day, a column a stock."""

    days: Ints
    symbols: tuple[str, ...]
    open: Floats
    high: Floats
    low: Floats
    close: Floats

    @cached_property
    def atr(self) -> Floats:
        """The average true range of the last `RANGE_DAYS` days, with the day itself: known at
        its close."""
        gone = before(self.close)
        with np.errstate(invalid="ignore"):
            wide = np.fmax(self.high, gone) - np.fmin(self.low, gone)
        return rolling_mean(wide, RANGE_DAYS)


def panel(daily: dict[str, tuple[Ints, Floats, Floats, Floats, Floats]]) -> Panel:
    """From each stock's (days, opens, highs, lows, closes)."""
    symbols = tuple(sorted(daily))
    days = (
        np.unique(np.concatenate([daily[s][0] for s in symbols])) if symbols else np.array([], int)
    )
    out = [np.full((len(days), len(symbols)), np.nan) for _ in range(4)]
    for j, s in enumerate(symbols):
        rows = np.searchsorted(days, daily[s][0])
        for k in range(4):
            out[k][rows, j] = daily[s][k + 1]
    return Panel(np.asarray(days, dtype=np.int64), symbols, *out)


def daily_of(grid: Grid) -> tuple[Ints, Floats, Floats, Floats, Floats]:
    return grid.days, grid.day_open, grid.day_high, grid.day_low, grid.day_close
