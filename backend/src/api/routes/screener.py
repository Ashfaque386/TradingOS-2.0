"""The minute Screener's read-only API (src.orchestration.screener_minute): every role may read it,
nothing here changes anything, and nothing here calls a broker. Analytics, not investment advice:
every response carries the disclaimer.

- GET /screener/status: what the Screener is doing, or in words why it computes nothing (switched
  off, no broker, an expired token, market closed).
- GET /screener/board: the latest bullish and bearish boards, with each row's components and the
  stocks on neither board with the reason.
- GET /screener/overview: the market map, breadth and sectors of the latest board.
- GET /screener/symbol/{symbol}: one stock's bars, order blocks, structure, liquidity, levels and
  score: today's session while one is screened, else the last kept session.
- GET /screener/feed-quality: for the last kept sessions, how the bars built during the session
  compared with the official candles (`bar_check`), and how many samples each feed gave.

With nothing ever screened, the boards are empty and `live` is false: no price is ever made up.
"""

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.schemas import (
    ScreenerBoardResponse,
    ScreenerFeedQualityResponse,
    ScreenerOverviewResponse,
    ScreenerStatusResponse,
    ScreenerSymbolResponse,
)
from src.core.db import get_db
from src.core.rbac import Role, register_policy, require_role
from src.core.redis_client import get_redis
from src.models.fo_underlying import FoUnderlying
from src.models.user import User
from src.orchestration.screener_minute import (
    DISCLAIMER,
    current_status,
    get_minute_screener,
    latest_snapshot,
    symbol_detail,
)

router = APIRouter(prefix="/screener", tags=["screener"])

for _path in ("status", "board", "overview", "symbol/{symbol}", "feed-quality"):
    register_policy("GET", f"/api/v1/screener/{_path}", roles=list(Role))


def _status() -> ScreenerStatusResponse:
    from dataclasses import asdict

    return ScreenerStatusResponse(**asdict(current_status()), disclaimer=DISCLAIMER)


def _is_live(snapshot: dict[str, Any] | None) -> bool:
    screener = get_minute_screener()
    return (
        snapshot is not None
        and screener.status.state == "running"
        and snapshot.get("day") == (screener.day.isoformat() if screener.day else None)
        and not snapshot.get("final", False)
    )


@router.get("/status", response_model=ScreenerStatusResponse)
async def screener_status(_user: User = Depends(require_role)) -> ScreenerStatusResponse:
    return _status()


@router.get("/feed-quality", response_model=ScreenerFeedQualityResponse)
async def screener_feed_quality(_user: User = Depends(require_role)) -> ScreenerFeedQualityResponse:
    # Session files are large (every stock's minute bars): read off the event loop.
    sessions = await asyncio.to_thread(get_minute_screener().store.feed_checks)
    return ScreenerFeedQualityResponse.model_validate(
        {"sessions": sessions, "disclaimer": DISCLAIMER}
    )


@router.get("/board", response_model=ScreenerBoardResponse)
async def screener_board(
    _user: User = Depends(require_role), redis: Redis = Depends(get_redis)
) -> ScreenerBoardResponse:
    snap = await latest_snapshot(redis) or {}
    return ScreenerBoardResponse(
        status=_status(),
        live=_is_live(snap or None),
        as_of=snap.get("as_of"),
        day=snap.get("day"),
        session=snap.get("session"),
        final=bool(snap.get("final", False)),
        universe=snap.get("universe", 0),
        stale=snap.get("stale", 0),
        partial_data=snap.get("partial_data", False),
        baselines_ready=snap.get("baselines_ready", False),
        bullish=snap.get("bullish", []),
        bearish=snap.get("bearish", []),
        off_board=snap.get("off_board", {}),
        disclaimer=DISCLAIMER,
    )


@router.get("/overview", response_model=ScreenerOverviewResponse)
async def screener_overview(
    _user: User = Depends(require_role), redis: Redis = Depends(get_redis)
) -> ScreenerOverviewResponse:
    snap = await latest_snapshot(redis) or {}
    overview = snap.get("overview", {})
    sectors = overview.get("sectors", {})
    return ScreenerOverviewResponse(
        status=_status(),
        live=_is_live(snap or None),
        as_of=snap.get("as_of"),
        day=snap.get("day"),
        points=overview.get("points", []),
        breadth=overview.get("breadth", {"advancers": 0, "decliners": 0, "unchanged": 0}),
        sectors=sectors.get("rows", []),
        leading=sectors.get("leading", []),
        lagging=sectors.get("lagging", []),
        disclaimer=DISCLAIMER,
    )


@router.get("/symbol/{symbol}", response_model=ScreenerSymbolResponse)
async def screener_symbol(
    symbol: str,
    _user: User = Depends(require_role),
    db: AsyncSession = Depends(get_db),
) -> ScreenerSymbolResponse:
    symbol = symbol.strip().upper()
    listed = (
        await db.execute(
            select(FoUnderlying.symbol).where(
                FoUnderlying.symbol == symbol, FoUnderlying.listed, FoUnderlying.kind == "stock"
            )
        )
    ).scalar_one_or_none()
    if listed is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{symbol} is not a stock in the F&O universe (Settings > F&O universe).",
        )
    detail, source = symbol_detail(symbol)
    if detail is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=source)
    return ScreenerSymbolResponse(status=_status(), source=source, disclaimer=DISCLAIMER, **detail)
