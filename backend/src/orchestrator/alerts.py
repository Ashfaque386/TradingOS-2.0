"""The orchestrator's alerts (Phase 5): what a person should hear about, from the decisions the live
loop writes, through the one outbound choke point (src.notifications.dispatch.notify).

day-trader-skill's alert rules, on the operator's channels:

- `plan`: the opening bell, the day's plan when the stocks are chosen (what is watched, whether the
  playbooks trade and with what, the day's limits, NSE's ban list and results among the watched),
  and an NSE announcement about a watched stock;
- `trade`: every paper entry (with its stop, target and odds) and exit (with its P&L after costs),
  an exit the risk gate holds, an open trade's move past the move alert (once each way), the
  flat-by reminder, and an announcement about a stock with a trade open; live mode's (Phase 7) as
  well: an order sent, declined, refused or rejected, and a live exit sent;
- `approval`: a live entry waiting for a person's yes, with the words that approve it, and one that
  expired unanswered.

Only a real day alerts: a replay never reaches this module (src.orchestrator.scheduler sends the
live loop's decisions; src.orchestrator.replay does not). Sent in the background so a slow channel
never delays a tick; `notify` never raises. Each message is the decision's own sentence: what the
decision log says is what the channel says.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

import structlog

from src.notifications.types import AlertLevel

logger = structlog.get_logger(__name__)

_pending: set[asyncio.Task[Any]] = set()

PLAN_TITLE = "Today's plan"
# (step, verdict) -> (level, title); None for the verdict: any
RULES: list[tuple[str, str | None, AlertLevel, str]] = [
    ("state", "open", AlertLevel.PLAN, "Opening bell"),
    ("plan", "day", AlertLevel.PLAN, PLAN_TITLE),
    ("order", "waiting", AlertLevel.APPROVAL, "Live order waiting for your yes"),
    ("order", "expired", AlertLevel.APPROVAL, "Live order expired"),
    ("order", "submitted", AlertLevel.TRADE, "Live order sent"),
    ("order", "declined", AlertLevel.TRADE, "Live order declined"),
    ("order", "failed", AlertLevel.TRADE, "Live order not sent"),
    ("order", "rejected", AlertLevel.TRADE, "Live order rejected"),
    ("order", "cancelled", AlertLevel.TRADE, "Live order cancelled"),
    ("order", "unknown", AlertLevel.TRADE, "Live order: no answer from the broker yet"),
    ("exit", "sent", AlertLevel.TRADE, "Live exit sent"),
    ("exit", "unknown", AlertLevel.TRADE, "Live exit: no answer from the broker yet"),
    ("stop", "placed", AlertLevel.TRADE, "Live stop at the broker"),
    ("stop", "watched", AlertLevel.TRADE, "Live stop not at the broker"),
    ("order", "filled", AlertLevel.TRADE, "Paper entry"),
    ("exit", "held", AlertLevel.TRADE, "Exit held"),
    ("exit", None, AlertLevel.TRADE, "Paper exit"),
    ("move", None, AlertLevel.TRADE, "Open trade moving"),
    ("reminder", "flat_by", AlertLevel.TRADE, "Flat-by"),
    ("news", "watched", AlertLevel.PLAN, "NSE announcement"),
    ("news", "open_trade", AlertLevel.TRADE, "NSE announcement on an open trade"),
]


def rule_for(step: str, verdict: str) -> tuple[AlertLevel, str] | None:
    for s, v, level, title in RULES:
        if s == step and (v is None or v == verdict):
            return level, title
    return None


def message(decision: Any) -> tuple[AlertLevel, str, str] | None:
    """(level, title, body) for a decision worth an alert, else None."""
    found = rule_for(decision.step, decision.verdict)
    if found is None:
        return None
    level, title = found
    if (getattr(decision, "details", None) or {}).get("live"):
        title = title.replace("Paper ", "Live ")
    title = f"{title} — {decision.symbol}" if decision.symbol else title
    at = f"{decision.at:%H:%M} IST"
    return level, title, f"{decision.reason}\n({at})"


async def _send(items: Sequence[tuple[AlertLevel, str, str]]) -> None:
    from src.notifications.dispatch import notify
    from src.orchestrator import agents

    for level, title, body in items:
        if title.startswith(PLAN_TITLE):
            # the Market analyst's reading of the plan, when a model answers (in the background:
            # the tick never waits for it)
            words = await agents.write("market-analyst", agents.plan_task(body))
            if words:
                body = f"{body}\n\nMarket analyst: {words}"
        try:
            await notify(level, title=title, body=body)
        except Exception:  # noqa: BLE001 - notify never raises; belt and braces for the loop
            logger.exception("orchestrator.alert_failed", title=title)


def dispatch(decisions: Sequence[Any]) -> int:
    """Sends the decisions worth an alert, in the background. Returns how many."""
    items = [m for d in decisions if (m := message(d)) is not None]
    if not items:
        return 0
    task = asyncio.get_running_loop().create_task(_send(items))
    _pending.add(task)
    task.add_done_callback(_pending.discard)
    return len(items)


async def drain() -> None:
    """Waits for the alerts in flight (tests, and a clean shutdown)."""
    while _pending:
        await asyncio.gather(*list(_pending), return_exceptions=True)
