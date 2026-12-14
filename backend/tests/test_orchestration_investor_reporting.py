"""The investor report (one pipeline, stage C): from the orchestrator's own closed trades, paper and
live apart, each after its costs, by playbook; the reporting agent's narrative when a model answers;
and a quiet period said as such."""

import uuid
from datetime import UTC, date, datetime

from src.models.orchestrator_trade import OrchestratorTrade
from src.orchestration import investor_reporting
from src.orchestration.investor_reporting import generate_investor_report

WEEK = (date(2026, 12, 7), date(2026, 12, 11))


def _trade(day: date, mode: str, playbook: str, net: float, status: str = "closed"):
    return OrchestratorTrade(
        id=uuid.uuid4(), day=day, mode=mode, playbook=playbook, symbol="S", side="buy",
        quantity=1, entry_at=datetime.now(UTC), entry_price=100.0, stop=99.0, target=102.0,
        flat_by="15:10", status=status, costs=5.0, net_pnl=net, details={},
        instrument="equity", lot_size=1,
    )  # fmt: skip


async def test_the_report_reads_the_orchestrators_trades_by_mode_and_playbook(
    db_session_factory, monkeypatch
):
    async def silent(*args, **kwargs):
        return None

    monkeypatch.setattr("src.orchestrator.agents.write", silent)
    async with db_session_factory() as db:
        db.add_all([
            _trade(date(2026, 12, 8), "paper", "orb", 300.0),
            _trade(date(2026, 12, 9), "paper", "ob_retest", -100.0),
            _trade(date(2026, 12, 10), "paper", "orb", 50.0, status="open"),
            _trade(date(2026, 12, 9), "live", "orb", 40.0),
            _trade(date(2026, 12, 9), "replay", "orb", 9_999.0),
            _trade(date(2026, 12, 14), "paper", "orb", 9_999.0),
        ])  # fmt: skip
        await db.commit()
        report = await generate_investor_report(db, period_start=WEEK[0], period_end=WEEK[1])
    text = report.content_markdown
    assert "## Paper trading" in text and "Net P&L after costs: 200.00 (costs 10.00)" in text
    assert "Trades closed: 2 (1 won, 1 lost), win rate 50%" in text
    assert "- Opening-range breakout: 1 trade(s), net 300.00" in text
    assert "## Live trading" in text and "Net P&L after costs: 40.00 (costs 5.00)" in text
    assert "9,999" not in text and "Narrative" not in text


async def test_a_quiet_period_says_so_and_asks_no_agent(db_session_factory, monkeypatch):
    asked = []

    async def ask(*args, **kwargs):
        asked.append(args)
        return "words"

    monkeypatch.setattr("src.orchestrator.agents.write", ask)
    async with db_session_factory() as db:
        report = await generate_investor_report(db, period_start=WEEK[0], period_end=WEEK[1])
    assert "No paper trade closed this period." in report.content_markdown
    assert "No live trade closed this period." in report.content_markdown
    assert asked == []


async def test_the_narrative_is_the_reporting_agents_when_a_model_answers(
    db_session_factory, monkeypatch
):
    async def ask(agent, task, **kwargs):
        assert agent == "investor-reporting-agent" and "Net P&L after costs" in task
        return "A steady week."

    monkeypatch.setattr("src.orchestrator.agents.write", ask)
    async with db_session_factory() as db:
        db.add(_trade(date(2026, 12, 8), "paper", "orb", 300.0))
        await db.commit()
        report = await generate_investor_report(db, period_start=WEEK[0], period_end=WEEK[1])
    assert "## Narrative (Investor Reporting Agent)\n\nA steady week." in report.content_markdown
    assert investor_reporting.INVESTOR_REPORTING_ACTOR == report.generated_by
