"""One pipeline, stage C: the agents' words for the orchestrator (never a decision), each agent's
work from the decision log, the portfolio on the orchestrator's trades, and backtests of the
playbooks."""

import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from src.core.roles import Role
from src.gateway.schema import LlmProvider
from src.models.orchestrator_decision import OrchestratorDecision
from src.models.orchestrator_trade import OrchestratorTrade
from src.models.playbook_backtest import PlaybookBacktest
from src.orchestrator import agents, backtest, ideas, reports, research
from tests.test_orchestrator_trading import DAY, PASSWORD

# ---------------------------------------------------------------- the agents' words


class _Result:
    def __init__(self, text: str, provider=LlmProvider.DEEPSEEK, failed=()):
        self.text, self.provider, self.model = text, provider, "a-model"
        self.failed_providers = failed


class _Router:
    def __init__(self, text: str | None = None, error: Exception | None = None):
        self.text, self.error, self.asked = text, error, []

    async def complete(self, *, agent_id: str, prompt: str, timeout: float | None = None):
        self.asked.append((agent_id, prompt))
        self.allowed = timeout
        if self.error:
            raise self.error
        return _Result(self.text or "")


def _router(monkeypatch, router: _Router) -> _Router:
    monkeypatch.setattr("src.agents.llm_router.get_llm_router", lambda: router)
    return router


async def test_an_agent_writes_when_a_model_answers_and_is_silent_otherwise(monkeypatch):
    router = _router(monkeypatch, _Router("  Results   due at 2 PM.  "))
    assert await agents.write("news-agent", "task") == "Results due at 2 PM."
    assert router.asked == [("news-agent", "task")]
    _router(monkeypatch, _Router(error=RuntimeError("no provider")))
    assert await agents.write("news-agent", "task") is None
    _router(monkeypatch, _Router(""))
    assert await agents.write("news-agent", "task") is None
    _router(monkeypatch, _Router("x" * 2_000))
    assert len(await agents.write("news-agent", "task")) == agents.MAX_WORDS_CHARS


async def test_words_say_which_ai_wrote_them_and_whose_place_it_took(monkeypatch):
    """1 Jan 2027: a review by the small backup model looked just like DeepSeek's."""

    class Backup:
        async def complete(self, *, agent_id, prompt, timeout=None):
            return _Result(
                "  Two   stops. ", LlmProvider.OLLAMA, (LlmProvider.DEEPSEEK, LlmProvider.OPENAI)
            )

    monkeypatch.setattr("src.agents.llm_router.get_llm_router", lambda: Backup())
    monkeypatch.setattr(
        "src.agents.llm_router.configured_llm_providers",
        lambda: [LlmProvider.DEEPSEEK, LlmProvider.OLLAMA],  # OpenAI was never set up
    )
    said = await agents.sign("evaluator", "task")
    assert said == agents.Written("Two stops.", "Ollama (a-model)", "DeepSeek")
    assert said.signature() == "written by Ollama (a-model), because DeepSeek did not answer"

    _router(monkeypatch, _Router("Fine."))
    said = await agents.sign("evaluator", "task")
    assert said.signature() == "written by DeepSeek (a-model)"


async def test_a_switched_off_agent_is_never_asked(monkeypatch):
    router = _router(monkeypatch, _Router("words"))
    monkeypatch.setattr(agents, "agent_enabled", lambda agent: agent != "news-agent")
    assert await agents.write("news-agent", "task") is None and router.asked == []


async def test_a_slow_model_is_not_waited_for(monkeypatch):
    import asyncio

    class Slow:
        async def complete(self, *, agent_id, prompt, timeout=None):
            await asyncio.sleep(5)

    monkeypatch.setattr("src.agents.llm_router.get_llm_router", lambda: Slow())
    assert await agents.write("evaluator", "task", timeout=0.05) is None


async def test_a_slow_first_model_leaves_the_next_one_its_turn(monkeypatch):
    """25 s for the whole question and 30 s for DeepSeek alone: its fallback was never reached."""
    router = _router(monkeypatch, _Router("words"))
    await agents.write("evaluator", "task")
    assert router.allowed == agents.ANSWER_SECONDS < agents.TIMEOUT_SECONDS
    assert ideas.ANSWER_SECONDS < ideas.TIMEOUT_SECONDS


def test_the_tasks_carry_the_rules_and_what_was_given():
    assert agents.RULES in agents.news_task("SBIN", "Board meeting", trading=True)
    assert "a trade is open in it" in agents.news_task("SBIN", "Board meeting", trading=True)
    assert "on today's watch list" in agents.news_task("SBIN", "x", trading=False)
    assert "Today's plan" in agents.plan_task("plan") and "report" in agents.review_task("r")


async def test_the_evaluator_reviews_a_report_only_when_asked_and_only_with_something_to_say(
    db_session_factory, monkeypatch
):
    router = _router(monkeypatch, _Router("Two stops in a row on retests."))
    async with db_session_factory() as db:
        quiet = await reports.build(db, "daily", DAY, DAY, review=True)
    assert router.asked == [] and "Review" not in quiet.body
    async with db_session_factory() as db:
        db.add(_trade(DAY, "paper", -100.0))
        await db.commit()
        plain = await reports.build(db, "daily", DAY, DAY)
        assert "Review" not in plain.body and router.asked == []
        reviewed = await reports.build(db, "daily", DAY, DAY, review=True)
    assert reviewed.body.endswith(
        "Review (Evaluator, written by DeepSeek (a-model)): Two stops in a row on retests."
    )
    assert reviewed.numbers["review_by"] == "written by DeepSeek (a-model)"
    assert reviewed.numbers["review"] == "Two stops in a row on retests."
    assert router.asked[0][0] == "evaluator"


async def test_the_market_analyst_reads_the_plan_in_the_alert(monkeypatch):
    from src.notifications.types import AlertLevel
    from src.orchestrator import alerts

    sent = []

    async def notify(level, *, title, body, details=None):
        sent.append((title, body))

    monkeypatch.setattr("src.notifications.dispatch.notify", notify)
    router = _router(monkeypatch, _Router("A quiet open is likely."))
    await alerts._send([(AlertLevel.PLAN, "Today's plan", "Watching 10."),
                        (AlertLevel.TRADE, "Paper entry — UPCO", "Bought.")])  # fmt: skip
    assert sent[0] == ("Today's plan", "Watching 10.\n\nMarket analyst: A quiet open is likely.")
    assert sent[1] == ("Paper entry — UPCO", "Bought.") and len(router.asked) == 1


async def test_the_news_agent_reads_an_announcement(db_session_factory, monkeypatch):
    from src.core.config import get_settings
    from src.data import nse_lists
    from src.orchestrator import news
    from src.orchestrator.loop import Orchestrator, regular_session
    from tests.test_orchestrator_trading import upco_source

    monkeypatch.setattr(get_settings(), "fo_universe_fetch", "on")
    _router(monkeypatch, _Router("Results could move it."))
    orch = Orchestrator(db_session_factory, upco_source([1000.0]), sessions=regular_session)
    orch.status["watching"] = ["UPCO"]
    now = datetime.combine(DAY, datetime.min.time()) + timedelta(hours=10)

    async def fetch(day):
        return [nse_lists.Announcement("k1", "UPCO", None, "Board meeting", "Results on Friday",
                                       "https://nse/x")]  # fmt: skip

    found = await news.look(orch, now, fetch=fetch)
    assert found[0].reason.endswith("\nNews agent: Results could move it.")
    assert found[0].details["agent_words"] == "Results could move it."


async def test_the_desk_context_tells_the_chat_about_the_day(db_session_factory):
    async with db_session_factory() as db:
        db.add(_trade(DAY, "paper", 120.0))
        db.add(_decision("odds", "skipped", "market-analyst"))
        await db.commit()
        text = await agents.desk_context(db, now=datetime.combine(DAY, datetime.min.time()))
    assert text.startswith("Desk on Monday 14 December 2026:")
    assert "Trade (paper): buy 1 UPCO at ₹100.00, orb, closed, net ₹120." in text
    assert "odds/skipped" in text


async def test_a_question_brings_the_earlier_days_like_it_into_the_chat(
    db_session_factory, monkeypatch
):
    asked = []

    async def alike(about, leave_out=()):
        asked.append((about, list(leave_out)))
        return ["23 Dec: 1 trade(s), net ₹-754."]

    monkeypatch.setattr("src.orchestrator.lessons.alike", alike)
    now = datetime.combine(DAY, datetime.min.time())
    async with db_session_factory() as db:
        text = await agents.desk_context(db, now=now, about="Why do stops hit so fast?")
        assert "closest to the question (the memory): 23 Dec: 1 trade(s)" in text
        assert asked == [("Why do stops hit so fast?", [])]
        assert "the memory" not in await agents.desk_context(db, now=now)  # no question, no search


# ---------------------------------------------------------------- each agent's work


def _trade(day: date, mode: str, net: float | None, status: str = "closed") -> OrchestratorTrade:
    return OrchestratorTrade(
        id=uuid.uuid4(), day=day, mode=mode, playbook="orb", symbol="UPCO", side="buy",
        quantity=1, entry_at=datetime.now(UTC), entry_price=100.0, stop=99.0, target=102.0,
        flat_by="15:10", status=status, costs=2.0, net_pnl=net, details={"capital": 100.0},
        instrument="equity", lot_size=1,
    )  # fmt: skip


def _decision(step: str, verdict: str, agent: str | None, mode: str = "paper", minute: int = 0):
    return OrchestratorDecision(
        at=datetime.combine(DAY, datetime.min.time()).astimezone() + timedelta(minutes=minute),
        day=DAY, mode=mode, state="open", step=step, verdict=verdict, symbol="UPCO",
        playbook="orb", reason=f"{step} {verdict}", details={}, agent=agent,
    )  # fmt: skip


async def _token(client, make_user, email: str, role: Role) -> dict[str, str]:
    await make_user(email, PASSWORD, role)
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def test_each_agents_work_from_the_decision_log(client, make_user, db_session_factory):
    async with db_session_factory() as db:
        db.add_all([
            _decision("signal", "seen", "market-analyst", minute=1),
            _decision("exit_plan", "set", "market-analyst", minute=2),
            _decision("odds", "pass", "backtesting-agent", minute=3),
            _decision("odds", "pass", "backtesting-agent", mode="replay", minute=4),
            _decision("state", "open", None, minute=5),
        ])  # fmt: skip
        await db.commit()
    auditor = await _token(client, make_user, "ag@example.com", Role.READ_ONLY_AUDITOR)
    got = (await client.get(f"/api/v1/orchestrator/agents?day={DAY}", headers=auditor)).json()
    assert [a["agent"] for a in got] == ["market-analyst", "backtesting-agent"]
    assert got[0]["decisions"] == 2 and got[0]["steps"] == {"signal": 1, "exit_plan": 1}
    assert got[0]["last"] == "exit_plan set" and got[1]["decisions"] == 1


# ---------------------------------------------------------------- the portfolio


async def test_the_portfolio_reads_the_orchestrators_trades(
    client, make_user, db_session_factory, monkeypatch
):
    from src.api.routes import portfolio as routes

    monkeypatch.setattr(routes, "get_portfolio_broker_adapter", lambda: None)
    today = datetime.now(routes.IST).date()
    async with db_session_factory() as db:
        db.add_all([
            _trade(today, "paper", 150.0), _trade(today, "paper", None, status="open"),
            _trade(today, "live", -30.0), _trade(today, "replay", 9_999.0),
            _trade(today - timedelta(days=1), "paper", 9_999.0),
        ])  # fmt: skip
        await db.commit()
    pm = await _token(client, make_user, "pf@example.com", Role.PORTFOLIO_MANAGER)
    s = (await client.get("/api/v1/portfolio/summary", headers=pm)).json()
    assert (s["paper_realized_pnl_today"], s["paper_costs_today"]) == (150.0, 2.0)
    assert (s["paper_open_position_count"], s["live_realized_pnl_today"]) == (1, -30.0)
    assert s["live_position_count"] == 0 and s["mode"] == "paper"
    risk = (await client.get("/api/v1/portfolio/risk-metrics", headers=pm)).json()
    assert risk["open_position_count"] == 1 and risk["total_exposure"] == 100.0
    entry = risk["exposure_by_position"][0]
    assert (entry["mode"], entry["playbook"], entry["instrument"]) == ("paper", "orb", "equity")
    assert risk["largest_position_concentration_pct"] == 100.0


# ---------------------------------------------------------------- backtests of the playbooks


async def test_a_backtest_plays_the_chosen_playbooks_and_keeps_every_trade(
    db_session_factory, monkeypatch
):
    from src.orchestrator.playbooks import Signal

    days = [DAY - timedelta(days=3), DAY - timedelta(days=2)]
    stores = [SimpleNamespace(prices=None) for _ in days]
    pairs = list(zip(days, stores, strict=True))
    monkeypatch.setattr(backtest, "days_between", lambda a, b: pairs)
    seen_variants = []

    async def collect(sf, source, day, watch_count):
        source.prices = "every stock's minutes"
        sig = lambda pb: Signal("UPCO", pb, "buy", datetime.combine(day, datetime.min.time()),  # noqa: E731
                                100.0, 99.0, "x", "x")  # fmt: skip
        return research.DaySetups(day, ["UPCO"], [sig("orb"), sig("ob_retest")])

    async def simulate(sf, source, setups, variant, lots, replays=research.STUDY_REPLAYS):
        seen_variants.append(variant.overrides)
        assert {s.playbook for s in setups.setups} == {"orb"}
        return [{"day": setups.day, "symbol": "UPCO", "playbook": "orb", "side": "buy",
                 "instrument": "equity", "status": "closed", "max_loss": 100.0,
                 "net_pnl": 50.0, "exit_reason": "target"}]  # fmt: skip

    async def lots(sf):
        return {}

    monkeypatch.setattr(research, "collect", collect)
    monkeypatch.setattr(research, "simulate", simulate)
    monkeypatch.setattr(research, "_lots", lots)
    async with db_session_factory() as db:
        row = PlaybookBacktest(requested_by="t", status="running", params={
            "first_day": days[0].isoformat(), "last_day": days[-1].isoformat(),
            "playbooks": ["orb"], "settings": {"target_r": 1.5, "nonsense": 1},
        })  # fmt: skip
        db.add(row)
        await db.commit()
    done = await backtest.run_backtest(db_session_factory, row.id)
    assert done.status == "done" and done.days == 2 and done.first_day == days[0]
    assert seen_variants == [{"target_r": 1.5}, {"target_r": 1.5}]
    assert [s.prices for s in stores] == [None, None]  # each day's prices go once it is played
    res = done.results
    assert res["score"]["trades"] == 2 and res["score"]["net"] == 100.0
    assert res["by_playbook"]["orb"]["avg_r"] == 0.5 and not res["modelled"]
    assert [c["total"] for c in res["curve"]] == [50.0, 100.0]
    assert res["trades"][0] == {"day": days[0].isoformat(), "symbol": "UPCO", "playbook": "orb",
                                "side": "buy", "instrument": "equity", "net": 50.0, "r": 0.5,
                                "exit": "target"}  # fmt: skip


async def test_a_backtest_with_no_recorded_day_fails_and_says_why(db_session_factory, monkeypatch):
    monkeypatch.setattr(backtest, "days_between", lambda a, b: [])
    async with db_session_factory() as db:
        params = {"first_day": "2026-01-01", "last_day": "2026-01-31"}
        row = PlaybookBacktest(requested_by="t", status="running", params=params)
        db.add(row)
        await db.commit()
    failed = await backtest.run_backtest(db_session_factory, row.id)
    assert failed.status == "failed" and "no recorded day between" in failed.error


async def test_starting_a_backtest_over_the_api(client, make_user, monkeypatch):
    started = []

    async def fake(sf, backtest_id, watch_count=10):
        started.append((backtest_id, watch_count))

    monkeypatch.setattr(backtest, "run_backtest", fake)
    pm = await _token(client, make_user, "bt-pm@example.com", Role.PORTFOLIO_MANAGER)
    auditor = await _token(client, make_user, "bt-aud@example.com", Role.READ_ONLY_AUDITOR)
    url = "/api/v1/research/backtests"
    body = {"first_day": "2026-11-01", "last_day": "2026-12-01", "playbooks": ["orb"]}
    assert (await client.post(url, json=body, headers=auditor)).status_code == 403
    backwards = {**body, "first_day": "2026-12-05"}
    assert (await client.post(url, json=backwards, headers=pm)).status_code == 422
    unknown = await client.post(url, json={**body, "settings": {"leverage": 5}}, headers=pm)
    assert unknown.status_code == 422 and "leverage" in unknown.json()["detail"]
    ok = await client.post(url, json={**body, "settings": {"target_r": 1.5}}, headers=pm)
    assert ok.status_code == 202 and ok.json()["status"] == "running"
    assert ok.json()["params"]["playbooks"] == ["orb"]
    import asyncio

    await asyncio.sleep(0)
    assert started and started[0][1] == 10
    listed = (await client.get(url, headers=auditor)).json()
    assert listed[0]["id"] == ok.json()["id"]
    one = await client.get(f"{url}/{ok.json()['id']}", headers=auditor)
    assert one.status_code == 200
    assert (await client.get(f"{url}/{uuid.uuid4()}", headers=auditor)).status_code == 404
    monkeypatch.setattr(research, "busy", lambda: True)
    assert (await client.post(url, json=body, headers=pm)).status_code == 409


def test_the_days_between_are_the_recorded_ones_in_range(monkeypatch):
    from src.orchestrator import replay

    recorded = [{"day": d} for d in ("2026-12-01", "2026-12-02", "2026-12-03", "2026-12-08")]
    monkeypatch.setattr(replay, "recorded_days", lambda: recorded)
    monkeypatch.setattr(replay, "store_for", lambda d: None if d == date(2026, 12, 2) else "s")
    got = backtest.days_between(date(2026, 12, 1), date(2026, 12, 3))
    assert [d.isoformat() for d, _ in got] == ["2026-12-01", "2026-12-03"]


@pytest.mark.parametrize("n", [0, 3])
def test_the_curve_runs_trade_by_trade(n):
    recs = [{"day": DAY, "symbol": f"S{k}", "net_pnl": 10.0} for k in range(n)]
    assert [c["total"] for c in backtest.curve(recs)] == [10.0 * (k + 1) for k in range(n)]
