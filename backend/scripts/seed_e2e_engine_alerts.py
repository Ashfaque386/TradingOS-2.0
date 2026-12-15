"""E2E test-fixture seeding for the engine alerts panel (e2e/engine-alerts.spec.ts).

The alerts are raised by the watcher (what the brokers say about the stored credentials), by events
inside the engine, and by Prometheus through Alertmanager. None of that can be made to happen on
cue in a browser test, so this writes the episodes those paths would have left, the way
`src.orchestration.engine_alerts` records them:

- an open critical alert that came through Alertmanager, already announced;
- an open warning that came through Alertmanager, already announced;
- a critical alert from the watcher (a broker refusing the stored credentials) that cleared before
  it was ever announced (the real watcher, which runs in the backend under test, leaves a resolved
  episode alone);
- a stop event, which opens and resolves in the same instant.

Each run uses its own symbol and keys, so the spec can run repeatedly against one database.

Usage:
    python scripts/seed_e2e_engine_alerts.py
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from src.core.db import get_session_factory
from src.models.engine_alert_event import EngineAlertEvent


async def seed() -> None:
    session_factory = get_session_factory()
    suffix = uuid.uuid4().hex[:6].upper()
    symbol = f"E2EAL{suffix}"
    now = datetime.now(UTC)
    async with session_factory() as db:
        db.add_all(
            [
                EngineAlertEvent(
                    key=f"alertmanager:e2e-loop-{suffix}",
                    source="alertmanager",
                    kind="OrchestratorLoopStalled",
                    severity="critical",
                    title=f"The orchestrator's loop has stopped ({suffix})",
                    detail="No tick for 3 minutes while the market is open.",
                    opened_at=now - timedelta(minutes=12),
                    last_seen_at=now,
                    notified_at=now - timedelta(minutes=12),
                ),
                EngineAlertEvent(
                    key=f"alertmanager:e2e-{suffix}",
                    source="alertmanager",
                    kind="BrokerQuotesStale",
                    severity="warning",
                    title=f"Broker quotes are arriving too old to act on ({suffix})",
                    detail="More than 3 quotes in 10 minutes were older than the limit.",
                    opened_at=now - timedelta(minutes=5),
                    last_seen_at=now,
                    notified_at=now - timedelta(minutes=5),
                ),
                EngineAlertEvent(
                    key=f"broker:e2e{suffix.lower()}:rejected",
                    source="watcher",
                    kind="broker_rejected",
                    severity="critical",
                    title=f"e2e{suffix.lower()} rejected the stored credentials",
                    detail="HTTP 403. No prices are coming from it.",
                    opened_at=now - timedelta(minutes=40),
                    last_seen_at=now - timedelta(minutes=39),
                    resolved_at=now - timedelta(minutes=39),
                ),
                EngineAlertEvent(
                    key=f"stop_loss:e2e-{suffix}",
                    source="event",
                    kind="stop_loss",
                    severity="warning",
                    title=f"{symbol}: stop hit, trade closed",
                    detail="Sold 10 of 10 at an average 97.00 (entry 100.00, stop 97.00).",
                    opened_at=now - timedelta(minutes=20),
                    last_seen_at=now - timedelta(minutes=20),
                    resolved_at=now - timedelta(minutes=20),
                    notified_at=now - timedelta(minutes=20),
                ),
            ]
        )
        await db.commit()

    print(f"symbol={symbol}")
    print(f"suffix={suffix}")


if __name__ == "__main__":
    asyncio.run(seed())
