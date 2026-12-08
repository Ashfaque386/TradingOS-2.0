"""Screener > Journal and the Screener's watchlist (src.orchestration.screener_journal,
src.models.screener_journal).

- /screener/journal: the trades the operator writes down, each linked to where the stock stood on
  the Screener's board at the entry time. Every role reads; a System Administrator, Portfolio
  Manager or Risk Manager adds, changes and removes. The read-only auditor only reads.
- /screener/watchlist: the stocks whose order blocks raise a `scanner` alert when the price
  reaches one (src.orchestration.screener_alerts). Same roles.

Every change is written to the audit log with what it was before. Analytics only: nothing here
places, reads or changes an order.
"""

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.paging import set_total_count
from src.api.schemas import (
    AddScreenerWatchRequest,
    JournalBoardContextResponse,
    JournalChargeEstimateResponse,
    JournalEntryRequest,
    JournalEntryResponse,
    ScreenerWatchResponse,
)
from src.audit.service import write_audit_entry
from src.core.db import get_db
from src.core.rbac import Role, register_policy, require_role
from src.engine.backtest.friction import FrictionModel
from src.models.fo_underlying import FoUnderlying
from src.models.screener_journal import JournalEntry, ScreenerWatch
from src.models.user import User
from src.orchestration import screener_journal as journal
from src.orchestration.screener_minute import ScreenerStore, get_minute_screener

router = APIRouter(prefix="/screener", tags=["screener"])

WRITERS = [Role.SYSTEM_ADMINISTRATOR, Role.PORTFOLIO_MANAGER, Role.RISK_MANAGER]
register_policy("GET", "/api/v1/screener/journal", roles=list(Role))
register_policy("GET", "/api/v1/screener/journal/{entry_id}", roles=list(Role))
register_policy("POST", "/api/v1/screener/journal", roles=WRITERS)
register_policy("PUT", "/api/v1/screener/journal/{entry_id}", roles=WRITERS)
register_policy("DELETE", "/api/v1/screener/journal/{entry_id}", roles=WRITERS)
register_policy("GET", "/api/v1/screener/watchlist", roles=list(Role))
register_policy("POST", "/api/v1/screener/watchlist", roles=WRITERS)
register_policy("DELETE", "/api/v1/screener/watchlist/{symbol}", roles=WRITERS)


def _store() -> ScreenerStore:
    return get_minute_screener().store


def _fields(body: JournalEntryRequest) -> journal.EntryFields:
    return journal.EntryFields(
        symbol=body.symbol,
        side=body.side,
        quantity=body.quantity,
        entered_at=body.entered_at,
        entry_price=body.entry_price,
        exited_at=body.exited_at,
        exit_price=body.exit_price,
        tags=body.tags,
        notes=body.notes,
        instrument=body.instrument,
        actual_charges=body.actual_charges,
    )


def _response(entry: JournalEntry, kind: str | None, model: FrictionModel) -> JournalEntryResponse:
    context = entry.screener_context
    gross = journal.gross_pnl(entry.side, entry.quantity, entry.entry_price, entry.exit_price)
    estimate, estimate_note = journal.estimate_charges(
        instrument=entry.instrument,
        side=entry.side,
        quantity=entry.quantity,
        entered_at=entry.entered_at,
        entry_price=entry.entry_price,
        exited_at=entry.exited_at,
        exit_price=entry.exit_price,
        kind=kind,
        model=model,
    )
    charges, source = journal.charges_in_use(entry.actual_charges, estimate)
    return JournalEntryResponse(
        id=entry.id,
        symbol=entry.symbol,
        side=entry.side,
        instrument=entry.instrument,
        quantity=entry.quantity,
        entered_at=entry.entered_at,
        entry_price=entry.entry_price,
        exited_at=entry.exited_at,
        exit_price=entry.exit_price,
        gross_pnl=gross,
        actual_charges=entry.actual_charges,
        charges_estimate=(
            JournalChargeEstimateResponse(
                basis=estimate.basis, total=estimate.total, **estimate.lines
            )
            if estimate
            else None
        ),
        charges_estimate_note=estimate_note,
        charges=charges,
        charges_source=source,
        net_pnl=journal.net_pnl(gross, charges),
        tags=list(entry.tags),
        notes=entry.notes,
        screener_context=JournalBoardContextResponse(**context) if context else None,
        screener_context_note=entry.screener_context_note,
        created_by=entry.created_by,
        updated_by=entry.updated_by,
        created_at=entry.created_at,
        updated_at=entry.updated_at,
    )


async def _responses(db: AsyncSession, entries: list[JournalEntry]) -> list[JournalEntryResponse]:
    kinds = await journal.kinds_of(db, {e.symbol for e in entries})
    model = journal.configured_cost_model()
    return [_response(e, kinds.get(e.symbol), model) for e in entries]


async def _one(db: AsyncSession, entry: JournalEntry) -> JournalEntryResponse:
    return (await _responses(db, [entry]))[0]


def _refused(exc: journal.JournalRefused) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=str(exc))


@router.get("/journal")
async def list_journal_entries(
    response: Response,
    symbol: str | None = Query(default=None, max_length=32),
    tag: str | None = Query(default=None, max_length=32),
    entered_from: datetime | None = None,
    entered_to: datetime | None = None,
    exited_from: datetime | None = None,
    exited_to: datetime | None = None,
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    _user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> list[JournalEntryResponse]:
    """Newest entry first. `exited_from`/`exited_to` pick the closed trades of a period (the P&L
    calendar asks for a month); the number of matching entries is in X-Total-Count."""
    rows, total = await journal.list_entries(
        db,
        symbol=symbol.strip().upper() if symbol else None,
        tag=tag.strip().lower() if tag else None,
        entered_from=entered_from,
        entered_to=entered_to,
        exited_from=exited_from,
        exited_to=exited_to,
        limit=limit,
        offset=offset,
    )
    set_total_count(response, total)
    return await _responses(db, rows)


@router.get("/journal/{entry_id}")
async def get_journal_entry(
    entry_id: uuid.UUID,
    _user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> JournalEntryResponse:
    try:
        return await _one(db, await journal.get_entry(db, entry_id))
    except journal.JournalRefused as exc:
        raise _refused(exc) from None


@router.post("/journal", status_code=status.HTTP_201_CREATED)
async def add_journal_entry(
    body: JournalEntryRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> JournalEntryResponse:
    try:
        entry = await journal.create_entry(db, _store(), _fields(body), actor=current_user.email)
    except journal.JournalRefused as exc:
        raise _refused(exc) from None
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="journal_entry.created",
        entity_type="journal_entry",
        entity_id=str(entry.id),
        details={"after": journal.describe(entry)},
    )
    await db.commit()
    await db.refresh(entry)
    return await _one(db, entry)


@router.put("/journal/{entry_id}")
async def replace_journal_entry(
    entry_id: uuid.UUID,
    body: JournalEntryRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> JournalEntryResponse:
    try:
        entry, before = await journal.update_entry(
            db, _store(), entry_id, _fields(body), actor=current_user.email
        )
    except journal.JournalRefused as exc:
        raise _refused(exc) from None
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="journal_entry.updated",
        entity_type="journal_entry",
        entity_id=str(entry.id),
        details={"before": before, "after": journal.describe(entry)},
    )
    await db.commit()
    await db.refresh(entry)
    return await _one(db, entry)


@router.delete("/journal/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_journal_entry(
    entry_id: uuid.UUID,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> None:
    try:
        before = await journal.delete_entry(db, entry_id)
    except journal.JournalRefused as exc:
        raise _refused(exc) from None
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="journal_entry.removed",
        entity_type="journal_entry",
        entity_id=str(entry_id),
        details={"before": before},
    )
    await db.commit()


# ---- the watchlist ----


@router.get("/watchlist")
async def list_watched(
    _user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> list[ScreenerWatchResponse]:
    rows = await db.scalars(select(ScreenerWatch).order_by(ScreenerWatch.symbol))
    return [ScreenerWatchResponse.model_validate(r) for r in rows]


@router.post("/watchlist", status_code=status.HTTP_201_CREATED)
async def watch_symbol(
    body: AddScreenerWatchRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> ScreenerWatchResponse:
    """Watches a stock: a `scanner` alert when its price reaches one of its order blocks."""
    known = await db.scalar(select(FoUnderlying.symbol).where(FoUnderlying.symbol == body.symbol))
    if known is None:
        raise HTTPException(422, f"{body.symbol} is not a stock or index in the F&O universe.")
    if await db.get(ScreenerWatch, body.symbol) is not None:
        raise HTTPException(409, f"{body.symbol} is already watched.")
    row = ScreenerWatch(symbol=body.symbol, added_by=current_user.email)
    db.add(row)
    await db.flush()
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="screener_watch.added",
        entity_type="screener_watch",
        entity_id=body.symbol,
        details={},
    )
    await db.commit()
    await db.refresh(row)
    return ScreenerWatchResponse.model_validate(row)


@router.delete("/watchlist/{symbol}", status_code=status.HTTP_204_NO_CONTENT)
async def unwatch_symbol(
    symbol: str,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> None:
    symbol = symbol.strip().upper()
    row = await db.get(ScreenerWatch, symbol)
    if row is None:
        raise HTTPException(404, f"{symbol} is not watched.")
    added_by = row.added_by
    await db.delete(row)
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="screener_watch.removed",
        entity_type="screener_watch",
        entity_id=symbol,
        details={"added_by": added_by},
    )
    await db.commit()
