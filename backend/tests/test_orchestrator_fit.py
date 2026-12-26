"""What fits the money: one lot against the operator's limits, the narrower option trade tried when
one is too big, a past day priced from NSE's closes, and what the day's watch list leaves out."""

from datetime import date, datetime, timedelta

import pytest

from src.core.config import get_settings
from src.core.roles import Role
from src.data import fo_prices
from src.data.fo_prices import DayPrices, Quote, Underlying
from src.engine.daytrade import derivatives as dv
from src.engine.options_pricing import black_scholes_price
from src.orchestrator import fit
from src.orchestrator import instruments as ins
from src.orchestrator.loop import Orchestrator, recorded_day_sessions, regular_session
from src.orchestrator.states import state_at
from src.orchestrator.trading import Limits, Trader, position_from, position_state
from src.orchestrator.watch import choose
from tests.test_orchestrator_research import _token
from tests.test_orchestrator_trading import (  # noqa: F401
    DAY,
    a_signal,
    at,
    breakout_day,
    lenient,
    opened,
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
    # NIFTY's bought option and its two-strike spread are too big: one strike wide fits
    assert "sell 26050 CE" in by["NIFTY"].up.words and by["NIFTY"].up.loss <= 2_500
    assert fit.counts(rows) == {"names": 3, "shares": 1, "futures": 0, "options": 2}
    assert "a future 0, an option trade 2" in fit.said(day, rows, Limits.resolve())
    assert fit.survey(tmp_path, FRIDAY + timedelta(days=30), Limits.resolve()) is None


def test_the_watch_list_leaves_out_what_nothing_fits(board, tmp_path):
    def out(**more):
        return fit.left_out(tmp_path, DAY, Limits.resolve(more))

    assert set(out(index_instrument="futures")) == {"DEARCO", "NIFTY"}
    assert "of the NIFTY future (65) is worth" in out(index_instrument="futures")["NIFTY"]
    assert set(out(index_instrument="options")) == {"DEARCO"}
    assert set(out(instrument="futures")) == {"UPCO", "DEARCO", "NIFTY"}
    assert set(out(instrument="options")) == {"DEARCO"}
    assert "DEARCO" not in out(max_position_pct=20)


def test_a_name_left_out_gives_its_place_to_the_next_most_traded():
    source = breakout_day()
    first, turnover, missed = choose(source, DAY, at(9, 31), 1)
    assert len(first) == 1 and missed == []
    second, _, gave_up = choose(source, DAY, at(9, 31), 1, leave_out={first[0]: "too dear"})
    assert second != first and gave_up == first
    # when nothing fits, the setups are still noted
    everything = dict.fromkeys(source.symbols(DAY), "too dear")
    assert choose(source, DAY, at(9, 31), 1, leave_out=everything) == (first, turnover, [])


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


async def test_a_replayed_setup_trades_as_the_option_spread_that_fits(db_session_factory, board):
    trader = Trader(
        db_session_factory, mode="replay", run_id=None,
        overrides={"instrument": "options", "max_loss_per_trade": 800},
    )  # fmt: skip
    out = await opened(trader, upco_source([1001.0, 1004.0]), a_signal())
    chosen = next(d for d in out if d.step == "instrument")
    assert chosen.verdict == "chosen" and chosen.details["structure"] == "debit_spread"
    assert "NSE's closing prices of 11 Dec" in chosen.reason
    size = next(d for d in out if d.step == "size")
    assert size.verdict == "pass" and size.details["max_loss"] <= 800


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
