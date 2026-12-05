"""The Screener's detectors (src/engine/screener, docs/orderblock-analysis.md 2.1-2.6):
hand-labelled cases on sessions whose true range is always 1.0 (tests/screener_fixtures.py), and the
no-look-ahead property on seeded random sessions: run on the bars up to t, every detector must
give exactly what the full run says was known at t.
"""

from datetime import datetime

import pytest

from src.engine.screener.bars import (
    Bar,
    atr_series,
    efficiency_ratio,
    vwap_series,
    wilder_atr_series,
)
from src.engine.screener.fvg import find_fvgs
from src.engine.screener.levels import Reference, candidates, merge, support_resistance
from src.engine.screener.liquidity import (
    LiquidityLevel,
    equal_levels,
    liquidity_at,
    reference_levels,
    settle,
)
from src.engine.screener.order_blocks import (
    OrderBlock,
    advance,
    carry_over,
    find_order_blocks,
)
from src.engine.screener.structure import (
    events_known_at,
    find_structure_events,
    trend_state,
)
from src.engine.screener.swings import Swing, find_swings, known_at
from tests.screener_fixtures import (
    FLAT_WARM_UP,
    chop_steps,
    minute,
    random_session,
    session,
    trend_up_steps,
)

# The hand-labelled session: 16 flat bars, three up, three down, four up, six down.
#   bar 18 is a swing high at 101.75 (known at 21); bar 21 a swing low at 99.75 (known at 24);
#   bar 25 closes at 102 >= 101.75 + 0.05: a bullish BOS (a range, nothing to reverse);
#   its order block is bar 21's candle, [99.75, 100.75], tested at 27 and mitigated at 30;
#   bar 30 closes at 99.5 <= 99.75 - 0.05: a bearish break of the swing low at 21.
LABELLED = FLAT_WARM_UP + [1, 1, 1, -1, -1, -1, 1, 1, 1, 1, -1, -1, -1, -1, -1, -1]


def _all(bars: list[Bar]):
    atr = atr_series(bars)
    swings = find_swings(bars)
    events = find_structure_events(bars, swings, atr)
    fvgs = find_fvgs(bars)
    return atr, swings, events, fvgs


# ---- bars ----


def test_a_bar_must_contain_its_open_and_close():
    with pytest.raises(ValueError):
        Bar(minute(0), 10.0, 10.5, 9.5, 11.0, 1.0)
    with pytest.raises(ValueError):
        Bar(minute(0), 10.0, 10.5, 9.5, 10.0, -1.0)


def test_wilder_atr_starts_after_period_bars_and_then_smooths():
    highs = [11.0] * 16
    lows = [10.0] * 16
    closes = [10.5] * 16
    atr = wilder_atr_series(highs, lows, closes, period=14)
    assert atr[:14] == [None] * 14
    assert atr[14] == pytest.approx(1.0) and atr[15] == pytest.approx(1.0)

    highs[15], lows[15] = 13.0, 10.0  # a true range of 3 on the last bar
    assert wilder_atr_series(highs, lows, closes)[15] == pytest.approx((1.0 * 13 + 3.0) / 14)


def test_the_fixture_sessions_have_an_atr_of_exactly_one():
    atr = atr_series(session(LABELLED))
    assert atr[13] is None and all(a == pytest.approx(1.0) for a in atr[14:])


def test_vwap_is_none_until_volume_trades_then_the_volume_weighted_typical_price():
    bars = [
        Bar(minute(0), 10.0, 10.0, 10.0, 10.0, 0.0),
        Bar(minute(1), 10.0, 12.0, 10.0, 11.0, 100.0),
        Bar(minute(2), 11.0, 13.0, 11.0, 12.0, 300.0),
    ]
    assert vwap_series(bars) == [None, pytest.approx(11.0), pytest.approx((1100 + 3600) / 400)]


def test_efficiency_ratio_is_one_for_a_straight_line_and_low_for_chop():
    assert efficiency_ratio(session([1] * 20)) == pytest.approx(1.0)
    assert efficiency_ratio(session(chop_steps())) < 0.1
    assert efficiency_ratio([]) is None
    flat = Bar(minute(0), 10.0, 10.0, 10.0, 10.0, 1.0)
    assert efficiency_ratio([flat, flat]) == 0.0


# ---- swings ----


def _bars_from_highs(highs: list[float]) -> list[Bar]:
    return [Bar(minute(i), h - 0.5, h, h - 1.0, h - 0.5, 1.0) for i, h in enumerate(highs)]


def test_a_swing_high_is_known_k_bars_after_it():
    swings = find_swings(_bars_from_highs([1, 2, 3, 5, 3, 2, 1]))
    assert Swing(3, "high", 5, 6) in swings


def test_a_flat_top_gives_one_swing_at_its_first_bar():
    highs = [
        s for s in find_swings(_bars_from_highs([1, 2, 3, 5, 5, 3, 2, 1, 0])) if s.kind == "high"
    ]
    assert highs == [Swing(3, "high", 5, 6)]


def test_no_swing_without_k_bars_on_both_sides():
    assert [s for s in find_swings(_bars_from_highs([1, 2, 3, 5, 3, 2])) if s.kind == "high"] == []


def test_the_labelled_session_has_its_swings_where_worked_out():
    swings = find_swings(session(LABELLED))
    assert Swing(18, "high", 101.75, 21) in swings
    assert Swing(21, "low", 99.75, 24) in swings
    assert all(s.index >= 16 for s in swings)  # the flat warm-up makes none


# ---- structure ----


def test_trend_state_needs_two_of_each_and_both_rising_or_falling():
    def s(i, kind, price):
        return Swing(i, kind, price, i + 3)

    assert trend_state([s(1, "high", 10), s(2, "low", 8)]) == "range"
    up = [s(1, "high", 10), s(2, "low", 8), s(3, "high", 11), s(4, "low", 9)]
    assert trend_state(up) == "up"
    down = [s(1, "high", 10), s(2, "low", 8), s(3, "high", 9), s(4, "low", 7)]
    assert trend_state(down) == "down"
    mixed = [s(1, "high", 10), s(2, "low", 8), s(3, "high", 11), s(4, "low", 7)]
    assert trend_state(mixed) == "range"


def test_the_labelled_breaks():
    bars = session(LABELLED)
    _, _, events, _ = _all(bars)

    first, second = events[0], events[1]
    assert (first.index, first.kind, first.direction, first.swing.index) == (25, "bos", 1, 18)
    assert first.trend_before == "range"
    assert (second.index, second.direction, second.swing.index) == (30, -1, 21)


def test_a_close_short_of_epsilon_is_not_a_break():
    # the same session, but bar 25 only reaches 101.75 + 0.0: one step less
    steps = FLAT_WARM_UP + [1, 1, 1, -1, -1, -1, 1, 1, 1]
    bars = session(steps)
    _, _, events, _ = _all(bars)
    assert events == []  # bar 24 closes at 101.5 < 101.8


def test_a_level_is_broken_once():
    bars = session(LABELLED[:26] + [1, 1, 1])
    _, _, events, _ = _all(bars)
    assert [e.swing.index for e in events if e.direction == 1].count(18) == 1


def test_a_break_against_the_trend_is_a_choch_and_with_it_a_bos():
    up_bars = session(trend_up_steps())
    _, _, up_events, _ = _all(up_bars)
    assert up_events and all(e.direction == 1 for e in up_events)
    assert {e.kind for e in up_events if e.trend_before == "up"} == {"bos"}

    # an up-trend, then a fall through the last swing low: the first bearish break is a CHoCH
    reversal = session(trend_up_steps() + [-1] * 20)
    _, _, events, _ = _all(reversal)
    bearish = [e for e in events if e.direction == -1]
    assert bearish[0].kind == "choch" and bearish[0].trend_before == "up"
    assert all(e.kind == "bos" for e in bearish[1:])


def test_no_break_is_read_before_the_atr_exists():
    bars = session([1, 1, 1, -1, -1, -1, 1, 1, 1, 1, 1, 1, 1, 1])  # 14 bars
    _, swings, events, _ = _all(bars)
    assert swings and events == []


# ---- fair value gaps ----


def test_a_gap_up_between_bar_i_minus_1_and_i_plus_1():
    bars = [
        Bar(minute(0), 10.0, 10.5, 9.5, 10.2, 1.0),
        Bar(minute(1), 10.2, 12.0, 10.1, 11.9, 1.0),
        Bar(minute(2), 11.9, 12.4, 11.0, 12.2, 1.0),
        Bar(minute(3), 12.2, 12.3, 9.0, 9.5, 1.0),
    ]
    gaps = find_fvgs(bars)
    assert gaps[0].direction == 1 and (gaps[0].bottom, gaps[0].top) == (10.5, 11.0)
    assert gaps[0].known_at == 2


# ---- order blocks ----


def test_the_labelled_order_block_and_its_lifecycle():
    bars = session(LABELLED)
    atr, _, events, fvgs = _all(bars)

    at_formation = find_order_blocks(bars, events, atr, fvgs, upto=25)
    [block] = at_formation
    assert (block.direction, block.formed_at, block.origin_index, block.candle_index) == (
        1,
        25,
        22,
        21,
    )
    assert (block.bottom, block.top) == (99.75, 100.75)
    assert block.status == "fresh" and block.has_fvg is False

    assert find_order_blocks(bars, events, atr, fvgs, upto=27)[0].status == "tested"
    later = [b for b in find_order_blocks(bars, events, atr, fvgs) if b.direction == 1][0]
    assert (later.tested_at, later.mitigated_at, later.status) == (27, 30, "mitigated")


def test_no_block_without_a_displacement_of_one_atr():
    bars = session(LABELLED)
    atr, _, events, fvgs = _all(bars)
    assert find_order_blocks(bars, events, atr, fvgs, upto=25, displacement_atr=2.5) == []


def test_an_unmitigated_block_is_carried_into_the_next_session_flagged():
    bars = session(LABELLED)
    atr, _, events, fvgs = _all(bars)
    [block] = find_order_blocks(bars, events, atr, fvgs, upto=26)
    mitigated = [b for b in find_order_blocks(bars, events, atr, fvgs) if b.mitigated_at]
    assert mitigated  # the same block, closed through at bar 30

    today = session([1, 1, -1, -1, -1, -1, -1], start=102.0)
    carried = carry_over([block, *mitigated], today, upto=6)

    assert len(carried) == 1 and carried[0].prior_session
    assert carried[0].tested_at == 5  # today's bar 5 (101.5 -> 101) trades down to 100.75
    assert carried[0].mitigated_at is None


def test_advance_stops_at_mitigation():
    block = OrderBlock(1, 0, 0, 0, 99.0, 100.0, "bos", False)
    bars = session([-1, -1, -1, 1, 1, 1, 1], start=100.0)  # closes 99.5, 99.0, 98.5 ...
    moved = advance(block, bars, 0, 6)
    assert moved.mitigated_at == 2 and moved.status == "mitigated"


# ---- liquidity ----


def test_two_swing_highs_within_tau_are_equal_highs_three_apart_are_not():
    swings = [
        Swing(10, "high", 100.00, 13),
        Swing(20, "high", 100.08, 23),
        Swing(30, "high", 101.00, 33),
    ]
    [zone] = equal_levels(swings, tau=0.1)
    assert zone.kind == "equal_highs" and zone.side == "buy"
    assert zone.level == pytest.approx(100.04) and zone.members == (10, 20)
    assert zone.known_at == 23
    assert (zone.bottom, zone.top) == (pytest.approx(99.95), pytest.approx(100.13))


def test_a_poke_above_that_closes_back_inside_is_a_sweep():
    level = LiquidityLevel("prev_high", "buy", 100.0, 99.95, 100.05, -1)
    bars = [
        Bar(minute(0), 99.0, 99.5, 98.9, 99.4, 1.0),
        Bar(minute(1), 99.4, 100.4, 99.3, 100.3, 1.0),  # beyond, closes beyond
        Bar(minute(2), 100.3, 100.35, 99.6, 99.8, 1.0),  # back inside
    ]
    assert settle(level, bars, 1).status == "pending"
    swept = settle(level, bars, 2)
    assert (swept.status, swept.event_at) == ("swept", 2)


def test_three_closes_beyond_is_a_break():
    level = LiquidityLevel("prev_high", "buy", 100.0, 99.95, 100.05, -1)
    bars = [Bar(minute(i), 100.2, 100.6, 100.1, 100.4, 1.0) for i in range(3)]
    broken = settle(level, bars, 2)
    assert (broken.status, broken.event_at) == ("broken", 2)


def test_the_opening_range_is_known_at_the_0929_bar():
    bars = session([1] * 20)
    assert [r.kind for r in reference_levels(bars, 13, 0.1, prev_high=None, prev_low=None)] == []
    known = reference_levels(bars, 14, 0.1, prev_high=None, prev_low=None)
    assert [r.kind for r in known] == ["or_high", "or_low"]
    assert known[0].level == max(b.high for b in bars[:15])


# ---- support and resistance ----


def test_levels_merge_within_tau_and_the_nearest_two_each_side_are_kept():
    block = OrderBlock(1, 5, 4, 4, 98.0, 99.0, "bos", False)
    swings = [Swing(3, "high", 103.0, 6), Swing(8, "low", 97.0, 11)]
    reference = Reference(prev_high=103.02, prev_low=95.0, prev_close=101.0)
    points = candidates([block], [], swings, reference, vwap=100.5)
    levels = merge(points, tau=0.1)
    sr = support_resistance(100.0, levels)

    assert [lv.price for lv in sr.support] == [99.0, 98.0]
    assert sr.support[0].reasons == ("demand OB top",)
    assert [lv.price for lv in sr.resistance] == [100.5, 101.0]
    merged = [lv for lv in levels if "swing high" in lv.reasons][0]
    assert merged.price == pytest.approx(103.01)
    assert set(merged.reasons) == {"swing high", "prev session high"}


def test_a_mitigated_block_and_a_swept_level_are_not_levels():
    block = OrderBlock(1, 5, 4, 4, 98.0, 99.0, "bos", False, tested_at=6, mitigated_at=7)
    swept = LiquidityLevel("prev_high", "buy", 102.0, 101.9, 102.1, -1, status="swept")
    assert candidates([block], [swept], [], Reference(), None) == []


# ---- no look-ahead ----


@pytest.mark.parametrize("seed", [1, 2, 3, 7, 11])
def test_no_detector_uses_a_bar_after_t(seed):
    bars = random_session(seed, n=110)
    atr, swings, events, fvgs = _all(bars)
    vwap = vwap_series(bars)
    for t in range(len(bars)):
        cut = bars[: t + 1]
        c_atr, c_swings, c_events, c_fvgs = _all(cut)
        assert c_atr == atr[: t + 1], t
        assert vwap_series(cut) == vwap[: t + 1], t
        assert c_swings == known_at(swings, t), t
        assert c_events == events_known_at(events, t), t
        assert c_fvgs == [g for g in fvgs if g.known_at <= t], t
        assert find_order_blocks(cut, c_events, c_atr, c_fvgs) == find_order_blocks(
            bars, events, atr, fvgs, upto=t
        ), t
        assert liquidity_at(cut, c_swings, c_atr, t, prev_high=510.0, prev_low=490.0) == (
            liquidity_at(bars, swings, atr, t, prev_high=510.0, prev_low=490.0)
        ), t


def test_the_random_sessions_exercise_every_detector():
    """Guards the property test above against passing on sessions where nothing happens."""
    found = {"swings": 0, "events": 0, "blocks": 0, "fvgs": 0, "equal": 0}
    for seed in (1, 2, 3, 7, 11):
        bars = random_session(seed, n=110)
        atr, swings, events, fvgs = _all(bars)
        found["swings"] += len(swings)
        found["events"] += len(events)
        found["fvgs"] += len(fvgs)
        found["blocks"] += len(find_order_blocks(bars, events, atr, fvgs))
        found["equal"] += len(equal_levels(swings, tau=0.1 * (atr[-1] or 0)))
    assert all(count > 0 for count in found.values()), found


def test_the_fixture_minutes_are_ist_from_0915():
    assert minute(0).isoformat() == "2026-12-04T09:15:00+05:30"
    assert isinstance(minute(374), datetime)
