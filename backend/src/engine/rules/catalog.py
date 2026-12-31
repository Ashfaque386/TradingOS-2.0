"""The rules that may be tested, the settings each has with the range they may take, and the list
tested first. The optimization agent may pick others from here; it cannot add a rule."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from src.engine.rules import multi_day, same_day

STOCKS, INDICES, SHARES = "stocks", "indices", "shares"
UNIVERSE_WORDS = {
    STOCKS: "the F&O stocks, bought or sold and closed the same day",
    INDICES: "NIFTY and BANKNIFTY, as one bought option",
    SHARES: "the F&O stocks, bought and kept for days",
}


@dataclass(frozen=True)
class Setting:
    """A number from `low` to `high` in `step`s, or one of `choices`. A number that `may_be_off`
    can also be None."""

    words: str
    low: float = 0.0
    high: float = 0.0
    step: float = 1.0
    choices: tuple[str, ...] = ()
    may_be_off: bool = False

    def read(self, value: Any) -> Any:
        """The value as the rule takes it. Raises ValueError for one that is not allowed."""
        if self.choices:
            if value not in self.choices:
                raise ValueError(f"must be one of {', '.join(self.choices)}")
            return value
        if value is None and self.may_be_off:
            return None
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError("is not a number")
        if not self.low <= value <= self.high:
            raise ValueError(f"must be from {self.low:g} to {self.high:g}")
        whole = round(value / self.step) * self.step
        return round(whole) if float(self.step).is_integer() else round(whole, 4)


@dataclass(frozen=True)
class Rule:
    key: str
    name: str
    does: str
    universes: tuple[str, ...]
    settings: Mapping[str, Setting]
    find: Callable[..., Any]


_TARGET = Setting("target, times the stop's distance; none: held to 3:10 PM", 1, 5, 0.5,
                  may_be_off=True)  # fmt: skip
_STOP = Setting("stop's distance, as a share of the usual day's range", 0.15, 1.0, 0.05)
_DAYS = Setting("days it is held at most", 1, 10)
_ATR = Setting("stop's distance, in average daily ranges", 1, 4, 0.5)
_BOTH = (STOCKS, INDICES)

RULES = {
    r.key: r
    for r in (
        Rule(
            "opening_range", "Opening-range break",
            "the first close outside the range of the first minutes, traded that way", _BOTH,
            {
                "minutes": Setting("minutes the range is taken over", 15, 60, 15),
                "stop": Setting("where the stop goes", choices=("middle", "far")),
                "target_r": _TARGET,
                "until": Setting("latest entry, in minutes after 9:15", 60, 330, 5),
            },
            same_day.opening_range,
        ),
        Rule(
            "yesterday_break", "Break of yesterday's high or low",
            "the first close beyond yesterday's high or low, traded that way", _BOTH,
            {
                "stop_share": _STOP, "target_r": _TARGET,
                "until": Setting("latest entry, in minutes after 9:15", 30, 330, 5),
            },
            same_day.yesterday_break,
        ),
        Rule(
            "gap", "Opening gap",
            "a day that opens away from yesterday's close, traded with the gap or against it",
            _BOTH,
            {
                "way": Setting("with the gap or against it", choices=("follow", "fade")),
                "least": Setting("smallest gap, %", 0.3, 4, 0.1),
                "wait": Setting("minutes waited after the open", 5, 60, 5),
                "stop_share": _STOP, "target_r": _TARGET,
            },
            same_day.gap,
        ),
        Rule(
            "average_return", "Return to the day's average price",
            "a price far from the day's average, traded back towards it", _BOTH,
            {
                "stretch": Setting("how far, as a share of the usual day's range", 0.3, 1.5, 0.05),
                "stop_share": _STOP,
                "since": Setting("earliest entry, in minutes after 9:15", 30, 180, 5),
                "until": Setting("latest entry, in minutes after 9:15", 185, 330, 5),
            },
            same_day.average_return,
        ),
        Rule(
            "late_momentum", "Late-day momentum",
            "the way the day has gone by the afternoon, held to 3:10 PM", _BOTH,
            {
                "at": Setting("entry, in minutes after 9:15", 225, 330, 5),
                "least": Setting("smallest move, as a share of the usual range", 0.2, 1.5, 0.05),
                "stop_share": _STOP,
            },
            same_day.late_momentum,
        ),
        Rule(
            "new_high", "New high",
            "a close above the highest price of the last weeks", (SHARES,),
            {
                "lookback": Setting("days the high is taken over", 10, 120, 5),
                "days": _DAYS, "stop_atr": _ATR,
            },
            multi_day.new_high,
        ),
        Rule(
            "dip", "Dip in a rising trend",
            "a stock in a rising trend that fell some days in a row, sold on the bounce", (SHARES,),
            {
                "trend": Setting("days the trend is taken over", 50, 200, 10),
                "falls": Setting("days in a row it fell", 2, 5),
                "days": _DAYS, "stop_atr": _ATR,
            },
            multi_day.dip,
        ),
        Rule(
            "strongest", "Strongest stocks",
            "the stocks that rose most, changed every few days", (SHARES,),
            {
                "lookback": Setting("days the rise is taken over", 20, 200, 10),
                "top": Setting("how many are bought", 3, 20),
                "days": _DAYS, "stop_atr": _ATR,
            },
            multi_day.strongest,
        ),
    )
}  # fmt: skip


@dataclass(frozen=True)
class Test:
    """One rule with one set of settings, on one set of names. `key` is the same for the same
    test, whoever asked for it."""

    __test__ = False  # not a pytest class

    rule: str
    universe: str
    params: tuple[tuple[str, Any], ...]

    @property
    def key(self) -> str:
        return f"{self.rule}|{self.universe}|{json.dumps(dict(self.params), sort_keys=True)}"

    @property
    def words(self) -> str:
        rule = RULES[self.rule]
        said = ", ".join(f"{k} {_plain(v)}" for k, v in self.params)
        return f"{rule.name} ({said}) on {self.universe}"


def _plain(value: Any) -> str:
    return "none" if value is None else value if isinstance(value, str) else f"{value:g}"


def make(rule: str, universe: str, params: Mapping[str, Any]) -> Test:
    """A test, every setting read and inside its range. Raises ValueError saying what is not."""
    known = RULES.get(rule)
    if known is None:
        raise ValueError(f"there is no rule {rule!r}")
    if universe not in known.universes:
        raise ValueError(f"{rule} is not tested on {universe!r}")
    if extra := set(params) - set(known.settings):
        raise ValueError(f"{rule} has no setting {sorted(extra)[0]!r}")
    read = []
    for name, setting in known.settings.items():
        if name not in params:
            raise ValueError(f"{name} is missing")
        try:
            read.append((name, setting.read(params[name])))
        except ValueError as exc:
            raise ValueError(f"{name} {exc}") from None
    return Test(rule, universe, tuple(read))


_SAME_DAY: tuple[tuple[str, dict[str, Any]], ...] = (
    ("opening_range", {"minutes": 15, "stop": "middle", "target_r": 2.0, "until": 330}),
    ("opening_range", {"minutes": 15, "stop": "far", "target_r": None, "until": 330}),
    ("yesterday_break", {"stop_share": 0.35, "target_r": 2.0, "until": 330}),
    ("yesterday_break", {"stop_share": 0.5, "target_r": None, "until": 180}),
    ("gap", {"way": "follow", "least": 1.0, "wait": 15, "stop_share": 0.35, "target_r": 2.0}),
    ("gap", {"way": "fade", "least": 1.0, "wait": 15, "stop_share": 0.35, "target_r": 2.0}),
    ("average_return", {"stretch": 0.6, "stop_share": 0.35, "since": 45, "until": 285}),
    ("late_momentum", {"at": 285, "least": 0.5, "stop_share": 0.35}),
)
_MULTI_DAY: tuple[tuple[str, dict[str, Any]], ...] = (
    ("new_high", {"lookback": 20, "days": 10, "stop_atr": 2.0}),
    ("new_high", {"lookback": 55, "days": 10, "stop_atr": 2.0}),
    ("dip", {"trend": 100, "falls": 3, "days": 5, "stop_atr": 2.0}),
    ("strongest", {"lookback": 60, "top": 5, "days": 10, "stop_atr": 3.0}),
)
STANDARD: tuple[Test, ...] = (
    *(make(rule, universe, params) for universe in _BOTH for rule, params in _SAME_DAY),
    *(make(rule, SHARES, params) for rule, params in _MULTI_DAY),
)
