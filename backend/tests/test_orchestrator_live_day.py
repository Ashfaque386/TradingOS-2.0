"""The live day's gaps found on 2026-12-14: the minute Screener runs whenever the orchestrator is
on; a Screener started mid-day loads the indices' minutes so far; a breakout seen late is noted,
not traded; the playbooks switched on mid-day start trading; the header names today's session
before its pre-open."""

from datetime import datetime, time, timedelta

import pytest

from src.core.config import get_settings
from src.orchestration import screener_minute as sm
from src.orchestrator.loop import Orchestrator, regular_session
from tests.screener_fixtures import IST, session, strong_up_steps
from tests.test_orchestrator_trading import DAY, at, breakout_day


@pytest.fixture
def lenient(monkeypatch):
    s = get_settings()
    for name, value in (("orchestrator_min_edge", -100.0), ("orchestrator_capital", 500_000.0),
                        ("orchestrator_max_loss_per_trade", 2_500.0),
                        ("orchestrator_max_daily_loss", 7_500.0),
                        ("orchestrator_max_trades_per_day", 5), ("orchestrator_target_r", 2.0),
                        ("orchestrator_instrument", "cash")):  # fmt: skip
        monkeypatch.setattr(s, name, value)
    return s


def test_the_screener_runs_with_the_orchestrator(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "screener_minute", "off")
    monkeypatch.setattr(s, "orchestrator", "off")
    assert sm.screener_running() is False
    monkeypatch.setattr(s, "orchestrator", "on")
    assert sm.screener_running() is True
    monkeypatch.setattr(s, "orchestrator", "off")
    monkeypatch.setattr(s, "screener_minute", "on")
    assert sm.screener_running() is True


async def test_a_mid_day_start_loads_the_indices_minutes_so_far(tmp_path):
    nifty = session(strong_up_steps(), start=26_000.0)

    class Reader:
        async def get_historical_candles(self, symbol, interval, start, end):
            from src.brokers.base import Candle

            if symbol == "NIFTY" and interval == "minute":
                return [Candle(b.ts, b.open, b.high, b.low, b.close, 0) for b in nifty]
            if symbol == "BANKNIFTY":
                raise RuntimeError("no history")
            return []

    screener = sm.MinuteScreener(sm.ScreenerStore(tmp_path))
    screener.start_day(nifty[0].ts.date(), [])
    noon = datetime.combine(nifty[0].ts.date(), time(12, 0), tzinfo=IST)
    await screener.load_daily_baselines(Reader(), nifty[0].ts.date(), noon)
    assert len(screener.index_bars("NIFTY")) == len(nifty)
    assert screener.index_bars("BANKNIFTY") == []


async def test_a_breakout_seen_late_is_noted_not_traded(db_session_factory, lenient):
    """Started at noon, the loop finds the morning's breakout in the bars: noted as stale."""
    orch = Orchestrator(db_session_factory, breakout_day(), mode="replay",
                        sessions=regular_session, watch_count=lambda: 2,
                        playbooks=lambda: True)  # fmt: skip
    out = await orch.tick(at(12, 0), enabled=True)
    stale = [d for d in out if d.verdict == "stale"]
    assert len(stale) == 1 and stale[0].symbol == "UPCO" and "not traded" in stale[0].reason
    assert not [
        d for d in out if d.step == "signal" and d.verdict == "seen" and d.playbook == "orb"
    ]


async def test_the_playbooks_switched_on_mid_day_start_trading(db_session_factory, lenient):
    on = {"v": False}
    orch = Orchestrator(db_session_factory, breakout_day(), mode="replay",
                        sessions=regular_session, watch_count=lambda: 2,
                        playbooks=lambda: on["v"])  # fmt: skip
    now = at(9, 0)
    while now <= at(9, 40):
        await orch.tick(now, enabled=True)
        now += timedelta(minutes=1)
    assert orch.trader.book is None and orch.status["trading"] is None
    on["v"] = True
    await orch.tick(at(9, 41), enabled=True)
    assert orch.trader.book is not None and orch.trader.book.day == DAY


async def test_before_the_pre_open_the_status_names_todays_session(db_session_factory):
    orch = Orchestrator(db_session_factory, breakout_day(), sessions=regular_session)
    await orch.tick(at(2, 0), enabled=False)
    assert orch.status["state"] == "off"
    assert orch.status["session"] == {"opens": "09:15", "closes": "15:30", "kind": "regular",
                                      "name": None}  # fmt: skip
    await orch.tick(at(19, 0), enabled=False)
    assert orch.status["session"] is None  # today's is over


async def test_the_stocks_are_chosen_only_once_the_screener_has_loaded_them(db_session_factory):
    """Started mid-day, the Screener loads each stock's morning one at a time: no choice before."""
    src = breakout_day()
    loaded = {"v": False}
    src.ready = lambda day: loaded["v"]  # type: ignore[attr-defined]
    orch = Orchestrator(db_session_factory, src, mode="replay", sessions=regular_session,
                        watch_count=lambda: 2)  # fmt: skip
    first = await orch.tick(at(12, 0), enabled=True)
    second = await orch.tick(at(12, 1), enabled=True)
    assert [d.verdict for d in first if d.step == "watchlist"] == ["loading"]
    assert not [d for d in second if d.step == "watchlist"]  # said once
    loaded["v"] = True
    third = await orch.tick(at(12, 2), enabled=True)
    assert [d.verdict for d in third if d.step == "watchlist"] == ["chosen"]


def test_the_live_source_is_ready_once_the_screeners_baselines_are(monkeypatch):
    from src.orchestration import screener_minute
    from src.orchestrator.sources import LiveScreenerSource

    class Status:
        baselines_ready = False

    class Screener:
        day = DAY
        status = Status()
        minutes_whole = False

    monkeypatch.setattr(screener_minute, "get_minute_screener", lambda: Screener())
    src = LiveScreenerSource()
    assert src.ready(DAY) is False
    Screener.status.baselines_ready = True
    assert src.ready(DAY) is False  # the minutes missed at the start are still to be read
    Screener.minutes_whole = True
    assert src.ready(DAY) is True and src.ready(DAY + timedelta(days=1)) is False


async def test_a_restart_mid_day_resumes_the_open_paper_trades(db_session_factory, lenient):
    """The backend restarts with a paper future open: the new loop reloads it, manages it to its
    target, and counts the day's trades as before."""
    from sqlalchemy import select

    from src.models.orchestrator_trade import OrchestratorTrade
    from src.orchestrator.states import state_at
    from src.orchestrator.trading import Trader
    from tests.test_orchestrator_fno import FakeBroker
    from tests.test_orchestrator_trading import a_signal, manage_until, upco_source

    async def gate_ok(*args, **kwargs):
        return None

    source = upco_source([1001.0, 1002.0, 1012.0, 1013.0])
    first = Trader(db_session_factory, mode="paper", run_id=None, reader=FakeBroker(quote=1002.0),
                   overrides={"instrument": "futures", "max_position_pct": 100})  # fmt: skip
    first._gate = gate_ok  # type: ignore[method-assign]
    first.start_day(DAY, {"fno_ban": frozenset(), "results": frozenset()}, {"UPCO": 400})
    await first.load_history(source, ["UPCO"])
    await first.consider(a_signal(), source.minute_bars(DAY, "UPCO", at(10, 0)),
                         state_at(at(10, 0), regular_session(DAY)))  # fmt: skip
    await manage_until(first, source, at(10, 1))  # marked, still open

    again = Trader(db_session_factory, mode="paper", run_id=None,
                   overrides={"instrument": "futures", "max_position_pct": 100})  # fmt: skip
    again._gate = gate_ok  # type: ignore[method-assign]
    again.start_day(DAY, {"fno_ban": frozenset(), "results": frozenset()}, {"UPCO": 400})
    assert await again.resume() == 1
    held = again.book.open["UPCO"]
    assert held.position.kind == "future" and held.position.basis == 2.0 and held.quantity == 400
    assert "UPCO" in again.book.taken  # never a second trade in it today
    out = await manage_until(again, source, at(10, 5))
    assert [d.verdict for d in out] == ["target"]
    async with db_session_factory() as db:
        row = (await db.execute(select(OrchestratorTrade))).scalar_one()
    assert row.exit_value == 1012.0 and row.gross_pnl == pytest.approx(10.0 * 400)

    later = Trader(db_session_factory, mode="paper", run_id=None)
    later.start_day(DAY, {"fno_ban": frozenset(), "results": frozenset()}, {})
    assert await later.resume() == 0  # closed: counted, not reopened
    assert later.status()["trades"] == 1 and later.status()["net"] == pytest.approx(row.net_pnl)
    replay = Trader(db_session_factory, mode="replay", run_id=None)
    replay.start_day(DAY, {}, {})
    assert await replay.resume() == 0


async def test_a_history_backfilled_later_is_read_again(db_session_factory, lenient):
    """The day's history was read before the Screener's backfill: the odds read it again (at most
    every 5 minutes) instead of skipping every setup for the rest of the day."""
    from src.orchestrator.states import state_at
    from src.orchestrator.trading import Trader
    from tests.test_orchestrator_trading import a_signal, history, upco_source

    source = upco_source([1001.0] * 30)
    later = source.past
    source.past = {}
    trader = Trader(db_session_factory, mode="replay", run_id=None)
    trader.start_day(DAY, {"fno_ban": frozenset(), "results": frozenset()}, {})
    await trader.load_history(source, ["UPCO"])
    assert trader.book.history["UPCO"] == []
    source.past = later  # the backfill lands
    out = await trader.consider(a_signal(), source.minute_bars(DAY, "UPCO", at(10, 0)),
                                state_at(at(10, 0), regular_session(DAY)))  # fmt: skip
    assert next(d for d in out if d.step == "odds").verdict == "pass"
    calls = []
    source.history = lambda *a: calls.append(a) or {"UPCO": history(1000.0)}  # type: ignore[method-assign]
    await trader._history_for("UPCO", at(10, 1))
    assert calls == []  # enough sessions now: not read again


def test_the_live_history_takes_older_days_from_the_validation_download(tmp_path):
    import json

    from src.orchestrator.sources import load_history
    from tests.test_orchestrator_trading import past_days, walk

    live, validation = tmp_path / "screener", tmp_path / "screener-validation"
    days = past_days(4)
    for root, kept in ((validation, days[:3]), (live, days[2:])):
        (root / "sessions").mkdir(parents=True)
        for d in kept:
            close = 1.0 if root == live else 2.0
            rows = [[b.start.isoformat() + "+05:30", b.open, b.high, b.low, close, b.volume]
                    for b in walk(d, 1000.0, 1, n=2)]  # fmt: skip
            (root / "sessions" / f"{d.isoformat()}.json").write_text(
                json.dumps({"bars": {"A": rows}})
            )
    got = load_history([live, validation], DAY, ["A"], sessions=4)
    by_day = {}
    for b in got["A"]:
        by_day[b.start.date()] = b.close
    assert sorted(by_day) == days
    assert by_day[days[2]] == 1.0  # kept in both: the live store's
    assert by_day[days[0]] == 2.0


def _without(source, symbol: str, *minutes: time):
    """The same day with some of a stock's one-minute bars missing."""
    whole = source.minute_bars

    def minute_bars(day, asked, now):
        bars = whole(day, asked, now)
        return [b for b in bars if asked != symbol or b.start.time() not in minutes]

    source.minute_bars = minute_bars
    return source


async def test_an_opening_range_with_a_minute_missing_is_said_and_never_traded(
    db_session_factory, lenient
):
    """21 to 28 December 2026: with no 9:15 bar, the first five-minute bar was dropped and the
    ten minutes from 9:20 passed for the fifteen-minute opening range."""
    source = _without(breakout_day(), "UPCO", time(9, 15))
    orch = Orchestrator(db_session_factory, source, mode="replay", sessions=regular_session,
                        watch_count=lambda: 2, playbooks=lambda: True)  # fmt: skip
    out, now = [], at(9, 0)
    while now <= at(11, 0):
        out += await orch.tick(now, enabled=True)
        now += timedelta(minutes=1)
    upco = [d for d in out if d.symbol == "UPCO" and d.playbook == "orb"]
    assert [(d.step, d.verdict) for d in upco] == [("setup", "range_short")]  # once, and no trade
    assert "only 2 of the 3 five-minute bars" in upco[0].reason
    assert upco[0].details["opening_range"]["bars"] == 2
    quiet = [d.verdict for d in out if d.symbol == "QUIETCO" and d.step == "setup"]
    assert quiet == ["range_set"]  # the others are as before
