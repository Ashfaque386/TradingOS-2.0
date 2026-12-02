"""Closes engine alerts that Prometheus raised once Alertmanager no longer has them firing.

A Prometheus alert reaches the backend through Alertmanager's webhook, which opens an episode
when it fires and closes it on Alertmanager's "resolved" message (src.api.routes.
alertmanager_webhook). If that one message is lost, nothing else closes the episode and the console
shows a cleared problem as open for good. Seen on the live stack on 2026-12-03: "The newest
Postgres backup is too old" (critical) was raised at 22:28 IST, a backup was made at 23:01,
Alertmanager restarted at 23:20, and the episode was still open hours later with nothing firing.

So every few minutes this asks Alertmanager which alerts are active and closes an open
Alertmanager episode whose fingerprint is not among them, with the same "cleared" notice the
webhook sends. Carefully, because closing a real alert is worse than a stale one staying open:

- Alertmanager unreachable, or an answer that does not parse: nothing is closed.
- Absent once is not enough. An alert must be missing on every look for `CLOSE_AFTER_SECONDS`
  (15 minutes): after a Prometheus or Alertmanager restart, a firing alert can take a while to be
  listed again (rules with `for:` up to 10 minutes, Prometheus re-sending every minute).
- An episode opened in the last `CLOSE_AFTER_SECONDS` is left alone, so a fresh one is never
  closed before Alertmanager has had time to list it.

The engine's own watcher (source "watcher") closes its own episodes; only source "alertmanager"
is looked at here. This module does not change `engine_alerts` (a mutation-gated module); it uses
its `resolve_row` and `announce_resolved`.
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import get_settings
from src.models.engine_alert_event import EngineAlertEvent
from src.orchestration.engine_alerts import announce_resolved, resolve_row

logger = structlog.get_logger(__name__)

RECONCILE_JOB_ID = "alertmanager_reconcile"
RECONCILE_INTERVAL_SECONDS = 300
CLOSE_AFTER_SECONDS = 15 * 60
KEY_PREFIX = "alertmanager:"
_TIMEOUT_SECONDS = 10.0

FiringFetcher = Callable[[], Awaitable[set[str] | None]]

# key -> when it was first found missing; forgotten as soon as Alertmanager lists it again.
_missing_since: dict[str, datetime] = {}


def forget_missing() -> None:
    """For tests: start from no memory of earlier looks."""
    _missing_since.clear()


async def alertmanager_firing_fingerprints(
    *, base_url: str | None = None, transport: httpx.AsyncBaseTransport | None = None
) -> set[str] | None:
    """The fingerprints of every alert Alertmanager holds as active (silenced and inhibited ones
    included: they still fire). None when it cannot be asked or answers something unexpected."""
    url = (base_url if base_url is not None else get_settings().alertmanager_url).rstrip("/")
    if not url:
        return None
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS, transport=transport) as client:
            response = await client.get(
                f"{url}/api/v2/alerts",
                params={"active": "true", "silenced": "true", "inhibited": "true"},
            )
            response.raise_for_status()
            alerts = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("alertmanager_reconcile.unreachable", error=str(exc))
        return None
    if not isinstance(alerts, list):
        logger.warning("alertmanager_reconcile.unexpected_answer")
        return None
    fingerprints: set[str] = set()
    for alert in alerts:
        if not isinstance(alert, dict) or not isinstance(alert.get("fingerprint"), str):
            logger.warning("alertmanager_reconcile.unexpected_answer")
            return None
        fingerprints.add(alert["fingerprint"])
    return fingerprints


def _fingerprint(key: str) -> str:
    return key.removeprefix(KEY_PREFIX)


async def reconcile_alertmanager_episodes(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    fetch_firing: FiringFetcher = alertmanager_firing_fingerprints,
    now: datetime | None = None,
) -> int:
    """One look. Returns how many episodes it closed."""
    firing = await fetch_firing()
    if firing is None:
        return 0
    now = now or datetime.now(UTC)
    settle = timedelta(seconds=CLOSE_AFTER_SECONDS)
    async with session_factory() as db:
        rows = (
            await db.scalars(
                select(EngineAlertEvent).where(
                    EngineAlertEvent.source == "alertmanager",
                    EngineAlertEvent.resolved_at.is_(None),
                )
            )
        ).all()
        open_keys = {row.key for row in rows}
        for key in list(_missing_since):
            if key not in open_keys:
                del _missing_since[key]  # closed some other way
        gone: list[EngineAlertEvent] = []
        for row in rows:
            if _fingerprint(row.key) in firing:
                _missing_since.pop(row.key, None)
                continue
            first_missing = _missing_since.setdefault(row.key, now)
            if now - row.opened_at < settle or now - first_missing < settle:
                continue
            resolve_row(row, now=now)
            gone.append(row)
            del _missing_since[row.key]
        if gone:
            await announce_resolved(gone, now=now)
            await db.commit()
            logger.info(
                "alertmanager_reconcile.closed",
                count=len(gone),
                kinds=sorted({row.kind for row in gone}),
            )
    return len(gone)
