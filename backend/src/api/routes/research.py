"""The off-day research (src.orchestrator.research, Phase 6): the studies, starting one, and the
proposals a study makes.

Every role may read the studies. Starting one, and approving or rejecting a proposal, is for an
administrator or a portfolio manager, and each is written to the audit log. Approving a proposal
saves the operating value it names exactly as Settings > Operating values does (and says so in the
audit log): a study never changes a setting itself.
"""

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.api.schemas import (
    PlaybookBacktestRequest,
    PlaybookBacktestResponse,
    ResearchProposalResponse,
    ResearchStudyRequest,
    ResearchStudyResponse,
)
from src.audit.service import write_audit_entry
from src.core import operator_settings as ops
from src.core.db import get_db, get_session_factory
from src.core.rbac import Role, register_policy, require_role
from src.models.playbook_backtest import PlaybookBacktest
from src.models.research import ResearchProposal, ResearchStudy
from src.models.user import User
from src.orchestrator import backtest, research

router = APIRouter(prefix="/research", tags=["research"])

_DECIDE = [Role.SYSTEM_ADMINISTRATOR, Role.PORTFOLIO_MANAGER]
register_policy("GET", "/api/v1/research/studies", roles=list(Role))
register_policy("GET", "/api/v1/research/studies/{study_id}", roles=list(Role))
register_policy("POST", "/api/v1/research/studies", roles=_DECIDE)
register_policy("POST", "/api/v1/research/proposals/{proposal_id}/approve", roles=_DECIDE)
register_policy("POST", "/api/v1/research/proposals/{proposal_id}/reject", roles=_DECIDE)
register_policy("GET", "/api/v1/research/backtests", roles=list(Role))
register_policy("GET", "/api/v1/research/backtests/{backtest_id}", roles=list(Role))
register_policy(
    "POST", "/api/v1/research/backtests",
    roles=[Role.SYSTEM_ADMINISTRATOR, Role.PORTFOLIO_MANAGER, Role.RISK_MANAGER],
)  # fmt: skip

_running: set[asyncio.Task[Any]] = set()


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat(timespec="seconds") if moment else None


def _proposal(p: ResearchProposal) -> ResearchProposalResponse:
    return ResearchProposalResponse(
        id=str(p.id), study_id=str(p.study_id), key=p.key, current=p.current,
        proposed=p.proposed, reason=p.reason, evidence=p.evidence, status=p.status,
        decided_by=p.decided_by, decided_at=_iso(p.decided_at), created_at=_iso(p.created_at) or "",
    )  # fmt: skip


def _study(s: ResearchStudy, proposals: list[ResearchProposal]) -> ResearchStudyResponse:
    return ResearchStudyResponse(
        id=str(s.id), status=s.status, requested_by=s.requested_by,
        started_at=_iso(s.started_at) or "", finished_at=_iso(s.finished_at),
        first_day=s.first_day.isoformat() if s.first_day else None,
        last_day=s.last_day.isoformat() if s.last_day else None, days=s.days, params=s.params,
        results=s.results, report=s.report, error=s.error,
        proposals=[_proposal(p) for p in proposals],
    )  # fmt: skip


async def _proposals_of(db: AsyncSession, ids: list[uuid.UUID]) -> dict[uuid.UUID, list[Any]]:
    out: dict[uuid.UUID, list[Any]] = {i: [] for i in ids}
    if ids:
        rows = (
            await db.execute(select(ResearchProposal).where(ResearchProposal.study_id.in_(ids)))
        ).scalars()
        for p in rows:
            out[p.study_id].append(p)
    return out


@router.get("/studies")
async def list_studies(
    db: AsyncSession = Depends(get_db), _current_user: User = Depends(require_role)
) -> list[ResearchStudyResponse]:
    """The studies, newest first (the last 30)."""
    rows = list(
        (
            await db.execute(
                select(ResearchStudy).order_by(ResearchStudy.started_at.desc()).limit(30)
            )
        ).scalars()
    )
    props = await _proposals_of(db, [r.id for r in rows])
    return [_study(r, props[r.id]) for r in rows]


@router.get("/studies/{study_id}")
async def get_study(
    study_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role),
) -> ResearchStudyResponse:
    row = await db.get(ResearchStudy, study_id)
    if row is None:
        raise HTTPException(status_code=404, detail="No such study.")
    return _study(row, (await _proposals_of(db, [row.id]))[row.id])


@router.post("/studies", status_code=202)
async def start_study(
    body: ResearchStudyRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> ResearchStudyResponse:
    """Starts a study now, in the background; 409 while one is running."""
    if research.busy():
        raise HTTPException(status_code=409, detail="A study is already running.")
    row = ResearchStudy(requested_by=current_user.email[:64], status="running", days=0, report="")
    db.add(row)
    await write_audit_entry(
        db, actor=current_user.email, action="research.study_started",
        entity_type="research_study", entity_id=str(row.id),
        details={"days": body.days, "watch_count": body.watch_count},
    )  # fmt: skip
    await db.commit()
    await db.refresh(row)
    task = asyncio.get_running_loop().create_task(
        research.run_study(
            session_factory, requested_by=current_user.email, days=body.days,
            watch_count=body.watch_count, study_id=row.id,
        )
    )  # fmt: skip
    _running.add(task)
    task.add_done_callback(_running.discard)
    return _study(row, [])


async def _decide(
    db: AsyncSession, proposal_id: uuid.UUID, user: User, approve: bool
) -> ResearchProposal:
    p = await db.get(ResearchProposal, proposal_id)
    if p is None:
        raise HTTPException(status_code=404, detail="No such proposal.")
    if p.status != "pending":
        raise HTTPException(status_code=409, detail=f"The proposal is already {p.status}.")
    p.status = "approved" if approve else "rejected"
    p.decided_by, p.decided_at = user.email[:64], datetime.now(UTC)
    await write_audit_entry(
        db, actor=user.email,
        action="research.proposal_approved" if approve else "research.proposal_rejected",
        entity_type="research_proposal", entity_id=str(p.id),
        details={"key": p.key, "current": p.current, "proposed": p.proposed},
    )  # fmt: skip
    return p


@router.post("/proposals/{proposal_id}/approve")
async def approve_proposal(
    proposal_id: uuid.UUID,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> ResearchProposalResponse:
    """Approves it and saves the operating value it names, as Settings does."""
    p = await _decide(db, proposal_id, current_user, approve=True)
    try:
        value = ops.validate(p.key, p.proposed)
    except ops.OperatingValueRefused as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    old = ops.current_value(p.key)
    await ops.save_value(db, p.key, value, updated_by=current_user.email)
    await write_audit_entry(
        db, actor=current_user.email, action="operator_setting.changed",
        entity_type="operator_setting", entity_id=p.key,
        details={"old": old, "new": value, "from_research_proposal": str(p.id)},
    )  # fmt: skip
    await db.commit()
    ops.apply_value(p.key, value)
    await db.refresh(p)
    return _proposal(p)


@router.post("/proposals/{proposal_id}/reject")
async def reject_proposal(
    proposal_id: uuid.UUID,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> ResearchProposalResponse:
    p = await _decide(db, proposal_id, current_user, approve=False)
    await db.commit()
    await db.refresh(p)
    return _proposal(p)


# ---- backtests of the playbooks (one pipeline, stage C)


def _backtest(row: PlaybookBacktest) -> PlaybookBacktestResponse:
    return PlaybookBacktestResponse(
        id=str(row.id), status=row.status, requested_by=row.requested_by,
        started_at=row.started_at.isoformat(),
        finished_at=row.finished_at.isoformat() if row.finished_at else None,
        first_day=row.first_day.isoformat() if row.first_day else None,
        last_day=row.last_day.isoformat() if row.last_day else None, days=row.days,
        params=row.params, results=row.results, error=row.error,
    )  # fmt: skip


@router.get("/backtests")
async def list_backtests(
    db: AsyncSession = Depends(get_db), _user: User = Depends(require_role)
) -> list[PlaybookBacktestResponse]:
    """The latest playbook backtests, newest first."""
    return [_backtest(r) for r in await backtest.latest(db)]


@router.get("/backtests/{backtest_id}")
async def get_backtest(
    backtest_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role),
) -> PlaybookBacktestResponse:
    row = await db.get(PlaybookBacktest, backtest_id)
    if row is None:
        raise HTTPException(status_code=404, detail="No such backtest.")
    return _backtest(row)


@router.post("/backtests", status_code=202)
async def start_backtest(
    body: PlaybookBacktestRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> PlaybookBacktestResponse:
    """Starts a backtest of the playbooks in the background; 409 while a backtest or a study runs,
    422 for an unknown setting or days in the wrong order."""
    if body.last_day < body.first_day:
        raise HTTPException(status_code=422, detail="The last day comes before the first.")
    unknown = sorted(set(body.settings) - set(backtest.SETTABLE))
    if unknown:
        raise HTTPException(status_code=422, detail=f"Not a setting a backtest takes: {unknown}.")
    if research.busy():
        raise HTTPException(status_code=409, detail="A backtest or a study is already running.")
    params = {
        "first_day": body.first_day.isoformat(), "last_day": body.last_day.isoformat(),
        "playbooks": list(body.playbooks) or list[str](backtest.PLAYBOOKS),
        "settings": body.settings, "watch_count": body.watch_count,
    }  # fmt: skip
    row = PlaybookBacktest(requested_by=current_user.email[:128], status="running", params=params)
    db.add(row)
    await db.flush()
    await write_audit_entry(
        db, actor=current_user.email, action="research.backtest_started",
        entity_type="playbook_backtest", entity_id=str(row.id), details=params,
    )  # fmt: skip
    await db.commit()
    await db.refresh(row)
    task = asyncio.get_running_loop().create_task(
        backtest.run_backtest(session_factory, row.id, watch_count=body.watch_count)
    )
    _running.add(task)
    task.add_done_callback(_running.discard)
    return _backtest(row)
