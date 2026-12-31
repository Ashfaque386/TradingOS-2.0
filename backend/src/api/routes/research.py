"""The off-day research (src.orchestrator.research, Phase 6): the studies, starting one, and the
proposals a study makes.

Every role may read the studies. Starting one, and approving or rejecting a proposal, is for an
administrator or a portfolio manager, and each is written to the audit log. Approving a proposal
saves the operating value it names exactly as its Settings page does (and says so in the
audit log): a study never changes a setting itself.

A proposal for a risk limit (the largest position) is for an administrator or a risk manager, and
approving it does what Settings > Risk limits does: the change is asked for, and a second person
confirms it, unless "Ask a second person" is off. What a study may try at all is the administrator's
(`/ranges`), and `/fits` says what one lot of each F&O name takes against the limits.
"""

import asyncio
import uuid
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.api.routes import risk_limits
from src.api.schemas import (
    FitRow,
    FitsResponse,
    PlaybookBacktestRequest,
    PlaybookBacktestResponse,
    PriceHistoryResponse,
    ResearchProposalResponse,
    ResearchRangeResponse,
    ResearchStudyRequest,
    ResearchStudyResponse,
    RuleTestResponse,
    RuleTestsResponse,
    SetResearchRangesRequest,
    StageRiskLimitChangeRequest,
)
from src.audit.service import write_audit_entry
from src.core import operator_settings as ops
from src.core.config import get_settings
from src.core.db import get_db, get_session_factory
from src.core.rbac import Role, register_policy, require_role
from src.engine.rules import catalog
from src.models.playbook_backtest import PlaybookBacktest
from src.models.research import ResearchProposal, ResearchStudy
from src.models.rule_test import RuleTest
from src.models.user import User
from src.orchestration import minute_history_job
from src.orchestration.risk_limit_catalog import limit_spec
from src.orchestrator import backtest, fit, research, research_ranges, rule_tests
from src.orchestrator.sources import IST
from src.orchestrator.trading import Limits

router = APIRouter(prefix="/research", tags=["research"])

_DECIDE = [Role.SYSTEM_ADMINISTRATOR, Role.PORTFOLIO_MANAGER]
_GOVERN = [Role.SYSTEM_ADMINISTRATOR, Role.RISK_MANAGER]
register_policy("GET", "/api/v1/research/studies", roles=list(Role))
register_policy("GET", "/api/v1/research/studies/{study_id}", roles=list(Role))
register_policy("POST", "/api/v1/research/studies", roles=_DECIDE)
# Which proposals each of them may decide is checked in `_decide`.
_ANY_DECIDER = [*_DECIDE, Role.RISK_MANAGER]
register_policy("POST", "/api/v1/research/proposals/{proposal_id}/approve", roles=_ANY_DECIDER)
register_policy("POST", "/api/v1/research/proposals/{proposal_id}/reject", roles=_ANY_DECIDER)
register_policy("GET", "/api/v1/research/ranges", roles=list(Role))
register_policy("PUT", "/api/v1/research/ranges", roles=[Role.SYSTEM_ADMINISTRATOR])
register_policy("GET", "/api/v1/research/fits", roles=list(Role))
register_policy("GET", "/api/v1/research/rules", roles=list(Role))
register_policy("GET", "/api/v1/research/backtests", roles=list(Role))
register_policy("GET", "/api/v1/research/backtests/{backtest_id}", roles=list(Role))
register_policy(
    "POST", "/api/v1/research/backtests",
    roles=[Role.SYSTEM_ADMINISTRATOR, Role.PORTFOLIO_MANAGER, Role.RISK_MANAGER],
)  # fmt: skip

_running: set[asyncio.Task[Any]] = set()


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat(timespec="seconds") if moment else None


def _is_risk_limit(p: ResearchProposal) -> bool:
    return limit_spec(p.key) is not None


def _proposal(p: ResearchProposal, needs_second_person: bool = False) -> ResearchProposalResponse:
    return ResearchProposalResponse(
        risk_limit=_is_risk_limit(p), needs_second_person=needs_second_person,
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
    if user.role not in (_GOVERN if _is_risk_limit(p) else _DECIDE):
        who = "a risk manager" if _is_risk_limit(p) else "a portfolio manager"
        raise HTTPException(status_code=403, detail=f"An administrator or {who} decides this one.")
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
    """Approves it and saves the operating value it names, as Settings does; or, for a risk limit,
    asks for the change as Settings > Risk limits does."""
    p = await _decide(db, proposal_id, current_user, approve=True)
    if _is_risk_limit(p):
        return await _ask_for_limit(db, p, current_user)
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


async def _ask_for_limit(
    db: AsyncSession, p: ResearchProposal, user: User
) -> ResearchProposalResponse:
    """The same steps, checks and audit entries as a change asked for by hand. On their own (no
    second person asked), the person who approves the proposal also confirms and applies it."""
    alone = get_settings().second_person == "off"
    asked = await risk_limits.stage_risk_limit_change_endpoint(
        StageRiskLimitChangeRequest(
            limit_name=p.key, proposed_value=float(p.proposed),
            reason=f"Proposed by the research study of {p.created_at:%d %B %Y}",
        ),
        db, user,
    )  # fmt: skip
    if alone:
        await risk_limits.confirm_risk_limit_change_endpoint(asked.id, db, user)
        await risk_limits.apply_risk_limit_change_endpoint(asked.id, db, user)
    await db.refresh(p)
    return _proposal(p, needs_second_person=not alone)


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


# ---- what a study may try, and what fits the money


def _ranges() -> list[ResearchRangeResponse]:
    now = research_ranges.current()
    out = []
    for lever in research_ranges.LEVERS:
        entry = None if lever.is_risk_limit else ops.entry_for(lever.setting)
        spec = limit_spec(lever.setting)
        kept = now[lever.key]
        least, most = (None, None) if lever.is_choice else lever.bounds
        labels = dict(zip(entry.choices, entry.choice_labels, strict=False)) if entry else {}
        out.append(
            ResearchRangeResponse(
                key=lever.key, setting=lever.setting, label=research_ranges.label(lever),
                unit=entry.unit if entry else spec.unit if spec else None,
                choices=[labels.get(c, c.capitalize()) for c in lever.choices],
                minimum=least, maximum=most, risk_limit=lever.is_risk_limit,
                on=kept.on, low=kept.low, high=kept.high,
            )
        )  # fmt: skip
    return out


@router.get("/ranges")
async def get_ranges(_user: User = Depends(require_role)) -> list[ResearchRangeResponse]:
    """Each setting a study may change: whether it may, and how far."""
    return _ranges()


@router.put("/ranges")
async def set_ranges(
    body: SetResearchRangesRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> list[ResearchRangeResponse]:
    """Saves them for the next study; 422, in words, for a range that cannot be."""
    try:
        new = research_ranges.clean({k: r.model_dump() for k, r in body.ranges.items()})
    except research_ranges.RangeRefused as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    old = get_settings().research_ranges
    kept = {**old, **new}
    await ops.save_value(db, research_ranges.KEY, kept, updated_by=current_user.email)
    await write_audit_entry(
        db, actor=current_user.email, action="research.ranges_changed",
        entity_type="operator_setting", entity_id=research_ranges.KEY,
        details={"old": {k: old.get(k) for k in new}, "new": new},
    )  # fmt: skip
    await db.commit()
    research_ranges.set_now(kept)
    return _ranges()


@router.get("/fits")
async def get_fits(_user: User = Depends(require_role)) -> FitsResponse:
    """Every F&O name against the limits, at NSE's last closing prices."""
    lim = Limits.resolve()
    today = datetime.now(IST).date()
    found = await asyncio.to_thread(
        fit.survey, Path(get_settings().data_lake_path), today + timedelta(days=1), lim
    )
    day, rows = found or (None, ())
    return FitsResponse(
        day=day.isoformat() if day else None, max_loss=lim.max_loss_per_trade,
        position=lim.money.position, counts=fit.counts(rows),
        rows=[FitRow.model_validate(asdict(r)) for r in rows],
    )  # fmt: skip


# ---- new rules, tested on years of prices


def _rule_test(row: RuleTest) -> RuleTestResponse:
    rule = catalog.RULES.get(row.rule)
    known = rule.settings if rule else {}
    return RuleTestResponse(
        id=str(row.id), name=rule.name if rule else row.rule, does=rule.does if rule else "",
        universe=row.universe, traded_on=catalog.UNIVERSE_WORDS.get(row.universe, row.universe),
        settings={(known[k].words if k in known else k): v for k, v in row.params.items()},
        source=row.source, why=row.why, status=row.status, passed=row.passed,
        results=row.results, error=row.error, tested_at=_iso(row.tested_at),
    )  # fmt: skip


@router.get("/rules")
async def list_rule_tests(
    db: AsyncSession = Depends(get_db),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
    _current_user: User = Depends(require_role),
) -> RuleTestsResponse:
    """Every trading rule tested, the failures too, and how far the prices they need have come."""
    now = rule_tests.status()
    return RuleTestsResponse(
        history=PriceHistoryResponse(**await minute_history_job.status(session_factory)),
        testing=now["testing"], note=now["note"],
        tests=[_rule_test(r) for r in await rule_tests.every(db)],
    )  # fmt: skip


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
