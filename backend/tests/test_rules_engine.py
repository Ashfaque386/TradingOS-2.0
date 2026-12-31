"""The rule engine (src.engine.rules): entries use only what was known, exits are the desk's own,
costs are the desk's own, and a verdict tells an edge from luck."""

from dataclasses import replace
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from src.engine.backtest.friction import compute_leg_costs
from src.engine.daytrade.market import Bar
from src.engine.rules import catalog, multi_day, same_day
from src.engine.rules import grid as g
from src.engine.rules import judge as j
from src.engine.rules import money as m
from src.engine.rules.play import Stopped, play
from src.engine.rules.walk import FLAT, REASONS, Entries, walk
from src.orchestrator.trading import bar_exit, round_trip_costs

FIRST = (date(2022, 1, 3) - date(1970, 1, 1)).days
MONEY = m.Money(max_loss=2_500, position=100_000, option_cost=20_000, lots={"NIFTY": 65})


def frame(days: int, *, seed: int = 1, start: float = 1000.0, every: int = 1, drift: float = 0.0,
          gap: float = 0.0) -> pd.DataFrame:  # fmt: skip
    """`days` sessions of a random walk, `every` calendar days apart. `drift`: how much of the
    first 15 minutes' move each later minute repeats, so a break of the opening range goes on."""
    rng = np.random.default_rng(seed)
    steps = rng.normal(0, 0.0006, (days, g.MINUTES))
    if drift:
        steps[:, g.OPENING :] += drift * np.sign(steps[:, : g.OPENING].sum(axis=1))[:, None]
    steps[:, 0] += rng.normal(0, gap, days) if gap else 0.0
    close = start * np.exp(np.cumsum(steps.ravel())).reshape(days, g.MINUTES)
    before = np.concatenate([[start], close.ravel()[:-1]]).reshape(close.shape)
    before[:, 0] = close[:, 0]
    wide = close * np.abs(rng.normal(0, 0.0003, close.shape))
    paise = [
        np.round(x * 100).astype(int).ravel()
        for x in (before, np.maximum(before, close) + wide, np.minimum(before, close) - wide, close)
    ]
    return pd.DataFrame(
        {
            "day": np.repeat(FIRST + np.arange(days) * every, g.MINUTES),
            "minute": np.tile(np.arange(g.MINUTES), days),
            "open": paise[0], "high": paise[1], "low": paise[2], "close": paise[3],
            "volume": rng.integers(100, 9000, days * g.MINUTES),
        }
    )  # fmt: skip


def same_day_tests() -> list[catalog.Test]:
    return [t for t in catalog.STANDARD if t.universe == catalog.STOCKS]


# ---------------------------------------------------------------- the prices


def test_a_quiet_minute_repeats_the_close_and_a_day_without_its_opening_is_not_played() -> None:
    f = frame(3)
    gone = (f["day"] == FIRST) & (f["minute"] == 100)
    late = (f["day"] == FIRST + 1) & (f["minute"] == 4)
    grid = g.build("X", f[~(gone | late)])
    assert grid.close[0, 100] == grid.close[0, 99] == grid.high[0, 100] == grid.open[0, 100]
    assert grid.whole.tolist() == [True, False, True]
    short = g.build("X", f[(f["day"] != FIRST) | (f["minute"] < 300)])
    assert short.whole.tolist() == [False, True, True]


# ---------------------------------------------------------------- nothing from the future


@pytest.mark.parametrize("test", same_day_tests(), ids=lambda t: t.key)
def test_a_same_day_entry_stands_whatever_comes_after_it(test: catalog.Test) -> None:
    f = frame(60, seed=3, gap=0.012)
    find, params = catalog.RULES[test.rule].find, dict(test.params)
    grid = g.build("X", f)
    found = find(grid, **params)
    assert len(found) >= 5
    for n in range(0, len(found), max(1, len(found) // 8)):
        day, at = grid.days[found.row[n]], found.at[n]
        later = (f["day"] > day) | ((f["day"] == day) & (f["minute"] >= at))
        other = f.copy()
        for column in ("open", "high", "low", "close"):
            other[column] = other[column].where(~later, other[column] * 2)
        again = find(g.build("X", other), **params)
        mine = np.flatnonzero(again.row == found.row[n])
        assert len(mine) == 1
        for name in ("at", "side", "price", "stop", "target"):
            assert getattr(again, name)[mine[0]] == pytest.approx(getattr(found, name)[n])


def daily_panel(days: int = 400, stocks: int = 6, seed: int = 5) -> g.Panel:
    rng = np.random.default_rng(seed)
    daily = {}
    for s in range(stocks):
        close = 500 * np.exp(np.cumsum(rng.normal(0.0004, 0.015, days)))
        open_ = close * (1 + rng.normal(0, 0.004, days))
        high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.005, days)))
        low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.005, days)))
        daily[f"S{s}"] = (FIRST + np.arange(days), open_, high, low, close)
    return g.panel(daily)


@pytest.mark.parametrize(
    "test", [t for t in catalog.STANDARD if t.universe == catalog.SHARES], ids=lambda t: t.key
)
def test_a_multi_day_entry_stands_whatever_comes_after_it(test: catalog.Test) -> None:
    p = daily_panel()
    find, params = catalog.RULES[test.rule].find, dict(test.params)
    found = find(p, **params)
    assert len(found) >= 10
    for n in range(0, len(found), max(1, len(found) // 8)):
        buy = found.bought[n]
        changed = {}
        for name in ("open", "high", "low", "close"):
            x = getattr(p, name).copy()
            x[buy + 1 :] *= 0.5
            if name != "open":  # the buy's own open is the price it is bought at
                x[buy] *= 1.5
            changed[name] = x
        again = find(replace(p, **changed), **params)
        mine = np.flatnonzero((again.bought == buy) & (again.stock == found.stock[n]))
        assert len(mine) == 1
        assert again.price[mine[0]] == found.price[n]
        assert again.stop[mine[0]] == pytest.approx(found.stop[n])


# ---------------------------------------------------------------- how a trade ends


def test_a_trade_ends_as_the_desks_own_do() -> None:
    grid = g.build("X", frame(40, seed=9))
    rng = np.random.default_rng(2)
    rows, at = np.arange(40), rng.integers(20, 330, 40)
    side = rng.choice([-1, 1], 40)
    price = grid.close[rows, at - 1]
    risk = price * rng.uniform(0.001, 0.006, 40)
    e = Entries(rows, at, side, price, price - side * risk, price + side * risk * 1.5)
    x = walk(grid, e)
    seen = set()
    for n in range(40):
        for k in range(at[n], g.MINUTES):
            start = datetime(2026, 1, 1, 9, 15) + timedelta(minutes=k)
            bar = Bar(
                start, grid.open[n, k], grid.high[n, k], grid.low[n, k], grid.close[n, k], 1.0
            )
            ended = bar_exit(
                bar,
                "buy" if side[n] > 0 else "sell",
                e.stop[n],
                e.target[n],
                datetime(2026, 1, 1, 15, 10),
            )
            if ended is not None:
                break
        assert ended is not None
        assert x.price[n] == pytest.approx(ended[0]), n
        assert REASONS[x.reason[n]] == ended[1], n
        seen.add(ended[1])
    assert seen == {"stop", "target", "flat_by"}


def test_a_minute_that_opens_past_the_stop_fills_at_its_open() -> None:
    grid = g.build("X", frame(1))
    grid.open[0, 50], grid.low[0, 50] = 900.0, 899.0
    e = Entries(np.array([0]), np.array([50]), np.array([1]), np.array([1000.0]),
                np.array([990.0]), np.array([1020.0]))  # fmt: skip
    x = walk(grid, e)
    assert (x.price[0], x.at[0], REASONS[x.reason[0]]) == (900.0, 50, "stop")


def test_a_share_trade_ends_at_its_stop_its_signal_or_its_last_day() -> None:
    days = np.arange(20)
    flat = np.full((20, 1), 100.0)
    p = g.Panel(days, ("A",), flat, flat + 1, flat - 1, flat.copy())
    wanted = np.zeros((20, 1), dtype=bool)
    wanted[15] = True
    h = multi_day.hold(p, wanted, 3, 2.0)
    assert (h.bought[0], h.sold[0], h.exit[0], bool(h.stopped[0])) == (16, 18, 100.0, False)
    p.low[17, 0] = p.open[17, 0] = 90.0  # opened under the stop at 96
    h = multi_day.hold(p, wanted, 3, 2.0)
    assert (h.sold[0], h.exit[0], bool(h.stopped[0])) == (17, 90.0, True)
    signal = np.zeros((20, 1), dtype=bool)
    signal[16] = True
    assert multi_day.hold(p, wanted, 3, 2.0, signal).sold[0] == 16
    wanted[:] = False
    wanted[18] = True  # bought on the last day: it has no end, so it is no result
    assert len(multi_day.hold(p, wanted, 3, 2.0)) == 0


# ---------------------------------------------------------------- the money


@pytest.mark.parametrize(("price", "size"), [(95.0, 10), (1500.0, 66), (240.0, 416)])
def test_costs_are_the_desks_own(price: float, size: int) -> None:
    turnover = np.array([price * size])
    mine = m._intraday(turnover, is_buy=True) + m._intraday(turnover, is_buy=False)
    assert mine[0] == pytest.approx(round_trip_costs(price, size, "buy"))
    for buying in (True, False):
        leg = compute_leg_costs(turnover=price * size, is_buy=buying, is_delivery=True)
        assert m._delivery(turnover, is_buy=buying)[0] == pytest.approx(leg.total)


def test_an_index_trade_is_one_option_inside_the_limits() -> None:
    f = frame(40, seed=4, start=25_000.0)
    grid = g.build("NIFTY", f)
    e = same_day.opening_range(grid, stop="far", target_r=None)
    x = walk(grid, e)
    vix = {int(d): 14.0 for d in grid.days[5:]}
    r = m.index_option(grid, e, x, vix, MONEY)
    assert len(r) + r.left_out == len(e)
    assert r.left_out >= 5 and len(r) > 20
    assert (r.risk <= MONEY.max_loss).all()
    # the option gains when the index went its way by a lot
    moved = (x.price - e.price) * e.side
    kept = np.isin(grid.days[e.row], r.day)
    assert np.corrcoef(moved[kept], r.gross)[0, 1] > 0.9
    none = m.index_option(grid, e, x, vix, replace(MONEY, option_cost=10.0))
    assert len(none) == 0 and none.left_out == len(e)


# ---------------------------------------------------------------- the verdict


def results(avg: float, *, days: int = 1800, spread: float = 1.0, last_year: float | None = None,
            held: float | None = None) -> m.Results:  # fmt: skip
    rng = np.random.default_rng(8)
    day = np.repeat(np.arange(days), 2)
    r = rng.normal(avg, spread, len(day))
    if last_year is not None:
        mine = day > days - 1 - j.YEAR_DAYS
        r[mine] = rng.normal(last_year, spread, int(mine.sum()))
    risk = np.full(len(day), 1000.0)
    kept = None if held is None else np.full(len(day), held * 1000.0)
    return m.Results(day, r * risk, risk, r * risk, held=kept)


def test_a_rule_that_makes_money_every_year_passes() -> None:
    v = j.judge(results(0.25), 1799)
    assert v.passed and v.hidden is not None and v.hidden["net"] > 0
    assert v.shown["t"] > 3 and len(v.years) == 4
    assert v.why == "it made money after costs in 5 of 5 years, the hidden one among them"


def test_luck_and_losses_fail_with_the_hidden_year_unopened() -> None:
    for r in (results(0.0), results(-0.1), results(0.02)):
        v = j.judge(r, 1799)
        assert not v.passed and v.hidden is None
    assert j.judge(results(0.4, days=30), 1799).why.startswith("only 60 trades")


def test_a_rule_that_stopped_working_fails_on_the_hidden_year() -> None:
    v = j.judge(results(0.25, last_year=-0.3), 1799)
    assert not v.passed and v.hidden is not None and v.hidden["net"] < 0
    assert v.why == "it lost money in the hidden year"


def test_a_rule_that_only_buys_must_beat_holding_the_list() -> None:
    assert j.judge(results(0.25, held=0.1), 1799).passed
    v = j.judge(results(0.25, held=0.5), 1799)
    assert not v.passed and v.why == "simply holding the same stocks made more"


def test_trades_of_one_day_count_as_one() -> None:
    values = np.array([1.0, 1.0, -0.5, -0.5, 0.8, 0.8])
    alone = j.clustered_t(values, np.arange(6))
    by_day = j.clustered_t(values, np.array([0, 0, 1, 1, 2, 2]))
    assert alone is not None and by_day is not None and by_day < alone
    assert j.clustered_t(values, np.zeros(6, dtype=int)) is None


# ---------------------------------------------------------------- the whole thing


def test_an_edge_that_is_there_is_found_and_none_is_found_in_noise() -> None:
    days = 370  # five years, every fifth day
    noise = {f"N{s}": frame(days, seed=s, every=5) for s in range(3)}
    trending = {f"T{s}": frame(days, seed=s, every=5, drift=0.00006) for s in range(3)}
    test = catalog.make(
        "opening_range", "stocks", {"minutes": 15, "stop": "far", "target_r": None, "until": 330}
    )
    (good,) = play([test], list(trending), trending.__getitem__, "VIX", MONEY)
    (bad,) = play([test], list(noise), noise.__getitem__, "VIX", MONEY)
    assert good.verdict.passed, good.verdict
    assert good.names == 3 and good.verdict.shown["trades"] > 500
    assert not bad.verdict.passed and bad.verdict.hidden is None


def test_every_standard_test_plays_and_a_stop_ends_it() -> None:
    names = {f"S{s}": frame(140, seed=s, every=13, gap=0.012) for s in range(3)}
    names |= {"NIFTY": frame(140, seed=8, start=25_000.0, every=13, gap=0.012)}
    names |= {"BANKNIFTY": frame(140, seed=9, start=55_000.0, every=13, gap=0.012)}
    names |= {"VIX": frame(140, seed=7, start=14.0, every=13)}
    money = replace(MONEY, lots={"NIFTY": 65, "BANKNIFTY": 30})
    steps: list[tuple[int, int]] = []
    none = frame(1)[:0]
    done = play(
        catalog.STANDARD, ["S0", "S1", "S2", "GONE"], lambda s: names.get(s, none), "VIX",
        money, progress=lambda a, b: steps.append((a, b)),
    )  # fmt: skip
    assert [p.test for p in done] == list(catalog.STANDARD)
    assert {p.names for p in done} == {2, 3}
    assert steps[-1] == (5, 6)
    with pytest.raises(Stopped, match="morning"):
        play(catalog.STANDARD, ["S0"], names.__getitem__, "VIX", money, stop=lambda: "morning")


# ---------------------------------------------------------------- what may be tested


def test_the_standard_list_is_inside_its_own_ranges() -> None:
    assert len({t.key for t in catalog.STANDARD}) == len(catalog.STANDARD) == 20
    for t in catalog.STANDARD:
        assert catalog.make(t.rule, t.universe, dict(t.params)) == t


@pytest.mark.parametrize(
    ("rule", "universe", "change", "said"),
    [
        ("martingale", "stocks", {}, "no rule"),
        ("gap", "shares", {}, "not tested on"),
        ("gap", "stocks", {"least": 40}, "least must be from"),
        ("gap", "stocks", {"way": "both"}, "way must be one of"),
        ("gap", "stocks", {"least": "1"}, "is not a number"),
        ("gap", "stocks", {"least": True}, "is not a number"),
        ("gap", "stocks", {"least": float("nan")}, "must be from"),
        ("gap", "stocks", {"leverage": 5}, "no setting"),
        ("gap", "stocks", {"least": None}, "is not a number"),
    ],
)
def test_nothing_outside_the_catalogue_is_a_test(
    rule: str, universe: str, change: dict[str, object], said: str
) -> None:
    params = {"way": "fade", "least": 1.0, "wait": 15, "stop_share": 0.35, "target_r": 2.0}
    with pytest.raises(ValueError, match=said):
        catalog.make(rule, universe, params | change)


def test_a_setting_is_brought_to_its_step() -> None:
    params = {"way": "fade", "least": 1.04, "wait": 17, "stop_share": 0.36, "target_r": None}
    read = dict(catalog.make("gap", "stocks", params).params)
    assert read == {"way": "fade", "least": 1.0, "wait": 15, "stop_share": 0.35, "target_r": None}
    assert FLAT == 354
