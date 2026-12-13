"""The trading session and price ticks every day-trading step shares.

day-trader-skill hard-codes the NYSE (9:30 to 16:00 New York time, 78 five-minute bars) and
rounds every price to the cent. Here the session is a `Market` and a price rounds to the
instrument's tick: NSE equities trade in ticks the exchange sets per instrument (0.05 for most,
0.01 for some), which the broker's instrument list carries (`brokers.base` `tick_size`).

Times are exchange-local and naive: IST for NSE, New York for the NYSE. A bar is identified by
its START time; it is complete once its start plus `bar_minutes` has passed.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Literal

Side = Literal["buy", "sell"]
Rounding = Literal["nearest", "down", "up"]


@dataclass(frozen=True, slots=True)
class Bar:
    """One bar, its start in exchange-local time (naive)."""

    start: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


@dataclass(frozen=True, slots=True)
class Market:
    name: str
    opens: time
    closes: time
    bar_minutes: int = 5

    @property
    def session_bars(self) -> int:
        """Bars in a full session (NSE 75, NYSE 78 at five minutes)."""
        return self.minutes_between(self.opens, self.closes) // self.bar_minutes

    @staticmethod
    def minutes_between(a: time, b: time) -> int:
        return (b.hour * 60 + b.minute) - (a.hour * 60 + a.minute)

    def slot(self, start: datetime) -> int | None:
        """The bar's index in its session (0 = the opening bar), or None when it is off the
        grid or outside the session."""
        mins = self.minutes_between(self.opens, start.time())
        if start.second or start.microsecond or mins < 0 or mins % self.bar_minutes:
            return None
        k = mins // self.bar_minutes
        return k if k < self.session_bars else None

    def bar_start(self, day: date, slot: int) -> datetime:
        return datetime.combine(day, self.opens) + timedelta(minutes=self.bar_minutes * slot)

    def bar_end(self, day: date, slot: int) -> datetime:
        return self.bar_start(day, slot + 1)

    def slot_ending_at(self, at: time) -> int:
        """The bar that closes at `at` (10:15 on the NYSE is the 10:10 bar, slot 8)."""
        mins = self.minutes_between(self.opens, at)
        if mins <= 0 or mins % self.bar_minutes:
            raise ValueError(f"{at:%H:%M} is not a bar close on the {self.bar_minutes}-minute grid")
        return mins // self.bar_minutes - 1


NSE = Market("NSE", time(9, 15), time(15, 30))
NYSE = Market("NYSE", time(9, 30), time(16, 0))

# Proposed NSE defaults for the entry window and the flat-by time. Operator values live in
# Settings > Operating values; these are only what a fresh install starts with. 09:30: the
# 15-minute opening range is set. 14:45: no new entry in the last 45 minutes. 15:10: out before
# the brokers' own intraday square-off.
NSE_NO_ENTRIES_BEFORE = time(9, 30)
NSE_NO_ENTRIES_AFTER = time(14, 45)
NSE_FLAT_BY = time(15, 10)

_MODES = {"nearest": ROUND_HALF_UP, "down": ROUND_FLOOR, "up": ROUND_CEILING}


def dec(x: float | int | str | Decimal) -> Decimal:
    """A float as the Decimal it prints as (364.18, not 364.17999...)."""
    return x if isinstance(x, Decimal) else Decimal(repr(x) if isinstance(x, float) else str(x))


def to_tick(price: float | Decimal, tick: float, mode: Rounding = "nearest") -> float:
    """`price` on the tick grid: half up, or down / up (a stop rounds away from the entry)."""
    if tick <= 0:
        raise ValueError("the tick size must be above 0")
    t = dec(tick)
    steps = (dec(price) / t).quantize(Decimal(1), rounding=_MODES[mode])
    return float(steps * t)


def away_from_entry(price: float | Decimal, tick: float, side: Side) -> float:
    """A stop on the tick grid, rounded away from the entry: down for a buy, up for a sell."""
    return to_tick(price, tick, "down" if side == "buy" else "up")


def split_sessions(bars: Iterable[Bar], market: Market) -> dict[date, dict[int, Bar]]:
    """{day: {slot: bar}}, off-grid and out-of-session bars dropped (a later duplicate wins)."""
    days: dict[date, dict[int, Bar]] = {}
    for b in bars:
        k = market.slot(b.start)
        if k is not None:
            days.setdefault(b.start.date(), {})[k] = b
    return days


def aggregate(bars: Sequence[Bar], market: Market) -> list[Bar]:
    """Shorter bars (one-minute bars from the broker or the Screener's store) folded into the
    market's bars: open of the first, high and low of all, close of the last, volume summed.
    Only bars whose every minute is present are kept, so a gap never shows as a quiet bar."""
    step = market.bar_minutes
    groups: dict[datetime, list[Bar]] = {}
    for b in sorted(bars, key=lambda x: x.start):
        mins = market.minutes_between(market.opens, b.start.time())
        if mins < 0 or mins >= market.minutes_between(market.opens, market.closes):
            continue
        start = datetime.combine(b.start.date(), market.opens) + timedelta(
            minutes=mins - mins % step
        )
        groups.setdefault(start, []).append(b)
    out = []
    for start, g in sorted(groups.items()):
        minutes = {x.start for x in g}
        if len(minutes) < step or len(g) != len(minutes):
            continue
        out.append(
            Bar(
                start=start,
                open=g[0].open,
                high=max(x.high for x in g),
                low=min(x.low for x in g),
                close=g[-1].close,
                volume=sum(x.volume for x in g),
            )
        )
    return out


def clock12(t: time | int) -> str:
    """'10:15 AM' from a time, or from minutes after midnight."""
    h, m = divmod(t, 60) if isinstance(t, int) else (t.hour, t.minute)
    return "%d:%02d %s" % (h % 12 or 12, m, "AM" if h < 12 else "PM")


def by_slot(day: Mapping[int, Bar], n: int) -> list[Bar]:
    return [day[i] for i in range(n)]
