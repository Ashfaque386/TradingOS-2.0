"""Phase 6: the off-day research. Its variants, finding a day's setups once, playing a variant over
them, the walk-forward check and its proposals, a whole study, its schedule, and the API that starts
one and approves or rejects what it proposes."""

from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select

from src.core import operator_settings as ops
from src.core.config import get_settings
from src.core.roles import Role
from src.engine.paper_trading.market_hours import IST
from src.models.audit_log import AuditLog
from src.models.orchestrator_decision import OrchestratorDecision
from src.models.playbook_backtest import PlaybookBacktest
from src.models.research import ResearchProposal, ResearchStudy
from src.orchestrator import research, research_ranges
from src.orchestrator.playbooks import Signal, with_buffer
from tests.test_orchestrator_trading import DAY, Source, breakout_day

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
        ("orchestrator_stop_buffer_atr", 0.1),
    ):
        monkeypatch.setattr(s, name, value)
    return s


def rec(net: float, risk: float = 100.0, playbook: str = "orb") -> dict:
    return {"net_pnl": net, "max_loss": risk, "playbook": playbook, "status": "closed"}


# ---------------------------------------------------------------- the parts


def test_the_variants_change_one_setting_at_a_time():
    got = research.variants({"target_r": 2.0, "stop_buffer_atr": 0.1, "min_edge": 0.0})
    assert [(v.name, v.key, v.value) for v in got] == [
        ("current", None, None),
        ("target 1.5R", "target_r", 1.5),
        ("target 2.5R", "target_r", 2.5),
        ("stop buffer 0.25 ATR", "stop_buffer_atr", 0.25),
        ("stop buffer 0.5 ATR", "stop_buffer_atr", 0.5),
        ("minimum edge -5", "min_edge", -5.0),
        ("minimum edge +5", "min_edge", 5.0),
        ("least expected R +0", "min_expected_r", 0.0),
        ("least expected R +0.1", "min_expected_r", 0.1),
        ("costs at most 0.25R", "max_cost_r", 0.25),
        ("costs at most 0.4R", "max_cost_r", 0.4),
        ("least stop 0.3%", "min_stop_pct", 0.3),
        ("least stop 0.5%", "min_stop_pct", 0.5),
        ("without opening-range breakout", "skip_playbook", "orb"),
        ("without order-block retest", "skip_playbook", "ob_retest"),
        ("without liquidity-sweep reversal", "skip_playbook", "sweep_reversal"),
    ]
    assert got[1].overrides == {"target_r": 1.5} and got[0].overrides == {}
    low = research.variants({"target_r": 1.2, "stop_buffer_atr": 0.4, "min_edge": 3.0})
    assert [v.value for v in low if v.key == "target_r"] == [1.7]  # never under 1R
    assert [v.value for v in low if v.key == "stop_buffer_atr"] == [1.0]  # 2 is past its range
    on = research.variants(
        {"target_r": 2.0, "stop_buffer_atr": 0.1, "min_edge": 0.0, "min_expected_r": 0.1,
         "max_cost_r": 0.5}
    )  # fmt: skip
    assert [v.value for v in on if v.key == "min_expected_r"] == [0.0, 0.2]  # a step each side
    assert [v.value for v in on if v.key == "max_cost_r"] == [0.3, 0.75]
    left_out = research.variants(
        {"target_r": 2.0, "stop_buffer_atr": 0.1, "min_edge": 0.0, "min_stop_pct": 0.3,
         "skip_playbook": "ob_retest"}
    )  # fmt: skip
    assert [v.value for v in left_out if v.key == "min_stop_pct"] == [0.2, 0.4]
    assert [v.value for v in left_out if v.key == "skip_playbook"] == [
        "orb", "sweep_reversal", "none"
    ]  # fmt: skip


def test_what_is_traded_and_the_position_cap_are_tried_inside_their_ranges():
    now = {"target_r": 2.0, "stop_buffer_atr": 0.1, "min_edge": 0.0, "max_position_pct": 10.0,
           "allow_short": "on", "instrument": "cash", "index_instrument": "futures"}  # fmt: skip
    got = {v.name: v for v in research.variants(now)}
    assert {n for n in got if n.startswith("position")} == {
        "position cap 5%", "position cap 15%", "position cap 20%"
    }  # fmt: skip
    assert got["no short selling"].overrides == {"allow_short": False}
    assert got["setups traded as options"].overrides == {"instrument": "options"}
    assert "index setups left out" in got and "index setups as options" in got
    # at 20% the next steps are 25 and 30: the ceiling stops the second
    names = [v.name for v in research.variants({**now, "max_position_pct": 20.0})]
    assert "position cap 25%" in names and "position cap 30%" not in names
    # nothing is tried outside the operator's own ranges, or for a setting switched off
    mine = research_ranges.current() | {
        "target_r": research_ranges.Range(True, 2.2, 3.0),
        "index_instrument": research_ranges.Range(False),
    }
    names = [v.name for v in research.variants(now, mine)]
    assert "target 2.5R" in names and "target 1.5R" not in names
    assert not any(n.startswith("index setups") for n in names)
    assert research.value_words("skip_playbook", "ob_retest") == "order-block retest"
    assert research.value_words("min_stop_pct", 0.3) == "0.3%"
    assert research.value_words("max_cost_r", None) == "off"
    assert research.value_words("allow_short", "off") == "off"
    assert research.value_words("index_instrument", "skip") == "left out"


def test_the_worst_losing_run_is_the_deepest_fall_from_the_best():
    assert research.worst_run([1, 1, -1, -1, -0.5, 3, -1]) == 2.5
    assert research.worst_run([-1, -1]) == 2.0 and research.worst_run([]) == 0.0


def test_where_r_goes_is_in_the_score_and_the_report():
    recs = [
        {**rec(-60), "gross_pnl": -10.0, "costs": 50.0},
        {**rec(140), "gross_pnl": 190.0, "costs": 50.0},
    ]
    s = research.score(recs)
    assert (s["gross_r"], s["cost_r"], s["avg_r"]) == (0.9, 0.5, 0.4)
    assert research.score([rec(50)])["gross_r"] is None  # an older record without them
    study = {
        "days": 4, "first_day": "2026-12-01", "last_day": "2026-12-04", "setups": 9,
        "variants": ["current"], "overall": {"current": s}, "verdict": "No change.",
        "walk_forward": {"picked_out_of_sample": s, "current_out_of_sample": s,
                         "picks": {"current": 3}},
    }  # fmt: skip
    assert (
        "Where R goes with the current settings: +0.90R a trade before costs, 0.50R of costs, "
        "+0.40R after them." in research.report_words(study)
    )


def test_a_setup_is_re_stopped_for_another_buffer():
    ob = Signal(
        "A",
        "ob_retest",
        "buy",
        datetime(2026, 12, 4, 10, 0),
        100.0,
        99.0,
        "x",
        "x",
        {"atr": 2.0, "edge": 99.5},
    )
    assert with_buffer(ob, 0.5).stop == 98.5
    assert with_buffer(ob, 0.0).stop == 99.45  # at least a tick
    sweep = Signal(
        "A", "sweep_reversal", "sell", ob.at, 100.0, 101.05, "x", "x", {"atr": 2.0, "edge": 101.0}
    )
    assert with_buffer(sweep, 0.1).stop == 101.05 and with_buffer(sweep, 0.6).stop == 102.0
    orb = Signal("A", "orb", "buy", ob.at, 100.0, 99.0, "x", "x", {})
    assert with_buffer(orb, 2.0) is orb


def test_scores_and_the_parts_of_the_days():
    s = research.score([rec(50), rec(-100), rec(150, playbook="ob_retest")])
    assert (s["trades"], s["won"], s["net"], s["avg_r"]) == (3, 2, 100.0, round(100 / 300, 3))
    assert s["by_playbook"] == {"orb": 2, "ob_retest": 1}
    assert research.score([])["avg_r"] is None
    days = [DAY + timedelta(days=i) for i in range(10)]
    parts = research.chunks(list(reversed(days)), 4)
    assert [len(p) for p in parts] == [3, 3, 2, 2] and parts[0][0] == DAY
    assert research.chunks(days[:2], 4) == [[days[0]], [days[1]]]


def results_for(days, good: str, good_r: float, current_r: float, n: int = 10):
    """Every variant loses a little each day; `good` wins `good_r` an R and the current settings
    `current_r`, `n` trades a day."""
    names = ["current", "target 2.5R", "minimum edge +5"]
    out = {name: {} for name in names}
    for d in days:
        for name in names:
            r = good_r if name == good else current_r if name == "current" else -0.2
            out[name][d] = [rec(r * 100) for _ in range(n)]
    return out


def test_walk_forward_picks_on_the_past_and_judges_on_the_next_part():
    days = [DAY + timedelta(days=i) for i in range(8)]
    wf = research.walk_forward(results_for(days, "target 2.5R", 0.4, 0.1), days)
    assert [s["picked"] for s in wf["steps"]] == ["target 2.5R"] * 3
    assert (
        wf["picked_out_of_sample"]["avg_r"] == 0.4 and wf["current_out_of_sample"]["avg_r"] == 0.1
    )
    assert wf["picks"] == {"target 2.5R": 3}
    by_name = {
        v.name: v
        for v in research.variants({"target_r": 2.0, "stop_buffer_atr": 0.1, "min_edge": 0.0})
    }
    winner = research.proposal(wf, by_name)
    assert winner is not None and (winner.key, winner.value) == ("target_r", 2.5)


def test_no_proposal_without_enough_trades_an_edge_or_a_winner():
    days = [DAY + timedelta(days=i) for i in range(8)]
    names = {
        v.name: v
        for v in research.variants({"target_r": 2.0, "stop_buffer_atr": 0.1, "min_edge": 0.0})
    }
    thin = research.walk_forward(
        results_for(days, "target 2.5R", 0.4, 0.1, n=1), days, min_trades=1
    )
    assert research.proposal(thin, names) is None  # 6 out-of-sample trades, under 20
    close = research.walk_forward(results_for(days, "target 2.5R", 0.13, 0.1), days)
    assert research.proposal(close, names) is None  # 0.03R better: under 0.05R
    current = research.walk_forward(results_for(days, "current", 0.3, 0.3), days)
    assert current["picks"] == {"current": 3} and research.proposal(current, names) is None


# ---------------------------------------------------------------- a day, and a variant


async def test_a_days_setups_are_found_once_and_played_by_a_variant(
    db_session_factory, lenient, monkeypatch
):
    found = await research.collect(db_session_factory, breakout_day(), DAY, watch_count=2)
    assert found.watched == ["UPCO", "QUIETCO"]
    orb = [s for s in found.setups if s.playbook == "orb"]
    assert len(orb) == 1 and orb[0].symbol == "UPCO"
    async with db_session_factory() as db:  # a study writes no decisions
        from src.models.orchestrator_decision import OrchestratorDecision

        assert (await db.execute(select(OrchestratorDecision))).first() is None

    current = await research.simulate(
        db_session_factory, breakout_day(), found, research.Variant("current"), {}
    )
    assert current and current[0]["symbol"] == "UPCO" and current[0]["net_pnl"] > 0
    wide = await research.simulate(
        db_session_factory,
        breakout_day(),
        found,
        research.Variant("target 4R", "target_r", 4.0),
        {},
    )
    assert wide[0]["net_pnl"] != current[0]["net_pnl"]  # a farther target, another outcome
    # the day's past sessions are read once for all the variants, and give the same trades
    assert set(found.history) == {"UPCO", "QUIETCO"}
    monkeypatch.setattr(Source, "history", lambda *a: pytest.fail("read again"))
    again = await research.simulate(
        db_session_factory, breakout_day(), found, research.Variant("current"), {}
    )
    assert [(r["symbol"], r["net_pnl"]) for r in again] == [
        (r["symbol"], r["net_pnl"]) for r in current
    ]
    async with db_session_factory() as db:  # and no trades
        from src.models.orchestrator_trade import OrchestratorTrade

        assert (await db.execute(select(OrchestratorTrade))).first() is None


# ---------------------------------------------------------------- a whole study


async def test_a_study_runs_writes_its_report_and_proposes(
    db_session_factory, monkeypatch, lenient
):
    days = [DAY - timedelta(days=i) for i in range(8, 0, -1)]
    monkeypatch.setattr(research, "study_days", lambda today, n: [(d, object()) for d in days])

    async def collect(sf, source, day, watch_count):
        return research.DaySetups(day, ["A"], [])

    async def simulate(sf, source, setups, variant, lots, odds_seen=None):
        r = 0.4 if variant.name == "target 2.5R" else 0.1 if variant.name == "current" else -0.2
        return [rec(r * 100) for _ in range(10)]

    monkeypatch.setattr(research, "collect", collect)
    monkeypatch.setattr(research, "simulate", simulate)
    async with db_session_factory() as db:
        old = ResearchStudy(requested_by="t", status="done", days=0, report="")
        db.add(old)
        await db.flush()
        db.add(
            ResearchProposal(
                study_id=old.id,
                key="orchestrator_target_r",
                current=2.0,
                proposed=3.0,
                reason="older",
                status="pending",
            )
        )
        await db.commit()
    study = await research.run_study(db_session_factory, requested_by="tester", today=DAY)
    assert study.status == "done" and study.days == 8 and study.first_day == days[0]
    assert "Proposed: the target from 2 to 2.5" in study.report
    assert "Walk-forward: picked target 2.5R (3×)" in study.report
    assert study.params["variants"][0] == "current"
    assert study.params["progress"] == {"what": "steps", "played": 8, "of": 8}
    async with db_session_factory() as db:
        props = (await db.execute(select(ResearchProposal))).scalars().all()
    assert sorted(p.status for p in props) == ["pending", "superseded"]
    new = next(p for p in props if p.status == "pending")
    assert (new.key, new.current, new.proposed) == ("orchestrator_target_r", 2.0, 2.5)


class KeepsItsDay:
    """A store as the real ones are: it keeps the whole day it read last."""

    prices: str | None = None

    def read(self) -> None:
        self.prices = "every stock's minutes"


async def test_a_study_lets_go_of_each_days_prices(db_session_factory, monkeypatch, lenient):
    """Seen 26 Dec 2026: 60 days kept to the end of a study ran it out of memory."""
    stores = [KeepsItsDay() for _ in range(8)]
    days = [(DAY - timedelta(days=8 - i), s) for i, s in enumerate(stores)]
    monkeypatch.setattr(research, "study_days", lambda today, n: days)
    read = []

    async def collect(sf, source, day, watch_count):
        source.read()
        read.append(day)
        return research.DaySetups(day, ["A"], [])

    async def simulate(sf, source, setups, variant, lots, odds_seen=None):
        assert source.prices  # one read serves every variant of the day
        assert set(odds_seen) <= {setups.day}  # and so do the odds, for this day only
        odds_seen[setups.day] = {}
        setups.history = {"A": []}
        return []

    monkeypatch.setattr(research, "collect", collect)
    monkeypatch.setattr(research, "simulate", simulate)
    study = await research.run_study(db_session_factory, requested_by="tester", today=DAY)
    assert study.status == "done" and read == [d for d, _ in days]
    assert [s.prices for s in stores] == [None] * 8


async def test_a_study_with_too_few_days_fails_and_says_why(
    db_session_factory, monkeypatch, lenient
):
    monkeypatch.setattr(research, "study_days", lambda today, n: [(DAY, object())])
    study = await research.run_study(db_session_factory, requested_by="tester", today=DAY)
    assert study.status == "failed" and "only 1 recorded days" in study.error


def test_the_study_days_are_the_recorded_ones_before_today(monkeypatch, tmp_path):
    from src.orchestrator import replay
    from src.orchestrator.sources import StoreSource

    folder = tmp_path / "sessions"
    folder.mkdir()
    for d in ("2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"):
        (folder / f"{d}.json").write_text("{}")
    store = StoreSource(tmp_path, "test")
    monkeypatch.setattr(replay, "stores", lambda: [store])
    got = research.study_days(date(2026, 12, 4), 2)
    assert [d.isoformat() for d, _ in got] == ["2026-12-02", "2026-12-03"]


async def test_the_research_job_runs_once_a_day_off_hours(db_session_factory, monkeypatch):
    ran = []

    async def fake(sf, **kwargs):
        ran.append(kwargs)

    monkeypatch.setattr(research, "run_study", fake)
    s = get_settings()

    class Clock:
        now_value = datetime(2026, 12, 14, 12, 0)

        @classmethod
        def now(cls, tz=None):
            return cls.now_value.replace(tzinfo=tz)

        @staticmethod
        def combine(*args, **kwargs):
            return datetime.combine(*args, **kwargs)

    monkeypatch.setattr(research, "datetime", Clock)
    monkeypatch.setattr(s, "orchestrator_research", "off")
    await research.run_research_job(db_session_factory)
    monkeypatch.setattr(s, "orchestrator_research", "on")
    await research.run_research_job(db_session_factory)  # a trading day before 19:00
    assert ran == []
    Clock.now_value = datetime(2026, 12, 14, 19, 30)
    await research.run_research_job(db_session_factory)
    assert len(ran) == 1
    Clock.now_value = datetime(2026, 12, 13, 10, 0)  # a Sunday
    await research.run_research_job(db_session_factory)
    assert len(ran) == 2
    async with db_session_factory() as db:
        db.add(
            ResearchStudy(
                requested_by="t",
                status="done",
                days=0,
                report="",
                started_at=datetime(2026, 12, 13, 4, 0).astimezone(),
            )
        )
        await db.commit()
    await research.run_research_job(db_session_factory)  # one already today
    assert len(ran) == 2


def a_study(status: str, error: str | None = None, hour: int = 0) -> ResearchStudy:
    return ResearchStudy(
        requested_by="t", status=status, days=0, report="", error=error,
        started_at=datetime(2026, 12, 13, hour, 7, tzinfo=IST),
    )  # fmt: skip


async def test_what_the_apps_stop_cut_off_is_closed_when_it_starts(db_session_factory):
    async with db_session_factory() as db:
        db.add_all([a_study("running"), a_study("done"), a_study("failed", "only 1 recorded days")])
        for status in ("running", "done"):
            db.add(PlaybookBacktest(requested_by="t", status=status, params={}))
        await db.commit()
    assert await research.close_cut_off(db_session_factory) == 2
    async with db_session_factory() as db:
        studies = (await db.execute(select(ResearchStudy.status, ResearchStudy.error))).all()
        tests = (await db.execute(select(PlaybookBacktest.status, PlaybookBacktest.error))).all()
        said = (await db.scalars(select(OrchestratorDecision.reason))).all()
    assert sorted(studies, key=str) == [
        ("done", None),
        ("failed", "only 1 recorded days"),
        ("failed", "the app stopped while it was running"),
    ]
    assert sorted(tests, key=str) == [
        ("done", None),
        ("failed", "the app stopped while it was running"),
    ]
    assert said == [
        "The research study could not finish: the app stopped while it was running."
    ]  # the agents' page says it too, once
    assert await research.close_cut_off(db_session_factory) == 0


async def test_a_study_cut_off_is_run_once_more_that_day(db_session_factory, monkeypatch):
    monkeypatch.setattr(get_settings(), "orchestrator_research", "on")
    sunday = datetime(2026, 12, 13, 10, 0, tzinfo=IST)

    async def add(row: ResearchStudy) -> bool:
        async with db_session_factory() as db:
            db.add(row)
            await db.commit()
        return await research.due(db_session_factory, sunday)

    assert await add(a_study("failed", research.CUT_OFF, hour=1))
    assert not await add(a_study("failed", research.CUT_OFF, hour=2))  # twice: it may be the cause


@pytest.mark.parametrize("status, error", [("done", None), ("failed", "only 1 recorded days")])
async def test_a_study_that_ended_by_itself_is_the_days_only_one(
    db_session_factory, monkeypatch, status, error
):
    monkeypatch.setattr(get_settings(), "orchestrator_research", "on")
    async with db_session_factory() as db:
        db.add(a_study(status, error))
        await db.commit()
    assert not await research.due(db_session_factory, datetime(2026, 12, 13, 10, 0, tzinfo=IST))


# ---------------------------------------------------------------- the API


async def _token(client, make_user, email: str, role: Role) -> dict[str, str]:
    await make_user(email, PASSWORD, role)
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def test_starting_a_study_over_the_api(client, make_user, db_session_factory, monkeypatch):
    started = []

    async def fake(sf, **kwargs):
        started.append(kwargs)

    monkeypatch.setattr(research, "run_study", fake)
    pm = await _token(client, make_user, "res-pm@example.com", Role.PORTFOLIO_MANAGER)
    auditor = await _token(client, make_user, "res-aud@example.com", Role.READ_ONLY_AUDITOR)
    url = "/api/v1/research/studies"
    assert (await client.post(url, json={}, headers=auditor)).status_code == 403
    assert (await client.post(url, json={"days": 2}, headers=pm)).status_code == 422
    resp = await client.post(url, json={"days": 20, "watch_count": 5}, headers=pm)
    assert resp.status_code == 202 and resp.json()["status"] == "running"
    import asyncio

    await asyncio.sleep(0)
    assert started and started[0]["days"] == 20 and started[0]["watch_count"] == 5
    listed = (await client.get(url, headers=auditor)).json()
    assert len(listed) == 1 and listed[0]["requested_by"] == "res-pm@example.com"
    one = await client.get(f"{url}/{listed[0]['id']}", headers=auditor)
    assert one.status_code == 200 and one.json()["proposals"] == []
    import uuid

    assert (await client.get(f"{url}/{uuid.uuid4()}", headers=auditor)).status_code == 404
    monkeypatch.setattr(research, "busy", lambda: True)
    assert (await client.post(url, json={}, headers=pm)).status_code == 409
    async with db_session_factory() as db:
        actions = (await db.execute(select(AuditLog.action))).scalars().all()
    assert "research.study_started" in actions


async def test_approving_a_proposal_saves_the_setting_and_rejecting_does_not(
    client, make_user, db_session_factory, lenient
):
    async with db_session_factory() as db:
        study = ResearchStudy(requested_by="t", status="done", days=8, report="r")
        db.add(study)
        await db.flush()
        yes = ResearchProposal(
            study_id=study.id,
            key="orchestrator_target_r",
            current=2.0,
            proposed=2.5,
            reason="Proposed: the target from 2 to 2.5.",
        )
        no = ResearchProposal(
            study_id=study.id,
            key="orchestrator_min_edge",
            current=0.0,
            proposed=5.0,
            reason="Proposed: the minimum edge from 0 to 5.",
        )
        bad = ResearchProposal(
            study_id=study.id,
            key="orchestrator_target_r",
            current=2.0,
            proposed=99.0,
            reason="out of bounds",
        )
        db.add_all([yes, no, bad])
        await db.commit()
    pm = await _token(client, make_user, "res-pm2@example.com", Role.PORTFOLIO_MANAGER)
    auditor = await _token(client, make_user, "res-aud2@example.com", Role.READ_ONLY_AUDITOR)
    base = "/api/v1/research/proposals"
    assert (await client.post(f"{base}/{yes.id}/approve", headers=auditor)).status_code == 403
    ok = await client.post(f"{base}/{yes.id}/approve", headers=pm)
    assert ok.status_code == 200 and ok.json()["status"] == "approved"
    assert get_settings().orchestrator_target_r == 2.5
    again = await client.post(f"{base}/{yes.id}/reject", headers=pm)
    assert again.status_code == 409
    rejected = await client.post(f"{base}/{no.id}/reject", headers=pm)
    assert (
        rejected.json()["status"] == "rejected" and get_settings().orchestrator_min_edge == -100.0
    )
    refused = await client.post(f"{base}/{bad.id}/approve", headers=pm)
    assert refused.status_code == 422
    import uuid

    assert (await client.post(f"{base}/{uuid.uuid4()}/approve", headers=pm)).status_code == 404
    async with db_session_factory() as db:
        rows = (await db.execute(select(AuditLog))).scalars().all()
    actions = [r.action for r in rows]
    assert "research.proposal_approved" in actions and "research.proposal_rejected" in actions
    changed = next(r for r in rows if r.action == "operator_setting.changed")
    assert changed.details["from_research_proposal"] == str(yes.id)
    ops.apply_value("orchestrator_target_r", 2.0)
