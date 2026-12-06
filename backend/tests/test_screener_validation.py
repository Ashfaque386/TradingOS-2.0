"""The Screener's validation harness (phase g4, gap V1): the pure measurements
(src.engine.screener.validation), the replay and report (src.orchestration.screener_validation)
and the script (scripts/validate_screener.py).

What it must get right: a planted signal shows a positive rank IC and noise shows about zero; the
score at a minute never sees a later bar; the same seed gives the same result, in one process or
several; the baselines are the ones the live job used when the session kept them, and rebuilt the
same way when it did not; and the report says what it could not measure. All data here is made up.
"""

import json
import random
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts import validate_screener as script
from src.engine.screener import validation as v
from src.engine.screener.analyze import Baselines, analyze
from src.engine.screener.bar_builder import IST
from src.engine.screener.bars import Bar
from src.engine.screener.baselines import DailyBar
from src.engine.screener.liquidity import LiquidityLevel
from src.engine.screener.order_blocks import OrderBlock
from src.engine.screener.params import WARM_UP_BARS
from src.orchestration import screener_validation as sv
from src.orchestration.screener_minute import Member, ScreenerStore
from tests.screener_fixtures import minute
from tests.test_screener_backfill import HistoryReader

D0 = date(2026, 11, 2)  # a Monday


# ---- made-up sessions ----


def drifting(rng: random.Random, day: date, drift: float, n: int = 150) -> list[Bar]:
    """A session whose closes drift by `drift` a minute plus noise, so the direction the score
    reads from the past carries on into the next half hour when the drift is real."""
    bars, price = [], 100.0
    for i in range(n):
        close = price * (1 + drift + rng.gauss(0, 0.0008))
        high = max(price, close) * (1 + abs(rng.gauss(0, 0.0004)))
        low = min(price, close) * (1 - abs(rng.gauss(0, 0.0004)))
        bars.append(Bar(minute(i, day), price, high, low, close, 1000 + 500 * rng.random()))
        price = close
    return bars


def flat_daily() -> list[DailyBar]:
    """30 daily candles with a true range of 8: a daily ATR of 8 for every made-up stock."""
    return [
        DailyBar(date(2026, 9, 15) + timedelta(days=i), 100, 104, 96, 100, 1e5) for i in range(30)
    ]


def planted_store(root: Path, *, seed: int = 2, days: int = 4, stocks: int = 20) -> ScreenerStore:
    rng = random.Random(seed)
    store = ScreenerStore(root)
    for k in range(days):
        day = D0 + timedelta(days=k)
        bars = {
            f"S{s:02d}": drifting(rng, day, rng.choice((-1, 1)) * rng.uniform(0.00005, 0.0004))
            for s in range(stocks)
        }
        store.save_session(day, bars, {}, {}, None, backfilled=True)
    for s in range(stocks):
        sv.write_daily(store, f"S{s:02d}", flat_daily())
    return store


def observation(day: date, t: int, score: float, fwd: float, **kw: Any) -> v.Observation:
    return v.Observation(
        day=day,
        symbol=kw.get("symbol", "X"),
        t=t,
        state=kw.get("state", "scored"),
        direction=kw.get("direction", 1),
        score=round(score),
        components=kw.get("components", (None, score / 100, None, None, None)),
        efficiency_ratio=kw.get("er", 0.5),
        forward=(fwd, fwd),
    )


def cross_sections(rng: random.Random, days: int, signal: float) -> list[v.Observation]:
    """`days` days of 20 minutes x 30 stocks; the score is `signal` x the forward return plus
    noise (0: pure noise)."""
    out = []
    for k in range(days):
        day = D0 + timedelta(days=k)
        for t in range(20):
            for s in range(30):
                fwd = rng.gauss(0, 1)
                score = 50 + 10 * (signal * fwd + rng.gauss(0, 1))
                out.append(observation(day, t, score, fwd, symbol=f"S{s}"))
    return out


# ---- forward returns and ranks ----


def test_the_forward_return_is_read_h_minutes_on_in_daily_atrs_and_never_past_the_session():
    bars = [Bar(minute(i), 100 + i, 101 + i, 99 + i, 100 + i, 1) for i in range(40)]
    assert v.forward_return(bars, 10, 15, 5.0) == pytest.approx(15 / 5)
    assert v.forward_return(bars, 10, 15, None) is None  # no daily ATR, no unit
    assert v.forward_return(bars, 30, 15, 5.0) is None  # the bars stop before then (halted)
    gappy = bars[:12] + bars[20:]  # no trade from minute 12 to 19
    assert v.forward_return(gappy, 10, 5, 2.0) == pytest.approx((111 - 110) / 2)  # last price
    late = [
        Bar(datetime.combine(D0, time(15, 20), IST) + timedelta(minutes=i), 1, 1, 1, 1, 1)
        for i in range(10)
    ]
    assert v.forward_return(late, 0, 15, 1.0) is None  # 15:35 is after the session


def test_spearman_uses_average_ranks_and_needs_variation():
    assert v.average_ranks([3.0, 1.0, 3.0, 2.0]) == [3.5, 1.0, 3.5, 2.0]
    assert v.spearman([1, 2, 3, 4], [10, 20, 30, 40]) == pytest.approx(1.0)
    assert v.spearman([1, 2, 3, 4], [4, 3, 2, 1]) == pytest.approx(-1.0)
    assert v.spearman([1, 1, 1], [1, 2, 3]) is None
    assert v.spearman([1, 2], [1, 2]) is None
    with pytest.raises(ValueError):
        v.spearman([1, 2, 3], [1, 2])


def test_a_planted_signal_shows_a_positive_ic_and_noise_about_zero():
    rng = random.Random(7)
    signal = v.IcSummary.of(v.daily_ics(cross_sections(rng, 30, 1.0), v.total_score, 15).values())
    noise = v.IcSummary.of(v.daily_ics(cross_sections(rng, 30, 0.0), v.total_score, 15).values())
    assert signal.days == 30 and signal.mean is not None and signal.mean > 0.5
    assert signal.t_stat is not None and signal.t_stat > 10 and signal.positive_share == 1.0
    assert noise.mean is not None and abs(noise.mean) < 0.05
    assert noise.t_stat is not None and abs(noise.t_stat) < 3


def test_only_ranked_stocks_in_minutes_with_enough_of_them_count():
    obs = [observation(D0, 0, s, s) for s in range(9)]  # 9 stocks: below the cross-section
    obs += [observation(D0, 1, s, s, state="choppy") for s in range(12)]  # not ranked
    obs += [observation(D0, 2, s, -s, direction=-1) for s in range(12)]  # signed by d: +
    assert v.daily_ics(obs, v.total_score, 15) == {D0: pytest.approx(1.0)}
    assert v.daily_ics(obs, v.component("momentum"), 30) == {D0: pytest.approx(1.0)}
    assert v.daily_ics(obs, v.component("oi"), 15) == {}  # never computed


def test_the_ic_summary_months_and_split():
    assert v.IcSummary.of([]).days == 0
    one = v.IcSummary.of([0.2])
    assert one.mean == 0.2 and one.t_stat is None and one.positive_share == 1.0
    flat = v.IcSummary.of([0.1, 0.1])
    assert flat.t_stat is None  # no spread: no t
    s = v.IcSummary.of([0.1, 0.3])
    assert s.t_stat == pytest.approx(0.2 / (s.sd / 2**0.5))
    months = v.by_month({date(2026, 10, 30): 0.1, date(2026, 11, 2): 0.3, date(2026, 11, 3): 0.1})
    assert list(months) == ["2026-10", "2026-11"] and months["2026-11"].days == 2
    days = [D0 + timedelta(days=i) for i in range(60)]
    train, test = v.split_days(reversed(days))
    assert len(train) == 40 and len(test) == 20 and max(train) < min(test)


def test_wilson_intervals_and_direction_hits():
    assert v.Rate(0, 0).value is None and v.Rate(0, 0).interval is None
    low, high = v.Rate(5, 10).interval or (0, 0)
    assert low == pytest.approx(0.2366, abs=1e-4) and high == pytest.approx(0.7634, abs=1e-4)
    assert v.Rate(10, 10).interval == (pytest.approx(0.7225, abs=1e-4), 1.0)
    obs = [observation(D0, 0, 50, f) for f in (1.0, 2.0, -1.0, 0.0)]
    obs.append(observation(D0, 0, 50, 1.0, state="choppy"))
    assert v.direction_hits(obs, 15) == v.Rate(2, 3)  # the flat one went neither way


# ---- the chop gate ----


def test_the_gate_is_tuned_to_the_threshold_that_separates_follow_through():
    # below an efficiency ratio of 0.2 the direction reverses, above it it carries on
    obs = [
        observation(
            D0, i, 50, (1.0 if er >= 0.2 else -1.0), er=er, state="choppy" if er < 0.3 else "scored"
        )
        for i, er in enumerate([0.05, 0.1, 0.15] * 10 + [0.2, 0.3, 0.4, 0.5, 0.6] * 10)
    ]
    obs.append(observation(D0, 99, 50, 1.0, direction=0))  # no direction: not in the gate's stocks
    obs.append(observation(D0, 98, 50, 1.0, state="warming_up"))
    rows = v.gate_rows(obs, 15)
    by = {r.threshold: r for r in rows}
    assert by[0.2].kept == 50 and by[0.2].dropped == 30 and by[0.2].spread == pytest.approx(2.0)
    assert by[0.3].spread is not None and by[0.3].spread < 2.0  # drops some that carried on
    assert v.tune_gate(rows) == 0.2
    # a threshold leaving almost nobody on one side does not qualify
    assert v.tune_gate([v.GateRow(0.5, 1, 99, 3.0, 0.0, 1, 1)]) is None
    assert v.tune_gate([]) is None


# ---- event studies ----


def bar(i: int, o: float, h: float, low: float, c: float) -> Bar:
    return Bar(minute(i), o, h, low, c, 1)


def test_a_race_is_won_by_whichever_side_is_reached_first_and_a_bar_doing_both_misses():
    bars = [bar(0, 100, 100, 100, 100), bar(1, 100, 100.6, 99.9, 100.5), bar(2, 100, 101, 98, 100)]
    assert v.race(bars, 1, 1, 100.5, 99.0) == "hit"
    assert v.race(bars, 2, 1, 100.5, 99.0) == "miss"  # both in one bar: the cautious reading
    assert v.race(bars, 1, -1, 97.0, 101.0) == "open"
    assert v.race(bars, 2, -1, 98.0, 102.0) == "hit"


def test_an_order_blocks_first_test_is_raced_against_two_baselines_reproducibly():
    bars = [bar(i, 100, 100.2, 99.8, 100) for i in range(20)]
    bars[16] = bar(16, 100.2, 100.3, 99.9, 100.0)  # trades into the block's top: the first test
    bars[17] = bar(17, 100.0, 100.6, 99.9, 100.5)  # half an ATR up: a hit
    atr = [None] * 14 + [1.0] * 6
    block = OrderBlock(1, 10, 9, 9, 99.0, 100.0, "bos", False, tested_at=16)
    untested = replace(block, tested_at=None)
    events = v.order_block_events(D0, "X", bars, atr, [block, untested], random.Random(1), draws=5)
    [event] = events
    assert (event.kind, event.index, event.direction, event.outcome) == (
        "order_block",
        16,
        1,
        "hit",
    )
    assert len(event.same_time) == 5 and len(event.random_time) == 5
    again = v.order_block_events(D0, "X", bars, atr, [block], random.Random(1), draws=5)
    assert again == events
    summary = v.summarize_events(events)
    assert summary.events == 1 and summary.rate == v.Rate(1, 1) and summary.unresolved == 0
    # without a 1-minute ATR at the test, or a test on the last bar, there is no race
    assert v.order_block_events(D0, "X", bars, [None] * 20, [block], random.Random(1)) == []
    late = replace(block, tested_at=19)
    assert v.order_block_events(D0, "X", bars, atr, [late], random.Random(1)) == []


def test_a_sweep_is_raced_from_the_close_back_inside_with_its_extreme_as_the_stop():
    bars = [bar(i, 100, 100.2, 99.8, 100) for i in range(20)]
    bars[15] = bar(15, 100.0, 101.4, 99.9, 100.1)  # pokes above 101 ...
    bars[16] = bar(16, 100.1, 100.4, 100.0, 100.2)  # ... and closes back inside: swept at 16
    bars[17] = bar(17, 100.2, 100.3, 99.6, 99.7)  # half an ATR down: the reversal
    atr = [None] * 14 + [1.0] * 6
    level = LiquidityLevel(
        "prev_high", "buy", 101.0, 100.95, 101.05, -1, status="swept", event_at=16
    )
    broken = replace(level, kind="or_high", status="broken", event_at=17)
    [event] = v.sweep_events(D0, "X", bars, atr, [level, broken], random.Random(3), draws=4)
    assert (event.kind, event.index, event.direction, event.outcome) == ("sweep", 16, -1, "hit")
    assert event.same_time == () and len(event.random_time) == 4
    counts = v.level_counts([level, broken, replace(level, kind="or_high", status="untouched")])
    assert counts == {"or_high": {"broken": 1, "untouched": 1}, "prev_high": {"swept": 1}}


# ---- the replay ----


def test_the_replay_scores_each_minute_from_the_bars_up_to_it_and_nothing_later(tmp_path):
    store = planted_store(tmp_path, days=1, stocks=2)
    _, [history, _] = sv.load_histories(store)
    result = sv.replay_symbol(history, every=7)
    bars = history.bars[0]
    baselines, source = sv.baselines_for(history, 0, [])
    assert source == "daily candles" and baselines.daily_atr == pytest.approx(8.0)
    # a different future changes no score: only the forward returns
    changed = list(bars)
    cut = 60
    changed[cut + 1 :] = [
        replace(b, close=b.open, high=b.open + 5, low=b.open - 5) for b in bars[cut + 1 :]
    ]
    other = sv.replay_symbol(replace(history, bars=(tuple(changed),)), every=7)
    for a, b in zip(result.observations, other.observations, strict=True):
        assert a.t == b.t
        if a.t <= cut:
            assert (a.state, a.score, a.components) == (b.state, b.score, b.components)
    first = result.observations[0]
    assert first.t == WARM_UP_BARS - 1 and first.state != "warming_up"
    probe = next(o for o in result.observations if o.t == 56)
    expected = analyze(bars[:57], baselines).result
    assert (probe.state, probe.score, probe.direction) == (
        expected.state,
        expected.score,
        expected.direction,
    )
    assert probe.forward[0] == pytest.approx(v.forward_return(bars, 56, 15, 8.0))
    assert result.observations[-1].t == len(bars) - 1  # the last bar is always analysed


def test_planted_sessions_replay_to_a_positive_ic_and_shuffled_returns_to_none(tmp_path):
    store = planted_store(tmp_path)
    sessions, histories = sv.load_histories(store)
    assert len(sessions) == 4 and {s.kind for s in sessions} == {"backfilled"}
    result = sv.replay(histories, every=5)
    assert result.sources == {"daily candles": 80}
    findings = sv.analyse(result)
    for h in v.HORIZONS:
        assert (findings.ic[("score", h)].mean or 0) > 0.1
        assert (findings.ic[("momentum", h)].mean or 0) > 0.1
    # the same minutes with each stock's forward returns dealt to another stock: no signal left
    rng = random.Random(5)
    by_minute: dict[tuple[date, int], list[v.Observation]] = {}
    for o in result.observations:
        by_minute.setdefault((o.day, o.t), []).append(o)
    shuffled = []
    for group in by_minute.values():
        forwards = [o.forward for o in group]
        rng.shuffle(forwards)
        shuffled += [replace(o, forward=f) for o, f in zip(group, forwards, strict=True)]
    noise = v.IcSummary.of(v.daily_ics(shuffled, v.total_score, 30).values())
    assert noise.mean is not None and abs(noise.mean) < 0.1


def test_the_same_seed_gives_the_same_result_in_one_process_or_two(tmp_path):
    _, histories = sv.load_histories(planted_store(tmp_path, days=2, stocks=3))
    one = sv.replay(histories, every=10, seed=11)
    two = sv.replay(histories, every=10, seed=11, workers=2)
    assert one.observations == two.observations and one.events == two.events
    assert one.events, "the made-up sessions should hold some blocks or sweeps"
    other = sv.replay(histories, every=10, seed=12)
    assert [e.random_time for e in other.events] != [e.random_time for e in one.events]
    with pytest.raises(ValueError):
        sv.replay(histories, every=0)


def _history(days: list[date], bars: list[list[Bar]], **kw: Any) -> sv.SymbolHistory:
    return sv.SymbolHistory(
        "X",
        tuple(days),
        tuple(tuple(b) for b in bars),
        kw.get("kept", tuple(None for _ in days)),
        kw.get("oi", tuple(None for _ in days)),
        kw.get("daily", ()),
    )


def test_baselines_are_the_kept_ones_or_rebuilt_as_the_live_job_builds_them():
    days = [D0 + timedelta(days=i) for i in range(22)]
    sessions = [drifting(random.Random(i), d, 0.0, n=375) for i, d in enumerate(days)]
    kept = Baselines(daily_atr=3.0, prev_close=99.0)
    oi = tuple(1_000_000.0 + 10_000 * (i % 4) for i in range(22))
    history = _history(days, sessions, kept=(kept,) + (None,) * 21, oi=oi)
    assert sv.baselines_for(history, 0, []) == (kept, "kept")
    early, source = sv.baselines_for(history, 5, [])
    assert source == "no daily ATR" and early.volume_curve == ()  # 5 sessions: too few for either
    block = OrderBlock(1, 10, 9, 9, 99.0, 100.0, "bos", False)
    late, source = sv.baselines_for(history, 21, [block])
    assert source == "derived" and late.daily_atr is not None
    assert late.prev_close == sessions[20][-1].close  # the last minute's close of the day before
    assert len(late.volume_curve) == 375 and late.prior_blocks == (block,)
    assert late.oi_prev_close == oi[20] and late.oi_median_abs_change is not None
    # downloaded daily candles come first
    candles, source = sv.baselines_for(replace(history, daily=tuple(flat_daily())), 5, [])
    assert source == "daily candles" and candles.daily_atr == pytest.approx(8.0)
    assert sv.derived_daily(days[0], sessions[0]).volume == pytest.approx(
        sum(b.volume for b in sessions[0])
    )


def test_the_oi_seen_at_each_minute_is_replayed_when_the_session_kept_it(tmp_path):
    rng = random.Random(4)
    store = ScreenerStore(tmp_path)
    days = [D0 + timedelta(days=i) for i in range(32) if (D0 + timedelta(days=i)).weekday() < 5]
    for k, day in enumerate(days):
        bars = drifting(rng, day, 0.0003)
        if k == len(days) - 1:  # the last session was kept live: its bars carry the futures OI
            bars = [replace(b, oi=2_000_000.0 + 1000 * i) for i, b in enumerate(bars)]
        store.save_session(day, {"X": bars}, {"X": 1_900_000.0 + 7_000 * (k % 5)}, {}, None)
    sv.write_daily(store, "X", flat_daily())
    sessions, [history] = sv.load_histories(store)
    assert [s.minute_oi for s in sessions].count(True) == 1 and sessions[0].kind == "kept"
    result = sv.replay_symbol(history, every=5)
    last = [o for o in result.observations if o.day == days[-1]]
    assert result.oi_minutes == len(last)
    oi = v.COMPONENTS.index("oi")
    assert any(o.components[oi] is not None for o in last if o.state == "scored")
    assert all(o.components[oi] is None for o in result.observations if o.day != days[-1])


def test_histories_cover_the_chosen_sessions_and_a_stock_missing_a_day_gets_no_bars(tmp_path):
    store = ScreenerStore(tmp_path)
    for k in range(3):
        day = D0 + timedelta(days=k)
        bars = {"A": drifting(random.Random(k), day, 0.0, n=20)}
        if k != 1:
            bars["B"] = drifting(random.Random(k + 9), day, 0.0, n=20)
        store.save_session(day, bars, {}, {}, None, recovered=k == 2)
    sessions, histories = sv.load_histories(store, since=D0 + timedelta(days=1))
    assert [(s.day, s.kind, s.symbols) for s in sessions] == [
        (D0 + timedelta(days=1), "kept", 1),
        (D0 + timedelta(days=2), "recovered", 2),
    ]
    b = next(h for h in histories if h.symbol == "B")
    assert len(b.bars[0]) == 0 and len(b.bars[1]) == 20
    assert sv.replay_symbol(b).sources == {"no daily ATR": 1}
    assert sv.scored_minutes(0, 5) == [] and sv.scored_minutes(3, 5) == [2]
    assert sv.scored_minutes(30, 5) == [14, 19, 24, 29]
    assert sv.read_daily(store, "NONE") == ()


# ---- the report ----

GENERATED = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)


def test_the_report_says_when_there_is_nothing_to_replay():
    text = sv.render_report(
        [], sv.ReplayResult(), store="x", every=5, seed=1, generated_at=GENERATED
    )
    assert "## Not run yet" in text and "download --sessions 60" in text
    assert "investment advice" in text


def test_the_report_has_every_section_and_says_what_it_could_not_measure(tmp_path):
    store = planted_store(tmp_path)
    sessions, histories = sv.load_histories(store)
    result = sv.replay(histories, every=5)
    text = sv.render_report(
        sessions, result, store=str(store.root), every=5, seed=9, generated_at=GENERATED
    )
    for heading in (
        "## The run",
        "## 1. Rank IC",
        "## 2. Chop gate",
        "## 3. Event studies",
        "## 4. What this",
    ):
        assert heading in text
    assert "**Only 4 sessions**" in text and "**The OI input is not measured:**" in text
    assert "| Total score | 15 min | 4 |" in text and "| OI | 30 min | 0 |" in text
    assert "80 daily candles" in text and "| Seed (baselines of the event studies) | 9 |" in text
    assert "2026-11 | 15 min | 4 |" in text
    out = tmp_path / "docs" / "v.md"
    sv.write_report(out, text)
    assert out.read_text().endswith("\n")
    lines = sv.summary_lines(result)
    assert lines[0].startswith("total score, 15 min: mean IC") and "order blocks" in lines[-1]


# ---- the download ----


async def test_the_download_fills_its_own_store_with_sessions_and_daily_candles(tmp_path):
    store = ScreenerStore(tmp_path / "validation")
    reader = HistoryReader(far_listed=None)
    members = [Member("AAA", "Autos", ()), Member("BBB", "Banks", ())]
    day = date(2026, 12, 4)
    summary = await sv.download_sessions(reader, members, store, day, sessions=25)
    assert summary == sv.DownloadSummary(25, 2)
    sessions, histories = sv.load_histories(store)
    assert len(sessions) == 25 and {s.kind for s in sessions} == {"backfilled"}
    assert histories[0].daily and histories[0].daily[-1].day < day
    # a second download writes no session again, and refreshes the daily candles
    again = await sv.download_sessions(reader, members, store, day, sessions=25)
    assert again == sv.DownloadSummary(0, 2)
    failing = HistoryReader(far_listed=None, fail=frozenset({"BBB"}))
    assert (await sv.download_sessions(failing, members, store, day, sessions=25)).daily_files == 1


# ---- the script ----


def test_the_script_replays_a_store_into_a_report(tmp_path, capsys):
    planted_store(tmp_path / "store", days=2, stocks=12)
    out = tmp_path / "report.md"
    code = script.main(
        [
            "replay",
            "--store",
            str(tmp_path / "store"),
            "--out",
            str(out),
            "--every",
            "10",
            "--workers",
            "1",
        ]
    )
    assert code == 0 and "## 1. Rank IC" in out.read_text()
    printed = capsys.readouterr().out
    assert "2 sessions, 12 stocks" in printed and "total score, 15 min" in printed


def test_the_script_downloads_nothing_without_a_usable_broker(tmp_path, monkeypatch, capsys):
    from src.orchestration import screener_minute

    monkeypatch.setattr(
        screener_minute,
        "broker_readiness",
        lambda: screener_minute.Readiness("no_broker", "No broker connected."),
    )
    assert script.main(["download", "--store", str(tmp_path)]) == 1
    assert "No broker connected." in capsys.readouterr().err
    assert not (tmp_path / "sessions").exists()
    assert script.validation_store().root.name == "screener-validation"


def test_the_report_file_in_the_repository_is_the_not_run_yet_one_or_a_real_run():
    """docs/screener-validation.md is written only by the script: either the empty-store report,
    or a run over kept sessions (which names its store and seed). Never made-up numbers."""
    text = script.DEFAULT_REPORT.read_text(encoding="utf-8")
    assert text.startswith("# Screener validation")
    assert "## Not run yet" in text or "| Seed (baselines of the event studies) |" in text


def test_daily_candles_round_trip(tmp_path):
    store = ScreenerStore(tmp_path)
    sv.write_daily(store, "X", flat_daily()[:2])
    assert sv.read_daily(store, "X") == tuple(flat_daily()[:2])
    assert json.loads((tmp_path / "daily" / "X.json").read_text())[0][0] == "2026-09-15"
