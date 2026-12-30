"""Phase 3: the equity playbooks on paper. NSE's day lists, the trade pipeline step by step
(signal, exit plan, odds, size, risk budget, risk gate, fill), the exits (stop, target, flat-by,
a held exit), the paper account in the kill switch's equity, a day through the loop, and the API."""

import random
from datetime import date, datetime, time, timedelta

import httpx
import pytest
from sqlalchemy import select

from src.core.config import get_settings
from src.core.roles import Role
from src.data import nse_lists
from src.engine.daytrade.market import Bar
from src.models.orchestrator_decision import OrchestratorDecision
from src.models.orchestrator_trade import OrchestratorTrade
from src.orchestration.equity import measure_paper_equity
from src.orchestrator import replay as replay_module
from src.orchestrator import trading as trading_module
from src.orchestrator.loop import Orchestrator, regular_session
from src.orchestrator.playbooks import Signal
from src.orchestrator.sources import StoreSource, load_history
from src.orchestrator.states import state_at
from src.orchestrator.trading import Trader, entry_slot, round_trip_costs

DAY = date(2026, 12, 14)  # a Monday
PASSWORD = "supersecret1"


def at(hh: int, mm: int, day: date = DAY) -> datetime:
    return datetime.combine(day, time(hh, mm))


def walk(day: date, start: float, seed: int, n: int = 375) -> list[Bar]:
    """A quiet random walk of one-minute bars for a whole session."""
    rng = random.Random(seed)
    out, price = [], start
    for k in range(n):
        o = price
        price = round(price * (1 + rng.gauss(0, 0.0008)), 2)
        hi, lo = max(o, price) + 0.05, min(o, price) - 0.05
        out.append(
            Bar(datetime.combine(day, time(9, 15)) + timedelta(minutes=k), o, hi, lo, price, 1000.0)
        )
    return out


def past_days(n: int = 25) -> list[date]:
    days, d = [], DAY
    while len(days) < n:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            days.append(d)
    return sorted(days)


def history(symbol_start: float) -> list[Bar]:
    out: list[Bar] = []
    for i, d in enumerate(past_days()):
        out += walk(d, symbol_start, seed=i)
    return out


def today_bars(closes: list[float]) -> list[Bar]:
    out = []
    for k, c in enumerate(closes):
        start = at(9, 15) + timedelta(minutes=k)
        o = closes[k - 1] if k else c
        out.append(Bar(start, o, max(o, c) + 0.1, min(o, c) - 0.1, c, 5000.0))
    return out


class Source:
    name = "fake"

    def __init__(self, today: dict[str, list[Bar]], past: dict[str, list[Bar]]) -> None:
        self.today, self.past = today, past

    def symbols(self, day: date) -> list[str]:
        return sorted(self.today)

    def minute_bars(self, day: date, symbol: str, now: datetime) -> list[Bar]:
        return [b for b in self.today.get(symbol, []) if b.start + timedelta(minutes=1) <= now]

    def history(self, day: date, symbols, sessions: int) -> dict[str, list[Bar]]:
        return {s: list(self.past.get(s, [])) for s in symbols}


@pytest.fixture
def lenient(monkeypatch):
    """Odds may lean either way: these tests are about the steps, not the edge."""
    s = get_settings()
    monkeypatch.setattr(s, "orchestrator_min_edge", -100.0)
    monkeypatch.setattr(s, "orchestrator_capital", 500_000.0)
    monkeypatch.setattr(s, "orchestrator_max_loss_per_trade", 2_500.0)
    monkeypatch.setattr(s, "orchestrator_max_daily_loss", 7_500.0)
    monkeypatch.setattr(s, "orchestrator_max_trades_per_day", 5)
    monkeypatch.setattr(s, "orchestrator_target_r", 2.0)
    return s


def a_signal(
    symbol: str = "UPCO",
    side: str = "buy",
    price: float = 1000.0,
    stop: float = 995.0,
    when: datetime | None = None,
) -> Signal:
    return Signal(
        symbol,
        "orb",
        side,
        when or at(10, 0),
        price,
        stop,
        "the opening-range midpoint",
        f"{symbol} closed above its opening range.",
    )


async def opened(trader: Trader, source: Source, signal: Signal) -> list:
    st = state_at(signal.at, regular_session(DAY))
    trader.start_day(DAY, {"fno_ban": frozenset(), "results": frozenset()})
    await trader.load_history(source, [signal.symbol])
    return await trader.consider(signal, source.minute_bars(DAY, signal.symbol, signal.at), st)


def upco_source(after: list[float]) -> Source:
    """45 minutes flat at 1000 (so the 10:00 entry bar holds 1000), then `after`."""
    closes = [1000.0] * 45 + after
    return Source({"UPCO": today_bars(closes)}, {"UPCO": history(1000.0)})


# ---------------------------------------------------------------- NSE's lists


BAN = "Securities in Ban For Trade Date 15-DEC-2026:\r\n1,RBLBANK\r\n2,sail\r\n"


def test_the_ban_list_is_read_by_its_trade_date():
    got = nse_lists.parse_fo_ban(BAN)
    assert (got.kind, got.day, got.symbols) == ("fno_ban", date(2026, 12, 15), ("RBLBANK", "SAIL"))
    nil = nse_lists.parse_fo_ban("Securities in Ban For Trade Date 16-DEC-2026:\nNIL\n")
    assert nil.symbols == () and nil.day == date(2026, 12, 16)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "<html>Access Denied</html>",
        "Securities in Ban For Trade Date 15-DEC-2026:\n1,<script>\n",
    ],
)
def test_a_ban_file_that_is_not_one_is_refused(text):
    with pytest.raises(nse_lists.NseListError):
        nse_lists.parse_fo_ban(text)


def test_the_results_calendar_keeps_results_meetings_only():
    rows = [
        {"symbol": "infy", "purpose": "Financial Results", "date": "15-Dec-2026"},
        {"symbol": "TCS", "purpose": "Financial Results/Dividend", "date": "15-Dec-2026"},
        {"symbol": "SBIN", "purpose": "Fund Raising", "date": "15-Dec-2026"},
        {
            "symbol": "HDFC",
            "purpose": "Board Meeting",
            "bm_desc": "to approve financial results",
            "date": "16-DEC-2026",
        },
        {"symbol": "X", "purpose": "Financial Results", "date": "not a date"},
        {"symbol": "", "purpose": "Financial Results", "date": "15-Dec-2026"},
    ]
    got = nse_lists.parse_results_calendar(rows)
    assert [(g.day, g.symbols) for g in got] == [
        (date(2026, 12, 15), ("INFY", "TCS")),
        (date(2026, 12, 16), ("HDFC",)),
    ]


def nse(ban: str = BAN, status: int = 200, calendar: object = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "nsearchives.nseindia.com":
            return httpx.Response(status, text=ban)
        if request.url.path == "/api/event-calendar":
            return httpx.Response(
                200,
                json=calendar
                if calendar is not None
                else [{"symbol": "INFY", "purpose": "Financial Results", "date": "15-Dec-2026"}],
            )
        return httpx.Response(200, text="<html></html>")

    return httpx.MockTransport(handler)


async def test_both_lists_are_downloaded_kept_and_replaced(db_session_factory):
    async with db_session_factory() as db:
        outcome = await nse_lists.refresh(db, nse())
        assert outcome == {
            "fno_ban": "2 in the ban on 2026-12-15",
            "results": "1 meetings on 1 days",
        }
        lists = await nse_lists.lists_for(db, date(2026, 12, 15))
        assert lists == {"fno_ban": frozenset({"RBLBANK", "SAIL"}), "results": frozenset({"INFY"})}
        await nse_lists.refresh(db, nse(ban="Securities in Ban For Trade Date 15-DEC-2026:\nNIL\n"))
        assert (await nse_lists.lists_for(db, date(2026, 12, 15)))["fno_ban"] == frozenset()
        assert await nse_lists.lists_for(db, date(2026, 12, 17)) == {
            "fno_ban": None,
            "results": None,
        }


async def test_a_day_with_no_results_meeting_is_a_list_with_nobody_on_it(db_session_factory):
    """15, 22 and 29 Dec 2026 had none, and the plan said the calendar could not be read."""
    quiet = date(2026, 12, 14)
    async with db_session_factory() as db:
        await nse_lists.refresh(db, nse(), today=quiet)
        assert (await nse_lists.lists_for(db, quiet))["results"] == frozenset()
        # a list an earlier download kept for the day is not emptied by a later one without it
        await nse_lists.refresh(db, nse(), today=date(2026, 12, 15))
        later = [{"symbol": "TCS", "purpose": "Financial Results", "date": "18-Dec-2026"}]
        await nse_lists.refresh(db, nse(calendar=later), today=date(2026, 12, 15))
        assert (await nse_lists.lists_for(db, date(2026, 12, 15)))["results"] == {"INFY"}
        # an answer with no meeting on any day says nothing about this one
        await nse_lists.refresh(db, nse(calendar=[]), today=date(2026, 12, 16))
        assert (await nse_lists.lists_for(db, date(2026, 12, 16)))["results"] is None


async def test_a_refused_download_leaves_the_other_and_the_last_list(db_session_factory):
    async with db_session_factory() as db:
        await nse_lists.refresh(db, nse())
        outcome = await nse_lists.refresh(db, nse(status=403, calendar={"data": "oops"}))
        assert outcome["fno_ban"].startswith("not downloaded: NSE answered 403")
        assert outcome["results"].startswith("not downloaded:")
        assert (await nse_lists.lists_for(db, date(2026, 12, 15)))["fno_ban"] == frozenset(
            {"RBLBANK", "SAIL"}
        )


async def test_the_lists_job_waits_for_nse_downloads_to_be_on(db_session_factory, monkeypatch):
    monkeypatch.setattr(get_settings(), "fo_universe_fetch", "off")
    assert await nse_lists.run_nse_lists_job(db_session_factory) is None


async def test_the_lists_job_never_raises(monkeypatch):
    monkeypatch.setattr(get_settings(), "fo_universe_fetch", "on")

    def broken():
        raise RuntimeError("no database")

    assert await nse_lists.run_nse_lists_job(broken) is None


# ---------------------------------------------------------------- helpers


def test_costs_and_the_entry_bar():
    assert 0 < round_trip_costs(1000.0, 100, "buy") < 100
    assert round_trip_costs(1000.0, 100, "sell") == pytest.approx(
        round_trip_costs(1000.0, 100, "buy")
    )
    assert entry_slot(at(10, 0)) == 8  # the bar 9:55 to 10:00
    assert entry_slot(at(10, 7)) == 9
    assert entry_slot(at(9, 16)) == 0


def test_the_history_is_read_from_kept_sessions_before_the_day(tmp_path):
    import json

    folder = tmp_path / "sessions"
    folder.mkdir()
    for d in [*past_days(3), DAY]:
        rows = {
            "UPCO": [
                [b.start.isoformat() + "+05:30", b.open, b.high, b.low, b.close, b.volume]
                for b in walk(d, 1000.0, 1, n=3)
            ],
            "OTHER": [],
        }
        (folder / f"{d.isoformat()}.json").write_text(json.dumps({"bars": rows}))
    (folder / "notes.json").write_text("{}")
    got = load_history(tmp_path, DAY, ["UPCO"], sessions=2)
    assert len(got["UPCO"]) == 6 and got["UPCO"][0].start.date() == past_days(3)[1]
    assert got["UPCO"][0].start.tzinfo is None
    assert load_history(tmp_path / "none", DAY, ["UPCO"]) == {"UPCO": []}
    assert StoreSource(tmp_path).history(DAY, ["UPCO"], 30)["UPCO"][-1].start.date() < DAY


def test_a_later_joined_stocks_history_comes_from_its_own_files(tmp_path):
    import json

    def keep(folder: str, days: list[date], close: dict[str, float]) -> None:
        (tmp_path / folder).mkdir()
        for d in days:
            rows = {s: [[f"{d}T09:15:00+05:30", c, c, c, c, 1.0]] for s, c in close.items()}
            (tmp_path / folder / f"{d}.json").write_text(json.dumps({"bars": rows}))

    days = past_days(5)
    keep("sessions", days[:4], {"UPCO": 1.0})
    (tmp_path / "sessions" / f"{days[4]}.json").write_text(
        json.dumps({"bars": {s: [[f"{days[4]}T09:15:00+05:30", 1, 1, 1, 1, 1]]
                             for s in ("UPCO", "NEWCO")}})
    )  # fmt: skip
    keep("added_sessions", days, {"NEWCO": 2.0})
    got = load_history(tmp_path, DAY, ["UPCO", "NEWCO"])
    assert [b.close for b in got["UPCO"]] == [1.0] * 5
    # oldest first, one of each day, and the day's own file wins where it has the stock
    assert [(b.start.date(), b.close) for b in got["NEWCO"]] == [
        *((d, 2.0) for d in days[:4]), (days[4], 1.0)
    ]  # fmt: skip
    assert [b.start.date() for b in load_history(tmp_path, DAY, ["NEWCO"], 2)["NEWCO"]] == days[3:]


def test_a_recorded_store_reads_its_older_history_from_the_other_store(tmp_path):
    """A day the Screener kept early on has few sessions of its own before it; the rest come
    from the validation download beside it, as on a live day (seen 2026-12-15)."""
    import json

    def keep(root, days):
        folder = root / "sessions"
        folder.mkdir(parents=True)
        for d in days:
            rows = {
                "UPCO": [
                    [b.start.isoformat() + "+05:30", b.open, b.high, b.low, b.close, b.volume]
                    for b in walk(d, 1000.0, 1, n=2)
                ]
            }
            (folder / f"{d.isoformat()}.json").write_text(json.dumps({"bars": rows}))

    older, recent = past_days(5)[:3], past_days(5)[3:]
    keep(tmp_path / "kept", [*recent, DAY])
    keep(tmp_path / "download", older)
    alone = StoreSource(tmp_path / "kept").history(DAY, ["UPCO"], 30)["UPCO"]
    both = StoreSource(tmp_path / "kept", also=[tmp_path / "download"]).history(DAY, ["UPCO"], 30)
    assert {b.start.date() for b in alone} == set(recent)
    assert {b.start.date() for b in both["UPCO"]} == {*older, *recent}


# ---------------------------------------------------------------- the pipeline


async def test_a_signal_goes_through_every_step_to_a_paper_fill(db_session_factory, lenient):
    source = upco_source([1001.0] * 30)
    trader = Trader(db_session_factory, mode="paper", run_id=None)
    gate = []

    async def gate_ok(*args, **kwargs):
        gate.append(args)
        return None

    trader._gate = gate_ok  # type: ignore[method-assign]
    out = await opened(trader, source, a_signal())
    steps = [(d.step, d.verdict, d.agent) for d in out]
    assert steps == [
        ("signal", "seen", "market-analyst"),
        ("exit_plan", "set", "market-analyst"),
        ("odds", "pass", "backtesting-agent"),
        ("size", "pass", "portfolio-manager-agent"),
        ("risk", "pass", "risk-manager"),
        ("order", "filled", "execution-agent"),
    ]
    assert "a match, not yet a trade" in out[0].reason
    assert "Stop ₹995.00" in out[1].reason and "target ₹1,010.00 (2R)" in out[1].reason
    odds = out[2].details
    assert odds["replays"] == trading_module.REPLAYS and odds["pool_sessions"] == 25
    assert odds["seed"] == 19 and "seed 19" in out[2].reason
    size = out[3].details
    assert size["quantity"] > 0 and size["max_loss"] <= 2_500.0
    assert gate == [("UPCO", "buy", size["quantity"], 1000.0, 500_000.0)]
    async with db_session_factory() as db:
        row = (await db.execute(select(OrchestratorTrade))).scalar_one()
    assert (row.mode, row.playbook, row.side, row.status) == ("paper", "orb", "buy", "open")
    assert (row.entry_price, row.stop, row.target, row.flat_by) == (1000.0, 995.0, 1010.0, "15:10")
    assert row.quantity == size["quantity"] and row.costs > 0 and row.odds["seed"] == 19
    assert trader.status()["open"][0]["symbol"] == "UPCO"
    # one trade a stock a day: a second signal on it is not weighed again
    assert (
        await trader.consider(
            a_signal(when=at(10, 30)), [], state_at(at(10, 30), regular_session(DAY))
        )
        == []
    )


async def test_a_replay_skips_the_risk_gate_and_says_nothing_about_it(db_session_factory, lenient):
    source = upco_source([1001.0] * 30)
    trader = Trader(db_session_factory, mode="replay", run_id=None)

    async def never(*args, **kwargs):
        raise AssertionError("a replay has no kill switch to consult")

    trader._gate = never  # type: ignore[method-assign]
    out = await opened(trader, source, a_signal())
    assert out[-1].step == "order" and out[-1].verdict == "filled"


async def test_the_odds_gate_skips_a_trade_under_the_minimum(db_session_factory, lenient):
    lenient.orchestrator_min_edge = 50.0
    out = await opened(
        Trader(db_session_factory, mode="replay", run_id=None),
        upco_source([1001.0] * 30),
        a_signal(),
    )
    assert [d.step for d in out] == ["signal", "exit_plan", "odds"]
    assert out[-1].verdict == "skipped" and "Under the +50-point minimum" in out[-1].reason


async def test_no_history_means_no_odds_and_no_trade(db_session_factory, lenient):
    source = Source(upco_source([1001.0] * 30).today, {})
    out = await opened(Trader(db_session_factory, mode="replay", run_id=None), source, a_signal())
    assert out[-1].step == "odds" and out[-1].verdict == "skipped"
    assert "No odds, so no trade" in out[-1].reason and "needs at least 20" in out[-1].reason


async def test_a_stop_on_the_wrong_side_has_no_plan(db_session_factory, lenient):
    out = await opened(
        Trader(db_session_factory, mode="replay", run_id=None),
        upco_source([1001.0] * 30),
        a_signal(stop=1005.0),
    )
    assert [(d.step, d.verdict) for d in out][-1] == ("exit_plan", "skipped")


async def test_a_trade_too_small_to_size_is_skipped(db_session_factory, lenient):
    lenient.orchestrator_max_loss_per_trade = 1.0
    out = await opened(
        Trader(db_session_factory, mode="replay", run_id=None),
        upco_source([1001.0] * 30),
        a_signal(),
    )
    assert (out[-1].step, out[-1].verdict) == ("size", "skipped")


async def test_results_day_and_the_ban_list_block_an_entry(db_session_factory, lenient):
    source = upco_source([1001.0] * 30)
    trader = Trader(db_session_factory, mode="replay", run_id=None)
    trader.start_day(DAY, {"fno_ban": frozenset(), "results": frozenset({"UPCO"})})
    await trader.load_history(source, ["UPCO"])
    out = await trader.consider(
        a_signal(),
        source.minute_bars(DAY, "UPCO", at(10, 0)),
        state_at(at(10, 0), regular_session(DAY)),
    )
    assert (out[-1].step, out[-1].verdict) == ("risk", "blocked")
    assert "results" in out[-1].reason.lower()


async def test_shorts_off_blocks_a_sell(db_session_factory, lenient):
    lenient.orchestrator_allow_short = "off"
    out = await opened(
        Trader(db_session_factory, mode="replay", run_id=None),
        upco_source([999.0] * 30),
        a_signal(side="sell", stop=1005.0),
    )
    assert (out[-1].step, out[-1].verdict) == ("risk", "blocked")


async def test_a_missing_list_is_said_when_the_risk_check_passes(db_session_factory, lenient):
    source = upco_source([1001.0] * 30)
    trader = Trader(db_session_factory, mode="replay", run_id=None)
    trader.start_day(DAY, {"fno_ban": None, "results": None})
    await trader.load_history(source, ["UPCO"])
    out = await trader.consider(
        a_signal(),
        source.minute_bars(DAY, "UPCO", at(10, 0)),
        state_at(at(10, 0), regular_session(DAY)),
    )
    risk = next(d for d in out if d.step == "risk")
    assert "F&O ban list and results calendar for today could not be read" in risk.reason


async def test_the_risk_gate_refusal_stops_a_real_entry(db_session_factory, lenient, monkeypatch):
    from src.orchestration import kill_switch, risk_gate

    async def tripped(*args, **kwargs):
        raise kill_switch.KillSwitchTrippedError("paper", "drawdown")

    monkeypatch.setattr(risk_gate, "create_order_intent", tripped)
    out = await opened(
        Trader(db_session_factory, mode="paper", run_id=None),
        upco_source([1001.0] * 30),
        a_signal(),
    )
    assert (out[-1].step, out[-1].verdict) == ("risk", "blocked")
    assert "kill switch is tripped" in out[-1].reason
    async with db_session_factory() as db:
        assert (await db.execute(select(OrchestratorTrade))).first() is None


async def test_the_risk_gate_passes_a_paper_order(db_session_factory, lenient):
    trader = Trader(db_session_factory, mode="paper", run_id=None)
    assert await trader._gate("UPCO", "buy", 10, 1000.0, 500_000.0) is None
    refused = await trader._gate("UPCO", "buy", 1000, 1000.0, 500_000.0)  # 20% of the account
    assert refused and "position" in refused.lower()


# ---------------------------------------------------------------- the exits


async def manage_until(trader: Trader, source: Source, until: datetime) -> list:
    out, now = [], at(10, 1)
    while now <= until:
        out += await trader.manage(source, now, state_at(now, regular_session(DAY)))
        now += timedelta(minutes=1)
    return out


async def closed_row(db_session_factory) -> OrchestratorTrade:
    async with db_session_factory() as db:
        return (await db.execute(select(OrchestratorTrade))).scalar_one()


async def test_the_target_closes_it(db_session_factory, lenient):
    source = upco_source([1001.0, 1004.0, 1012.0, 1013.0])
    trader = Trader(db_session_factory, mode="replay", run_id=None)
    await opened(trader, source, a_signal())
    out = await manage_until(trader, source, at(10, 10))
    assert [(d.step, d.verdict) for d in out] == [("exit", "target")]
    row = await closed_row(db_session_factory)
    assert (row.status, row.exit_reason, row.exit_price) == ("closed", "target", 1010.0)
    assert row.gross_pnl == pytest.approx(10.0 * row.quantity)
    assert row.net_pnl == pytest.approx(row.gross_pnl - row.costs) and row.net_pnl > 0
    assert "at its target" in out[0].reason
    assert trader.status()["trades"] == 1 and trader.status()["wins"] == 1


async def test_a_bar_through_both_counts_as_the_stop(db_session_factory, lenient):
    source = upco_source([1001.0])
    source.today["UPCO"].append(Bar(at(10, 1), 1001.0, 1012.0, 994.0, 1000.0, 5000.0))
    trader = Trader(db_session_factory, mode="replay", run_id=None)
    await opened(trader, source, a_signal())
    out = await manage_until(trader, source, at(10, 5))
    assert out[0].verdict == "stop"
    row = await closed_row(db_session_factory)
    assert row.exit_price == 995.0 and row.net_pnl < 0


async def test_a_gap_through_the_stop_fills_at_the_open(db_session_factory, lenient):
    source = upco_source([1001.0])
    source.today["UPCO"].append(Bar(at(10, 1), 990.0, 991.0, 989.0, 990.5, 5000.0))
    trader = Trader(db_session_factory, mode="replay", run_id=None)
    await opened(trader, source, a_signal())
    await manage_until(trader, source, at(10, 5))
    assert (await closed_row(db_session_factory)).exit_price == 990.0


async def test_a_short_stops_above(db_session_factory, lenient):
    source = upco_source([999.0, 1004.0, 1006.0])
    trader = Trader(db_session_factory, mode="replay", run_id=None)
    await opened(trader, source, a_signal(side="sell", stop=1005.0))
    out = await manage_until(trader, source, at(10, 5))
    assert out[0].verdict == "stop" and out[0].reason.startswith("Bought back")
    row = await closed_row(db_session_factory)
    assert row.exit_price == 1005.0 and row.gross_pnl == pytest.approx(-5.0 * row.quantity)


async def test_nothing_hit_means_out_at_the_flat_by_time(db_session_factory, lenient):
    source = upco_source([1001.0] * 330)
    trader = Trader(db_session_factory, mode="paper", run_id=None)

    async def gate_ok(*args, **kwargs):
        return None

    trader._gate = gate_ok  # type: ignore[method-assign]
    await opened(trader, source, a_signal())
    out = await manage_until(trader, source, at(15, 15))
    assert [d.verdict for d in out] == ["flat_by"]
    assert out[0].at == at(15, 10) and "3:10 PM, its flat-by time" in out[0].reason
    row = await closed_row(db_session_factory)
    assert row.exit_price == 1001.0 and row.exit_at.astimezone(trading_module.IST).time() == time(
        15, 10
    )


async def test_an_open_paper_trade_is_marked_each_minute(db_session_factory, lenient):
    source = upco_source([1001.0, 1002.5, 1003.0])
    trader = Trader(db_session_factory, mode="paper", run_id=None)

    async def gate_ok(*args, **kwargs):
        return None

    trader._gate = gate_ok  # type: ignore[method-assign]
    await opened(trader, source, a_signal())
    await manage_until(trader, source, at(10, 3))
    row = await closed_row(db_session_factory)
    assert row.status == "open" and row.mark_price == 1003.0


async def test_a_held_exit_is_said_once_and_goes_when_it_can(db_session_factory, lenient):
    source = upco_source([1001.0, 1012.0, 1012.0, 1012.0])
    trader = Trader(db_session_factory, mode="paper", run_id=None)
    answers = iter(
        [None, "the paper kill switch is tripped", "the paper kill switch is tripped", None]
    )

    async def gate(*args, **kwargs):
        return next(answers)

    trader._gate = gate  # type: ignore[method-assign]
    await opened(trader, source, a_signal())
    out = await manage_until(trader, source, at(10, 6))
    assert [(d.step, d.verdict) for d in out] == [("exit", "held"), ("exit", "target")]
    assert "held: the paper kill switch is tripped" in out[0].reason


async def test_a_short_sized_at_the_position_cap_is_not_held_at_its_stop(
    db_session_factory, lenient
):
    """Found live on 2026-12-16 (BHEL): a short sized to the 10% cap is worth more than the cap at
    its stop, and the risk gate held the buy-back as if it opened a position that size. An exit
    leaves nothing open, so the position limit has nothing to hold it to."""
    source = upco_source([999.0, 1004.0, 1006.0])
    trader = Trader(db_session_factory, mode="paper", run_id=None)  # the real risk gate
    await opened(trader, source, a_signal(side="sell", stop=1005.0))
    row = await closed_row(db_session_factory)
    assert row.quantity * 1005.0 > 500_000.0 * 0.10  # the buy-back is over the cap
    out = await manage_until(trader, source, at(10, 5))
    assert [(d.step, d.verdict) for d in out] == [("exit", "stop")]
    row = await closed_row(db_session_factory)
    assert (row.status, row.exit_price) == ("closed", 1005.0)


# ---------------------------------------------------------------- costs, the cost guards, indices


async def test_the_costs_are_priced_at_the_size_the_trade_takes(db_session_factory, lenient):
    """Found on 2026-12-21: the odds and the size priced the costs at what the most a trade may
    lose alone allows (500 UPCO at a 5-rupee stop), while the 10% position cap takes 50. The
    brokerage is a flat 20 rupees an order only above 66,667 of turnover, so costs a unit read
    far cheaper at 500 than at the 50 really traded."""
    out = await opened(
        Trader(db_session_factory, mode="replay", run_id=None),
        upco_source([1001.0] * 30),
        a_signal(),
    )
    size = next(d for d in out if d.step == "size")
    assert size.details["quantity"] == 50 and size.details["bound_by"] == "position cap"
    at_size = round_trip_costs(1000.0, 50, "buy") / 50
    assert size.details["cost_r"] == round(at_size / 5.0, 3)
    assert round_trip_costs(1000.0, 500, "buy") / 500 < at_size * 0.6  # what was used before


async def test_the_least_expected_r_guard_is_off_until_set(
    db_session_factory, lenient, monkeypatch
):
    monkeypatch.setattr(lenient, "orchestrator_min_expected_r", 5.0)
    out = await opened(
        Trader(db_session_factory, mode="replay", run_id=None),
        upco_source([1001.0] * 30),
        a_signal(),
    )
    assert [d.step for d in out] == ["signal", "exit_plan", "odds"]
    assert out[-1].verdict == "skipped" and out[-1].details["guard"] == "min_expected_r"
    assert "Under the +5R least average R after costs: skipped." in out[-1].reason
    monkeypatch.setattr(lenient, "orchestrator_min_expected_r", -5.0)
    out = await opened(
        Trader(db_session_factory, mode="replay", run_id=None),
        upco_source([1001.0] * 30),
        a_signal(),
    )
    assert (out[-1].step, out[-1].verdict) == ("order", "filled")


async def test_the_most_costs_guard_skips_a_stop_too_close_for_its_costs(
    db_session_factory, lenient, monkeypatch
):
    monkeypatch.setattr(lenient, "orchestrator_max_cost_r", 0.1)  # the costs here are ~0.21R
    out = await opened(
        Trader(db_session_factory, mode="replay", run_id=None),
        upco_source([1001.0] * 30),
        a_signal(),
    )
    assert (out[-1].step, out[-1].verdict) == ("size", "skipped")
    assert out[-1].details["guard"] == "max_cost_r" and out[-1].details["quantity"] == 50
    assert "over the 0.1R most" in out[-1].reason and "at 50 its round trip costs" in out[-1].reason
    monkeypatch.setattr(lenient, "orchestrator_max_cost_r", 0.5)
    out = await opened(
        Trader(db_session_factory, mode="replay", run_id=None),
        upco_source([1001.0] * 30),
        a_signal(),
    )
    assert (out[-1].step, out[-1].verdict) == ("order", "filled")


async def test_a_stop_closer_than_the_least_distance_is_widened(
    db_session_factory, lenient, monkeypatch
):
    """Dec 2026: stops 0.37% from the entry on average made the costs 0.55R a trade. The least
    stop distance (off until a study proposes it) moves a tight stop out; a wide one stays."""
    from src.orchestrator.trading import widened_stop

    assert widened_stop(1000.0, "buy", 998.0, None) == (998.0, None)
    assert widened_stop(1000.0, "buy", 990.0, 0.5) == (990.0, None)
    wider, words = widened_stop(1000.0, "sell", 1001.0, 0.5)
    assert wider == 1005.0 and "widened from ₹1,001.00 to the least 0.5% distance" in words

    monkeypatch.setattr(lenient, "orchestrator_min_stop_pct", 1.0)  # the signal's stop is 0.5%
    out = await opened(
        Trader(db_session_factory, mode="replay", run_id=None),
        upco_source([1001.0] * 30),
        a_signal(),
    )
    plan = next(d for d in out if d.step == "exit_plan")
    assert plan.details["stop"] == 990.0 and plan.details["target"] == 1020.0
    assert "widened from ₹995.00 to the least 1% distance" in plan.reason


async def test_the_playbook_left_out_is_noted_and_not_traded(
    db_session_factory, lenient, monkeypatch
):
    monkeypatch.setattr(lenient, "orchestrator_skip_playbook", "orb")
    out = await opened(
        Trader(db_session_factory, mode="replay", run_id=None),
        upco_source([1001.0] * 30),
        a_signal(),
    )
    assert [(d.step, d.verdict) for d in out] == [("signal", "seen"), ("signal", "skipped")]
    assert "the opening-range breakout is the playbook left out" in out[-1].reason
    monkeypatch.setattr(lenient, "orchestrator_skip_playbook", "ob_retest")
    out = await opened(
        Trader(db_session_factory, mode="replay", run_id=None),
        upco_source([1001.0] * 30),
        a_signal(),
    )
    assert (out[-1].step, out[-1].verdict) == ("order", "filled")


async def index_opened(trader: Trader, lots: dict[str, int]) -> list:
    closes = [1000.0] * 45 + [1001.0] * 30
    source = Source({"NIFTY": today_bars(closes)}, {"NIFTY": history(1000.0)})
    signal = a_signal(symbol="NIFTY")
    trader.start_day(DAY, {"fno_ban": frozenset(), "results": frozenset()}, lots)
    await trader.load_history(source, ["NIFTY"])
    st = state_at(signal.at, regular_session(DAY))
    return await trader.consider(signal, source.minute_bars(DAY, "NIFTY", signal.at), st)


async def test_index_setups_trade_as_futures_on_paper_when_set(
    db_session_factory, lenient, monkeypatch
):
    out = await index_opened(Trader(db_session_factory, mode="replay", run_id=None), {"NIFTY": 10})
    assert (out[-1].step, out[-1].verdict) == ("instrument", "skipped")
    assert "leaves its setups out" in out[-1].reason
    monkeypatch.setattr(lenient, "orchestrator_index_instrument", "futures")
    out = await index_opened(Trader(db_session_factory, mode="replay", run_id=None), {"NIFTY": 10})
    chosen = next(d for d in out if d.step == "instrument")
    assert chosen.verdict == "chosen" and chosen.details["kind"] == "future"
    assert chosen.details["lot_size"] == 10 and "NIFTY" in chosen.details["contract"]
    assert (out[-1].step, out[-1].verdict) == ("order", "filled")
    # live, or a dry run of it, trades stocks only
    dry = await index_opened(Trader(db_session_factory, mode="dry_run", run_id=None), {"NIFTY": 10})
    assert (dry[-1].step, dry[-1].verdict) == ("instrument", "skipped")
    assert "futures or options on paper only" in dry[-1].reason
    # one lot worth more than a position may hold is refused before any odds are worked out
    big = await index_opened(Trader(db_session_factory, mode="replay", run_id=None), {"NIFTY": 65})
    assert (big[-1].step, big[-1].verdict) == ("instrument", "skipped")
    assert "over the ₹50,000 a position may hold" in big[-1].reason


async def test_anything_open_after_the_session_is_closed_at_its_last_price(
    db_session_factory, lenient
):
    source = upco_source([1001.0, 1002.0])
    trader = Trader(db_session_factory, mode="replay", run_id=None)
    await opened(trader, source, a_signal())
    out = await trader.close_all(source, at(15, 30), state_at(at(15, 30), regular_session(DAY)))
    assert out[0].verdict == "session_end"
    assert (await closed_row(db_session_factory)).exit_price == 1002.0


# ---------------------------------------------------------------- the paper account


async def test_the_playbooks_account_joins_the_paper_equity(
    db_session_factory, redis_client, lenient
):
    async with db_session_factory() as db:
        empty = await measure_paper_equity(db, redis_client, price_source="real")
    assert empty.equity is None  # nothing has traded and no subscription has capital
    source = upco_source([1001.0, 1004.0, 1012.0, 1013.0])
    trader = Trader(db_session_factory, mode="paper", run_id=None)

    async def gate_ok(*args, **kwargs):
        return None

    trader._gate = gate_ok  # type: ignore[method-assign]
    await opened(trader, source, a_signal())
    async with db_session_factory() as db:
        live = await measure_paper_equity(db, redis_client, price_source="real")
        row = (await db.execute(select(OrchestratorTrade))).scalar_one()
    assert live.capital_base == 500_000.0 and live.open_positions == 1
    assert live.equity == pytest.approx(500_000.0 - row.costs)  # marked at its entry
    await manage_until(trader, source, at(10, 5))
    async with db_session_factory() as db:
        done = await measure_paper_equity(db, redis_client, price_source="real")
        row = (await db.execute(select(OrchestratorTrade))).scalar_one()
    assert done.open_positions == 0 and done.equity == pytest.approx(500_000.0 + row.net_pnl)


async def test_a_replays_trades_never_count_in_the_paper_equity(
    db_session_factory, redis_client, lenient
):
    await opened(
        Trader(db_session_factory, mode="replay", run_id=None),
        upco_source([1001.0] * 30),
        a_signal(),
    )
    async with db_session_factory() as db:
        sample = await measure_paper_equity(db, redis_client, price_source="real")
    assert sample.capital_base == 0 and sample.open_positions == 0


# ---------------------------------------------------------------- a day through the loop


def breakout_day() -> Source:
    """UPCO: a tight range, then a step up at 9:55 and a run to its target; QUIETCO: nothing."""
    closes = [1000.0 + (0.5 if k % 2 else 0.0) for k in range(40)]
    closes += [1004.0 + 0.4 * k for k in range(60)] + [1030.0] * 275
    quiet = [500.0 + (0.1 if k % 2 else 0.0) for k in range(375)]
    return Source(
        {"UPCO": today_bars(closes), "QUIETCO": today_bars(quiet)},
        {"UPCO": history(1000.0), "QUIETCO": history(500.0)},
    )


async def test_a_day_with_the_playbooks_on(db_session_factory, lenient):
    orch = Orchestrator(
        db_session_factory,
        breakout_day(),
        mode="replay",
        sessions=regular_session,
        watch_count=lambda: 2,
        playbooks=lambda: True,
    )
    out, now = [], at(8, 0)
    while now <= at(18, 30):
        out += await orch.tick(now, enabled=True)
        now += timedelta(minutes=1)
    upco = [(d.step, d.verdict) for d in out if d.symbol == "UPCO" and d.playbook == "orb"]
    assert ("setup", "triggered") in upco and ("order", "filled") in upco
    assert upco.index(("order", "filled")) < upco.index(("exit", "target"))
    trig = next(d for d in out if d.verdict == "triggered")
    assert "The opening-range playbook weighs it next." in trig.reason
    summary = next(d for d in out if d.step == "summary")
    assert "1 paper trade, 1 won" in summary.reason and summary.details["trades"] == 1
    assert orch.status["playbooks"] is True and orch.status["trading"]["trades"] == 1
    async with db_session_factory() as db:
        rows = (await db.execute(select(OrchestratorTrade))).scalars().all()
        steps = {r.step for r in (await db.execute(select(OrchestratorDecision))).scalars()}
    assert len(rows) == 1 and rows[0].mode == "replay" and rows[0].exit_reason == "target"
    assert {"signal", "exit_plan", "odds", "size", "risk", "order", "exit"} <= steps


async def test_with_the_playbooks_off_nothing_is_traded(db_session_factory, lenient):
    orch = Orchestrator(
        db_session_factory, breakout_day(), sessions=regular_session, watch_count=lambda: 2
    )
    out, now = [], at(9, 0)
    while now <= at(15, 45):
        out += await orch.tick(now, enabled=True)
        now += timedelta(minutes=1)
    assert not [d for d in out if d.step in ("signal", "order")]
    assert "the playbooks were off" in next(d for d in out if d.step == "summary").reason
    assert orch.status["trading"] is None


# ---------------------------------------------------------------- the API


async def _token(client, make_user, email: str, role: Role) -> dict[str, str]:
    await make_user(email, PASSWORD, role)
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def test_the_trades_of_a_replay_and_of_a_day(
    client, make_user, db_session_factory, lenient, monkeypatch, tmp_path
):
    src = breakout_day()

    class Store(StoreSource):
        def __init__(self) -> None:
            super().__init__(tmp_path, "test")

        def days(self) -> list[date]:
            return [DAY]

        def symbols(self, day: date) -> list[str]:
            return src.symbols(day)

        def minute_bars(self, day: date, symbol: str, now: datetime) -> list[Bar]:
            return src.minute_bars(day, symbol, now)

        def history(self, day, symbols, sessions):
            return src.history(day, symbols, sessions)

    monkeypatch.setattr(replay_module, "stores", lambda: [Store()])
    pm = await _token(client, make_user, "trades-pm@example.com", Role.PORTFOLIO_MANAGER)
    auditor = await _token(client, make_user, "trades-aud@example.com", Role.READ_ONLY_AUDITOR)
    resp = await client.post(
        "/api/v1/orchestrator/replays", json={"day": DAY.isoformat(), "watch_count": 2}, headers=pm
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["trading"]["trades"] == 1
    trades = (
        await client.get(f"/api/v1/orchestrator/trades?run_id={body['run_id']}", headers=auditor)
    ).json()
    assert len(trades) == 1
    t = trades[0]
    assert (t["symbol"], t["playbook"], t["mode"], t["status"]) == (
        "UPCO",
        "orb",
        "replay",
        "closed",
    )
    assert t["entry_at"].startswith("2026-12-14T") and t["odds"]["seed"] == 19
    assert t["net_pnl"] == pytest.approx(t["gross_pnl"] - t["costs"])
    real = await client.get(f"/api/v1/orchestrator/trades?day={DAY.isoformat()}", headers=auditor)
    assert real.status_code == 200 and real.json() == []  # a replay is never a real day
    assert (await client.get("/api/v1/orchestrator/trades")).status_code == 401


# ---------------------------------------------------------- the structure playbooks, on real bars


def _real(playbook: str) -> tuple[dict, list[Bar]]:
    import json
    from pathlib import Path

    path = Path(__file__).parent / "fixtures" / "orchestrator" / "bse-2026-12-04-structure.json"
    case = json.loads(path.read_text())[playbook]
    bars = [
        Bar(datetime.fromisoformat(r[0]).replace(tzinfo=None), *(float(x) for x in r[1:6]))
        for r in case["bars"]
    ]
    return case, bars


@pytest.mark.parametrize("playbook", ["ob_retest", "sweep_reversal"])
def test_the_structure_playbooks_fire_on_bses_real_4_december_minutes(playbook):
    """BSE's one-minute bars of 4 December 2026 (the validation download), cut at the minute each
    setup fired: an order-block retest at 9:38 AM and a sweep of the opening-range low at 10:06."""
    from src.orchestrator.playbooks import structure_signals

    case, bars = _real(playbook)
    got = [s for s in structure_signals("BSE", bars) if s.playbook == playbook]
    assert len(got) == 1
    s = got[0]
    assert (s.side, s.price, s.stop, s.at.isoformat()) == (
        case["side"],
        case["price"],
        case["stop"],
        case["at"],
    )
    assert s.stop < s.price  # both are buys: the stop below
    earlier = structure_signals("BSE", bars[:-1])
    assert all(x.at != s.at for x in earlier)  # it fired on that minute, not before
    assert structure_signals("BSE", bars[:19]) == []  # too little history to read structure
