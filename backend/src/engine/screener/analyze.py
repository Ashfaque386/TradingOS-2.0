"""Everything the Screener knows about one symbol at one bar: detectors, levels and score.

Pure: given the session's bars so far and the day's baselines (from the lake and the broker, read
before the open), the result is the same every time, and it uses nothing after bar t. The minute
job, the replay used for validation and the tests all call this one function.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from src.engine.screener.bar_builder import session_minute
from src.engine.screener.bars import Bar, atr_series, efficiency_ratio, vwap_series
from src.engine.screener.fvg import find_fvgs
from src.engine.screener.levels import (
    Reference,
    SupportResistance,
    candidates,
    merge,
    support_resistance,
)
from src.engine.screener.liquidity import LiquidityLevel, liquidity_at, tolerance
from src.engine.screener.order_blocks import OrderBlock, carry_over, find_order_blocks
from src.engine.screener.score import ScoreInputs, ScoreResult, score
from src.engine.screener.structure import StructureEvent, find_structure_events
from src.engine.screener.swings import Swing, find_swings, known_at


@dataclass(frozen=True, slots=True)
class Baselines:
    """What the day starts with. Every field may be missing; the score names what was."""

    daily_atr: float | None = None
    prev_close: float | None = None
    reference: Reference = Reference()
    # Mean cumulative session volume up to each minute over the last 20 sessions (index = bar).
    volume_curve: tuple[float, ...] = ()
    oi_prev_close: float | None = None
    oi_median_abs_change: float | None = None
    prior_blocks: tuple[OrderBlock, ...] = ()


@dataclass(frozen=True, slots=True)
class SymbolAnalysis:
    t: int
    last_price: float
    vwap: float | None
    atr_1m: float | None
    swings: tuple[Swing, ...]
    events: tuple[StructureEvent, ...]
    blocks: tuple[OrderBlock, ...]
    liquidity: tuple[LiquidityLevel, ...]
    levels: SupportResistance
    result: ScoreResult


def relative_volume(bars: Sequence[Bar], curve: Sequence[float]) -> float | None:
    """Session volume to this minute over the 20-session mean to the same minute of the session
    (by the clock, so a minute with no bar does not shift the comparison)."""
    if not bars:
        return None
    t = session_minute(bars[-1].ts)
    if t < 0 or t >= len(curve) or curve[t] <= 0:
        return None
    return sum(b.volume for b in bars) / curve[t]


def analyze(
    bars: Sequence[Bar], baselines: Baselines, *, oi_now: float | None = None
) -> SymbolAnalysis:
    """The symbol at its last bar. `bars` must be today's session, oldest first, non-empty."""
    if not bars:
        raise ValueError("analyze needs at least one bar")
    t = len(bars) - 1
    atr = atr_series(bars)
    vwap = vwap_series(bars)
    swings = find_swings(bars)
    events = find_structure_events(bars, swings, atr)
    fvgs = find_fvgs(bars)
    today = find_order_blocks(bars, events, atr, fvgs, upto=t)
    blocks = carry_over(baselines.prior_blocks, bars, t) + today
    reference = baselines.reference
    liquidity = liquidity_at(
        bars, swings, atr, t, prev_high=reference.prev_high, prev_low=reference.prev_low
    )
    visible = known_at(swings, t)
    levels = support_resistance(
        bars[t].close,
        merge(candidates(blocks, liquidity, visible, reference, vwap[t]), tolerance(atr[t])),
    )
    result = score(
        ScoreInputs(
            bars_seen=len(bars),
            close=bars[t].close,
            session_open=bars[0].open,
            day_high=max(b.high for b in bars),
            day_low=min(b.low for b in bars),
            vwap=vwap[t],
            efficiency_ratio=efficiency_ratio(bars),
            last_event_direction=events[-1].direction if events else 0,
            daily_atr=baselines.daily_atr,
            rvol=relative_volume(bars, baselines.volume_curve),
            oi_now=oi_now,
            oi_prev_close=baselines.oi_prev_close,
            oi_median_abs_change=baselines.oi_median_abs_change,
        )
    )
    return SymbolAnalysis(
        t=t,
        last_price=bars[t].close,
        vwap=vwap[t],
        atr_1m=atr[t],
        swings=tuple(visible),
        events=tuple(events),
        blocks=tuple(blocks),
        liquidity=tuple(liquidity),
        levels=levels,
        result=result,
    )
