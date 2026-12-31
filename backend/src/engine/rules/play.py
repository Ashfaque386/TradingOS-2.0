"""Plays a list of tests over the kept years of prices, one symbol at a time."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd

from src.engine.rules import grid as g
from src.engine.rules import money as m
from src.engine.rules.catalog import INDICES, RULES, SHARES, STOCKS, Test
from src.engine.rules.judge import Verdict, judge
from src.engine.rules.multi_day import simply_held
from src.engine.rules.walk import walk

Read = Callable[[str], pd.DataFrame]
INDEX_NAMES = ("NIFTY", "BANKNIFTY")


@dataclass(frozen=True)
class Played:
    test: Test
    verdict: Verdict
    left_out: int  # setups too big for the limits
    names: int
    first_day: int  # days since 1970
    last_day: int


class Stopped(Exception):
    """The time for this is over; the message says why. Nothing is kept: it starts again."""


def _vix_before(frame: pd.DataFrame) -> dict[int, float]:
    """For each day, the India VIX as the day before closed. The last known day also stands for the
    ones after it that have none."""
    if not len(frame):
        return {}
    grid = g.build("VIX", frame)
    known = dict(zip(grid.days[1:].tolist(), grid.day_close[:-1].tolist(), strict=True))
    return known


def play(
    tests: Sequence[Test],
    stocks: Sequence[str],
    read: Read,
    vix_name: str,
    money: m.Money,
    *,
    stop: Callable[[], str | None] = lambda: None,
    progress: Callable[[int, int], None] = lambda done, of: None,
) -> list[Played]:
    """Every test's verdict. Raises `Stopped` when `stop` says so between two names."""
    by_universe: Mapping[str, list[Test]] = {
        u: [t for t in tests if t.universe == u] for u in (STOCKS, INDICES, SHARES)
    }
    parts: dict[str, list[m.Results]] = {t.key: [] for t in tests}
    names: dict[str, int] = dict.fromkeys((STOCKS, INDICES, SHARES), 0)
    daily: dict[str, tuple[g.Ints, g.Floats, g.Floats, g.Floats, g.Floats]] = {}
    first, last = 10**9, 0
    vix = _vix_before(read(vix_name)) if by_universe[INDICES] else {}
    todo = [(s, INDICES) for s in INDEX_NAMES if by_universe[INDICES]]
    if by_universe[STOCKS] or by_universe[SHARES]:
        todo += [(s, STOCKS) for s in stocks]
    for n, (symbol, universe) in enumerate(todo):
        if (why := stop()) is not None:
            raise Stopped(why)
        progress(n, len(todo))
        frame = read(symbol)
        if not len(frame):
            continue
        grid = g.build(symbol, frame)
        first, last = min(first, int(grid.days[0])), max(last, int(grid.days[-1]))
        names[universe] += 1
        if universe == STOCKS:
            daily[symbol] = g.daily_of(grid)
        with np.errstate(invalid="ignore", divide="ignore"):
            for test in by_universe[universe]:
                found = RULES[test.rule].find(grid, **dict(test.params))
                ends = walk(grid, found)
                parts[test.key].append(
                    m.shares(grid, found, ends, money)
                    if universe == STOCKS
                    else m.index_option(grid, found, ends, vix, money)
                )
    if by_universe[SHARES] and daily:
        panel = g.panel(daily)
        names[SHARES] = len(daily)
        for test in by_universe[SHARES]:
            if (why := stop()) is not None:
                raise Stopped(why)
            params = dict(test.params)
            held = RULES[test.rule].find(panel, **params)
            market = simply_held(panel, held)
            parts[test.key].append(m.delivery(panel.days, held, market, params["days"], money))
    out = []
    for test in tests:
        whole = m.together(parts[test.key])
        out.append(
            Played(test, judge(whole, last), whole.left_out, names[test.universe], first, last)
        )
    return out
