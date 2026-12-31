"""The same-day rules: at most one trade a stock a day, entered and ended in one session.

Every rule looks only at minutes that were over when it decided, and at the days before
(`tests/test_rules_engine.py` changes everything after each decision and checks that it stands).
Prices are looked at each five minutes, as the desk does.
"""

from __future__ import annotations

from typing import Literal

import numpy as np

from src.engine.rules.grid import Bools, Floats, Grid, before
from src.engine.rules.walk import Entries, entries

EVERY = 5
LAST_ENTRY = 330  # 2:45 PM: later there is no time left for a trade


def _first(hits: Bools, ends: np.ndarray) -> tuple[np.ndarray, np.ndarray]:  # type: ignore[type-arg]
    """(the days with a hit, the minute after its first)."""
    rows = np.flatnonzero(hits.any(axis=1))
    return rows, ends[hits[rows].argmax(axis=1)]


def _closes(grid: Grid, since: int, until: int) -> tuple[np.ndarray, Floats]:  # type: ignore[type-arg]
    """The five-minute closes from `since` to `until` minutes into the day: (when each is over,
    each day's closes)."""
    ends = np.arange(since, until + 1, EVERY)
    return ends, grid.close[:, ends - 1]


def _room(grid: Grid, share: float) -> Floats:
    """A stop's distance as a share of the usual day's range, in rupees, from the last close."""
    return grid.usual_range * before(grid.day_close) * share


def opening_range(
    grid: Grid,
    minutes: int = 15,
    stop: Literal["middle", "far"] = "middle",
    target_r: float | None = 2.0,
    until: int = LAST_ENTRY,
) -> Entries:
    """The first five-minute close outside the range of the day's first `minutes`."""
    top, bottom = grid.high[:, :minutes].max(axis=1), grid.low[:, :minutes].min(axis=1)
    ends, closes = _closes(grid, minutes + EVERY, until)
    out = (closes > top[:, None]) | (closes < bottom[:, None])
    rows, at = _first(out & grid.whole[:, None], ends)
    price = grid.close[rows, at - 1]
    side = np.where(price > top[rows], 1, -1)
    far = np.where(side > 0, bottom[rows], top[rows])
    level = far if stop == "far" else (top[rows] + bottom[rows]) / 2
    return entries(rows, at, side, price, np.abs(price - level), target_r)


def yesterday_break(
    grid: Grid,
    stop_share: float = 0.35,
    target_r: float | None = 2.0,
    until: int = LAST_ENTRY,
) -> Entries:
    """The first five-minute close above yesterday's high or below its low, on a day that opened
    between the two."""
    top, bottom = before(grid.day_high), before(grid.day_low)
    with np.errstate(invalid="ignore"):
        inside = (grid.day_open <= top) & (grid.day_open >= bottom) & grid.whole
        ends, closes = _closes(grid, EVERY, until)
        out = (closes > top[:, None]) | (closes < bottom[:, None])
    rows, at = _first(out & inside[:, None], ends)
    price = grid.close[rows, at - 1]
    side = np.where(price > top[rows], 1, -1)
    return entries(rows, at, side, price, _room(grid, stop_share)[rows], target_r)


def gap(
    grid: Grid,
    way: Literal["follow", "fade"] = "follow",
    least: float = 1.0,
    wait: int = 15,
    stop_share: float = 0.35,
    target_r: float | None = 2.0,
) -> Entries:
    """A day that opened `least` % or more away from yesterday's close: after `wait` minutes, with
    the gap or against it."""
    size = (grid.day_open / before(grid.day_close) - 1) * 100
    with np.errstate(invalid="ignore"):
        rows = np.flatnonzero((np.abs(size) >= least) & grid.whole)
    side = np.where(size[rows] > 0, 1, -1) * (1 if way == "follow" else -1)
    at = np.full(len(rows), wait)
    price = grid.close[rows, wait - 1]
    return entries(rows, at, side, price, _room(grid, stop_share)[rows], target_r)


def average_return(
    grid: Grid,
    stretch: float = 0.6,
    stop_share: float = 0.35,
    since: int = 45,
    until: int = 285,
) -> Entries:
    """The first five-minute close `stretch` of a usual day's range away from the day's average
    price: back towards it, with the target at the average as it stood then."""
    ends, closes = _closes(grid, since, until)
    average = grid.average_price[:, ends - 1]
    away = closes - average
    with np.errstate(invalid="ignore"):
        far = np.abs(away) >= _room(grid, stretch)[:, None]
    rows, at = _first(far & grid.whole[:, None], ends)
    price, middle = grid.close[rows, at - 1], grid.average_price[rows, at - 1]
    side = np.where(price > middle, -1, 1)
    found = entries(rows, at, side, price, _room(grid, stop_share)[rows], None)
    goal = grid.average_price[found.row, found.at - 1]
    return Entries(found.row, found.at, found.side, found.price, found.stop, goal)


def late_momentum(
    grid: Grid, at: int = 285, least: float = 0.5, stop_share: float = 0.35
) -> Entries:
    """At `at` minutes into the day (285 is 2 PM): the way the price has gone since yesterday's
    close, when that is `least` of a usual day's range or more, held to 3:10 PM."""
    price = grid.close[:, at - 1]
    moved = price - before(grid.day_close)
    with np.errstate(invalid="ignore"):
        rows = np.flatnonzero((np.abs(moved) >= _room(grid, least)) & grid.whole)
    side = np.where(moved[rows] > 0, 1, -1)
    when = np.full(len(rows), at)
    return entries(rows, when, side, price[rows], _room(grid, stop_share)[rows], None)
