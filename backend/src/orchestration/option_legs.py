"""Real option legs for an options-class strategy, from the broker (phase g10 for the Screener
hand-off, phase g11 for a strategy made by hand on the Strategies page).

The legs are a bear call credit spread on the underlying's own options, planned by the paper
engine's planner (`plan_entry`, src.engine.paper_trading.option_strategies) from the broker's
instrument master, so they are the spread a default paper enrolment opens on a SELL signal: the
soonest expiry with at least `paper_options_min_days_to_expiry` days to run, the call nearest the
underlying's price sold, the call `SPREAD_WIDTH` strikes higher bought as its hedge, one lot each.
They are priced from the broker's own chain for that expiry (`chain_from_entries`); the strategy
pipeline then grounds them and puts them through the naked-options scan.

Legs are never invented. With no broker, no price for the underlying, no listed contract that
fits, a chain that quotes no price for a leg, or a broker error, there are no legs and
`LegsOutcome.reason` says why.

Reads only: the reader is held as the instrument master, the chain and a quote. No order method.
"""

from dataclasses import dataclass
from datetime import date
from typing import Protocol

from src.brokers.base import BrokerQuote, OptionChainEntry, OptionContract
from src.core.config import get_settings
from src.engine.options_grounding import chain_from_entries, ground_option_legs
from src.engine.paper_trading.option_strategies import plan_entry
from src.orchestration.strategies import OptionLegPlan

# The paper desk's default spread width (`spread_width` in src.orchestration.paper_trading), so the
# legs are the spread a default paper enrolment opens.
SPREAD_WIDTH = 2
NO_BROKER = "no broker is connected: there is no option chain to take legs from"


class OptionChainReader(Protocol):
    """The broker reads that plan the legs: the instrument master and the chain. No order method."""

    async def get_option_contracts(self, underlying: str) -> list[OptionContract]: ...

    async def get_option_chain(self, underlying: str, expiry: str) -> list[OptionChainEntry]: ...


class PricedChainReader(OptionChainReader, Protocol):
    """The same, and the underlying's own price (for a strategy that has none from a board)."""

    async def get_quote(self, symbol: str) -> BrokerQuote: ...


@dataclass(frozen=True)
class LegsOutcome:
    """Real legs, or why there are none."""

    plan: OptionLegPlan | None
    reason: str | None


async def bear_call_spread(
    reader: OptionChainReader | None, underlying: str, spot: float | None, day: date
) -> LegsOutcome:
    """A bear call credit spread on `underlying`'s options at the price `spot`, from the broker's
    instrument master and chain; or, when one cannot be built from real data, the reason."""
    if reader is None:
        return LegsOutcome(None, NO_BROKER)
    if spot is None or spot <= 0:
        return LegsOutcome(None, "there is no price to find the at-the-money strike by")
    try:
        contracts = await reader.get_option_contracts(underlying)
        if not contracts:
            return LegsOutcome(None, "the broker lists no options on it")
        planned = plan_entry(
            "vertical_spread",
            "SELL",
            spot=spot,
            contracts=contracts,
            today=day,
            min_days=get_settings().paper_options_min_days_to_expiry,
            lots=1,
            width=SPREAD_WIDTH,
        )
        if planned is None:
            return LegsOutcome(None, "no listed expiry and strikes fit a bear call spread")
        expiry = planned.expiry.isoformat()
        chain = chain_from_entries(
            await reader.get_option_chain(underlying, expiry), underlying=underlying, expiry=expiry
        )
    except Exception as exc:  # a broker error costs the legs, not the strategy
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
        for leg in ground_option_legs(legs, underlying=underlying, expiry=expiry, chain=chain)
        if not leg.grounded
    ]
    if unpriced:
        return LegsOutcome(None, f"the broker's chain quotes no price for {', '.join(unpriced)}")
    return LegsOutcome(
        OptionLegPlan(
            underlying=underlying,
            expiry=expiry,
            legs=legs,
            chain=chain,
            source=f"the broker's option chain, read on {day.isoformat()}",
        ),
        None,
    )


async def bear_call_spread_at_market(
    reader: PricedChainReader | None, underlying: str, day: date
) -> LegsOutcome:
    """The same spread at the underlying's current price, read from the broker."""
    if reader is None:
        return LegsOutcome(None, NO_BROKER)
    try:
        spot = (await reader.get_quote(underlying)).last_price
    except Exception as exc:  # no price, no at-the-money strike
        return LegsOutcome(None, f"the price of {underlying} could not be read: {exc}")
    return await bear_call_spread(reader, underlying, spot, day)


__all__ = [
    "NO_BROKER",
    "SPREAD_WIDTH",
    "LegsOutcome",
    "OptionChainReader",
    "PricedChainReader",
    "bear_call_spread",
    "bear_call_spread_at_market",
]
