"""A live trade's stop at the broker, and never two exits: against a pretend broker that refuses,
loses the answer, fills in part, or fills the stop at the very moment the app wants out."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, update

from src.brokers.base import BrokerPosition, OrderSide, OrderType
from src.core.config import get_settings
from src.engine.risk.circuit_breaker import CircuitOpenError
from src.models.audit_log import AuditLog
from src.models.kill_switch_state import KillSwitchState
from src.models.orchestrator_live_order import OrchestratorLiveOrder
from src.models.orchestrator_trade import OrchestratorTrade
from src.orchestrator import alerts, live
from tests.test_orchestrator_live import (  # noqa: F401 - fixtures among them
    FakeBroker,
    lenient,
    live_mode,
    live_trader,
    st,
    the_ticket,
)
from tests.test_orchestrator_trading import DAY, a_signal, at, opened, upco_source

pytestmark = pytest.mark.usefixtures("live_mode")

NEVER = "it never reached the broker"


def verdicts(decisions) -> list[tuple[str, str]]:
    return [(d.step, d.verdict) for d in decisions]


async def sent(db_session_factory, trader, broker, source) -> OrchestratorLiveOrder:
    """An entry, approved and sent."""
    await opened(trader, source, a_signal())
    ticket = await the_ticket(db_session_factory)
    async with db_session_factory() as db:
        await live.decide(db, ticket.id, actor="a@x", approve=True, words=ticket.phrase)
    return await live.submit(db_session_factory, ticket.id, broker)


async def bought(db_session_factory, after, broker=None, **set_on_broker):
    """(trader, broker, source) with a trade open at 10:01, its stop asked for."""
    broker = broker or FakeBroker()
    source = upco_source(after)
    trader = live_trader(db_session_factory, broker)
    await sent(db_session_factory, trader, broker, source)
    broker.fill("OID1", 1000.6)
    for name, value in set_on_broker.items():
        setattr(broker, name, value)
    said = await trader.manage(source, at(10, 1), st(at(10, 1)))
    return trader, broker, source, said


async def minutes(trader, source, start, end) -> list:
    out, now = [], start
    while now <= end:
        out += await trader.manage(source, now, st(now))
        now += timedelta(minutes=1)
    return out


async def tickets(db_session_factory, kind: str) -> list[OrchestratorLiveOrder]:
    async with db_session_factory() as db:
        rows = await db.execute(
            select(OrchestratorLiveOrder)
            .where(OrchestratorLiveOrder.kind == kind)
            .order_by(OrchestratorLiveOrder.created_at)
        )
        return list(rows.scalars())


async def the_trade(db_session_factory) -> OrchestratorTrade:
    async with db_session_factory() as db:
        return (await db.execute(select(OrchestratorTrade))).scalar_one()


async def older(db_session_factory, kind: str, seconds: float) -> None:
    """The order was sent this much longer ago."""
    async with db_session_factory() as db:
        await db.execute(
            update(OrchestratorLiveOrder)
            .where(OrchestratorLiveOrder.kind == kind)
            .values(submitted_at=datetime.now(UTC) - timedelta(seconds=seconds))
        )
        await db.commit()


# ---------------------------------------------------------------- the stop at the broker


async def test_the_stop_goes_to_the_broker_as_soon_as_the_entry_fills(db_session_factory):
    trader, broker, source, said = await bought(db_session_factory, [1001.0] * 10 + [994.0] * 5)
    assert verdicts(said) == [("order", "filled"), ("stop", "placed")]
    assert "sells" in said[1].reason and "with or without this app" in said[1].reason
    assert alerts.message(said[1])[1] == "Live stop at the broker — UPCO"
    entry, stop = broker.placed
    assert entry.order_type == OrderType.MARKET and entry.trigger_price is None
    assert (stop.order_type, stop.side, stop.trigger_price, stop.quantity, stop.product) == (
        OrderType.STOP_MARKET, OrderSide.SELL, 995.0, entry.quantity, "MIS",
    )  # fmt: skip
    for order in broker.placed:
        assert order.tag.isalnum() and len(order.tag) == 20
    assert entry.tag != stop.tag

    # the price reaches it: the broker sells, the app does not
    assert await minutes(trader, source, at(10, 2), at(10, 10)) == []
    assert await trader.manage(source, at(10, 11), st(at(10, 11))) == []
    broker.fill("OID2", 994.8)
    closed = await trader.settle(at(10, 11), st(at(10, 11)))
    assert verdicts(closed) == [("exit", "stop")]
    row = await the_trade(db_session_factory)
    assert (row.status, row.exit_price, row.exit_reason) == ("closed", 994.8, "stop")
    assert len(broker.placed) == 2 and broker.cancelled == []


async def test_the_entry_is_settled_between_the_minutes(db_session_factory):
    broker, source = FakeBroker(), upco_source([1001.0] * 5)
    trader = live_trader(db_session_factory, broker)
    assert await trader.settle(at(10, 0), st(at(10, 0))) == []  # no session yet
    await sent(db_session_factory, trader, broker, source)
    broker.fill("OID1", 1000.6)
    said = await trader.settle(at(10, 0), st(at(10, 0)))
    assert verdicts(said) == [("order", "filled"), ("stop", "placed")]
    broker.fill("OID2", 995.0)
    assert verdicts(await trader.settle(at(10, 0), st(at(10, 0)))) == [("exit", "stop")]
    broker.book_down = True  # nothing is left at the broker, so it is not asked
    assert await trader.settle(at(10, 0), st(at(10, 0))) == []


@pytest.mark.parametrize(("step", "trigger"), [(0.05, 995.0), (2.0, 996.0)])
async def test_the_trigger_is_on_the_stocks_price_step(db_session_factory, step, trigger):
    _, broker, _, _ = await bought(db_session_factory, [1001.0] * 5, step=step)
    assert broker.placed[1].trigger_price == trigger


async def test_a_broker_stop_that_does_not_fill_is_cancelled_and_the_app_sells(db_session_factory):
    trader, broker, source, _ = await bought(db_session_factory, [1001.0] * 3 + [994.0] * 6)
    first = await minutes(trader, source, at(10, 2), at(10, 4))
    assert first == [] and broker.cancelled == []  # seen at 10:04: the broker's stop goes first
    said = await trader.manage(source, at(10, 5), st(at(10, 5)))
    assert verdicts(said) == [("exit", "sent")] and broker.cancelled == ["OID2"]
    assert broker.placed[2].order_type == OrderType.MARKET
    (stop,) = await tickets(db_session_factory, "stop")
    assert (stop.status, stop.reason) == ("cancelled", "cancelled for the trade's exit")


async def test_a_stop_the_broker_drops_is_said_and_watched_by_the_app(db_session_factory):
    trader, broker, source, _ = await bought(db_session_factory, [1001.0] * 3 + [994.0] * 6)
    broker.orders["OID2"] = ("CANCELLED", None)
    said = await trader.manage(source, at(10, 2), st(at(10, 2)))
    assert verdicts(said) == [("stop", "watched")] and "says cancelled" in said[0].reason
    assert await trader.manage(source, at(10, 3), st(at(10, 3))) == []  # said once, not put back
    out = await trader.manage(source, at(10, 4), st(at(10, 4)))
    assert verdicts(out) == [("exit", "sent")] and broker.placed[2].quantity == (
        broker.placed[0].quantity
    )


async def test_a_stop_that_could_not_be_sent_is_tried_again_a_few_times(db_session_factory):
    trader, broker, source, said = await bought(db_session_factory, [1001.0] * 20, price=994.0)
    assert verdicts(said) == [("order", "filled"), ("stop", "watched")]
    assert "already at the stop" in said[1].reason
    assert await trader.manage(source, at(10, 2), st(at(10, 2))) == []  # said once
    broker.price = 1000.5
    assert verdicts(await trader.manage(source, at(10, 3), st(at(10, 3)))) == [("stop", "placed")]
    assert len(await tickets(db_session_factory, "stop")) == 3

    failed = [OrchestratorLiveOrder(status="failed", reason="the quote was refused: old")]
    assert live.stop_is_due([]) and live.stop_is_due(failed * 4)
    assert not live.stop_is_due(failed * live.STOP_TRIES)
    refused = OrchestratorLiveOrder(status="failed", reason=f"{live.REFUSED}: no")
    assert not live.stop_is_due([refused])


async def test_a_stop_turned_away_by_an_outage_is_tried_again(db_session_factory):
    broker = FakeBroker()
    place = broker.place_order

    async def breaker_open_for_stops(order):
        if order.order_type == OrderType.STOP_MARKET:
            raise CircuitOpenError(0.0, 60.0)
        return await place(order)

    broker.place_order = breaker_open_for_stops
    trader, broker, source, said = await bought(db_session_factory, [1001.0] * 9, broker)
    assert verdicts(said)[1] == ("stop", "watched") and live.TURNED_AWAY in said[1].reason
    broker.place_order = place
    assert verdicts(await trader.manage(source, at(10, 2), st(at(10, 2)))) == [("stop", "placed")]


async def test_no_price_step_or_no_broker_leaves_the_stop_with_the_app(db_session_factory):
    trader, broker, source, said = await bought(db_session_factory, [1001.0] * 9, step=0.0)
    assert verdicts(said)[1] == ("stop", "watched") and "price step" in said[1].reason
    trader.adapter_factory = lambda: None
    assert await trader.manage(source, at(10, 2), st(at(10, 2))) == []
    broker.step = 0.05
    trader.adapter_factory = lambda: broker
    assert verdicts(await trader.manage(source, at(10, 3), st(at(10, 3)))) == [("stop", "placed")]


# ---------------------------------------------------------------- never two exits


async def test_a_target_cancels_the_stop_first_and_then_sells(db_session_factory):
    trader, broker, source, _ = await bought(db_session_factory, [1001.0] * 3 + [1012.0] * 3)
    said = await minutes(trader, source, at(10, 2), at(10, 4))
    assert verdicts(said) == [("exit", "sent")] and "its target" in said[0].reason
    assert broker.cancelled == ["OID2"] and len(broker.placed) == 3
    broker.fill("OID3", 1011.9)
    assert verdicts(await trader.settle(at(10, 4), st(at(10, 4)))) == [("exit", "target")]
    row = await the_trade(db_session_factory)
    assert (row.exit_price, row.exit_reason) == (1011.9, "target")


async def test_a_stop_that_fills_as_the_target_is_taken_is_the_exit(db_session_factory):
    trader, broker, source, _ = await bought(db_session_factory, [1001.0] * 3 + [1012.0] * 3)
    broker.on_cancel["OID2"] = ("COMPLETE", 994.9)  # it had filled when the cancel got there
    said = await minutes(trader, source, at(10, 2), at(10, 4))
    assert verdicts(said) == [("exit", "stop")]
    assert len(broker.placed) == 2  # nothing was sold twice
    row = await the_trade(db_session_factory)
    assert (row.status, row.exit_price, row.exit_reason) == ("closed", 994.9, "stop")
    (exit_,) = await tickets(db_session_factory, "exit")
    assert exit_.status == "failed" and "nothing of this trade is held" in exit_.reason


async def test_a_stop_filled_in_part_leaves_the_rest_to_the_exit(db_session_factory):
    trader, broker, source, _ = await bought(db_session_factory, [1001.0] * 3 + [1012.0] * 3)
    whole = broker.placed[0].quantity
    broker.on_cancel["OID2"] = ("CANCELLED", 995.0, 10)
    said = await minutes(trader, source, at(10, 2), at(10, 4))
    assert verdicts(said) == [("exit", "sent")]
    assert broker.placed[2].quantity == whole - 10
    broker.fill("OID3", 1012.0)
    assert verdicts(await trader.settle(at(10, 4), st(at(10, 4)))) == [("exit", "target")]
    row = await the_trade(db_session_factory)
    assert row.exit_price == pytest.approx((10 * 995.0 + (whole - 10) * 1012.0) / whole)
    assert row.gross_pnl == pytest.approx((row.exit_price - 1000.6) * whole)


async def test_an_exit_waits_until_the_stop_is_known_to_be_cancelled(db_session_factory):
    trader, broker, source, _ = await bought(db_session_factory, [1001.0] * 3 + [1012.0] * 5)
    broker.on_cancel["OID2"] = ("CANCEL PENDING", None)
    said = await minutes(trader, source, at(10, 2), at(10, 5))
    assert verdicts(said) == [("exit", "held")] and "may still be at the broker" in said[0].reason
    assert len(broker.placed) == 2
    broker.on_cancel["OID2"] = ("CANCELLED", None)
    out = await trader.manage(source, at(10, 6), st(at(10, 6)))
    assert verdicts(out) == [("exit", "sent")] and len(broker.placed) == 3


async def test_an_exit_that_may_not_be_sent_leaves_the_stop_where_it_is(db_session_factory):
    trader, broker, source, _ = await bought(db_session_factory, [1001.0] * 3 + [1012.0] * 5)
    async with db_session_factory() as db:
        live_row = update(KillSwitchState).where(KillSwitchState.mode == "live")
        await db.execute(live_row.values(tripped=True, trip_reason="drill"))
        await db.commit()
    said = await minutes(trader, source, at(10, 2), at(10, 5))
    assert verdicts(said) == [("exit", "held")] and "kill switch" in said[0].reason
    assert broker.cancelled == [] and broker.orders["OID2"][0] == "TRIGGER PENDING"


async def test_an_order_that_closes_a_trade_is_checked_against_what_is_held(db_session_factory):
    trader, broker, _, _ = await bought(db_session_factory, [1001.0] * 5)
    trade = trader.book.open["UPCO"]

    async def ask(quantity: int, **change) -> str:
        async with db_session_factory() as db:
            ticket = await live.open_exit(
                db, day=DAY, run_id=None, trade_id=trade.id, symbol="UPCO", side="sell",
                quantity=quantity, reason="target", words="w", approved_by="a",
            )  # fmt: skip
            if change:
                await db.execute(update(OrchestratorTrade).values(**change))
                await db.commit()
        return (await live.submit(db_session_factory, ticket.id, broker)).reason

    assert "shares and" in await ask(trade.quantity + 1)
    elsewhere = await ask(trade.quantity, details={"broker": "upstox"})
    assert elsewhere == "the trade is at upstox, and the app is connected to zerodha"
    assert "closed already" in await ask(trade.quantity, status="closed")
    assert len(broker.placed) == 2


async def test_an_exit_stuck_at_the_broker_is_cancelled_and_the_rest_sold(db_session_factory):
    trader, broker, source, _ = await bought(db_session_factory, [1001.0] * 3 + [1012.0] * 6)
    whole = broker.placed[0].quantity
    await minutes(trader, source, at(10, 2), at(10, 4))
    broker.orders["OID3"] = ("OPEN", 1012.0, 30)
    assert await trader.settle(at(10, 4), st(at(10, 4))) == []  # it has its ten seconds
    await older(db_session_factory, "exit", 11)
    broker.on_cancel["OID3"] = ("CANCELLED", 1012.0, 30)
    said = await trader.settle(at(10, 4), st(at(10, 4)))
    assert verdicts(said) == [("exit", "held")] and f"30 of {whole} had filled" in said[0].reason
    out = await trader.manage(source, at(10, 5), st(at(10, 5)))
    assert verdicts(out) == [("exit", "sent")] and broker.placed[3].quantity == whole - 30


# ---------------------------------------------------------------- the answer lost on the way


async def test_an_entry_whose_answer_was_lost_is_found_by_its_tag(db_session_factory):
    broker, source = FakeBroker(), upco_source([1001.0] * 5)
    broker.lose = "arrived"
    trader = live_trader(db_session_factory, broker)
    ticket = await sent(db_session_factory, trader, broker, source)
    assert ticket.status == "unknown" and "answer was lost" in ticket.reason
    said = await trader.manage(source, at(10, 1), st(at(10, 1)))
    assert verdicts(said) == [("order", "submitted")] and len(broker.placed) == 1
    broker.lose = None
    broker.fill("OID1", 1000.6)
    out = await trader.settle(at(10, 1), st(at(10, 1)))
    assert verdicts(out) == [("order", "filled"), ("stop", "placed")]


async def test_an_entry_that_never_arrived_is_said_so_and_not_sent_again(db_session_factory):
    broker, source = FakeBroker(), upco_source([1001.0] * 5)
    broker.lose = "vanished"
    trader = live_trader(db_session_factory, broker)
    await sent(db_session_factory, trader, broker, source)
    said = await trader.manage(source, at(10, 1), st(at(10, 1)))
    assert verdicts(said) == [("order", "unknown")] and "nothing is sent again" in said[0].reason
    assert alerts.message(said[0])[1].startswith("Live order: no answer from the broker yet")
    broker.lose = None
    await older(db_session_factory, "entry", 119)
    assert await trader.settle(at(10, 2), st(at(10, 2))) == []
    broker.book_down = True  # a book that cannot be read proves nothing
    await older(db_session_factory, "entry", 121)
    assert await trader.settle(at(10, 2), st(at(10, 2))) == []
    broker.book_down = False
    out = await trader.settle(at(10, 2), st(at(10, 2)))
    assert verdicts(out) == [("order", "failed")] and NEVER in out[0].reason
    assert broker.placed == []


async def test_an_exit_whose_answer_was_lost_is_never_sent_twice(db_session_factory):
    trader, broker, source, _ = await bought(db_session_factory, [1001.0] * 3 + [1012.0] * 6)
    broker.lose = "arrived"
    said = await minutes(trader, source, at(10, 2), at(10, 4))
    assert verdicts(said) == [("exit", "unknown")]
    again = await trader.manage(source, at(10, 5), st(at(10, 5)))  # found: it is there
    assert verdicts(again) == [("exit", "sent")] and len(broker.placed) == 3
    broker.fill("OID3", 1012.0)
    assert verdicts(await trader.settle(at(10, 5), st(at(10, 5)))) == [("exit", "target")]
    assert len(broker.placed) == 3


async def test_an_exit_that_never_arrived_is_sent_again(db_session_factory):
    trader, broker, source, _ = await bought(db_session_factory, [1001.0] * 3 + [1012.0] * 6)
    broker.lose = "vanished"
    await minutes(trader, source, at(10, 2), at(10, 4))
    broker.lose = None
    assert await trader.manage(source, at(10, 5), st(at(10, 5))) == []  # not known yet: waits
    assert len(broker.placed) == 2
    await older(db_session_factory, "exit", 31)
    out = await trader.manage(source, at(10, 6), st(at(10, 6)))
    assert verdicts(out) == [("exit", "held"), ("exit", "sent")] and len(broker.placed) == 3


async def test_a_stop_whose_answer_was_lost(db_session_factory):
    trader, broker, source, said = await bought(db_session_factory, [1001.0] * 9, lose="arrived")
    assert verdicts(said)[1] == ("stop", "watched") and "answer was lost" in said[1].reason
    broker.lose = None
    out = await trader.settle(at(10, 1), st(at(10, 1)))
    assert verdicts(out) == [("stop", "placed")] and len(broker.placed) == 2


async def test_a_stop_not_known_to_be_there_holds_the_exit_back(db_session_factory):
    trader, broker, source, _ = await bought(
        db_session_factory, [1001.0] * 2 + [1012.0] * 6, lose="vanished"
    )
    broker.lose = None
    held = await minutes(trader, source, at(10, 2), at(10, 3))
    assert verdicts(held) == [("exit", "held")] and len(broker.placed) == 1
    await older(db_session_factory, "stop", 31)
    out = await trader.manage(source, at(10, 4), st(at(10, 4)))
    assert ("exit", "sent") in verdicts(out) and len(broker.placed) == 2


async def test_a_ticket_is_written_as_unknown_before_the_order_leaves(db_session_factory):
    """The process dies while the order is on its way: the ticket already says it may be there."""
    broker, source = FakeBroker(), upco_source([1001.0] * 5)
    trader = live_trader(db_session_factory, broker)
    place = broker.place_order

    async def dies(order):
        await place(order)
        raise KeyboardInterrupt

    broker.place_order = dies
    with pytest.raises(KeyboardInterrupt):
        await sent(db_session_factory, trader, broker, source)
    ticket = await the_ticket(db_session_factory)
    assert (ticket.status, ticket.broker_name) == ("unknown", "zerodha")

    broker.place_order = place
    broker.fill("OID1", 1000.6)
    again = live_trader(db_session_factory, broker)
    again.start_day(DAY, {"fno_ban": frozenset(), "results": frozenset()})
    await again.resume()
    said = await again.manage(source, at(10, 1), st(at(10, 1)))
    assert verdicts(said) == [("order", "filled"), ("stop", "placed")]
    assert [o.order_type for o in broker.placed] == [OrderType.MARKET, OrderType.STOP_MARKET]


# ---------------------------------------------------------------- filled in part


async def test_an_entry_filled_in_part_is_a_trade_of_that_part(db_session_factory):
    broker, source = FakeBroker(), upco_source([1001.0] * 5)
    trader = live_trader(db_session_factory, broker)
    ticket = await sent(db_session_factory, trader, broker, source)
    broker.orders["OID1"] = ("OPEN", 1000.6, 20)
    assert verdicts(await trader.settle(at(10, 0), st(at(10, 0)))) == [("order", "submitted")]
    await older(db_session_factory, "entry", 11)
    broker.on_cancel["OID1"] = ("CANCELLED", 1000.6, 20)
    said = await trader.settle(at(10, 0), st(at(10, 0)))
    assert verdicts(said) == [("order", "filled"), ("stop", "placed")]
    assert f"Bought 20 of the {ticket.quantity} ordered UPCO" in said[0].reason
    row = await the_trade(db_session_factory)
    assert (row.quantity, row.details["ordered"]) == (20, ticket.quantity)
    planned = ticket.plan["max_loss"] * 20 / ticket.quantity
    assert row.details["max_loss"] == pytest.approx(planned, abs=0.01)
    assert broker.placed[1].quantity == 20 and broker.cancelled == ["OID1"]


async def test_a_trade_that_could_not_be_written_is_tried_again(db_session_factory):
    broker, source = FakeBroker(), upco_source([1001.0] * 5)
    trader = live_trader(db_session_factory, broker)
    await sent(db_session_factory, trader, broker, source)
    broker.fill("OID1", 1000.6)
    write = trader._live_filled

    async def the_database_is_away(*args):
        raise OSError("the database is away")

    trader._live_filled = the_database_is_away
    with pytest.raises(OSError, match="away"):
        await trader.settle(at(10, 0), st(at(10, 0)))
    trader._live_filled = write
    said = await trader.settle(at(10, 0), st(at(10, 0)))
    assert verdicts(said) == [("order", "filled"), ("stop", "placed")]


async def test_a_look_while_an_entry_is_being_sent_says_nothing(db_session_factory):
    """A person's yes sends the entry from the API while the loop goes on: no alarm for a second
    without an answer."""
    broker, source = FakeBroker(), upco_source([1001.0] * 5)
    trader = live_trader(db_session_factory, broker)
    place, seen = broker.place_order, []

    async def a_tick_meanwhile(order):
        seen.extend(await trader.settle(at(10, 0), st(at(10, 0))))
        return await place(order)

    broker.place_order = a_tick_meanwhile
    ticket = await sent(db_session_factory, trader, broker, source)
    assert seen == [] and (ticket.status, ticket.quote_price) == ("submitted", broker.price)
    broker.place_order = place
    assert verdicts(await trader.settle(at(10, 0), st(at(10, 0)))) == [("order", "submitted")]


async def test_an_entry_that_does_not_fill_is_cancelled_and_opens_nothing(db_session_factory):
    broker, source = FakeBroker(), upco_source([1001.0] * 5)
    trader = live_trader(db_session_factory, broker)
    await sent(db_session_factory, trader, broker, source)
    await older(db_session_factory, "entry", 11)
    said = await trader.manage(source, at(10, 1), st(at(10, 1)))
    assert verdicts(said) == [("order", "cancelled")] and "did not fill at once" in said[0].reason
    assert trader.book.open == {}


async def test_a_fill_without_a_price_yet_is_read_again(db_session_factory):
    broker, source = FakeBroker(), upco_source([1001.0] * 5)
    trader = live_trader(db_session_factory, broker)
    await sent(db_session_factory, trader, broker, source)
    broker.orders["OID1"] = ("COMPLETE", None)
    said = await trader.settle(at(10, 0), st(at(10, 0)))
    assert verdicts(said) == [("order", "submitted")] and trader.book.open == {}


# ---------------------------------------------------------------- a restart


async def restarted(db_session_factory, broker):
    again = live_trader(db_session_factory, broker)
    again.start_day(DAY, {"fno_ban": frozenset(), "results": frozenset()})
    await again.resume()
    return again


async def test_a_restart_finds_the_stop_at_the_broker(db_session_factory):
    _, broker, source, _ = await bought(db_session_factory, [1001.0] * 3 + [994.0] * 6)
    again = await restarted(db_session_factory, broker)
    (stop,) = await tickets(db_session_factory, "stop")
    assert again.book.open["UPCO"].resting == stop.id
    assert await again.manage(source, at(10, 2), st(at(10, 2))) == []
    assert len(broker.placed) == 2  # not placed twice
    broker.fill("OID2", 995.0)
    assert verdicts(await again.settle(at(10, 4), st(at(10, 4)))) == [("exit", "stop")]


async def test_a_stop_that_filled_while_the_app_was_down(db_session_factory):
    _, broker, source, _ = await bought(db_session_factory, [1001.0] * 3 + [994.0] * 6)
    broker.fill("OID2", 994.7)
    again = await restarted(db_session_factory, broker)
    said = await again.manage(source, at(10, 9), st(at(10, 9)))
    assert verdicts(said) == [("exit", "stop")] and again.book.open == {}
    assert (await the_trade(db_session_factory)).exit_price == 994.7


async def test_a_restart_before_the_trade_was_written_opens_it(db_session_factory):
    broker, source = FakeBroker(), upco_source([1001.0] * 5)
    trader = live_trader(db_session_factory, broker)
    await sent(db_session_factory, trader, broker, source)
    broker.fill("OID1", 1000.6)
    await live.reconcile(db_session_factory, broker, DAY)  # filled is on record; then it stops
    again = await restarted(db_session_factory, broker)
    said = await again.manage(source, at(10, 1), st(at(10, 1)))
    assert verdicts(said) == [("order", "filled"), ("stop", "placed")]


async def test_a_restart_before_the_stop_was_sent_sends_it(db_session_factory):
    trader, broker, source, _ = await bought(db_session_factory, [1001.0] * 9, price=994.0)
    async with db_session_factory() as db:  # it stopped between writing the ticket and sending it
        await db.execute(
            update(OrchestratorLiveOrder)
            .where(OrchestratorLiveOrder.kind == "stop")
            .values(status="approved", reason=None)
        )
        await db.commit()
    broker.price = 1000.5
    again = await restarted(db_session_factory, broker)
    said = await again.manage(source, at(10, 2), st(at(10, 2)))
    assert verdicts(said) == [("stop", "watched"), ("stop", "placed")]
    first, second = await tickets(db_session_factory, "stop")
    assert first.reason == "the app stopped before it was sent" and second.status == "submitted"


# ---------------------------------------------------------------- the rest


async def test_no_live_entry_without_the_live_starting_capital(db_session_factory, monkeypatch):
    broker, source = FakeBroker(), upco_source([1001.0] * 5)
    trader = live_trader(db_session_factory, broker)
    monkeypatch.setattr(get_settings(), "live_starting_capital", None)
    ticket = await sent(db_session_factory, trader, broker, source)
    assert ticket.status == "failed" and "live starting capital" in ticket.reason
    assert broker.placed == []


async def test_no_entry_whose_stop_cannot_be_worked_out(db_session_factory):
    broker, source = FakeBroker(), upco_source([1001.0] * 5)
    broker.step = 0.0
    ticket = await sent(db_session_factory, live_trader(db_session_factory, broker), broker, source)
    assert ticket.status == "failed" and "price step could not be read" in ticket.reason


async def test_the_end_of_the_session_reads_the_broker_first(db_session_factory):
    trader, broker, source, _ = await bought(db_session_factory, [1001.0] * 9)
    broker.fill("OID2", 995.0)
    said = await trader.close_all(source, at(15, 31), st(at(15, 31)))
    assert verdicts(said) == [("exit", "stop")] and len(broker.placed) == 2


async def test_shares_sold_outside_the_app_are_not_sold_again(db_session_factory):
    """A person closed it in the broker's app, or the broker closed the day's trades itself: a
    second sell would open a short position. The stop is out of the way, the record stays open."""
    trader, broker, source, _ = await bought(db_session_factory, [1001.0] * 3 + [1012.0] * 3)
    broker.outside["UPCO"] = -broker.placed[0].quantity
    said = await minutes(trader, source, at(10, 2), at(10, 6))
    assert verdicts(said) == [("exit", "held")] and live.NOT_HELD in said[0].reason
    assert len(broker.placed) == 2 and broker.cancelled == ["OID2"]
    assert (await the_trade(db_session_factory)).status == "open"

    # after the session the record is closed, and says whose price it is
    closed = await trader.close_all(source, at(15, 31), st(at(15, 31)))
    assert verdicts(closed) == [("exit", "session_end")]
    assert "closed at the broker outside this app" in closed[0].reason
    row = await the_trade(db_session_factory)
    assert (row.status, row.exit_reason, row.exit_price) == ("closed", "session_end", 1012.0)
    assert len(broker.placed) == 2


async def test_no_stop_is_placed_for_shares_the_broker_does_not_hold(db_session_factory):
    broker = FakeBroker()
    broker.outside["UPCO"] = -1
    trader, broker, source, said = await bought(db_session_factory, [1001.0] * 9, broker)
    assert verdicts(said) == [("order", "filled"), ("stop", "watched")]
    assert live.NOT_HELD in said[1].reason and len(broker.placed) == 1
    broker.outside.clear()  # its list had been a moment behind
    assert verdicts(await trader.manage(source, at(10, 2), st(at(10, 2)))) == [("stop", "placed")]


@pytest.mark.parametrize("silent", ["down", "not listed"])
async def test_an_exit_is_not_held_back_by_a_broker_that_does_not_say(db_session_factory, silent):
    trader, broker, source, _ = await bought(db_session_factory, [1001.0] * 3 + [1012.0] * 3)
    broker.positions_down = silent == "down"
    if silent == "not listed":
        broker.get_positions = AsyncMock(return_value=[])
    said = await minutes(trader, source, at(10, 2), at(10, 4))
    assert verdicts(said) == [("exit", "sent")] and len(broker.placed) == 3


async def test_only_the_days_own_shares_are_counted():
    other = BrokerPosition("SBIN", 100, 0.0, 0.0, "CNC")
    broker = FakeBroker()
    broker.get_positions = AsyncMock(return_value=[other])
    assert await live.shares_at(broker, "SBIN") is None
    broker.get_positions.return_value = [other, replace(other, quantity=-44, product="MIS")]
    assert await live.shares_at(broker, "SBIN") == -44


async def test_every_step_is_in_the_audit_log(db_session_factory):
    trader, broker, source, _ = await bought(db_session_factory, [1001.0] * 3 + [1012.0] * 3)
    await minutes(trader, source, at(10, 2), at(10, 4))
    async with db_session_factory() as db:
        rows = await db.execute(select(AuditLog.action).order_by(AuditLog.sequence))
        said = [a.removeprefix("orchestrator.live_") for a in rows.scalars() if "live_" in a]
    assert said[-8:] == [
        "stop_approved", "order_sending", "order_submitted",
        "exit_approved", "order_cancelling", "order_cancelled", "order_sending", "order_submitted",
    ]  # fmt: skip
