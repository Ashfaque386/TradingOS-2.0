"""The AI agents' work for the orchestrator (one pipeline, stage C): words, never decisions.

The roster's agents (src.gateway.roster) are the orchestrator's roles; every decision in the log
names the one whose step it was. Five of them also write, through the LLM router
(src.agents.llm_router), when a model is configured and the agent is switched on in the Agent
Gateway:

- the **News agent** reads an NSE announcement about a watched or traded stock and says in a
  sentence what it may mean for the day (src.orchestrator.news);
- the **Market analyst** reads the day's plan when the stocks are chosen (src.orchestrator.alerts,
  sent with the plan alert, in the background);
- the **Evaluator** writes the review under the daily and weekly reports (src.orchestrator.reports);
- the **Optimization agent** picks a few of the changes a study tests (src.orchestrator.ideas): what
  it picks is tested by code, on days it was not shown, before anything is proposed;
- the **CEO chat** answers questions about the day with the desk in front of it
  (`desk_context`, src.orchestration.chat).

Rule 2 holds: what they write is shown and kept, and nothing reads it to decide a trade. A model
that does not answer in time, or an agent switched off, leaves the words out; the step they would
have added to never waits on them.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

if TYPE_CHECKING:
    from src.agents.llm_router import LlmCompletionResult

logger = structlog.get_logger(__name__)

# Each AI model gets ANSWER_SECONDS, and the whole question TIMEOUT_SECONDS, so that a slow first
# model leaves the next one its turn. deepseek-v4-pro took 3 to 21 s over these (27 Dec 2026).
ANSWER_SECONDS = 45.0
TIMEOUT_SECONDS = 75.0
MAX_WORDS_CHARS = 700
PROVIDER_NAMES = {
    "anthropic": "Claude", "openai": "OpenAI", "gemini": "Gemini", "deepseek": "DeepSeek",
    "ollama": "Ollama", "custom": "your own server",
}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Written:
    """An agent's words, and which AI wrote them: "DeepSeek (deepseek-v4-pro)". `instead_of` names
    the ones asked first that did not answer, so a backup's words are never taken for theirs."""

    text: str
    by: str
    instead_of: str | None = None

    def signature(self) -> str:
        if self.instead_of is None:
            return f"written by {self.by}"
        return f"written by {self.by}, because {self.instead_of} did not answer"


def agent_enabled(agent_id: str) -> bool:
    from src.gateway.state import get_state

    effective = get_state().get_effective_agent(agent_id)
    return effective is None or effective.enabled


def ai_name(provider: str, model: str | None = None) -> str:
    """An AI in words: "DeepSeek (deepseek-v4-pro)"."""
    name = PROVIDER_NAMES.get(provider, provider)
    return f"{name} ({model})" if model else name


def _asked_first(result: LlmCompletionResult) -> str | None:
    """The providers that are set up, come before the one that answered, and did not. One that was
    never set up is not named: it was never expected to answer."""
    if not result.failed_providers:
        return None
    from src.agents.llm_router import configured_llm_providers

    set_up = set(configured_llm_providers())
    missed = [ai_name(p.value) for p in result.failed_providers if p in set_up]
    return " and ".join(missed) or None


async def answer(
    agent_id: str, task: str, *, timeout: float = TIMEOUT_SECONDS, each: float = ANSWER_SECONDS
) -> Written | None:
    """The agent's answer as it came and who wrote it, or None (switched off, no model, too slow,
    or empty)."""
    if not agent_enabled(agent_id):
        return None
    from src.agents.llm_router import get_llm_router

    try:
        result = await asyncio.wait_for(
            get_llm_router().complete(agent_id=agent_id, prompt=task, timeout=each),
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001 - no words is an answer: nothing waits on them
        logger.info("orchestrator.agent_silent", agent=agent_id, reason=type(exc).__name__)
        return None
    text = (result.text or "").strip()
    if not text:
        return None
    return Written(text, ai_name(result.provider.value, result.model), _asked_first(result))


async def ask(
    agent_id: str, task: str, *, timeout: float = TIMEOUT_SECONDS, each: float = ANSWER_SECONDS
) -> str | None:
    """The agent's answer as it came, or None."""
    said = await answer(agent_id, task, timeout=timeout, each=each)
    return said.text if said else None


async def sign(agent_id: str, task: str, *, timeout: float = TIMEOUT_SECONDS) -> Written | None:
    """The agent's words on `task`, on one line and short, with who wrote them, or None."""
    said = await answer(agent_id, task, timeout=timeout)
    if said is None:
        return None
    return Written(" ".join(said.text.split())[:MAX_WORDS_CHARS], said.by, said.instead_of)


async def write(agent_id: str, task: str, *, timeout: float = TIMEOUT_SECONDS) -> str | None:
    """The same words, unsigned."""
    said = await sign(agent_id, task, timeout=timeout)
    return said.text if said else None


RULES = (
    "You work on an Indian intraday trading desk (NSE). Answer in at most two short sentences, "
    "plainly, without advice to buy or sell and without inventing numbers: use only what is given."
)


def news_task(symbol: str, announcement: str, trading: bool) -> str:
    state = "a trade is open in it" if trading else "it is on today's watch list"
    return (
        f"{RULES}\nAn NSE announcement about {symbol} ({state}):\n{announcement}\n"
        "What could it mean for the stock's price today?"
    )


def plan_task(plan: str) -> str:
    return (
        f"{RULES}\nToday's plan from the orchestrator:\n{plan}\nWhat should a trader keep in mind?"
    )


def review_task(
    report: str,
    mistakes: dict[str, int] | None = None,
    lessons: list[str] | None = None,
    alike: list[str] | None = None,
) -> str:
    tagged = ""
    if lessons:
        tagged += (
            "\nThe last days' lessons, kept by the memory agent: "
            + " ".join(lessons)
            + "\nSay whether today repeats one of them."
        )
    if alike:
        tagged += "\nEarlier days the memory agent found most like today: " + " ".join(alike)
    if mistakes:
        counts = ", ".join(f"{k} {n}" for k, n in mistakes.items())
        tagged += (
            f"\nThe trades' mistakes, tagged by rule (not by you): {counts}. Say which pattern "
            "cost the most, and that the off-day research tests a guard against it; propose no "
            "setting yourself."
        )
    return (
        f"{RULES}\nThe playbooks' report:\n{report}{tagged}\n"
        "Review it: what stands out, and what would be worth checking in the research?"
    )


async def desk_context(
    db: AsyncSession, *, now: datetime | None = None, about: str | None = None
) -> str:
    """What the CEO chat knows of the desk: today's mode, trades, latest decisions, the latest
    report and research study, in a few lines; and the earlier days closest to the question
    (`about`), from the memory."""
    from src.core.config import get_settings
    from src.models.orchestrator_decision import OrchestratorDecision
    from src.models.orchestrator_report import OrchestratorReport
    from src.models.orchestrator_trade import OrchestratorTrade
    from src.models.research import ResearchStudy
    from src.orchestrator.sources import IST

    now = now or datetime.now(IST)
    day = now.date()
    s = get_settings()
    lines = [
        f"Desk on {day:%A %d %B %Y}: the orchestrator is {s.orchestrator}, trading on "
        f"{s.orchestrator_mode}, playbooks {s.orchestrator_playbooks}."
    ]
    trades = (
        (
            await db.execute(
                select(OrchestratorTrade).where(
                    OrchestratorTrade.day == day, OrchestratorTrade.mode != "replay"
                )
            )
        )
        .scalars()
        .all()
    )
    for t in trades[:12]:
        result = f"net ₹{t.net_pnl:,.0f}" if t.net_pnl is not None else "open"
        lines.append(
            f"Trade ({t.mode}): {t.side} {t.quantity} {t.symbol} at ₹{t.entry_price:,.2f}, "
            f"{t.playbook}, {t.status}, {result}."
        )
    decisions = (
        (
            await db.execute(
                select(OrchestratorDecision)
                .where(OrchestratorDecision.day == day, OrchestratorDecision.mode != "replay")
                .order_by(OrchestratorDecision.at.desc())
                .limit(8)
            )
        )
        .scalars()
        .all()
    )
    for d in reversed(decisions):
        lines.append(
            f"Decision {d.at.astimezone(IST):%H:%M} {d.step}/{d.verdict}: {d.reason[:200]}"
        )
    report = (
        await db.execute(
            select(OrchestratorReport).order_by(OrchestratorReport.period_start.desc()).limit(1)
        )
    ).scalar_one_or_none()
    if report is not None:
        lines.append(f"Latest report, {report.title}: {report.body[:400]}")
    from src.orchestrator.lessons import alike, recent, recent_days

    if lessons := await recent(db, day + timedelta(days=1)):
        lines.append("Lessons from recent days (the memory agent's): " + " ".join(lessons))
    if about and (found := await alike(about, await recent_days(db, day + timedelta(days=1)))):
        lines.append("Earlier days closest to the question (the memory): " + " ".join(found))
    study = (
        await db.execute(
            select(ResearchStudy)
            .where(ResearchStudy.status == "done")
            .order_by(ResearchStudy.finished_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if study is not None:
        lines.append(f"Latest research study: {study.report[:400]}")
    return "\n".join(lines)
