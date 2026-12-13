"""The watch step: which stocks the orchestrator follows today, and what their charts did.

Once the 15-minute opening range is set (09:30), it picks the `orchestrator_watch_count` most
traded stocks of those 15 minutes (price x volume). From then on, each minute, it runs the
opening-range entry timer (src.engine.daytrade.entry) on each one, both ways: a close above the
range, or below it. A breakout is a match, not a buy: until a playbook is on, it is only noted.

Pure apart from reading the bar source.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from src.engine.daytrade import entry
from src.engine.daytrade.market import NSE, Market, aggregate
from src.orchestrator.sources import BarSource

OR_MINUTES = 15


@dataclass
class WatchDay:
    """What the watch step has already said today, so each thing is said once."""

    day: date
    symbols: list[str] = field(default_factory=list)
    turnover: dict[str, float] = field(default_factory=dict)
    ranges: dict[str, dict[str, Any]] = field(default_factory=dict)
    triggers: dict[str, dict[str, Any]] = field(default_factory=dict)
    chosen: bool = False


def range_end(day: date, market: Market = NSE) -> datetime:
    return datetime.combine(day, market.opens) + timedelta(minutes=OR_MINUTES)


def choose(
    source: BarSource, day: date, now: datetime, count: int, market: Market = NSE
) -> tuple[list[str], dict[str, float]]:
    """The `count` most traded symbols in the opening range, most traded first."""
    end = range_end(day, market)
    turnover: dict[str, float] = {}
    for symbol in source.symbols(day):
        bars = [b for b in source.minute_bars(day, symbol, now) if b.start < end]
        if bars:
            turnover[symbol] = sum(b.close * b.volume for b in bars)
    ranked = sorted(turnover, key=lambda s: (-turnover[s], s))[:count]
    return ranked, {s: turnover[s] for s in ranked}


def look(
    source: BarSource, day: date, symbol: str, now: datetime, market: Market = NSE
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The opening-range breakout's state at `now`, for a buy and for a sell."""
    five = aggregate(source.minute_bars(day, symbol, now), market)
    buy = entry.evaluate(five, now, market=market, side="buy")
    sell = entry.evaluate(five, now, market=market, side="sell")
    return buy, sell
