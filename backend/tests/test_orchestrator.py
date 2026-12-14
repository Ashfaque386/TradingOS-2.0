"""The Trading Day Orchestrator (Phase 2): the day's states, the loop and its decision log, the
on/off control, and replaying a recorded session."""

import json
import uuid
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from src.core.config import get_settings
from src.core.roles import Role
from src.data.session_clock import SessionWindow
from src.engine.daytrade.market import Bar
from src.models.audit_log import AuditLog
from src.models.orchestrator_decision import OrchestratorDecision
from src.orchestrator import replay as replay_module
from src.orchestrator import scheduler as scheduler_module
from src.orchestrator.loop import Orchestrator, regular_session
from src.orchestrator.sources import LiveScreenerSource, StoreSource
from src.orchestrator.states import DayState, phases, state_at

DAY = date(2026, 12, 14)  # a Monday
REGULAR = regular_session(DAY)
PASSWORD = "supersecret1"


def at(hh: int, mm: int, day: date = DAY) -> datetime:
    return datetime.combine(day, time(hh, mm))


# ---------------------------------------------------------------- the day's states


@pytest.mark.parametrize(
    ("clock", "state", "until", "next_state"),
    [
        ((7, 0), DayState.OFF, (8, 30), DayState.PRE_OPEN),
        ((8, 30), DayState.PRE_OPEN, (9, 15), DayState.OPEN),
        ((9, 15), DayState.OPEN, (14, 45), DayState.WIND_DOWN),
        ((14, 45), DayState.WIND_DOWN, (15, 30), DayState.POST),
        ((15, 30), DayState.POST, (18, 0), DayState.OFF),
        ((18, 0), DayState.OFF, None, None),
    ],
)
def test_a_regular_days_states(clock, state, until, next_state):
    st = state_at(at(*clock), REGULAR)
    assert st.state == state and st.next_state == next_state
    assert st.until == (at(*until) if until else None)
    assert st.label


def test_a_holiday_is_off_all_day():
    st = state_at(at(11, 0), [])
    assert (st.state, st.since, st.until, st.session) == (DayState.OFF, None, None, None)


def test_a_special_session_on_a_holiday():
    muhurat = SessionWindow(DAY, time(18, 15), time(19, 15), "special", "Muhurat trading")
    got = [(p.state, p.starts.time(), p.ends.time()) for p in phases(DAY, [muhurat])]
    assert got == [
        (DayState.PRE_OPEN, time(17, 30), time(18, 15)),
        (DayState.OPEN, time(18, 15), time(19, 0)),
        (DayState.WIND_DOWN, time(19, 0), time(19, 15)),
        (DayState.POST, time(19, 15), time(20, 15)),
    ]


def test_a_special_session_after_a_regular_day_does_not_overlap():
    evening = SessionWindow(DAY, time(18, 15), time(19, 15), "special", "Muhurat trading")
    ps = phases(DAY, [*REGULAR, evening])
    assert all(a.ends <= b.starts for a, b in zip(ps, ps[1:], strict=False))
    assert state_at(at(17, 0), [*REGULAR, evening]).state == DayState.POST
    assert state_at(at(18, 5), [*REGULAR, evening]).state == DayState.PRE_OPEN


# ---------------------------------------------------------------- the loop


def minute_bars(day: date, closes: list[float], volume: float = 1000.0) -> list[Bar]:
    out = []
    for k, c in enumerate(closes):
        start = datetime.combine(day, time(9, 15)) + timedelta(minutes=k)
        o = closes[k - 1] if k else c
        out.append(Bar(start, o, max(o, c) + 0.1, min(o, c) - 0.1, c, volume))
    return out


def session_closes(base: float, move: float, at_minute: int, n: int = 375) -> list[float]:
    """Flat around `base` for the opening range, then a step of `move` from `at_minute`."""
    return [base + (0.2 if k % 2 else 0.0) + (move if k >= at_minute else 0.0) for k in range(n)]


class FakeSource:
    name = "fake"

    def __init__(self, bars: dict[str, list[Bar]]) -> None:
        self.bars = bars

    def symbols(self, day: date) -> list[str]:
        return sorted(self.bars)

    def minute_bars(self, day: date, symbol: str, now: datetime) -> list[Bar]:
        return [
            b
            for b in self.bars.get(symbol, [])
            if b.start.date() == day and b.start + timedelta(minutes=1) <= now
        ]


def fake_day() -> FakeSource:
    return FakeSource(
        {
            "UPCO": minute_bars(DAY, session_closes(1000, 5.0, 40), volume=5000),
            "DOWNCO": minute_bars(DAY, session_closes(500, -4.0, 60), volume=3000),
            "FLATCO": minute_bars(DAY, session_closes(200, 0.0, 0), volume=2000),
            "TINYCO": minute_bars(DAY, session_closes(50, 0.0, 0), volume=10),
        }
    )


async def run_day(orch: Orchestrator, start=(8, 0), end=(18, 30)) -> list:
    out = []
    now = at(*start)
    while now <= at(*end):
        out += await orch.tick(now, enabled=True)
        now += timedelta(minutes=1)
    return out


async def test_a_day_through_the_loop(db_session_factory):
    orch = Orchestrator(
        db_session_factory, fake_day(), sessions=regular_session, watch_count=lambda: 3
    )
    decisions = await run_day(orch)
    steps = [(d.step, d.verdict, d.symbol) for d in decisions]
    states = [v for s, v, _ in steps if s == "state"]
    assert states == ["off", "pre_open", "open", "wind_down", "post", "off"]
    assert decisions[0].reason.startswith("On. The market is shut. The next session opens today")
    watch = next(d for d in decisions if d.step == "watchlist")
    assert watch.at == at(9, 30) and watch.details["symbols"] == ["UPCO", "DOWNCO", "FLATCO"]
    assert {s for st, v, s in steps if v == "range_set"} == {"UPCO", "DOWNCO", "FLATCO"}
    trig = {d.symbol: d for d in decisions if d.verdict == "triggered"}
    assert set(trig) == {"UPCO", "DOWNCO"}
    assert trig["UPCO"].details["side"] == "buy" and "closed above" in trig["UPCO"].reason
    assert trig["DOWNCO"].details["side"] == "sell" and "closed below" in trig["DOWNCO"].reason
    assert "A match, not a buy" in trig["UPCO"].reason
    summary = next(d for d in decisions if d.step == "summary")
    assert summary.details == {"watched": ["UPCO", "DOWNCO", "FLATCO"], "up": ["UPCO"],
                               "down": ["DOWNCO"], "quiet": ["FLATCO"]}  # fmt: skip
    assert "1 stayed inside it (FLATCO)" in summary.reason
    async with db_session_factory() as db:
        rows = (await db.execute(select(OrchestratorDecision))).scalars().all()
    assert len(rows) == len(decisions) and {r.mode for r in rows} == {"paper"}
    assert orch.status["state"] == "off" and orch.status["watching"] == ["UPCO", "DOWNCO", "FLATCO"]


async def test_off_it_writes_nothing_and_on_again_it_says_so(db_session_factory):
    orch = Orchestrator(db_session_factory, fake_day(), sessions=regular_session)
    assert await orch.tick(at(10, 0), enabled=False) == []
    assert orch.status["enabled"] is False and orch.status["state"] == "open"
    first = await orch.tick(at(10, 1), enabled=True)
    assert first[0].step == "state" and first[0].reason.startswith("On. The session is open")
    assert (
        await orch.tick(
            at(
                10,
                1,
            ),
            enabled=True,
        )
    ) == []  # same minute: nothing new
    await orch.tick(at(10, 2), enabled=False)
    again = await orch.tick(at(10, 3), enabled=True)
    assert again[0].reason.startswith("On. ")


async def test_no_bars_is_said_once(db_session_factory):
    orch = Orchestrator(db_session_factory, FakeSource({}), sessions=regular_session)
    decisions = await run_day(orch, start=(9, 29), end=(9, 40))
    nodata = [d for d in decisions if d.verdict == "no_data"]
    assert len(nodata) == 1 and "minute Screener reads them" in nodata[0].reason


async def test_the_status_after_the_close_points_at_the_next_pre_open(db_session_factory):
    orch = Orchestrator(db_session_factory, fake_day(), sessions=regular_session)
    await orch.tick(at(19, 0), enabled=False)
    assert orch.status["until"] == "2026-12-15T08:30:00"
    assert orch.status["next_state"] == "pre_open"
    holiday = Orchestrator(db_session_factory, fake_day(), sessions=lambda d: [])
    await holiday.tick(at(19, 0), enabled=True)
    assert holiday.status["until"] is None
    assert "no session is known" in holiday._state_reason(at(19, 0), state_at(at(19, 0), []))


async def test_a_special_session_is_named_and_another_days_open_is_said():
    orch = Orchestrator(None, FakeSource({}))  # type: ignore[arg-type]
    muhurat = SessionWindow(DAY, time(18, 15), time(19, 15), "special", "Muhurat trading")
    orch.sessions = lambda d: [muhurat] if d == DAY else regular_session(d)
    st = state_at(at(18, 20), [muhurat])
    assert "(Muhurat trading) is open until 7:15 PM" in orch._state_reason(at(18, 20), st)
    late = state_at(at(21, 0), [muhurat])
    assert "Tuesday 15 December at 9:15 AM" in orch._state_reason(at(21, 0), late)


# ---------------------------------------------------------------- the sources


def write_store(root: Path, day: date, bars: dict[str, list[Bar]]) -> None:
    folder = root / "sessions"
    folder.mkdir(parents=True, exist_ok=True)
    rows = {
        s: [[(b.start.isoformat() + "+05:30"), b.open, b.high, b.low, b.close, b.volume, None]
            for b in bs]
        for s, bs in bars.items()
    }  # fmt: skip
    (folder / f"{day.isoformat()}.json").write_text(json.dumps({"day": day.isoformat(),
                                                                "bars": rows}))  # fmt: skip
    (folder / "notes.json").write_text("{}")  # not a day: left out


def test_a_store_source_reads_a_kept_session_as_of_a_minute(tmp_path):
    write_store(tmp_path, DAY, {"UPCO": minute_bars(DAY, [1000.0, 1001.0, 1002.0])})
    src = StoreSource(tmp_path)
    assert src.days() == [DAY] and src.symbols(DAY) == ["UPCO"]
    got = src.minute_bars(DAY, "UPCO", at(9, 17))
    assert [b.start.time() for b in got] == [time(9, 15), time(9, 16)]
    assert got[1].close == 1001.0 and got[1].start.tzinfo is None
    assert src.minute_bars(DAY, "NOPE", at(9, 17)) == []
    assert StoreSource(tmp_path / "missing").days() == []


class _Screener:
    def __init__(self, day: date | None) -> None:
        self.day = day
        self.symbols = {"UPCO": object()}

    def session_bars(self, symbol: str) -> list[Any]:
        from src.engine.screener.bars import Bar as ScreenerBar
        from src.orchestrator.sources import IST

        return [ScreenerBar(at(9, 15).replace(tzinfo=IST), 1, 2, 0.5, 1.5, 10),
                ScreenerBar(at(9, 16).replace(tzinfo=IST), 1.5, 2, 1, 1.2, 10)]  # fmt: skip


def test_the_live_source_reads_the_minute_screener(monkeypatch):
    import src.orchestration.screener_minute as sm

    monkeypatch.setattr(sm, "get_minute_screener", lambda: _Screener(DAY))
    live = LiveScreenerSource()
    assert live.symbols(DAY) == ["UPCO"]
    bars = live.minute_bars(DAY, "UPCO", at(9, 17))
    assert [(b.start, b.close) for b in bars] == [(at(9, 15), 1.5), (at(9, 16), 1.2)]
    assert live.minute_bars(DAY, "NOPE", at(9, 17)) == []
    monkeypatch.setattr(sm, "get_minute_screener", lambda: _Screener(None))
    assert live.symbols(DAY) == [] and live.minute_bars(DAY, "UPCO", at(9, 17)) == []


# ---------------------------------------------------------------- the scheduler


async def test_the_live_tick_follows_the_operating_value(db_session_factory, monkeypatch):
    seen = []

    class Probe:
        mode = "paper"
        trader = type("NoDay", (), {"book": None})()

        async def tick(self, now, *, enabled):
            seen.append(enabled)
            raise RuntimeError("a bad tick")  # logged, never raised

    monkeypatch.setattr(get_settings(), "orchestrator", "on")
    await scheduler_module.tick_job(Probe())  # type: ignore[arg-type]
    monkeypatch.setattr(get_settings(), "orchestrator", "off")
    await scheduler_module.tick_job(Probe())  # type: ignore[arg-type]
    assert seen == [True, False]
    sched = scheduler_module.start_orchestrator_scheduler(db_session_factory)
    try:
        assert sched.get_job(scheduler_module.JOB_ID) is not None
        assert scheduler_module.get_orchestrator() is not None
    finally:
        sched.shutdown(wait=False)


# ---------------------------------------------------------------- the API


async def _token(client: AsyncClient, make_user, email: str, role: Role) -> dict[str, str]:
    await make_user(email, PASSWORD, role)
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def test_the_status_reads_before_the_first_tick(client, make_user, monkeypatch):
    monkeypatch.setattr(scheduler_module, "_orchestrator", None)
    auditor = await _token(client, make_user, "orch-aud@example.com", Role.READ_ONLY_AUDITOR)
    resp = await client.get("/api/v1/orchestrator/status", headers=auditor)
    assert resp.status_code == 200
    body = resp.json()
    assert body["state"] in {s.value for s in DayState} and body["mode"] == "paper"
    assert body["source"] == "live"


async def test_the_status_is_the_live_loops_after_a_tick(client, make_user, monkeypatch,
                                                         db_session_factory):  # fmt: skip
    orch = Orchestrator(db_session_factory, fake_day(), sessions=regular_session)
    await orch.tick(at(10, 0), enabled=False)
    monkeypatch.setattr(scheduler_module, "_orchestrator", orch)
    monkeypatch.setattr(get_settings(), "orchestrator", "on")
    auditor = await _token(client, make_user, "orch-aud2@example.com", Role.READ_ONLY_AUDITOR)
    body = (await client.get("/api/v1/orchestrator/status", headers=auditor)).json()
    assert (body["state"], body["enabled"], body["source"]) == ("open", True, "fake")


async def test_turning_it_on_and_off(client, make_user, db_session_factory, monkeypatch):
    monkeypatch.setattr(get_settings(), "orchestrator", "off")
    pm = await _token(client, make_user, "orch-pm@example.com", Role.PORTFOLIO_MANAGER)
    risk = await _token(client, make_user, "orch-risk@example.com", Role.RISK_MANAGER)
    url = "/api/v1/orchestrator/control"
    assert (await client.put(url, json={"orchestrator": "on"}, headers=risk)).status_code == 403
    assert (await client.put(url, json={"orchestrator": "maybe"}, headers=pm)).status_code == 422
    resp = await client.put(url, json={"orchestrator": "on"}, headers=pm)
    assert resp.status_code == 200 and resp.json()["enabled"] is True
    assert get_settings().orchestrator == "on"
    await client.put(url, json={"orchestrator": "on"}, headers=pm)  # no change: nothing written
    await client.put(url, json={"orchestrator": "off"}, headers=pm)
    async with db_session_factory() as db:
        audits = (await db.execute(select(AuditLog).where(
            AuditLog.entity_id == "orchestrator"))).scalars().all()  # fmt: skip
        notes = (await db.execute(select(OrchestratorDecision).where(
            OrchestratorDecision.step == "control"))).scalars().all()  # fmt: skip
    assert [a.details["new"] for a in audits] == ["on", "off"]
    assert sorted(n.verdict for n in notes) == ["off", "on"]
    assert all("orch-pm@example.com" in n.reason for n in notes)
    today = (await client.get("/api/v1/orchestrator/decisions", headers=pm)).json()
    assert [d["verdict"] for d in today][:2] == ["off", "on"]


async def test_replaying_a_recorded_session(client, make_user, db_session_factory, tmp_path,
                                            monkeypatch):  # fmt: skip
    src = fake_day()
    write_store(tmp_path / "rec", DAY, src.bars)
    monkeypatch.setattr(replay_module, "stores", lambda: [StoreSource(tmp_path / "rec", "test")])
    pm = await _token(client, make_user, "orch-pm2@example.com", Role.PORTFOLIO_MANAGER)
    auditor = await _token(client, make_user, "orch-aud3@example.com", Role.READ_ONLY_AUDITOR)
    days = (await client.get("/api/v1/orchestrator/replays/days", headers=auditor)).json()
    assert days == [{"day": "2026-12-14", "source": "test"}]
    url = "/api/v1/orchestrator/replays"
    assert (await client.post(url, json={"day": "2026-12-14"}, headers=auditor)).status_code == 403
    missing = await client.post(url, json={"day": "2026-12-11"}, headers=pm)
    assert missing.status_code == 404
    resp = await client.post(url, json={"day": "2026-12-14", "watch_count": 3}, headers=pm)
    assert resp.status_code == 200
    body = resp.json()
    assert body["watching"] == ["UPCO", "DOWNCO", "FLATCO"]
    assert set(body["triggered"]) == {"UPCO", "DOWNCO"} and body["decisions"] > 10
    rows = (await client.get(f"/api/v1/orchestrator/decisions?run_id={body['run_id']}",
                             headers=auditor)).json()  # fmt: skip
    assert len(rows) == body["decisions"] and {r["mode"] for r in rows} == {"replay"}
    assert rows[0]["at"] > rows[-1]["at"]  # newest first, in the session's own time
    assert rows[-1]["at"].startswith("2026-12-14T08:29")
    real = (await client.get("/api/v1/orchestrator/decisions?day=2026-12-14",
                             headers=auditor)).json()  # fmt: skip
    assert real == []  # a replay never counts as a real day
    other = await client.get(f"/api/v1/orchestrator/decisions?run_id={uuid.uuid4()}",
                             headers=auditor)  # fmt: skip
    assert other.json() == []


def test_a_replay_knows_the_real_calendar_around_its_day():
    from src.orchestrator.loop import recorded_day_sessions

    friday = date(2026, 12, 4)
    sessions = recorded_day_sessions(friday)
    assert sessions(friday)[0].kind == "regular"
    assert list(sessions(date(2026, 12, 5))) == []  # a Saturday
    orch = Orchestrator(None, FakeSource({}), sessions=sessions)  # type: ignore[arg-type]
    after = datetime.combine(friday, time(18, 0))
    reason = orch._state_reason(after, state_at(after, sessions(friday)))
    assert "Monday 7 December at 9:15 AM" in reason


def test_the_recorded_days_come_from_both_stores(tmp_path, monkeypatch):
    write_store(tmp_path / "a", DAY, {})
    write_store(tmp_path / "b", DAY, {})
    write_store(tmp_path / "b", DAY - timedelta(days=3), {})
    monkeypatch.setattr(get_settings(), "data_lake_path", str(tmp_path))
    (tmp_path / "screener").mkdir()
    (tmp_path / "a").rename(tmp_path / "screener" / "x")
    write_store(tmp_path / "screener", DAY, {})
    write_store(tmp_path / "screener-validation", DAY - timedelta(days=3), {})
    assert replay_module.recorded_days() == [
        {"day": "2026-12-14", "source": "the Screener's kept sessions"},
        {"day": "2026-12-11", "source": "the Screener validation download"},
    ]
    assert replay_module.store_for(DAY - timedelta(days=3)).name.endswith("download")
    assert replay_module.store_for(date(2020, 1, 1)) is None


async def test_the_lanes_of_a_recorded_day_and_of_today(client, make_user, tmp_path, monkeypatch):
    src = fake_day()
    write_store(tmp_path / "rec", DAY, src.bars)
    monkeypatch.setattr(replay_module, "stores", lambda: [StoreSource(tmp_path / "rec", "test")])
    import src.api.routes.orchestrator as orchestrator_routes

    # the recorded day is in the past whatever the real date is
    monkeypatch.setattr(orchestrator_routes, "_now", lambda: at(11, 0, DAY + timedelta(days=2)))
    auditor = await _token(client, make_user, "orch-aud4@example.com", Role.READ_ONLY_AUDITOR)
    url = "/api/v1/orchestrator/lanes"
    resp = await client.get(f"{url}?day=2026-12-14&symbols=upco, flatco,NOPE", headers=auditor)
    assert resp.status_code == 200
    body = resp.json()
    assert body["source"] == "test" and [ln["symbol"] for ln in body["lanes"]] == [
        "UPCO", "FLATCO", "NOPE"]  # fmt: skip
    up = body["lanes"][0]
    assert len(up["bars"]) == 75 and up["bars"][0][0] == "09:15" and up["bars"][-1][0] == "15:25"
    assert up["opening_range"][0] < up["opening_range"][1]
    assert body["lanes"][2] == {"symbol": "NOPE", "opening_range": None, "bars": []}
    missing = await client.get(f"{url}?day=2026-12-11&symbols=UPCO", headers=auditor)
    assert missing.status_code == 404
    import src.orchestration.screener_minute as sm

    monkeypatch.setattr(sm, "get_minute_screener", lambda: _Screener(None))
    live = (await client.get(f"{url}?symbols=UPCO", headers=auditor)).json()
    assert live["source"] == "live" and live["lanes"] == [
        {"symbol": "UPCO", "opening_range": None, "bars": []}]  # fmt: skip
