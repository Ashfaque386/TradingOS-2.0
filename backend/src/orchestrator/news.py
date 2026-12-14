"""NSE's corporate announcements for the day's stocks (Phase 5), in place of day-trader-skill's news
tool: what is new since the last look, flagged when it is about a stock being watched or one with a
paper trade open.

Every 10 minutes from the pre-open to the close, while NSE downloads are on (`fo_universe_fetch`,
the same switch as the other NSE files). Each new announcement about a watched stock is a `news`
decision (`watched`, or `open_trade` when a trade is open in it) and an alert at the `plan` or
`trade` level. An announcement already in the day's decision log is never said twice, a restart
included. A refused download is logged and tried again at the next look. Read-only: nothing here
trades; a person decides what an announcement means.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

import structlog
from sqlalchemy import select

from src.models.orchestrator_decision import OrchestratorDecision
from src.orchestrator import agents

logger = structlog.get_logger(__name__)

NEWS_MINUTES = 10


async def look(orchestrator: Any, now: datetime, fetch: Any = None) -> list[Any]:
    """One look: the new announcements about the watched stocks, as decisions (written)."""
    from src.core.config import get_settings
    from src.data import nse_lists
    from src.orchestrator.loop import Decision
    from src.orchestrator.states import DayState, state_at

    if get_settings().fo_universe_fetch != "on":
        return []
    st = state_at(now, orchestrator.sessions(now.date()))
    if st.state not in (DayState.PRE_OPEN, DayState.OPEN, DayState.WIND_DOWN):
        return []
    watched: Sequence[str] = orchestrator.status.get("watching") or []
    open_now = set(orchestrator.trader.open_symbols())
    interesting = set(watched) | open_now
    if not interesting:
        return []
    try:
        found = await (fetch or nse_lists.fetch_announcements)(now.date())
    except Exception as exc:  # noqa: BLE001 - tried again at the next look
        logger.warning("orchestrator.news_failed", error=str(exc))
        return []
    seen = await _seen_today(orchestrator, now)
    out = []
    for a in found:
        if a.symbol not in interesting or a.key in seen:
            continue
        seen.add(a.key)
        when = f"{a.at:%I:%M %p}".lstrip("0") if a.at else "today"
        text = f" {a.text}" if a.text and a.text != a.subject else ""
        said = f"NSE announcement from {a.symbol} at {when}: {a.subject}.{text}"[:600]
        # the News agent's reading, when a model answers: words beside the announcement only
        words = await agents.write(
            "news-agent", agents.news_task(a.symbol, said, a.symbol in open_now)
        )
        out.append(
            Decision(
                now, st.state, "news", "open_trade" if a.symbol in open_now else "watched",
                said + (f"\nNews agent: {words}" if words else ""),
                agent="news-agent", symbol=a.symbol,
                details={"key": a.key, "link": a.link, "at": a.at.isoformat() if a.at else None,
                         "agent_words": words},
            )
        )  # fmt: skip
    if out:
        await orchestrator._write(out)
    return out


async def _seen_today(orchestrator: Any, now: datetime) -> set[str]:
    async with orchestrator.session_factory() as db:
        rows = (
            await db.execute(
                select(OrchestratorDecision.details).where(
                    OrchestratorDecision.day == now.date(),
                    OrchestratorDecision.step == "news",
                    OrchestratorDecision.mode == orchestrator.mode,
                )
            )
        ).scalars()
        return {str((d or {}).get("key")) for d in rows}
