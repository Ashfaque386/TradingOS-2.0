"""Portfolio API (Phase 24, docs/phase20-old-vs-new-comparison.md items 22
and 23): advisory-only rebalancing recommendations with a human
accept/reject audit trail (item 22, `src.orchestration.portfolio_advisor`),
plus a single cross-broker-ready dashboard rollup (item 23) composing
real paper P&L, real live positions, real active-strategy count, and
real broker margin (when a broker is configured) into one view -- none of
which existed as a single endpoint before this phase.
"""

import asyncio
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import structlog
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.schemas import (
    DecidePortfolioRecommendationRequest,
    PortfolioExposureEntry,
    PortfolioRecommendationResponse,
    PortfolioRiskMetricsResponse,
    PortfolioSummaryResponse,
)
from src.brokers.base import BrokerAdapter, BrokerAuthError, MarginInfo
from src.brokers.factory import build_configured_adapter
from src.core.config import get_settings
from src.core.db import get_db
from src.core.rbac import Role, register_policy, require_role
from src.engine.paper_trading.market_hours import IST
from src.models.orchestrator_trade import OrchestratorTrade
from src.models.portfolio_recommendation import (
    PortfolioRecommendation,
    PortfolioRecommendationStatus,
)
from src.models.user import User
from src.orchestration.portfolio_advisor import (
    decide_recommendation,
    generate_recommendation,
)

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/portfolio", tags=["portfolio"])

# Deciding a recommendation is a portfolio-governance action, same
# SystemAdministrator-retained-for-break-glass posture as approvals.py's
# own _DECIDE_ROLES.
_MANAGE_ROLES = [Role.SYSTEM_ADMINISTRATOR, Role.PORTFOLIO_MANAGER]

register_policy("GET", "/api/v1/portfolio/summary", roles=list(Role))
register_policy("GET", "/api/v1/portfolio/risk-metrics", roles=list(Role))
register_policy("GET", "/api/v1/portfolio/recommendations", roles=list(Role))
register_policy("GET", "/api/v1/portfolio/recommendations/{recommendation_id}", roles=list(Role))
register_policy("POST", "/api/v1/portfolio/recommendations/generate", roles=_MANAGE_ROLES)
register_policy(
    "POST", "/api/v1/portfolio/recommendations/{recommendation_id}/accept", roles=_MANAGE_ROLES
)
register_policy(
    "POST", "/api/v1/portfolio/recommendations/{recommendation_id}/reject", roles=_MANAGE_ROLES
)


# The broker's margin, shared by the Portfolio page's two parallel calls and its 30 s refresh.
# Before 2026-11-21 each call went to the broker afresh (a new TLS connection every time), and
# with Zerodha's daily token expired each went on failing: 360-590 ms per page load, for nothing.
# A result is kept 30 s; a refused token is not asked again for 5 minutes (the morning sign-in
# replaces it, and the tick source backs off the same way); any other failure, 30 s.
MARGIN_TTL_SECONDS = 30.0
MARGIN_AUTH_FAILURE_TTL_SECONDS = 300.0


@dataclass(slots=True)
class _MarginEntry:
    expires_at: float
    margin: MarginInfo | None = None
    error: Exception | None = None


_margin_cache: dict[str, _MarginEntry] = {}
_margin_locks: dict[str, asyncio.Lock] = {}


def reset_margin_cache() -> None:
    _margin_cache.clear()
    _margin_locks.clear()


async def cached_margin(adapter: BrokerAdapter) -> MarginInfo:
    """`adapter.get_margin()`, at most once per broker per TTL. Raises the broker's error when
    the last attempt failed and its back-off has not run out."""
    key = adapter.broker_name
    lock = _margin_locks.setdefault(key, asyncio.Lock())
    async with lock:  # the page's two parallel calls share one broker call
        entry = _margin_cache.get(key)
        if entry is None or entry.expires_at <= time.monotonic():
            try:
                margin = await adapter.get_margin()
            except BrokerAuthError as exc:
                entry = _MarginEntry(time.monotonic() + MARGIN_AUTH_FAILURE_TTL_SECONDS, error=exc)
            except Exception as exc:  # noqa: BLE001 - kept, and raised again, below
                entry = _MarginEntry(time.monotonic() + MARGIN_TTL_SECONDS, error=exc)
            else:
                entry = _MarginEntry(time.monotonic() + MARGIN_TTL_SECONDS, margin=margin)
            _margin_cache[key] = entry
    if entry.error is not None:
        raise entry.error
    if entry.margin is None:  # one of the two is always set above
        raise RuntimeError("margin cache entry holds neither a margin nor an error")
    return entry.margin


def get_portfolio_broker_adapter() -> BrokerAdapter | None:
    """Same `Depends`-wrapped seam as
    `src.api.routes.market_data.get_market_data_broker_adapter` -- a
    read-only margin query is safe against the production-pointed
    adapter, and tests override this dependency directly."""
    return build_configured_adapter(sandbox=False)


@router.post("/recommendations/generate")
async def generate_recommendation_endpoint(
    db: AsyncSession = Depends(get_db),
    adapter: BrokerAdapter | None = Depends(get_portfolio_broker_adapter),
    _current_user: User = Depends(require_role),
) -> PortfolioRecommendationResponse:
    recommendation = await generate_recommendation(db, adapter=adapter)
    return PortfolioRecommendationResponse.model_validate(recommendation)


@router.get("/recommendations")
async def list_recommendations_endpoint(
    status_filter: PortfolioRecommendationStatus | None = None,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role),
) -> list[PortfolioRecommendationResponse]:
    query = select(PortfolioRecommendation).order_by(PortfolioRecommendation.created_at.desc())
    if status_filter is not None:
        query = query.where(PortfolioRecommendation.status == status_filter)
    result = await db.execute(query)
    return [PortfolioRecommendationResponse.model_validate(row) for row in result.scalars().all()]


@router.get("/recommendations/{recommendation_id}")
async def get_recommendation_endpoint(
    recommendation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role),
) -> PortfolioRecommendationResponse:
    recommendation = await db.get(PortfolioRecommendation, recommendation_id)
    if recommendation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such recommendation")
    return PortfolioRecommendationResponse.model_validate(recommendation)


@router.post("/recommendations/{recommendation_id}/accept")
async def accept_recommendation_endpoint(
    recommendation_id: uuid.UUID,
    body: DecidePortfolioRecommendationRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role),
) -> PortfolioRecommendationResponse:
    decided = await decide_recommendation(
        db, recommendation_id, accept=True, reviewed_by=current_user.email, notes=body.notes
    )
    if decided is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recommendation not found or already decided",
        )
    return PortfolioRecommendationResponse.model_validate(decided)


@router.post("/recommendations/{recommendation_id}/reject")
async def reject_recommendation_endpoint(
    recommendation_id: uuid.UUID,
    body: DecidePortfolioRecommendationRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role),
) -> PortfolioRecommendationResponse:
    decided = await decide_recommendation(
        db, recommendation_id, accept=False, reviewed_by=current_user.email, notes=body.notes
    )
    if decided is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recommendation not found or already decided",
        )
    return PortfolioRecommendationResponse.model_validate(decided)


@router.get("/summary")
async def portfolio_summary_endpoint(
    db: AsyncSession = Depends(get_db),
    adapter: BrokerAdapter | None = Depends(get_portfolio_broker_adapter),
    _current_user: User = Depends(require_role),
) -> PortfolioSummaryResponse:
    """Today's book from the orchestrator's own trades (one pipeline): paper and live apart, what
    the closed trades made after costs and how many are open, and the broker's margin when one is
    configured (`null`, never 0, when it is not)."""
    settings = get_settings()
    today = datetime.now(IST).date()
    rows = (
        (
            await db.execute(
                select(OrchestratorTrade).where(
                    OrchestratorTrade.day == today, OrchestratorTrade.mode.in_(("paper", "live"))
                )
            )
        )
        .scalars()
        .all()
    )

    def closed(mode: str) -> list[OrchestratorTrade]:
        return [r for r in rows if r.mode == mode and r.status == "closed"]

    available_margin: float | None = None
    used_margin: float | None = None
    if adapter is not None:
        try:
            margin = await cached_margin(adapter)
            available_margin = margin.available_margin
            used_margin = margin.used_margin
        except Exception as exc:  # noqa: BLE001 - a broker hiccup must never break the dashboard
            logger.warning("portfolio.summary_margin_unavailable", error=str(exc))

    return PortfolioSummaryResponse(
        as_of=datetime.now(UTC).isoformat(),
        playbooks_on=settings.orchestrator_playbooks == "on",
        mode=settings.orchestrator_mode,
        paper_realized_pnl_today=sum(r.net_pnl or 0.0 for r in closed("paper")),
        paper_costs_today=sum(r.costs for r in closed("paper")),
        paper_open_position_count=sum(1 for r in rows if r.mode == "paper" and r.status == "open"),
        live_realized_pnl_today=sum(r.net_pnl or 0.0 for r in closed("live")),
        live_position_count=sum(1 for r in rows if r.mode == "live" and r.status == "open"),
        broker_configured=adapter is not None,
        broker_name=adapter.broker_name if adapter is not None else None,
        available_margin=available_margin,
        used_margin=used_margin,
    )


@router.get("/risk-metrics")
async def portfolio_risk_metrics_endpoint(
    db: AsyncSession = Depends(get_db),
    adapter: BrokerAdapter | None = Depends(get_portfolio_broker_adapter),
    _current_user: User = Depends(require_role),
) -> PortfolioRiskMetricsResponse:
    """Exposure per open orchestrator trade, paper and live (what it ties up: cash, a future's
    margin, an option structure's capital), the largest one's share, and the broker's margin use
    (`null` without a broker or with no margin to divide by). Never a fabricated VaR."""
    open_trades = (
        (
            await db.execute(
                select(OrchestratorTrade).where(
                    OrchestratorTrade.status == "open",
                    OrchestratorTrade.mode.in_(("paper", "live")),
                )
            )
        )
        .scalars()
        .all()
    )
    exposure_by_position = [
        PortfolioExposureEntry(
            mode=row.mode,
            playbook=row.playbook,
            symbol=row.contract or row.symbol,
            instrument=row.instrument,
            exposure=abs(
                float((row.details or {}).get("capital") or 0.0)
                or (row.entry_value or row.entry_price) * row.quantity
            ),
        )
        for row in open_trades
    ]
    exposure_by_position.sort(key=lambda e: e.exposure, reverse=True)

    total_exposure = sum(e.exposure for e in exposure_by_position)
    largest_position_concentration_pct = (
        (exposure_by_position[0].exposure / total_exposure * 100.0)
        if exposure_by_position and total_exposure > 0
        else None
    )

    margin_utilization_pct: float | None = None
    if adapter is not None:
        try:
            margin = await cached_margin(adapter)
            total_margin = margin.available_margin + margin.used_margin
            if total_margin > 0:
                margin_utilization_pct = margin.used_margin / total_margin * 100.0
        except Exception as exc:  # noqa: BLE001 - a broker hiccup must never break the dashboard
            logger.warning("portfolio.risk_metrics_margin_unavailable", error=str(exc))

    return PortfolioRiskMetricsResponse(
        as_of=datetime.now(UTC).isoformat(),
        open_position_count=len(exposure_by_position),
        total_exposure=total_exposure,
        exposure_by_position=exposure_by_position,
        largest_position_concentration_pct=largest_position_concentration_pct,
        broker_configured=adapter is not None,
        margin_utilization_pct=margin_utilization_pct,
    )
