"""What fits the money: one lot against the operator's limits, the narrower option trade tried when
one is too big, a past day priced from NSE's closes, and what the day's watch list leaves out."""

import re
from dataclasses import replace
from datetime import date, datetime, time, timedelta

import pytest

from src.brokers.base import BrokerQuote
from src.core.config import get_settings
from src.core.roles import Role
from src.data import fo_prices
from src.data.fo_prices import DayPrices, Quote, Underlying
from src.engine.daytrade import derivatives as dv
from src.engine.options_pricing import black_scholes_price
from src.models.orchestrator_trade import OrchestratorTrade
from src.orchestrator import fit
from src.orchestrator import instruments as ins
from src.orchestrator.loop import Orchestrator, recorded_day_sessions, regular_session
from src.orchestrator.states import state_at
from src.orchestrator.trading import Limits, Trader, position_from, position_state
from src.orchestrator.watch import choose
from tests.test_orchestrator_fno import FakeBroker
from tests.test_orchestrator_research import _token
from tests.test_orchestrator_trading import (  # noqa: F401
    DAY,
    Source,
    a_signal,
    at,
    breakout_day,
    closed_row,
    history,
    lenient,
    opened,
    today_bars,
    upco_source,
)

FRIDAY, EXPIRY = date(2026, 12, 11), date(2026, 12, 29)
RATE = 0.07


def listed(
    symbol: str = "UPCO", spot: float = 1000.0, lot: int = 50, step: float = 10.0,
    vol: float = 0.25, *, index: bool = False, untraded: tuple[float, ...] = (),
) -> Underlying:  # fmt: skip
    """Its contracts at Friday's close: strikes a little dearer in volatility below the price."""
    years = dv.years_to(EXPIRY, datetime.combine(FRIDAY, dv.EXPIRY_CLOSE))
    options = {}
    for i in range(-8, 9):
        k = spot + i * step
        for side in ("CE", "PE"):
            price = black_scholes_price(
                option_type=side, spot=spot, strike=k, time_to_expiry=years, rate=RATE,
                vol=vol - i * 0.002,
            )  # fmt: skip
            options[(side, k)] = Quote(price, 0 if k in untraded else 100)
    return Underlying(symbol, spot, lot, index, {EXPIRY: Quote(spot + 6, 10)}, {EXPIRY: options})


def money(loss: float = 2_500.0, pct: float = 10.0) -> ins.Money:
    return ins.Money(500_000.0, loss, pct)


def option(u: Underlying, direction="up", spot=1000.0, structure="auto", **more) -> ins.Position:
    asked = {"structure": structure, "max_iv": 60, "min_days": 3, "rate": RATE, "money": money()}
    return ins.market_option(u, FRIDAY, direction, spot, at(10, 0), 0.25, **{**asked, **more})


# ---------------------------------------------------------------- one lot, and narrower


def test_an_option_trade_too_big_is_tried_narrower_before_it_is_given_up():
    u = listed()
    assert option(u).structure == "long"
    two = option(u, money=money(800))
    assert two.structure == "debit_spread" and [leg.strike for leg in two.legs] == [1000, 1020]
    one = option(u, money=money(450))
    assert [leg.strike for leg in one.legs] == [1000, 1010]
    down = option(u, "down", money=money(450))
    assert [(leg.option_type, leg.strike) for leg in down.legs] == [("PE", 1000), ("PE", 990)]
    with pytest.raises(ins.Unavailable, match="one lot of 50 .* over the ₹100 a trade may lose"):
        option(u, money=money(100))


def test_a_structure_the_operator_picked_stays_that_structure():
    u = listed()
    with pytest.raises(ins.Unavailable, match="over the ₹800"):
        option(u, structure="long", money=money(800))
    credit = option(u, structure="credit_spread", money=money(450))
    assert [leg.label() for leg in credit.legs] == ["sell 1000 PE", "buy 990 PE"]
    assert ins.candidates("auto", 0.5, 0.2)[0] == ("debit_spread", 2)  # dear options: a spread
    assert ins.candidates("long", 0.2, None) == [("long", 0)]


def test_the_position_limit_holds_an_option_trade_too():
    with pytest.raises(ins.Unavailable, match="ties up .* a position may hold"):
        option(listed(), structure="long", money=ins.Money(5_000.0, 2_500.0, 10.0))


def test_rupees_are_grouped_as_they_are_in_india():
    assert [ins.rupees(x) for x in (0, 999.6, 50_000, 1_645_137.2, -12_345_678)] == [
        "₹0", "₹1,000", "₹50,000", "₹16,45,137", "-₹1,23,45,678"
    ]  # fmt: skip


def test_a_future_counts_at_its_whole_value():
    u = listed()
    with pytest.raises(ins.Unavailable, match="is worth ₹50,300, over the ₹50,000"):
        ins.market_future(u, FRIDAY, 1000.0, DAY, 3, money())
    fits = ins.market_future(u, FRIDAY, 1000.0, DAY, 3, money(pct=20))
    assert fits.basis == 6.0 and fits.unit_value(1010.0, at(11, 0)) == 1016.0
    assert fits.modelled and "11 Dec" in fits.price_source
    with pytest.raises(ins.Unavailable, match="no UPCO future"):
        ins.market_future(u, FRIDAY, 1000.0, DAY, 90, None)


# ---------------------------------------------------------------- an index's option, at the stop


def nifty() -> Underlying:
    return listed("NIFTY", 26_000.0, 65, 50.0, 0.12, index=True)


def levels(stop: float = 25_950.0, target: float = 26_100.0, entry: float = 26_000.0) -> ins.Levels:
    return ins.Levels(entry, stop, target, at(10, 0), time(15, 10))


def index_option(lv: ins.Levels, *, cost: float = 20_000.0, loss: float = 2_500.0, **more):
    asked = {"gap_pct": 0.2, "money": ins.Money(500_000.0, loss, 20.0, cost), "levels": lv}
    return option(nifty(), spot=lv.entry, **{**asked, **more})


def test_a_bought_index_option_is_judged_by_what_it_loses_at_the_stop():
    call = index_option(levels())
    assert (call.structure, call.legs[0].strike, call.at_stop) == ("long", 26_000, True)
    whole = ins.entry_value(call, 26_000.0, at(10, 0)) * 65
    lost = ins.lot_loss_at_stop(call, levels())
    assert 1_000 < lost < 2_500 < whole < 20_000
    # the day's lost time and both ways' costs are in it: it loses even with the price unmoved
    assert ins.lot_result(call, levels(), 26_000.0) < 0 < ins.lot_result(call, levels(), 26_100.0)
    # one paid for whole, as a stock's option is, would have been over the limit
    with pytest.raises(ins.Unavailable, match="can lose .* over the ₹2,500"):
        option(nifty(), spot=26_000.0, structure="long")


def test_an_option_that_loses_or_costs_too_much_gives_way_to_one_further_out():
    far_stop = index_option(levels(25_900.0, 26_200.0))
    assert far_stop.legs[0].strike == 26_300
    cheaper = index_option(levels(), cost=12_000)
    assert cheaper.legs[0].strike == 26_200
    put = index_option(levels(26_100.0, 25_800.0), direction="down", cost=12_000)
    assert put.legs[0].option_type == "PE" and put.legs[0].strike < 26_000
    with pytest.raises(ins.Unavailable, match="costs ₹.* over the ₹1,000 an option trade may cost"):
        index_option(levels(), cost=1_000)
    with pytest.raises(ins.Unavailable, match="can lose .* at the stop .*; no other strike"):
        index_option(levels(), loss=300)


def test_an_option_trade_that_loses_even_at_its_target_is_not_taken():
    near = ins.Levels(1000.0, 995.0, 1010.0, at(10, 0), time(15, 10))
    with pytest.raises(ins.Unavailable, match="after costs even at its target"):
        option(listed(), money=money(800), levels=near, gap_pct=1.0)
    wide = ins.Levels(1000.0, 990.0, 1020.0, at(10, 0), time(15, 10))
    stock = option(listed(), money=money(800), levels=wide, gap_pct=0.2)
    # a stock's option keeps the stricter rule: all of what it can lose
    assert stock.structure == "debit_spread" and stock.at_stop is False


class Chain(FakeBroker):
    """NIFTY's chain at the broker, each contract with a bid and an ask of its own."""

    def __init__(self, bid: float | None = 0.99, ask: float | None = 1.01, future=26_020.0) -> None:
        super().__init__()
        self.sides, self.future, self.asked = (bid, ask), future, []
        self.now = at(10, 0)
        self.spot = 26_000.0

    def last(self, side: str, strike: float) -> float:
        years = dv.years_to(self.expiry, self.now)
        return black_scholes_price(
            option_type=side, spot=self.spot, strike=strike, time_to_expiry=years, rate=RATE,
            vol=0.12,
        )  # fmt: skip

    async def get_futures_contracts(self, underlying):
        found = await super().get_futures_contracts(underlying)
        return [replace(c, lot_size=65) for c in found]

    async def get_option_contracts(self, underlying):
        found = await super().get_option_contracts(underlying)
        return [
            replace(
                found[0], symbol=f"NFO:{k}{side}", underlying=underlying, strike=float(k),
                option_type=side, lot_size=65,
            )
            for k in range(25_500, 26_501, 50)
            for side in ("CE", "PE")
        ]  # fmt: skip

    async def get_option_chain(self, underlying, expiry):
        entry = (await super().get_option_chain(underlying, expiry))[0]
        return [
            replace(
                entry, strike=float(k), call_symbol=f"{k}CE", put_symbol=f"{k}PE",
                call_ltp=self.last("CE", k), put_ltp=self.last("PE", k),
            )
            for k in range(25_500, 26_501, 50)
        ]  # fmt: skip

    async def get_quote(self, symbol: str) -> BrokerQuote:
        self.asked.append(symbol)
        if symbol.endswith("FUT"):
            return BrokerQuote(symbol, self.future, None, None, self.now)
        name = symbol.removeprefix("NFO:")
        last = self.last(name[-2:], float(name[:-2]))
        bid, ask = (s and last * s for s in self.sides)
        return BrokerQuote(symbol, last, bid, ask, self.now)


async def live(broker, lv: ins.Levels | None = None, cost: float = 20_000.0) -> ins.Position:
    return await ins.live_option(
        broker, "NIFTY", "up", 26_000.0, at(10, 0), 0.12, structure="auto", max_iv=60, min_days=3,
        rate=RATE, money=ins.Money(500_000.0, 2_500.0, 20.0, cost), gap_pct=0.2,
        levels=lv or levels(),
    )  # fmt: skip


async def test_a_real_index_option_is_bought_at_the_ask_and_worth_the_bid():
    broker = Chain()
    call = await live(broker)
    last = broker.last("CE", 26_000)
    assert call.quote_symbol == "NFO:26000CE" and call.gap_pct == 0.0 and not call.modelled
    assert ins.entry_value(call, 26_000.0, at(10, 0)) == pytest.approx(last * 1.01)
    assert call.unit_value(26_000.0, at(10, 0)) == pytest.approx(last * 0.99)
    assert "asking price" in call.price_source
    # a gap this wide makes every trade a loss: refused at the price really paid
    with pytest.raises(ins.Unavailable, match="can lose .* at the stop with costs, over"):
        await live(Chain(0.5, 1.01))
    with pytest.raises(ins.Unavailable, match="costs ₹.* over the ₹20,000 an option trade may"):
        await live(Chain(0.99, 5.0))
    # too dear at the ask, so the strikes further out are asked for, one after the other
    dear = Chain(1.0, 1.06)
    assert (await live(dear)).legs[0].strike == 26_200
    assert dear.asked == [f"NFO:{strike}CE" for strike in range(26_000, 26_201, 50)]


async def test_an_index_option_with_no_bid_and_ask_keeps_the_chains_price_and_says_so():
    broker = Chain(None, None)
    call = await live(broker)
    assert call.fill is None and call.gap_pct == 0.2 and call.quote_symbol == "NFO:26000CE"
    assert ins.entry_value(call, 26_000.0, at(10, 0)) == pytest.approx(broker.last("CE", 26_000))
    assert "the broker gave no bid and ask for it" in call.price_source

    async def down(symbol):
        raise ConnectionError("no route")

    broker.get_quote = down  # type: ignore[method-assign]
    assert (await live(broker)).fill is None


# ---------------------------------------------------------------- a past day's prices


def test_a_past_option_keeps_each_strikes_own_volatility_and_moves_with_the_price():
    u = listed()
    spread = option(u, money=money(800))
    assert spread.leg_vols == pytest.approx((0.25, 0.246), abs=1e-3)
    assert spread.modelled and "NSE's closing prices of 11 Dec" in spread.price_source
    assert spread.unit_value(1020, at(11, 0)) > spread.unit_value(1000, at(10, 0)) > 0
    assert option(u, spot=1034.0, money=money(450)).legs[0].strike == 1030  # the nearest listed


def test_a_contract_nobody_traded_is_not_traded_here_either():
    with pytest.raises(ins.Unavailable, match="nobody traded the UPCO 1000 CE on 11 Dec"):
        option(listed(untraded=(1000.0,)))
    # the two-strike spread needs 1020: the one-strike one is still there
    tight = option(listed(untraded=(1020.0,)), structure="debit_spread")
    assert [leg.strike for leg in tight.legs] == [1000, 1010]
    with pytest.raises(ins.Unavailable, match="no UPCO option had 60 days"):
        option(listed(), min_days=60)
    with pytest.raises(ins.Unavailable, match="over the 10% most"):
        option(listed(), max_iv=10)


def test_crossing_the_gap_between_bid_and_ask_is_a_cost_both_ways():
    free, real = option(listed()), option(listed(), gap_pct=1.0)
    paid = real.leg_prices(1000.0, at(10, 0))[0] * 50
    for opening in (True, False):
        extra = real.costs(1000.0, at(10, 0), 50, opening=opening, side="buy") - free.costs(
            1000.0, at(10, 0), 50, opening=opening, side="buy"
        )
        assert extra == pytest.approx(paid / 100)


def test_a_kept_position_is_valued_the_same_after_a_restart():
    spread = option(listed(), money=money(800), gap_pct=1.0)

    class Row:
        symbol = "UPCO"
        details = {"position": position_state(spread)}

    again = position_from(Row())
    assert (again.leg_vols, again.gap_pct) == (spread.leg_vols, 1.0)
    assert again.unit_value(1011.0, at(11, 0)) == spread.unit_value(1011.0, at(11, 0))


# ---------------------------------------------------------------- the day's check


@pytest.fixture
def board(monkeypatch, tmp_path, lenient):  # noqa: F811
    """Friday's closes: UPCO cheap, DEARCO over the position limit, NIFTY, and an index the desk
    does not watch."""
    kept = DayPrices(
        FRIDAY,
        {
            "UPCO": listed(),
            "DEARCO": listed("DEARCO", 60_000.0, 25, 500.0),
            "NIFTY": listed("NIFTY", 26_000.0, 65, 50.0, 0.12, index=True),
            "FINNIFTY": listed("FINNIFTY", 27_000.0, 60, 50.0, index=True),
        },
    )
    fit._survey.cache_clear()
    monkeypatch.setattr(lenient, "data_lake_path", str(tmp_path))
    monkeypatch.setattr(lenient, "orchestrator_max_position_pct", 10.0)
    monkeypatch.setattr(lenient, "orchestrator_option_structure", "auto")
    monkeypatch.setattr(lenient, "orchestrator_option_slippage_pct", 0.25)
    monkeypatch.setattr(fo_prices, "kept_days", lambda root: [FRIDAY])
    monkeypatch.setattr(fo_prices, "load", lambda root, day: kept)
    monkeypatch.setattr(fo_prices, "written", lambda root, day: 1)
    yield kept
    fit._survey.cache_clear()


def test_every_name_is_judged_against_the_limits(board, tmp_path):
    day, rows = fit.survey(tmp_path, DAY, Limits.resolve())
    by = {f.symbol: f for f in rows}
    assert day == FRIDAY and set(by) == {"UPCO", "DEARCO", "NIFTY"}
    assert by["UPCO"].share.fits and by["UPCO"].up.fits and by["UPCO"].down.fits
    assert not by["UPCO"].future.fits and by["UPCO"].future.tied_up == 50_300.0
    assert "over the ₹50,000 a position may hold" in by["DEARCO"].share.words
    assert by["NIFTY"].share.words == "An index cannot be bought as shares"
    # NIFTY's nearest option costs more than ₹20,000 with the gap: the next one out fits
    assert by["NIFTY"].up.words.startswith("Buy 26050 CE, 29 Dec: one lot of 65 costs about ₹18,9")
    assert by["NIFTY"].up.loss is None and by["NIFTY"].up.tied_up <= 20_000
    assert fit.counts(rows) == {"names": 3, "shares": 1, "futures": 0, "options": 2}
    assert "a future 0, an option trade 2" in fit.said(day, rows, Limits.resolve())
    assert fit.survey(tmp_path, FRIDAY + timedelta(days=30), Limits.resolve()) is None


def test_the_watch_list_leaves_out_what_nothing_fits(board, tmp_path):
    def out(**more):
        return fit.left_out(tmp_path, DAY, Limits.resolve(more))

    assert set(out(index_instrument="futures")) == {"DEARCO", "NIFTY"}
    assert "of the NIFTY future (65) is worth" in out(index_instrument="futures")["NIFTY"]
    assert set(out(index_instrument="options")) == {"DEARCO"}
    assert set(out(index_instrument="fits")) == {"DEARCO"}
    neither = out(index_instrument="fits", max_option_cost=1_000)["NIFTY"]
    assert "of the NIFTY future (65) is worth" in neither and "an option trade may cost" in neither
    assert set(out(instrument="futures")) == {"UPCO", "DEARCO", "NIFTY"}
    assert set(out(instrument="options")) == {"DEARCO"}
    assert "DEARCO" not in out(max_position_pct=20)


def test_the_plan_says_when_only_one_way_of_an_index_fits(board, tmp_path):
    def plans(**more):
        lim = Limits.resolve({"index_instrument": "fits", "max_option_cost": 20_000, **more})
        return fit.index_plans(tmp_path, DAY, lim)

    # a call and a put cost different money, and both are said
    assert re.search(r"buy one option instead \(about ₹1.* to ₹1.* a lot\)\.$", plans()["NIFTY"])
    puts = plans(max_option_cost=10_000)["NIFTY"]
    assert "Only setups that point down can: one lot of 65 (buy 26000 CE) costs ₹" in puts
    assert plans(max_option_cost=1_000) == {} and plans(index_instrument="options") == {}
    assert plans(max_position_pct=100, capital=5_000_000) == {}  # the future fits: nothing to say


def test_a_name_left_out_gives_its_place_to_the_next_most_traded():
    source = breakout_day()
    first, turnover, missed = choose(source, DAY, at(9, 31), 1)
    assert len(first) == 1 and missed == []
    second, _, gave_up = choose(source, DAY, at(9, 31), 1, leave_out={first[0]: "too dear"})
    assert second != first and gave_up == first
    # when nothing fits, the setups are still noted
    everything = dict.fromkeys(source.symbols(DAY), "too dear")
    assert choose(source, DAY, at(9, 31), 1, leave_out=everything) == (first, turnover, [])


def a_day_with_new_names(*new: str, past: int = 0):
    """`breakout_day` with names traded more than any of its own that have `past` sessions."""
    source = breakout_day()
    quiet = source.today["QUIETCO"]
    for n, name in enumerate(new, start=2):
        source.today[name] = [replace(b, volume=b.volume * 10 * n) for b in quiet]
        kept = sorted({b.start.date() for b in source.past["QUIETCO"]})[-past:] if past else []
        source.past[name] = [b for b in source.past["QUIETCO"] if b.start.date() in kept]
    reads: list[list[str]] = []
    whole = source.history

    def history(day, symbols, sessions):
        reads.append(list(symbols))
        return whole(day, symbols, sessions)

    source.history = history  # type: ignore[method-assign]
    return source, reads


async def first_words(db_session_factory, source, *, count: int = 2, playbooks: bool = True):
    orch = Orchestrator(
        db_session_factory, source, mode="replay", sessions=recorded_day_sessions(DAY),
        watch_count=lambda: count, playbooks=lambda: playbooks, record=False,
    )  # fmt: skip
    said = await orch.tick(at(9, 31), enabled=True)
    return orch, next(d for d in said if d.step == "watchlist"), next(
        d for d in said if d.step == "plan"
    )  # fmt: skip


async def test_a_stock_too_new_for_its_odds_gives_its_place_to_the_next(db_session_factory):
    """30 Dec 2026: three of the ten watched stocks had just joined the F&O list, and every setup
    in them was refused for want of 20 past sessions."""
    source, reads = a_day_with_new_names("NEWCO")
    orch, chosen, plan = await first_words(db_session_factory, source)
    assert orch._watch.symbols == ["UPCO", "QUIETCO"]
    assert (
        "NEWCO gave up its place: no full past session of it is kept, and its odds need 20."
        in chosen.reason
    )
    assert chosen.details["left_out"].keys() == {"NEWCO"}
    assert "NEWCO was among the most traded, but has too few past sessions" in plan.reason
    # each stock's past is read once, and the trader works from what the choice read
    assert len(reads) == 2 and sorted(reads[0] + reads[1]) == [
        "BANKNIFTY", "NEWCO", "NIFTY", "QUIETCO", "UPCO"
    ]  # fmt: skip
    history = orch.trader.book.history
    assert set(history) == {"UPCO", "QUIETCO"} and all(history.values())


async def test_the_words_count_what_is_kept_and_name_every_new_stock(db_session_factory):
    source, _ = a_day_with_new_names("NEWCO", "OTHERCO", past=1)
    orch, chosen, plan = await first_words(db_session_factory, source)
    assert orch._watch.symbols == ["UPCO", "QUIETCO"]
    assert "NEWCO gave up its place: only 1 full past session of it is kept" in chosen.reason
    assert "OTHERCO, NEWCO were among the most traded, but have too few" in plan.reason
    assert "so the next most traded took their places." in plan.reason
    source, _ = a_day_with_new_names("NEWCO", past=19)
    orch, chosen, _ = await first_words(db_session_factory, source)
    assert "only 19 full past sessions of it are kept" in chosen.reason
    source, _ = a_day_with_new_names("NEWCO", past=20)
    orch, chosen, _ = await first_words(db_session_factory, source)
    assert "NEWCO" in orch._watch.symbols and "gave up" not in chosen.reason


async def test_a_single_place_is_not_kept_by_a_new_stock(db_session_factory):
    source, _ = a_day_with_new_names("NEWCO")
    orch, _, _ = await first_words(db_session_factory, source, count=1)
    assert orch._watch.symbols == ["UPCO"]


async def test_with_nobodys_history_the_choice_stays_the_most_traded(db_session_factory):
    source, reads = a_day_with_new_names("NEWCO")
    source.past = {}
    orch, chosen, plan = await first_words(db_session_factory, source)
    assert orch._watch.symbols == ["NEWCO", "UPCO"] and "gave up" not in chosen.reason
    assert "too few past sessions" not in plan.reason
    assert len(reads) == 2  # it does not go through every name on the list


async def test_no_history_is_read_when_nothing_is_traded_and_a_failure_stops_nothing(
    db_session_factory, monkeypatch
):
    source, reads = a_day_with_new_names("NEWCO")
    orch, _, _ = await first_words(db_session_factory, source, playbooks=False)
    assert orch._watch.symbols == ["NEWCO", "UPCO"] and reads == []

    async def unreadable(*args):
        raise OSError("no such disk")

    from src.orchestrator import loop

    monkeypatch.setattr(loop, "past_sessions", unreadable)
    orch, chosen, _ = await first_words(db_session_factory, source)
    assert orch._watch.symbols == ["NEWCO", "UPCO"] and "gave up" not in chosen.reason


async def test_the_days_first_words_say_what_was_left_out(db_session_factory, board, monkeypatch):
    source = breakout_day()
    top = choose(source, DAY, at(9, 31), 1)[0][0]
    board.underlyings[top] = listed(top, 60_000.0, 25, 500.0)
    monkeypatch.setattr(get_settings(), "orchestrator_index_instrument", "futures")
    orch = Orchestrator(
        db_session_factory, source, mode="replay", sessions=recorded_day_sessions(DAY),
        watch_count=lambda: 1, playbooks=lambda: True, record=False,
    )  # fmt: skip
    said = await orch.tick(at(9, 31), enabled=True)
    chosen = next(d for d in said if d.step == "watchlist")
    assert f"{top} gave up its place: one share costs ₹60,000" in chosen.reason
    assert chosen.details["left_out"].keys() == {top}
    notes = await orch._plan(at(9, 31), state_at(at(9, 31), regular_session(DAY)), [], ["NIFTY"])
    assert "NIFTY and BANKNIFTY as their futures" in notes.reason
    assert "NIFTY is only watched: one lot of the NIFTY future (65) is worth" in notes.reason
    monkeypatch.setattr(get_settings(), "orchestrator_index_instrument", "fits")
    monkeypatch.setattr(get_settings(), "orchestrator_max_option_cost", 20_000.0)
    plan = await orch._plan(at(9, 31), state_at(at(9, 31), regular_session(DAY)), [], ["NIFTY"])
    assert "NIFTY and BANKNIFTY as a future or an option, whatever fits" in plan.reason
    assert (
        "NIFTY: one future is worth ₹16,90,390, too big for your limit, so its setups buy one "
        "option instead (about ₹1"
    ) in plan.reason and "only watched" not in plan.reason
    monkeypatch.setattr(get_settings(), "orchestrator_max_option_cost", 1_000.0)
    none = await orch._plan(at(9, 31), state_at(at(9, 31), regular_session(DAY)), [], ["NIFTY"])
    assert "NIFTY is only watched unless prices move: one lot of the NIFTY future" in none.reason
    assert "over the ₹1,000 an option trade may cost" in none.reason


async def test_a_replayed_setup_trades_as_the_option_spread_that_fits(db_session_factory, board):
    trader = Trader(
        db_session_factory, mode="replay", run_id=None,
        overrides={"instrument": "options", "max_loss_per_trade": 800},
    )  # fmt: skip
    out = await opened(trader, upco_source([1001.0, 1004.0]), a_signal(stop=990.0))
    chosen = next(d for d in out if d.step == "instrument")
    assert chosen.verdict == "chosen" and chosen.details["structure"] == "debit_spread"
    assert "NSE's closing prices of 11 Dec" in chosen.reason
    size = next(d for d in out if d.step == "size")
    assert size.verdict == "pass" and size.details["max_loss"] <= 800


# ---------------------------------------------------------------- an index setup, start to finish


def nifty_source(after: list[float]) -> Source:
    closes = [26_000.0] * 45 + after
    return Source({"NIFTY": today_bars(closes)}, {"NIFTY": history(26_000.0)})


NIFTY_SETUP = {"symbol": "NIFTY", "price": 26_000.0, "stop": 25_950.0}
FITS = {"index_instrument": "fits", "max_position_pct": 20, "index_min_expected_r": -1.0}


async def play(trader: Trader, source: Source, upto: datetime) -> list:
    said, now = [], at(10, 0)
    while now < upto:
        now += timedelta(minutes=1)
        said += await trader.manage(source, now, state_at(now, regular_session(DAY)))
    return said


async def test_an_index_setup_buys_one_option_when_the_future_is_too_big(db_session_factory, board):
    trader = Trader(db_session_factory, mode="replay", run_id=None, overrides=FITS)
    source = nifty_source([26_000.0, 26_040.0, 26_101.0, 26_101.0])
    out = await opened(trader, source, a_signal(**NIFTY_SETUP))
    by = {d.step: d for d in out}
    assert by["instrument"].verdict == "chosen" and by["instrument"].details["kind"] == "option"
    assert "buy 26" in by["instrument"].details["contract"]
    # its costs are in the odds, and its loss is what it loses at the stop
    assert by["odds"].details["avg_R_after_costs"] < by["odds"].details["avg_R"]
    assert by["size"].details["max_loss"] <= 2_500 and "at the stop with costs" in by["size"].reason
    assert by["size"].details["cost_r"] > 0
    assert out[-1].step == "order", out[-1].reason
    assert trader.book.placed[-1].max_loss <= 2_500  # what the day's loss counts
    await play(trader, source, at(10, 5))
    row = await closed_row(db_session_factory)
    assert row.exit_reason == "target" and row.net_pnl > 0 and row.instrument == "option"


async def test_an_index_setup_nothing_fits_names_both(db_session_factory, board):
    trader = Trader(
        db_session_factory, mode="replay", run_id=None, overrides={**FITS, "max_option_cost": 900}
    )
    out = await opened(trader, nifty_source([26_000.0] * 5), a_signal(**NIFTY_SETUP))
    assert (out[-1].step, out[-1].verdict) == ("instrument", "skipped")
    assert "of the NIFTY future (65) is worth" in out[-1].reason
    assert "over the ₹900 an option trade may cost" in out[-1].reason
    # a future that fits is taken before any option
    roomy = {**FITS, "max_position_pct": 100, "capital": 5_000_000, "max_loss_per_trade": 10_000}
    trader = Trader(db_session_factory, mode="replay", run_id=None, overrides=roomy)
    out = await opened(trader, nifty_source([26_000.0] * 5), a_signal(**NIFTY_SETUP))
    assert next(d for d in out if d.step == "instrument").details["kind"] == "future"


async def test_an_index_has_a_least_result_of_its_own(db_session_factory, board):
    lim = Limits.resolve({"min_expected_r": 0.1, "index_min_expected_r": 0.0})
    assert lim.least_r("NIFTY") == (0.0, "index_min_expected_r")
    assert lim.least_r("UPCO") == (0.1, "min_expected_r")
    assert Limits.resolve({"min_expected_r": 0.1}).least_r("BANKNIFTY") == (0.1, "min_expected_r")
    strict = {**FITS, "index_min_expected_r": 1.9}
    trader = Trader(db_session_factory, mode="replay", run_id=None, overrides=strict)
    out = await opened(trader, nifty_source([26_000.0] * 5), a_signal(**NIFTY_SETUP))
    assert (out[-1].step, out[-1].verdict) == ("odds", "skipped")
    assert out[-1].details["guard"] == "index_min_expected_r"


async def test_a_paper_index_option_uses_the_brokers_bid_and_outlives_a_restart(
    db_session_factory, board
):
    broker = Chain(0.998, 1.002)

    def desk() -> Trader:
        trader = Trader(
            db_session_factory, mode="paper", run_id=None, reader=broker, overrides=FITS
        )

        async def gate_ok(*args, **kwargs):
            return None

        trader._gate = gate_ok  # type: ignore[method-assign]
        return trader

    source = nifty_source([26_000.0, 26_040.0, 26_050.0, 26_101.0, 26_101.0])
    first = desk()
    out = await opened(first, source, a_signal(**NIFTY_SETUP))
    assert out[-1].step == "order", out[-1].reason
    bought = first.book.open["NIFTY"]
    assert bought.entry_value == pytest.approx(
        broker.last("CE", bought.position.legs[0].strike) * 1.002
    )
    # restarted with the trade open: it is found again, contract and all
    again = desk()
    again.start_day(DAY, {"fno_ban": frozenset(), "results": frozenset()})
    assert await again.resume() == 1
    kept = again.book.open["NIFTY"].position
    assert kept == replace(bought.position, entry_prices=kept.entry_prices)
    assert kept.at_stop and kept.quote_symbol == bought.position.quote_symbol
    broker.now, broker.spot, broker.asked = at(10, 2), 26_040.0, []
    await play(again, source, at(10, 2))
    assert set(broker.asked) == {kept.quote_symbol}
    async with db_session_factory() as db:
        marked = await db.get(OrchestratorTrade, bought.id)
    strike = kept.legs[0].strike
    assert marked.mark_value == pytest.approx(broker.last("CE", strike) * 0.998)
    broker.now, broker.spot = at(10, 4), 26_101.0
    now = at(10, 4)
    said = await again.manage(source, now, state_at(now, regular_session(DAY)))
    assert said[-1].verdict == "target" and "at what buyers bid" in said[-1].reason
    row = await closed_row(db_session_factory)
    assert row.exit_value == pytest.approx(broker.last("CE", strike) * 0.998)
    assert row.net_pnl == pytest.approx((row.exit_value - row.entry_value) * 65 - row.costs)


async def test_an_exit_never_waits_for_a_quote(db_session_factory, board):
    broker = Chain(0.998, 1.002)
    trader = Trader(db_session_factory, mode="paper", run_id=None, reader=broker, overrides=FITS)

    async def gate_ok(*args, **kwargs):
        return None

    trader._gate = gate_ok  # type: ignore[method-assign]
    source = nifty_source([26_000.0, 25_940.0, 25_940.0])
    out = await opened(trader, source, a_signal(**NIFTY_SETUP))
    assert out[-1].step == "order", out[-1].reason

    async def down(symbol):
        raise ConnectionError("no route")

    broker.get_quote = down  # type: ignore[method-assign]
    said = await play(trader, source, at(10, 4))
    assert said[-1].verdict == "stop" and "by the model (no bid was read)" in said[-1].reason
    row = await closed_row(db_session_factory)
    assert row.status == "closed" and -2_500 <= row.net_pnl < 0


async def test_the_page_reads_what_fits(client, make_user, board, monkeypatch):
    headers = await _token(client, make_user, "fits@example.com", Role.READ_ONLY_AUDITOR)
    monkeypatch.setattr(fo_prices, "day_before", lambda root, day: FRIDAY)
    got = (await client.get("/api/v1/research/fits", headers=headers)).json()
    assert (got["day"], got["max_loss"], got["position"]) == ("2026-12-11", 2_500.0, 50_000.0)
    assert got["counts"]["names"] == 3 and got["rows"][0]["symbol"] == "DEARCO"
    assert got["rows"][0]["share"]["fits"] is False
    monkeypatch.setattr(fo_prices, "day_before", lambda root, day: None)
    empty = (await client.get("/api/v1/research/fits", headers=headers)).json()
    assert empty["day"] is None and empty["rows"] == [] and empty["counts"]["names"] == 0
