"""Replays a recorded session through the orchestrator's own loop, minute by minute.

The clock runs from 08:29 to 18:00 IST of the recorded day; at each minute the loop sees only the
bars complete by then, so its decisions are the ones the live loop would have written that day.
They are kept in the decision log with `mode='replay'` and the run's id, and never count as a
real day. Used for off-hours demonstrations and tests.

The recorded sessions are the Screener's (`<data lake>/screener/sessions`) and the 60-session
download made for the Screener validation (`<data lake>/screener-validation/sessions`).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import get_settings
from src.orchestrator.loop import Orchestrator, recorded_day_sessions
from src.orchestrator.sources import StoreSource

REPLAY_FROM = time(8, 29)
REPLAY_UNTIL = time(18, 0)


def stores() -> list[StoreSource]:
    lake = Path(get_settings().data_lake_path)
    kept, download = lake / "screener", lake / "screener-validation"
    # each reads its past sessions from both, as the live day does (sources.LiveScreenerSource)
    return [
        StoreSource(kept, "the Screener's kept sessions", also=[download]),
        StoreSource(download, "the Screener validation download", also=[kept]),
    ]


def recorded_days() -> list[dict[str, Any]]:
    """Every recorded day, newest first, with where it is kept (the Screener's own first)."""
    seen: dict[date, str] = {}
    for store in stores():
        for day in store.days():
            seen.setdefault(day, store.name)
    return [{"day": d.isoformat(), "source": seen[d]} for d in sorted(seen, reverse=True)]


def store_for(day: date) -> StoreSource | None:
    for store in stores():
        if day in store.days():
            return store
    return None


async def replay_day(
    session_factory: async_sessionmaker[AsyncSession],
    source: StoreSource,
    day: date,
    *,
    watch_count: int,
    playbooks: bool = True,
    overrides: dict[str, Any] | None = None,
    step: timedelta = timedelta(minutes=1),
) -> dict[str, Any]:
    run_id = uuid.uuid4()
    orch = Orchestrator(
        session_factory,
        source,
        mode="replay",
        run_id=run_id,
        sessions=recorded_day_sessions(day),
        watch_count=lambda: watch_count,
        playbooks=lambda: playbooks,
        overrides=overrides,
    )
    now = datetime.combine(day, REPLAY_FROM)
    end = datetime.combine(day, REPLAY_UNTIL)
    written = 0
    while now <= end:
        written += len(await orch.tick(now, enabled=True))
        now += step
    return {
        "run_id": str(run_id),
        "day": day.isoformat(),
        "source": source.name,
        "decisions": written,
        "watching": orch.status.get("watching", []),
        "triggered": orch.status.get("triggered", {}),
        "trading": orch.trader.status(),
        "overrides": dict(overrides or {}),
    }
