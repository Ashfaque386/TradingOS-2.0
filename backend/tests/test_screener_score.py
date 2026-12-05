"""The strength score, the boards and the overview (docs/orderblock-analysis.md 2.7-2.10), and
`analyze`, which runs every detector and the score for one symbol at its last bar."""

import random
from dataclasses import replace

import pytest

from src.engine.screener.analyze import Baselines, analyze, relative_volume
from src.engine.screener.levels import Reference
from src.engine.screener.overview import breadth, overview_point, sector_view
from src.engine.screener.ranking import rank_boards
from src.engine.screener.score import (
    ScoreInputs,
    ScoreResult,
    oi_component,
    regime,
    score,
)
from tests.screener_fixtures import (
    chop_steps,
    random_session,
    session,
    strong_down_steps,
    strong_up_steps,
    trend_up_steps,
)

# A clean bullish case with every component computable.
BASE = ScoreInputs(
    bars_seen=60,
    close=105.0,
    session_open=100.0,
    day_high=106.0,
    day_low=99.0,
    vwap=103.0,
    efficiency_ratio=0.6,
    last_event_direction=1,
    daily_atr=5.0,
    rvol=1.5,
    oi_now=1_050_000.0,
    oi_prev_close=1_000_000.0,
    oi_median_abs_change=0.05,
)


# ---- the gates ----


def test_before_0930_every_score_is_null_warming_up():
    result = score(replace(BASE, bars_seen=14))
    assert (result.state, result.score) == ("warming_up", None)
    assert score(replace(BASE, bars_seen=15)).state == "scored"


@pytest.mark.parametrize(
    "change",
    [
        {"last_event_direction": 0},
        {"vwap": None},
        {"close": 102.0},  # a bullish event but below VWAP
        {"last_event_direction": -1},  # a bearish event but above VWAP
    ],
)
def test_without_a_clear_direction_the_score_is_zero(change):
    result = score(replace(BASE, **change))
    assert (result.state, result.score, result.direction) == ("no_direction", 0, 0)
    assert result.reason == "no clear direction"


def test_a_choppy_session_scores_zero():
    result = score(replace(BASE, efficiency_ratio=0.29))
    assert (result.state, result.score) == ("choppy", 0)
    assert score(replace(BASE, efficiency_ratio=0.30)).state == "scored"


def test_a_missing_component_is_left_out_and_named():
    result = score(replace(BASE, oi_now=None))
    assert result.state == "scored" and result.score is not None
    assert result.missing == ("OI",) and result.reason == "partial: no OI"
    assert result.components["oi"] is None


def test_with_fewer_than_three_components_the_score_is_null_not_zero():
    # no OI, no daily ATR (momentum and volatility), no RVOL: price action alone
    result = score(replace(BASE, oi_now=None, daily_atr=None, rvol=None))
    assert (result.state, result.score) == ("insufficient_data", None)
    assert set(result.missing) == {"OI", "momentum", "volume", "volatility"}
    assert result.reason.startswith("insufficient data: ")


# ---- the components and the total ----


def test_the_worked_example():
    # OI +5% against a usual 5%: 0.05 / 0.10 = 0.5; momentum (105 - 103) / 5 / 0.5 = 0.8;
    # price action 0.5 + 0.5 x 6/7; volume (1.5 - 1) / 1 = 0.5; regime R = 7/5 = 1.4 -> 1.0
    result = score(BASE)
    expected = {
        "oi": 0.5,
        "momentum": 0.8,
        "price_action": 0.5 + 0.5 * 6 / 7,
        "volume": 0.5,
        "volatility": 1.0,
    }
    assert result.components == pytest.approx(expected)
    total = 0.25 * 0.5 + 0.25 * 0.8 + 0.20 * expected["price_action"] + 0.15 * 0.5 + 0.15 * 1.0
    assert result.score == round(100 * total)


def test_falling_oi_counts_for_less_than_a_build_up():
    up = oi_component(replace(BASE, oi_now=1_050_000.0))
    down = oi_component(replace(BASE, oi_now=950_000.0))
    assert up == pytest.approx(0.5) and down == pytest.approx(0.4 * 0.5)
    assert oi_component(replace(BASE, oi_prev_close=0.0)) is None


@pytest.mark.parametrize(
    ("r", "value"),
    [(0.5, 0.0), (0.75, 0.5), (1.0, 1.0), (2.0, 1.0), (2.5, 0.5), (3.0, 0.0), (4.0, 0.0)],
)
def test_the_volatility_regime_trapezoid(r, value):
    assert regime(r) == pytest.approx(value)


@pytest.mark.parametrize(
    ("field", "values"),
    [
        ("oi_now", [1_000_000.0, 1_020_000.0, 1_060_000.0, 1_200_000.0]),
        ("rvol", [0.5, 1.0, 1.4, 1.9, 3.0]),
        ("close", [103.5, 104.0, 104.5, 105.5]),  # further above VWAP and higher in the range
    ],
)
def test_the_score_never_falls_as_a_component_improves(field, values):
    scores = [score(replace(BASE, **{field: v})).score for v in values]
    assert scores == sorted(scores), scores


def test_a_bearish_case_mirrors_a_bullish_one():
    bearish = replace(
        BASE,
        close=95.0,
        session_open=100.0,
        day_high=101.0,
        day_low=94.0,
        vwap=97.0,
        last_event_direction=-1,
    )
    result = score(bearish)
    assert result.direction == -1
    assert result.score == score(BASE).score


def test_every_score_is_null_or_between_0_and_100():
    rng = random.Random(5)
    for _ in range(2000):
        low = rng.uniform(50, 150)
        high = low + rng.uniform(0, 20)
        inputs = ScoreInputs(
            bars_seen=rng.randint(0, 375),
            close=rng.uniform(low, high),
            session_open=rng.uniform(low, high),
            day_high=high,
            day_low=low,
            vwap=rng.choice([None, rng.uniform(low, high)]),
            efficiency_ratio=rng.choice([None, rng.random()]),
            last_event_direction=rng.choice([-1, 0, 1]),
            daily_atr=rng.choice([None, 0.0, rng.uniform(0.1, 10)]),
            rvol=rng.choice([None, rng.uniform(0, 5)]),
            oi_now=rng.choice([None, rng.uniform(0, 2e6)]),
            oi_prev_close=rng.choice([None, 0.0, rng.uniform(1, 2e6)]),
            oi_median_abs_change=rng.choice([None, rng.uniform(0.001, 0.2)]),
        )
        result = score(inputs)
        assert result.score is None or 0 <= result.score <= 100
        assert all(v is None or 0 <= v <= 1 for v in result.components.values())


# ---- the boards ----


def _scored(score_: int, direction: int = 1, *, oi=None, rvol=None, er=0.5) -> ScoreResult:
    return ScoreResult("scored", score_, direction, {"oi": oi}, (), er, rvol)


def test_boards_sort_by_score_then_oi_rvol_er_and_symbol():
    results = {
        "D": _scored(70, oi=0.5, rvol=1.2),
        "C": _scored(70, oi=0.5, rvol=1.5),
        "B": _scored(70, oi=0.9),
        "A": _scored(80),
        "E": _scored(70, oi=0.5, rvol=1.2, er=0.9),
        "F": _scored(70, oi=0.5, rvol=1.2),  # ties D on everything but the symbol
        "Z": _scored(60, -1),
    }
    boards = rank_boards(results)
    assert [r.symbol for r in boards.bullish] == ["A", "B", "C", "E", "D", "F"]
    assert [r.symbol for r in boards.bearish] == ["Z"]
    assert rank_boards(dict(reversed(list(results.items())))) == boards  # order-independent


def test_boards_keep_the_top_n_and_say_why_others_are_off():
    results = {f"S{i:02d}": _scored(90 - i) for i in range(25)}
    results["CHOP"] = ScoreResult("choppy", 0, 1)
    results["WARM"] = ScoreResult("warming_up", None, 0)
    results["FLAT"] = ScoreResult("no_direction", 0, 0)
    boards = rank_boards(results, excluded={"OLD": "stale quote"})

    assert len(boards.bullish) == 20 and boards.bullish[0].symbol == "S00"
    assert boards.off_board["S21"] == "below the bullish top 20"
    assert boards.off_board["CHOP"] == "choppy"
    assert boards.off_board["WARM"].startswith("warming up")
    assert boards.off_board["FLAT"] == "no clear direction"
    assert boards.off_board["OLD"] == "stale quote"


def test_each_row_carries_its_rank_a_minute_ago():
    before = rank_boards({"A": _scored(80), "B": _scored(70)})
    now = rank_boards({"A": _scored(60), "B": _scored(75), "C": _scored(90)}, previous=before)
    assert [(r.symbol, r.rank, r.previous_rank) for r in now.bullish] == [
        ("C", 1, None),
        ("B", 2, 2),
        ("A", 3, 1),
    ]


# ---- the overview ----


def test_an_overview_point_is_the_move_in_atrs_and_the_signed_strength():
    p = overview_point(
        "X", "IT", close=110.0, prev_close=100.0, daily_atr=5.0, direction=-1, score=40, rvol=1.2
    )
    assert (p.x, p.y, p.change) == (2.0, -40, 1)
    q = overview_point(
        "Y", None, close=100.0, prev_close=None, daily_atr=None, direction=1, score=None, rvol=None
    )
    assert (q.x, q.y, q.change) == (None, None, 0)


def test_sectors_need_three_members_and_lead_and_lag_by_the_median():
    def p(symbol, sector, move, up):
        return overview_point(
            symbol,
            sector,
            close=100.0 + move,
            prev_close=100.0,
            daily_atr=1.0,
            direction=1 if up else -1,
            score=50,
            rvol=1.0,
        )

    points = [
        *(p(f"A{i}", "Autos", m, m > 0) for i, m in enumerate([1.0, 2.0, 30.0])),
        *(p(f"B{i}", "Banks", m, m > 0) for i, m in enumerate([-1.0, -2.0, -3.0])),
        *(p(f"C{i}", "Cement", m, m > 0) for i, m in enumerate([0.5, 0.6, 0.7])),
        *(p(f"D{i}", "Drugs", m, m > 0) for i, m in enumerate([-0.1, 0.1, -0.2])),
        p("E0", "Energy", 5.0, True),
        p("U0", None, 9.0, True),
    ]
    view = sector_view(points)
    rows = {r.sector: r for r in view.rows}
    assert rows["Autos"].median_move == 2.0  # the 30-ATR outlier does not carry it
    assert rows["Energy"].median_move is None and rows["Energy"].members == 1
    assert "None" not in rows
    assert view.leading == ("Autos", "Cement") and view.lagging == ("Banks", "Drugs")
    assert breadth(points).advancers == 9


# ---- analyze ----


def test_analyze_scores_a_clean_uptrend_bullish_and_a_downtrend_bearish():
    curve = tuple(1000.0 * (i + 1) for i in range(375))
    baselines = Baselines(daily_atr=6.0, prev_close=99.0, volume_curve=curve)

    up = analyze(session(strong_up_steps()), baselines)
    down = analyze(session(strong_down_steps()), baselines)
    chop = analyze(session(chop_steps()), baselines)
    zigzag = analyze(session(trend_up_steps()), baselines)

    assert up.result.state == "scored" and up.result.direction == 1 and up.result.score
    assert down.result.state == "scored" and down.result.direction == -1
    assert chop.result.state in ("choppy", "no_direction") and chop.result.score == 0
    assert up.result.missing == ("OI",)  # no futures OI was given
    # a 4-up/3-down zigzag breaks structure upward but wastes most of its path: choppy, 0
    assert zigzag.events and zigzag.result.state == "choppy" and zigzag.result.score == 0


def test_analyze_reports_levels_and_relative_volume():
    bars = random_session(3, n=90)
    baselines = Baselines(
        daily_atr=8.0,
        reference=Reference(prev_high=520.0, prev_low=480.0, prev_close=500.0),
        volume_curve=tuple(2600.0 * (i + 1) for i in range(375)),
    )
    result = analyze(bars, baselines, oi_now=None)
    assert result.t == 89 and result.last_price == bars[-1].close
    assert all(lv.price < result.last_price for lv in result.levels.support)
    assert all(lv.price > result.last_price for lv in result.levels.resistance)
    assert relative_volume(bars, baselines.volume_curve) == pytest.approx(
        sum(b.volume for b in bars) / (2600.0 * 90)
    )
    assert relative_volume(bars, ()) is None


def test_analyze_needs_a_bar():
    with pytest.raises(ValueError):
        analyze([], Baselines())
