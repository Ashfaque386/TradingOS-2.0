"""Phase 7: the orchestrator's live path. A live entry becomes a ticket that waits for a yes naming
it (or goes on live autonomy), is checked again right before the broker, opens its trade only at the
broker's fill, and exits through the broker at once; the API that approves or declines; and what a
restart keeps."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from src.brokers.base import (
    BrokerOrder,
    BrokerOrderResult,
    BrokerPosition,
    BrokerQuote,
    BrokerRequestError,
    InstrumentNotFoundError,
    MarginInfo,
    OrderSide,
    OrderType,
)
from src.core.config import get_settings
from src.core.roles import Role
from src.engine.risk.circuit_breaker import BrokerServerError
from src.models.audit_log import AuditLog
from src.models.kill_switch_state import KillSwitchState
from src.models.orchestrator_live_order import OrchestratorLiveOrder
from src.models.orchestrator_trade import OrchestratorTrade
from src.orchestrator import alerts, live
from src.orchestrator.loop import regular_session
from src.orchestrator.sources import IST
from src.orchestrator.states import state_at
from src.orchestrator.trading import Trader
from tests.test_orchestrator_trading import (
    DAY,
    PASSWORD,
    a_signal,
    at,
    lenient,  # noqa: F401 - a fixture
    opened,
    upco_source,
)


class FakeBroker:
    """A pretend broker: what it is sent is kept, and a test says what becomes of it. Nothing here
    reaches a real one."""

    broker_name = "zerodha"

    def __init__(self, price: float = 1000.5, margin: float = 10_000_000.0) -> None:
        self.price, self.margin, self.step = price, margin, 0.05
        self.placed: list = []
        self.orders: dict[str, tuple] = {}  # number -> (status, average price[, how many filled])
        self.stamp: datetime | None = None
        self.refuse: str | None = None  # every order
        self.refuse_stops: str | None = None
        # what happens to the answer: "arrived" (the broker has the order), "vanished" (it has not)
        self.lose: str | None = None
        self.cancelled: list[str] = []
        self.on_cancel: dict[str, tuple] = {}  # what an order turns out to be when cancelled
        self.book_down = False
        self.outside: dict[str, int] = {}  # shares bought or sold there without the app
        self.positions_down = False

    async def get_positions(self) -> list[BrokerPosition]:
        if self.positions_down:
            raise BrokerServerError(503, "zerodha GET /portfolio/positions: unreachable")
        held = dict(self.outside)
        for (status, _, *filled), order in zip(self.orders.values(), self.placed, strict=True):
            done = order.quantity if status == "COMPLETE" else (filled[0] if filled else 0)
            sign = 1 if order.side == OrderSide.BUY else -1
            if done:
                held[order.symbol] = held.get(order.symbol, 0) + sign * done
        return [BrokerPosition(s, q, 0.0, 0.0, "MIS") for s, q in held.items()]

    async def get_quote(self, symbol: str) -> BrokerQuote:
        return BrokerQuote(
            symbol, self.price, None, None, datetime.now(UTC), exchange_time=self.stamp,
            lower_circuit=self.price * 0.9, upper_circuit=self.price * 1.1,
        )  # fmt: skip

    async def get_margin(self) -> MarginInfo:
        return MarginInfo(self.margin, 0.0, {})

    async def price_step(self, symbol: str) -> float:
        if not self.step:
            raise InstrumentNotFoundError("zerodha", symbol)
        return self.step

    async def place_order(self, order) -> BrokerOrderResult:
        stop = order.order_type == OrderType.STOP_MARKET
        if self.refuse or (stop and self.refuse_stops):
            raise BrokerRequestError(400, self.refuse or self.refuse_stops)
        if self.lose == "vanished":
            raise BrokerServerError(503, "zerodha POST /orders/regular: unreachable")
        oid = f"OID{len(self.placed) + 1}"
        self.placed.append(order)
        self.orders[oid] = ("TRIGGER PENDING" if stop else "OPEN", None)
        if self.lose == "arrived":
            raise BrokerServerError(503, "zerodha POST /orders/regular: unreachable")
        return BrokerOrderResult(oid, "submitted", {})

    async def cancel_order(self, oid: str) -> BrokerOrderResult:
        self.cancelled.append(oid)
        self.orders[oid] = self.on_cancel.get(oid, ("CANCELLED", None))
        return BrokerOrderResult(oid, "cancelled", {})

    async def get_order_book(self) -> list[BrokerOrder]:
        if self.book_down:
            raise BrokerServerError(503, "zerodha GET /orders: unreachable")
        rows = []
        for (oid, now), order in zip(self.orders.items(), self.placed, strict=True):
            status, price, *filled = now
            rows.append(
                BrokerOrder(
                    oid, order.symbol, order.side, order.quantity, status, price,
                    filled_quantity=filled[0] if filled else 0, tag=order.tag,
                )
            )  # fmt: skip
        return rows

    def fill(self, oid: str, price: float) -> None:
        self.orders[oid] = ("COMPLETE", price)


@pytest.fixture
def live_mode(monkeypatch, lenient):  # noqa: F811 - the fixture above
    s = get_settings()
    monkeypatch.setattr(s, "orchestrator_mode", "live")
    monkeypatch.setattr(s, "orchestrator_live_autonomy", "off")
    monkeypatch.setattr(s, "orchestrator_ticket_seconds", 120)
    monkeypatch.setattr(s, "paper_quote_max_exchange_age_seconds", 0)
    monkeypatch.setattr(s, "live_starting_capital", 500_000.0)
    monkeypatch.setattr(live, "CONFIRM_PAUSES", (0.0, 0.0))
    return s


def live_trader(db_session_factory, broker: FakeBroker | None) -> Trader:
    trader = Trader(db_session_factory, mode="live", run_id=None)
    trader.adapter_factory = lambda: broker
    return trader


async def the_ticket(db_session_factory, kind: str = "entry") -> OrchestratorLiveOrder:
    async with db_session_factory() as db:
        return (
            await db.execute(
                select(OrchestratorLiveOrder).where(OrchestratorLiveOrder.kind == kind)
            )
        ).scalar_one()


async def actions(db_session_factory) -> list[str]:
    async with db_session_factory() as db:
        return list(
            (await db.execute(select(AuditLog.action).order_by(AuditLog.sequence))).scalars()
        )


def st(now: datetime):
    return state_at(now, regular_session(DAY))


# ---------------------------------------------------------------- the words that approve


def test_a_yes_must_name_the_order():
    print_ = live.fingerprint(
        day=DAY, kind="entry", symbol="SBIN", side="buy", quantity=44, product="MIS",
        plan={"entry": 1120.0, "stop": 1115.0, "target": 1130.0},
    )  # fmt: skip
    code = live.code_for(print_)
    assert len(code) == 4 and code.isalnum() and code == code.upper()
    ticket = OrchestratorLiveOrder(phrase=live.phrase_for("buy", 44, "SBIN", code))
    assert ticket.phrase == f"BUY 44 SBIN {code}"
    assert live.phrase_problem(f"  buy 44   sbin {code.lower()} ", ticket) is None
    assert live.phrase_problem(f"“BUY 44 SBIN {code}”", ticket) is None
    for vague in ("yes", "OK", "approve all", "Yes to all", "go"):
        assert "must name the order" in live.phrase_problem(vague, ticket)
    assert "not this order's" in live.phrase_problem(f"BUY 45 SBIN {code}", ticket)
    assert "Type the order's words" in live.phrase_problem("", ticket)
    other = live.fingerprint(
        day=DAY, kind="entry", symbol="SBIN", side="buy", quantity=45, product="MIS",
        plan={"entry": 1120.0, "stop": 1115.0, "target": 1130.0},
    )  # fmt: skip
    assert other != print_


# ---------------------------------------------------------------- an entry, end to end


async def test_a_live_entry_waits_is_approved_filled_and_exits_through_the_broker(
    db_session_factory, live_mode
):
    """The whole way with a broker that refuses the stop: the app watches the stop itself."""
    broker = FakeBroker()
    broker.refuse_stops = "stops are not taken"
    source = upco_source([1001.0] * 10 + [994.0] * 5)
    trader = live_trader(db_session_factory, broker)
    out = await opened(trader, source, a_signal())
    assert [(d.step, d.verdict) for d in out][-2:] == [("risk", "pass"), ("order", "waiting")]
    ticket = await the_ticket(db_session_factory)
    assert (ticket.status, ticket.side, ticket.product, ticket.autonomous) == (
        "waiting", "buy", "MIS", False,
    )  # fmt: skip
    assert ticket.phrase in out[-1].reason and "Waiting for your yes" in out[-1].reason
    assert ticket.expires_at - ticket.created_at == timedelta(seconds=120)
    assert ticket.plan["stop"] == 995.0 and ticket.plan["target"] == 1010.0
    level, title, _ = alerts.message(out[-1])
    assert level.value == "approval" and title == "Live order waiting for your yes — UPCO"
    assert broker.placed == []
    async with db_session_factory() as db:
        assert (await db.execute(select(OrchestratorTrade))).first() is None

    async with db_session_factory() as db:  # a vague yes, and another order's words
        with pytest.raises(live.TicketRefused) as vague:
            await live.decide(db, ticket.id, actor="admin@x", approve=True, words="yes")
        assert vague.value.status == 422
        with pytest.raises(live.TicketRefused):
            await live.decide(
                db, ticket.id, actor="admin@x", approve=True, words=ticket.phrase + "X"
            )
    async with db_session_factory() as db:
        approved = await live.decide(
            db, ticket.id, actor="admin@x", approve=True, words=ticket.phrase.lower()
        )
    assert approved.status == "approved" and approved.decided_by == "admin@x"
    sent = await live.submit(db_session_factory, ticket.id, broker)
    assert sent.status == "submitted" and sent.broker_order_id == "OID1"
    order = broker.placed[0]
    assert (order.symbol, order.side, order.quantity, order.product, order.order_type.value) == (
        "UPCO", OrderSide.BUY, ticket.quantity, "MIS", "market",
    )  # fmt: skip

    broker.fill("OID1", 1000.6)
    said = await trader.manage(source, at(10, 1), st(at(10, 1)))
    assert [(d.step, d.verdict) for d in said] == [("order", "filled"), ("stop", "watched")]
    assert "the broker's fill" in said[0].reason and "₹1,000.60" in said[0].reason
    assert "stops are not taken" in said[1].reason and "watches the stop at ₹995.00" in (
        said[1].reason
    )
    assert alerts.message(said[1])[1] == "Live stop not at the broker — UPCO"
    async with db_session_factory() as db:
        row = (await db.execute(select(OrchestratorTrade))).scalar_one()
    assert (row.mode, row.status, row.entry_price, row.stop) == ("live", "open", 1000.6, 995.0)
    assert row.details["approved_by"] == "admin@x" and row.price_source == "the broker's fill"
    assert (await the_ticket(db_session_factory)).trade_id == row.id

    exits = []  # the stop: an exit ticket, sent at once
    now = at(10, 2)
    while now <= at(10, 20) and not exits:
        exits = [d for d in await trader.manage(source, now, st(now)) if d.step == "exit"]
        now += timedelta(minutes=1)
    assert [(d.step, d.verdict) for d in exits] == [("exit", "sent")]
    exit_ticket = await the_ticket(db_session_factory, "exit")
    assert (exit_ticket.side, exit_ticket.status, exit_ticket.plan["reason"]) == (
        "sell", "submitted", "stop",
    )  # fmt: skip
    assert exit_ticket.decided_by == "orchestrator: the entry's yes (admin@x)"
    async with db_session_factory() as db:  # a refused stop is not asked for again each minute
        stops = select(OrchestratorLiveOrder).where(OrchestratorLiveOrder.kind == "stop")
        assert len((await db.execute(stops)).scalars().all()) == 1
    assert await trader.manage(source, now, st(now)) == []  # not sent twice
    broker.fill("OID2", 994.5)
    closed = await trader.manage(source, now, st(now))
    assert [(d.step, d.verdict) for d in closed] == [("exit", "stop")]
    assert alerts.message(closed[0])[1] == "Live exit — UPCO"
    async with db_session_factory() as db:
        row = (await db.execute(select(OrchestratorTrade))).scalar_one()
    assert (row.status, row.exit_price, row.exit_reason) == ("closed", 994.5, "stop")
    assert row.net_pnl == pytest.approx((994.5 - 1000.6) * row.quantity - row.costs)
    assert [a for a in await actions(db_session_factory) if a.startswith("orchestrator.")] == [
        "orchestrator.live_order_waiting",
        "orchestrator.live_order_approved",
        "orchestrator.live_order_sending",
        "orchestrator.live_order_submitted",
        "orchestrator.live_order_filled",
        "orchestrator.live_stop_approved",
        "orchestrator.live_order_sending",
        "orchestrator.live_order_failed",
        "orchestrator.live_exit_approved",
        "orchestrator.live_order_sending",
        "orchestrator.live_order_submitted",
        "orchestrator.live_order_filled",
    ]


async def test_an_exit_worth_more_than_the_position_cap_is_still_sent(
    db_session_factory, live_mode
):
    """A short's buy-back at its stop is worth more than the short was at entry; the exit leaves
    nothing open, so the position limit does not hold it (found on paper, 2026-12-16)."""
    broker = FakeBroker(price=1010.0)
    trade_id = uuid.uuid4()
    async with db_session_factory() as db:
        db.add(
            OrchestratorTrade(
                id=trade_id, day=DAY, mode="live", playbook="orb", symbol="UPCO", side="sell",
                quantity=50, entry_at=datetime.now(UTC), entry_price=1000.0, stop=1010.0,
                target=980.0, flat_by="15:10", status="open", costs=0.0, details={},
                instrument="equity", lot_size=1, legs=[], entry_value=1000.0, price_source="t",
                modelled=False,
            )
        )  # fmt: skip
        await db.commit()
        ticket = await live.open_exit(
            db, day=DAY, run_id=None, trade_id=trade_id, symbol="UPCO", side="buy",
            quantity=50, reason="stop", words="Buy back 50 UPCO at market, live: its stop.",
            approved_by="admin@x",
        )  # fmt: skip
    assert 50 * 1010.0 > live_mode.orchestrator_capital * 0.10  # over the 10% cap
    sent = await live.submit(db_session_factory, ticket.id, broker)
    assert (sent.status, sent.reason) == ("submitted", None)
    assert broker.placed[0].quantity == 50


async def test_live_autonomy_sends_it_at_once(db_session_factory, live_mode, monkeypatch):
    monkeypatch.setattr(get_settings(), "orchestrator_live_autonomy", "on")
    broker = FakeBroker()
    out = await opened(
        live_trader(db_session_factory, broker), upco_source([1001.0] * 5), a_signal()
    )
    assert (out[-1].step, out[-1].verdict) == ("order", "submitted")
    assert "on live autonomy" in out[-1].reason and len(broker.placed) == 1
    ticket = await the_ticket(db_session_factory)
    assert ticket.autonomous and ticket.decided_by == live.AUTONOMOUS


async def test_an_unanswered_entry_expires_and_takes_no_decision(db_session_factory, live_mode):
    broker = FakeBroker()
    trader = live_trader(db_session_factory, broker)
    source = upco_source([1001.0] * 5)
    await opened(trader, source, a_signal())
    ticket = await the_ticket(db_session_factory)
    async with db_session_factory() as db:
        await db.execute(
            update(OrchestratorLiveOrder).values(
                expires_at=datetime.now(UTC) - timedelta(seconds=1)
            )
        )
        await db.commit()
    said = await trader.manage(source, at(10, 1), st(at(10, 1)))
    assert [(d.step, d.verdict) for d in said] == [("order", "expired")]
    assert alerts.message(said[0])[0].value == "approval"
    async with db_session_factory() as db:
        with pytest.raises(live.TicketRefused) as late:
            await live.decide(db, ticket.id, actor="a", approve=True, words=ticket.phrase)
    assert late.value.status == 409 and broker.placed == []


async def test_a_decline_is_never_sent(db_session_factory, live_mode):
    broker = FakeBroker()
    trader = live_trader(db_session_factory, broker)
    source = upco_source([1001.0] * 5)
    await opened(trader, source, a_signal())
    ticket = await the_ticket(db_session_factory)
    async with db_session_factory() as db:
        await live.decide(db, ticket.id, actor="risk@x", approve=False)
    said = await trader.manage(source, at(10, 1), st(at(10, 1)))
    assert [(d.step, d.verdict) for d in said] == [("order", "declined")]
    assert "Declined by risk@x" in said[0].reason and broker.placed == []
    assert await live.submit(db_session_factory, ticket.id, broker) is not None
    assert broker.placed == []


async def _approved(db_session_factory, broker, **trader_kwargs) -> OrchestratorLiveOrder:
    await opened(live_trader(db_session_factory, broker), upco_source([1001.0] * 5), a_signal())
    ticket = await the_ticket(db_session_factory)
    async with db_session_factory() as db:
        return await live.decide(db, ticket.id, actor="a", approve=True, words=ticket.phrase)


@pytest.mark.parametrize(
    ("price", "margin", "why"),
    [
        (994.0, 1e7, "already past the stop"),
        (1011.0, 1e7, "already past the target"),
        (1003.0, 1e7, "more than half the stop's distance"),
        (1000.5, 1000.0, "of margin; this needs about"),
    ],
)
async def test_an_entry_is_refused_when_the_price_ran_or_margin_is_short(
    db_session_factory, live_mode, price, margin, why
):
    broker = FakeBroker(price=price, margin=margin)
    ticket = await _approved(db_session_factory, broker)
    sent = await live.submit(db_session_factory, ticket.id, broker)
    assert sent.status == "failed" and why in sent.reason and broker.placed == []
    assert "orchestrator.live_order_failed" in await actions(db_session_factory)


async def test_no_broker_a_stale_quote_or_the_kill_switch_refuse_it(db_session_factory, live_mode):
    broker = FakeBroker()
    ticket = await _approved(db_session_factory, broker)
    assert (
        "no broker is connected" in (await live.submit(db_session_factory, ticket.id, None)).reason
    )

    async def again() -> OrchestratorLiveOrder:
        async with db_session_factory() as db:
            await db.execute(update(OrchestratorLiveOrder).values(status="approved", reason=None))
            await db.commit()
        return await live.submit(db_session_factory, ticket.id, broker)

    broker.stamp = datetime.now(UTC) - timedelta(days=2)
    assert "the quote was refused" in (await again()).reason
    broker.stamp = None
    async with db_session_factory() as db:  # the risk gate made the live switch's row already
        await db.execute(
            update(KillSwitchState)
            .where(KillSwitchState.mode == "live")
            .values(tripped=True, trip_reason="drill")
        )
        await db.commit()
    refused = await again()
    assert "the live kill switch is tripped" in refused.reason and broker.placed == []


async def test_the_approved_largest_position_holds_right_before_the_broker(
    db_session_factory, live_mode, monkeypatch
):
    """A ticket sized to an approved 20% passes; one approved before the limit came back down to 10%
    is judged by the limit in force when it is sent."""
    monkeypatch.setattr(live_mode, "orchestrator_max_position_pct", 20.0)
    broker = FakeBroker()
    ticket = await _approved(db_session_factory, broker)
    assert ticket.quantity * broker.price > live_mode.orchestrator_capital * 0.10
    monkeypatch.setattr(live_mode, "orchestrator_max_position_pct", 10.0)
    refused = await live.submit(db_session_factory, ticket.id, broker)
    assert refused.status == "failed" and broker.placed == []
    assert "house single-position limit 10.00%" in refused.reason
    async with db_session_factory() as db:
        await db.execute(update(OrchestratorLiveOrder).values(status="approved", reason=None))
        await db.commit()
    monkeypatch.setattr(live_mode, "orchestrator_max_position_pct", 20.0)
    sent = await live.submit(db_session_factory, ticket.id, broker)
    assert (sent.status, broker.placed[0].quantity) == ("submitted", ticket.quantity)


async def test_a_changed_ticket_or_a_broker_refusal_is_not_sent(db_session_factory, live_mode):
    broker = FakeBroker()
    ticket = await _approved(db_session_factory, broker)
    async with db_session_factory() as db:
        await db.execute(update(OrchestratorLiveOrder).values(quantity=ticket.quantity * 10))
        await db.commit()
    changed = await live.submit(db_session_factory, ticket.id, broker)
    assert changed.reason == "the ticket is not the order that was approved"
    async with db_session_factory() as db:
        await db.execute(
            update(OrchestratorLiveOrder).values(quantity=ticket.quantity, status="approved")
        )
        await db.commit()
    broker.refuse = "RMS: margin exceeds"
    refused = await live.submit(db_session_factory, ticket.id, broker)
    assert "the broker refused the order: RMS: margin exceeds" in refused.reason


async def test_a_rejected_order_is_said_and_opens_nothing(db_session_factory, live_mode):
    broker = FakeBroker()
    trader = live_trader(db_session_factory, broker)
    source = upco_source([1001.0] * 5)
    await opened(trader, source, a_signal())
    ticket = await the_ticket(db_session_factory)
    async with db_session_factory() as db:
        await live.decide(db, ticket.id, actor="a", approve=True, words=ticket.phrase)
    await live.submit(db_session_factory, ticket.id, broker)
    assert await trader.manage(source, at(10, 1), st(at(10, 1))) != []  # submitted, said
    broker.orders["OID1"] = ("REJECTED", None)
    said = await trader.manage(source, at(10, 2), st(at(10, 2)))
    assert [(d.step, d.verdict) for d in said] == [("order", "rejected")]
    assert "the broker says rejected" in said[0].reason
    async with db_session_factory() as db:
        assert (await db.execute(select(OrchestratorTrade))).first() is None


async def test_an_approved_entry_the_api_did_not_send_is_sent_by_the_loop(
    db_session_factory, live_mode
):
    broker = FakeBroker()
    trader = live_trader(db_session_factory, broker)
    source = upco_source([1001.0] * 5)
    await opened(trader, source, a_signal())
    ticket = await the_ticket(db_session_factory)
    async with db_session_factory() as db:
        await live.decide(db, ticket.id, actor="a", approve=True, words=ticket.phrase)
    said = await trader.manage(source, at(10, 1), st(at(10, 1)))
    assert [(d.step, d.verdict) for d in said] == [("order", "submitted")]
    assert len(broker.placed) == 1


async def test_live_trades_stocks_only(db_session_factory, live_mode, monkeypatch):
    from src.orchestrator import instruments as ins

    trader = live_trader(db_session_factory, FakeBroker())

    async def a_future(*args, **kwargs):
        return ins.Position(
            "future", "UPCO26DECFUT", lot_size=10, price_source="modelled", modelled=True
        )

    monkeypatch.setattr(trader, "_position", a_future)
    out = await opened(trader, upco_source([1001.0] * 5), a_signal())
    assert (out[-1].step, out[-1].verdict) == ("order", "blocked")
    assert "stocks only" in out[-1].reason


async def test_a_restart_keeps_the_tickets_and_an_exit_at_the_broker(db_session_factory, live_mode):
    broker = FakeBroker()
    broker.refuse_stops = "stops are not taken"
    trader = live_trader(db_session_factory, broker)
    source = upco_source([1001.0] * 10 + [994.0] * 5)
    await opened(trader, source, a_signal())
    ticket = await the_ticket(db_session_factory)
    async with db_session_factory() as db:
        await live.decide(db, ticket.id, actor="a", approve=True, words=ticket.phrase)
    await live.submit(db_session_factory, ticket.id, broker)
    broker.fill("OID1", 1000.6)
    now = at(10, 1)
    while not await the_exit(db_session_factory) and now < at(10, 30):
        await trader.manage(source, now, st(now))
        now += timedelta(minutes=1)

    again = live_trader(db_session_factory, broker)
    again.start_day(DAY, {"fno_ban": frozenset(), "results": frozenset()})
    assert await again.resume() == 1
    assert "UPCO" in again.book.taken and again.book.open["UPCO"].exiting is not None
    assert await again.manage(source, now, st(now)) == []  # nothing said twice, nothing resent
    assert len(broker.placed) == 2


async def the_exit(db_session_factory) -> OrchestratorLiveOrder | None:
    async with db_session_factory() as db:
        return (
            await db.execute(
                select(OrchestratorLiveOrder).where(OrchestratorLiveOrder.kind == "exit")
            )
        ).scalar_one_or_none()


async def test_the_mode_is_read_when_a_session_starts(monkeypatch):
    from src.orchestrator import scheduler

    class Loop:
        mode = "paper"

        class trader:  # noqa: N801 - a stand-in
            book = None

        async def tick(self, now, enabled):
            return []

    loop = Loop()
    monkeypatch.setattr(get_settings(), "orchestrator_mode", "live")
    await scheduler.tick_job(loop)  # no session under way: read
    assert loop.mode == "live"
    loop.trader.book = type("B", (), {"day": datetime.now(IST).date()})()
    monkeypatch.setattr(get_settings(), "orchestrator_mode", "paper")
    await scheduler.tick_job(loop)  # a session under way: kept until the next
    assert loop.mode == "live"


# ---------------------------------------------------------------- the API


async def _token(client, make_user, email: str, role: Role) -> dict[str, str]:
    await make_user(email, PASSWORD, role)
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def test_the_api_lists_approves_by_its_words_and_declines(
    client, make_user, db_session_factory, live_mode, monkeypatch
):
    from src.api.routes import orchestrator as routes

    broker = FakeBroker()
    monkeypatch.setattr(routes, "live_adapter_factory", lambda: broker)
    await opened(live_trader(db_session_factory, broker), upco_source([1001.0] * 5), a_signal())
    first = await the_ticket(db_session_factory)
    async with db_session_factory() as db:  # a second waiting ticket, to decline
        second = OrchestratorLiveOrder(
            id=uuid.uuid4(), day=first.day, kind="entry", symbol="DOWNCO", side="sell",
            quantity=5, product="MIS", code="ABCD", phrase="SELL 5 DOWNCO ABCD",
            fingerprint="x" * 32, status="waiting", autonomous=False, words="Sell 5 DOWNCO.",
            plan={}, expires_at=datetime.now(UTC) + timedelta(minutes=2),
        )  # fmt: skip
        db.add(second)
        await db.commit()
    risk = await _token(client, make_user, "live-risk@example.com", Role.RISK_MANAGER)
    pm = await _token(client, make_user, "live-pm@example.com", Role.PORTFOLIO_MANAGER)
    listed = (await client.get(f"/api/v1/orchestrator/live-orders?day={DAY}", headers=pm)).json()
    assert [t["symbol"] for t in listed] == ["UPCO", "DOWNCO"]
    assert listed[0]["phrase"] == first.phrase and listed[0]["status"] == "waiting"
    base = "/api/v1/orchestrator/live-orders"
    assert (
        await client.post(f"{base}/{first.id}/approve", json={"words": first.phrase}, headers=pm)
    ).status_code == 403
    vague = await client.post(f"{base}/{first.id}/approve", json={"words": "ok"}, headers=risk)
    assert vague.status_code == 422 and "must name the order" in vague.json()["detail"]
    sent = await client.post(
        f"{base}/{first.id}/approve", json={"words": first.phrase}, headers=risk
    )
    assert sent.status_code == 200 and sent.json()["status"] == "submitted"
    assert sent.json()["decided_by"] == "live-risk@example.com" and len(broker.placed) == 1
    twice = await client.post(
        f"{base}/{first.id}/approve", json={"words": first.phrase}, headers=risk
    )
    assert twice.status_code == 409
    no = await client.post(f"{base}/{second.id}/decline", headers=risk)
    assert no.json()["status"] == "declined"
    assert (await client.post(f"{base}/{second.id}/decline", headers=risk)).status_code == 409
    assert (await client.post(f"{base}/{uuid.uuid4()}/decline", headers=risk)).status_code == 404
    done = await actions(db_session_factory)
    assert (
        "orchestrator.live_order_declined" in done and "orchestrator.live_order_submitted" in done
    )
