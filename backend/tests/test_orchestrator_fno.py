"""Phase 4: futures and options for the playbooks. NSE's expiries, the strike grid, the option
structures and their worst case (src.engine.daytrade.derivatives); the positions, modelled for a
past day and from the broker for a real one (src.orchestrator.instruments); futures and option
trades through the pipeline; the indices on the watch list; a replay's what-if values."""

from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select

from src.brokers.base import BrokerQuote, FuturesContract, OptionChainEntry, OptionContract
from src.core.roles import Role
from src.engine.daytrade import derivatives as dv
from src.engine.options_pricing import black_scholes_price
from src.models.orchestrator_decision import OrchestratorDecision
from src.models.orchestrator_trade import OrchestratorTrade
from src.orchestration.equity import measure_paper_equity
from src.orchestrator import instruments as ins
from src.orchestrator import replay as replay_module
from src.orchestrator.loop import Orchestrator, regular_session
from src.orchestrator.sources import StoreSource
from src.orchestrator.states import state_at
from src.orchestrator.trading import Limits, Trader, daily_closes
from tests.test_orchestrator_trading import (
    DAY,
    Source,
    a_signal,
    at,
    breakout_day,
    history,
    manage_until,
    today_bars,
    upco_source,
)

PASSWORD = "supersecret1"


@pytest.fixture
def lenient(monkeypatch):
    """Odds may lean either way: these tests are about the instruments, not the edge."""
    from src.core.config import get_settings

    s = get_settings()
    for name, value in (
        ("orchestrator_min_edge", -100.0),
        ("orchestrator_capital", 500_000.0),
        ("orchestrator_max_loss_per_trade", 2_500.0),
        ("orchestrator_max_daily_loss", 7_500.0),
        ("orchestrator_max_trades_per_day", 5),
        ("orchestrator_target_r", 2.0),
        ("orchestrator_instrument", "cash"),
    ):
        monkeypatch.setattr(s, name, value)
    return s


def every_day(d: date) -> bool:
    return d.weekday() < 5


# ---------------------------------------------------------------- expiries and strikes


def test_nse_expiries_are_tuesdays_and_a_holiday_moves_one_back():
    assert dv.last_tuesday(2026, 12) == date(2026, 12, 29)
    assert dv.last_tuesday(2027, 3) == date(2027, 3, 30)
    assert dv.expiries("INFY", date(2026, 12, 14), every_day) == [
        date(2026, 12, 29),
        date(2027, 1, 26),
        date(2027, 2, 23),
    ]
    holiday = {date(2026, 12, 29)}
    moved = dv.expiries("INFY", date(2026, 12, 14), lambda d: every_day(d) and d not in holiday)
    assert moved[0] == date(2026, 12, 28)
    nifty = dv.expiries("NIFTY", date(2026, 12, 14), every_day)
    assert nifty[:3] == [date(2026, 12, 15), date(2026, 12, 22), date(2026, 12, 29)]
    assert all(e.weekday() == 1 for e in nifty)


def test_the_expiry_picked_is_never_todays_and_leaves_the_days_asked_for():
    tuesday = date(2026, 12, 15)
    assert dv.pick_expiry("NIFTY", tuesday, every_day, 0) == date(2026, 12, 22)
    assert dv.pick_expiry("NIFTY", date(2026, 12, 14), every_day, 3) == date(2026, 12, 22)
    assert dv.pick_expiry("INFY", date(2026, 12, 28), every_day, 3) == date(2027, 1, 26)
    with pytest.raises(dv.DerivativeError):
        dv.pick_expiry("INFY", date(2026, 12, 14), every_day, 400)
    with pytest.raises(dv.DerivativeError):
        dv.expiries("INFY", date(2026, 12, 14), lambda d: False)


def test_strikes_time_and_volatility():
    assert (
        dv.model_strike_step("NIFTY", 26_000) == 50 and dv.model_strike_step("banknifty", 1) == 100
    )
    steps = [dv.model_strike_step("X", p) for p in (850, 1300, 2554, 4057, 12_807)]
    assert steps == [10.0, 10.0, 20.0, 20.0, 100.0]
    assert dv.model_strike_step("X", 850) == 10 and dv.model_strike_step("X", 2554) == 20
    assert dv.model_strike_step("X", 12_807) == 100 and dv.model_strike_step("X", 20) == 0.5
    with pytest.raises(dv.DerivativeError):
        dv.model_strike_step("X", 0)
    assert dv.atm_strike(1173.4, 20) == 1180 and dv.atm_strike(1170, 20) == 1160
    assert dv.years_to(date(2026, 12, 15), datetime(2026, 12, 14, 15, 30)) == pytest.approx(1 / 365)
    assert dv.years_to(date(2026, 12, 14), datetime(2026, 12, 15, 9, 0)) == 0
    assert dv.realised_vol([100.0] * 5) is None
    flat = dv.realised_vol([100.0 * (1.01 if k % 2 else 1.0) for k in range(31)])
    assert flat == pytest.approx(0.01 * 252**0.5, rel=0.05)


def test_the_structures_their_value_and_their_worst_case():
    long_up = dv.structure_legs("long", "up", 1173, 20)
    assert [(leg.option_type, leg.strike, leg.action) for leg in long_up] == [("CE", 1180, "buy")]
    assert dv.structure_legs("long", "down", 1173, 20)[0].option_type == "PE"
    debit = dv.structure_legs("debit_spread", "down", 1173, 20)
    assert [(leg.strike, leg.action) for leg in debit] == [(1180, "buy"), (1140, "sell")]
    bull_put = dv.structure_legs("credit_spread", "up", 1173, 20)
    assert [(leg.option_type, leg.strike, leg.action) for leg in bull_put] == [
        ("PE", 1180, "sell"),
        ("PE", 1140, "buy"),
    ]
    bear_call = dv.structure_legs("credit_spread", "down", 1173, 20)
    assert [(leg.strike, leg.action) for leg in bear_call] == [(1180, "sell"), (1220, "buy")]
    with pytest.raises(dv.DerivativeError):
        dv.structure_legs("butterfly", "up", 100, 1)  # type: ignore[arg-type]

    t, vol, r = 20 / 365, 0.25, 0.07
    ce = black_scholes_price(
        option_type="CE", spot=1173, strike=1180, time_to_expiry=t, rate=r, vol=vol
    )
    assert dv.value_at(long_up, 1173, t, vol, r) == pytest.approx(ce)
    credit = dv.value_at(bear_call, 1173, t, vol, r)
    assert credit < 0  # a credit spread brings money in
    assert dv.max_loss_per_unit(bear_call, credit) == pytest.approx(40 + credit)
    assert dv.max_loss_per_unit(long_up, ce) == pytest.approx(ce)
    # at the expiry, an option is worth what it is in the money
    assert (
        dv.leg_price(long_up[0], 1200, 0, vol, r) == 20
        and dv.leg_price(long_up[0], 1100, 0, vol, r) == 0
    )
    assert dv.pick_structure("auto", 0.30, 0.20) == "debit_spread"
    assert (
        dv.pick_structure("auto", 0.22, 0.20) == "long"
        and dv.pick_structure("auto", 0.5, None) == "long"
    )
    assert dv.pick_structure("credit_spread", 0.5, 0.1) == "credit_spread"


# ---------------------------------------------------------------- positions


def test_a_modelled_future_and_option_say_so_and_price_off_the_underlying():
    fut = ins.model_future("INFY", 400, 1175.0, DAY, 3, every_day)
    assert fut.modelled and "modelled" in fut.price_source and fut.contract == "INFY 29 Dec future"
    assert fut.unit_value(1175.0, at(10, 0)) == 1175.0 and fut.side_sign("sell") == -1
    opt = ins.model_option(
        "INFY",
        "down",
        1175.0,
        at(10, 0),
        400,
        0.25,
        structure="long",
        max_iv=60,
        min_days=3,
        rate=0.07,
        is_trading_day=every_day,
    )
    assert opt.modelled and opt.structure == "long" and opt.side_sign("sell") == 1
    assert (
        opt.contract == "INFY 29 Dec: buy 1170 PE"
    )  # halfway rounds to the lower strike and "25%" in opt.price_source
    assert opt.unit_value(1150, at(11, 0)) > opt.unit_value(
        1175, at(10, 0)
    )  # a put gains on a fall
    assert [leg["strike"] for leg in opt.legs_json()] == [1170]
    with pytest.raises(ins.Unavailable, match="volatility of 80%"):
        ins.model_option(
            "INFY",
            "up",
            1175.0,
            at(10, 0),
            400,
            0.80,
            structure="long",
            max_iv=60,
            min_days=3,
            rate=0.07,
            is_trading_day=every_day,
        )
    with pytest.raises(ins.Unavailable, match="too few past sessions"):
        ins.model_option(
            "INFY",
            "up",
            1175.0,
            at(10, 0),
            400,
            None,
            structure="long",
            max_iv=60,
            min_days=3,
            rate=0.07,
            is_trading_day=every_day,
        )
    # a credit spread is not a bought option: no volatility cap
    credit = ins.model_option(
        "INFY",
        "up",
        1175.0,
        at(10, 0),
        400,
        0.80,
        structure="credit_spread",
        max_iv=60,
        min_days=3,
        rate=0.07,
        is_trading_day=every_day,
    )
    assert credit.unit_value(1175.0, at(10, 0)) < 0


def test_costs_follow_the_segment():
    eq = ins.equity("INFY")
    fut = ins.model_future("INFY", 400, 1175.0, DAY, 3, every_day)
    opt = ins.model_option(
        "INFY",
        "up",
        1175.0,
        at(10, 0),
        400,
        0.25,
        structure="debit_spread",
        max_iv=60,
        min_days=3,
        rate=0.07,
        is_trading_day=every_day,
    )
    now = at(10, 0)
    eq_buy = eq.costs(1175, now, 400, opening=True, side="buy")
    fut_buy = fut.costs(1175, now, 400, opening=True, side="buy")
    fut_sell = fut.costs(1175, now, 400, opening=False, side="buy")
    assert 0 < fut_buy < fut_sell  # STT on the future's sell side only
    assert fut_buy < eq_buy
    assert opt.costs(1175, now, 400, opening=True, side="buy") > 2 * 20  # two legs, ₹20 each


class FakeBroker:
    """A broker's futures, options and chain for INFY on 14 December."""

    def __init__(self, *, chain_gap: float | None = None, quote: float = 1180.0) -> None:
        self.chain_gap = chain_gap
        self.quote = quote
        self.expiry = date(2026, 12, 29)

    async def get_quote(self, symbol: str) -> BrokerQuote:
        return BrokerQuote(symbol, self.quote, None, None, at(10, 0))

    async def get_futures_contracts(self, underlying: str) -> list[FuturesContract]:
        return [
            FuturesContract(f"NFO:{underlying}DECFUT", underlying, date(2026, 12, 15), 400, 0.1),
            FuturesContract(f"NFO:{underlying}JANFUT", underlying, date(2027, 1, 26), 400, 0.1),
            FuturesContract(f"NFO:{underlying}DEC29FUT", underlying, self.expiry, 400, 0.1),
        ]

    async def get_option_contracts(self, underlying: str) -> list[OptionContract]:
        return [
            OptionContract(f"{k}{t}", underlying, self.expiry, float(k), t, 400, 0.05)
            for k in range(1100, 1261, 20)
            for t in ("CE", "PE")
        ]

    async def get_option_chain(self, underlying: str, expiry: str) -> list[OptionChainEntry]:
        years = dv.years_to(self.expiry, at(10, 0))

        def px(t: str, k: float) -> float:
            p = black_scholes_price(
                option_type=t, spot=1175, strike=k, time_to_expiry=years, rate=0.07, vol=0.22
            )
            return round(p + (self.chain_gap or 0), 2)

        return [
            OptionChainEntry(float(k), f"{k}CE", f"{k}PE", px("CE", k), px("PE", k))
            for k in range(1100, 1261, 20)
            if not (self.chain_gap is None and k == 1220)
        ]


async def test_a_real_days_future_takes_the_brokers_basis():
    fut = await ins.live_future(FakeBroker(quote=1180.0), "INFY", 1175.0, DAY, 3)
    assert fut.contract == "INFY 29 Dec future" and not fut.modelled and fut.basis == 5.0
    assert fut.unit_value(1170.0, at(11, 0)) == 1175.0 and "basis of +5.00" in fut.price_source
    with pytest.raises(ins.Unavailable, match="no INFY future"):
        await ins.live_future(FakeBroker(), "INFY", 1175.0, DAY, 400)


async def test_a_real_days_options_are_priced_from_the_chain_and_marked_at_its_iv():
    opt = await ins.live_option(
        FakeBroker(chain_gap=0.5),
        "INFY",
        "up",
        1175.0,
        at(10, 0),
        0.30,
        structure="auto",
        max_iv=60,
        min_days=3,
        rate=0.07,
    )
    assert not opt.modelled and opt.structure == "long" and opt.vol == pytest.approx(0.22, abs=0.01)
    # at entry the position is worth what the chain asked, offset and all
    assert ins.entry_value(opt, 1175.0, at(10, 0)) == pytest.approx(opt.entry_prices["buy 1180 CE"])
    assert "implied volatility of" in opt.price_source
    # the chain has no 1220: the spread is one strike wide instead of two
    narrow = await ins.live_option(
        FakeBroker(),
        "INFY",
        "up",
        1175.0,
        at(10, 0),
        0.30,
        structure="debit_spread",
        max_iv=60,
        min_days=3,
        rate=0.07,
    )
    assert [leg.label() for leg in narrow.legs] == ["buy 1180 CE", "sell 1200 CE"]
    with pytest.raises(ins.Unavailable, match="over the 10%"):
        await ins.live_option(
            FakeBroker(chain_gap=0.5),
            "INFY",
            "up",
            1175.0,
            at(10, 0),
            0.30,
            structure="long",
            max_iv=10,
            min_days=3,
            rate=0.07,
        )


# ---------------------------------------------------------------- through the pipeline


LOTS = {"UPCO": 50}


async def opened_fno(trader: Trader, source: Source, signal=None) -> list:
    signal = signal or a_signal()
    st = state_at(signal.at, regular_session(DAY))
    trader.start_day(DAY, {"fno_ban": frozenset(), "results": frozenset()}, LOTS)
    await trader.load_history(source, [signal.symbol])
    return await trader.consider(signal, source.minute_bars(DAY, signal.symbol, signal.at), st)


async def test_a_future_is_traded_in_whole_lots_and_marked_modelled(db_session_factory, lenient):
    source = upco_source([1001.0, 1004.0, 1012.0, 1013.0])
    trader = Trader(
        db_session_factory,
        mode="replay",
        run_id=None,
        overrides={"instrument": "futures", "max_position_pct": 100},
    )
    out = await opened_fno(trader, source)
    steps = [(d.step, d.verdict) for d in out]
    assert ("instrument", "chosen") in steps and steps[-1] == ("order", "filled")
    inst = next(d for d in out if d.step == "instrument")
    assert inst.details["modelled"] is True and "lots of 50" in inst.reason
    size = next(d for d in out if d.step == "size")
    assert size.details["quantity"] % 50 == 0 and "of margin" in size.reason
    await manage_until(trader, source, at(10, 10))
    async with db_session_factory() as db:
        row = (await db.execute(select(OrchestratorTrade))).scalar_one()
    assert (row.instrument, row.contract, row.lot_size, row.modelled) == (
        "future",
        "UPCO 29 Dec future",
        50,
        True,
    )
    assert row.exit_reason == "target" and row.exit_value == 1010.0
    assert row.gross_pnl == pytest.approx(10.0 * row.quantity)


async def test_options_are_sized_on_everything_they_can_lose(db_session_factory, lenient):
    source = upco_source([1001.0, 1004.0, 1012.0, 1013.0])
    tight = Trader(
        db_session_factory,
        mode="replay",
        run_id=None,
        overrides={"instrument": "options", "option_structure": "long", "max_loss_per_trade": 300},
    )
    out = await opened_fno(tight, source)
    # one lot is too big, and "buy one option" is not turned into something else
    assert (out[-1].step, out[-1].verdict) == ("instrument", "skipped")
    assert "over the ₹300 a trade may lose" in out[-1].reason

    roomy = Trader(
        db_session_factory,
        mode="replay",
        run_id=None,
        overrides={
            "instrument": "options",
            "option_structure": "long",
            "max_loss_per_trade": 2_000,
            "max_position_pct": 100,
        },
    )
    out = await opened_fno(roomy, source)
    assert out[-1].step == "order" and out[-1].reason.startswith("Opened ")
    await manage_until(roomy, source, at(10, 10))
    async with db_session_factory() as db:
        row = (await db.execute(select(OrchestratorTrade))).scalar_one()
    assert row.instrument == "option" and row.legs[0]["option_type"] == "CE" and row.modelled
    assert (
        row.exit_reason == "target" and row.exit_value > row.entry_value
    )  # a call gains on a rise
    assert row.net_pnl == pytest.approx(
        (row.exit_value - row.entry_value) * row.quantity - row.costs
    )


async def test_a_credit_spread_on_a_sell_setup_is_a_bear_call(db_session_factory, lenient):
    source = upco_source([999.0, 1011.0, 1021.0])
    trader = Trader(
        db_session_factory,
        mode="replay",
        run_id=None,
        overrides={
            "instrument": "options",
            "option_structure": "credit_spread",
            "max_loss_per_trade": 2_000,
            "max_position_pct": 100,
        },
    )
    # a spread this narrow makes nothing on a small move, so it is not taken
    small = await opened_fno(trader, source, a_signal(side="sell", stop=1005.0))
    assert (small[-1].step, small[-1].verdict) == ("instrument", "skipped")
    assert "after costs even at its target" in small[-1].reason
    out = await opened_fno(trader, source, a_signal(side="sell", stop=1020.0))
    assert out[-1].step == "order", [d.reason for d in out]
    async with db_session_factory() as db:
        row = (await db.execute(select(OrchestratorTrade))).scalar_one()
    assert [(leg["option_type"], leg["action"]) for leg in row.legs] == [
        ("CE", "sell"),
        ("CE", "buy"),
    ]
    assert row.entry_value < 0 and "taken in" in out[-1].reason
    await manage_until(trader, source, at(10, 5))
    async with db_session_factory() as db:
        row = (await db.execute(select(OrchestratorTrade))).scalar_one()
    assert row.exit_reason == "stop" and row.net_pnl < 0  # the stock rose through the stop


async def test_what_cannot_be_traded_says_why(db_session_factory, lenient):
    source = upco_source([1001.0] * 30)
    no_lot = Trader(
        db_session_factory, mode="replay", run_id=None, overrides={"instrument": "futures"}
    )
    no_lot.start_day(DAY, {"fno_ban": frozenset(), "results": frozenset()}, {})
    await no_lot.load_history(source, ["UPCO"])
    out = await no_lot.consider(
        a_signal(),
        source.minute_bars(DAY, "UPCO", at(10, 0)),
        state_at(at(10, 0), regular_session(DAY)),
    )
    assert (out[-1].step, out[-1].verdict) == ("instrument", "skipped")
    assert "no lot size is known for UPCO" in out[-1].reason

    nifty = Source(
        {"NIFTY": today_bars([26_000.0] * 45 + [26_010.0] * 30)}, {"NIFTY": history(26_000.0)}
    )
    cash = Trader(db_session_factory, mode="replay", run_id=None)
    out = await opened_fno(cash, nifty, a_signal(symbol="NIFTY", price=26_000.0, stop=25_950.0))
    assert out[-1].step == "instrument" and "index and cannot be bought for cash" in out[-1].reason

    real = Trader(
        db_session_factory, mode="paper", run_id=None, overrides={"instrument": "futures"}
    )
    real.reader = None
    real._derivatives_reader = lambda: None  # type: ignore[method-assign]
    out = await opened_fno(real, source)
    assert "no broker is connected" in out[-1].reason


async def test_the_desk_builds_a_new_broker_reader_once_the_login_changes(
    db_session_factory, monkeypatch
):
    """A morning's new login must replace the reader built on yesterday's token (24 Dec: every
    index setup failed with "Incorrect api_key or access_token" after a 07:56 login)."""
    from src.brokers import factory

    login = {"token": "monday"}
    built: list[str] = []

    def fingerprint():
        return (("zerodha", login["token"]),) if login["token"] else None

    def build():
        built.append(login["token"])
        return object()

    monkeypatch.setattr(factory, "configured_broker_fingerprint", fingerprint)
    monkeypatch.setattr(factory, "build_configured_adapter", build)
    trader = Trader(db_session_factory, mode="paper", run_id=None)
    first = trader._derivatives_reader()
    assert trader._derivatives_reader() is first and built == ["monday"]  # same login: kept
    login["token"] = "tuesday"
    second = trader._derivatives_reader()
    assert second is not first and built == ["monday", "tuesday"]
    login["token"] = None
    assert trader._derivatives_reader() is None  # signed out: no reader

    given = object()
    kept = Trader(db_session_factory, mode="paper", run_id=None, reader=given)  # type: ignore[arg-type]
    login["token"] = "wednesday"
    assert kept._derivatives_reader() is given and built == ["monday", "tuesday"]


async def test_an_index_is_traded_with_options_on_its_weekly_expiry(db_session_factory, lenient):
    nifty = Source(
        {"NIFTY": today_bars([26_000.0] * 45 + [26_010.0] * 30)}, {"NIFTY": history(26_000.0)}
    )
    trader = Trader(
        db_session_factory,
        mode="replay",
        run_id=None,
        overrides={
            "instrument": "options",
            "option_structure": "long",
            "max_loss_per_trade": 60_000,
            "max_daily_loss": 100_000,
            "max_position_pct": 100,
            "max_option_cost": 60_000,
        },
    )
    trader_lots = {"NIFTY": 65}
    signal = a_signal(symbol="NIFTY", price=26_000.0, stop=25_950.0)
    trader.start_day(DAY, {"fno_ban": frozenset(), "results": frozenset()}, trader_lots)
    await trader.load_history(nifty, ["NIFTY"])
    out = await trader.consider(
        signal,
        nifty.minute_bars(DAY, "NIFTY", signal.at),
        state_at(signal.at, regular_session(DAY)),
    )
    inst = next(d for d in out if d.step == "instrument")
    assert inst.details["contract"] == "NIFTY 22 Dec: buy 26000 CE"  # the weekly, 50-point grid
    assert out[-1].step == "order", out[-1].reason


async def test_a_real_days_future_goes_through_the_risk_gate_at_its_margin(
    db_session_factory, lenient
):
    trader = Trader(
        db_session_factory,
        mode="paper",
        run_id=None,
        reader=FakeBroker(quote=1003.0),
        overrides={"instrument": "futures", "max_position_pct": 100},
    )
    seen = []

    async def gate(*args, **kwargs):
        seen.append((args, kwargs))
        return None

    trader._gate = gate  # type: ignore[method-assign]
    trader_lots = {"UPCO": 400}
    source = upco_source([1001.0] * 30)
    trader.start_day(DAY, {"fno_ban": frozenset(), "results": frozenset()}, trader_lots)
    await trader.load_history(source, ["UPCO"])
    out = await trader.consider(
        a_signal(),
        source.minute_bars(DAY, "UPCO", at(10, 0)),
        state_at(at(10, 0), regular_session(DAY)),
    )
    assert out[-1].step == "order", [d.reason for d in out]
    args, kwargs = seen[0]
    assert args[0] == "UPCO 29 Dec future" and args[3] == 1003.0  # the future's own price
    assert kwargs["position_value"] == pytest.approx(1003.0 * 0.15 * args[2])
    async with db_session_factory() as db:
        row = (await db.execute(select(OrchestratorTrade))).scalar_one()
    assert row.modelled is False and row.entry_value == 1003.0 and row.lot_size == 400


async def test_the_ban_list_blocks_a_derivative_but_not_cash(db_session_factory, lenient):
    source = upco_source([1001.0] * 30)
    for instrument, blocked in (("futures", True), ("cash", False)):
        trader = Trader(
            db_session_factory,
            mode="replay",
            run_id=None,
            overrides={"instrument": instrument, "max_position_pct": 100},
        )
        trader.start_day(DAY, {"fno_ban": frozenset({"UPCO"}), "results": frozenset()}, LOTS)
        await trader.load_history(source, ["UPCO"])
        out = await trader.consider(
            a_signal(),
            source.minute_bars(DAY, "UPCO", at(10, 0)),
            state_at(at(10, 0), regular_session(DAY)),
        )
        assert ((out[-1].step, out[-1].verdict) == ("risk", "blocked")) is blocked


async def test_an_open_derivative_counts_in_the_paper_equity_at_its_mark(
    db_session_factory, redis_client, lenient
):
    trader = Trader(
        db_session_factory,
        mode="paper",
        run_id=None,
        reader=FakeBroker(quote=1001.0),
        overrides={"instrument": "futures", "max_position_pct": 100},
    )

    async def gate_ok(*args, **kwargs):
        return None

    trader._gate = gate_ok  # type: ignore[method-assign]
    source = upco_source([1001.0, 1002.0, 1003.0])
    trader.start_day(DAY, {"fno_ban": frozenset(), "results": frozenset()}, {"UPCO": 400})
    await trader.load_history(source, ["UPCO"])
    await trader.consider(
        a_signal(),
        source.minute_bars(DAY, "UPCO", at(10, 0)),
        state_at(at(10, 0), regular_session(DAY)),
    )
    await manage_until(trader, source, at(10, 3))
    async with db_session_factory() as db:
        row = (await db.execute(select(OrchestratorTrade))).scalar_one()
        sample = await measure_paper_equity(db, redis_client, price_source="real")
    assert row.mark_value == pytest.approx(1004.0)  # 1003 and the basis of +1
    expected = 500_000.0 + (row.mark_value - row.entry_value) * row.quantity - row.costs
    assert sample.equity == pytest.approx(expected) and sample.open_positions == 1


def test_limits_take_a_replays_what_if_values_over_the_operating_ones(lenient):
    assert Limits.resolve().instrument == "cash"
    got = Limits.resolve({"instrument": "options", "capital": 2e6, "nonsense": 1, "max_iv": None})
    assert (got.instrument, got.capital, got.max_iv) == ("options", 2e6, 60.0)


def test_daily_closes_are_each_sessions_last():
    bars = today_bars([1.0, 2.0, 3.0])
    later = [
        b.__class__(b.start + timedelta(days=1), b.open, b.high, b.low, b.close * 10, b.volume)
        for b in bars
    ]
    assert daily_closes([*later, *bars]) == [3.0, 30.0]


# ---------------------------------------------------------------- the loop and the API


async def test_the_indices_join_the_watch_list_when_their_bars_are_there(
    db_session_factory, lenient
):
    src = breakout_day()
    src.today["NIFTY"] = today_bars([26_000.0 + (5 if k % 2 else 0) for k in range(375)])
    src.past["NIFTY"] = history(26_000.0)
    orch = Orchestrator(
        db_session_factory,
        src,
        mode="replay",
        sessions=regular_session,
        watch_count=lambda: 2,
        playbooks=lambda: True,
    )
    now = at(9, 0)
    out = []
    while now <= at(9, 35):
        out += await orch.tick(now, enabled=True)
        now += timedelta(minutes=1)
    watch = next(d for d in out if d.step == "watchlist")
    assert watch.details["symbols"][-1] == "NIFTY" and "And the indices NIFTY." in watch.reason
    assert "NIFTY" not in watch.details["turnover"]


async def _token(client, make_user, email: str, role: Role) -> dict[str, str]:
    await make_user(email, PASSWORD, role)
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def test_a_replay_with_what_if_values_trades_futures(
    client, make_user, db_session_factory, lenient, monkeypatch, tmp_path
):
    from src.models.fo_underlying import FoUnderlying

    src = breakout_day()

    class Store(StoreSource):
        def __init__(self) -> None:
            super().__init__(tmp_path, "test")

        def days(self) -> list[date]:
            return [DAY]

        def symbols(self, day: date) -> list[str]:
            return src.symbols(day)

        def minute_bars(self, day, symbol, now):
            return src.minute_bars(day, symbol, now)

        def history(self, day, symbols, sessions):
            return src.history(day, symbols, sessions)

    async with db_session_factory() as db:
        db.add(
            FoUnderlying(
                symbol="UPCO",
                kind="stock",
                name="Up Co",
                lot_size=50,
                listed=True,
                list_source="test",
                first_seen=DAY,
                last_seen=DAY,
            )
        )
        await db.commit()
    monkeypatch.setattr(replay_module, "stores", lambda: [Store()])
    pm = await _token(client, make_user, "fno-pm@example.com", Role.PORTFOLIO_MANAGER)
    bad = await client.post(
        "/api/v1/orchestrator/replays",
        json={"day": DAY.isoformat(), "instrument": "crypto"},
        headers=pm,
    )
    assert bad.status_code == 422
    resp = await client.post(
        "/api/v1/orchestrator/replays",
        json={
            "day": DAY.isoformat(),
            "watch_count": 2,
            "instrument": "futures",
            "max_position_pct": 100,
            "capital": 2_000_000,
        },
        headers=pm,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["overrides"] == {
        "instrument": "futures",
        "capital": 2_000_000,
        "max_position_pct": 100,
    }
    trades = (
        await client.get(f"/api/v1/orchestrator/trades?run_id={body['run_id']}", headers=pm)
    ).json()
    assert (
        len(trades) == 1 and trades[0]["instrument"] == "future" and trades[0]["modelled"] is True
    )
    assert trades[0]["contract"] == "UPCO 29 Dec future" and trades[0]["lot_size"] == 50
    async with db_session_factory() as db:
        steps = {r.step for r in (await db.execute(select(OrchestratorDecision))).scalars()}
    assert "instrument" in steps


async def test_the_index_backfill_script_needs_a_ready_broker(monkeypatch, capsys):
    from scripts import backfill_index_bars as script
    from src.orchestration import screener_minute

    class NotReady:
        state, detail = "no_broker", "No broker is connected."

    monkeypatch.setattr(screener_minute, "broker_readiness", lambda: NotReady())
    assert await script._run(script.parser().parse_args([])) == 1
    assert "No broker is connected." in capsys.readouterr().err


async def test_the_index_backfill_script_fills_a_stores_missing_days(monkeypatch, tmp_path, capsys):
    from scripts import backfill_index_bars as script
    from src.brokers import factory
    from src.orchestration import screener_minute

    class Ready:
        state, detail = "ready", ""

    calls: list[tuple[str, date, date]] = []

    class Reader:
        async def get_historical_candles(self, symbol, interval, start, end):
            calls.append((symbol, start, end))
            return []

    monkeypatch.setattr(screener_minute, "broker_readiness", lambda: Ready())
    monkeypatch.setattr(factory, "build_configured_adapter", lambda: Reader())
    code = await script._run(
        script.parser().parse_args(["--store", str(tmp_path), "--sessions", "5"])
    )
    assert code == 0 and {c[0] for c in calls} == {"NIFTY", "BANKNIFTY"}
    assert "0 index session file(s) written" in capsys.readouterr().out
