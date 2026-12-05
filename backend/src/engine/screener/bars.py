"""The minute bar every detector reads, and the running series they share: Wilder's ATR, session
VWAP and Kaufman's efficiency ratio.

Pure functions over a session's bars in time order, index 0 being the 09:15 bar. A value that
cannot be computed yet is None, never 0 (docs/orderblock-analysis.md section 2, design principles),
and every series value at index t uses bars 0..t only.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from src.engine.screener.params import ATR_PERIOD


@dataclass(frozen=True, slots=True)
class Bar:
    ts: datetime  # the minute the bar opens, IST
    open: float
    high: float
    low: float
    close: float
    volume: float
    oi: float | None = None

    def __post_init__(self) -> None:
        if not (self.low <= min(self.open, self.close) and max(self.open, self.close) <= self.high):
            raise ValueError(f"bar at {self.ts} is not a bar: low/high do not contain open/close")
        if self.volume < 0:
            raise ValueError(f"bar at {self.ts} has negative volume")


def true_ranges(
    highs: Sequence[float], lows: Sequence[float], closes: Sequence[float]
) -> list[float]:
    """TR_0 is the first bar's own range (there is no close before it); TR_i the widest of the
    bar's range and its gaps from the previous close."""
    out: list[float] = []
    for i, (high, low) in enumerate(zip(highs, lows, strict=True)):
        if i == 0:
            out.append(high - low)
        else:
            prev = closes[i - 1]
            out.append(max(high - low, abs(high - prev), abs(low - prev)))
    return out


def wilder_atr_series(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    period: int = ATR_PERIOD,
) -> list[float | None]:
    """Wilder's ATR (New Concepts in Technical Trading Systems, 1978): the mean of the first
    `period` true ranges that have a previous close (TR_1..TR_period), then
    ATR_t = (ATR_{t-1} * (period - 1) + TR_t) / period. None for the first `period` bars."""
    tr = true_ranges(highs, lows, closes)
    out: list[float | None] = [None] * len(tr)
    if len(tr) <= period:
        return out
    atr = sum(tr[1 : period + 1]) / period
    out[period] = atr
    for i in range(period + 1, len(tr)):
        atr = (atr * (period - 1) + tr[i]) / period
        out[i] = atr
    return out


def atr_series(bars: Sequence[Bar], period: int = ATR_PERIOD) -> list[float | None]:
    return wilder_atr_series(
        [b.high for b in bars], [b.low for b in bars], [b.close for b in bars], period
    )


def vwap_series(bars: Sequence[Bar]) -> list[float | None]:
    """Session VWAP from 09:15 on the typical price (H + L + C) / 3; None until volume trades."""
    out: list[float | None] = []
    pv = 0.0
    volume = 0.0
    for b in bars:
        pv += (b.high + b.low + b.close) / 3 * b.volume
        volume += b.volume
        out.append(pv / volume if volume > 0 else None)
    return out


def efficiency_ratio(bars: Sequence[Bar]) -> float | None:
    """Kaufman's efficiency ratio over the session so far (Smarter Trading, 1995):
    |C_t - O_0| / sum |C_i - C_{i-1}|, with the first step taken from the session's open. 1 is a
    straight line, near 0 a market that went nowhere. None with no bars; 0 when nothing moved."""
    if not bars:
        return None
    path = abs(bars[0].close - bars[0].open)
    for prev, cur in zip(bars, bars[1:], strict=False):
        path += abs(cur.close - prev.close)
    if path == 0:
        return 0.0
    return abs(bars[-1].close - bars[0].open) / path
