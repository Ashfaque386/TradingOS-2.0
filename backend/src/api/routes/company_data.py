"""Company results, valuation and the macro calendar (gap G28), for the console.

- Market Analysis > Fundamentals reads the quarters held for a share and its valuation
  (src/data/fundamentals.py), and which subscribed shares have any.
- Market Analysis > Macro and Settings > Macro calendar read the calendar and the newest released
  figures (src/data/macro.py). A System Administrator adds and removes the upcoming dates that
  RBI and MOSPI do not publish in a readable form; each change is in the audit log.
"""

import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.schemas import (
    AddMacroEventRequest,
    CompanyFundamentalsResponse,
    FetchStatusResponse,
    FundamentalsCoverageEntry,
    FundamentalsCoverageResponse,
    MacroCalendarResponse,
    MacroEventResponse,
    MacroIndicatorResponse,
    QuarterResponse,
    ValuationResponse,
)
from src.audit.service import write_audit_entry
from src.core.config import get_settings
from src.core.db import get_db
from src.core.rbac import Role, register_policy, require_role
from src.data.fundamentals import quarters_for, valuation_for
from src.data.macro import MacroEventError, add_event, calendar, indicator_summary, remove_event
from src.engine.paper_trading.market_hours import IST
from src.models.company_fundamentals import CompanyFundamentals
from src.models.live_trading_subscription import LiveTradingSubscription
from src.models.macro import MacroEvent
from src.models.market_data_provenance import MarketDataProvenance
from src.models.paper_trading_subscription import PaperTradingSubscription
from src.models.user import User

router = APIRouter(tags=["company-data"])

register_policy("GET", "/api/v1/market-data/fundamentals", roles=list(Role))
register_policy("GET", "/api/v1/market-data/fundamentals/{symbol}", roles=list(Role))
register_policy("GET", "/api/v1/market-data/macro", roles=list(Role))
register_policy("POST", "/api/v1/settings/macro-events", roles=[Role.SYSTEM_ADMINISTRATOR])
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
    """The shares with a paper or live subscription, and the quarters held for each."""
    subscribed = {
        row[0]
        for model in (PaperTradingSubscription, LiveTradingSubscription)
        for row in (await db.execute(select(model.symbol).distinct())).all()
    }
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
    )


@router.post("/settings/macro-events", status_code=status.HTTP_201_CREATED)
async def add_macro_event(
    body: AddMacroEventRequest,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> MacroEventResponse:
    """Adds an upcoming macro date (an MPC meeting, a CPI, IIP or GDP release)."""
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


@router.delete("/settings/macro-events/{event_id}")
async def remove_macro_event(
    event_id: uuid.UUID,
    current_user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> MacroEventResponse:
    """Removes a date entered in Settings. One read from RBI cannot be removed: it would come
    back at the next fetch."""
    event = await remove_event(db, event_id)
    if event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="no date entered in Settings has that id",
        )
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
