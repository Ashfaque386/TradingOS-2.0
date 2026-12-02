"""Retiring a strategy: `Deprecated` is the end of its lifecycle.

The status existed from the start (Build Spec §9's lifecycle) but nothing moved a strategy to it,
so test and abandoned strategies stayed on the board with no way to put them away (found on the
live stack on 2026-12-03: two Phase 17 smoke-test strategies). This is that step.

Rules, all checked here, not only in the console:
- Any status but `Deprecated` can be retired, and only by a person, with a reason.
- Not while it still trades: an active paper subscription or an active live subscription on any
  of its versions is refused, naming the symbols, so the operator switches those off first (on
  the Paper Desk, a switch-off also decides what happens to an open position, which is not this
  step's choice to make).
- Once retired it cannot be traded again: enrolling or switching on a paper subscription for it is
  refused (`assert_strategy_tradeable`), and live intents already require `LiveEligible`/`Live`.
- One way. There is no un-deprecate: a strategy worth trading again is worth a new one.

The status change and its audit entry are one transaction, so neither exists without the other.
"""

import uuid

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.audit.service import write_audit_entry
from src.models.live_trading_subscription import LiveTradingSubscription
from src.models.paper_trading_subscription import PaperTradingSubscription
from src.models.strategy import Strategy, StrategyStatus
from src.models.strategy_version import StrategyVersion

DEPRECATED_ACTION = "strategy.deprecated"
DEPRECATABLE_STATUSES = frozenset(
    status.value for status in StrategyStatus if status is not StrategyStatus.DEPRECATED
)
REASON_MAX_LENGTH = 500


class StrategyNotFoundError(LookupError):
    def __init__(self, strategy_id: uuid.UUID) -> None:
        super().__init__(f"no strategy {strategy_id}")


class StrategyAlreadyDeprecatedError(Exception):
    def __init__(self, strategy_id: uuid.UUID) -> None:
        super().__init__(f"strategy {strategy_id} is already deprecated")


class StrategyStillTradingError(Exception):
    """The strategy has subscriptions that are still on; they are named so they can be found."""

    def __init__(self, paper_symbols: list[str], live_symbols: list[str]) -> None:
        self.paper_symbols = paper_symbols
        self.live_symbols = live_symbols
        parts = []
        if paper_symbols:
            parts.append("paper trading on " + ", ".join(paper_symbols))
        if live_symbols:
            parts.append("live trading on " + ", ".join(live_symbols))
        super().__init__(
            "this strategy is still " + " and ".join(parts) + "; switch those off first"
        )


class StrategyDeprecatedError(Exception):
    """Something tried to start trading a retired strategy."""

    def __init__(self) -> None:
        super().__init__("this strategy is deprecated and cannot be traded")


async def active_trading_symbols(
    db: AsyncSession, strategy_id: uuid.UUID
) -> tuple[list[str], list[str]]:
    """(paper symbols, live symbols) with a subscription still on, sorted."""
    paper = (
        await db.scalars(
            select(PaperTradingSubscription.symbol)
            .join(
                StrategyVersion, PaperTradingSubscription.strategy_version_id == StrategyVersion.id
            )
            .where(
                StrategyVersion.strategy_id == strategy_id,
                PaperTradingSubscription.is_active.is_(True),
            )
        )
    ).all()
    live = (
        await db.scalars(
            select(LiveTradingSubscription.symbol).where(
                LiveTradingSubscription.strategy_id == strategy_id,
                LiveTradingSubscription.is_active.is_(True),
            )
        )
    ).all()
    return sorted(set(paper)), sorted(set(live))


async def deprecate_strategy(
    db: AsyncSession, strategy_id: uuid.UUID, *, actor: str, reason: str
) -> Strategy:
    reason = reason.strip()
    if not reason:
        raise ValueError("a reason is required")
    if len(reason) > REASON_MAX_LENGTH:
        raise ValueError(f"the reason is longer than {REASON_MAX_LENGTH} characters")

    previous_status = await db.scalar(select(Strategy.status).where(Strategy.id == strategy_id))
    if previous_status is None:
        raise StrategyNotFoundError(strategy_id)
    if previous_status == StrategyStatus.DEPRECATED.value:
        raise StrategyAlreadyDeprecatedError(strategy_id)

    paper_symbols, live_symbols = await active_trading_symbols(db, strategy_id)
    if paper_symbols or live_symbols:
        raise StrategyStillTradingError(paper_symbols, live_symbols)

    # Conditional on the status read above, so a concurrent change (a promotion, another
    # deprecation) makes this one apply nothing instead of overwriting it.
    result = await db.execute(
        update(Strategy)
        .where(Strategy.id == strategy_id, Strategy.status == previous_status)
        .values(status=StrategyStatus.DEPRECATED.value)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:  # type: ignore[attr-defined]
        await db.rollback()
        current = await db.scalar(select(Strategy.status).where(Strategy.id == strategy_id))
        if current == StrategyStatus.DEPRECATED.value:
            raise StrategyAlreadyDeprecatedError(strategy_id)
        raise StrategyNotFoundError(strategy_id)

    await write_audit_entry(
        db,
        actor=actor,
        action=DEPRECATED_ACTION,
        entity_type="strategy",
        entity_id=str(strategy_id),
        details={"from_status": previous_status, "reason": reason},
    )
    await db.commit()
    strategy = await db.get(Strategy, strategy_id, populate_existing=True)
    if strategy is None:  # deleted between the commit and this read; nothing deletes strategies
        raise StrategyNotFoundError(strategy_id)
    return strategy


async def is_version_deprecated(db: AsyncSession, strategy_version_id: uuid.UUID) -> bool:
    status = await db.scalar(
        select(Strategy.status)
        .join(StrategyVersion, StrategyVersion.strategy_id == Strategy.id)
        .where(StrategyVersion.id == strategy_version_id)
    )
    return status == StrategyStatus.DEPRECATED.value


async def assert_strategy_tradeable(db: AsyncSession, strategy_version_id: uuid.UUID) -> None:
    if await is_version_deprecated(db, strategy_version_id):
        raise StrategyDeprecatedError()
