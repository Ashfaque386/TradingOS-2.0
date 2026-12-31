"""What the refused setups would have made (src/orchestrator/refused.py): followed on recorded
prices with the same exit rule, size and costs a real paper trade has."""

import json
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select

from src.engine.daytrade import derivatives as dv
from src.engine.daytrade.market import Bar
from src.engine.paper_trading.market_hours import IST
from src.models.orchestrator_decision import OrchestratorDecision
from src.models.orchestrator_trade import OrchestratorTrade
from src.orchestrator import instruments as ins
from src.orchestrator import lessons, refused, replay, reports
from src.orchestrator.sources import StoreSource
from src.orchestrator.states import state_at
from src.orchestrator.trading import Limits, Trader, bar_exit, position_state
from tests.test_orchestrator_reports import lenient  # noqa: F401 - the fixture
from tests.test_orchestrator_trading import (
    DAY,
    a_signal,
    at,
    history,
    manage_until,
    regular_session,
    today_bars,
    upco_source,
)


def decided(step, verdict, when=None, symbol="UPCO", playbook="orb", **details):
    return OrchestratorDecision(
        at=(when or at(10, 0)).replace(tzinfo=IST), day=DAY, mode="paper", state="open",
        step=step, verdict=verdict, symbol=symbol, playbook=playbook, reason="x", details=details,
    )  # fmt: skip


def a_refused(symbol="UPCO", entry=1000.0, stop=995.0, target=1010.0, **kw):
    return [
        decided("signal", "seen", symbol=symbol, side="buy" if stop < entry else "sell", **kw),
        decided("exit_plan", "set", symbol=symbol, entry=entry, stop=stop, target=target, r=2.0),
        decided("odds", "skipped", symbol=symbol),
    ]


@pytest.fixture
def prices(monkeypatch):
    """The day's recorded prices, by stock."""
    kept: dict[str, list[Bar]] = {}
    monkeypatch.setattr(
        refused, "_read_day", lambda day, symbols: {s: kept.get(s) for s in symbols}
    )
    return kept


def test_a_minute_ends_a_trade_as_the_desk_always_ended_it():
    flat = datetime.combine(DAY, datetime.min.time()).replace(hour=15, minute=10)

    def bar(o, h, low, c, when=None):
        return Bar(when or at(11, 0), o, h, low, c, 1.0)

    assert bar_exit(bar(100, 101, 99.5, 100), "buy", 99, 102, flat) is None
    assert bar_exit(bar(100, 103, 98, 100), "buy", 99, 102, flat) == (99, "stop")  # both: the stop
    assert bar_exit(bar(98, 100, 97, 99), "buy", 99, 102, flat) == (98, "stop")  # opened past it
    assert bar_exit(bar(103, 104, 101, 103), "buy", 99, 102, flat) == (103, "target")
    assert bar_exit(bar(100, 101.5, 99, 100), "sell", 101, 98, flat) == (101, "stop")
    assert bar_exit(bar(100, 100, 97, 98), "sell", 101, 98, flat) == (98, "target")
    last = at(15, 9)
    assert bar_exit(bar(100, 100.5, 99.5, 100.2, last), "buy", 99, 102, flat) == (100.2, "flat_by")
    assert bar_exit(bar(100, 100, 98, 98, last), "buy", 99, 102, flat) == (99, "stop")


async def test_a_refused_setup_makes_what_the_same_paper_trade_makes(
    db_session_factory,
    lenient,  # noqa: F811
    prices,
):
    """The same signal, once taken by the desk's own trader and once refused and followed."""
    source = upco_source([1001.0, 1004.0, 1012.0])
    trader = Trader(db_session_factory, mode="paper", run_id=None)

    async def gate_ok(*args, **kwargs):
        return None

    trader._gate = gate_ok  # type: ignore[method-assign]
    trader.start_day(DAY, {"fno_ban": frozenset(), "results": frozenset()})
    await trader.load_history(source, ["UPCO"])
    signal = a_signal()
    bars = source.minute_bars(DAY, "UPCO", at(10, 0))
    out = await trader.consider(signal, bars, state_at(at(10, 0), regular_session(DAY)))
    plan = next(d for d in out if d.step == "exit_plan")
    await manage_until(trader, source, at(10, 5))
    async with db_session_factory() as db:
        trade = (await db.execute(select(OrchestratorTrade))).scalar_one()

    prices["UPCO"] = source.today["UPCO"]
    n = await refused.outcomes(
        [
            decided("signal", "seen"),
            decided("exit_plan", "set", **plan.details),
            decided("odds", "skipped"),
        ]
    )
    assert n is not None and (n["setups"], n["followed"], n["won"]) == (1, 1, 1)
    (row,) = n["rows"]
    assert row["exit"] == trade.exit_reason == "target"
    assert row["net"] == pytest.approx(trade.net_pnl, abs=0.01)
    assert row["r"] == pytest.approx(trade.net_pnl / trade.details["max_loss"], abs=0.005)
    assert row["why"] == "odds/skipped" and row["at"] == "10:00"


async def test_only_prices_after_the_setup_count(lenient, prices):  # noqa: F811
    """The minutes before it was seen touched the target: they are not a gain."""
    prices["UPCO"] = today_bars([1000.0, 1012.0, 1000.0, *[1000.0] * 42, 999.0, 994.0])
    n = await refused.outcomes(a_refused())
    assert n["rows"][0]["exit"] == "stop" and n["net"] < 0


async def test_what_cannot_be_followed_is_counted_apart(lenient, prices):  # noqa: F811
    prices["UPCO"] = upco_source([999.0, 994.0]).today["UPCO"]
    prices["SHORTCO"] = today_bars([1000.0] * 50)  # its prices stop at 10:05
    ds = [
        *a_refused(),
        *a_refused("SHORTCO"),
        *a_refused("GONECO"),
        *a_refused("DEARCO", entry=9_00_000.0, stop=8_99_000.0, target=9_02_000.0),
        decided("signal", "seen", symbol="TIGHTCO"),
        decided("exit_plan", "skipped", symbol="TIGHTCO"),
        decided("signal", "stale", symbol="LATECO"),
        *a_refused("NIFTY", entry=26_000.0, stop=25_950.0, target=26_100.0),
        decided("signal", "seen", symbol="TAKENCO"),
        decided("order", "filled", symbol="TAKENCO"),
        decided("setup", "range_set", symbol="QUIETCO"),
    ]
    n = await refused.outcomes(ds)
    assert (n["setups"], n["followed"]) == (7, 1)
    assert n["not_followed"] == {"no_plan": 2, "no_contract": 1, "no_size": 1, "no_prices": 2}
    said = refused.words(n)
    assert said.startswith("Had the refused setups been traded: 0 of 1 would have won, -₹")
    assert "so refusing them saved ₹" in said
    assert said.endswith(
        "6 more could not be followed (2 without a workable stop, 1 without a contract to price, "
        "1 too big for the limits, 2 without recorded prices)."
    )


async def test_a_refused_index_setup_is_followed_in_the_option_it_was_given(
    lenient,  # noqa: F811
    prices,
):
    position = ins.Position(
        "option", "NIFTY 26000 CE", lot_size=65, legs=(dv.Leg("CE", 26_000.0, "buy"),),
        expiry=DAY + timedelta(days=8), vol=0.12, at_stop=True,
    )  # fmt: skip
    ds = a_refused("NIFTY", entry=26_000.0, stop=25_950.0, target=26_100.0)
    ds.insert(2, decided("instrument", "chosen", symbol="NIFTY", position=position_state(position)))
    prices["NIFTY"] = today_bars([26_000.0] * 45 + [26_050.0, 26_120.0])
    n = await refused.outcomes(ds)
    (row,) = n["rows"]
    lim = Limits.resolve()
    assert row["exit"] == "target" and 0 < row["net"] < lim.max_loss_per_trade * 3
    paid = ins.entry_value(position, 26_000.0, at(10, 0))
    worth = position.unit_value(26_100.0, at(10, 2))
    assert row["net"] < (worth - paid) * 65  # costs came off


async def test_a_setup_weighed_again_after_a_restart_counts_once(lenient, prices):  # noqa: F811
    prices["UPCO"] = upco_source([999.0, 994.0]).today["UPCO"]
    n = await refused.outcomes([*a_refused(), *a_refused()])
    assert n["setups"] == 1


async def test_the_report_goes_out_when_they_cannot_be_worked_out(
    db_session_factory,
    lenient,  # noqa: F811
    monkeypatch,
):
    def broken(day, symbols):
        raise OSError("disk")

    monkeypatch.setattr(refused, "_read_day", broken)
    async with db_session_factory() as db:
        db.add_all(a_refused())
        await db.commit()
        report = await reports.build(db, "daily", DAY, DAY)
    assert "refused" not in report.numbers and "1 setup weighed" in report.body


async def test_the_day_and_the_week_say_what_was_missed(
    db_session_factory,
    lenient,  # noqa: F811
    prices,
):
    prices["UPCO"] = upco_source([1001.0, 1004.0, 1012.0]).today["UPCO"]
    async with db_session_factory() as db:
        db.add_all(a_refused())
        await db.commit()
        daily = await reports.build(db, "daily", DAY, DAY)
        weekly = await reports.build(db, "weekly", DAY, DAY + timedelta(days=4))
    line = "Had the refused setups been traded: 1 of 1 would have won, +₹"
    assert line in daily.body and "so refusing them cost ₹" in daily.body and line in weekly.body
    assert daily.numbers["refused"]["rows"] and "rows" not in weekly.numbers["refused"]
    assert daily.numbers["refused"]["by_playbook"]["orb"]["followed"] == 1
    assert "the refused ones would have made ₹" in lessons.words(DAY, daily.numbers)


def test_the_words_when_nothing_could_be_followed_or_nothing_was_refused():
    assert refused.words(None) is None
    n = refused.summary([], {"no_plan": 3}, rows=True)
    assert refused.words(n) == (
        "What the refused setups would have made is not known: 3 without a workable stop."
    )


def test_a_kept_session_is_read_back(monkeypatch, tmp_path):
    folder = tmp_path / "sessions"
    folder.mkdir()
    rows = [[b.start.isoformat(), b.open, b.high, b.low, b.close, b.volume] for b in history(100.0)]
    (folder / f"{DAY}.json").write_text(json.dumps({"bars": {"UPCO": rows[:10]}}))
    monkeypatch.setattr(replay, "stores", lambda: [StoreSource(tmp_path)])
    assert len(refused._read_day(DAY, ["UPCO", "GONECO"])["UPCO"]) == 10
    assert refused._read_day(DAY, ["GONECO"]) == {"GONECO": []}
    assert refused._read_day(date(2020, 1, 1), ["UPCO"]) == {"UPCO": []}
