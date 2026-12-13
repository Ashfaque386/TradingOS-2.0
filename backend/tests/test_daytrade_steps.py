"""The day-trading steps ported from day-trader-skill: the entry timer, the exit plan, the budget,
the risk budget and the setups. Each first reproduces the original's TSLA reel (2026-10-19) on
its own fixtures, with the NYSE session and cent ticks; then the NSE parameters."""

import json
from dataclasses import replace
from datetime import date, datetime, time, timedelta

import pytest

from src.engine.daytrade import budget, entry, exit_plan, risk_budget, setups
from src.engine.daytrade.market import (
    NSE,
    NYSE,
    Bar,
    Market,
    aggregate,
    away_from_entry,
    clock12,
    split_sessions,
    to_tick,
)
from tests.daytrade_yahoo import FIXTURES, bars_of, new_york, read_chart, spark_closes

DAY = read_chart("TSLA-2026-10-19-5m.json")
US_WINDOW = {"no_entries_before": time(9, 45), "no_entries_after": time(15, 30)}


def at(text: str, bars: list[Bar] | None = None, **kw) -> dict:
    now = new_york(text)
    return entry.evaluate(
        bars if bars is not None else bars_of(DAY, now), now, market=NYSE, **{**US_WINDOW, **kw}
    )


def no_breakout() -> list[Bar]:
    """Every bar after the range stays under the 362.18 high (the original's test helper)."""
    out = []
    for b in bars_of(DAY, new_york("2026-10-19 10:50")):
        if NYSE.slot(b.start) >= 3:
            b = replace(b, close=min(b.close, 362.0), high=min(b.high, 362.10),
                        open=min(b.open, 362.0))  # fmt: skip
        out.append(b)
    return out


# ---------------------------------------------------------------- the market


def test_ticks_round_half_up_or_away_from_the_entry():
    assert to_tick(2456.37, 0.05) == 2456.35 and to_tick(2456.375, 0.05) == 2456.40
    assert away_from_entry(2445.07, 0.05, "buy") == 2445.05
    assert away_from_entry(2445.07, 0.05, "sell") == 2445.10
    assert away_from_entry(358.325, 0.01, "buy") == 358.32
    with pytest.raises(ValueError, match="tick"):
        to_tick(1.0, 0)


def test_slots_and_bar_times():
    assert NSE.slot(datetime(2026, 12, 14, 9, 15)) == 0
    assert NSE.slot(datetime(2026, 12, 14, 15, 25)) == 74
    assert NSE.slot(datetime(2026, 12, 14, 15, 30)) is None  # the close is not a bar
    assert NSE.slot(datetime(2026, 12, 14, 9, 17)) is None  # off the grid
    assert NSE.slot(datetime(2026, 12, 14, 9, 10)) is None  # pre-open
    assert NSE.bar_end(date(2026, 12, 14), 2) == datetime(2026, 12, 14, 9, 30)
    with pytest.raises(ValueError, match="grid"):
        NSE.slot_ending_at(time(9, 17))
    assert clock12(time(15, 30)) == "3:30 PM" and clock12(12 * 60) == "12:00 PM"


def test_one_minute_bars_fold_into_five_and_a_gap_is_left_out():
    day = date(2026, 12, 14)
    mins = [
        Bar(datetime.combine(day, time(9, 15)) + timedelta(minutes=m), 100 + m, 101 + m, 99 + m,
            100.5 + m, 10)
        for m in range(10)
        if m != 7  # a missing minute in the second bar
    ]  # fmt: skip
    mins.append(Bar(datetime.combine(day, time(9, 10)), 1, 1, 1, 1, 1))  # pre-open: ignored
    five = aggregate(mins, NSE)
    assert len(five) == 1
    b = five[0]
    assert (b.start.time(), b.open, b.high, b.low, b.close, b.volume) == (
        time(9, 15), 100, 105, 99, 104.5, 50,
    )  # fmt: skip
    assert split_sessions(five, NSE) == {day: {0: b}}


# ---------------------------------------------------------------- entry: the original's reel


def test_triggers_at_1015_on_the_1010_bar():
    r = at("2026-10-19 10:15")
    assert r["status"] == "triggered"
    assert (r["opening_range"]["high"], r["opening_range"]["low"]) == (362.18, 354.47)
    assert r["opening_range"]["bars"] == 3 and r["level"] == 362.18
    t = r["trigger"]
    assert (t["time"], t["bar_start"], t["bar_index"], t["price"]) == (
        "10:15 AM",
        "10:10",
        8,
        364.18,
    )
    assert t["close"] == 364.1759948730469 and t["pct_over"] == 0.55


def test_at_1012_the_1010_bar_is_still_forming():
    # every bar in the file: the timer itself leaves out the one still forming at 10:12
    r = at("2026-10-19 10:12", bars_of(DAY, new_york("2026-10-19 10:50")))
    assert r["status"] == "waiting" and r["trigger"] is None
    assert (r["last"]["bar_start"], r["last"]["close"]) == ("10:05", 361.68)
    assert r["forming"]["bar_start"] == "10:10"
    assert "0.50 short of the range high 362.18" in r["reason"]
    assert at("2026-10-19 10:14:59")["status"] == "waiting"


def test_before_the_open_and_while_the_range_forms():
    assert (at("2026-10-19 09:20")["status"], at("2026-10-19 09:20")["phase"]) == (
        "waiting",
        "pre-open",
    )
    r = at("2026-10-19 09:44")
    assert (r["phase"], r["opening_range"]["bars"], r["opening_range"]["complete"]) == (
        "forming",
        2,
        False,
    )
    r = at("2026-10-19 09:46")
    assert (r["status"], r["phase"], r["opening_range"]["bars"]) == ("waiting", "open", 3)


def test_after_the_close_it_stays_triggered():
    r = at("2026-10-19 16:05")
    assert (r["status"], r["phase"], r["trigger"]["time"]) == (
        "triggered",
        "after-close",
        "10:15 AM",
    )


def test_volume_confirmation_moves_the_trigger():
    r = at("2026-10-19 10:49", min_volume_x=1)
    assert r["opening_range"]["avg_volume"] == 1658945
    t = r["trigger"]
    assert (t["time"], t["bar_index"], t["price"], t["volume_x"]) == ("10:35 AM", 12, 365.75, 7.98)
    r = at("2026-10-19 10:16", min_volume_x=1)
    assert r["status"] == "waiting"
    assert "0.60x the range's volume, under your 1.00x" in r["reason"]


def test_level_setup():
    r = at("2026-10-19 10:30", setup="level", level=365.5)
    assert (r["trigger"]["time"], r["trigger"]["bar_index"], r["trigger"]["price"]) == (
        "10:25 AM", 10, 365.75,
    )  # fmt: skip
    r = at("2026-10-19 10:30", setup="level", level=350)  # first eligible close: 9:45
    assert (r["trigger"]["time"], r["trigger"]["bar_index"]) == ("9:45 AM", 2)
    with pytest.raises(entry.EntryError, match="level"):
        at("2026-10-19 10:30", setup="level")


def test_no_breakout_waits_then_expires_at_the_cutoff():
    d = no_breakout()
    assert at("2026-10-19 10:49", d)["status"] == "waiting"
    assert at("2026-10-19 15:29", d)["status"] == "waiting"
    r = at("2026-10-19 15:30", d)
    assert r["status"] == "expired" and "by 15:30" in r["reason"]
    assert at("2026-10-19 16:30", d)["phase"] == "after-close"


def test_an_early_close_moves_the_cutoff_up():
    d = no_breakout()
    r = at("2026-10-19 12:30", d, session_close=time(13, 0))
    assert r["status"] == "expired" and "early close" in r["reason"]
    assert r["no_entries_after"] == "12:30"


def test_closed_days_and_bad_inputs():
    r = at("2026-10-19 10:15", closed_reason="Diwali")
    assert (r["status"], r["phase"]) == ("no-data", "closed") and "Diwali" in r["reason"]
    assert at("2026-10-19 10:15", [])["status"] == "no-data"
    for kw, says in (({"or_minutes": 7}, "whole number"), ({"setup": "flag"}, "orb or level"),
                     ({"side": "hold"}, "buy or sell")):  # fmt: skip
        with pytest.raises(entry.EntryError, match=says):
            at("2026-10-19 10:15", **kw)


# ---------------------------------------------------------------- entry: NSE, both sides


def nse_day(closes: list[float], day: date = date(2026, 12, 14), vol: float = 100) -> list[Bar]:
    out = []
    for k, c in enumerate(closes):
        start = datetime.combine(day, NSE.opens) + timedelta(minutes=5 * k)
        o = closes[k - 1] if k else c
        out.append(Bar(start, o, max(o, c) + 0.5, min(o, c) - 0.5, c, vol))
    return out


def test_nse_short_breaks_below_the_range_low():
    bars = nse_day([1000, 1002, 998, 999, 996.5, 994])  # range 997.5 to 1002.5
    r = entry.evaluate(bars, datetime(2026, 12, 14, 9, 40), side="sell")
    assert r["status"] == "triggered" and r["level"] == 997.5
    t = r["trigger"]
    assert (t["time"], t["bar_start"], t["bar_index"], t["price"]) == ("9:40 AM", "09:35", 4, 996.5)
    assert "closed below the range low" in r["reason"]


def test_nse_entry_window_and_cutoff():
    bars = nse_day([1000, 1002, 998, 1004])  # the 09:30 bar closes above: at 09:35, allowed
    assert entry.evaluate(bars, datetime(2026, 12, 14, 9, 36))["trigger"]["time"] == "9:35 AM"
    late = entry.evaluate(nse_day([1000, 1002, 998, 999]), datetime(2026, 12, 14, 14, 45))
    assert late["status"] == "expired" and "by 14:45" in late["reason"]
    pre = entry.evaluate([], datetime(2026, 12, 14, 9, 0))
    assert pre["phase"] == "pre-open" and "9:15 AM" in pre["reason"]


def test_a_close_before_the_window_opens_is_named():
    bars = nse_day([1000, 1002, 998, 1004])
    r = entry.evaluate(bars, datetime(2026, 12, 14, 9, 36), no_entries_before=time(9, 40))
    assert r["status"] == "waiting" and "no entries before 09:40" in r["reason"]


# ---------------------------------------------------------------- the exit plan


def test_the_reels_plan():
    p = exit_plan.plan_exit(364.18, tick=0.01, or_high=362.18, or_low=354.47, target_param=1)
    assert (p.stop, p.target, p.risk, p.reward_risk) == (358.32, 370.04, 5.86, 1.0)
    assert p.stop_label == "opening-range midpoint"
    assert exit_plan.plan_exit(364.18, tick=0.01, or_high=362.18, or_low=354.47).target == 375.90


def test_nse_plans_on_the_tick_both_sides():
    buy = exit_plan.plan_exit(2456.35, or_high=2450.10, or_low=2440.0, target_param=1.5)
    assert (buy.stop, buy.target, buy.risk) == (2445.05, 2473.3, 11.3)  # 2456.35 + 1.5 x 11.30
    sell = exit_plan.plan_exit(2436.10, side="sell", stop_rule="or_far", or_high=2450.10,
                               or_low=2440.0)  # fmt: skip
    assert (sell.stop, sell.stop_label, sell.target) == (2450.1, "opening-range high", 2408.1)
    pct = exit_plan.plan_exit(1000.0, side="sell", stop_rule="pct", stop_param=0.7)
    assert (pct.stop, pct.target) == (1007.0, 986.0)
    price = exit_plan.plan_exit(1000.0, stop_rule="price", stop_param=990.02, target_rule="price",
                                target_param=1015.0)  # fmt: skip
    assert (price.stop, price.target_r, price.reward_risk) == (990.0, 1.5, 1.5)


def test_an_atr_stop():
    bars = nse_day([1000, 1003, 1001, 1006, 1004])
    atr, n = exit_plan.atr_of(bars)
    assert n == 5 and atr == pytest.approx(3.4)  # true ranges 1, 4, 3, 6, 3
    p = exit_plan.plan_exit(1004.0, stop_rule="atr", stop_param=1.5, atr=atr)
    assert p.stop == 998.9  # 1004 - 5.1
    with pytest.raises(exit_plan.PlanError):
        exit_plan.atr_of([])


@pytest.mark.parametrize(
    ("kw", "says"),
    [
        ({"or_high": None}, "range's high and low"),
        ({"or_high": 2440.0, "or_low": 2450.0}, "must be above its low"),
        ({"stop_rule": "pct", "stop_param": None}, "above 0"),
        ({"stop_rule": "pct", "stop_param": 120.0}, "under 100"),
        ({"stop_rule": "atr", "stop_param": 1.0}, "ATR"),
        ({"stop_rule": "price", "stop_param": 2460.0}, "wrong side of the entry"),
        ({"stop_rule": "price", "stop_param": 2456.0}, "too tight"),
        ({"target_param": 0.0}, "R multiple above 0"),
        ({"target_rule": "price", "target_param": 2450.0}, "target .* wrong side"),
        ({"entry_time": time(15, 15), "flat_by": time(15, 10)}, "no time left"),
        ({"stop_rule": "trail"}, "above 0"),
    ],
)
def test_a_plan_that_cannot_be_made_says_why(kw, says):
    args = {"or_high": 2450.10, "or_low": 2440.0, **kw}
    with pytest.raises(exit_plan.PlanError, match=says):
        exit_plan.plan_exit(2456.35, **args)


# ---------------------------------------------------------------- the budget


US_BUDGET = budget.BudgetLimits(
    budget=5000, max_loss_per_trade=50, max_position_pct=75, max_order_value=4000,
    min_order_value=5, cash_buffer_pct=10, min_reward_risk=1.0,
)  # fmt: skip


def test_the_reels_size():
    s = budget.size_trade("tsla", "buy", 364.18, 358.32, 370.04, US_BUDGET, tick=0.01)
    assert (s.quantity, s.value, s.max_loss, s.bound_by) == (8, 2913.44, 46.88, "max loss")
    assert [r["units"] for r in s.limits] == [8, 10, 10, 12] and s.ok


def test_a_fresh_price_that_ran_is_used_and_a_limit_price_wins():
    s = budget.size_trade("TSLA", "buy", 364.18, 358.32, 370.04, US_BUDGET, tick=0.01,
                          fresh_price=365.0)  # fmt: skip
    assert (s.entry, s.entry_from, s.quantity) == (365.0, "price", 7)
    s = budget.size_trade("TSLA", "buy", 364.18, 358.32, 370.04, US_BUDGET, tick=0.01,
                          limit_price=364.0, fresh_price=366.0)  # fmt: skip
    assert (s.entry, s.entry_from) == (364.0, "limit")


def test_nse_futures_in_lots_against_margin_with_costs():
    limits = budget.BudgetLimits(budget=500_000, max_loss_per_trade=5_000, cash_buffer_pct=10)
    s = budget.size_trade("RELIANCE26DECFUT", "sell", 1250.0, 1256.0, 1238.0, limits,
                          lot_size=500, cost_per_unit=0.4, capital_per_unit=250.0,
                          fresh_price=1249.0)  # fmt: skip
    # risk 7 (from the lower fresh price) + 0.4 costs: 5,000 / 7.4 = 675 -> one lot of 500
    assert (s.entry, s.quantity, s.lots, s.bound_by) == (1249.0, 500, 1, "max loss")
    assert (s.max_loss, s.max_loss_with_costs) == (3500.0, 3700.0)


@pytest.mark.parametrize(
    ("args", "kw", "refusal"),
    [
        ((364.18, 300.0, 500.0), {}, "max loss per trade"),
        ((364.18, 358.32, 366.0), {}, "reward:risk"),
        ((364.18, 358.32, 370.04), {"min_order_value": 5000}, "minimum order"),
        ((364.18, 358.32, 370.04), {"budget": 100, "max_loss_per_trade": None}, "over the"),
    ],
)
def test_sizes_that_are_refused(args, kw, refusal):
    s = budget.size_trade("TSLA", "buy", *args, replace(US_BUDGET, **kw), tick=0.01)
    assert not s.ok and refusal in s.refusal


@pytest.mark.parametrize(
    ("args", "kw", "says"),
    [
        (("", "buy", 1.0, 0.9, 1.2), {}, "no symbol"),
        (("X", "hold", 1.0, 0.9, 1.2), {}, "buy or sell"),
        (("X", "buy", 1.0, 0.9, 1.2), {"lot_size": 0}, "lot size"),
        (("X", "buy", 1.0, 0.0, 1.2), {}, "positive stop"),
        (("X", "buy", 1.0, 1.1, 1.2), {}, "not below"),
        (("X", "buy", 1.0, 0.9, 0.95), {}, "already happened"),
    ],
)
def test_bad_plans_are_size_errors(args, kw, says):
    with pytest.raises(budget.SizeError, match=says):
        budget.size_trade(*args, US_BUDGET, tick=0.01, **kw)


def test_budget_rules_that_cannot_work():
    with pytest.raises(budget.SizeError, match="blocked"):
        budget.size_trade(
            "TSLA", "buy", 1, 0.9, 1.2, replace(US_BUDGET, blocked=frozenset({"tsla"}))
        )
    with pytest.raises(budget.SizeError, match="no budget"):
        budget.size_trade("TSLA", "buy", 1, 0.9, 1.2, replace(US_BUDGET, budget=0))
    with pytest.raises(budget.SizeError, match="cash buffer"):
        budget.size_trade("TSLA", "buy", 1, 0.9, 1.2, replace(US_BUDGET, cash_buffer_pct=100))


def test_cash_on_hand_below_the_budget_binds():
    s = budget.size_trade("TSLA", "buy", 364.18, 358.32, 370.04, US_BUDGET, tick=0.01, cash=1500)
    assert (s.quantity, s.bound_by, s.cash_available) == (2, "cash", 1000.0)


# ---------------------------------------------------------------- the risk budget


US_RISK = risk_budget.RiskLimits(
    max_loss_per_trade=50, max_daily_loss=150, max_trades_per_day=3, max_orders_per_day=10,
    min_reward_risk=1.0, min_order_value=5, max_order_value=4000, max_position_pct=75,
    cash_buffer_pct=10, **US_WINDOW,
)  # fmt: skip
REEL_ORDER = risk_budget.ProposedOrder("TSLA", "buy", 8, stop=358.32, target=370.04,
                                       plan_entry=364.18)  # fmt: skip
REEL_STATE = risk_budget.MarketState(now=new_york("2026-10-19 10:15"))


def us_check(orders, limits=US_RISK, state=REEL_STATE, **kw):
    return risk_budget.check(orders, limits, cash=kw.pop("cash", 5000.0), state=state,
                             market=NYSE, tick=0.01, **kw)  # fmt: skip


def test_the_reels_order_passes():
    r = us_check([REEL_ORDER])
    v = r["results"][0]
    assert (r["pass"], r["block"]) == (1, 0)
    assert (v["kind"], v["max_loss"], v["reward_risk"], v["value"]) == (
        "entry",
        46.88,
        1.0,
        2913.44,
    )
    assert r["cash_after"] == round(5000 - 2913.44, 2)


def test_a_price_that_ran_is_the_entry_and_can_block_the_loss():
    state = replace(REEL_STATE, fresh_prices={"TSLA": 365.5})
    v = us_check([replace(REEL_ORDER, quantity=9)], state=state)["results"][0]
    assert v["entry_ref"] == 365.5 and v["verdict"] == "BLOCK"
    assert any(x.startswith("loss: 9 x 7.18") for x in v["reasons"])


def test_the_daily_loss_and_trades_count_today_and_the_batch():
    placed = [risk_budget.PlacedToday("AAPL", "buy", "entry", 60.0),
              risk_budget.PlacedToday("AMD", "buy", "entry", 50.0)]  # fmt: skip
    r = us_check([REEL_ORDER], placed_today=placed)
    assert any("daily loss: 110.00 already" in x for x in r["results"][0]["reasons"])
    r = us_check([REEL_ORDER, replace(REEL_ORDER, symbol="NVDA")], limits=replace(
        US_RISK, max_trades_per_day=1, max_daily_loss=None))  # fmt: skip
    assert [x["verdict"] for x in r["results"]] == ["PASS", "BLOCK"]
    assert any(
        x.startswith("trades: 0 entries placed today plus 1") for x in r["results"][1]["reasons"]
    )


def test_an_exit_is_never_blocked_by_the_day_limits():
    holdings = {"TSLA": risk_budget.Holding(8, 2913.44)}
    exit_order = risk_budget.ProposedOrder("TSLA", "sell", 8, plan_entry=364.0)
    late = replace(REEL_STATE, now=new_york("2026-10-19 15:50"))
    r = us_check([exit_order], state=late, holdings=holdings,
                 limits=replace(US_RISK, max_orders_per_day=1),
                 placed_today=[risk_budget.PlacedToday("TSLA", "buy", "entry", 46.88)])  # fmt: skip
    v = r["results"][0]
    assert (v["kind"], v["verdict"]) == ("exit", "PASS")
    # the window is an entry rule only (as in the original); the order limit becomes a warning
    assert not any("window" in w for w in v["warnings"] + v["reasons"])
    assert any(w.startswith("exit, not blocked: daily limit") for w in v["warnings"])


@pytest.mark.parametrize(
    ("order", "limits", "state_kw", "reason"),
    [
        ({"stop": None}, {}, {}, "stop: no stop"),
        ({"stop": 365.0}, {}, {}, "stop: the stop 365.0 must be below"),
        ({"target": 366.0}, {}, {}, "reward:risk: 0.31"),
        ({"target": 364.0}, {}, {}, "target: the target 364.0 must be above"),
        ({"target": None}, {}, {}, "reward:risk: no target"),
        ({}, {"blocked": frozenset({"TSLA"})}, {}, "blocked: TSLA"),
        ({"quantity": 11}, {"max_loss_per_trade": None}, {}, "position: TSLA would be"),
        (
            {"quantity": 13},
            {"max_loss_per_trade": None, "max_position_pct": None, "max_order_value": None},
            {},
            "cash: leaves",
        ),  # fmt: skip
        (
            {"quantity": 14},
            {"max_loss_per_trade": None, "max_position_pct": None, "max_order_value": None},
            {},
            "cash: needs",
        ),  # fmt: skip
        (
            {"quantity": 1, "stop": 364.0, "target": 364.5},
            {"min_order_value": 500},
            {},
            "size: 364.18 is under",
        ),  # fmt: skip
        ({"quantity": 1, "plan_entry": None}, {}, {}, "price: no price"),
        ({}, {}, {"now": new_york("2026-10-19 09:40")}, "window: no new entries before 09:45"),
        ({}, {}, {"now": new_york("2026-10-19 15:31")}, "window: no new entries after 15:30"),
        ({}, {}, {"now": new_york("2026-10-19 08:00")}, "window: the market is closed"),
        ({}, {}, {"closed_reason": "Thanksgiving"}, "Thanksgiving"),
        (
            {},
            {},
            {"now": new_york("2026-10-19 12:31"), "session_close": time(13, 0)},
            "after 12:30",
        ),  # fmt: skip
    ],
)
def test_what_blocks_an_entry(order, limits, state_kw, reason):
    r = us_check([replace(REEL_ORDER, **order)], limits=replace(US_RISK, **limits),
                 state=replace(REEL_STATE, **state_kw))  # fmt: skip
    v = r["results"][0]
    assert v["verdict"] == "BLOCK" and any(
        x.startswith(reason) or reason in x for x in v["reasons"]
    )


def test_duplicates_shorts_and_formats():
    r = us_check([REEL_ORDER, REEL_ORDER])
    assert any(x.startswith("duplicate: a second") for x in r["results"][1]["reasons"])
    r = us_check([REEL_ORDER], placed_today=[risk_budget.PlacedToday("TSLA", "buy", "exit")])
    assert any(
        x.startswith("duplicate: a buy TSLA was already placed") for x in r["results"][0]["reasons"]
    )
    short = replace(REEL_ORDER, side="sell", stop=370.0, target=352.0)
    assert any(x.startswith("short:") for x in us_check([short])["results"][0]["reasons"])
    assert us_check([short], limits=replace(US_RISK, allow_short=True))["pass"] == 1
    bad = risk_budget.ProposedOrder(" ", "hold", 0, order_type="limit")  # type: ignore[arg-type]
    reasons = us_check([bad])["results"][0]["reasons"]
    assert {r.split(":")[0] for r in reasons} >= {"format"}
    assert len([x for x in reasons if x.startswith("format")]) == 4


def test_without_a_stop_requirement_it_only_warns():
    loose = replace(US_RISK, require_stop=False, min_reward_risk=None)
    r = us_check([replace(REEL_ORDER, stop=None)], limits=loose)
    assert r["pass"] == 1 and "no stop" in r["results"][0]["warnings"][0]


def test_a_placed_entry_without_its_max_loss_is_a_warning():
    r = us_check([REEL_ORDER], placed_today=[risk_budget.PlacedToday("AMD", "buy", "entry")])
    assert "no max loss recorded" in r["warnings"][0]


def test_a_stop_only_in_the_plan_is_a_warning_and_the_fingerprint_is_the_orders():
    r = us_check([replace(REEL_ORDER, stop_at_broker=False)])
    assert "not at the broker" in r["results"][0]["warnings"][0]
    assert r["results"][0]["fingerprint"] != us_check([REEL_ORDER])["results"][0]["fingerprint"]
    assert risk_budget.fingerprint(REEL_ORDER) == risk_budget.fingerprint(replace(REEL_ORDER))


NSE_RISK = risk_budget.RiskLimits(max_loss_per_trade=5_000, max_daily_loss=15_000,
                                  max_trades_per_day=5, min_reward_risk=1.0)  # fmt: skip
NSE_NOW = datetime(2026, 12, 14, 10, 5)


def nse_check(order, **state_kw):
    state = risk_budget.MarketState(now=NSE_NOW, **state_kw)
    return risk_budget.check([order], NSE_RISK, cash=500_000, state=state)["results"][0]


def test_nse_the_ban_period_the_price_band_and_results_day():
    fut = risk_budget.ProposedOrder("IDEA26DECFUT", "buy", 70_000, stop=7.9, target=8.4,
                                    plan_entry=8.0, segment="fno", underlying="IDEA",
                                    capital_per_unit=1.6)  # fmt: skip
    v = nse_check(fut, fno_ban=frozenset({"IDEA"}))
    assert any(x.startswith("ban: IDEA is in the F&O ban period") for x in v["reasons"])
    cash_trade = replace(fut, symbol="IDEA", segment="equity", underlying=None, quantity=1000)
    assert nse_check(cash_trade, fno_ban=frozenset({"IDEA"}))["verdict"] == "PASS"

    buy = risk_budget.ProposedOrder("RELIANCE", "buy", 100, stop=1240.0, target=1270.0,
                                    plan_entry=1250.0)  # fmt: skip
    v = nse_check(buy, price_bands={"RELIANCE": (1125.0, 1250.0)})
    assert any(x.startswith("band: RELIANCE is at its upper price band") for x in v["reasons"])
    sell = replace(buy, side="sell", stop=1135.0, target=1110.0, plan_entry=1125.0)
    v = risk_budget.check(
        [sell],
        replace(NSE_RISK, allow_short=True),
        cash=500_000,
        state=risk_budget.MarketState(now=NSE_NOW, price_bands={"RELIANCE": (1125.0, 1375.0)}),
    )
    assert any(x.startswith("band: RELIANCE is at its lower price band") for x in
               v["results"][0]["reasons"])  # fmt: skip

    v = nse_check(buy, results_today=frozenset({"RELIANCE"}))
    assert any(x.startswith("results: RELIANCE publishes its results today") for x in v["reasons"])
    assert nse_check(buy)["verdict"] == "PASS"


def test_nse_window_defaults():
    buy = risk_budget.ProposedOrder("TCS", "buy", 10, stop=3990.0, target=4030.0, plan_entry=4000.0)
    state = risk_budget.MarketState(now=datetime(2026, 12, 14, 9, 25))
    v = risk_budget.check([buy], NSE_RISK, cash=500_000, state=state)["results"][0]
    assert "window: no new entries before 09:30 (it is 09:25)" in v["reasons"]
    state = risk_budget.MarketState(now=datetime(2026, 12, 14, 14, 50))
    v = risk_budget.check([buy], NSE_RISK, cash=500_000, state=state)["results"][0]
    assert "window: no new entries after 14:45 (it is 14:50)" in v["reasons"]
    off = replace(NSE_RISK, no_entries_before=None, no_entries_after=None)
    assert risk_budget.window_check(state, off, NSE) == []


def test_covering_a_short_is_an_exit():
    cover = risk_budget.ProposedOrder("TCS", "buy", 10, plan_entry=3980.0)
    r = risk_budget.check(
        [cover],
        NSE_RISK,
        cash=500_000,
        holdings={"TCS": risk_budget.Holding(-10, 39_800.0)},
        state=risk_budget.MarketState(now=datetime(2026, 12, 14, 15, 15)),
    )
    assert (r["results"][0]["kind"], r["results"][0]["verdict"]) == ("exit", "PASS")


# ---------------------------------------------------------------- setups

# The original scanner's find_setups on its own live spark fixture (run 2026-12-13 against
# commit 3d0f4ef): the port must give the same tags.
ORIGINAL_TAGS = {
    "AAPL": [], "AMC": ["reclaim_ma20"], "AMD": [], "AMZN": ["breakout_20d", "reclaim_ma20"],
    "BAC": ["oversold"], "BRK.B": ["breakout_20d"], "F": [], "GOOGL": [], "INTC": [], "KO": [],
    "LCID": ["oversold"], "META": [], "MSFT": [], "NVDA": [], "PLTR": ["reclaim_ma20"],
    "PLUG": ["oversold"], "RIVN": ["oversold"], "SOFI": [], "TSLA": [],
}  # fmt: skip
ORIGINAL_RSI = {"BAC": 21.7449, "BRK.B": 75.4991, "TSLA": 50.3525}


def test_the_daily_setups_match_the_original():
    doc = json.loads((FIXTURES / "spark-3mo-live-2026-10-20.json").read_text(encoding="utf-8"))
    closes = spark_closes(doc, new_york("2026-10-20 09:14"))
    got = {s: setups.find_setups(c)[0] for s, c in closes.items() if len(c) >= 30}
    assert got == ORIGINAL_TAGS
    for s, r in ORIGINAL_RSI.items():
        assert round(setups.find_setups(closes[s])[1]["rsi"], 4) == r


def test_rsi_and_the_other_setups():
    assert setups.rsi([1.0] * 10) is None
    assert setups.rsi([float(x) for x in range(1, 40)]) == 100.0
    wilder = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03,
              45.61, 46.28, 46.28]  # fmt: skip
    assert setups.rsi(wilder) == pytest.approx(70.46, abs=0.05)
    flag = (
        [100.0] * 15 + [100 + 1.5 * i for i in range(1, 11)] + [115.0, 115.5, 114.8, 115.2, 115.1]
    )
    assert "bull_flag" in setups.find_setups(flag)[0]
    falling = [200 - 3 * i for i in range(30)] + [120.0]
    assert "oversold_bounce" in setups.find_setups(falling)[0]
    with pytest.raises(ValueError, match="30"):
        setups.find_setups([1.0] * 29)


def test_the_opening_range_breakout_both_sides():
    bars = nse_day([1000, 1002, 998, 1001, 1004])
    hit = setups.orb_hit(bars, 3)
    assert hit is not None and (hit["bar_index"], hit["price"], hit["or_high"]) == (4, 1004, 1002.5)
    assert setups.orb_hit(bars, 3, side="sell") is None
    assert setups.orb_hit(bars[:3], 3) is None
    low = setups.orb_hit(nse_day([1000, 1002, 998, 996]), 3, side="sell")
    assert low is not None and low["bar_start"] == "09:30"


def test_market_is_a_plain_value():
    m = Market("TEST", time(10, 0), time(11, 0), bar_minutes=15)
    assert m.session_bars == 4 and m.slot(datetime(2026, 1, 1, 10, 45)) == 3
