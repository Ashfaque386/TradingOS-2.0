"""Screener hand-off (phase (f), docs/orderblock-analysis.md): the day's top setups become
objectives for the strategy agents, through the same entrypoint the daily Screener uses
(`run_strategy_pipeline`, src/orchestration/screener.py).

Off unless the operator turns on the `screener_handoff` operating value. When on, after the day's
final board (src.orchestration.screener_minute_scheduler.close_job):

- The top N rows of each board (`screener_handoff_top_n`) are the setups. A board built from
  partial data, or one that is not the day's final board, hands off nothing.
- A setup with a missing score input (a row's `missing`) is not handed off: its rank rests on less
  than the full score.
- Dedupe per stock per day: a stock with a hand-off audit row for the day (append-only, so a
  renamed or deleted strategy does not count as gone), a hand-off strategy for the day, or one
  made by the daily Screener for the same day, is skipped.
- No LLM provider configured, no hand-off: every strategy would get the same placeholder code.
- Each setup becomes one strategy, created by `system:screener-handoff` and audited
  (`screener_handoff.strategy_created`). The pipeline takes it as far as it takes any strategy:
  Ideation, then Coding, then Backtesting once its code passes validation and the sandbox.

That is all it does. It never moves a strategy further: paper trading needs the usual promotion and
approval, live trading the go-live gate, the approvals and the master switch, and every order still
goes through the safety layer (kill switch, risk gate, compliance, caps). Nothing here names an
order method or a status transition, and nothing it loads places an order
(tests/test_screener_import_closure.py, tests/test_screener_handoff.py).

The objective states what the board measured (analytics, not investment advice); the strategy is
the agents' own, and is backtested and reviewed like any other.

Direction (gap P2, phase g5): the objective says which way the setup points. A bullish one asks
for a long; a bearish one asks for what the paper engine can hold short with a known worst case
(`BEARISH_CONSTRUCTS`): a short in the stock's monthly future, a bought at-the-money put, or a bear
call credit spread (the engine's `vertical_spread` on a SELL signal). A bear *put* spread is not
asked for: its sold put has no bought put further out of the money, so the naked-options scan
blocks it. Nor is a short in the cash market, which cannot be held overnight. The instrument is
chosen when the strategy is enrolled in paper trading (`instrument_kind`), as for any strategy.

Real option legs (phase g10): with a broker connected, a bearish setup's strategy is in the
`options` class with real legs: a bear call credit spread on the stock's own options, planned by
the paper engine's planner (`plan_entry`, src.engine.paper_trading.option_strategies) from the
broker's instrument master, so it is the spread paper trading would open: the soonest expiry with
at least `paper_options_min_days_to_expiry` days to run, the call nearest the board's last price
sold, the call `HANDOFF_SPREAD_WIDTH` strikes higher bought as its hedge, one lot each. The legs
are priced from the broker's own chain for that expiry (`chain_from_entries`), then grounded and
put through the naked-options scan like any options strategy's. Legs are never invented: with no
broker, no last price, no listed contract that fits, a chain that quotes no price for a leg, or a
broker error, the strategy stays in the `equity` class and the audit row says why
(`option_legs`). A bullish setup stays in the `equity` class.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal, Protocol

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.llm_router import configured_llm_providers
from src.audit.service import write_audit_entry
from src.brokers.base import OptionChainEntry, OptionContract
from src.core.config import get_settings
from src.engine.options_grounding import chain_from_entries, ground_option_legs
from src.engine.paper_trading.option_strategies import plan_entry
from src.engine.sandbox.factory import SandboxRuntime
from src.engine.sandbox.process_runtime import RestrictedProcessSandboxRuntime
from src.models.audit_log import AuditLog
from src.models.strategy import InstrumentClass, Strategy
from src.orchestration.screener import candidate_name
from src.orchestration.strategies import OptionLegPlan, run_strategy_pipeline

logger = structlog.get_logger(__name__)

HANDOFF_ACTOR = "system:screener-handoff"
HANDOFF_ACTION = "screener_handoff.strategy_created"
FAILED_ACTION = "screener_handoff.failed"
NO_LLM = (
    "no LLM provider is configured (Settings > LLM Providers): every strategy would get the "
    "same placeholder code"
)
Side = Literal["bullish", "bearish"]
SIDES: tuple[Side, ...] = ("bullish", "bearish")
# What a bearish objective asks for: the short-side positions the paper engine already holds,
# each with a known worst case (tests/test_screener_handoff.py ties each to the engine's code).
BEARISH_CONSTRUCTS = (
    "a short position in the stock's monthly future",
    "a bought at-the-money put",
    "a bear call credit spread (sell the at-the-money call and buy a higher strike of the same "
    "expiry as its hedge)",
)


# The paper desk's default spread width (`spread_width` in src.orchestration.paper_trading), so
# the hand-off's legs are the spread a default paper enrolment opens.
HANDOFF_SPREAD_WIDTH = 2
NO_BROKER = "no broker is connected: there is no option chain to take legs from"


class OptionChainReader(Protocol):
    """The broker reads the hand-off makes for a bearish setup's legs: the instrument master and
    the chain. No order method."""

    async def get_option_contracts(self, underlying: str) -> list[OptionContract]: ...

    async def get_option_chain(self, underlying: str, expiry: str) -> list[OptionChainEntry]: ...


@dataclass(frozen=True)
class LegsOutcome:
    """A bearish setup's real legs, or why it has none (and stays in the equity class)."""

    plan: OptionLegPlan | None
    reason: str | None


async def bearish_option_legs(
    reader: OptionChainReader | None, symbol: str, last_price: float | None, day: str
) -> LegsOutcome:
    """A bear call credit spread on `symbol`'s own options, from the broker's instrument master
    and chain; or, when one cannot be built from real data, the reason."""
    if reader is None:
        return LegsOutcome(None, NO_BROKER)
    if last_price is None or last_price <= 0:
        return LegsOutcome(None, "the board has no last price to find the at-the-money strike by")
    try:
        contracts = await reader.get_option_contracts(symbol)
        if not contracts:
            return LegsOutcome(None, "the broker lists no options on it")
        planned = plan_entry(
            "vertical_spread",
            "SELL",
            spot=last_price,
            contracts=contracts,
            today=date.fromisoformat(day),
            min_days=get_settings().paper_options_min_days_to_expiry,
            lots=1,
            width=HANDOFF_SPREAD_WIDTH,
        )
        if planned is None:
            return LegsOutcome(None, "no listed expiry and strikes fit a bear call spread")
        expiry = planned.expiry.isoformat()
        chain = chain_from_entries(
            await reader.get_option_chain(symbol, expiry), underlying=symbol, expiry=expiry
        )
    except Exception as exc:  # a broker error costs the legs, not the hand-off
        return LegsOutcome(None, f"the option chain could not be read: {exc}")
    legs = [
        {
            "option_type": leg.contract.option_type,
            "strike": leg.contract.strike,
            "action": leg.side,
            "qty": leg.quantity,
        }
        for leg in planned.legs
    ]
    unpriced = [
        f"{leg.option_type} {leg.strike:g}"
        for leg in ground_option_legs(legs, underlying=symbol, expiry=expiry, chain=chain)
        if not leg.grounded
    ]
    if unpriced:
        return LegsOutcome(None, f"the broker's chain quotes no price for {', '.join(unpriced)}")
    return LegsOutcome(
        OptionLegPlan(
            underlying=symbol,
            expiry=expiry,
            legs=legs,
            chain=chain,
            source=f"the broker's option chain, read at the hand-off of {day}",
        ),
        None,
    )


def legs_text(plan: OptionLegPlan) -> str:
    """The objective's sentence naming the real legs the strategy is held to."""
    sold, bought = (
        next(leg for leg in plan.legs if leg["action"] == action) for action in ("sell", "buy")
    )
    return (
        f"Its option legs are fixed from the broker's chain: a bear call credit spread expiring "
        f"{plan.expiry}, selling the {sold['strike']:g} call and buying the {bought['strike']:g} "
        f"call, {sold['qty']} each (one lot)."
    )


def direction_text(side: Side) -> str:
    """The objective's direction sentence: a long for a bullish setup; for a bearish one, the
    short-side constructs paper trading supports, and what it does not."""
    if side == "bullish":
        return (
            "Direction: long. The strategy takes the long side of an upward move and is flat "
            "otherwise."
        )
    return (
        "Direction: short. The strategy profits from a downward move and must not come back "
        "long-only: it is flat or short, using one of "
        + "; ".join(BEARISH_CONSTRUCTS)
        + ". Every sold option is hedged by a bought one further out of the money; no naked "
        "option, and no short in the cash market (it cannot be held overnight)."
    )


@dataclass(frozen=True)
class Setup:
    symbol: str
    side: Side
    rank: int
    score: float
    sector: str | None
    last_price: float | None
    components: dict[str, Any]
    missing: tuple[str, ...]


@dataclass
class HandoffResult:
    day: str | None
    created: list[str] = field(default_factory=list)
    # (symbol, why) for every setup looked at and not handed off; empty `skipped` with nothing
    # created means there was no setup at all.
    skipped: list[tuple[str, str]] = field(default_factory=list)
    reason: str | None = None  # why nothing was looked at


def handoff_name(symbol: str, day: str) -> str:
    return f"Screener hand-off: {symbol} ({day})"


def refusal(snapshot: Mapping[str, Any] | None) -> str | None:
    """Why a board hands off nothing, or None when it may."""
    if snapshot is None:
        return "no board"
    if not snapshot.get("final"):
        return "not the day's final board"
    if snapshot.get("partial_data"):
        return "the final board was built from partial data"
    if not snapshot.get("day"):
        return "the board has no day"
    return None


def pick_setups(snapshot: Mapping[str, Any], top_n: int) -> list[Setup]:
    """The top `top_n` rows of each board, bullish first, each in rank order."""
    setups: list[Setup] = []
    for side in SIDES:
        rows = sorted(snapshot.get(side) or [], key=lambda row: row.get("rank") or 0)
        for row in rows[:top_n]:
            setups.append(
                Setup(
                    symbol=str(row["symbol"]),
                    side=side,
                    rank=int(row["rank"]),
                    score=float(row["score"]),
                    sector=row.get("sector"),
                    last_price=row.get("last_price"),
                    components=dict(row.get("components") or {}),
                    missing=tuple(row.get("missing") or ()),
                )
            )
    return setups


def objective_for(setup: Setup, day: str, plan: OptionLegPlan | None = None) -> str:
    """The objective the strategy agents get: what the board measured, in plain numbers, and the
    real legs when a bearish setup has them."""
    direction = "upward" if setup.side == "bullish" else "downward"
    parts = ", ".join(
        f"{name} {value:.0f}"
        for name, value in sorted(setup.components.items())
        if isinstance(value, int | float)
    )
    sector = f" ({setup.sector})" if setup.sector else ""
    price = f", last price {setup.last_price:,.2f}" if setup.last_price is not None else ""
    return (
        f"Generate a trading strategy for {setup.symbol}{sector}, an NSE F&O stock surfaced by the "
        f"minute Screener's final {setup.side} board of {day}: rank {setup.rank}, score "
        f"{setup.score:.0f} of 100{price}"
        + (f" (score inputs: {parts})" if parts else "")
        + f". The board measured {direction} liquidity and order-block structure during the "
        "session; it is analytics, not investment advice, and says nothing about the next "
        f"session. {direction_text(setup.side)} "
        + (f"{legs_text(plan)} " if plan is not None else "")
        + "The strategy is backtested, reviewed and "
        "approved like any other before paper trading."
    )


async def _already_handed_off(db: AsyncSession, symbol: str, day: str) -> str | None:
    """Dedupe per stock per day. The audit rows are the record: append-only, so renaming or
    deleting a strategy cannot make a stock eligible again. The names catch the daily Screener's
    strategy too (it writes no such row)."""
    audited = await db.scalar(
        select(AuditLog.id)
        .where(
            AuditLog.action == HANDOFF_ACTION,
            AuditLog.details["symbol"].as_string() == symbol,
            AuditLog.details["day"].as_string() == day,
        )
        .limit(1)
    )
    if audited is not None:
        return "already handed off today"
    names = {handoff_name(symbol, day): "already handed off today"}
    names[candidate_name(symbol, day)] = "the daily Screener made one for it today"
    found = await db.scalars(select(Strategy.name).where(Strategy.name.in_(names)))
    for name in found:
        return names[name]
    return None


async def _audit_failure(
    session_factory: async_sessionmaker[AsyncSession], setup: Setup, day: str, exc: Exception
) -> None:
    """The pipeline may have saved the strategy before it failed: the failure is audited too, with
    the strategy's id when there is one."""
    try:
        async with session_factory() as db:
            strategy_id = await db.scalar(
                select(Strategy.id).where(Strategy.name == handoff_name(setup.symbol, day))
            )
            await write_audit_entry(
                db,
                actor=HANDOFF_ACTOR,
                action=FAILED_ACTION,
                entity_type="strategy",
                entity_id=str(strategy_id) if strategy_id else None,
                details={
                    "symbol": setup.symbol,
                    "board": setup.side,
                    "day": day,
                    "error": str(exc),
                },
            )
            await db.commit()
    except Exception as audit_exc:  # the warning above already names the stock and the error
        logger.warning("screener_handoff.failure_not_audited", error=str(audit_exc))


async def run_handoff(
    snapshot: Mapping[str, Any] | None,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    top_n: int | None = None,
    sandbox_runtime: SandboxRuntime | None = None,
    reader: OptionChainReader | None = None,
) -> HandoffResult:
    """Hands the final board's top setups to the strategy agents, if the operator turned it on.
    `reader` (the configured broker) supplies a bearish setup's real option legs."""
    settings = get_settings()
    day = str(snapshot["day"]) if snapshot and snapshot.get("day") else None
    if settings.screener_handoff != "on":
        return HandoffResult(day=day, reason="the hand-off is off")
    why_not = refusal(snapshot)
    if why_not is not None or snapshot is None or day is None:
        logger.info("screener_handoff.nothing", reason=why_not, day=day)
        return HandoffResult(day=day, reason=why_not)
    if not configured_llm_providers():
        logger.warning("screener_handoff.no_llm_provider", day=day)
        return HandoffResult(day=day, reason=NO_LLM)

    result = HandoffResult(day=day)
    seen: set[str] = set()
    for setup in pick_setups(snapshot, top_n or settings.screener_handoff_top_n):
        if setup.symbol in seen:
            result.skipped.append((setup.symbol, "already handed off today"))
            continue
        seen.add(setup.symbol)
        if setup.missing:
            result.skipped.append(
                (setup.symbol, f"score input missing: {', '.join(setup.missing)}")
            )
            continue
        try:
            async with session_factory() as db:
                duplicate = await _already_handed_off(db, setup.symbol, day)
                if duplicate is not None:
                    result.skipped.append((setup.symbol, duplicate))
                    continue
                legs = (
                    await bearish_option_legs(reader, setup.symbol, setup.last_price, day)
                    if setup.side == "bearish"
                    else LegsOutcome(None, None)
                )
                instrument_class = (
                    InstrumentClass.OPTIONS if legs.plan is not None else InstrumentClass.EQUITY
                ).value
                strategy, version = await run_strategy_pipeline(
                    db,
                    name=handoff_name(setup.symbol, day),
                    objective=objective_for(setup, day, legs.plan),
                    instrument_class=instrument_class,
                    created_by=HANDOFF_ACTOR,
                    sandbox_runtime=sandbox_runtime or RestrictedProcessSandboxRuntime(),
                    option_plan=legs.plan,
                )
                await write_audit_entry(
                    db,
                    actor=HANDOFF_ACTOR,
                    action=HANDOFF_ACTION,
                    entity_type="strategy",
                    entity_id=str(strategy.id),
                    details={
                        "symbol": setup.symbol,
                        "board": setup.side,
                        "rank": setup.rank,
                        "score": setup.score,
                        "day": day,
                        "board_as_of": snapshot.get("as_of"),
                        "strategy_version_id": str(version.id),
                        "static_validation_passed": version.static_validation_passed,
                        "sandbox_passed": version.sandbox_passed,
                        "instrument_class": instrument_class,
                        # Why a bearish setup has no real legs (None when it has them, and for
                        # a bullish setup, which never asks for any).
                        "option_legs": legs.reason,
                    },
                )
                await db.commit()
        except Exception as exc:  # one stock's failure (an LLM outage) does not stop the rest
            logger.warning("screener_handoff.failed", symbol=setup.symbol, error=str(exc))
            result.skipped.append((setup.symbol, f"the strategy pipeline failed: {exc}"))
            await _audit_failure(session_factory, setup, day, exc)
            continue
        result.created.append(strategy.name)
        logger.info(
            "screener_handoff.strategy_created",
            symbol=setup.symbol,
            board=setup.side,
            rank=setup.rank,
            strategy_id=str(strategy.id),
        )
    logger.info(
        "screener_handoff.done", day=day, created=len(result.created), skipped=result.skipped
    )
    return result


__all__ = [
    "BEARISH_CONSTRUCTS",
    "HANDOFF_ACTION",
    "HANDOFF_ACTOR",
    "FAILED_ACTION",
    "HANDOFF_SPREAD_WIDTH",
    "HandoffResult",
    "LegsOutcome",
    "OptionChainReader",
    "Setup",
    "bearish_option_legs",
    "direction_text",
    "handoff_name",
    "legs_text",
    "objective_for",
    "pick_setups",
    "refusal",
    "run_handoff",
]
