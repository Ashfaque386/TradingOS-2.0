"""The roster agents' work outside the trading loop, written to the decision log.

The jobs below already ran every day for the desk, but the agents' page credited none of them, so
a page of 30 agents showed seven at work. Each job now says, in one sentence under its agent's name,
what it did: the morning history repair (data-ingestion-agent), a broker sign-in reminder and the
daily summary (notification-agent), a research study (optimization-agent), the day's mistakes
(post-trade-review-agent), the Evaluator's review, the audit chain check (audit-agent), the weekly
investor report (investor-reporting-agent) and the day's lessons kept (memory-agent).

These rows have no symbol and no playbook, so the daily report never counts them as setups. Words
only: nothing here decides or changes anything. Writing one never raises; a failed write is logged
and the job goes on.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = structlog.get_logger(__name__)


def state_word(now: datetime) -> str:
    """The desk's state at `now` (IST): off on a day without a session."""
    from src.data.nse_calendar import is_nse_trading_day
    from src.orchestrator.loop import regular_session
    from src.orchestrator.states import DayState, state_at

    naive = now.replace(tzinfo=None)
    if not is_nse_trading_day(naive.date()):
        return DayState.OFF.value
    return state_at(naive, regular_session(naive.date())).state.value


async def record(
    session_factory: async_sessionmaker[AsyncSession] | None,
    agent: str,
    step: str,
    verdict: str,
    reason: str,
    *,
    details: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> None:
    """One line of an agent's work, in the desk's mode. Nothing without a session factory."""
    if session_factory is None:
        return
    from src.core.config import get_settings
    from src.engine.paper_trading.market_hours import IST
    from src.models.orchestrator_decision import OrchestratorDecision

    try:
        at = (now or datetime.now(IST)).astimezone(IST)
        async with session_factory() as db:
            db.add(
                OrchestratorDecision(
                    at=at,
                    day=at.date(),
                    mode=get_settings().orchestrator_mode,
                    run_id=None,
                    state=state_word(at),
                    step=step,
                    verdict=verdict,
                    agent=agent,
                    reason=reason[:2000],
                    details=details or {},
                )
            )
            await db.commit()
    except Exception:  # noqa: BLE001 - the job's own work stands; only its line is lost
        logger.exception("agent_work.not_recorded", agent=agent, step=step)
