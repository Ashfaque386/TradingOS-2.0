"""The Trading Day Orchestrator's API (src.orchestrator): where the day stands, its decision log,
turning it on or off, and replaying a recorded session.

Turning it on or off is the same operating value as Settings > Trading desk ("Run the
trading day"), saved the same way and written to the audit log; the decision log also notes who
turned it on or off. A portfolio manager may do it from the Today screen as well as an
administrator. A replay places nothing: anyone who may read the desk may watch one, and a risk
manager or portfolio manager may start one.

Live mode's orders (Phase 7, src.orchestrator.live): anyone may read today's tickets; an
administrator or a risk manager, the tier that signs off live trading, approves one by typing its
exact words, or declines it. An approved entry is sent to the broker in the same request.
"""

import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.api.schemas import (
    LaneResponse,
    LanesResponse,
    LiveOrderDecisionRequest,
    LiveOrderResponse,
    OrchestratorControlRequest,
    OrchestratorDecisionResponse,
    OrchestratorPnlResponse,
    OrchestratorReplayRequest,
    OrchestratorReplayResponse,
    OrchestratorReportResponse,
    OrchestratorStatusResponse,
    OrchestratorTradeResponse,
    RecordedDayResponse,
)
from src.audit.service import write_audit_entry
from src.core import operator_settings as ops
from src.core.config import get_settings
from src.core.db import get_db, get_session_factory
from src.core.rbac import Role, register_policy, require_role
from src.data.session_clock import sessions_on
from src.engine.daytrade.market import NSE, aggregate
from src.models.orchestrator_decision import OrchestratorDecision
from src.models.orchestrator_report import OrchestratorReport
from src.models.orchestrator_trade import OrchestratorTrade
from src.models.user import User
from src.orchestrator import live
from src.orchestrator.loop import Orchestrator
from src.orchestrator.replay import recorded_days, replay_day, store_for
from src.orchestrator.scheduler import get_orchestrator
from src.orchestrator.sources import IST, BarSource, LiveScreenerSource
from src.orchestrator.states import state_at
from src.orchestrator.watch import OR_MINUTES

router = APIRouter(prefix="/orchestrator", tags=["orchestrator"])

_CONTROL_ROLES = [Role.SYSTEM_ADMINISTRATOR, Role.PORTFOLIO_MANAGER]
_REPLAY_ROLES = [Role.SYSTEM_ADMINISTRATOR, Role.PORTFOLIO_MANAGER, Role.RISK_MANAGER]

register_policy("GET", "/api/v1/orchestrator/status", roles=list(Role))
register_policy("GET", "/api/v1/orchestrator/decisions", roles=list(Role))
register_policy("GET", "/api/v1/orchestrator/trades", roles=list(Role))
register_policy("GET", "/api/v1/orchestrator/reports", roles=list(Role))
register_policy("GET", "/api/v1/orchestrator/pnl", roles=list(Role))
register_policy("GET", "/api/v1/orchestrator/go-live", roles=list(Role))
register_policy("GET", "/api/v1/orchestrator/agents", roles=list(Role))
register_policy(
    "POST", "/api/v1/orchestrator/go-live/sign-off",
    roles=[Role.SYSTEM_ADMINISTRATOR, Role.RISK_MANAGER],
)  # fmt: skip
register_policy("PUT", "/api/v1/orchestrator/control", roles=_CONTROL_ROLES)
register_policy("GET", "/api/v1/orchestrator/replays/days", roles=list(Role))
register_policy("GET", "/api/v1/orchestrator/lanes", roles=list(Role))
register_policy("POST", "/api/v1/orchestrator/replays", roles=_REPLAY_ROLES)
_LIVE_DECISION_ROLES = [Role.SYSTEM_ADMINISTRATOR, Role.RISK_MANAGER]
register_policy("GET", "/api/v1/orchestrator/live-orders", roles=list(Role))
register_policy(
    "POST", "/api/v1/orchestrator/live-orders/{ticket_id}/approve", roles=_LIVE_DECISION_ROLES
)
register_policy(
    "POST", "/api/v1/orchestrator/live-orders/{ticket_id}/decline", roles=_LIVE_DECISION_ROLES
)
# The broker for an approved order; a test replaces it.
live_adapter_factory: live.AdapterFactory = live.default_adapter


def _now() -> datetime:
    return datetime.now(IST).replace(tzinfo=None)


def _status() -> OrchestratorStatusResponse:
    """The live loop's own status after its last tick; before its first, worked out now."""
    settings = get_settings()
    enabled = settings.orchestrator == "on"
    orch = get_orchestrator()
    if orch is not None and orch.status:
        status = dict(orch.status, enabled=enabled)
        return OrchestratorStatusResponse(**status)
    probe = orch or Orchestrator(
        get_session_factory(), LiveScreenerSource(), mode=settings.orchestrator_mode
    )
    now = _now()
    probe._update_status(now, state_at(now, probe.sessions(now.date())), enabled)
    return OrchestratorStatusResponse(**probe.status)


def _decision(row: OrchestratorDecision) -> OrchestratorDecisionResponse:
    return OrchestratorDecisionResponse(
        id=str(row.id),
        at=row.at.astimezone(IST).replace(tzinfo=None).isoformat(timespec="seconds"),
        day=row.day.isoformat(),
        mode=row.mode,
        run_id=str(row.run_id) if row.run_id else None,
        state=row.state,
        step=row.step,
        verdict=row.verdict,
        agent=row.agent,
        symbol=row.symbol,
        playbook=row.playbook,
        reason=row.reason,
        details=row.details or {},
    )


@router.get("/status")
async def orchestrator_status(
    _current_user: User = Depends(require_role),
) -> OrchestratorStatusResponse:
    return _status()


@router.get("/decisions")
async def orchestrator_decisions(
    day: date | None = None,
    run_id: uuid.UUID | None = None,
    limit: int = Query(default=200, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role),
) -> list[OrchestratorDecisionResponse]:
    """Newest first. A replay's decisions by its `run_id`; otherwise one day's real ones (today
    by default), never a replay's."""
    query = select(OrchestratorDecision)
    if run_id is not None:
        query = query.where(OrchestratorDecision.run_id == run_id)
    else:
        query = query.where(
            OrchestratorDecision.day == (day or _now().date()),
            OrchestratorDecision.mode != "replay",
        )
    rows = (
        await db.execute(
            query.order_by(
                OrchestratorDecision.at.desc(), OrchestratorDecision.recorded_at.desc()
            ).limit(limit)
        )
    ).scalars()
    return [_decision(r) for r in rows]


def _ist(moment: datetime | None) -> str | None:
    return (
        moment.astimezone(IST).replace(tzinfo=None).isoformat(timespec="seconds")
        if moment
        else None
    )


@router.get("/trades")
async def orchestrator_trades(
    day: date | None = None,
    run_id: uuid.UUID | None = None,
    since: date | None = None,
    until: date | None = None,
    mode: str | None = Query(default=None, pattern="^(paper|live)$"),
    limit: int = Query(default=100, ge=1, le=2000),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role),
) -> list[OrchestratorTradeResponse]:
    """The playbooks' trades, newest first: a replay's by its `run_id`; the paper trades from
    `since` to `until` (the journal); otherwise one day's paper trades (today by default). Never a
    replay's but by its run id."""
    query = select(OrchestratorTrade)
    if run_id is not None:
        query = query.where(OrchestratorTrade.run_id == run_id)
    elif since is not None:
        query = query.where(
            OrchestratorTrade.day >= since,
            OrchestratorTrade.day <= (until or _now().date()),
            OrchestratorTrade.mode != "replay",
        )
    else:
        query = query.where(
            OrchestratorTrade.day == (day or _now().date()), OrchestratorTrade.mode != "replay"
        )
    if mode is not None and run_id is None:
        query = query.where(OrchestratorTrade.mode == mode)
    rows = (
        await db.execute(query.order_by(OrchestratorTrade.entry_at.desc()).limit(limit))
    ).scalars()
    return [
        OrchestratorTradeResponse(
            id=str(r.id), day=r.day.isoformat(), mode=r.mode,
            run_id=str(r.run_id) if r.run_id else None, playbook=r.playbook, symbol=r.symbol,
            side=r.side, quantity=r.quantity, entry_at=_ist(r.entry_at) or "",
            entry_price=r.entry_price, stop=r.stop, target=r.target, flat_by=r.flat_by,
            status=r.status, exit_at=_ist(r.exit_at), exit_price=r.exit_price,
            exit_reason=r.exit_reason, gross_pnl=r.gross_pnl, costs=r.costs, net_pnl=r.net_pnl,
            mark_price=r.mark_price, odds=r.odds or {}, details=r.details or {},
            instrument=r.instrument, contract=r.contract, lot_size=r.lot_size, legs=r.legs or [],
            entry_value=r.entry_value, exit_value=r.exit_value, mark_value=r.mark_value,
            price_source=r.price_source, modelled=r.modelled,
        )
        for r in rows
    ]  # fmt: skip


@router.get("/pnl")
async def orchestrator_pnl(
    mode: str | None = Query(default=None, pattern="^(paper|live)$"),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role),
) -> OrchestratorPnlResponse:
    """Today's money in one mode (the session's by default): what the closed trades made after
    their costs, and where the open ones stand at their last mark, their entry costs paid."""
    from src.orchestrator.trading import position_from

    today = _now().date()
    chosen = mode or ("live" if get_settings().orchestrator_mode == "live" else "paper")
    rows = (
        await db.execute(
            select(OrchestratorTrade).where(
                OrchestratorTrade.day == today, OrchestratorTrade.mode == chosen
            )
        )
    ).scalars()
    gross = costs = net = 0.0
    n_closed = n_open = 0
    open_pnl = 0.0
    marked: datetime | None = None
    for r in rows:
        if r.status == "closed":
            n_closed += 1
            gross += r.gross_pnl or 0.0
            costs += r.costs
            net += r.net_pnl or 0.0
            continue
        n_open += 1
        sign = position_from(r).side_sign(r.side)
        mark = r.mark_value if r.mark_value is not None else r.mark_price
        entry = r.entry_value if r.entry_value is not None else r.entry_price
        if mark is not None:
            open_pnl += (mark - entry) * r.quantity * sign - r.costs
        if r.mark_at is not None and (marked is None or r.mark_at > marked):
            marked = r.mark_at
    return OrchestratorPnlResponse(
        mode=chosen, day=today.isoformat(), closed=n_closed, open=n_open,
        realized_gross=round(gross, 2), realized_costs=round(costs, 2),
        realized_net=round(net, 2), open_net=round(open_pnl, 2), marked_at=_ist(marked),
    )  # fmt: skip


@router.get("/reports")
async def orchestrator_reports(
    kind: str | None = Query(default=None, pattern="^(daily|weekly)$"),
    mode: str | None = Query(default=None, pattern="^(paper|live)$"),
    limit: int = Query(default=30, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role),
) -> list[OrchestratorReportResponse]:
    """The playbooks' daily and weekly reports, newest first; one mode's when asked."""
    query = select(OrchestratorReport)
    if kind is not None:
        query = query.where(OrchestratorReport.kind == kind)
    if mode is not None:
        query = query.where(OrchestratorReport.mode == mode)
    rows = (
        await db.execute(query.order_by(OrchestratorReport.period_start.desc()).limit(limit))
    ).scalars()
    return [
        OrchestratorReportResponse(
            id=str(r.id), kind=r.kind, mode=r.mode, period_start=r.period_start.isoformat(),
            period_end=r.period_end.isoformat(), title=r.title, body=r.body, numbers=r.numbers,
            created_at=_ist(r.created_at) or "",
        )
        for r in rows
    ]  # fmt: skip


@router.put("/control")
async def orchestrator_control(
    body: OrchestratorControlRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> OrchestratorStatusResponse:
    """Turns the trading day on or off: saved like the operating value, and audited."""
    old = ops.current_value("orchestrator")
    if body.orchestrator != old:
        await ops.save_value(db, "orchestrator", body.orchestrator, updated_by=current_user.email)
        await write_audit_entry(
            db,
            actor=current_user.email,
            action="operator_setting.changed",
            entity_type="operator_setting",
            entity_id="orchestrator",
            details={"old": old, "new": body.orchestrator, "from": "orchestrator control"},
        )
        now = _now()
        st = state_at(now, sessions_on(now.date()))
        db.add(
            OrchestratorDecision(
                at=now.replace(tzinfo=IST),
                day=now.date(),
                mode=get_settings().orchestrator_mode,
                state=st.state.value,
                step="control",
                verdict=body.orchestrator,
                agent=None,
                reason=f"Turned {body.orchestrator} by {current_user.email}.",
                details={"by": current_user.email},
            )
        )
        await db.commit()
        ops.apply_value("orchestrator", body.orchestrator)
    return _status()


@router.get("/replays/days")
async def orchestrator_replay_days(
    _current_user: User = Depends(require_role),
) -> list[RecordedDayResponse]:
    return [RecordedDayResponse(**d) for d in recorded_days()]


@router.post("/replays")
async def orchestrator_replay(
    body: OrchestratorReplayRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> OrchestratorReplayResponse:
    """Plays a recorded session through the loop, minute by minute. Places nothing."""
    store = store_for(body.day)
    if store is None:
        raise HTTPException(status_code=404, detail=f"No recorded session for {body.day}.")
    result = await replay_day(
        session_factory, store, body.day, watch_count=body.watch_count, overrides=body.overrides()
    )
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="orchestrator.replayed",
        entity_type="orchestrator_replay",
        entity_id=result["run_id"],
        details={
            "day": result["day"],
            "decisions": result["decisions"],
            "overrides": result["overrides"],
        },
    )
    await db.commit()
    return OrchestratorReplayResponse(**result)


MAX_LANES = 20


@router.get("/lanes")
async def orchestrator_lanes(
    symbols: str = Query(min_length=1, max_length=600),
    day: date | None = None,
    _current_user: User = Depends(require_role),
) -> LanesResponse:
    """Each symbol's 5-minute bars and opening range: today's from the minute Screener so far, or a
    recorded day's whole session (for a replay on the Today screen)."""
    today = _now().date()
    wanted = [s.strip().upper() for s in symbols.split(",") if s.strip()][:MAX_LANES]
    source: BarSource
    if day is None or day == today:
        day, now, source = today, _now(), LiveScreenerSource()
    else:
        store = store_for(day)
        if store is None:
            raise HTTPException(status_code=404, detail=f"No recorded session for {day}.")
        source, now = store, datetime.combine(day, time(18, 0))
    range_end = datetime.combine(day, NSE.opens) + timedelta(minutes=OR_MINUTES)
    lanes = []
    for symbol in wanted:
        five = aggregate(source.minute_bars(day, symbol, now), NSE)
        first = [b for b in five if b.start < range_end]
        complete = len(first) == OR_MINUTES // NSE.bar_minutes and now >= range_end
        lanes.append(
            LaneResponse(
                symbol=symbol,
                opening_range=[min(b.low for b in first), max(b.high for b in first)]
                if complete
                else None,
                bars=[[f"{b.start:%H:%M}", b.open, b.high, b.low, b.close] for b in five],
            )
        )
    return LanesResponse(day=day.isoformat(), source=source.name, lanes=lanes)


# ---- live mode's orders (Phase 7)


def _live_order(t: object) -> LiveOrderResponse:
    from src.models.orchestrator_live_order import OrchestratorLiveOrder

    assert isinstance(t, OrchestratorLiveOrder)

    def iso(x: datetime | None) -> str | None:
        return x.isoformat() if x else None

    return LiveOrderResponse(
        id=str(t.id), day=t.day.isoformat(), kind=t.kind,
        trade_id=str(t.trade_id) if t.trade_id else None, symbol=t.symbol, side=t.side,
        quantity=t.quantity, product=t.product, phrase=t.phrase, status=t.status,
        autonomous=t.autonomous, words=t.words, plan=t.plan, created_at=t.created_at.isoformat(),
        expires_at=iso(t.expires_at), decided_by=t.decided_by, decided_at=iso(t.decided_at),
        broker_name=t.broker_name, broker_order_id=t.broker_order_id, quote_price=t.quote_price,
        fill_price=t.fill_price, filled_quantity=t.filled_quantity, reason=t.reason,
    )  # fmt: skip


@router.get("/live-orders")
async def list_live_orders(
    day: date | None = Query(default=None),
    _user: User = Depends(require_role),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> list[LiveOrderResponse]:
    """A day's live order tickets (today by default), oldest first."""
    rows = await live.tickets_for(session_factory, day or _now().date())
    return [_live_order(t) for t in rows]


async def _decide(
    factory: async_sessionmaker[AsyncSession],
    ticket_id: uuid.UUID,
    user: User,
    *,
    approve: bool,
    words: str,
) -> object:
    try:
        async with factory() as db:
            ticket = await live.decide(
                db, ticket_id, actor=user.email, approve=approve, words=words
            )
    except live.TicketRefused as exc:
        raise HTTPException(status_code=exc.status, detail=exc.reason) from exc
    if approve:
        ticket = await live.submit(factory, ticket.id, live_adapter_factory())
    return ticket


@router.post("/live-orders/{ticket_id}/approve")
async def approve_live_order(
    ticket_id: uuid.UUID,
    body: LiveOrderDecisionRequest,
    user: User = Depends(require_role),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> LiveOrderResponse:
    """A yes to a waiting live entry, naming it: its exact words. Sent to the broker at once; the
    answer says whether it went (`submitted`) or why not (`failed`, with its reason)."""
    return _live_order(
        await _decide(session_factory, ticket_id, user, approve=True, words=body.words)
    )


@router.post("/live-orders/{ticket_id}/decline")
async def decline_live_order(
    ticket_id: uuid.UUID,
    user: User = Depends(require_role),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> LiveOrderResponse:
    """A no to a waiting live entry: it is never sent."""
    return _live_order(await _decide(session_factory, ticket_id, user, approve=False, words=""))


# ---- the go-live gate (one pipeline, stage B)


@router.get("/go-live")
async def go_live_readiness(
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role),
) -> dict[str, Any]:
    """Whether "Trade on" may be set to live: the gate's evidence and checks, and the sign-off."""
    from src.orchestrator import go_live

    found, result = await go_live.readiness(db)
    sign_off = await go_live.latest_sign_off(db)
    body = go_live.as_dict(found, result)
    body["sign_off"] = (
        None
        if sign_off is None
        else {
            "id": str(sign_off.id), "status": sign_off.status.value,
            "requested_at": _ist(sign_off.created_at), "decided_at": _ist(sign_off.decided_at),
            "problem": go_live.sign_off_problem(sign_off, datetime.now(UTC)),
        }
    )  # fmt: skip
    body["live_allowed"] = not await go_live.live_refused(db)
    body["capital_set"] = bool(get_settings().live_starting_capital)
    body["second_person"] = get_settings().second_person == "on"
    return body


@router.post("/go-live/sign-off", status_code=201)
async def request_go_live_sign_off(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role),
) -> dict[str, Any]:
    """Asks for the go-live sign-off, when the gate passes. Another administrator or risk manager
    approves it on System > Go live, or the same one while "Ask a second person" is off."""
    from src.orchestrator import go_live

    try:
        request = await go_live.request_sign_off(db, requested_by=str(user.id))
    except go_live.SignOffRefused as exc:
        raise HTTPException(status_code=exc.status, detail=exc.reason) from exc
    await write_audit_entry(
        db, actor=user.email, action="orchestrator.go_live_sign_off_requested",
        entity_type="approval_request", entity_id=str(request.id),
        details={"reason": request.reason},
    )  # fmt: skip
    await db.commit()
    return {"id": str(request.id), "status": request.status.value, "reason": request.reason}


# ---- the agents' work (one pipeline, stage C)


@router.get("/agents")
async def agents_work(
    day: date | None = None,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(require_role),
) -> list[dict[str, Any]]:
    """Each agent's work on a day (today by default), from the decision log: how many decisions,
    the steps, and the latest with its words. Replays are not counted."""
    from sqlalchemy import func as sa_func

    chosen = day or _now().date()
    counts = (
        await db.execute(
            select(OrchestratorDecision.agent, OrchestratorDecision.step, sa_func.count())
            .where(
                OrchestratorDecision.day == chosen,
                OrchestratorDecision.mode != "replay",
                OrchestratorDecision.agent.is_not(None),
            )
            .group_by(OrchestratorDecision.agent, OrchestratorDecision.step)
        )
    ).all()
    work: dict[str, dict[str, Any]] = {}
    for agent, step, n in counts:
        entry = work.setdefault(str(agent), {"agent": agent, "decisions": 0, "steps": {}})
        entry["decisions"] += n
        entry["steps"][step] = n
    for agent, entry in work.items():
        last = (
            await db.execute(
                select(OrchestratorDecision)
                .where(
                    OrchestratorDecision.day == chosen,
                    OrchestratorDecision.mode != "replay",
                    OrchestratorDecision.agent == agent,
                )
                .order_by(OrchestratorDecision.at.desc())
                .limit(1)
            )
        ).scalar_one()
        entry["last_at"] = _ist(last.at)
        entry["last"] = last.reason
        entry["symbol"] = last.symbol
    return sorted(work.values(), key=lambda e: -e["decisions"])
