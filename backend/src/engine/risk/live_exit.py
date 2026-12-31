"""What a live trade's orders at the broker allow next: the decisions behind "never two exits".

A live trade has at most one order at the broker that can close it: its stop, which goes there as
soon as the entry fills, or an exit that replaced it. Two at once could both fill, and the second
would open a position nobody asked for. So before anything new is sent, every earlier order of the
trade must have ended, and the new one may only be for the shares still held.

Everything here is worked out from what the broker's order book says: no clock, no database and no
broker call of its own. src.orchestrator.live asks it before every order that is not an entry, and
again whenever it reads the order book.
"""

from collections.abc import Iterable
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Literal

from src.engine.risk.circuit_breaker import CircuitOpenError

Kind = Literal["entry", "stop", "exit"]
End = Literal["open", "filled", "rejected", "cancelled"]

# An order whose answer was lost and that the broker's book still does not show after this long
# never arrived (seconds). An entry waits longer: nothing is held up by it.
LOST_AFTER: dict[Kind, float] = {"entry": 120.0, "stop": 30.0, "exit": 30.0}
# A market order fills at once. One still open after this long is stuck beyond its protection
# price: the rest of it is cancelled.
STUCK_AFTER = 10.0
# How long the broker's own stop is given once the app has seen the price reach it, before the app
# cancels it and sells itself.
STOP_GRACE = 45.0

_ENDS: dict[str, End] = {"COMPLETE": "filled", "REJECTED": "rejected", "CANCELLED": "cancelled"}
_REQUEST_TIMEOUT = 408
_TOO_MANY_REQUESTS = 429


def end_of(status: str) -> End:
    """How an order ended, by the word in the broker's order book; anything else is still open."""
    return _ENDS.get(status.strip().upper(), "open")


def was_refused(error: BaseException) -> bool:
    """Whether this error from sending an order proves the broker did not take it: its own "no" (a
    4xx answer), or the app's breaker, which stopped the call before it left. After anything else
    (no answer, an answer cut short, the broker's own failure) the order may be in the book."""
    if isinstance(error, CircuitOpenError):
        return True
    code = getattr(error, "status_code", None)
    return isinstance(code, int) and 400 <= code < 500 and code != _REQUEST_TIMEOUT


def was_turned_away(error: BaseException) -> bool:
    """Whether a refusal was about the call and not the order: the app's breaker, or "too many
    requests". The same order may well be taken a minute later."""
    return isinstance(error, CircuitOpenError) or (
        getattr(error, "status_code", None) == _TOO_MANY_REQUESTS
    )


def never_arrived(kind: Kind, seconds_since_sent: float) -> bool:
    """An order with no answer that is not in the broker's book: has it been long enough to say it
    never got there?"""
    return seconds_since_sent >= LOST_AFTER[kind]


def is_stuck(kind: Kind, seconds_since_sent: float) -> bool:
    """An order still open that should have filled at once. A stop is meant to rest."""
    return kind != "stop" and seconds_since_sent >= STUCK_AFTER


def stop_had_its_time(seconds_since_reached: float) -> bool:
    """The price reached the stop and the broker's stop order has not filled: may the app act?"""
    return seconds_since_reached >= STOP_GRACE


def trigger_for(side: str, stop: float, step: float) -> float:
    """The trigger of a trade's stop order: its stop on the exchange's price step, moved toward the
    entry when it falls between two steps, so the order never risks more than the plan. `side` is
    the trade's own (a bought trade's stop sells)."""
    if step <= 0:
        raise ValueError(f"a price step is more than 0, not {step}")
    unit = Decimal(str(step))
    towards_entry = ROUND_CEILING if side == "buy" else ROUND_FLOOR
    return float((Decimal(str(stop)) / unit).to_integral_value(towards_entry) * unit)


def past_stop(side: str, price: float, trigger: float) -> bool:
    """The price is already at the trigger or beyond it: too late for a resting stop."""
    return price <= trigger if side == "buy" else price >= trigger


def still_held(quantity: int, filled: Iterable[int]) -> int:
    """The shares of a trade its stop and exits have not closed yet."""
    return quantity - sum(filled)


def closing_problem(wanted: int, held: int, open_orders: int) -> str | None:
    """Why an order that closes `wanted` shares may not be sent, or None when it may."""
    if open_orders > 0:
        return "another order that closes this trade may still be at the broker"
    if held <= 0:
        return "nothing of this trade is held any more"
    if wanted != held:
        return f"it is for {wanted} shares and {held} are held"
    return None


def closed_elsewhere(side: str, held: int, at_broker: int) -> bool:
    """The broker holds fewer shares than the trade has left: a person sold them in its app, or the
    broker closed the day's trades itself. An order for them would open a new position. `side` is
    the trade's own, and `at_broker` is below zero for shares sold short."""
    return (at_broker if side == "buy" else -at_broker) < held


def average_price(fills: Iterable[tuple[int, float]]) -> float:
    """What a trade closed in parts was sold for, a share: (quantity, price) of each part."""
    parts = list(fills)
    return sum(q * p for q, p in parts) / sum(q for q, _ in parts)
