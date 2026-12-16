"""The orchestrator's live path (Phase 7): its live orders, as tickets.

In live mode (`orchestrator_mode`, read when a session starts) the trade pipeline runs exactly as on
paper up to the order (src.orchestrator.trading); its risk gate runs against the live kill switch.
Then, instead of a paper fill, the order becomes a ticket here:

- an **entry** waits for a person's yes (`waiting`), unless live autonomy is on
  (`orchestrator_live_autonomy`), in which case the orchestrator approves it itself. The yes must
  name the order: its exact words, such as ``BUY 44 SBIN K7Q2``, the code taken from the order's
  fingerprint. A vague "yes", "ok" or "approve all" is refused, as is a phrase for another order
  (day-trader-skill's broker rule). Unanswered, it expires after `orchestrator_ticket_seconds`;
- an **exit** (its stop, its target, the flat-by time, the session's end) carries the yes its entry
  was given and goes at once: a stop never waits for a person.

A **dry run** (`orchestrator_mode = dry_run`) runs the same path with no person's yes, and `submit`
stops just before the order: every check passes or the ticket says which failed, and nothing is
sent (`dry_run`). Its days are the go-live gate's dry-run evidence (src.orchestrator.go_live).

Sending a ticket (`submit`) is the only place the orchestrator reaches a broker. Right before the
order it checks, in this order: the ticket is the order that was approved (its fingerprint, worked
out again from what it holds); a broker is connected; a fresh quote the exchange stamped today; for
an entry, that the price has not run past the plan (beyond its stop or target, or more than half the
stop's distance from the planned entry) and that the account's margin covers it; then the risk gate
in live mode (the live kill switch first, then compliance with the exchange's own price band). Only
then a market order, intraday (MIS). Any refusal leaves the ticket `failed` with its reason; nothing
is retried by itself except an exit, which the trading loop tries again the next minute.

The position moves only when the broker confirms the fill (`reconcile`, from the order book), at the
broker's average price. Every change of a ticket is in the audit log. Stocks only: futures and
option structures stay on paper until the brokers' derivative orders are built (the adapters send
every order to NSE's cash market).
"""

from __future__ import annotations

import base64
import hashlib
import json
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.audit.service import write_audit_entry
from src.brokers.base import BrokerAdapter, OrderRequest, OrderSide, OrderType
from src.core.config import get_settings
from src.engine.paper_trading.quote_guard import exchange_stamp_problem
from src.engine.risk.compliance import ExchangeCircuitLimits, ReferenceTableRegulatoryDataProvider
from src.models.orchestrator_live_order import OrchestratorLiveOrder

logger = structlog.get_logger(__name__)

ACTOR = "orchestrator"
AUTONOMOUS = "orchestrator (live autonomy)"
DRY_RUN = "orchestrator (dry run)"
PRODUCT = "MIS"  # intraday: the playbooks are flat by 15:10
# Words that say yes without naming anything: never a yes to a live order.
VAGUE = frozenset(
    {"Y", "YES", "OK", "OKAY", "APPROVE", "APPROVED", "CONFIRM", "GO", "SEND", "SURE", "DO IT",
     "YES TO ALL", "APPROVE ALL", "ALL", "YES ALL"}
)  # fmt: skip
_REGULATORY = ReferenceTableRegulatoryDataProvider()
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
) -> OrchestratorLiveOrder:  # fmt: skip
    """An exit's ticket: approved by its entry's yes, sent at once."""
    plan = {"reason": reason, "trade_id": str(trade_id)}
    print_ = fingerprint(
        day=day, kind="exit", symbol=symbol, side=side, quantity=quantity, product=PRODUCT,
        plan=plan,
    )  # fmt: skip
    code = code_for(print_)
    now = _now()
    ticket = OrchestratorLiveOrder(
        id=uuid.uuid4(), day=day, run_id=run_id, kind="exit", trade_id=trade_id, symbol=symbol,
        side=side, quantity=quantity, product=PRODUCT, code=code,
        phrase=phrase_for(side, quantity, symbol, code), fingerprint=print_, status="approved",
        autonomous=True, words=words, plan=plan, created_at=now, expires_at=None,
        decided_by=f"{ACTOR}: the entry's yes ({approved_by or 'unknown'})", decided_at=now,
    )  # fmt: skip
    db.add(ticket)
    await db.flush()
    await write_audit_entry(
        db, actor=ACTOR, action="orchestrator.live_exit_approved",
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


async def submit(
    session_factory: async_sessionmaker[AsyncSession],
    ticket_id: uuid.UUID,
    adapter: BrokerAdapter | None,
    *,
    dry_run: bool = False,
) -> OrchestratorLiveOrder:
    """Sends an approved ticket to the broker, or says why not. The only broker call the
    orchestrator makes to place an order. A dry run makes every check and stops before the order:
    the ticket ends `dry_run`, and nothing is sent."""
    from src.orchestration.kill_switch import KillSwitchTrippedError
    from src.orchestration.risk_gate import OrderIntentRejectedError, create_order_intent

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
        try:
            quote = await adapter.get_quote(ticket.symbol)
        except Exception as exc:  # noqa: BLE001 - any quote failure is an honest refusal
            await _fail(db, ticket, f"the broker's quote could not be read: {exc}")
            return ticket
        stale = exchange_stamp_problem(
            quote.exchange_time,
            now=_now(),
            max_age_seconds=get_settings().paper_quote_max_exchange_age_seconds,
        )
        if stale is not None:
            await _fail(db, ticket, f"the quote was refused: {stale}")
            return ticket
        price = quote.last_price
        ticket.quote_price = price
        entry = ticket.kind == "entry"
        if entry:
            problem = _price_problem(ticket, price)
            if problem:
                await _fail(db, ticket, problem)
                return ticket
            try:
                margin = await adapter.get_margin()
            except Exception as exc:  # noqa: BLE001
                await _fail(db, ticket, f"the account's margin could not be read: {exc}")
                return ticket
            need = price * ticket.quantity
            if margin.available_margin < need:
                await _fail(
                    db, ticket,
                    f"the account has ₹{margin.available_margin:,.0f} of margin; this needs about "
                    f"₹{need:,.0f}",
                )  # fmt: skip
                return ticket
        limits = (
            ExchangeCircuitLimits(lower=quote.lower_circuit, upper=quote.upper_circuit)
            if quote.lower_circuit is not None and quote.upper_circuit is not None
            else None
        )
        settings = get_settings()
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
                proposed_position_value=price * ticket.quantity if entry else 0.0,
                portfolio_value=settings.orchestrator_capital,
                regulatory_provider=_REGULATORY,
                exchange_limits=limits,
                stop_loss_exit=not entry and ticket.plan.get("reason") == "stop",
            )
        except KillSwitchTrippedError as exc:
            await _fail(db, ticket, f"the live kill switch is tripped: {exc.reason}")
            return ticket
        except OrderIntentRejectedError as exc:
            await _fail(db, ticket, "the risk gate refused it: " + "; ".join(exc.reasons))
            return ticket
        if dry_run:
            ticket.status = "dry_run"
            await write_audit_entry(
                db, actor=ACTOR, action="orchestrator.live_order_dry_run",
                entity_type="orchestrator_live_order", entity_id=str(ticket.id),
                details=_audit_details(ticket, broker=adapter.broker_name, quote=price),
            )  # fmt: skip
            await db.commit()
            return ticket
        try:
            result = await adapter.place_order(
                OrderRequest(
                    symbol=ticket.symbol,
                    side=OrderSide(ticket.side),
                    quantity=ticket.quantity,
                    order_type=OrderType.MARKET,
                    product=ticket.product,
                )
            )
        except Exception as exc:  # noqa: BLE001 - every broker error honestly fails the ticket
            await _fail(db, ticket, f"the broker refused the order: {exc}")
            return ticket
        ticket.status = "submitted"
        ticket.broker_name = adapter.broker_name
        ticket.broker_order_id = result.broker_order_id
        ticket.submitted_at = _now()
        await write_audit_entry(
            db, actor=ACTOR, action="orchestrator.live_order_submitted",
            entity_type="orchestrator_live_order", entity_id=str(ticket.id),
            details=_audit_details(
                ticket, broker=adapter.broker_name, broker_order_id=result.broker_order_id,
                quote=price,
            ),
        )  # fmt: skip
        await db.commit()
        logger.info("orchestrator.live_order_submitted", ticket=str(ticket.id))
        return ticket


_OUTCOMES = {"COMPLETE": "filled", "REJECTED": "rejected", "CANCELLED": "cancelled"}


async def reconcile(
    session_factory: async_sessionmaker[AsyncSession], adapter: BrokerAdapter | None, day: date
) -> int:
    """Today's submitted tickets, against the broker's order book: filled at the broker's average
    price, rejected or cancelled. An order still open stays submitted. Returns how many changed."""
    if adapter is None:
        return 0
    async with session_factory() as db:
        pending = (
            (
                await db.execute(
                    select(OrchestratorLiveOrder).where(
                        OrchestratorLiveOrder.day == day,
                        OrchestratorLiveOrder.status == "submitted",
                        OrchestratorLiveOrder.broker_name == adapter.broker_name,
                    )
                )
            )
            .scalars()
            .all()
        )
        if not pending:
            return 0
        try:
            book = {o.broker_order_id: o for o in await adapter.get_order_book()}
        except Exception:  # noqa: BLE001 - tried again the next minute
            logger.exception("orchestrator.live_order_book_failed")
            return 0
        changed = 0
        for ticket in pending:
            order = book.get(ticket.broker_order_id or "")
            outcome = _OUTCOMES.get(order.status.strip().upper()) if order else None
            if order is None or outcome is None:
                continue
            if outcome == "filled" and not order.average_price:
                continue  # complete without a price: read again next minute
            ticket.status = outcome
            if outcome == "filled":
                ticket.fill_price, ticket.filled_at = order.average_price, _now()
            else:
                ticket.reason = f"the broker says {order.status.lower()}"
            await write_audit_entry(
                db, actor=ACTOR, action=f"orchestrator.live_order_{outcome}",
                entity_type="orchestrator_live_order", entity_id=str(ticket.id),
                details=_audit_details(ticket, fill_price=ticket.fill_price),
            )  # fmt: skip
            changed += 1
        await db.commit()
        return changed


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
