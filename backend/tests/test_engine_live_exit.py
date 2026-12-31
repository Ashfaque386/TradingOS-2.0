"""What a live trade's orders at the broker allow next (src.engine.risk.live_exit): never two exits,
and never "refused" for an order that may be in the broker's book."""

import pytest

from src.brokers.base import (
    BrokerAuthError,
    BrokerRequestError,
    InstrumentNotFoundError,
    broker_unreachable,
)
from src.engine.risk import live_exit
from src.engine.risk.circuit_breaker import BrokerServerError, CircuitOpenError


@pytest.mark.parametrize(
    ("status", "end"),
    [
        ("COMPLETE", "filled"),
        ("complete", "filled"),  # Upstox says it in lower case
        (" Rejected ", "rejected"),
        ("CANCELLED", "cancelled"),
        ("OPEN", "open"),
        ("TRIGGER PENDING", "open"),
        ("CANCEL PENDING", "open"),  # asked for, not done
        ("not cancelled", "open"),  # Upstox: the cancel was refused, so the order stands
        ("PUT ORDER REQ RECEIVED", "open"),
        ("", "open"),
    ],
)
def test_an_order_has_ended_only_by_the_brokers_final_words(status, end):
    assert live_exit.end_of(status) == end


@pytest.mark.parametrize(
    "error",
    [
        BrokerRequestError(400, "margin exceeds"),
        BrokerRequestError(429, "too many requests"),
        BrokerRequestError(499, "the last of them"),
        BrokerAuthError(403, "token"),
        InstrumentNotFoundError("zerodha", "NOPE"),
        CircuitOpenError(0.0, 60.0),
    ],
)
def test_the_brokers_own_no_and_a_call_never_made_are_refusals(error):
    assert live_exit.was_refused(error) is True


@pytest.mark.parametrize(
    "error",
    [
        BrokerServerError(500, "OMS down"),
        BrokerServerError(503, "unreachable"),
        broker_unreachable("zerodha", "POST", "/orders/regular", TimeoutError("read")),
        BrokerRequestError(408, "request timeout"),
        BrokerRequestError(399, "not a 4xx"),
        ValueError("the answer was not JSON"),
        RuntimeError("anything else"),
    ],
)
def test_after_anything_else_the_order_may_be_at_the_broker(error):
    assert live_exit.was_refused(error) is False


def test_fewer_shares_at_the_broker_than_the_trade_has_left():
    assert live_exit.closed_elsewhere("buy", 44, 44) is False
    assert live_exit.closed_elsewhere("buy", 44, 60) is False  # some of the person's own
    assert live_exit.closed_elsewhere("buy", 44, 43) is True
    assert live_exit.closed_elsewhere("buy", 44, 0) is True
    assert live_exit.closed_elsewhere("buy", 44, -44) is True
    assert live_exit.closed_elsewhere("sell", 44, -44) is False
    assert live_exit.closed_elsewhere("sell", 44, -43) is True
    assert live_exit.closed_elsewhere("sell", 44, 44) is True


def test_a_call_turned_away_is_no_word_on_the_order():
    assert live_exit.was_turned_away(CircuitOpenError(0.0, 60.0)) is True
    assert live_exit.was_turned_away(BrokerRequestError(429, "too many requests")) is True
    assert live_exit.was_turned_away(BrokerRequestError(400, "margin exceeds")) is False
    assert live_exit.was_turned_away(RuntimeError("anything else")) is False


def test_a_status_code_that_is_not_a_number_proves_nothing():
    error = RuntimeError("odd")
    error.status_code = "404"
    assert live_exit.was_refused(error) is False


@pytest.mark.parametrize(("kind", "seconds"), [("entry", 120.0), ("stop", 30.0), ("exit", 30.0)])
def test_an_order_missing_from_the_book_is_given_its_time(kind, seconds):
    assert live_exit.never_arrived(kind, seconds - 0.1) is False
    assert live_exit.never_arrived(kind, seconds) is True


def test_a_market_order_open_for_ten_seconds_is_stuck_and_a_stop_never_is():
    for kind in ("entry", "exit"):
        assert live_exit.is_stuck(kind, 9.9) is False
        assert live_exit.is_stuck(kind, 10.0) is True
    assert live_exit.is_stuck("stop", 10_000.0) is False


def test_the_brokers_stop_goes_first_for_45_seconds():
    assert live_exit.stop_had_its_time(44.9) is False
    assert live_exit.stop_had_its_time(45.0) is True


@pytest.mark.parametrize(
    ("side", "stop", "step", "trigger"),
    [
        ("buy", 995.0, 0.05, 995.0),
        ("buy", 995.01, 0.05, 995.05),  # up, toward the entry
        ("sell", 1005.04, 0.05, 1005.0),  # down, toward the entry
        ("buy", 812.37, 0.1, 812.4),
        ("sell", 812.37, 0.1, 812.3),
        ("buy", 12_345.2, 1.0, 12_346.0),
        ("sell", 12_345.2, 1.0, 12_345.0),
        ("buy", 131_201.0, 5.0, 131_205.0),
        ("buy", 0.3, 0.1, 0.3),  # 0.3 / 0.1 is 2.9999999999999996 in floats
    ],
)
def test_the_trigger_is_on_the_price_step_and_never_risks_more(side, stop, step, trigger):
    assert live_exit.trigger_for(side, stop, step) == trigger


@pytest.mark.parametrize("step", [0.0, -0.05])
def test_a_price_step_that_is_none_is_refused(step):
    with pytest.raises(ValueError, match="^a price step is more than 0, not -?0.*[05]$"):
        live_exit.trigger_for("buy", 995.0, step)


def test_a_price_at_the_trigger_is_too_late_for_a_resting_stop():
    assert live_exit.past_stop("buy", 995.0, 995.0) is True
    assert live_exit.past_stop("buy", 994.0, 995.0) is True
    assert live_exit.past_stop("buy", 995.05, 995.0) is False
    assert live_exit.past_stop("sell", 1005.0, 1005.0) is True
    assert live_exit.past_stop("sell", 1006.0, 1005.0) is True
    assert live_exit.past_stop("sell", 1004.95, 1005.0) is False


def test_what_is_still_held():
    assert live_exit.still_held(44, []) == 44
    assert live_exit.still_held(44, [10, 4]) == 30
    assert live_exit.still_held(44, [44]) == 0


def test_never_two_exits():
    assert live_exit.closing_problem(44, 44, 0) is None
    assert live_exit.closing_problem(1, 1, 0) is None
    busy = "another order that closes this trade may still be at the broker"
    assert live_exit.closing_problem(44, 44, 1) == busy
    assert live_exit.closing_problem(44, 44, 2) == busy
    gone = "nothing of this trade is held any more"
    assert live_exit.closing_problem(44, 0, 0) == gone
    assert live_exit.closing_problem(44, -1, 0) == gone  # over-filled: certainly nothing to sell
    assert live_exit.closing_problem(44, 30, 0) == "it is for 44 shares and 30 are held"
    assert live_exit.closing_problem(20, 30, 0) == "it is for 20 shares and 30 are held"


def test_a_trade_closed_in_parts_has_one_average_price():
    assert live_exit.average_price([(44, 995.0)]) == 995.0
    assert live_exit.average_price([(10, 995.0), (30, 991.0)]) == pytest.approx(992.0)
    assert live_exit.average_price(iter([(1, 10.0), (1, 20.0)])) == 15.0
