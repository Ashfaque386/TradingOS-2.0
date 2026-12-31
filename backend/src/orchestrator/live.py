"""The orchestrator's live path (Phase 7): its live orders, as tickets.

In live mode (`orchestrator_mode`, read when a session starts) the trade pipeline runs exactly as on
paper up to the order (src.orchestrator.trading); its risk gate runs against the live kill switch.
Then, instead of a paper fill, the order becomes a ticket here:

- an **entry** waits for a person's yes (`waiting`), unless live autonomy is on
  (`orchestrator_live_autonomy`), in which case the orchestrator approves it itself. The yes must
  name the order: its exact words, such as ``BUY 44 SBIN K7Q2``, the code taken from the order's
  fingerprint. A vague "yes", "ok" or "approve all" is refused, as is a phrase for another order
  (day-trader-skill's broker rule). Unanswered, it expires after `orchestrator_ticket_seconds`;
- a **stop** goes to the broker as an order that rests there, as soon as the entry has filled: it
  works with this app, the computer or the internet down. It carries the yes its entry was given;
- an **exit** (the target, the flat-by time, the session's end, or a stop the broker does not hold)
  carries that yes too and goes at once: a stop never waits for a person.

A **dry run** (`orchestrator_mode = dry_run`) runs the same path with no person's yes, and `submit`
stops just before the order: every check passes or the ticket says which failed, and nothing is
sent (`dry_run`). Its days are the go-live gate's dry-run evidence (src.orchestrator.go_live).

Sending a ticket (`submit`) is the only place the orchestrator reaches a broker. Right before the
order it checks, in this order: the ticket is the order that was approved (its fingerprint, worked
out again from what it holds); a broker is connected; a fresh quote the exchange stamped today; for
an entry, that the price has not run past the plan (beyond its stop or target, or more than half the
stop's distance from the planned entry), that its stop can be put on the exchange's price step and
that the account's margin covers it; then the risk gate in live mode (the live kill switch first,
then compliance with the exchange's own price band). Only then a market order, intraday (MIS). Any
refusal leaves the ticket `failed` with its reason; nothing is retried by itself except an exit and
a stop, which the trading loop tries again the next minute.

**Never two exits.** An order that closes a trade is sent only when every earlier one of that trade
has ended and it is for exactly the shares still held (src.engine.risk.live_exit). An exit cancels
the stop at the broker first, after its own checks have passed, and reads the order book until the
broker says how the stop ended: if the stop filled first, that was the exit.

**An order whose answer was lost** is `unknown`, never "refused": the ticket is written as such
before the order leaves, so a crash in between says so too. Every order carries a tag made from its
ticket, and `reconcile` looks for it in the broker's order book; only when it is not there after a
while is it said never to have arrived.

The position moves only when the broker confirms the fill (`reconcile`, from the order book), at the
broker's average price. An entry that filled in part has the rest cancelled, and the trade is the
part. Every change of a ticket is in the audit log. Stocks only: futures and option structures stay
on paper until the brokers' derivative orders are built (the adapters send every order to NSE's cash
market).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

import structlog
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.audit.service import write_audit_entry
from src.brokers.base import BrokerAdapter, BrokerOrder, OrderRequest, OrderSide, OrderType
from src.core.config import get_settings
from src.engine.paper_trading.quote_guard import exchange_stamp_problem
from src.engine.risk import live_exit
from src.engine.risk.compliance import ExchangeCircuitLimits
from src.models.orchestrator_live_order import OrchestratorLiveOrder
from src.models.orchestrator_trade import OrchestratorTrade
from src.orchestrator.house_limit import regulatory_provider

logger = structlog.get_logger(__name__)

ACTOR = "orchestrator"
AUTONOMOUS = "orchestrator (live autonomy)"
DRY_RUN = "orchestrator (dry run)"
PRODUCT = "MIS"  # intraday: the playbooks are flat by 15:10
# A ticket the broker may hold an order for.
AT_BROKER = ("submitted", "unknown")
REFUSED = "the broker refused the order"
TURNED_AWAY = "the broker is not taking calls just now"
SENDING = "it is being sent"
NOT_HELD = "the broker does not hold those shares any more"
NEVER_ARRIVED = "it never reached the broker: its order book does not have it"
# A stop that could not be sent is tried again each minute, this many times in all.
STOP_TRIES = 5
# How long to wait before each look at the order book after asking the broker to cancel (seconds).
CONFIRM_PAUSES = (0.0, 0.5, 1.0, 2.0)
# Words that say yes without naming anything: never a yes to a live order.
VAGUE = frozenset(
    {"Y", "YES", "OK", "OKAY", "APPROVE", "APPROVED", "CONFIRM", "GO", "SEND", "SURE", "DO IT",
     "YES TO ALL", "APPROVE ALL", "ALL", "YES ALL"}
)  # fmt: skip
AdapterFactory = Callable[[], BrokerAdapter | None]


class TicketRefused(Exception):
    """A person's decision that cannot be taken, and why (the API answers with it)."""

    def __init__(self, status: int, reason: str):
        self.status = status
        self.reason = reason
        super().__init__(reason)


def fingerprint(
    *, day: date, kind: str, symbol: str, side: str, quantity: int, product: str,
    plan: dict[str, Any],
) -> str:  # fmt: skip
    """What makes this order this order: worked out when the ticket is made and again right before
    it is sent, so a ticket that changed in between is never sent."""
    keys = ("entry", "stop", "target", "reason", "trade_id", "risk_fingerprint")
    body = {
        "day": day.isoformat(), "kind": kind, "symbol": symbol, "side": side,
        "quantity": quantity, "product": product, "plan": {k: plan.get(k) for k in keys},
    }  # fmt: skip
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:32]


def code_for(print_: str) -> str:
    """Four letters and digits from the fingerprint: what makes the approving words this order's."""
    return base64.b32encode(bytes.fromhex(print_[:10])).decode()[:4]


def phrase_for(side: str, quantity: int, symbol: str, code: str) -> str:
    return f"{side.upper()} {quantity} {symbol} {code}"


def normalised(text: str) -> str:
    return " ".join(text.upper().replace("“", "").replace("”", "").replace('"', "").split())


def phrase_problem(typed: str, ticket: OrchestratorLiveOrder) -> str | None:
    """Why these words do not approve this ticket, or None when they do."""
    said = normalised(typed)
    if not said:
        return f"Type the order's words to approve it: {ticket.phrase}."
    if said in VAGUE:
        return f"A yes must name the order. Type its words: {ticket.phrase}."
    if said != normalised(ticket.phrase):
        return f"Those words are not this order's. Type exactly: {ticket.phrase}."
    return None


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Entry:
    """What an entry ticket needs from the trade pipeline."""

    day: date
    run_id: uuid.UUID | None
    symbol: str
    side: str
    quantity: int
    words: str
    plan: dict[str, Any]
    dry_run: bool = False


async def open_entry(db: AsyncSession, entry: Entry, *, autonomous: bool) -> OrchestratorLiveOrder:
    """A live entry's ticket: waiting for a person's yes, or approved by live autonomy."""
    print_ = fingerprint(
        day=entry.day, kind="entry", symbol=entry.symbol, side=entry.side,
        quantity=entry.quantity, product=PRODUCT, plan=entry.plan,
    )  # fmt: skip
    code = code_for(print_)
    now = _now()
    ticket = OrchestratorLiveOrder(
        id=uuid.uuid4(),
        day=entry.day,
        run_id=entry.run_id,
        kind="entry",
        symbol=entry.symbol,
        side=entry.side,
        quantity=entry.quantity,
        product=PRODUCT,
        code=code,
        phrase=phrase_for(entry.side, entry.quantity, entry.symbol, code),
        fingerprint=print_,
        status="approved" if autonomous else "waiting",
        autonomous=autonomous,
        words=entry.words,
        plan=entry.plan,
        created_at=now,
        expires_at=now + timedelta(seconds=get_settings().orchestrator_ticket_seconds),
        decided_by=(DRY_RUN if entry.dry_run else AUTONOMOUS) if autonomous else None,
        decided_at=now if autonomous else None,
    )
    db.add(ticket)
    await db.flush()
    await write_audit_entry(
        db,
        actor=AUTONOMOUS if autonomous else ACTOR,
        action="orchestrator.live_order_approved"
        if autonomous
        else "orchestrator.live_order_waiting",
        entity_type="orchestrator_live_order",
        entity_id=str(ticket.id),
        details=_audit_details(ticket),
    )
    await db.commit()
    return ticket


async def open_exit(
    db: AsyncSession, *, day: date, run_id: uuid.UUID | None, trade_id: uuid.UUID, symbol: str,
    side: str, quantity: int, reason: str, words: str, approved_by: str | None,
    trigger: float | None = None,
) -> OrchestratorLiveOrder:  # fmt: skip
    """The ticket of an order that closes a trade: approved by its entry's yes, sent at once. With a
    `trigger` it is the trade's stop, which rests at the broker until the price gets there."""
    kind = "exit" if trigger is None else "stop"
    plan: dict[str, Any] = {"reason": reason, "trade_id": str(trade_id)}
    if trigger is not None:
        plan["stop"] = trigger
    print_ = fingerprint(
        day=day, kind=kind, symbol=symbol, side=side, quantity=quantity, product=PRODUCT,
        plan=plan,
    )  # fmt: skip
    code = code_for(print_)
    now = _now()
    ticket = OrchestratorLiveOrder(
        id=uuid.uuid4(), day=day, run_id=run_id, kind=kind, trade_id=trade_id, symbol=symbol,
        side=side, quantity=quantity, product=PRODUCT, code=code,
        phrase=phrase_for(side, quantity, symbol, code), fingerprint=print_, status="approved",
        autonomous=True, words=words, plan=plan, created_at=now, expires_at=None,
        decided_by=f"{ACTOR}: the entry's yes ({approved_by or 'unknown'})", decided_at=now,
    )  # fmt: skip
    db.add(ticket)
    await db.flush()
    await write_audit_entry(
        db, actor=ACTOR, action=f"orchestrator.live_{kind}_approved",
        entity_type="orchestrator_live_order", entity_id=str(ticket.id),
        details=_audit_details(ticket),
    )  # fmt: skip
    await db.commit()
    return ticket


def _audit_details(ticket: OrchestratorLiveOrder, **more: Any) -> dict[str, Any]:
    return {
        "kind": ticket.kind, "symbol": ticket.symbol, "side": ticket.side,
        "quantity": ticket.quantity, "product": ticket.product, "phrase": ticket.phrase,
        "fingerprint": ticket.fingerprint, "status": ticket.status, **more,
    }  # fmt: skip


async def decide(
    db: AsyncSession, ticket_id: uuid.UUID, *, actor: str, approve: bool, words: str = ""
) -> OrchestratorLiveOrder:
    """A person's yes or no to a waiting entry. A yes must be the ticket's own words; a ticket past
    its time has expired and takes neither."""
    ticket = await db.get(OrchestratorLiveOrder, ticket_id, with_for_update=True)
    if ticket is None:
        raise TicketRefused(404, "No such live order.")
    if ticket.status != "waiting":
        raise TicketRefused(409, f"This order is {ticket.status}, not waiting for a decision.")
    if ticket.expires_at is not None and _now() >= ticket.expires_at:
        ticket.status, ticket.reason = "expired", "Nobody approved it in time."
        await write_audit_entry(
            db, actor=ACTOR, action="orchestrator.live_order_expired",
            entity_type="orchestrator_live_order", entity_id=str(ticket.id),
            details=_audit_details(ticket),
        )  # fmt: skip
        await db.commit()
        raise TicketRefused(409, "This order expired before it was approved.")
    if approve:
        problem = phrase_problem(words, ticket)
        if problem:
            raise TicketRefused(422, problem)
    ticket.status = "approved" if approve else "declined"
    ticket.decided_by, ticket.decided_at = actor, _now()
    await write_audit_entry(
        db,
        actor=actor,
        action="orchestrator.live_order_approved"
        if approve
        else "orchestrator.live_order_declined",
        entity_type="orchestrator_live_order",
        entity_id=str(ticket.id),
        details=_audit_details(ticket),
    )
    await db.commit()
    return ticket


async def _fail(db: AsyncSession, ticket: OrchestratorLiveOrder, reason: str) -> None:
    ticket.status, ticket.reason = "failed", reason
    await write_audit_entry(
        db, actor=ACTOR, action="orchestrator.live_order_failed",
        entity_type="orchestrator_live_order", entity_id=str(ticket.id),
        details=_audit_details(ticket, reason=reason),
    )  # fmt: skip
    await db.commit()
    logger.warning("orchestrator.live_order_failed", ticket=str(ticket.id), reason=reason)


def _price_problem(ticket: OrchestratorLiveOrder, price: float) -> str | None:
    """An entry whose price has run past its plan is not the trade that was approved."""
    plan = ticket.plan
    entry, stop, target = plan.get("entry"), plan.get("stop"), plan.get("target")
    if not isinstance(entry, int | float) or not isinstance(stop, int | float):
        return "the ticket has no plan to check the price against"
    long = ticket.side == "buy"
    if (price <= stop) if long else (price >= stop):
        return f"the price {price:,.2f} is already past the stop {stop:,.2f}"
    if isinstance(target, int | float) and ((price >= target) if long else (price <= target)):
        return f"the price {price:,.2f} is already past the target {target:,.2f}"
    if abs(price - entry) > abs(entry - stop) / 2:
        return (
            f"the price {price:,.2f} has moved more than half the stop's distance from the planned "
            f"entry {entry:,.2f}"
        )
    return None


def capital_problem() -> str | None:
    """Without the live starting capital the live kill switch has nothing to measure a loss by: no
    live entry, and no going live."""
    if get_settings().live_starting_capital:
        return None
    return "the live starting capital is not set (Settings > Trading desk)"


def tag_of(ticket_id: uuid.UUID) -> str:
    """The mark a ticket's order carries in the broker's order book: 20 letters and digits, the most
    Kite keeps, so an order whose answer was lost can be found there."""
    return f"TO{ticket_id.hex[:18]}"


def stop_is_due(stops: Sequence[OrchestratorLiveOrder]) -> bool:
    """Whether a trade with none of these stops at the broker should be given one (now, or again).
    Not when the broker refused one or it was cancelled there: the app watches that one itself."""
    if len(stops) >= STOP_TRIES:
        return False
    return all(t.status == "failed" and not (t.reason or "").startswith(REFUSED) for t in stops)


def _seconds_since(then: datetime | None) -> float:
    return (_now() - then).total_seconds() if then is not None else 0.0


async def _entry_problem(
    ticket: OrchestratorLiveOrder, price: float, adapter: BrokerAdapter
) -> str | None:
    """What only an entry is held to: its plan's price, a stop the exchange takes, the margin."""
    problem = _price_problem(ticket, price)
    if problem:
        return problem
    try:
        step = await adapter.price_step(ticket.symbol)
        live_exit.trigger_for(ticket.side, float(ticket.plan["stop"]), step)
    except Exception as exc:  # noqa: BLE001 - no entry whose stop cannot be worked out
        return f"the stock's price step could not be read: {exc}"
    try:
        margin = await adapter.get_margin()
    except Exception as exc:  # noqa: BLE001
        return f"the account's margin could not be read: {exc}"
    need = price * ticket.quantity
    if margin.available_margin < need:
        return (
            f"the account has ₹{margin.available_margin:,.0f} of margin; this needs about "
            f"₹{need:,.0f}"
        )
    return None


async def _problem(
    db: AsyncSession, ticket: OrchestratorLiveOrder, adapter: BrokerAdapter
) -> str | None:
    """Every check before the broker, for any ticket: why it may not be sent now, or None."""
    from src.orchestration.kill_switch import KillSwitchTrippedError
    from src.orchestration.risk_gate import OrderIntentRejectedError, create_order_intent

    settings = get_settings()
    try:
        quote = await adapter.get_quote(ticket.symbol)
    except Exception as exc:  # noqa: BLE001 - any quote failure is an honest refusal
        return f"the broker's quote could not be read: {exc}"
    stale = exchange_stamp_problem(
        quote.exchange_time, now=_now(),
        max_age_seconds=settings.paper_quote_max_exchange_age_seconds,
    )  # fmt: skip
    if stale is not None:
        return f"the quote was refused: {stale}"
    price = quote.last_price
    ticket.quote_price = price
    if ticket.kind == "entry":
        problem = await _entry_problem(ticket, price, adapter)
        if problem:
            return problem
    if ticket.kind == "stop":
        trigger = float(ticket.plan["stop"])
        if live_exit.past_stop("buy" if ticket.side == "sell" else "sell", price, trigger):
            return f"the price {price:,.2f} is already at the stop {trigger:,.2f}"
    limits = (
        ExchangeCircuitLimits(lower=quote.lower_circuit, upper=quote.upper_circuit)
        if quote.lower_circuit is not None and quote.upper_circuit is not None
        else None
    )
    try:
        await create_order_intent(
            db,
            mode="live",
            symbol=ticket.symbol,
            side=ticket.side,
            quantity=ticket.quantity,
            proposed_price=price,
            reference_price=float(ticket.plan.get("reference") or price),
            # An exit closes the whole trade: nothing is left open for the position limit.
            proposed_position_value=price * ticket.quantity if ticket.kind == "entry" else 0.0,
            portfolio_value=settings.orchestrator_capital,
            regulatory_provider=regulatory_provider(),
            exchange_limits=limits,
            stop_loss_exit=ticket.kind != "entry" and ticket.plan.get("reason") == "stop",
        )
    except KillSwitchTrippedError as exc:
        return f"the live kill switch is tripped: {exc.reason}"
    except OrderIntentRejectedError as exc:
        return "the risk gate refused it: " + "; ".join(exc.reasons)
    return None


def _closing_orders(ticket: OrchestratorLiveOrder) -> Select[OrchestratorLiveOrder]:
    """The other orders that close this ticket's trade: its stops and exits, whatever became of
    them."""
    return select(OrchestratorLiveOrder).where(
        OrchestratorLiveOrder.trade_id == ticket.trade_id,
        OrchestratorLiveOrder.kind != "entry",
        OrchestratorLiveOrder.id != ticket.id,
    )


async def _clear_the_way(
    db: AsyncSession, ticket: OrchestratorLiveOrder, adapter: BrokerAdapter
) -> None:
    """An exit first ends what the broker still holds for its trade: the stop, or an exit that did
    not finish. (A stop cancels nothing.) Whether it worked, `_closing_problem` asks."""
    for other in (await db.execute(_closing_orders(ticket))).scalars().all():
        if other.status in AT_BROKER and other.broker_name == adapter.broker_name:
            await _end(db, other, adapter, "cancelled for the trade's exit")


async def _closing_problem(
    db: AsyncSession, ticket: OrchestratorLiveOrder, broker: str
) -> str | None:
    """Never two exits: why an order that closes a trade may not be sent, or None. Asked with the
    trade's row locked until the ticket is written as sent, so two orders cannot both pass."""
    trade = (
        await db.get(
            OrchestratorTrade, ticket.trade_id, with_for_update=True, populate_existing=True
        )
        if ticket.trade_id
        else None
    )
    if trade is None:
        return "the trade it closes is not in the records"
    if trade.status != "open":
        return "the trade it closes is closed already"
    where = (trade.details or {}).get("broker") or broker
    if where != broker:  # an exit at another broker would open a position there
        return f"the trade is at {where}, and the app is connected to {broker}"
    others = (await db.execute(_closing_orders(ticket))).scalars().all()
    held = live_exit.still_held(trade.quantity, (o.filled_quantity or 0 for o in others))
    return live_exit.closing_problem(
        ticket.quantity, held, sum(o.status in AT_BROKER for o in others)
    )


async def shares_at(adapter: BrokerAdapter, symbol: str) -> int | None:
    """The shares of a stock the broker holds for the day's trades, below zero when sold short.
    None when it does not say: the read failed, or it lists no such position (yet)."""
    try:
        positions = await adapter.get_positions()
    except Exception:  # noqa: BLE001 - says nothing about what is held
        logger.exception("orchestrator.live_positions_failed", symbol=symbol)
        return None
    here = [p.quantity for p in positions if p.symbol == symbol and p.product in (PRODUCT, None)]
    return sum(here) if here else None


async def submit(
    session_factory: async_sessionmaker[AsyncSession],
    ticket_id: uuid.UUID,
    adapter: BrokerAdapter | None,
    *,
    dry_run: bool = False,
) -> OrchestratorLiveOrder:
    """Sends an approved ticket to the broker, or says why not. The only place the orchestrator
    places an order. A dry run makes every check and stops before the order: the ticket ends
    `dry_run`, and nothing is sent."""
    async with session_factory() as db:
        ticket = await db.get(OrchestratorLiveOrder, ticket_id, with_for_update=True)
        if ticket is None:
            raise TicketRefused(404, "No such live order.")
        if ticket.status != "approved":
            return ticket
        if ticket.decided_by == DRY_RUN:
            dry_run = True  # a dry run's ticket is never sent, whoever asks
        again = fingerprint(
            day=ticket.day, kind=ticket.kind, symbol=ticket.symbol, side=ticket.side,
            quantity=ticket.quantity, product=ticket.product, plan=ticket.plan,
        )  # fmt: skip
        if again != ticket.fingerprint:
            await _fail(db, ticket, "the ticket is not the order that was approved")
            return ticket
        if ticket.kind == "entry" and ticket.expires_at and _now() >= ticket.expires_at:
            await _fail(db, ticket, "it was approved after its time ran out")
            return ticket
        if adapter is None:
            await _fail(db, ticket, "no broker is connected")
            return ticket
        problem = None
        if ticket.kind == "entry" and not dry_run:
            problem = capital_problem()
        problem = problem or await _problem(db, ticket, adapter)
        if problem is not None:
            await _fail(db, ticket, problem)
            return ticket
        if dry_run:
            ticket.status = "dry_run"
            await write_audit_entry(
                db, actor=ACTOR, action="orchestrator.live_order_dry_run",
                entity_type="orchestrator_live_order", entity_id=str(ticket.id),
                details=_audit_details(
                    ticket, broker=adapter.broker_name, quote=ticket.quote_price
                ),
            )  # fmt: skip
            await db.commit()
            return ticket
        await db.commit()  # the quote it was judged by; no lock is held while the broker is asked
        if ticket.kind == "exit":
            await _clear_the_way(db, ticket, adapter)
        there = await shares_at(adapter, ticket.symbol) if ticket.kind != "entry" else None
        return await _send(db, ticket, adapter, there)


async def _send(
    db: AsyncSession, ticket: OrchestratorLiveOrder, adapter: BrokerAdapter, there: int | None
) -> OrchestratorLiveOrder:
    """The order itself. `there`: the shares the broker holds, where it says.

    The ticket is written as `unknown` before the order leaves: if this process stops or the line
    drops before the answer, the order book is asked, and it is never sent again on a guess. The
    book may answer first (`reconcile`): then its word stands."""
    await db.refresh(ticket, with_for_update=True)
    if ticket.status != "approved":
        return ticket  # sent by another caller while this one was checking
    if ticket.kind != "entry":
        problem = await _closing_problem(db, ticket, adapter.broker_name)
        side = "buy" if ticket.side == "sell" else "sell"  # the trade's own
        if (
            problem is None
            and there is not None
            and live_exit.closed_elsewhere(side, ticket.quantity, there)
        ):
            problem = f"{NOT_HELD} ({abs(there)} of {ticket.quantity}): they were closed there"
        if problem is not None:
            await _fail(db, ticket, problem)
            return ticket
    ticket.status, ticket.reason = "unknown", SENDING
    ticket.broker_name, ticket.submitted_at = adapter.broker_name, _now()
    await _note(db, ticket, "orchestrator.live_order_sending", quote=ticket.quote_price)
    await db.commit()
    trigger = float(ticket.plan["stop"]) if ticket.kind == "stop" else None
    order = OrderRequest(
        symbol=ticket.symbol,
        side=OrderSide(ticket.side),
        quantity=ticket.quantity,
        order_type=OrderType.MARKET if trigger is None else OrderType.STOP_MARKET,
        product=ticket.product,
        trigger_price=trigger,
        tag=tag_of(ticket.id),
    )
    order_id, error = "", None
    try:
        order_id = (await adapter.place_order(order)).broker_order_id
    except Exception as exc:  # noqa: BLE001 - sorted below into "no" and "not known"
        error = exc
    await db.refresh(ticket, with_for_update=True)
    if ticket.status != "unknown":
        await db.commit()
        return ticket
    if error is not None and live_exit.was_refused(error):
        why = TURNED_AWAY if live_exit.was_turned_away(error) else REFUSED
        await _fail(db, ticket, f"{why}: {error}")
        return ticket
    if order_id:
        ticket.status, ticket.reason, ticket.broker_order_id = "submitted", None, order_id
        await _note(db, ticket, "orchestrator.live_order_submitted", quote=ticket.quote_price)
        logger.info("orchestrator.live_order_submitted", ticket=str(ticket.id))
    else:
        ticket.reason = f"the broker's answer was lost ({error or 'it gave no order number'})"
        ticket.submitted_at = _now()  # the order book is given its time from here
        await _note(db, ticket, "orchestrator.live_order_unknown", reason=ticket.reason)
        logger.warning("orchestrator.live_order_unknown", ticket=str(ticket.id), error=str(error))
    await db.commit()
    return ticket


async def _note(db: AsyncSession, ticket: OrchestratorLiveOrder, action: str, **more: Any) -> None:
    await write_audit_entry(
        db, actor=ACTOR, action=action, entity_type="orchestrator_live_order",
        entity_id=str(ticket.id),
        details=_audit_details(
            ticket, broker=ticket.broker_name, broker_order_id=ticket.broker_order_id, **more
        ),
    )  # fmt: skip


async def _order_book(adapter: BrokerAdapter) -> list[BrokerOrder] | None:
    """Today's orders at the broker; None when they could not be read (which says nothing about
    any of them)."""
    try:
        return await adapter.get_order_book()
    except Exception:  # noqa: BLE001 - tried again at the next look
        logger.exception("orchestrator.live_order_book_failed")
        return None


async def _settle(
    db: AsyncSession, ticket: OrchestratorLiveOrder, book: Sequence[BrokerOrder],
    ours: str | None = None,
) -> bool:  # fmt: skip
    """What the order book says of a ticket at the broker, written on it; whether it changed. An
    order still open stays `submitted`. `ours`: why the app itself cancelled it."""
    tag, number = tag_of(ticket.id), ticket.broker_order_id
    order = next(
        (
            o for o in book
            if o.tag == tag or (number and o.broker_order_id == number)
        ),
        None,
    )  # fmt: skip
    if order is None:
        kind = cast(live_exit.Kind, ticket.kind)
        waited = _seconds_since(ticket.submitted_at)
        if ticket.status != "unknown" or not live_exit.never_arrived(kind, waited):
            return False
        ticket.status, ticket.reason = "failed", NEVER_ARRIVED
        await _note(db, ticket, "orchestrator.live_order_failed", reason=NEVER_ARRIVED)
        return True
    found = ticket.status == "unknown"
    if found:
        ticket.status, ticket.reason = "submitted", None
        ticket.broker_order_id = order.broker_order_id
        await _note(db, ticket, "orchestrator.live_order_found")
    end = live_exit.end_of(order.status)
    filled = ticket.quantity if end == "filled" else order.filled_quantity
    if end == "open" or (filled and not order.average_price):
        return found  # still open, or filled without a price yet: read again
    ticket.filled_quantity = filled
    if filled:
        ticket.fill_price, ticket.filled_at = order.average_price, _now()
    ticket.status = end
    if end != "filled":
        said = f": {order.message}" if order.message else ""
        ticket.reason = ours if ours and end == "cancelled" else f"the broker says {end}{said}"
        if filled and ticket.kind == "entry":  # the trade is the part that filled
            ticket.status = "filled"
            ticket.reason = f"{filled} of {ticket.quantity} filled; the rest was cancelled"
    await _note(
        db, ticket, f"orchestrator.live_order_{ticket.status}", fill_price=ticket.fill_price,
        filled_quantity=filled,
    )  # fmt: skip
    return True


async def _end(
    db: AsyncSession, ticket: OrchestratorLiveOrder, adapter: BrokerAdapter, why: str
) -> None:
    """Cancels a ticket's order at the broker and reads the order book until the broker says how it
    ended: cancelled, or filled first. Not confirmed, the ticket stays as it was. Each step is
    committed before the broker is asked again: an audit entry holds the whole log until then."""
    book = await _order_book(adapter)
    if book is None:
        return
    await _settle(db, ticket, book)
    if ticket.status in AT_BROKER and ticket.broker_order_id:
        await _note(db, ticket, "orchestrator.live_order_cancelling", reason=why)
    await db.commit()
    if ticket.status not in AT_BROKER or not ticket.broker_order_id:
        return
    try:
        await adapter.cancel_order(ticket.broker_order_id)
    except Exception as exc:  # noqa: BLE001 - it may have filled this second: the book says
        logger.warning(
            "orchestrator.live_order_cancel_failed", ticket=str(ticket.id), error=str(exc)
        )
    for pause in CONFIRM_PAUSES:
        await asyncio.sleep(pause)
        book = await _order_book(adapter)
        if book is not None:
            await _settle(db, ticket, book, why)
            await db.commit()
            if ticket.status not in AT_BROKER:
                return


async def reconcile(
    session_factory: async_sessionmaker[AsyncSession], adapter: BrokerAdapter | None, day: date
) -> int:
    """Today's tickets at the broker, against its order book: filled at the broker's average price,
    rejected, cancelled, or never arrived. A market order that did not fill at once has the rest of
    it cancelled. Returns how many changed."""
    if adapter is None:
        return 0
    async with session_factory() as db:
        pending = (
            (
                await db.execute(
                    select(OrchestratorLiveOrder.id).where(
                        OrchestratorLiveOrder.day == day,
                        OrchestratorLiveOrder.status.in_(AT_BROKER),
                        OrchestratorLiveOrder.broker_name == adapter.broker_name,
                    )
                )
            )
            .scalars()
            .all()
        )
        if not pending:
            return 0
        book = await _order_book(adapter)
        if book is None:
            return 0
        changed = 0
        for ticket_id in pending:
            ticket = await db.get(
                OrchestratorLiveOrder, ticket_id, with_for_update=True, populate_existing=True
            )
            if ticket is not None and ticket.status in AT_BROKER:
                before = ticket.status
                await _settle(db, ticket, book)
                await db.commit()
                kind = cast(live_exit.Kind, ticket.kind)
                if ticket.status == "submitted" and live_exit.is_stuck(
                    kind, _seconds_since(ticket.submitted_at)
                ):
                    await _end(db, ticket, adapter, "it did not fill at once and was cancelled")
                changed += ticket.status != before
        return changed


async def drop(
    session_factory: async_sessionmaker[AsyncSession], ticket_id: uuid.UUID, reason: str
) -> OrchestratorLiveOrder:
    """An approved ticket that will not be sent after all."""
    async with session_factory() as db:
        ticket = await db.get(OrchestratorLiveOrder, ticket_id, with_for_update=True)
        if ticket is None:
            raise TicketRefused(404, "No such live order.")
        if ticket.status == "approved":
            await _fail(db, ticket, reason)
        return ticket


async def expire(session_factory: async_sessionmaker[AsyncSession], day: date) -> int:
    """Today's waiting entries past their time: expired, never sent."""
    async with session_factory() as db:
        late = (
            (
                await db.execute(
                    select(OrchestratorLiveOrder).where(
                        OrchestratorLiveOrder.day == day,
                        OrchestratorLiveOrder.status == "waiting",
                        OrchestratorLiveOrder.expires_at <= _now(),
                    )
                )
            )
            .scalars()
            .all()
        )
        for ticket in late:
            ticket.status, ticket.reason = "expired", "Nobody approved it in time."
            await write_audit_entry(
                db, actor=ACTOR, action="orchestrator.live_order_expired",
                entity_type="orchestrator_live_order", entity_id=str(ticket.id),
                details=_audit_details(ticket),
            )  # fmt: skip
        await db.commit()
        return len(late)


async def tickets_for(
    session_factory: async_sessionmaker[AsyncSession], day: date
) -> Sequence[OrchestratorLiveOrder]:
    async with session_factory() as db:
        return (
            (
                await db.execute(
                    select(OrchestratorLiveOrder)
                    .where(OrchestratorLiveOrder.day == day)
                    .order_by(OrchestratorLiveOrder.created_at)
                )
            )
            .scalars()
            .all()
        )


def default_adapter() -> BrokerAdapter | None:
    from src.brokers.factory import build_configured_adapter

    return build_configured_adapter()
