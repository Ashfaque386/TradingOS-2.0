"""Investor Reporting Agent: a markdown performance report on a configurable cadence (weekly by
default), from the orchestrator's own closed trades (one pipeline, stage C): paper and live apart,
each after its costs, by playbook, with the Investor Reporting Agent's narrative when a model
answers (src.orchestrator.agents). Never a fabricated number: a period with no trade says so.
"""

from datetime import date

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.investor_report import InvestorReport
from src.models.orchestrator_trade import OrchestratorTrade

logger = structlog.get_logger(__name__)

INVESTOR_REPORTING_ACTOR = "system:investor-reporting-agent"


async def generate_investor_report(
    db: AsyncSession,
    *,
    period_start: date,
    period_end: date,
    cadence: str = "weekly",
    generated_by: str = INVESTOR_REPORTING_ACTOR,
) -> InvestorReport:
    """`generated_by` is who asked: the scheduler's actor by default, or the person who generated it
    by hand, so the history says which reports a human wrote. The figures are the orchestrator's
    own trades (one pipeline): paper and live apart, each after its costs, by playbook."""
    from src.orchestrator import agents
    from src.orchestrator.playbooks import LABELS

    trades = (
        (
            await db.execute(
                select(OrchestratorTrade).where(
                    OrchestratorTrade.day >= period_start,
                    OrchestratorTrade.day <= period_end,
                    OrchestratorTrade.mode.in_(("paper", "live")),
                    OrchestratorTrade.status == "closed",
                )
            )
        )
        .scalars()
        .all()
    )
    lines = [
        f"# Investor Report: {period_start.isoformat()} to {period_end.isoformat()} ({cadence})",
        "",
    ]
    total_net = 0.0
    for mode in ("paper", "live"):
        mine = [t for t in trades if t.mode == mode]
        net = sum(t.net_pnl or 0.0 for t in mine)
        costs = sum(t.costs for t in mine)
        won = sum(1 for t in mine if (t.net_pnl or 0.0) > 0)
        total_net += net if mode == "paper" else 0.0
        lines += [f"## {mode.capitalize()} trading", ""]
        if not mine:
            lines += [f"- No {mode} trade closed this period.", ""]
            continue
        lines += [
            f"- Net P&L after costs: {net:,.2f} (costs {costs:,.2f})",
            f"- Trades closed: {len(mine)} ({won} won, {len(mine) - won} lost), win rate "
            f"{won / len(mine):.0%}",
        ]
        by: dict[str, list[OrchestratorTrade]] = {}
        for trade in mine:
            by.setdefault(trade.playbook, []).append(trade)
        for playbook, rows in sorted(by.items()):
            lines.append(
                f"- {LABELS.get(playbook, playbook).capitalize()}: {len(rows)} trade(s), net "
                f"{sum(r.net_pnl or 0.0 for r in rows):,.2f}"
            )
        lines.append("")
    if trades:
        said = await agents.write(
            "investor-reporting-agent",
            f"{agents.RULES}\nWrite a short narrative for an investor from these figures:\n"
            + "\n".join(lines),
        )
        if said:
            lines += ["## Narrative (Investor Reporting Agent)", "", said, ""]
    lines.append(
        "Paper trades are a simulation on real prices; live trades are at the broker's fills."
    )
    content = "\n".join(lines) + "\n"

    report = InvestorReport(
        period_start=period_start,
        period_end=period_end,
        cadence=cadence,
        content_markdown=content,
        generated_by=generated_by,
    )
    db.add(report)
    await db.commit()
    await db.refresh(report)

    logger.info(
        "investor_reporting.report_generated",
        period_start=period_start.isoformat(),
        period_end=period_end.isoformat(),
        realized_pnl=round(total_net, 2),
    )
    return report
