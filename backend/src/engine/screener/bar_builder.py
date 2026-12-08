"""Minute bars from sampled quotes, and the session's bars from official candles plus samples
(docs/orderblock-analysis.md 4.4, "poll batch quotes every 5 s, build 1-minute bars locally").

Each sweep gives every symbol one sample: the last price, the day's cumulative volume and, for a
future, its open interest. A minute's bar opens at its first sample, closes at its last, and its
high and low are the highest and lowest *sampled* prices, so they can understate the true minute
range (twelve samples a minute; a tick between two samples is missed). Its volume is exact: the
change in the day's cumulative volume across the minute.

Nothing is made up:
- a minute with no sample (a halted stock, a missed sweep) has no bar, not a flat one;
- the minute the builder starts in is never emitted: its open, high, low and the volume before
  the first sample are unknown. The session backfill from the broker's official minute candles
  covers the bars before it, and official candles win wherever both exist (`merge_session`).
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from src.engine.screener.bars import Bar

IST = ZoneInfo("Asia/Kolkata")
SESSION_OPEN = time(9, 15)
SESSION_MINUTES = 375  # 09:15 to 15:29, the last bar opening at 15:29


def minute_start(at: datetime) -> datetime:
    local = at.astimezone(IST)
    return local.replace(second=0, microsecond=0)


def session_minute(ts: datetime) -> int:
    """Minutes since 09:15 IST on the bar's own day: 0 for the 09:15 bar, 374 for 15:29."""
    local = ts.astimezone(IST)
    opening = datetime.combine(local.date(), SESSION_OPEN, tzinfo=IST)
    return int((local - opening).total_seconds() // 60)


@dataclass(frozen=True, slots=True)
class QuoteSample:
    at: datetime  # when the sample was taken (timezone-aware)
    price: float
    day_volume: float | None = None
    oi: float | None = None


@dataclass
class _Building:
    minute: datetime
    open: float
    high: float
    low: float
    close: float
    volume_at_end: float | None
    oi: float | None


class MinuteBarBuilder:
    """One symbol's bars as its samples arrive. Not thread-safe; one sweep feeds it at a time."""

    def __init__(self) -> None:
        self._current: _Building | None = None
        self._volume_before: float | None = None  # cumulative volume at the end of the last minute
        self._skipping: datetime | None = None  # the first minute seen, never emitted
        self._started = False
        self.bars: list[Bar] = []

    def add(self, sample: QuoteSample) -> list[Bar]:
        """Feed one sample; returns the bars it completed (at most one)."""
        minute = minute_start(sample.at)
        done: list[Bar] = []
        if not self._started:
            self._started = True
            self._skipping = minute
            self._volume_before = sample.day_volume
            return done
        if self._skipping is not None:
            if minute == self._skipping:
                if sample.day_volume is not None:
                    self._volume_before = sample.day_volume
                return done
            self._skipping = None
        current = self._current
        if current is not None and minute < current.minute:
            return done  # a late sample from a minute already moved past
        if current is not None and minute > current.minute:
            done = self._finish()
            current = None
        if current is None:
            self._current = _Building(
                minute,
                sample.price,
                sample.price,
                sample.price,
                sample.price,
                sample.day_volume,
                sample.oi,
            )
            return done
        current.high = max(current.high, sample.price)
        current.low = min(current.low, sample.price)
        current.close = sample.price
        if sample.day_volume is not None:
            current.volume_at_end = sample.day_volume
        if sample.oi is not None:
            current.oi = sample.oi
        return done

    def close_through(self, cutoff: datetime) -> list[Bar]:
        """Complete the minute being built if it began before `cutoff`'s minute: the minute job
        calls this a few seconds after each minute closes, so a symbol with no new sample still
        gets its bar."""
        if self._current is not None and self._current.minute < minute_start(cutoff):
            return self._finish()
        return []

    def _finish(self) -> list[Bar]:
        current = self._current
        self._current = None
        if current is None:
            return []
        volume = 0.0
        if current.volume_at_end is not None:
            if self._volume_before is not None:
                volume = max(0.0, current.volume_at_end - self._volume_before)
            self._volume_before = current.volume_at_end
        bar = Bar(
            current.minute,
            current.open,
            current.high,
            current.low,
            current.close,
            volume,
            current.oi,
        )
        self.bars.append(bar)
        return [bar]


class CandleLike(Protocol):
    """The shape of src.brokers.base.Candle; this pure package does not import the broker layer."""

    @property
    def timestamp(self) -> datetime: ...
    @property
    def open(self) -> float: ...
    @property
    def high(self) -> float: ...
    @property
    def low(self) -> float: ...
    @property
    def close(self) -> float: ...
    @property
    def volume(self) -> int: ...
    @property
    def open_interest(self) -> int | None: ...


def bars_from_candles(candles: Iterable[CandleLike], day: date) -> list[Bar]:
    """Official minute candles of one session as bars, 09:15 to 15:29, oldest first, one per
    minute. Anything outside the session or the day is dropped."""
    out: dict[datetime, Bar] = {}
    for candle in candles:
        ts = minute_start(candle.timestamp)
        if ts.date() != day or not 0 <= session_minute(ts) < SESSION_MINUTES:
            continue
        oi = candle.open_interest
        out[ts] = Bar(
            ts,
            float(candle.open),
            float(candle.high),
            float(candle.low),
            float(candle.close),
            float(candle.volume),
            float(oi) if oi is not None else None,
        )
    return [out[k] for k in sorted(out)]


def merge_session(official: Sequence[Bar], sampled: Sequence[Bar]) -> list[Bar]:
    """One bar per minute: the official candle where there is one, the sampled bar otherwise. A
    cash stock's official candle has no OI, so it keeps the futures OI the sampled bar recorded
    for that minute."""
    by_minute = {b.ts: b for b in sampled}
    for bar in official:
        held = by_minute.get(bar.ts)
        if not bar.oi and held is not None and held.oi:
            bar = replace(bar, oi=held.oi)
        by_minute[bar.ts] = bar
    return [by_minute[k] for k in sorted(by_minute)]


PRICE_TOLERANCE = 0.005  # half a paisa: two prices this close are the same price


@dataclass(frozen=True, slots=True)
class BarAgreement:
    """How the in-session bars compared with the official candles that replaced them, over the
    minutes both have. The gaps are the official extreme beyond the in-session one, as a percent
    of the official close: how much of the minute's range the feed missed."""

    minutes: int = 0
    high_exact: int = 0
    low_exact: int = 0
    high_gap_pct_sum: float = 0.0
    low_gap_pct_sum: float = 0.0
    high_gap_pct_max: float = 0.0
    low_gap_pct_max: float = 0.0

    def __add__(self, other: "BarAgreement") -> "BarAgreement":
        return BarAgreement(
            self.minutes + other.minutes,
            self.high_exact + other.high_exact,
            self.low_exact + other.low_exact,
            self.high_gap_pct_sum + other.high_gap_pct_sum,
            self.low_gap_pct_sum + other.low_gap_pct_sum,
            max(self.high_gap_pct_max, other.high_gap_pct_max),
            max(self.low_gap_pct_max, other.low_gap_pct_max),
        )

    def summary(self) -> dict[str, float | int | None]:
        """Shares and mean gaps, rounded; None where no minute was compared."""
        n = self.minutes

        def share(count: int) -> float | None:
            return round(count / n, 4) if n else None

        def mean(total: float) -> float | None:
            return round(total / n, 4) if n else None

        return {
            "minutes": n,
            "high_exact_share": share(self.high_exact),
            "low_exact_share": share(self.low_exact),
            "high_gap_pct_mean": mean(self.high_gap_pct_sum),
            "low_gap_pct_mean": mean(self.low_gap_pct_sum),
            "high_gap_pct_max": round(self.high_gap_pct_max, 4) if n else None,
            "low_gap_pct_max": round(self.low_gap_pct_max, 4) if n else None,
        }


def agreement(sampled: Sequence[Bar], official: Sequence[Bar]) -> BarAgreement:
    """Compare in-session bars with the official candles of the same minutes. A gap is never
    negative: an in-session extreme beyond the official one (a price the candle does not show)
    counts as not exact with a gap of zero, and is visible as a lower exact share."""
    by_minute = {b.ts: b for b in official}
    result = BarAgreement()
    for bar in sampled:
        candle = by_minute.get(bar.ts)
        if candle is None or candle.close <= 0:
            continue
        high_gap = max(0.0, candle.high - bar.high) / candle.close * 100
        low_gap = max(0.0, bar.low - candle.low) / candle.close * 100
        result = result + BarAgreement(
            1,
            int(abs(candle.high - bar.high) <= PRICE_TOLERANCE),
            int(abs(candle.low - bar.low) <= PRICE_TOLERANCE),
            high_gap,
            low_gap,
            high_gap,
            low_gap,
        )
    return result


def session_bounds(day: date) -> tuple[datetime, datetime]:
    opening = datetime.combine(day, SESSION_OPEN, tzinfo=IST)
    return opening, opening + timedelta(minutes=SESSION_MINUTES)
