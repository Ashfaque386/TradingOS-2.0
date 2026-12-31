"""The entries a rule finds, and how each one ends.

An entry is made at the close of the minute that decided it, as the desk's own paper trades are,
and is watched from the next minute on: the stop first when one minute touches both, at the
minute's open when it opened past either, and out at 3:10 PM (`src.orchestrator.trading.bar_exit`
is the same rule for one trade; a test holds the two together).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from src.engine.rules.grid import MINUTES, Floats, Grid, Ints

FLAT = 354  # the minute that ends at 15:10, the last one a same-day trade is held through
STOP, TARGET, TIME = 0, 1, 2
REASONS = ("stop", "target", "flat_by")


@dataclass(frozen=True)
class Entries:
    row: Ints  # the day, as the grid's row
    at: Ints  # the first minute it is watched in
    side: Ints  # +1 bought, -1 sold
    price: Floats
    stop: Floats
    target: Floats  # infinite for none

    def __len__(self) -> int:
        return len(self.row)

    @property
    def risk(self) -> Floats:
        return np.asarray(np.abs(self.price - self.stop))


@dataclass(frozen=True)
class Exits:
    price: Floats
    at: Ints  # the minute it ended in
    reason: Ints


def entries(
    row: Ints, at: Ints, side: Ints, price: Floats, risk: Floats, target_r: float | None
) -> Entries:
    """With the stop `risk` away from the price and the target that many times as far (None: no
    target). An entry without a stop is not one."""
    good = (risk > 0) & np.isfinite(risk) & np.isfinite(price)
    row, at, side, price, risk = (x[good] for x in (row, at, side, price, risk))
    far = np.full(len(row), np.inf) if target_r is None else risk * target_r
    return Entries(row, at, side, price, price - side * risk, price + side * far)


def walk(grid: Grid, e: Entries, flat: int = FLAT) -> Exits:
    if not len(e):
        none = np.array([], dtype=np.int64)
        return Exits(np.array([], dtype=np.float64), none, none)
    long = (e.side > 0)[:, None]
    open_, high, low = grid.open[e.row], grid.high[e.row], grid.low[e.row]
    minutes = np.arange(MINUTES)[None, :]
    held = (minutes >= e.at[:, None]) & (minutes <= flat)
    stop, target = e.stop[:, None], e.target[:, None]
    stopped = np.where(long, low <= stop, high >= stop) & held
    reached = np.where(long, high >= target, low <= target) & held

    def first(hit: np.ndarray) -> Ints:  # type: ignore[type-arg]
        return np.where(hit.any(axis=1), hit.argmax(axis=1), MINUTES)

    at_stop, at_target = first(stopped), first(reached)
    by_stop = at_stop <= at_target
    at = np.minimum(np.where(by_stop, at_stop, at_target), flat)
    ended = np.minimum(at_stop, at_target) < MINUTES
    rows = np.arange(len(e))
    opened, close = open_[rows, at], grid.close[e.row, at]
    # past the level at the minute's open: that is the price a real order would have got
    stop_price = np.where(e.side > 0, np.minimum(opened, e.stop), np.maximum(opened, e.stop))
    goal_price = np.where(e.side > 0, np.maximum(opened, e.target), np.minimum(opened, e.target))
    price = np.where(~ended, close, np.where(by_stop, stop_price, goal_price))
    reason = np.where(~ended, TIME, np.where(by_stop, STOP, TARGET))
    return Exits(price, np.asarray(at, dtype=np.int64), np.asarray(reason, dtype=np.int64))
