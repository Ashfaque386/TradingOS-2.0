"""Minute bars from sampled quotes, the session backfill from official candles, and the day's
baselines (src/engine/screener/bar_builder.py, baselines.py)."""

from datetime import date, datetime, timedelta

import pytest

from src.brokers.base import Candle
from src.engine.screener.bar_builder import (
    SESSION_MINUTES,
    BarAgreement,
    MinuteBarBuilder,
    QuoteSample,
    agreement,
    bars_from_candles,
    merge_session,
    session_minute,
)
from src.engine.screener.bars import Bar
from src.engine.screener.baselines import (
    DailyBar,
    daily_atr,
    oi_baseline,
    reference,
    volume_curve,
)
from tests.screener_fixtures import DAY, IST, minute


def _at(i: int, second: int) -> datetime:
    return minute(i) + timedelta(seconds=second)


def _feed(builder: MinuteBarBuilder, samples: list[QuoteSample]) -> list[Bar]:
    out: list[Bar] = []
    for sample in samples:
        out += builder.add(sample)
    return out


# ---- sampled bars ----


def test_the_minute_the_builder_starts_in_is_never_a_bar():
    builder = MinuteBarBuilder()
    done = _feed(
        builder,
        [
            QuoteSample(_at(3, 20), 100.0, 5000.0),
            QuoteSample(_at(3, 40), 101.0, 5200.0),
            QuoteSample(_at(4, 0), 101.5, 5300.0),
            QuoteSample(_at(4, 30), 99.0, 5600.0),
            QuoteSample(_at(4, 55), 100.0, 5700.0),
            QuoteSample(_at(5, 5), 100.2, 5750.0),
        ],
    )
    [bar] = done
    assert bar.ts == minute(4)
    assert (bar.open, bar.high, bar.low, bar.close) == (101.5, 101.5, 99.0, 100.0)
    # exact: cumulative 5700 at the end of minute 4 less 5200 at the end of minute 3
    assert bar.volume == 500.0


def test_a_minute_with_no_sample_has_no_bar():
    builder = MinuteBarBuilder()
    done = _feed(
        builder,
        [
            QuoteSample(_at(0, 30), 100.0, 1000.0),
            QuoteSample(_at(1, 10), 100.5, 1100.0),
            QuoteSample(_at(4, 10), 101.0, 1500.0),  # minutes 2 and 3: halted, nothing sampled
            QuoteSample(_at(5, 10), 101.2, 1600.0),
        ],
    )
    assert [b.ts for b in done] == [minute(1), minute(4)]
    assert done[1].volume == 400.0  # 1500 - 1100: what traded since the last bar


def test_the_minute_job_completes_a_bar_that_got_no_later_sample():
    builder = MinuteBarBuilder()
    _feed(builder, [QuoteSample(_at(0, 50), 100.0, 10.0), QuoteSample(_at(1, 5), 100.5, 20.0)])
    assert builder.close_through(_at(1, 59)) == []  # still minute 1
    [bar] = builder.close_through(_at(2, 5))
    assert bar.ts == minute(1) and bar.volume == 10.0
    assert builder.close_through(_at(3, 5)) == []


def test_a_late_sample_is_ignored_and_oi_is_the_minutes_last():
    builder = MinuteBarBuilder()
    _feed(
        builder,
        [
            QuoteSample(_at(0, 50), 100.0, 10.0, 5000.0),
            QuoteSample(_at(1, 5), 100.5, 20.0, 5100.0),
            QuoteSample(_at(0, 59), 90.0, 15.0),  # from a minute already passed
            QuoteSample(_at(1, 30), 100.7, 30.0, 5150.0),
        ],
    )
    [bar] = builder.close_through(_at(2, 5))
    assert bar.low == 100.5 and bar.oi == 5150.0


def test_an_index_with_no_volume_gets_zero_volume_bars():
    builder = MinuteBarBuilder()
    _feed(builder, [QuoteSample(_at(0, 50), 100.0), QuoteSample(_at(1, 5), 100.5)])
    [bar] = builder.close_through(_at(2, 5))
    assert bar.volume == 0.0


# ---- official candles ----


def _candle(i: int, close: float, day: date = DAY) -> Candle:
    ts = minute(i, day)
    return Candle(ts, close, close + 1, close - 1, close, 100, None)


def test_candles_outside_the_session_or_the_day_are_dropped():
    candles = [
        _candle(-1, 99.0),  # 09:14, pre-open
        _candle(0, 100.0),
        _candle(374, 101.0),  # 15:29, the last bar
        _candle(375, 102.0),  # 15:30
        _candle(5, 103.0, date(2026, 12, 3)),
        _candle(0, 100.5),  # the same minute twice: the later one wins
    ]
    bars = bars_from_candles(candles, DAY)
    assert [session_minute(b.ts) for b in bars] == [0, 374]
    assert bars[0].close == 100.5


def test_official_candles_win_over_sampled_bars_minute_by_minute():
    sampled = [Bar(minute(i), 10.0, 10.0, 10.0, 10.0, 1.0) for i in (3, 4, 5)]
    official = [Bar(minute(i), 11.0, 11.0, 11.0, 11.0, 2.0) for i in (0, 1, 2, 3)]
    merged = merge_session(official, sampled)
    assert [(session_minute(b.ts), b.close) for b in merged] == [
        (0, 11.0),
        (1, 11.0),
        (2, 11.0),
        (3, 11.0),
        (4, 10.0),
        (5, 10.0),
    ]


def test_an_official_cash_candle_keeps_the_futures_oi_its_sampled_minute_recorded():
    """Cash candles carry no OI (0 or none), so the merged bar keeps the minute's futures OI from
    the sampled bar: a kept session can be replayed with the OI the score saw (phase g4)."""
    sampled = [Bar(minute(i), 10.0, 10.0, 10.0, 10.0, 1.0, 500.0 + i) for i in (1, 2, 3)]
    official = [
        Bar(minute(0), 11.0, 11.0, 11.0, 11.0, 2.0),
        Bar(minute(1), 11.0, 11.0, 11.0, 11.0, 2.0, 0.0),
        Bar(minute(2), 11.0, 11.0, 11.0, 11.0, 2.0),
        Bar(minute(3), 11.0, 11.0, 11.0, 11.0, 2.0, 900.0),  # an OI of its own wins
    ]
    merged = merge_session(official, sampled)
    assert [(b.close, b.oi) for b in merged] == [
        (11.0, None),
        (11.0, 501.0),
        (11.0, 502.0),
        (11.0, 900.0),
    ]


def test_session_minute_is_by_the_clock_in_ist():
    assert session_minute(minute(0)) == 0
    assert session_minute(datetime(2026, 12, 4, 9, 59, tzinfo=IST)) == 44
    assert SESSION_MINUTES == 375


# ---- baselines ----


def _daily(n: int, today: date = DAY) -> list[DailyBar]:
    return [
        DailyBar(today - timedelta(days=n - i), 100.0 + i, 102.0 + i, 99.0 + i, 101.0 + i)
        for i in range(n)
    ]


def test_daily_atr_needs_fifteen_completed_days_and_ignores_today():
    assert daily_atr(_daily(14), DAY) is None
    bars = _daily(15) + [DailyBar(DAY, 1.0, 500.0, 0.5, 2.0)]  # today's bar must not count
    assert daily_atr(bars, DAY) == pytest.approx(3.0)  # each day's TR is 102+i - (100+i) = 3


def test_reference_is_the_previous_session_and_the_previous_calendar_week():
    # DAY is Friday 4 Dec 2026; the previous week is Mon 23 to Sun 29 Nov
    daily = [
        DailyBar(date(2026, 11, 23), 10, 15, 9, 12),
        DailyBar(date(2026, 11, 27), 12, 18, 11, 17),
        DailyBar(date(2026, 11, 30), 17, 20, 16, 19),
        DailyBar(date(2026, 12, 3), 19, 21, 18, 20),
    ]
    ref = reference(daily, DAY)
    assert (ref.prev_high, ref.prev_low, ref.prev_close) == (21, 18, 20)
    assert (ref.prev_week_high, ref.prev_week_low) == (18, 9)
    assert reference([], DAY).prev_close is None


def test_the_volume_curve_needs_twenty_sessions_and_is_cumulative_by_minute():
    def one_session(day_offset: int, volume: float) -> list[Bar]:
        day = DAY - timedelta(days=day_offset)
        return [Bar(minute(i, day), 10, 10, 10, 10, volume) for i in range(0, 375, 2)]

    sessions = [one_session(d, 100.0 if d % 2 else 300.0) for d in range(21, 0, -1)]
    assert volume_curve(sessions[:19]) == ()
    curve = volume_curve(sessions)
    assert len(curve) == 375
    # the last 20 sessions: ten of 100 a bar and ten of 300, a bar every other minute
    assert curve[0] == pytest.approx(200.0)
    assert curve[1] == pytest.approx(200.0)  # minute 1 has no bar: the total carries forward
    assert curve[2] == pytest.approx(400.0)


def test_the_oi_baseline_needs_twenty_changes():
    days = [DAY - timedelta(days=d) for d in range(22, 0, -1)]
    series = [(d, 1000.0 * (1.1 if i % 2 else 1.0)) for i, d in enumerate(days)]
    base = oi_baseline(series, DAY)
    assert base.prev_close == pytest.approx(1100.0)
    assert base.median_abs_change == pytest.approx(statistics_median_of_alternating())
    assert oi_baseline(series[:20], DAY).median_abs_change is None
    assert oi_baseline([], DAY) == oi_baseline([(DAY, 5.0)], DAY)


def statistics_median_of_alternating() -> float:
    # alternating 1000 and 1100: changes of +10% and -9.09...%; ten of each among the last 20
    return (0.1 + 100 / 1100) / 2


# ---- how in-session bars compared with the official candles (phase g6) ----


def _hl(i: int, high: float, low: float, close: float = 100.0) -> Bar:
    return Bar(minute(i), close, high, low, close, 1.0, None)


def test_agreement_counts_exact_extremes_and_the_range_the_feed_missed():
    official = [_hl(1, 101.0, 99.0), _hl(2, 102.0, 98.0), _hl(3, 100.5, 99.5)]
    sampled = [
        _hl(1, 101.0, 99.0),  # exact both
        _hl(2, 101.5, 98.0),  # high missed by 0.5 (0.5% of 100)
        _hl(3, 100.7, 99.8),  # high beyond the candle: not exact, no gap; low missed by 0.3
        _hl(4, 105.0, 95.0),  # no candle for this minute: not compared
    ]
    check = agreement(sampled, official)
    assert (check.minutes, check.high_exact, check.low_exact) == (3, 1, 2)
    assert check.high_gap_pct_sum == pytest.approx(0.5)
    assert check.low_gap_pct_sum == pytest.approx(0.3)
    assert check.summary() == {
        "minutes": 3,
        "high_exact_share": 0.3333,
        "low_exact_share": 0.6667,
        "high_gap_pct_mean": 0.1667,
        "low_gap_pct_mean": 0.1,
        "high_gap_pct_max": 0.5,
        "low_gap_pct_max": 0.3,
    }


def test_agreement_adds_across_stocks_and_says_nothing_with_no_minutes():
    one = agreement([_hl(1, 101.0, 99.0)], [_hl(1, 101.0, 99.0)])
    two = agreement([_hl(1, 100.0, 99.0)], [_hl(1, 101.0, 99.0)])
    both = one + two
    assert (both.minutes, both.high_exact, both.high_gap_pct_max) == (2, 1, pytest.approx(1.0))
    assert BarAgreement().summary()["high_exact_share"] is None
    assert agreement([], [_hl(1, 101.0, 99.0)]).minutes == 0
