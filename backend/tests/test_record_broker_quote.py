"""The recorder that captures Upstox's quote answer (`scripts/record_broker_quote.py`).

What matters is that the recording is the broker's answer untouched, says when it was made and
whether the session was open, and carries nothing secret. The two real recordings it made
(tests/fixtures/upstox_quotes) settled which field is Upstox's exchange stamp: `last_trade_time`.
"""

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from scripts.record_broker_quote import ENDPOINT, record_quotes
from src.brokers.base import BrokerCredentials, quote_from_row
from src.brokers.upstox import UpstoxAdapter
from src.engine.paper_trading.quote_guard import exchange_stamp_problem
from tests.test_brokers_upstox import INFY_KEY, _StubInstruments

SECRET = "tok-must-never-be-recorded"
ANSWER = {
    "status": "success",
    "data": {
        "NSE_EQ:INFY": {
            "instrument_token": INFY_KEY,
            "last_price": 1161.2,
            "timestamp": "2026-11-03T10:15:00.000+05:30",
            "last_trade_time": "1793695500000",
        }
    },
}


def _adapter(handler) -> UpstoxAdapter:
    return UpstoxAdapter(
        BrokerCredentials(api_key="k", access_token=SECRET),
        transport=httpx.MockTransport(handler),
        instruments=_StubInstruments(),
    )


async def test_the_recording_holds_the_answer_untouched_and_when_and_whether_the_market_was_open():
    asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append((request.url.path, dict(request.url.params)))
        return httpx.Response(200, json=ANSWER)

    open_session = datetime(2026, 11, 3, 5, 0, tzinfo=UTC)  # 10:30 IST, a trading day
    recording = await record_quotes(_adapter(handler), ["INFY"], now=open_session)

    assert recording["quotes"]["INFY"] == {"instrument_key": INFY_KEY, "response": ANSWER}
    assert recording["endpoint"] == ENDPOINT and recording["broker"] == "upstox"
    assert recording["captured_at_utc"] == "2026-11-03T05:00:00+00:00"
    assert recording["nse_session_open"] is True
    assert asked == [("/v2/market-quote/quotes", {"instrument_key": INFY_KEY})]


async def test_a_recording_made_after_the_close_says_the_session_was_closed():
    handler = lambda request: httpx.Response(200, json=ANSWER)  # noqa: E731
    closed = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)  # 17:30 IST

    recording = await record_quotes(_adapter(handler), ["INFY"], now=closed)

    assert recording["nse_session_open"] is False


async def test_nothing_secret_reaches_the_recording():
    handler = lambda request: httpx.Response(200, json=ANSWER)  # noqa: E731

    recording = await record_quotes(_adapter(handler), ["INFY"], now=datetime.now(UTC))

    assert SECRET not in json.dumps(recording)


def test_the_example_answer_s_last_trade_time_is_read_not_its_timestamp():
    """The example's two fields disagree on purpose, as Upstox's documentation does: `timestamp`
    says 10:15 IST, `last_trade_time` (1793695500000 ms) 14:15 IST. The stamp is the latter."""
    row = ANSWER["data"]["NSE_EQ:INFY"]

    assert quote_from_row("INFY", row, broker="upstox").exchange_time == datetime(
        2026, 11, 3, 8, 45, tzinfo=UTC
    )


# -- Upstox's exchange stamp, settled from the two real answers (gap G17) -------------------------
# Both files are what the recorder wrote, untouched: the market-open one by the app's own job
# (2026-12-08 13:36 IST) and the after-close one by the script (Saturday 2026-12-05 17:57 IST).

FIXTURES = Path(__file__).parent / "fixtures" / "upstox_quotes"
OPEN = FIXTURES / "open-20261208T080615Z.json"
CLOSED = FIXTURES / "closed-20261205T122740Z.json"
IST = timezone(timedelta(hours=5, minutes=30))


def _rows(path: Path) -> tuple[datetime, dict[str, dict]]:
    recording = json.loads(path.read_text(encoding="utf-8"))
    rows = {
        symbol: next(iter(entry["response"]["data"].values()))
        for symbol, entry in recording["quotes"].items()
    }
    return datetime.fromisoformat(recording["captured_at_utc"]), rows


@pytest.mark.parametrize("path", [OPEN, CLOSED], ids=["open", "closed"])
def test_the_recordings_are_the_ones_described(path):
    recording = json.loads(path.read_text(encoding="utf-8"))

    assert recording["broker"] == "upstox"
    assert recording["nse_session_open"] is (path is OPEN)
    assert set(recording["quotes"]) == {"INFY", "RELIANCE"}


def test_with_the_market_open_the_stamp_is_the_moment_of_the_request():
    captured, rows = _rows(OPEN)

    for symbol, row in rows.items():
        stamp = quote_from_row(symbol, row, broker="upstox").exchange_time
        assert stamp is not None and stamp.tzinfo is not None
        assert abs((captured - stamp).total_seconds()) < 5, symbol


def test_after_the_close_the_stamp_is_the_last_trade_of_the_previous_trading_day():
    captured, rows = _rows(CLOSED)

    stamps = {s: quote_from_row(s, row, broker="upstox").exchange_time for s, row in rows.items()}

    assert stamps["INFY"] == datetime(2026, 12, 4, 15, 59, 16, 540000, tzinfo=IST)
    assert stamps["RELIANCE"] == datetime(2026, 12, 4, 15, 59, 59, 373000, tzinfo=IST)
    assert all(stamp < captured - timedelta(days=1) for stamp in stamps.values())


def test_upstox_s_timestamp_field_is_when_it_answered_and_is_never_used():
    """The trap the old code avoided by reading nothing: `timestamp` says Saturday evening, as if
    the price were live. The quote's stamp must be Friday's."""
    captured, rows = _rows(CLOSED)
    row = rows["INFY"]
    answered = datetime.fromisoformat(row["timestamp"])

    assert abs((answered - captured).total_seconds()) < 10
    assert quote_from_row("INFY", row, broker="upstox").exchange_time != answered


def test_the_age_guard_now_refuses_upstox_s_saturday_price_and_takes_the_live_one():
    closed_at, closed_rows = _rows(CLOSED)
    open_at, open_rows = _rows(OPEN)

    friday = quote_from_row("INFY", closed_rows["INFY"], broker="upstox").exchange_time
    live = quote_from_row("INFY", open_rows["INFY"], broker="upstox").exchange_time

    assert "previous day" in (exchange_stamp_problem(friday, now=closed_at) or "")
    assert exchange_stamp_problem(live, now=open_at) is None


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "  ",
        "abc",
        "17963.8e9",
        "-1796380156540",
        "0",
        0,
        1796380156,
        "1796380156",
        True,
        1.79638e12,
        "9" * 30,
    ],
    ids=lambda v: repr(v)[:20],
)
def test_an_unreadable_last_trade_time_gives_no_stamp_rather_than_a_guess(raw):
    row = {"last_price": 100.0, "last_trade_time": raw, "timestamp": "2026-12-05T17:57:45+05:30"}

    assert quote_from_row("INFY", row, broker="upstox").exchange_time is None


def test_a_whole_number_last_trade_time_is_read_like_the_string():
    row = {"last_price": 100.0, "last_trade_time": 1796380156540}

    assert quote_from_row("INFY", row, broker="upstox").exchange_time == datetime(
        2026, 12, 4, 15, 59, 16, 540000, tzinfo=IST
    )


def test_a_quote_without_the_field_still_gives_no_stamp():
    assert quote_from_row("INFY", {"last_price": 100.0}, broker="upstox").exchange_time is None
