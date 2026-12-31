"""Whether a rule's result is more than luck.

The five years are cut into twelve-month parts. The last is **hidden**: the first four are judged
alone, and only a rule that passes there has its hidden year looked at, once. A rule passes when,
after costs,

- it made money in at least three of the four shown years, and over them all;
- its average is at least three standard errors above zero, counting trades of the same day as one
  (they rise and fall together), or of the same days for a rule that holds for days;
- it made money in the hidden year too, so in at least four of five;
- a rule that buys and holds for days also made more than the whole list did over the same days.
  Today's list has only the stocks that did well enough to stay on it, which flatters any rule that
  only buys.

Many rules are tried, so some look good by luck: with three standard errors about one in 700 does
over the shown years, and that one still has the hidden year to pass.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from src.engine.rules.grid import Bools, Floats, Ints
from src.engine.rules.money import Results

YEARS = 5
YEAR_DAYS = 365
GOOD_YEARS = 3  # of the four shown
LEAST_T = 3.0
LEAST_TRADES = 100


@dataclass(frozen=True)
class Verdict:
    passed: bool
    why: str
    shown: dict[str, Any]
    years: list[dict[str, Any]]  # the shown ones, oldest first, and the hidden one once opened
    hidden: dict[str, Any] | None  # None: not looked at


def clustered_t(values: Floats, groups: Ints) -> float | None:
    """How many standard errors the mean is above zero, with the trades of a group as one."""
    _, which = np.unique(groups, return_inverse=True)
    n_groups = int(which.max()) + 1 if len(which) else 0
    if n_groups < 2:
        return None
    off = np.bincount(which, weights=values - values.mean(), minlength=n_groups)
    error = math.sqrt(float((off**2).sum())) / len(values)
    return float(values.mean()) / error if error > 0 else None


def score(r: Results, mine: Bools) -> dict[str, Any]:
    n = int(mine.sum())
    if not n:
        return {"trades": 0, "won": 0, "net": 0.0, "avg_r": None, "gross_r": None, "t": None}
    net, risk = r.net[mine], r.risk[mine]
    each = net / risk
    groups = (r.day if r.block is None else r.block)[mine]
    out: dict[str, Any] = {
        "trades": n, "won": int((net > 0).sum()), "net": round(float(net.sum()), 2),
        "avg_r": round(float(each.mean()), 4),
        "gross_r": round(float((r.gross[mine] / risk).mean()), 4),
        "t": None if (t := clustered_t(each, groups)) is None else round(t, 2),
    }  # fmt: skip
    if r.held is not None:
        out["over_holding"] = round(float((net - r.held[mine]).sum()), 2)
    return out


def _fails(shown: dict[str, Any], good: int) -> str | None:
    if shown["trades"] < LEAST_TRADES:
        return f"only {shown['trades']} trades in four years, too few to tell"
    if shown["net"] <= 0 or shown["avg_r"] <= 0:
        return "it loses money after costs"
    if good < GOOD_YEARS:
        return f"it made money in only {good} of 4 years"
    if shown["t"] is None or shown["t"] < LEAST_T:
        return "its result is not strong enough to rule out luck"
    if shown.get("over_holding", 1.0) <= 0:
        return "simply holding the same stocks made more"
    return None


def judge(r: Results, last_day: int) -> Verdict:
    """`last_day`: the last day of the prices, days since 1970."""
    ends = [last_day - YEAR_DAYS * k for k in range(YEARS, -1, -1)]
    parts = [(r.day > a) & (r.day <= b) for a, b in zip(ends, ends[1:], strict=False)]
    *open_, closed = parts
    years = [{"to": int(b), **score(r, mine)} for b, mine in zip(ends[1:], open_, strict=False)]
    good = sum(1 for y in years if y["net"] > 0)
    shown = score(r, np.logical_or.reduce(open_))
    if (why := _fails(shown, good)) is not None:
        return Verdict(False, why, shown, years, None)
    hidden = score(r, closed)
    if hidden["net"] <= 0:
        return Verdict(False, "it lost money in the hidden year", shown, years, hidden)
    if hidden.get("over_holding", 1.0) <= 0:
        why = "simply holding the same stocks made more in the hidden year"
        return Verdict(False, why, shown, years, hidden)
    return Verdict(
        True, f"it made money after costs in {good + 1} of 5 years, the hidden one among them",
        shown, years, hidden,
    )  # fmt: skip
