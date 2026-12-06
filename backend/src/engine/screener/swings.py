"""Swing points (docs/orderblock-analysis.md 2.1).

Bar i is a swing high when its high is above every high of the k bars before it and at least every
high of the k bars after it (strict on the left, non-strict on the right, so a flat top gives one
swing, at its first bar); a swing low mirrors it with lows. A swing is known only once the k bars
after it have closed: `confirmed_at = i + k`. A reader at bar t sees the swings with
`confirmed_at <= t`, and the swings of the bars up to t are exactly those (tested).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from src.engine.screener.bars import Bar
from src.engine.screener.params import SWING_K

SwingKind = Literal["high", "low"]


@dataclass(frozen=True, slots=True)
class Swing:
    index: int
    kind: SwingKind
    price: float
    confirmed_at: int


def find_swings(bars: Sequence[Bar], k: int = SWING_K) -> list[Swing]:
    """Every swing high and low of the bars, in the order they became known."""
    if k < 1:
        raise ValueError("k must be at least 1")
    out: list[Swing] = []
    for i in range(k, len(bars) - k):
        high = bars[i].high
        if all(high > bars[j].high for j in range(i - k, i)) and all(
            high >= bars[j].high for j in range(i + 1, i + k + 1)
        ):
            out.append(Swing(i, "high", high, i + k))
        low = bars[i].low
        if all(low < bars[j].low for j in range(i - k, i)) and all(
            low <= bars[j].low for j in range(i + 1, i + k + 1)
        ):
            out.append(Swing(i, "low", low, i + k))
    return out


def known_at(swings: Sequence[Swing], t: int) -> list[Swing]:
    return [s for s in swings if s.confirmed_at <= t]
