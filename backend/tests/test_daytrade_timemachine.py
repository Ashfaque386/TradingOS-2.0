"""The Time Machine: first the parity with day-trader-skill's published TSLA run (the same
numbers, bit for bit, on its own fixture), then what changes for NSE."""

import hashlib
import json
from datetime import date, datetime, time, timedelta

import pytest

from src.engine.daytrade import timemachine as tm
from src.engine.daytrade.market import NSE, NYSE, Bar
from tests.daytrade_yahoo import bars_of, new_york, read_chart

# The original's reel: TSLA, Monday 2026-10-19, entry 364.18 on the 10:10 bar's close.
TSLA_BARS = bars_of(read_chart("TSLA-60d5m.json.gz"), new_york("2026-10-19 10:50"))
REEL = tm.TradePlan(
    symbol="TSLA",
    side="buy",
    day=date(2026, 10, 19),
    entry=364.18,
    stop=358.32,
    target=370.04,
    entry_slot=8,
    stop_rule="or_mid",
)

# Fingerprints from the original's tests (its refs/sim-out.json): proves bit-for-bit equality.
SIM_BANDS = "b9b7c006a733c68b"
SIM_PATHS = "90f313ef40c576a0"
SIM_TRADES = "0058bef72b0dcdee"
SIM_HIST = {
    "lo": 351.75,
    "hi": 377.39,
    "bins": [107, 109, 128, 199, 252, 331, 465, 571, 689, 694, 757, 811, 761, 732, 686, 558,
             503, 452, 327, 244, 160, 125, 102, 78],
}  # fmt: skip


def sha(x: object) -> str:
    return hashlib.sha256(json.dumps(x).encode("utf-8")).hexdigest()[:16]


@pytest.fixture(scope="module")
def reel() -> dict:
    return tm.run(TSLA_BARS, REEL, market=NYSE, tick=0.01)


# ---------------------------------------------------------------- parity with the original


def test_the_reel_odds_are_the_originals(reel):
    m = reel["mc"]
    assert (m["replays"], m["seed"], m["window"], m["until"]) == (10000, 19, 2, "16:00")
    assert (m["pool_sessions"], m["bars_left"]) == (59, 69)
    assert (m["pool_from"], m["pool_to"]) == ("2026-07-27", "2026-10-16")
    assert (m["p_target"], m["p_stop"], m["p_neither"], m["p_green"]) == (
        0.2938,
        0.2548,
        0.4514,
        0.5168,
    )
    assert (m["median_close"], m["p5_close"], m["p95_close"]) == (364.36, 355.54, 373.54)
    assert (m["avg_R"], m["r_at_target"]) == (0.034, 1.0)


def test_bit_for_bit_with_the_original_simulation(reel):
    m = reel["mc"]
    assert sha(m["bands"]) == SIM_BANDS
    assert len(m["sample_paths"]) == 160 and sha(m["sample_paths"]) == SIM_PATHS
    assert m["hist"] == SIM_HIST
    assert m["bands"][0] == [364.18] * 5 and len(m["bands"]) == 70
    assert (m["band_times"][0], m["band_times"][-1]) == ("10:15", "16:00")


def test_the_history_replay_is_the_originals(reel):
    h = reel["history"]
    assert (h["sessions"], h["triggered"]) == (59, 33)
    assert (h["target"], h["stop"], h["close"], h["green"]) == (13, 15, 5, 15)
    assert h["avg_R"] == -0.062
    assert h["rule"] == {"setup": "orb", "or_minutes": 15, "stop_rule": "or_mid", "target_r": 1.0}
    slim = [{k: t[k] for k in ("date", "entry", "outcome", "R")} for t in h["trades"]]
    assert sha(slim) == SIM_TRADES
    first = h["trades"][0]
    assert (first["date"], first["entry"], first["stop"], first["target"], first["outcome"]) == (
        "2026-07-28",
        307.97,
        304.89,
        311.05,
        "target",
    )


def test_the_verdict_is_the_originals(reel):
    assert reel["verdict"] == "Close to a coin flip: target first 29.4 % vs stop first 25.5 %."
    assert reel["verdict_notes"] == [
        "45.1 % of the replays hit neither by 4:00 PM; the price at 4:00 PM decides those."
    ]
    gap, share, even = tm.lean(reel["mc"])
    assert (round(share, 3), even) == (0.536, 0.5)


def test_auto_finds_the_opening_range_midpoint_stop():
    doc = tm.run(TSLA_BARS, REEL.__class__(**{**_fields(REEL), "stop_rule": "auto"}),
                 market=NYSE, tick=0.01, replays=50)  # fmt: skip
    assert doc["plan"]["stop_rule"] == "or_mid"


def _fields(p: tm.TradePlan) -> dict:
    return {f: getattr(p, f) for f in p.__dataclass_fields__}


def test_same_seed_same_numbers_and_another_seed_others():
    a = tm.run(TSLA_BARS, REEL, market=NYSE, tick=0.01, replays=300)["mc"]
    b = tm.run(TSLA_BARS, REEL, market=NYSE, tick=0.01, replays=300)["mc"]
    c = tm.run(TSLA_BARS, REEL, market=NYSE, tick=0.01, replays=300, seed=7)["mc"]
    assert a == b and a["p_target"] != c["p_target"]
    # each odd is rounded to 4 places, so the three can sum to 0.9999 or 1.0001
    assert c["p_target"] + c["p_stop"] + c["p_neither"] == pytest.approx(1.0, abs=2e-4)


def test_until_ends_each_replay_earlier():
    doc = tm.run(TSLA_BARS, REEL, market=NYSE, tick=0.01, replays=200, until=time(15, 55))
    assert doc["mc"]["until"] == "15:55" and doc["mc"]["bars_left"] == 68


# ---------------------------------------------------------------- refusals


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"stop": 365.0}, "stop < entry < target"),
        ({"side": "sell"}, "target < entry < stop"),
        ({"side": "hold"}, "buy or sell"),
        ({"entry_slot": 77}, "leave bars"),
        ({"or_minutes": 7}, "whole number"),
        ({"day": date(2026, 10, 20)}, "not in the data"),
    ],
)
def test_a_plan_that_cannot_run_is_refused_with_its_reason(change, says):
    with pytest.raises(tm.TimeMachineError, match=says):
        tm.run(TSLA_BARS, tm.TradePlan(**{**_fields(REEL), **change}), market=NYSE, tick=0.01)


def test_too_few_sessions_is_refused():
    recent = [b for b in TSLA_BARS if b.start.date() >= date(2026, 9, 25)]
    with pytest.raises(tm.TimeMachineError, match="at least 20"):
        tm.run(recent, REEL, market=NYSE, tick=0.01)


@pytest.mark.parametrize(
    ("kw", "says"),
    [
        ({"replays": 0}, "replays"),
        ({"window": 11}, "window"),
        ({"until": time(16, 5)}, "no later"),
        ({"until": time(10, 12)}, "grid"),
        ({"until": time(10, 15)}, "nothing to replay"),
    ],
)
def test_bad_run_settings_are_refused(kw, says):
    with pytest.raises(tm.TimeMachineError, match=says):
        tm.run(TSLA_BARS, REEL, market=NYSE, tick=0.01, **kw)


def test_an_entry_outside_its_bar_is_a_warning():
    plan = tm.TradePlan(**{**_fields(REEL), "entry": 380.0, "target": 390.0})
    doc = tm.run(TSLA_BARS, plan, market=NYSE, tick=0.01, replays=50)
    assert doc["warnings"] and "outside that bar's range" in doc["warnings"][0]


# ---------------------------------------------------------------- NSE


def nse_sessions(n_days: int, *, drift: float = 0.0) -> list[Bar]:
    """Synthetic NSE sessions: 75 five-minute bars from 09:15, a gentle zigzag around 1,000."""
    out = []
    day = date(2026, 8, 3)
    while len({b.start.date() for b in out}) < n_days:
        if day.weekday() < 5:
            price = 1000.0
            for k in range(NSE.session_bars):
                start = datetime.combine(day, NSE.opens) + timedelta(minutes=5 * k)
                step = (1.5 if (k + day.day) % 3 else -2.0) + drift
                o, c = price, price + step
                out.append(Bar(start, o, max(o, c) + 0.6, min(o, c) - 0.6, c, 1000))
                price = c
        day += timedelta(days=1)
    return out


def test_an_nse_session_is_75_bars_from_0915():
    assert NSE.session_bars == 75 and NYSE.session_bars == 78
    assert NSE.slot_ending_at(time(9, 30)) == 2


def test_nse_run_with_a_short_side_and_costs():
    bars = nse_sessions(30)
    day = max(b.start.date() for b in bars)
    entry_bar = next(b for b in bars if b.start == datetime.combine(day, time(9, 45)))
    e = round(entry_bar.close, 2)
    plan = tm.TradePlan("RELIANCE", "sell", day, e, e + 4.0, e - 8.0, entry_slot=6)
    doc = tm.run(bars, plan, market=NSE, tick=0.05, replays=400, cost_per_unit=0.8)
    m = doc["mc"]
    assert m["pool_sessions"] == 29 and m["until"] == "15:30" and m["bars_left"] == 68
    assert m["cost_R"] == 0.2 and m["avg_R_after_costs"] == round(m["avg_R"] - 0.2, 3)
    assert doc["verdict_notes"][-1].startswith("After costs (0.200R a trade)")
    assert doc["plan"]["entry_time"] == "9:50 AM" and doc["market"] == "NSE"
    assert doc["history"]["rule"]["stop_rule"] == "pct"
    for t in doc["history"]["trades"]:
        assert t["R_after_costs"] == pytest.approx(
            t["R"] - 0.8 / (t["stop"] - t["entry"]), abs=0.01
        )


def test_a_special_session_is_left_out_of_the_pool():
    bars = nse_sessions(25)
    muhurat = date(2026, 8, 2)  # a Sunday: an hour-long special session
    bars += [
        Bar(datetime.combine(muhurat, time(9, 15)) + timedelta(minutes=5 * k), 1, 1, 1, 1)
        for k in range(12)
    ]
    day = max(b.start.date() for b in bars)
    plan = tm.TradePlan("X", "buy", day, 1003.0, 999.0, 1011.0, entry_slot=6, setup="ob_retest")
    doc = tm.run(bars, plan, market=NSE, tick=0.05, replays=50)
    assert doc["short_sessions_left_out"] == [{"date": "2026-08-02", "bars": 12}]
    assert doc["history"]["triggered"] == 0 and "orb" in doc["history"]["note"]


def test_an_early_close_moves_until():
    bars = nse_sessions(25)
    day = max(b.start.date() for b in bars)
    plan = tm.TradePlan("X", "buy", day, 1003.0, 999.0, 1011.0, entry_slot=6)
    doc = tm.run(bars, plan, market=NSE, replays=50, session_close=time(13, 0))
    assert doc["mc"]["until"] == "13:00"


@pytest.mark.parametrize(
    ("p_target", "p_stop", "r", "head"),
    [
        (0.0, 0.0, 1.0, "No replay reached"),
        (0.40, 0.30, 1.0, "Leans toward the target"),
        (0.20, 0.50, 1.0, "Strongly toward the stop"),
        (0.24, 0.50, 2.0, "Close to break-even"),
        (0.60, 0.10, 2.0, "Strongly toward the target"),
    ],
)
def test_the_verdict_thresholds(p_target, p_stop, r, head):
    mc = {"p_target": p_target, "p_stop": p_stop, "p_neither": 1 - p_target - p_stop,
          "r_at_target": r, "until_label": "3:30 PM", "avg_R": -0.1}  # fmt: skip
    assert tm.verdict(mc).startswith(head)


def test_a_note_when_the_average_r_points_the_other_way():
    mc = {"p_target": 0.40, "p_stop": 0.30, "p_neither": 0.30, "r_at_target": 1.0,
          "until_label": "3:30 PM", "avg_R": -0.05}  # fmt: skip
    assert tm.verdict_notes(mc) == [
        "Average R is -0.050 all the same: the replays that hit neither pull it the other way."
    ]
