"""Order blocks (docs/orderblock-analysis.md 2.3). Our own rules, written from the general public
description "the last opposing candle before an impulsive move that breaks structure".

For a bullish break (BOS or CHoCH) at bar j of the swing high at bar s:
- **origin** m: the bar with the lowest low in (s, j] (the latest one when two tie: the impulse
  starts from the last time price was there);
- **OB candle**: the last bearish candle (close < open) from m back to m - 10; bar m itself if none;
- **displacement**: the close of j must be at least 1.0 x the 1-minute ATR at j above the low of m,
  or no block is made;
- **zone**: the OB candle's full range [low, high].
A bearish block mirrors it. The block is known at j.

**Lifecycle**, read at bar t from bars after j: `fresh`; `tested` from the first bar that trades
into the zone (a low at or below its top, for a bullish block); `mitigated` from the first close
beyond the far edge (below its bottom). A block of the previous session that was never mitigated is
carried into today flagged `prior_session`, and its lifecycle goes on over today's bars. The end of
the session makes today's unmitigated blocks "expired" only for today's board; they are what the
next session carries.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal

from src.engine.screener.bars import Bar
from src.engine.screener.fvg import FairValueGap
from src.engine.screener.params import OB_DISPLACEMENT_ATR, OB_LOOKBACK_BARS
from src.engine.screener.structure import StructureEvent

ObStatus = Literal["fresh", "tested", "mitigated"]


@dataclass(frozen=True, slots=True)
class OrderBlock:
    direction: int  # +1 bullish (demand), -1 bearish (supply)
    formed_at: int  # the breaking bar; known at its close
    candle_index: int  # the OB candle
    origin_index: int
    bottom: float
    top: float
    event_kind: str  # "bos" or "choch"
    has_fvg: bool  # the impulse from origin to break left a gap in its direction
    tested_at: int | None = None
    mitigated_at: int | None = None
    prior_session: bool = False

    @property
    def status(self) -> ObStatus:
        if self.mitigated_at is not None:
            return "mitigated"
        if self.tested_at is not None:
            return "tested"
        return "fresh"


def _block_for(
    event: StructureEvent,
    bars: Sequence[Bar],
    atr: Sequence[float | None],
    fvgs: Sequence[FairValueGap],
    lookback: int,
    displacement_atr: float,
) -> OrderBlock | None:
    j, s, d = event.index, event.swing.index, event.direction
    atr_j = atr[j]
    if atr_j is None or j <= s:
        return None
    window = range(s + 1, j + 1)
    if d == 1:
        m = max(window, key=lambda i: (-bars[i].low, i))  # lowest low, latest on a tie
        travel = bars[j].close - bars[m].low
    else:
        m = max(window, key=lambda i: (bars[i].high, i))  # highest high, latest on a tie
        travel = bars[m].high - bars[j].close
    if travel < displacement_atr * atr_j:
        return None
    candle = m
    for i in range(m, max(-1, m - lookback - 1), -1):
        opposing = bars[i].close < bars[i].open if d == 1 else bars[i].close > bars[i].open
        if opposing:
            candle = i
            break
    gap = any(g.direction == d and m <= g.index and g.known_at <= j for g in fvgs)
    return OrderBlock(
        direction=d,
        formed_at=j,
        candle_index=candle,
        origin_index=m,
        bottom=bars[candle].low,
        top=bars[candle].high,
        event_kind=event.kind,
        has_fvg=gap,
    )


def advance(block: OrderBlock, bars: Sequence[Bar], start: int, upto: int) -> OrderBlock:
    """The block's lifecycle carried over bars[start..upto]."""
    tested, mitigated = block.tested_at, block.mitigated_at
    for i in range(start, min(upto, len(bars) - 1) + 1):
        if mitigated is not None:
            break
        bar = bars[i]
        touched = bar.low <= block.top if block.direction == 1 else bar.high >= block.bottom
        if tested is None and touched:
            tested = i
        through = bar.close < block.bottom if block.direction == 1 else bar.close > block.top
        if through:
            mitigated = i
            if tested is None:
                tested = i
    return replace(block, tested_at=tested, mitigated_at=mitigated)


def find_order_blocks(
    bars: Sequence[Bar],
    events: Sequence[StructureEvent],
    atr: Sequence[float | None],
    fvgs: Sequence[FairValueGap],
    *,
    upto: int | None = None,
    lookback: int = OB_LOOKBACK_BARS,
    displacement_atr: float = OB_DISPLACEMENT_ATR,
) -> list[OrderBlock]:
    """Today's blocks formed by bar `upto` (the last bar when None), each with its lifecycle as of
    `upto`."""
    t = len(bars) - 1 if upto is None else upto
    blocks: list[OrderBlock] = []
    for event in events:
        if event.index > t:
            continue
        block = _block_for(event, bars, atr, fvgs, lookback, displacement_atr)
        if block is not None:
            blocks.append(advance(block, bars, block.formed_at + 1, t))
    return blocks


def carry_over(previous: Sequence[OrderBlock], bars: Sequence[Bar], upto: int) -> list[OrderBlock]:
    """The previous session's unmitigated blocks, with their lifecycle continued over today's bars.
    Their indices refer to the previous session; the lifecycle starts over at today's bar 0."""
    out: list[OrderBlock] = []
    for block in previous:
        if block.mitigated_at is not None:
            continue
        fresh = replace(block, tested_at=None, mitigated_at=None, prior_session=True)
        out.append(advance(fresh, bars, 0, upto))
    return out
