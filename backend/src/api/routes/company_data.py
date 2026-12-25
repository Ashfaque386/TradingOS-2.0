"""Company results, valuation and the macro calendar (gap G28), for the console.

- Markets > Stock reads the quarters held for a share and its valuation
  (src/data/fundamentals.py), and which subscribed shares have any.
- Settings > Economic calendar and System > Data read the calendar and the newest released figures
  (src/data/macro.py). The coming dates are read from RBI and MOSPI every day
  (src/data/macro_dates.py); a System Administrator can check now, and add, change or remove one.
  Each change is in the audit log.
"""

import uuid
from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.api.schemas import (
    AddMacroEventRequest,
    CalendarChangeResponse,
    CalendarCheckResponse,
    CompanyFundamentalsResponse,
    FetchStatusResponse,
    FundamentalsCoverageEntry,
    FundamentalsCoverageResponse,
    LeftOutMacroEventResponse,
    MacroCalendarResponse,
    MacroEventResponse,
    MacroIndicatorResponse,
    QuarterResponse,
    ValuationResponse,
)
from src.audit.service import write_audit_entry
from src.core.config import get_settings
from src.core.db import get_db, get_session_factory
from src.core.rbac import Role, register_policy, require_role
from src.data.calendar_sources import CalendarSources
from src.data.fundamentals import quarters_for, valuation_for
from src.data.macro import (
    MacroEventError,
    add_event,
    calendar,
    change_event,
    exclusions,
    indicator_summary,
    remove_event,
)
from src.data.macro_dates import DateSources
from src.engine.paper_trading.market_hours import IST
from src.models.company_fundamentals import CompanyFundamentals
from src.models.macro import MacroEvent
from src.models.market_data_provenance import MarketDataProvenance
from src.models.user import User
from src.orchestration.calendar_jobs import check_economic_dates, dates_in_words

router = APIRouter(tags=["company-data"])

register_policy("GET", "/api/v1/market-data/fundamentals", roles=list(Role))
register_policy("GET", "/api/v1/market-data/fundamentals/{symbol}", roles=list(Role))
register_policy("GET", "/api/v1/market-data/macro", roles=list(Role))
register_policy("POST", "/api/v1/settings/macro-events", roles=[Role.SYSTEM_ADMINISTRATOR])
register_policy("POST", "/api/v1/settings/macro-events/check", roles=[Role.SYSTEM_ADMINISTRATOR])
register_policy(
    "PUT", "/api/v1/settings/macro-events/{event_id}", roles=[Role.SYSTEM_ADMINISTRATOR]
)
register_policy(
    "DELETE", "/api/v1/settings/macro-events/{event_id}", roles=[Role.SYSTEM_ADMINISTRATOR]
)

MACRO_DAYS_BACK = 120
MACRO_DAYS_AHEAD = 366


def _text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, date | datetime):
        return value.isoformat()
    return format(value, "f") if hasattr(value, "as_tuple") else str(value)


async def _fetch_status(db: AsyncSession, pipeline: str) -> FetchStatusResponse:
    row = (
        await db.execute(
            select(MarketDataProvenance)
            .where(MarketDataProvenance.pipeline == pipeline)
            .order_by(MarketDataProvenance.completed_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return FetchStatusResponse(
        pipeline=pipeline,
        status=row.status if row else None,
        completed_at=_text(row.completed_at) if row else None,
        failed=list((row.details or {}).get("failed", [])) if row else [],
        error=row.error_message if row else None,
    )


@router.get("/market-data/fundamentals")
async def fundamentals_coverage(
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role),
) -> FundamentalsCoverageResponse:
    """The shares the playbooks traded in the last 30 days, and those with quarters held, with the
    quarters held for each."""
    from src.orchestrator.trading import recent_symbols

    subscribed = set(await recent_symbols(db))
    held = {
        symbol: (count, newest)
        for symbol, count, newest in (
            await db.execute(
                select(
                    CompanyFundamentals.symbol,
                    func.count(func.distinct(CompanyFundamentals.period_end)),
                    func.max(CompanyFundamentals.period_end),
                ).group_by(CompanyFundamentals.symbol)
            )
        ).all()
    }
    return FundamentalsCoverageResponse(
        symbols=[
            FundamentalsCoverageEntry(
                symbol=symbol,
                quarters=held.get(symbol, (0, None))[0],
                newest_quarter=_text(held.get(symbol, (0, None))[1]),
            )
            for symbol in sorted(subscribed | set(held))
        ],
        fetch=await _fetch_status(db, "fundamentals"),
    )


@router.get("/market-data/fundamentals/{symbol}")
async def company_fundamentals(
    symbol: str,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role),
) -> CompanyFundamentalsResponse:
    symbol = symbol.strip().upper()
    if not symbol or len(symbol) > 32:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="bad symbol")
    quarters = await quarters_for(db, symbol)
    valuation = await valuation_for(db, symbol, lake_root=Path(get_settings().data_lake_path))
    return CompanyFundamentalsResponse(
        symbol=symbol,
        quarters=[
            QuarterResponse(
                period_start=q.period_start.isoformat(),
                period_end=q.period_end.isoformat(),
                consolidated=q.consolidated,
                revenue=_text(q.revenue),
                revenue_basis=q.revenue_basis,
                net_profit=_text(q.net_profit),
                eps_basic=_text(q.eps_basic),
                audited=q.audited,
                filed_at=_text(q.filed_at),
                filing_url=q.filing_url,
            )
            for q in quarters
        ],
        valuation=ValuationResponse(
            close=_text(valuation.close),
            close_date=_text(valuation.close_date),
            trailing_eps=_text(valuation.trailing_eps),
            eps_quarters=[d.isoformat() for d in valuation.eps_quarters],
            pe=_text(valuation.pe),
            earnings_yield_pct=_text(valuation.earnings_yield_pct),
            gap=valuation.gap,
            note=valuation.note,
        ),
    )


def _event_response(event: MacroEvent, today: date) -> MacroEventResponse:
    return MacroEventResponse(
        id=event.id,
        day=event.day.isoformat(),
        kind=event.kind,
        title=event.title,
        source=event.source,
        source_url=event.source_url,
        added_by=event.added_by,
        upcoming=event.day >= today,
    )


@router.get("/market-data/macro")
async def macro_calendar(
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role),
) -> MacroCalendarResponse:
    today = datetime.now(IST).date()
    events = await calendar(
        db,
        start=today - timedelta(days=MACRO_DAYS_BACK),
        end=today + timedelta(days=MACRO_DAYS_AHEAD),
    )
    return MacroCalendarResponse(
        events=[_event_response(e, today) for e in events],
        indicators=[
            MacroIndicatorResponse(
                indicator=i.indicator,
                month=i.period.strftime("%Y-%m"),
                value_pct=format(i.value, "f"),
                base_year=i.base_year,
                stale=i.stale,
            )
            for i in await indicator_summary(db, today)
        ],
        fetch=await _fetch_status(db, "macro_data"),
        dates=await _fetch_status(db, "macro_dates"),
        enabled=get_settings().company_data_fetch == "on",
        left_out=[
            LeftOutMacroEventResponse(
                day=day.isoformat(),
                kind=kind,
                title=row.name,
                source=row.source,
                removed_by=row.removed_by,
            )
            for (day, kind), row in (await exclusions(db)).items()
            if day >= today
        ],
    )


async def get_date_sources() -> AsyncIterator[DateSources]:
    """RBI's and MOSPI's sites, asked quickly because somebody is waiting; tests put saved answers
    here."""
    async with CalendarSources(timeout_seconds=20.0, tries=2, pause_seconds=2.0) as sources:
        yield sources


@router.post("/settings/macro-events/check")
async def check_macro_events(
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
    sources: DateSources = Depends(get_date_sources),
) -> CalendarCheckResponse:
    """Reads RBI's and MOSPI's coming dates now instead of waiting for the morning."""
    outcome = await check_economic_dates(db, sources, session_factory=session_factory)
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="macro_event.checked",
        entity_type="macro_event",
        entity_id="check",
        details={"changes": len(outcome.changes), "problems": list(outcome.failed.values())},
    )
    await db.commit()
    return CalendarCheckResponse(
        ok=not outcome.failed,
        summary=dates_in_words(outcome),
        changes=[CalendarChangeResponse(**c) for c in outcome.changes],
    )


@router.post("/settings/macro-events", status_code=status.HTTP_201_CREATED)
async def add_macro_event(
    body: AddMacroEventRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> MacroEventResponse:
    """Adds an economic date (an MPC meeting, a CPI, IIP or GDP release, anything else), or puts
    back one that was removed."""
    try:
        event = await add_event(
            db, day=body.day, kind=body.kind, title=body.title, added_by=current_user.email
        )
    except MacroEventError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="macro_event.added",
        entity_type="macro_event",
        entity_id=str(event.id),
        details={"day": event.day.isoformat(), "kind": event.kind, "title": event.title},
    )
    await db.commit()
    return _event_response(event, datetime.now(IST).date())


@router.put("/settings/macro-events/{event_id}")
async def change_macro_event(
    event_id: uuid.UUID,
    body: AddMacroEventRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> MacroEventResponse:
    """Changes a date. The daily check leaves it alone from then on."""
    try:
        event = await change_event(
            db,
            event_id,
            day=body.day,
            kind=body.kind,
            title=body.title,
            changed_by=current_user.email,
        )
    except MacroEventError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no such date")
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="macro_event.changed",
        entity_type="macro_event",
        entity_id=str(event.id),
        details={"day": event.day.isoformat(), "kind": event.kind, "title": event.title},
    )
    await db.commit()
    return _event_response(event, datetime.now(IST).date())


@router.delete("/settings/macro-events/{event_id}")
async def remove_macro_event(
    event_id: uuid.UUID,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> MacroEventResponse:
    """Removes a date. One read from RBI or MOSPI stays removed: the daily check does not bring it
    back."""
    event = await remove_event(db, event_id, removed_by=current_user.email)
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no such date")
    await write_audit_entry(
        db,
        actor=current_user.email,
        action="macro_event.removed",
        entity_type="macro_event",
        entity_id=str(event.id),
        details={"day": event.day.isoformat(), "kind": event.kind, "title": event.title},
    )
    await db.commit()
    return _event_response(event, datetime.now(IST).date())
