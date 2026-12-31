"""Phase 5: the orchestrator's alerts, NSE's announcements and the daily and weekly reports."""

from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from src.api.routes import orchestrator as routes_module
from src.core.config import get_settings
from src.core.roles import Role
from src.data import nse_lists
from src.models.orchestrator_decision import OrchestratorDecision
from src.models.orchestrator_report import OrchestratorReport
from src.models.orchestrator_trade import OrchestratorTrade
from src.notifications.types import AlertLevel
from src.orchestrator import agents, alerts, lessons, news, reports
from src.orchestrator import scheduler as scheduler_module
from src.orchestrator.loop import Decision, Orchestrator, regular_session
from src.orchestrator.states import DayState, state_at
from src.orchestrator.trading import Trader
from tests.test_orchestrator_trading import (
    DAY,
    a_signal,
    at,
    breakout_day,
    manage_until,
    upco_source,
)

PASSWORD = "supersecret1"


@pytest.fixture
def lenient(monkeypatch):
    s = get_settings()
    for name, value in (
        ("orchestrator_min_edge", -100.0),
        ("orchestrator_capital", 500_000.0),
        ("orchestrator_max_loss_per_trade", 2_500.0),
        ("orchestrator_max_daily_loss", 7_500.0),
        ("orchestrator_max_trades_per_day", 5),
        ("orchestrator_target_r", 2.0),
        ("orchestrator_instrument", "cash"),
        ("orchestrator_move_alert_pct", 1.0),
    ):
        monkeypatch.setattr(s, name, value)
    return s


@pytest.fixture
def sent(monkeypatch):
    out: list[tuple[AlertLevel, str, str]] = []

    async def fake_notify(level, *, title, body, details=None):
        out.append((level, title, body))
        return []

    import src.notifications.dispatch as dispatch

    monkeypatch.setattr(dispatch, "notify", fake_notify)
    return out


def d(step, verdict, reason="x", symbol=None, at_=None):
    return Decision(at_ or at(10, 0), DayState.OPEN, step, verdict, reason, symbol=symbol)


# ---------------------------------------------------------------- alerts


def test_each_alert_rule_has_its_level():
    assert alerts.message(d("state", "open", "The session is open."))[0] == AlertLevel.PLAN
    assert alerts.message(d("plan", "day", "Watching A."))[:2] == (AlertLevel.PLAN, "Today's plan")
    level, title, body = alerts.message(d("order", "filled", "Bought 5 A.", "A"))
    assert (level, title) == (AlertLevel.TRADE, "Paper entry — A") and body.startswith(
        "Bought 5 A."
    )
    assert body.endswith("(10:00 IST)")
    assert alerts.message(d("exit", "target", "Sold.", "A"))[1] == "Paper exit — A"
    assert alerts.message(d("exit", "held", "Held.", "A"))[1] == "Exit held — A"
    assert alerts.message(d("move", "up", "A is 1% up.", "A"))[0] == AlertLevel.TRADE
    assert alerts.message(d("reminder", "flat_by", "2 close."))[0] == AlertLevel.TRADE
    assert alerts.message(d("news", "watched", "NSE.", "A"))[0] == AlertLevel.PLAN
    assert alerts.message(d("news", "open_trade", "NSE.", "A"))[0] == AlertLevel.TRADE
    for quiet in (
        ("setup", "triggered"),
        ("odds", "skipped"),
        ("watchlist", "chosen"),
        ("signal", "stale"),
        ("state", "post"),
    ):
        assert alerts.message(d(*quiet)) is None


async def test_alerts_are_sent_in_the_background_and_never_raise(sent, monkeypatch):
    assert alerts.dispatch([d("odds", "skipped")]) == 0
    assert (
        alerts.dispatch([d("order", "filled", "Bought.", "A"), d("exit", "stop", "Out.", "A")]) == 2
    )
    await alerts.drain()
    assert [s[1] for s in sent] == ["Paper entry — A", "Paper exit — A"]

    import src.notifications.dispatch as dispatch

    async def boom(*args, **kwargs):
        raise RuntimeError("down")

    monkeypatch.setattr(dispatch, "notify", boom)
    alerts.dispatch([d("order", "filled", "Bought.", "A")])
    await alerts.drain()  # logged, not raised


async def test_the_live_tick_sends_its_alerts(db_session_factory, monkeypatch, sent):
    orch = Orchestrator(db_session_factory, breakout_day(), sessions=regular_session)
    monkeypatch.setattr(get_settings(), "orchestrator", "on")
    monkeypatch.setattr(
        scheduler_module,
        "datetime",
        type(
            "T",
            (),
            {
                "now": staticmethod(
                    lambda tz=None: datetime.combine(DAY, datetime.min.time()).replace(
                        hour=9, minute=16, tzinfo=tz
                    )
                )
            },
        ),
    )
    await scheduler_module.tick_job(orch)
    await alerts.drain()
    assert [s[1] for s in sent] == ["Opening bell"]


async def test_a_move_alert_rings_once_each_way(db_session_factory, lenient):
    source = upco_source([1001.0, 1011.0, 1012.0, 1013.0, 989.0])
    trader = Trader(db_session_factory, mode="paper", run_id=None)

    async def gate_ok(*args, **kwargs):
        return None

    trader._gate = gate_ok  # type: ignore[method-assign]
    trader.start_day(DAY, {"fno_ban": frozenset(), "results": frozenset()})
    await trader.load_history(source, ["UPCO"])
    sig = a_signal(stop=980.0)
    await trader.consider(
        sig, source.minute_bars(DAY, "UPCO", sig.at), state_at(sig.at, regular_session(DAY))
    )
    out = await manage_until(trader, source, at(10, 6))
    moves = [x for x in out if x.step == "move"]
    assert [m.verdict for m in moves] == ["up", "down"]
    assert "1.10% up from the entry at ₹1,000.00, for the trade" in moves[0].reason
    assert "against the trade" in moves[1].reason
    replay = Trader(db_session_factory, mode="replay", run_id=None)
    assert replay._move_alert(trader.book.open["UPCO"], 1100.0, at(10, 7), None) == []  # type: ignore[arg-type]


async def test_the_plan_and_the_flat_by_reminder(db_session_factory, lenient):
    async with db_session_factory() as db:
        await nse_lists.store(db, [nse_lists.DayList("fno_ban", DAY, ("UPCO",), "t")])
        await db.commit()
    orch = Orchestrator(
        db_session_factory,
        breakout_day(),
        mode="replay",
        sessions=regular_session,
        watch_count=lambda: 2,
        playbooks=lambda: True,
    )
    out, now = [], at(9, 0)
    while now <= at(15, 9):
        out += await orch.tick(now, enabled=True)
        now += timedelta(minutes=1)
    plan = next(x for x in out if x.step == "plan")
    assert plan.reason.startswith("Watching UPCO, QUIETCO.")
    assert "on paper in cash: at most ₹2,500 a trade, ₹7,500 a day, 5 trades" in plan.reason
    assert "UPCO is in the F&O ban period." in plan.reason
    assert "results calendar for today could not be read" in plan.reason
    reminders = [x for x in out if x.step == "reminder"]
    assert reminders == [] or len(reminders) == 1  # only with a trade still open at 15:05

    off = Orchestrator(
        db_session_factory,
        breakout_day(),
        mode="replay",
        sessions=regular_session,
        watch_count=lambda: 2,
    )
    out, now = [], at(9, 29)
    while now <= at(9, 31):
        out += await off.tick(now, enabled=True)
        now += timedelta(minutes=1)
    assert "The playbooks are off" in next(x for x in out if x.step == "plan").reason


async def test_the_flat_by_reminder_names_the_open_trades(db_session_factory, lenient):
    orch = Orchestrator(db_session_factory, breakout_day(), mode="replay", sessions=regular_session)
    orch.trader.open_symbols = lambda: ["SBIN", "PIIND"]  # type: ignore[method-assign]
    st = state_at(at(15, 4), regular_session(DAY))
    assert orch._flat_by_reminder(at(15, 4), st) == []
    got = orch._flat_by_reminder(at(15, 5), st)
    assert (
        got[0].reason.startswith("2 paper trades close at 3:10 PM")
        and "SBIN, PIIND" in got[0].reason
    )
    assert orch._flat_by_reminder(at(15, 6), st) == []  # once a day


# ---------------------------------------------------------------- NSE's announcements


ROWS = [
    {
        "symbol": "upco",
        "desc": "Outcome of Board Meeting",
        "attchmntText": "Results approved.",
        "sort_date": "2026-12-14 11:05:00",
        "seq_id": "101",
        "attchmntFile": "https://x/1.pdf",
    },
    {"symbol": "OTHER", "desc": "Trading window", "an_dt": "14-Dec-2026 10:00:00", "seq_id": "102"},
    {"symbol": "", "desc": "no symbol"},
    {"symbol": "QUIETCO", "desc": "Press  release", "sort_date": "bad"},
]


def test_announcements_are_read_oldest_first():
    got = nse_lists.parse_announcements(ROWS)
    assert [a.symbol for a in got] == ["QUIETCO", "OTHER", "UPCO"]
    upco = got[-1]
    assert (upco.key, upco.at, upco.subject, upco.link) == (
        "101",
        datetime(2026, 12, 14, 11, 5),
        "Outcome of Board Meeting",
        "https://x/1.pdf",
    )
    assert got[0].subject == "Press release" and got[0].key.startswith("QUIETCO|")


async def test_announcements_are_downloaded_with_nses_cookies():
    asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        if request.url.path == "/api/corporate-announcements":
            assert request.url.params["from_date"] == "14-12-2026"
            return httpx.Response(200, json={"data": ROWS})
        return httpx.Response(200, text="<html></html>")

    got = await nse_lists.fetch_announcements(DAY, httpx.MockTransport(handler))
    assert len(got) == 3 and asked[0].startswith("/companies-listing")
    with pytest.raises(nse_lists.NseListError, match="403"):
        await nse_lists.fetch_announcements(DAY, httpx.MockTransport(lambda r: httpx.Response(403)))


async def test_news_about_the_watched_stocks_is_said_once(db_session_factory, monkeypatch):
    monkeypatch.setattr(get_settings(), "fo_universe_fetch", "on")
    orch = Orchestrator(db_session_factory, breakout_day(), sessions=regular_session)
    orch.status = {"watching": ["UPCO", "QUIETCO"]}
    orch.trader.open_symbols = lambda: ["UPCO"]  # type: ignore[method-assign]

    async def fetch(day):
        return nse_lists.parse_announcements(ROWS)

    first = await news.look(orch, at(11, 10), fetch)
    assert {(x.symbol, x.verdict) for x in first} == {
        ("UPCO", "open_trade"),
        ("QUIETCO", "watched"),
    }
    upco = next(x for x in first if x.symbol == "UPCO")
    assert upco.reason.startswith(
        "NSE announcement from UPCO at 11:05 AM: Outcome of Board Meeting."
    )
    assert await news.look(orch, at(11, 20), fetch) == []  # seen
    async with db_session_factory() as db:
        assert len((await db.execute(select(OrchestratorDecision))).scalars().all()) == 2

    restarted = Orchestrator(db_session_factory, breakout_day(), sessions=regular_session)
    restarted.status = {"watching": ["UPCO"]}
    assert await news.look(restarted, at(11, 30), fetch) == []  # the log remembers


async def test_news_waits_for_its_switch_the_session_and_a_watch_list(
    db_session_factory, monkeypatch
):
    orch = Orchestrator(db_session_factory, breakout_day(), sessions=regular_session)
    orch.status = {"watching": ["UPCO"]}

    async def fetch(day):
        return nse_lists.parse_announcements(ROWS)

    async def refused(day):
        raise nse_lists.NseListError("NSE answered 403")

    monkeypatch.setattr(get_settings(), "fo_universe_fetch", "off")
    assert await news.look(orch, at(11, 0), fetch) == []
    monkeypatch.setattr(get_settings(), "fo_universe_fetch", "on")
    assert await news.look(orch, at(19, 0), fetch) == []  # after the day
    assert await news.look(orch, at(11, 0), refused) == []  # tried again later
    orch.status = {"watching": []}
    assert await news.look(orch, at(11, 0), fetch) == []


async def test_the_news_job_sends_what_it_found(db_session_factory, monkeypatch, sent):
    orch = Orchestrator(db_session_factory, breakout_day(), sessions=regular_session)

    async def found(o, now, fetch=None):
        return [d("news", "watched", "NSE announcement from UPCO.", "UPCO")]

    monkeypatch.setattr(news, "look", found)
    monkeypatch.setattr(get_settings(), "orchestrator", "off")
    await scheduler_module.news_job(orch)
    monkeypatch.setattr(get_settings(), "orchestrator", "on")
    await scheduler_module.news_job(orch)
    await alerts.drain()
    assert [s[1] for s in sent] == ["NSE announcement — UPCO"]


# ---------------------------------------------------------------- reports


async def traded_day(db_session_factory, lenient) -> None:
    """A paper day: one trade to its target, one to its stop, a setup skipped on its odds."""
    trader = Trader(db_session_factory, mode="paper", run_id=None)

    async def gate_ok(*args, **kwargs):
        return None

    trader._gate = gate_ok  # type: ignore[method-assign]
    trader.start_day(DAY, {"fno_ban": frozenset(), "results": frozenset()})
    up = upco_source([1001.0, 1004.0, 1012.0])
    await trader.load_history(up, ["UPCO"])
    await trader.consider(
        a_signal(),
        up.minute_bars(DAY, "UPCO", at(10, 0)),
        state_at(at(10, 0), regular_session(DAY)),
    )
    await manage_until(trader, up, at(10, 5))
    down = upco_source([999.0, 994.0])
    down.today["DOWNCO"] = down.today.pop("UPCO")
    down.past["DOWNCO"] = down.past.pop("UPCO")
    await trader.load_history(down, ["DOWNCO"])
    await trader.consider(
        a_signal(symbol="DOWNCO"),
        down.minute_bars(DAY, "DOWNCO", at(10, 0)),
        state_at(at(10, 0), regular_session(DAY)),
    )
    await manage_until(trader, down, at(10, 5))
    async with db_session_factory() as db:
        for step, verdict in (("signal", "seen"), ("odds", "skipped")):
            db.add(
                OrchestratorDecision(
                    at=datetime.combine(DAY, datetime.min.time()).astimezone(),
                    day=DAY,
                    mode="paper",
                    state="open",
                    step=step,
                    verdict=verdict,
                    symbol="QUIETCO",
                    playbook="orb",
                    reason="x",
                    details={},
                )
            )
        await db.commit()


async def test_the_daily_report_in_numbers_and_words(db_session_factory, lenient):
    await traded_day(db_session_factory, lenient)
    async with db_session_factory() as db:
        report = await reports.build(db, "daily", DAY, DAY)
    n = report.numbers
    assert (n["trades"], n["won"], n["open"], n["weighed"]) == (
        2,
        1,
        0,
        1,
    )  # decisions: the loop writes them
    assert n["by_playbook"]["orb"]["trades"] == 2 and n["skipped"] == {"odds/skipped": 1}
    assert n["best"]["symbol"] == "UPCO" and n["worst"]["symbol"] == "DOWNCO"
    assert n["avg_r"] is not None and n["net"] == pytest.approx(n["gross"] - n["costs"])
    assert report.title == "Daily report, Monday 14 December 2026"
    assert "2 paper trades closed, 1 of 2 won" in report.body
    assert "Opening-range breakout: 2 trades, 1 won" in report.body
    assert "1 setup weighed; 1 skipped on their odds." in report.body
    async with db_session_factory() as db:  # written again: replaced, not added
        await reports.build(db, "daily", DAY, DAY)
        assert len((await db.execute(select(OrchestratorReport))).scalars().all()) == 1


async def test_a_day_without_trades_says_so(db_session_factory):
    async with db_session_factory() as db:
        report = await reports.build(db, "daily", DAY, DAY)
    assert report.body.startswith("No paper trade was taken.")
    assert report.numbers["avg_r"] is None and report.numbers["best"] is None


async def test_the_report_jobs_send_and_keep_their_reports(db_session_factory, lenient, sent):
    await traded_day(db_session_factory, lenient)
    daily = await reports.run_daily_report_job(db_session_factory, today=DAY)
    assert daily is not None and sent[-1][0] == AlertLevel.REPORT and sent[-1][1] == daily.title
    assert await reports.run_daily_report_job(db_session_factory, today=date(2026, 12, 13)) is None
    weekly = await reports.run_weekly_report_job(db_session_factory, today=date(2026, 12, 19))
    assert weekly is not None and (weekly.period_start, weekly.period_end) == (
        date(2026, 12, 14),
        date(2026, 12, 18),
    )
    assert weekly.title == "Weekly report, 14 Dec to 18 Dec 2026" and weekly.numbers["trades"] == 2
    midweek = await reports.run_weekly_report_job(db_session_factory, today=date(2026, 12, 16))
    assert midweek.period_end == date(2026, 12, 16)


async def test_the_days_report_is_credited_to_its_agents_and_kept_as_a_lesson(
    db_session_factory, lenient, sent, monkeypatch
):
    """The mistakes (post-trade review), the review (evaluator) and the lesson (memory agent) are
    each a line under their agent; the next day's review is given the lessons."""
    await traded_day(db_session_factory, lenient)

    async def review(agent_id, task, **_):
        return agents.Written("Two stops in a row on breakouts.", "Ollama (tiny)", "DeepSeek")

    monkeypatch.setattr(agents, "sign", review)
    report = await reports.run_daily_report_job(db_session_factory, today=DAY)
    assert report is not None
    async with db_session_factory() as db:
        lines = {
            d.agent: d
            for d in (
                await db.execute(
                    select(OrchestratorDecision).where(
                        OrchestratorDecision.agent.in_(
                            ["post-trade-review-agent", "evaluator", "memory-agent"]
                        )
                    )
                )
            ).scalars()
        }
    assert set(lines) == {"post-trade-review-agent", "evaluator", "memory-agent"}
    assert lines["post-trade-review-agent"].step == "review"
    assert "Two stops in a row" in lines["evaluator"].reason
    who = "written by Ollama (tiny), because DeepSeek did not answer"
    assert who in lines["evaluator"].reason and f"Review (Evaluator, {who}):" in report.body
    assert "the memory is not available now" in lines["memory-agent"].reason  # none in the tests
    assert lines["memory-agent"].details["in_memory"] is False
    assert lines["memory-agent"].symbol is None  # never counted as a setup

    async with db_session_factory() as db:
        before = await lessons.recent(db, DAY + timedelta(days=1))
        assert len(before) == 1 and before[0].startswith("14 Dec: 2 trade(s)")
        assert "review: Two stops in a row" in before[0]
    task = agents.review_task("A report.", None, before)
    assert "kept by the memory agent" in task and "14 Dec: 2 trade(s)" in task


class Memory:
    """The memory service, as far as the lessons use it."""

    def __init__(self) -> None:
        self.on, self.notes = True, {}

    async def remember(self, kind, text, metadata=None, *, key=None):
        if not self.on:
            raise RuntimeError("vector store unreachable")
        self.notes[key] = (kind, text, metadata)
        return key


def _daily(day: date, **numbers) -> OrchestratorReport:
    return OrchestratorReport(
        kind="daily", mode="paper", period_start=day, period_end=day, title="t", body="b",
        numbers={"trades": 0, "net": 0.0, **numbers},
    )  # fmt: skip


async def test_every_days_lesson_reaches_the_memory_once_even_after_an_evening_it_was_down(
    db_session_factory,
):
    """No lesson was ever stored until 1 Jan 2027: the 11 reports already written catch up too."""
    memory = Memory()
    async with db_session_factory() as db:
        db.add_all([_daily(DAY, weighed=34), _daily(DAY + timedelta(days=1), review="Quiet.")])
        db.add(_daily(DAY + timedelta(days=2)))
        live = _daily(DAY)
        live.mode = "live"
        db.add(live)
        await db.commit()

    memory.on = False
    kept, why = await lessons.keep(db_session_factory, memory)
    assert kept == 0 and "unreachable" in why and memory.notes == {}

    memory.on = True
    assert await lessons.keep(db_session_factory, memory) == (3, None)
    assert list(memory.notes) == [f"daily-report/paper/{DAY + timedelta(days=i)}" for i in range(3)]
    kind, text, about = memory.notes[f"daily-report/paper/{DAY}"]
    assert kind == "organization" and "34 setups weighed" in text
    assert about == {"source": "daily-report", "day": DAY.isoformat(), "mode": "paper"}

    memory.notes.clear()  # a person deleted them: they stay deleted
    assert await lessons.keep(db_session_factory, memory) == (0, None) and memory.notes == {}


async def test_the_review_is_given_the_earlier_days_most_like_today(
    db_session_factory, lenient, sent, monkeypatch
):
    await traded_day(db_session_factory, lenient)
    async with db_session_factory() as db:
        db.add(_daily(DAY - timedelta(days=3), weighed=5))
        await db.commit()
    asked: dict[str, object] = {}

    async def alike(about, leave_out=()):
        asked["about"], asked["leave_out"] = about, list(leave_out)
        return ["2 Dec: 4 trade(s), net ₹-900."]

    async def sign(agent_id, task, **_):
        asked["task"] = task
        return None

    monkeypatch.setattr(lessons, "alike", alike)
    monkeypatch.setattr(agents, "sign", sign)
    report = await reports.run_daily_report_job(db_session_factory, today=DAY)
    assert report is not None and "review" not in report.numbers
    assert str(asked["about"]).startswith("14 Dec: 2 trade(s)")
    assert asked["leave_out"] == [DAY.isoformat(), (DAY - timedelta(days=3)).isoformat()]
    assert "most like today: 2 Dec: 4 trade(s)" in str(asked["task"])


async def test_a_failing_report_job_is_logged_not_raised(monkeypatch):
    def broken():
        raise RuntimeError("no database")

    assert await reports.run_daily_report_job(broken, today=DAY) is None
    assert await reports.run_weekly_report_job(broken, today=DAY) is None


async def test_the_scheduler_registers_the_news_and_report_jobs(db_session_factory):
    scheduler = scheduler_module.start_orchestrator_scheduler(db_session_factory)
    try:
        ids = {job.id for job in scheduler.get_jobs()}
        assert {
            "orchestrator_tick",
            "orchestrator_news",
            "orchestrator_daily_report",
            "orchestrator_weekly_report",
        } <= ids
    finally:
        scheduler.shutdown(wait=False)


async def _token(client, make_user, email: str, role: Role) -> dict[str, str]:
    await make_user(email, PASSWORD, role)
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def test_the_reports_and_the_journal_over_the_api(
    client, make_user, db_session_factory, lenient
):
    await traded_day(db_session_factory, lenient)
    async with db_session_factory() as db:
        await reports.build(db, "daily", DAY, DAY)
        await reports.build(db, "weekly", DAY, DAY + timedelta(days=4))
    auditor = await _token(client, make_user, "rep-aud@example.com", Role.READ_ONLY_AUDITOR)
    got = (await client.get("/api/v1/orchestrator/reports", headers=auditor)).json()
    assert [r["kind"] for r in got] == ["daily", "weekly"] or {r["kind"] for r in got} == {
        "daily",
        "weekly",
    }
    weekly = (await client.get("/api/v1/orchestrator/reports?kind=weekly", headers=auditor)).json()
    assert len(weekly) == 1 and weekly[0]["numbers"]["trades"] == 2
    bad = await client.get("/api/v1/orchestrator/reports?kind=monthly", headers=auditor)
    assert bad.status_code == 422
    journal = (
        await client.get(
            f"/api/v1/orchestrator/trades?since={DAY - timedelta(days=30)}" f"&until={DAY}",
            headers=auditor,
        )
    ).json()
    assert len(journal) == 2 and {t["symbol"] for t in journal} == {"UPCO", "DOWNCO"}
    assert (await client.get("/api/v1/orchestrator/reports")).status_code == 401


# ---------------------------------------------------------------- one pipeline: by mode, once


def _decision(symbol: str, step: str, verdict: str, minute: int, mode: str = "paper"):
    return OrchestratorDecision(
        at=datetime.combine(DAY, datetime.min.time()).astimezone() + timedelta(minutes=minute),
        day=DAY, mode=mode, state="open", step=step, verdict=verdict, symbol=symbol,
        playbook="orb", reason="x", details={},
    )  # fmt: skip


def test_each_setup_counts_once_and_by_its_last_reason():
    ds = [
        # weighed twice (a restart), skipped on odds then, on the second look, too late
        _decision("A", "signal", "seen", 1), _decision("A", "odds", "skipped", 2),
        _decision("A", "signal", "stale", 30),
        # seen too late, nothing else
        _decision("B", "signal", "stale", 5),
        # traded: weighed, never counted as skipped
        _decision("C", "signal", "seen", 6), _decision("C", "odds", "skipped", 7),
        _decision("C", "order", "filled", 40),
        # a skip with no signal seen is not a setup
        _decision("D", "odds", "skipped", 8),
    ]  # fmt: skip
    n = reports.summarise([], ds)
    assert n["weighed"] == 3
    assert n["skipped"] == {"signal/stale": 2}
    assert sum(n["skipped"].values()) <= n["weighed"]


async def test_a_live_day_gets_its_own_report(db_session_factory, sent):
    async with db_session_factory() as db:
        db.add(_decision("UPCO", "signal", "seen", 1, mode="live"))
        await db.commit()
    await reports.run_daily_report_job(db_session_factory, today=DAY)
    async with db_session_factory() as db:
        rows = {r.mode: r for r in (await db.execute(select(OrchestratorReport))).scalars()}
    assert set(rows) == {"paper", "live"}
    assert rows["live"].title.endswith("(live)") and rows["live"].body.startswith(
        "No live trade was taken."
    )
    assert rows["live"].body.endswith("Live trades, at the broker's fills.")
    assert [t for _, t, _ in sent[-2:]] == [rows["paper"].title, rows["live"].title]


async def test_trades_reports_and_pnl_by_mode_over_the_api(
    client, make_user, db_session_factory, lenient, monkeypatch
):
    await traded_day(db_session_factory, lenient)
    monkeypatch.setattr(routes_module, "_now", lambda: datetime.combine(DAY, datetime.min.time()))
    async with db_session_factory() as db:
        await reports.build(db, "daily", DAY, DAY)
    auditor = await _token(client, make_user, "mode-aud@example.com", Role.READ_ONLY_AUDITOR)
    base = "/api/v1/orchestrator"
    paper = (await client.get(f"{base}/trades?day={DAY}&mode=paper", headers=auditor)).json()
    live = (await client.get(f"{base}/trades?day={DAY}&mode=live", headers=auditor)).json()
    assert len(paper) == 2 and live == []
    assert (await client.get(f"{base}/trades?mode=dry", headers=auditor)).status_code == 422
    assert (await client.get(f"{base}/reports?mode=live", headers=auditor)).json() == []
    assert len((await client.get(f"{base}/reports?mode=paper", headers=auditor)).json()) == 1
    pnl = (await client.get(f"{base}/pnl?mode=paper", headers=auditor)).json()
    assert (pnl["mode"], pnl["closed"], pnl["open"]) == ("paper", 2, 0)
    assert pnl["realized_net"] == pytest.approx(sum(t["net_pnl"] for t in paper), abs=0.01)
    assert pnl["realized_net"] == pytest.approx(
        pnl["realized_gross"] - pnl["realized_costs"], abs=0.02
    )
    default = (await client.get(f"{base}/pnl", headers=auditor)).json()
    assert default["mode"] == "paper"


# ---------------------------------------------------------------- the day's mistakes


def a_trade(**changes) -> OrchestratorTrade:
    """A closed UPCO buy, stopped 10 minutes in: risk 250, costs 53 (0.21R), odds +0.2R."""
    values = dict(
        day=DAY, mode="paper", playbook="orb", symbol="UPCO", side="buy", quantity=50,
        entry_at=datetime(2026, 12, 14, 4, 30, tzinfo=UTC), entry_price=1000.0, stop=995.0,
        target=1010.0, flat_by="15:10", status="closed",
        exit_at=datetime(2026, 12, 14, 4, 40, tzinfo=UTC), exit_price=995.0, exit_reason="stop",
        gross_pnl=-250.0, costs=53.0, net_pnl=-303.0, odds={"avg_R_after_costs": 0.2},
        details={"max_loss": 303.0}, instrument="equity",
    )  # fmt: skip
    values.update(changes)
    return OrchestratorTrade(**values)


def test_each_closed_trade_is_checked_for_the_days_mistakes():
    later = datetime(2026, 12, 14, 4, 50, tzinfo=UTC)
    assert reports.mistakes(a_trade()) == ["fast_stop"]
    assert reports.mistakes(a_trade(exit_at=later)) == []
    # costs of 120 on a risk of 100: over half of it
    assert reports.mistakes(a_trade(exit_at=later, costs=120.0, details={"max_loss": 220.0})) == [
        "cost_heavy"
    ]
    stuck = a_trade(
        odds={"avg_R_after_costs": -0.1},
        exit_reason="session_end",
        exit_at=datetime(2026, 12, 14, 10, 0, tzinfo=UTC),
    )
    assert reports.mistakes(stuck) == ["negative_odds", "held_to_close"]
    assert reports.mistakes(a_trade(status="open")) == []


def test_the_reports_count_and_name_the_mistakes():
    won = a_trade(
        symbol="WINCO", exit_reason="target", exit_at=datetime(2026, 12, 14, 5, 30, tzinfo=UTC),
        net_pnl=447.0, gross_pnl=500.0,
    )  # fmt: skip
    n = reports.summarise([a_trade(), won], [])
    assert n["mistakes"] == {"fast_stop": 1}
    assert n["mistaken_trades"] == [
        {"symbol": "UPCO", "playbook": "orb", "day": "2026-12-14", "net": -303.0,
         "tags": ["fast_stop"]}
    ]  # fmt: skip
    _, daily = reports.words("daily", DAY, DAY, n)
    assert "Mistakes, by rule: 1 stopped within 15 minutes." in daily
    assert "- UPCO (opening-range breakout, -₹303): stopped within 15 minutes." in daily
    _, weekly = reports.words("weekly", DAY, DAY, n)
    assert "What the research tries against them: stopped within 15 minutes, the most-costs" in (
        weekly
    )
    assert reports.summarise([won], [])["mistakes"] == {}


def test_the_evaluator_is_given_the_mistakes_and_proposes_nothing():
    task = agents.review_task("6 trades.", {"fast_stop": 4, "cost_heavy": 2})
    assert "fast_stop 4, cost_heavy 2" in task and "propose no setting yourself" in task
    assert "tagged by rule" not in agents.review_task("6 trades.")
