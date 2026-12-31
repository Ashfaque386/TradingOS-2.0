"""Zerodha Kite Connect adapter contract tests (Build Spec §13): every
operation in the shared BrokerAdapter surface, exercised against an
injected httpx.MockTransport -- this sandbox has no live Zerodha
credentials or egress, so the real api.kite.trade endpoint is never hit
here.
"""

import httpx
import pytest

from src.brokers.base import (
    BrokerAuthError,
    BrokerCredentials,
    BrokerQuoteUnavailableError,
    BrokerRequestError,
    OrderRequest,
    OrderSide,
    OrderType,
)
from src.brokers.zerodha import ZerodhaKiteAdapter
from src.engine.risk.circuit_breaker import BrokerServerError

_CREDENTIALS = BrokerCredentials(api_key="test-key", access_token="test-token")


def _adapter(handler) -> ZerodhaKiteAdapter:
    return ZerodhaKiteAdapter(_CREDENTIALS, transport=httpx.MockTransport(handler))


def test_broker_identity():
    adapter = _adapter(lambda request: httpx.Response(200, json={}))
    assert adapter.broker_name == "zerodha"
    assert adapter.has_sandbox is False


def test_build_order_payload_is_pure_and_market_by_default():
    adapter = _adapter(lambda request: httpx.Response(200, json={}))
    order = OrderRequest(symbol="INFY", side=OrderSide.BUY, quantity=10)
    payload = adapter.build_order_payload(order)
    assert payload["tradingsymbol"] == "INFY"
    assert payload["transaction_type"] == "BUY"
    assert payload["order_type"] == "MARKET"
    assert "price" not in payload and "trigger_price" not in payload and "tag" not in payload
    assert (payload["market_protection"], payload["validity"]) == (-1, "DAY")


def test_a_stop_order_rests_at_its_trigger_with_the_callers_tag():
    adapter = _adapter(lambda request: httpx.Response(200, json={}))
    stop = OrderRequest(
        symbol="INFY", side=OrderSide.SELL, quantity=10, order_type=OrderType.STOP_MARKET,
        trigger_price=1480.5, tag="TO0123456789abcdef01",
    )  # fmt: skip
    payload = adapter.build_order_payload(stop)
    assert (payload["order_type"], payload["trigger_price"]) == ("SL-M", 1480.5)
    assert (payload["market_protection"], payload["tag"]) == (-1, "TO0123456789abcdef01")
    assert "price" not in payload
    with pytest.raises(ValueError, match="trigger"):
        adapter.build_order_payload(
            OrderRequest("INFY", OrderSide.SELL, 10, order_type=OrderType.STOP_MARKET)
        )


def test_a_limit_order_has_its_price_and_no_market_protection():
    payload = _adapter(lambda request: httpx.Response(200, json={})).build_order_payload(
        OrderRequest("INFY", OrderSide.BUY, 5, order_type=OrderType.LIMIT, price=1500.0)
    )
    assert (payload["order_type"], payload["price"]) == ("LIMIT", 1500.0)
    assert "market_protection" not in payload


async def test_the_order_book_carries_the_tag_and_how_much_filled():
    row = {
        "order_id": "250101", "tradingsymbol": "INFY", "transaction_type": "SELL", "quantity": 10,
        "filled_quantity": 4, "status": "CANCELLED", "average_price": 1480.4, "tag": "TOab",
        "status_message": "Order cancelled",
    }  # fmt: skip
    bare = {"order_id": "250102", "tradingsymbol": "INFY", "quantity": 1, "status": "OPEN"}
    adapter = _adapter(lambda request: httpx.Response(200, json={"data": [row, bare]}))
    first, second = await adapter.get_order_book()
    assert (first.filled_quantity, first.tag, first.message, first.average_price) == (
        4, "TOab", "Order cancelled", 1480.4,
    )  # fmt: skip
    assert (second.filled_quantity, second.tag, second.message) == (0, None, None)


def test_build_order_payload_limit_requires_price():
    adapter = _adapter(lambda request: httpx.Response(200, json={}))
    order = OrderRequest(symbol="INFY", side=OrderSide.SELL, quantity=5, order_type=OrderType.LIMIT)
    with pytest.raises(ValueError):
        adapter.build_order_payload(order)


async def test_place_order_success():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/orders/regular"
        return httpx.Response(200, json={"data": {"order_id": "OID123"}})

    adapter = _adapter(handler)
    order = OrderRequest(symbol="INFY", side=OrderSide.BUY, quantity=10)
    result = await adapter.place_order(order)
    assert result.broker_order_id == "OID123"
    assert result.status == "submitted"


async def test_place_order_5xx_raises_broker_server_error():
    adapter = _adapter(lambda request: httpx.Response(503, text="upstream broker outage"))
    order = OrderRequest(symbol="INFY", side=OrderSide.BUY, quantity=10)
    with pytest.raises(BrokerServerError) as exc_info:
        await adapter.place_order(order)
    assert exc_info.value.status_code == 503


async def test_place_order_4xx_raises_broker_request_error_not_server_error():
    adapter = _adapter(lambda request: httpx.Response(400, text="bad tradingsymbol"))
    order = OrderRequest(symbol="BOGUS", side=OrderSide.BUY, quantity=10)
    with pytest.raises(BrokerRequestError) as exc_info:
        await adapter.place_order(order)
    assert exc_info.value.status_code == 400


async def test_modify_and_cancel_order():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PUT":
            assert request.url.path == "/orders/regular/OID123"
            return httpx.Response(200, json={"data": {"order_id": "OID123"}})
        assert request.method == "DELETE"
        return httpx.Response(200, json={"data": {"order_id": "OID123"}})

    adapter = _adapter(handler)
    modified = await adapter.modify_order("OID123", price=101.5)
    assert modified.status == "modified"
    cancelled = await adapter.cancel_order("OID123")
    assert cancelled.status == "cancelled"


async def test_get_order_book_parses_rows():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "order_id": "OID1",
                        "tradingsymbol": "INFY",
                        "transaction_type": "BUY",
                        "quantity": 10,
                        "status": "COMPLETE",
                        "average_price": 1500.5,
                    }
                ]
            },
        )

    orders = await _adapter(handler).get_order_book()
    assert len(orders) == 1
    assert orders[0].symbol == "INFY"
    assert orders[0].side == OrderSide.BUY


async def test_get_margin_parses_equity_block():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {
                    "equity": {
                        "available": {"cash": 50_000.0},
                        "utilised": {"debits": 12_000.0},
                    }
                }
            },
        )

    margin = await _adapter(handler).get_margin()
    assert margin.available_margin == 50_000.0
    assert margin.used_margin == 12_000.0


async def test_get_positions_parses_net_book():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {
                    "net": [
                        {
                            "tradingsymbol": "INFY",
                            "quantity": 10,
                            "average_price": 1500.0,
                            "pnl": 250.0,
                            "product": "MIS",
                        }
                    ]
                }
            },
        )

    positions = await _adapter(handler).get_positions()
    assert len(positions) == 1
    assert (positions[0].pnl, positions[0].product) == (250.0, "MIS")


async def test_get_quote_parses_depth():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["i"] == "NSE:INFY"
        return httpx.Response(
            200,
            json={
                "data": {
                    "NSE:INFY": {
                        "last_price": 1502.3,
                        "depth": {
                            "buy": [{"price": 1502.0, "quantity": 100}],
                            "sell": [{"price": 1502.5, "quantity": 50}],
                        },
                    }
                }
            },
        )

    quote = await _adapter(handler).get_quote("INFY")
    assert quote.last_price == 1502.3
    assert quote.bid == 1502.0
    assert quote.ask == 1502.5


_NFO_CSV = (
    "instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,"
    "tick_size,lot_size,instrument_type,segment,exchange\n"
    "1001,1,NIFTY25JAN23500CE,NIFTY,0,2025-01-30,23500.000000,0.05,50,CE,NFO-OPT,NFO\n"
    "1002,1,NIFTY25JAN23500PE,NIFTY,0,2025-01-30,23500.000000,0.05,50,PE,NFO-OPT,NFO\n"
    "1003,1,NIFTY25JAN24000CE,NIFTY,0,2025-01-30,24000.000000,0.05,50,CE,NFO-OPT,NFO\n"
    "1004,1,NIFTY25JAN24000PE,NIFTY,0,2025-01-30,24000.000000,0.05,50,PE,NFO-OPT,NFO\n"
    "1005,1,NIFTY25FEB24000CE,NIFTY,0,2025-02-27,24000.000000,0.05,50,CE,NFO-OPT,NFO\n"
    "1006,1,BANKNIFTY25JAN51000CE,BANKNIFTY,0,2025-01-30,51000.000000,0.05,15,CE,NFO-OPT,NFO\n"
    "1007,1,NIFTY25JANFUT,NIFTY,0,2025-01-30,0.000000,0.05,50,FUT,NFO-FUT,NFO\n"
)


@pytest.fixture(autouse=True)
def _reset_nfo_instrument_cache():
    """The NFO instrument dump is cached at module level (deliberately,
    per src.brokers.zerodha's own docstring -- a fresh adapter is built
    per call, so an instance attribute would never be reused). Reset it
    around every test so each test's own mock transport is genuinely
    exercised rather than silently reusing another test's cached data."""
    import src.brokers.zerodha as zerodha_module

    zerodha_module._nfo_instruments_cache = None
    zerodha_module._nfo_instruments_cache_at = 0.0
    yield
    zerodha_module._nfo_instruments_cache = None
    zerodha_module._nfo_instruments_cache_at = 0.0


def _nfo_and_quote_handler(quote_data: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/instruments/NFO":
            return httpx.Response(200, text=_NFO_CSV)
        if request.url.path == "/quote":
            requested = request.url.params.get_list("i")
            data = {key: value for key, value in quote_data.items() if key in requested}
            return httpx.Response(200, json={"status": "success", "data": data})
        raise AssertionError(f"unexpected request path {request.url.path}")

    return handler


async def test_get_option_chain_returns_real_ltp_and_oi_never_iv():
    quote_data = {
        "NFO:NIFTY25JAN23500CE": {"last_price": 340.0, "oi": 12000},
        "NFO:NIFTY25JAN23500PE": {"last_price": 40.0, "oi": 22000},
        "NFO:NIFTY25JAN24000CE": {"last_price": 120.5, "oi": 45000},
        "NFO:NIFTY25JAN24000PE": {"last_price": 95.0, "oi": 38000},
    }
    adapter = _adapter(_nfo_and_quote_handler(quote_data))
    entries = await adapter.get_option_chain("NIFTY", "2025-01-30")

    assert [e.strike for e in entries] == [23500.0, 24000.0]
    entry = next(e for e in entries if e.strike == 24000.0)
    assert entry.call_symbol == "NIFTY25JAN24000CE"
    assert entry.put_symbol == "NIFTY25JAN24000PE"
    assert entry.call_ltp == 120.5
    assert entry.put_ltp == 95.0
    assert entry.call_oi == 45000
    assert entry.put_oi == 38000
    # Kite Connect has no options-greeks field anywhere -- always None,
    # not a temporary gap.
    assert entry.call_iv is None
    assert entry.put_iv is None


async def test_get_option_chain_returns_empty_for_an_unmatched_underlying_or_expiry():
    adapter = _adapter(_nfo_and_quote_handler({}))
    assert await adapter.get_option_chain("RELIANCE", "2025-01-30") == []
    assert await adapter.get_option_chain("NIFTY", "2099-12-31") == []


async def test_get_option_chain_handles_a_strike_with_only_one_leg_listed():
    csv_text = (
        "instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,"
        "tick_size,lot_size,instrument_type,segment,exchange\n"
        "1,1,NIFTY25JAN23000CE,NIFTY,0,2025-01-30,23000.000000,0.05,50,CE,NFO-OPT,NFO\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/instruments/NFO":
            return httpx.Response(200, text=csv_text)
        if request.url.path == "/quote":
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": {"NFO:NIFTY25JAN23000CE": {"last_price": 500.0, "oi": 100}},
                },
            )
        raise AssertionError(f"unexpected request path {request.url.path}")

    adapter = _adapter(handler)
    entries = await adapter.get_option_chain("NIFTY", "2025-01-30")
    assert len(entries) == 1
    assert entries[0].put_symbol is None
    assert entries[0].put_ltp is None
    assert entries[0].put_oi is None


async def test_get_expiries_returns_sorted_unique_expiries_for_the_underlying():
    adapter = _adapter(_nfo_and_quote_handler({}))
    expiries = await adapter.get_expiries("NIFTY")
    assert expiries == ["2025-01-30", "2025-02-27"]


async def test_get_expiries_excludes_futures_and_other_underlyings():
    adapter = _adapter(_nfo_and_quote_handler({}))
    expiries = await adapter.get_expiries("BANKNIFTY")
    assert expiries == ["2025-01-30"]


async def test_nfo_instrument_dump_is_cached_across_calls_on_the_same_process():
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        if request.url.path == "/instruments/NFO":
            call_count += 1
            return httpx.Response(200, text=_NFO_CSV)
        if request.url.path == "/quote":
            return httpx.Response(200, json={"status": "success", "data": {}})
        raise AssertionError(f"unexpected request path {request.url.path}")

    adapter = _adapter(handler)
    await adapter.get_expiries("NIFTY")
    await adapter.get_expiries("NIFTY")
    await adapter.get_option_chain("NIFTY", "2025-01-30")
    assert call_count == 1


async def test_option_chain_surfaces_a_real_server_error_from_the_instrument_dump():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="kite is down")

    adapter = _adapter(handler)
    with pytest.raises(BrokerServerError):
        await adapter.get_option_chain("NIFTY", "2025-01-30")


# ---- A quote the broker did not give is an error, not a price of 0.0 ------------
# Both adapters used to answer 0.0 when the response had no entry for the symbol.
# Every consumer takes `last_price` at face value: the paper tick feed read it as
# a total price collapse and stopped out any open position, and a live order
# intent was built with a zero price and a zero position value.


@pytest.mark.parametrize(
    "body",
    [
        {"data": {}},  # no entry for the symbol at all
        {"data": {"OTHER": {"last_price": 100.0}}},  # an entry, but for another symbol
        {"data": {"INFY": {"last_price": 0}}},  # the broker's own zero
        {"data": {"INFY": {"last_price": None}}},
        {"data": {"INFY": {}}},
        {},
    ],
)
async def test_a_missing_or_zero_quote_is_an_error_not_a_zero_price(body):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    with pytest.raises(BrokerQuoteUnavailableError) as caught:
        await _adapter(handler).get_quote("INFY")

    assert caught.value.status_code == 404
    assert caught.value.symbol == "INFY"
    assert "no usable quote for INFY" in str(caught.value)
    assert isinstance(caught.value, BrokerRequestError)  # an ordinary 4xx: never trips the breaker
    assert not isinstance(caught.value, BrokerAuthError)


# ---- An unreachable broker is an outage, not a bare httpx error -------------------
# A connect/read timeout used to escape as a raw httpx exception: not a
# `BrokerServerError`, so the circuit breaker never counted it and an unreachable
# broker was called on every firing for ever -- and the log line named neither the
# broker nor the call.


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectTimeout("timed out"),
        httpx.ReadTimeout("slow"),
        httpx.ConnectError("name resolution failed"),
        httpx.RemoteProtocolError("connection reset"),
    ],
)
async def test_a_network_failure_is_a_server_side_outage_that_names_the_broker_and_call(error):
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    with pytest.raises(BrokerServerError) as caught:
        await _adapter(handler).get_quote("INFY")

    assert caught.value.status_code == 503
    message = str(caught.value)
    assert message.startswith("zerodha GET /quote: unreachable (")
    assert type(error).__name__ in message
    assert isinstance(caught.value.__cause__, httpx.TransportError)


async def test_a_response_that_arrives_is_not_called_unreachable():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={})

    with pytest.raises(BrokerRequestError) as caught:
        await _adapter(handler).get_quote("INFY")

    assert "unreachable" not in str(caught.value)


async def test_an_unreachable_instruments_download_is_an_outage_too():
    """The NFO instruments dump has its own request path (the option chain depends
    on it); it must map a network failure the same way `_request` does."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out")

    with pytest.raises(BrokerServerError) as caught:
        await _adapter(handler).get_expiries("NIFTY")

    assert caught.value.status_code == 503
    assert str(caught.value).startswith("zerodha GET /instruments/NFO: unreachable (")


# ---- Kite's quote endpoint speaks `exchange:tradingsymbol` ----
# Kite's docs key the request and the response by "NSE:INFY"; the adapter sent and looked
# up the bare symbol, so against the real API a plain symbol could only ever find nothing
# (and used to be turned into a quote priced 0.0).


@pytest.mark.parametrize(
    ("symbol", "requested"),
    [
        ("INFY", "NSE:INFY"),
        ("NSE:INFY", "NSE:INFY"),
        ("BSE:INFY", "BSE:INFY"),
        ("NIFTY 50", "NSE:NIFTY 50"),
    ],
)
async def test_a_quote_is_requested_by_exchange_and_symbol(symbol, requested):
    asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params["i"])
        return httpx.Response(200, json={"data": {requested: {"last_price": 123.5}}})

    quote = await _adapter(handler).get_quote(symbol)

    assert asked == [requested]
    assert quote.last_price == 123.5 and quote.symbol == symbol  # the caller's own symbol back


@pytest.mark.parametrize(
    ("symbol", "requested"),
    [
        ("NIFTY", "NSE:NIFTY 50"),
        ("nifty", "NSE:NIFTY 50"),
        ("  NIFTY ", "NSE:NIFTY 50"),
        ("BANKNIFTY", "NSE:NIFTY BANK"),
        ("FINNIFTY", "NSE:NIFTY FIN SERVICE"),
        ("MIDCPNIFTY", "NSE:NIFTY MID SELECT"),
        ("SENSEX", "BSE:SENSEX"),
        ("INDIAVIX", "NSE:INDIA VIX"),
    ],
)
async def test_an_index_short_name_is_requested_by_its_real_kite_key(symbol, requested):
    """`NSE:NIFTY` finds nothing at Kite -- the index is `NSE:NIFTY 50` -- so the option chain's
    spot lookup for NIFTY/BANKNIFTY silently returned no spot and no ATM strike."""
    asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params["i"])
        return httpx.Response(200, json={"data": {requested: {"last_price": 23146.15}}})

    quote = await _adapter(handler).get_quote(symbol)

    assert asked == [requested]
    assert quote.last_price == 23146.15 and quote.symbol == symbol


async def test_a_qualified_index_key_and_an_equity_that_merely_resembles_one_are_untouched():
    asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params["i"])
        return httpx.Response(200, json={"data": {asked[-1]: {"last_price": 1.0}}})

    adapter = _adapter(handler)
    await adapter.get_quote("NSE:NIFTY BANK")  # already qualified: not re-mapped
    await adapter.get_quote("NIFTYBEES")  # an ETF whose name starts with NIFTY: a plain NSE equity

    assert asked == ["NSE:NIFTY BANK", "NSE:NIFTYBEES"]


async def test_a_response_keyed_by_the_bare_symbol_is_still_read():
    """Tolerant on the way back: a mock or a proxy that answers by the bare symbol."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": {"INFY": {"last_price": 99.0}}})

    assert (await _adapter(handler).get_quote("INFY")).last_price == 99.0


async def test_an_entry_for_another_exchange_is_not_taken_for_this_one():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": {"BSE:INFY": {"last_price": 99.0}}})

    with pytest.raises(BrokerQuoteUnavailableError):
        await _adapter(handler).get_quote("INFY")  # asked for NSE:INFY
