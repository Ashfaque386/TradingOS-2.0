"""Charges in Screener > Journal (gap P1): estimated for a closed trade from the app's Indian cost
model by what was traded (the cash market intraday or delivery, futures, options), replaced by the
contract note's charges when the operator enters them, and taken off the gross for a net P&L.
Where no estimate can be made a note says why and no figure is invented.

The trade (50 at 1200.50, out at 1212.00) is test data; the charges were checked by hand against
the rates in src.engine.backtest.friction; the same charges through the API are in
test_screener_journal_api.py (e.g. intraday: brokerage 18.0075 + 18.18, STT 0.025% of
the 60,600 sell, exchange 0.00307% + IPFT of both legs, SEBI fee, stamp 0.003% of the buy, GST 18%
of brokerage + SEBI fee + exchange charges: 64.16).
"""

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from src.engine.backtest.friction import FrictionModel, friction_model_with
from src.orchestration.screener_journal import (
    NO_CASH_INDEX,
    NO_OVERNIGHT_CASH_SHORT,
    charges_in_use,
    estimate_charges,
    net_pnl,
)
from tests.test_screener_journal_api import DAY

IST = ZoneInfo("Asia/Kolkata")
MONDAY = date(2026, 12, 7)


def _at(day: date, hh: int, mm: int) -> datetime:
    return datetime.combine(day, time(hh, mm), tzinfo=IST)


def _estimate(instrument: str, side: str, exit_day: date = DAY, **kw):
    args = {
        "instrument": instrument,
        "side": side,
        "quantity": 50,
        "entered_at": _at(DAY, 10, 3),
        "entry_price": 1200.5,
        "exited_at": _at(exit_day, 14, 10),
        "exit_price": 1212.0,
        "kind": "stock",
        "model": FrictionModel(),
    }
    args.update(kw)
    return estimate_charges(**args)


# ---- pure ----


def test_a_cash_trade_closed_the_same_ist_day_is_intraday_every_line_both_legs():
    estimate, note = _estimate("equity", "long")
    assert note is None
    assert estimate.basis == "intraday"
    assert estimate.lines == {
        "brokerage": 36.19,  # 0.03% of each leg, under the Rs 20 cap
        "stt": 15.15,  # 0.025% of the sell (60,600) only
        "exchange_txn_charges": 3.7,
        "sebi_fee": 0.12,
        "stamp_duty": 1.8,  # 0.003% of the buy (60,025) only
        "gst": 7.2,
    }
    assert estimate.total == 64.16


def test_a_cash_trade_held_overnight_is_delivery():
    estimate, _ = _estimate("equity", "long", exit_day=MONDAY)
    assert estimate.basis == "delivery"
    assert estimate.lines["brokerage"] == 0.0
    assert estimate.lines["stt"] == 120.62  # 0.1% of both legs
    assert estimate.lines["stamp_duty"] == 9.0  # 0.015% of the buy
    assert estimate.total == 134.14


def test_a_short_sells_first_so_the_sell_side_charges_fall_on_the_entry():
    estimate, _ = _estimate("equity", "short")
    assert estimate.lines["stt"] == 15.01  # 0.025% of the 60,025 sell
    assert estimate.lines["stamp_duty"] == 1.82  # 0.003% of the 60,600 buy


def test_futures_and_options_use_their_own_schedules():
    futures, _ = _estimate("futures", "short", exit_day=MONDAY)
    assert (futures.basis, futures.lines["stt"], futures.total) == ("futures", 30.01, 76.67)
    options, _ = _estimate("options", "long", exit_day=MONDAY)
    assert options.basis == "options"
    assert options.lines["brokerage"] == 40.0  # Rs 20 an executed order
    assert options.lines["stt"] == 90.9  # 0.15% of the premium sold
    assert options.total == 190.62


@pytest.mark.parametrize(
    ("instrument", "side", "exit_day", "kind", "note"),
    [
        ("equity", "short", MONDAY, "stock", NO_OVERNIGHT_CASH_SHORT),
        ("equity", "long", DAY, "index", NO_CASH_INDEX),
    ],
)
def test_where_the_cash_market_does_not_apply_there_is_no_estimate_and_a_note_says_why(
    instrument, side, exit_day, kind, note
):
    assert _estimate(instrument, side, exit_day=exit_day, kind=kind) == (None, note)


def test_an_open_trade_has_no_estimate_and_no_note():
    assert _estimate("equity", "long", exited_at=None, exit_price=None) == (None, None)


def test_the_estimate_follows_the_configured_rates():
    model = friction_model_with({"stt_intraday_sell_pct": 0.0005})
    estimate, _ = _estimate("equity", "long", model=model)
    assert estimate.lines["stt"] == 30.3
    with pytest.raises(ValueError, match="no such rate"):
        friction_model_with({"stt_typo": 0.1})


def test_actual_charges_replace_the_estimate_and_the_net_is_the_gross_less_the_charges():
    estimate, _ = _estimate("equity", "long")
    assert charges_in_use(None, estimate) == (64.16, "estimated")
    assert charges_in_use(70.0, estimate) == (70.0, "actual")
    assert charges_in_use(0.0, None) == (0.0, "actual")
    assert charges_in_use(None, None) == (None, None)
    assert net_pnl(575.0, 64.16) == 510.84
    assert net_pnl(575.0, None) is None
    assert net_pnl(None, 64.16) is None
