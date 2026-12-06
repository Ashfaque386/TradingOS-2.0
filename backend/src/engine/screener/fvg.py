"""Fair value gaps (docs/orderblock-analysis.md 2.4), a supporting signal only: used to flag an
order block whose impulse left a gap, never shown as a board of its own.

A bullish gap at bar i when the low of bar i+1 is above the high of bar i-1, the zone between them;
a bearish gap mirrors it. Known at bar i+1.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from src.engine.screener.bars import Bar


@dataclass(frozen=True, slots=True)
class FairValueGap:
    index: int
    direction: int  # +1 bullish, -1 bearish
    bottom: float
    top: float

    @property
    def known_at(self) -> int:
        return self.index + 1


def find_fvgs(bars: Sequence[Bar]) -> list[FairValueGap]:
    out: list[FairValueGap] = []
    for i in range(1, len(bars) - 1):
        before, after = bars[i - 1], bars[i + 1]
        if after.low > before.high:
            out.append(FairValueGap(i, 1, before.high, after.low))
        elif after.high < before.low:
            out.append(FairValueGap(i, -1, after.high, before.low))
    return out
