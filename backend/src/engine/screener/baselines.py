"""The day's baselines, worked out before the open from history (docs/orderblock-analysis.md 2.7,
2.6): the daily ATR, the previous session's and previous week's levels, the usual volume to each
minute, and the futures OI the score compares against.

Pure: the caller reads the history (the data lake, the broker) and passes it in. Too little
history gives None or an empty curve, which the score then names as a missing component; nothing
here is ever filled in.
"""

import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from src.engine.screener.bar_builder import SESSION_MINUTES, session_minute
from src.engine.screener.bars import Bar, wilder_atr_series
from src.engine.screener.levels import Reference
from src.engine.screener.params import ATR_PERIOD

RVOL_SESSIONS = 20
OI_SESSIONS = 20


@dataclass(frozen=True, slots=True)
class DailyBar:
    day: date
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


def completed(daily: Sequence[DailyBar], today: date) -> list[DailyBar]:
    """The daily bars before `today`, oldest first, one per day."""
    by_day = {b.day: b for b in daily if b.day < today}
    return [by_day[d] for d in sorted(by_day)]


def daily_atr(daily: Sequence[DailyBar], today: date, period: int = ATR_PERIOD) -> float | None:
    """Wilder's ATR over the completed daily bars (corporate-action adjusted by the caller);
    None with fewer than period + 1 of them."""
    bars = completed(daily, today)
    if len(bars) <= period:
        return None
    series = wilder_atr_series(
        [b.high for b in bars], [b.low for b in bars], [b.close for b in bars], period
    )
    return series[-1]


def reference(daily: Sequence[DailyBar], today: date) -> Reference:
    """The previous session's high, low and close; the previous calendar week's (Monday to
    Sunday before this one) high and low."""
    bars = completed(daily, today)
    if not bars:
        return Reference()
    last = bars[-1]
    monday = today - timedelta(days=today.weekday())
    week = [b for b in bars if monday - timedelta(days=7) <= b.day < monday]
    return Reference(
        prev_high=last.high,
        prev_low=last.low,
        prev_close=last.close,
        prev_week_high=max((b.high for b in week), default=None),
        prev_week_low=min((b.low for b in week), default=None),
    )


def volume_curve(sessions: Sequence[Sequence[Bar]], need: int = RVOL_SESSIONS) -> tuple[float, ...]:
    """The mean cumulative volume to each minute of the session (0 = 09:15) over the last `need`
    sessions, oldest first in `sessions`. A session missing minutes carries its total forward over
    them. Empty with fewer than `need` sessions: relative volume is then a missing component."""
    recent = [s for s in sessions if s][-need:]
    if len(recent) < need:
        return ()
    totals = [0.0] * SESSION_MINUTES
    for bars in recent:
        per_minute = [0.0] * SESSION_MINUTES
        for bar in bars:
            m = session_minute(bar.ts)
            if 0 <= m < SESSION_MINUTES:
                per_minute[m] += bar.volume
        running = 0.0
        for m in range(SESSION_MINUTES):
            running += per_minute[m]
            totals[m] += running
    return tuple(t / len(recent) for t in totals)


@dataclass(frozen=True, slots=True)
class OiBaseline:
    prev_close: float | None
    median_abs_change: float | None


def oi_baseline(daily_oi: Sequence[tuple[date, float]], today: date) -> OiBaseline:
    """`daily_oi`: the underlying's futures OI at each day's close, near and next month added
    together (so the monthly roll does not read as unwinding). The previous close's OI, and the
    median absolute day-to-day change in OI over the last 20 sessions (None with fewer)."""
    by_day = {d: oi for d, oi in daily_oi if d < today and oi > 0}
    days = sorted(by_day)
    if not days:
        return OiBaseline(None, None)
    changes = [
        abs(by_day[b] - by_day[a]) / by_day[a] for a, b in zip(days, days[1:], strict=False)
    ][-OI_SESSIONS:]
    median = statistics.median(changes) if len(changes) >= OI_SESSIONS else None
    return OiBaseline(by_day[days[-1]], median if median else None)
