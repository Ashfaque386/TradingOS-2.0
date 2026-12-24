"""The roster agents' work outside the trading loop (src.orchestrator.agent_work): each job's line
under its agent, the morning plan's macro and results notes, and that none of it is a setup."""

from datetime import date, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import select

from src.engine.paper_trading.market_hours import IST
from src.models.company_fundamentals import CompanyFundamentals
from src.models.macro import MacroEvent
from src.models.orchestrator_decision import OrchestratorDecision
from src.orchestration import audit_scheduler
from src.orchestrator import agent_work, research
from src.orchestrator.loop import Orchestrator, regular_session
from src.orchestrator.states import state_at

DAY = date(2026, 12, 14)  # a Monday, a trading day


async def lines(db_session_factory, agent: str) -> list[OrchestratorDecision]:
    async with db_session_factory() as db:
        return list(
            (
                await db.execute(
                    select(OrchestratorDecision)
                    .where(OrchestratorDecision.agent == agent)
                    .order_by(OrchestratorDecision.at)
                )
            ).scalars()
        )


async def test_a_line_is_written_in_the_desks_mode_and_state(db_session_factory):
    at = datetime(2026, 12, 14, 8, 0, tzinfo=IST)
    await agent_work.record(
        db_session_factory, "data-ingestion-agent", "data", "repaired", "History checked.", now=at
    )
    (row,) = await lines(db_session_factory, "data-ingestion-agent")
    assert (row.day, row.mode, row.state, row.step) == (DAY, "paper", "off", "data")
    assert row.symbol is None and row.playbook is None  # the daily report never counts it
    assert agent_work.state_word(datetime(2026, 12, 14, 10, 0, tzinfo=IST)) == "open"
    assert agent_work.state_word(datetime(2026, 12, 13, 10, 0, tzinfo=IST)) == "off"  # Sunday


async def test_no_session_factory_writes_nothing_and_a_broken_one_never_raises():
    await agent_work.record(None, "audit-agent", "audit", "intact", "Checked.")

    def broken():
        raise RuntimeError("no database")

    await agent_work.record(broken, "audit-agent", "audit", "intact", "Checked.")  # type: ignore[arg-type]


async def test_the_plan_notes_a_macro_event_and_fresh_results(db_session_factory):
    async with db_session_factory() as db:
        db.add(
            MacroEvent(day=DAY, kind="rbi_policy", title="RBI policy decision", source="settings")
        )
        for symbol, filed in (("UPCO", datetime(2026, 12, 11, 17, 0, tzinfo=IST)),
                              ("OLDCO", datetime(2026, 12, 1, 17, 0, tzinfo=IST))):  # fmt: skip
            db.add(
                CompanyFundamentals(
                    symbol=symbol, period_start=date(2026, 7, 1), period_end=date(2026, 9, 30),
                    consolidated=True, revenue_basis="total_income", filed_at=filed, source="nse",
                    filing_url="https://example.invalid/filing",
                )
            )  # fmt: skip
        await db.commit()
    now = datetime(2026, 12, 14, 9, 30)
    me = SimpleNamespace(session_factory=db_session_factory)
    macro, results = await Orchestrator._context(
        me,  # type: ignore[arg-type]
        now, state_at(now, regular_session(DAY)), ["UPCO", "OLDCO", "NIFTY"],
    )  # fmt: skip
    assert (macro.agent, macro.step, macro.verdict) == ("macro-agent", "macro", "event")
    assert "RBI policy decision" in macro.reason and "trade as usual" in macro.reason
    assert (results.agent, results.verdict) == ("fundamentals-agent", "filed")
    assert results.details["symbols"] == ["UPCO"]  # filed after Friday's close; OLDCO earlier

    quiet, none = await Orchestrator._context(
        me,  # type: ignore[arg-type]
        now + timedelta(days=1), state_at(now + timedelta(days=1), regular_session(DAY)), ["X"],
    )  # fmt: skip
    assert (quiet.verdict, none.verdict) == ("quiet", "none")


async def test_the_audit_agent_says_once_a_day_that_the_chain_held_and_every_time_it_did_not(
    db_session_factory, monkeypatch
):
    monkeypatch.setattr(audit_scheduler, "_checked_on", [None])
    for _ in range(3):
        await audit_scheduler._credit_check(db_session_factory, False)
    await audit_scheduler._credit_check(db_session_factory, True)
    said = await lines(db_session_factory, "audit-agent")
    assert [d.verdict for d in said] == ["intact", "diverged"]


async def test_a_research_study_is_credited_to_the_optimization_agent(db_session_factory):
    study = await research.run_study(db_session_factory, requested_by="tester", today=DAY)
    assert study.status == "failed"  # no recorded days in the tests
    said = await lines(db_session_factory, "optimization-agent")
    assert [d.verdict for d in said] == ["started", "failed"]
    assert "could not finish" in said[-1].reason
