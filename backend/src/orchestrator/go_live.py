"""The go-live gate for the orchestrator (one pipeline, stage B): live mode only on evidence, and
only with a sign-off, a second person's unless an administrator has turned that off.

The evidence is the orchestrator's own record, judged by the same gate the older strategy pipeline
used (src.engine.risk.go_live_gate, unchanged, its thresholds too):

- **trades**: closed paper trades on real prices (a replay's, and anything on modelled prices, are
  not evidence);
- **calendar days**: from the first counted trade to today (IST);
- **win rate**: the share of counted trades that made money after costs, against the latest
  research study's for the current settings (src.orchestrator.research); without a study the
  divergence is undetermined and the gate does not pass it;
- **clean dry-run days**: consecutive NSE trading days, ending at the latest, each with at least one
  dry-run ticket that passed every check and none refused for a reason of the system's own (no
  broker, an unreadable quote or margin, a changed ticket, the broker refusing). A refusal the
  market explains (the price ran, the margin was short, the risk gate) is the checks working, not a
  failure. The streak is src.orchestration.go_live_evidence.clean_shadow_streak's.

Setting "Trade on" to live (src.api.routes.operator_settings) is refused with the gate's reasons
until it passes, while the live starting capital is not set (the live kill switch measures losses
against it), and then until an administrator or a risk manager other than the person who asked
approves the sign-off (an ApprovalRequest, on System > Go live). With Settings > Security > "Ask a
second person" off, the person who asked may approve it too; turned on again, such a sign-off stops
counting at once. A sign-off is good for seven days. Nothing here is cached: every answer is worked
out from the records.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import get_settings
from src.engine.risk.go_live_gate import (
    GoLiveReadinessInput,
    GoLiveReadinessResult,
    evaluate_go_live_readiness,
)
from src.models.approval_request import ApprovalRequest, ApprovalStatus
from src.models.orchestrator_live_order import OrchestratorLiveOrder
from src.models.orchestrator_trade import OrchestratorTrade
from src.models.research import ResearchStudy
from src.orchestration.go_live_evidence import clean_shadow_streak
from src.orchestrator.sources import IST

SUBJECT_TYPE = "orchestrator"
SUBJECT_ID = "live"
TRANSITION = "orchestrator_go_live"
SIGN_OFF_DAYS = 7
# A dry-run refusal of the system's own making: the day is not clean.
SYSTEM_FAILURES = (
    "no broker is connected",
    "the broker's quote could not be read",
    "the account's margin could not be read",
    "the stock's price step could not be read",
    "the ticket is not the order that was approved",
    "the broker refused the order",
    "it was approved after its time ran out",
)


@dataclass
class Evidence:
    as_of: date
    inputs: GoLiveReadinessInput
    counted_trades: int
    excluded_modelled: int
    first_trade_day: date | None
    research_study_id: uuid.UUID | None
    dry_run_days: int
    dry_run_failed_days: int
    notes: list[str] = field(default_factory=list)


def system_failure(reason: str | None) -> bool:
    return bool(reason) and any(str(reason).startswith(s) for s in SYSTEM_FAILURES)


async def evidence(db: AsyncSession, *, today: date | None = None) -> Evidence:
    today = today or datetime.now(IST).date()
    notes: list[str] = []
    trades = (
        (
            await db.execute(
                select(OrchestratorTrade).where(
                    OrchestratorTrade.mode == "paper", OrchestratorTrade.status == "closed"
                )
            )
        )
        .scalars()
        .all()
    )
    counted = [t for t in trades if not t.modelled]
    first = min((t.day for t in counted), default=None)
    days = (today - first).days + 1 if first else 0
    win_rate = sum(1 for t in counted if (t.net_pnl or 0) > 0) / len(counted) if counted else None

    study = (
        await db.execute(
            select(ResearchStudy)
            .where(ResearchStudy.status == "done")
            .order_by(ResearchStudy.finished_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    expected: float | None = None
    if study is not None:
        current = ((study.results or {}).get("overall") or {}).get("current") or {}
        if current.get("trades"):
            expected = current["won"] / current["trades"]
        else:
            notes.append("The latest research study had no trades at the current settings.")
    else:
        notes.append("No research study has finished yet: there is no win rate to judge against.")

    tickets = (
        (
            await db.execute(
                select(OrchestratorLiveOrder.day, OrchestratorLiveOrder.status,
                       OrchestratorLiveOrder.reason, OrchestratorLiveOrder.decided_by)
            )
        ).all()
    )  # fmt: skip
    from src.orchestrator.live import DRY_RUN

    worked: set[date] = set()
    failed: set[date] = set()
    for day, status, reason, decided_by in tickets:
        if decided_by != DRY_RUN:
            continue
        if status == "dry_run":
            worked.add(day)
        elif status == "failed" and system_failure(reason):
            failed.add(day)
    streak = clean_shadow_streak(worked, failed, today)
    if not worked:
        notes.append('No dry run yet: set "Trade on" to dry run for the coming sessions.')
    return Evidence(
        as_of=today,
        inputs=GoLiveReadinessInput(
            num_trades=len(counted),
            calendar_days_running=days,
            clean_shadow_mode_streak_days=streak,
            live_win_rate=win_rate,
            backtest_win_rate=expected,
        ),
        counted_trades=len(counted),
        excluded_modelled=len(trades) - len(counted),
        first_trade_day=first,
        research_study_id=study.id if study is not None else None,
        dry_run_days=len(worked),
        dry_run_failed_days=len(failed),
        notes=notes,
    )


async def readiness(
    db: AsyncSession, *, today: date | None = None
) -> tuple[Evidence, GoLiveReadinessResult]:
    found = await evidence(db, today=today)
    return found, evaluate_go_live_readiness(found.inputs)


async def latest_sign_off(db: AsyncSession) -> ApprovalRequest | None:
    return (
        await db.execute(
            select(ApprovalRequest)
            .where(
                ApprovalRequest.subject_type == SUBJECT_TYPE,
                ApprovalRequest.transition_type == TRANSITION,
            )
            .order_by(ApprovalRequest.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


def sign_off_problem(request: ApprovalRequest | None, now: datetime) -> str | None:
    """Why this sign-off does not allow live mode now, or None when it does."""
    if request is None:
        return "nobody has asked for the go-live sign-off yet"
    if request.status == ApprovalStatus.PENDING:
        return "the go-live sign-off is waiting for an administrator or a risk manager"
    if request.status == ApprovalStatus.REJECTED:
        return "the last go-live sign-off was rejected"
    same_person = request.decided_by is not None and request.decided_by == request.requested_by
    if same_person and get_settings().second_person == "on":
        return "the go-live sign-off was approved by the person who asked for it"
    decided = request.decided_at
    if decided is None or now - decided > timedelta(days=SIGN_OFF_DAYS):
        return f"the go-live sign-off is more than {SIGN_OFF_DAYS} days old: ask again"
    return None


async def live_refused(db: AsyncSession, *, now: datetime | None = None) -> list[str]:
    """Why "Trade on" may not be set to live now; empty when it may."""
    now = now or datetime.now(UTC)
    _, result = await readiness(db, today=now.astimezone(IST).date())
    from src.orchestrator.live import capital_problem

    reasons = [*result.reasons, *filter(None, [capital_problem()])]
    problem = sign_off_problem(await latest_sign_off(db), now)
    if problem:
        reasons.append(problem)
    return reasons


class SignOffRefused(Exception):
    def __init__(self, status: int, reason: str):
        self.status, self.reason = status, reason
        super().__init__(reason)


async def request_sign_off(db: AsyncSession, *, requested_by: str) -> ApprovalRequest:
    """Asks for the go-live sign-off: only when the gate passes, and one at a time."""
    found, result = await readiness(db)
    if not result.eligible:
        raise SignOffRefused(
            409, "The go-live gate does not pass yet: " + "; ".join(result.reasons)
        )
    from src.orchestrator.live import capital_problem

    if (problem := capital_problem()) is not None:
        raise SignOffRefused(409, f"Not yet: {problem}.")
    last = await latest_sign_off(db)
    if last is not None and last.status == ApprovalStatus.PENDING:
        raise SignOffRefused(409, "A go-live sign-off is already waiting for a decision.")
    from src.orchestration.approvals import create_approval_request

    i = found.inputs
    reason = (
        f"Go-live for the orchestrator: {i.num_trades} paper trades over "
        f"{i.calendar_days_running} days, won {round((i.live_win_rate or 0) * 100)}% against "
        f"{round((i.backtest_win_rate or 0) * 100)}% in research, "
        f"{i.clean_shadow_mode_streak_days} clean dry-run days."
    )
    return await create_approval_request(
        db, subject_type=SUBJECT_TYPE, subject_id=SUBJECT_ID, transition_type=TRANSITION,
        requested_by=requested_by, reason=reason,
    )  # fmt: skip


def as_dict(found: Evidence, result: GoLiveReadinessResult) -> dict[str, Any]:
    i = found.inputs
    return {
        "eligible": result.eligible, "checks": result.checks, "reasons": result.reasons,
        "trades": i.num_trades, "calendar_days": i.calendar_days_running,
        "clean_dry_run_days": i.clean_shadow_mode_streak_days,
        "win_rate": i.live_win_rate, "research_win_rate": i.backtest_win_rate,
        "excluded_modelled": found.excluded_modelled,
        "first_trade_day": found.first_trade_day.isoformat() if found.first_trade_day else None,
        "dry_run_days": found.dry_run_days, "dry_run_failed_days": found.dry_run_failed_days,
        "notes": found.notes,
    }  # fmt: skip
