"""The F&O universe (src.data.fo_universe): read by everyone, changed by a System Administrator.

GET /market-data/fo-universe lists the underlyings, their lot sizes and sectors, where each came
from and when, the cross-check's verdict, and says in words when nothing is loaded. An
administrator can upload either source file (when downloading is off, or NSE's site will not
answer) or refresh from the sources now; both are audited.
"""

from collections.abc import AsyncIterator
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.api.schemas import (
    FoCrossCheckResponse,
    FoListChangeResponse,
    FoLotChangeResponse,
    FoUnderlyingResponse,
    FoUniverseChangeResponse,
    FoUniverseFileRequest,
    FoUniverseResponse,
)
from src.audit.service import write_audit_entry
from src.core.config import get_settings
from src.core.db import get_db, get_session_factory
from src.core.rbac import Role, register_policy, require_role
from src.data.fo_universe import (
    PIPELINE_LIST,
    PIPELINE_SECTORS,
    NseUniverseSources,
    UniverseFormatError,
    UniverseSources,
    load_lot_file,
    load_sector_file,
    refresh_universe,
    unclassified_stocks,
)
from src.engine.paper_trading.market_hours import IST
from src.models.fo_underlying import FoUnderlying
from src.models.market_data_provenance import MarketDataProvenance
from src.models.user import User
from src.orchestration.fo_universe_job import connected_cross_check, credit_refresh

router = APIRouter(tags=["fo-universe"])

register_policy("GET", "/api/v1/market-data/fo-universe", roles=list(Role))
register_policy(
    "POST", "/api/v1/settings/fo-universe/files/{kind}", roles=[Role.SYSTEM_ADMINISTRATOR]
)
register_policy("POST", "/api/v1/settings/fo-universe/refresh", roles=[Role.SYSTEM_ADMINISTRATOR])

FileKind = Literal["lots", "sectors"]
_RUNS_LOOKED_AT = 400  # about a year of daily refreshes


async def get_universe_sources() -> AsyncIterator[UniverseSources]:
    """The downloads a refresh reads; tests put fixed files in their place."""
    sources = NseUniverseSources()
    try:
        yield sources
    finally:
        await sources.__aexit__(None, None, None)


async def _latest(
    db: AsyncSession, pipeline: str, status_: str | None = None
) -> MarketDataProvenance | None:
    query = select(MarketDataProvenance).where(MarketDataProvenance.pipeline == pipeline)
    if status_ is not None:
        query = query.where(MarketDataProvenance.status == status_)
    return (
        await db.execute(query.order_by(MarketDataProvenance.completed_at.desc()).limit(1))
    ).scalar_one_or_none()


def _stamp(moment: datetime | None) -> str | None:
    return moment.astimezone(IST).isoformat() if moment is not None else None


async def _state(db: AsyncSession, pipeline: str) -> tuple[MarketDataProvenance | None, str | None]:
    """The newest good run, and the error of a failed run newer than it."""
    good = await _latest(db, pipeline, "success")
    newest = await _latest(db, pipeline)
    error = None
    if (
        newest is not None
        and newest.status == "failed"
        and (good is None or newest.completed_at >= good.completed_at)
    ):
        error = newest.error_message or "the last attempt failed"
    return good, error


async def _last_change(db: AsyncSession) -> FoListChangeResponse | None:
    """What the last refresh that changed the list did. The first load is not a change."""
    runs = await db.execute(
        select(MarketDataProvenance)
        .where(
            MarketDataProvenance.pipeline == PIPELINE_LIST, MarketDataProvenance.status == "success"
        )
        .order_by(MarketDataProvenance.completed_at.desc())
        .limit(_RUNS_LOOKED_AT)
    )
    for run in runs.scalars():
        details = run.details or {}
        added, dropped = details.get("added") or [], details.get("dropped") or []
        lots = details.get("lots") or []
        first_load = len(added) == run.rows_ingested
        if (added or dropped or lots) and not first_load:
            return FoListChangeResponse(
                at=run.completed_at.astimezone(IST).isoformat(),
                added=added,
                dropped=dropped,
                lots=[FoLotChangeResponse(**lot) for lot in lots],
            )
    return None


@router.get("/market-data/fo-universe")
async def get_fo_universe(
    _current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> FoUniverseResponse:
    rows = (
        (
            await db.execute(
                select(FoUnderlying)
                .where(FoUnderlying.listed)
                .order_by(FoUnderlying.kind, FoUnderlying.symbol)
            )
        )
        .scalars()
        .all()
    )
    fetch = get_settings().fo_universe_fetch
    listing, list_error = await _state(db, PIPELINE_LIST)
    sectors, sectors_error = await _state(db, PIPELINE_SECTORS)
    cross = (listing.details or {}).get("cross_check") if listing is not None else None

    notice = None
    if not rows:
        notice = "The F&O list is not loaded yet. " + (
            "It is downloaded from NSE each morning before the open, or an administrator can "
            "check it now in Settings > F&O stocks."
            if fetch == "on"
            else "Downloading is off: an administrator uploads NSE's fo_mktlots.csv in "
            "Settings > F&O stocks."
        )
    elif list_error is not None:
        notice = f"The last refresh failed ({list_error}); the list shown is from the one before."

    return FoUniverseResponse(
        loaded=bool(rows),
        notice=notice,
        fetch=fetch,
        list_source=listing.source if listing is not None else None,
        list_as_of=_stamp(listing.completed_at) if listing is not None else None,
        list_error=list_error,
        sectors_source=sectors.source if sectors is not None else None,
        sectors_as_of=_stamp(sectors.completed_at) if sectors is not None else None,
        sectors_error=sectors_error,
        indices=sum(1 for r in rows if r.kind == "index"),
        stocks=sum(1 for r in rows if r.kind == "stock"),
        unclassified=await unclassified_stocks(db),
        cross_check=FoCrossCheckResponse(**cross) if isinstance(cross, dict) else None,
        last_change=await _last_change(db),
        underlyings=[
            FoUnderlyingResponse(
                symbol=r.symbol,
                kind=r.kind,
                name=r.name,
                lot_size=r.lot_size,
                lot_month=r.lot_month,
                sector=r.sector,
                sector_source=r.sector_source,
                sector_as_of=r.sector_as_of.isoformat() if r.sector_as_of else None,
                first_seen=r.first_seen.isoformat(),
                last_seen=r.last_seen.isoformat(),
            )
            for r in rows
        ],
    )


@router.post("/settings/fo-universe/files/{kind}")
async def upload_fo_universe_file(
    kind: FileKind,
    body: FoUniverseFileRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> FoUniverseChangeResponse:
    """Loads NSE's fo_mktlots.csv (`lots`) or NSE Indices' constituents CSV (`sectors`) as uploaded.
    A file laid out differently is refused with the reason, and nothing changes."""
    today = datetime.now(IST).date()
    source = f"uploaded by {current_user.email}"[:120]
    if kind == "sectors" and not (await db.execute(select(FoUnderlying.symbol).limit(1))).first():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Load the F&O list (NSE's fo_mktlots.csv) first: sectors are given to its stocks."
            ),
        )
    try:
        if kind == "lots":
            _listed, change = await load_lot_file(db, body.content, today=today, source=source)
            result = FoUniverseChangeResponse(
                indices=change.indices,
                stocks=change.stocks,
                added=change.added,
                dropped=change.dropped,
                unclassified=await unclassified_stocks(db),
                problems=[],
            )
        else:
            sectors = await load_sector_file(db, body.content, today=today, source=source)
            stocks = await db.execute(select(FoUnderlying.kind).where(FoUnderlying.listed))
            kinds = list(stocks.scalars().all())
            result = FoUniverseChangeResponse(
                indices=kinds.count("index"),
                stocks=kinds.count("stock"),
                added=[],
                dropped=[],
                unclassified=sectors.unclassified,
                problems=[],
            )
    except UniverseFormatError as exc:
        await db.commit()  # the failed run is recorded
        raise HTTPException(status_code=422, detail=f"The file was not loaded: {exc}.") from None
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="fo_universe.file_uploaded",
        entity_type="fo_universe",
        entity_id=kind,
        details={
            "indices": result.indices,
            "stocks": result.stocks,
            "added": result.added,
            "dropped": result.dropped,
            "unclassified": len(result.unclassified),
        },
    )
    await db.commit()
    return result


@router.post("/settings/fo-universe/refresh")
async def refresh_fo_universe(
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
    sources: UniverseSources = Depends(get_universe_sources),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> FoUniverseChangeResponse:
    """Downloads NSE's files now instead of waiting for the morning run."""
    if get_settings().fo_universe_fetch != "on":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Downloading the F&O list is switched off on this page; switch it on, or upload "
            "the files instead.",
        )
    check, check_name = connected_cross_check()
    outcome = await refresh_universe(
        db,
        sources=sources,
        cross_check_source=check,
        cross_check_name=check_name,
        today=datetime.now(IST).date(),
    )
    await credit_refresh(session_factory, outcome)
    change = outcome.change
    result = FoUniverseChangeResponse(
        indices=change.indices if change else 0,
        stocks=change.stocks if change else 0,
        added=change.added if change else [],
        dropped=change.dropped if change else [],
        unclassified=await unclassified_stocks(db),
        problems=outcome.problems,
    )
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="fo_universe.refreshed",
        entity_type="fo_universe",
        entity_id="refresh",
        details={
            "listed": outcome.listed,
            "added": result.added,
            "dropped": result.dropped,
            "problems": outcome.problems,
        },
    )
    await db.commit()
    return result
