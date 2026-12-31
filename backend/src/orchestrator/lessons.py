"""The memory agent's part in the day: each paper day's report as one remembered line, kept for the
next reviews and the CEO chat.

The last days' lessons are read from the reports themselves, so they are always there. Every lesson
also goes into the agents' memory (src.memory), where a review or a question can find the earlier
days most like it (`alike`). A report says in its numbers (`in_memory`) that its lesson is there:
one the memory could not take that evening is stored with the next report or when the app starts,
and a lesson a person deleted stays deleted. Words only: nothing reads them to decide a trade.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Collection
from datetime import date
from typing import TYPE_CHECKING, Any

import structlog
from sqlalchemy import cast, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.models.orchestrator_report import OrchestratorReport

if TYPE_CHECKING:
    from src.memory.service import MemoryService

logger = structlog.get_logger(__name__)

RECENT_DAYS = 3
MODE = "paper"
SOURCE = "daily-report"
IN_MEMORY = "in_memory"


def words(day: date, n: dict[str, Any]) -> str:
    """A day's report as one line: what happened, the mistakes, the review."""
    from src.orchestrator.reports import MISTAKES

    parts = [f"{day:%d %b}: {n.get('trades', 0)} trade(s), net ₹{n.get('net', 0):,.0f}"]
    if m := n.get("mistakes"):
        said = [f"{MISTAKES[k][0]} ×{c}" for k, c in m.items() if k in MISTAKES]
        parts.append("mistakes " + ", ".join(said))
    if n.get("weighed"):
        parts.append(f"{n['weighed']} setups weighed")
    if (missed := n.get("refused")) and missed.get("followed"):
        parts.append(f"the refused ones would have made ₹{missed['net']:,.0f} after costs")
    if review := n.get("review"):
        parts.append(f"review: {str(review)[:240]}")
    return "; ".join(parts) + "."


async def _reports_before(
    db: AsyncSession, before: date, mode: str, days: int
) -> list[OrchestratorReport]:
    rows = await db.execute(
        select(OrchestratorReport)
        .where(
            OrchestratorReport.kind == "daily",
            OrchestratorReport.mode == mode,
            OrchestratorReport.period_start < before,
        )
        .order_by(OrchestratorReport.period_start.desc())
        .limit(days)
    )
    return list(reversed(list(rows.scalars())))


async def recent(
    db: AsyncSession, before: date, mode: str = MODE, days: int = RECENT_DAYS
) -> list[str]:
    """The lessons of the last `days` daily reports before `before`, oldest first."""
    return [
        words(r.period_start, r.numbers or {})
        for r in await _reports_before(db, before, mode, days)
    ]


async def recent_days(
    db: AsyncSession, before: date, mode: str = MODE, days: int = RECENT_DAYS
) -> list[str]:
    """Those reports' days, which `alike` leaves out: they are already in front of the reader."""
    return [r.period_start.isoformat() for r in await _reports_before(db, before, mode, days)]


async def alike(about: str, leave_out: Collection[str] = ()) -> list[str]:
    """The earlier days' lessons closest to `about`, without the days in `leave_out`. None when the
    memory has none or is not available: never raises."""
    from src.memory.service import get_agent_memory

    hits = await get_agent_memory().recall(about, leave_out=leave_out)
    return [hit.text for hit in hits]


async def _waiting(db: AsyncSession) -> list[tuple[uuid.UUID, date, dict[str, Any]]]:
    """The daily reports whose lesson the memory does not have yet, oldest first."""
    rows = await db.execute(
        select(OrchestratorReport.id, OrchestratorReport.period_start, OrchestratorReport.numbers)
        .where(
            OrchestratorReport.kind == "daily",
            OrchestratorReport.mode == MODE,
            OrchestratorReport.numbers[IN_MEMORY].is_(None),
        )
        .order_by(OrchestratorReport.period_start)
    )
    return [(row.id, row.period_start, dict(row.numbers or {})) for row in rows]


async def keep(
    session_factory: async_sessionmaker[AsyncSession], memory: MemoryService | None = None
) -> tuple[int, str | None]:
    """Every lesson the memory is missing, stored in it: how many were, and why the rest were not.
    Never raises: the lessons stay with their reports either way."""
    from src.memory.service import get_memory_service

    memory = memory or get_memory_service()
    kept = 0
    try:
        async with session_factory() as db:
            for report_id, day, numbers in await _waiting(db):
                await memory.remember(
                    "organization",
                    f"Trading desk lesson, {words(day, numbers)}",
                    {"source": SOURCE, "day": day.isoformat(), "mode": MODE},
                    key=f"{SOURCE}/{MODE}/{day.isoformat()}",  # a day has one lesson
                )
                marked = OrchestratorReport.numbers.op("||")(cast({IN_MEMORY: True}, JSONB))
                await db.execute(
                    update(OrchestratorReport)
                    .where(OrchestratorReport.id == report_id)
                    .values(numbers=marked)
                    .execution_options(synchronize_session=False)
                )
                await db.commit()
                kept += 1
    except Exception as exc:  # noqa: BLE001 - tried again with the next report
        logger.info("orchestrator.lesson_not_in_memory", kept=kept, reason=str(exc)[:200])
        return kept, str(exc)
    if kept:
        logger.info("orchestrator.lessons_in_memory", kept=kept)
    return kept, None


def catch_up(session_factory: async_sessionmaker[AsyncSession]) -> asyncio.Task[Any]:
    """In the background once the app has started: lessons an earlier evening could not store."""
    return asyncio.create_task(keep(session_factory))
