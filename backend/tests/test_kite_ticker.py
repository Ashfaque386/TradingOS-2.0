"""Kite's WebSocket messages decoded (phase g6). Packets here are built byte by byte from the
published layout (kite.trade/docs/connect/v3/websocket, with byte order and timestamp units from
Zerodha's pykiteconnect), not recorded: the tokens and prices are test data. Recorded frames from
a live session are replayed in tests/test_kite_stream_recorded.py once they exist."""

import json
import struct
from datetime import UTC, datetime

import pytest

from src.brokers.kite_ticker import (
    FULL_PACKET,
    MalformedFrameError,
    ServerMessage,
    decode_frame,
    decode_packet,
    decode_text,
    encode_frame,
    encode_full_packet,
    mode_request,
    price_divisor,
    subscribe_request,
    unsubscribe_request,
)

NSE_TOKEN = 738561  # low byte 1: an NSE equity token's segment
NFO_TOKEN = (14_000 << 8) | 2  # low byte 2: NFO
INDEX_TOKEN = 256265  # low byte 9: indices
CDS_TOKEN = (500 << 8) | 3  # low byte 3: currency
AT = datetime(2026, 12, 9, 4, 1, 7, tzinfo=UTC)  # 09:31:07 IST


def _full(token: int, *, depth: bool = True) -> bytes:
    head = struct.pack(
        ">16I",
        token,
        120_050,  # last price 1200.50
        25,  # last traded quantity
        119_875,  # average price 1198.75
        3_456_789,  # volume
        11_000,  # total buy quantity
        12_000,  # total sell quantity
        118_000,  # open
        121_200,  # high
        117_500,  # low
        119_000,  # previous close
        int(AT.timestamp()) - 1,  # last trade time
        5_250_000,  # OI
        5_300_000,  # OI day high
        5_100_000,  # OI day low
        int(AT.timestamp()),  # exchange timestamp
    )
    levels = b""
    if depth:
        for i in range(10):
            levels += struct.pack(">IIH", 100 + i, 120_000 + i * 5, i + 1) + b"\x00\x00"
    else:
        levels = bytes(120)
    packet = head + levels
    assert len(packet) == FULL_PACKET
    return packet


def test_a_full_packet_gives_every_field_in_rupees_and_aware_times():
    tick = decode_packet(_full(NFO_TOKEN))
    assert tick is not None and tick.mode == "full" and tick.tradable
    assert tick.token == NFO_TOKEN
    assert tick.last_price == 1200.5 and tick.average_price == 1198.75
    assert (tick.last_quantity, tick.volume) == (25, 3_456_789)
    assert (tick.buy_quantity, tick.sell_quantity) == (11_000, 12_000)
    assert (tick.day_open, tick.day_high, tick.day_low, tick.day_close) == (
        1180.0,
        1212.0,
        1175.0,
        1190.0,
    )
    assert (tick.oi, tick.oi_day_high, tick.oi_day_low) == (5_250_000, 5_300_000, 5_100_000)
    assert tick.exchange_time == AT
    assert tick.last_trade_time == datetime(2026, 12, 9, 4, 1, 6, tzinfo=UTC)
    # Five bids then five asks; each entry is quantity, price, orders and two padding bytes.
    assert [(d.quantity, d.price, d.orders) for d in tick.bids][:2] == [
        (100, 1200.0, 1),
        (101, 1200.05, 2),
    ]
    assert len(tick.bids) == len(tick.asks) == 5
    assert (tick.asks[0].quantity, tick.asks[0].price, tick.asks[0].orders) == (105, 1200.25, 6)


def test_a_quote_packet_stops_at_the_previous_close():
    tick = decode_packet(_full(NSE_TOKEN)[:44])
    assert tick is not None and tick.mode == "quote"
    assert tick.volume == 3_456_789 and tick.day_close == 1190.0
    assert tick.oi is None and tick.exchange_time is None and tick.bids == ()


def test_an_ltp_packet_is_the_price_only():
    tick = decode_packet(struct.pack(">II", NSE_TOKEN, 99_995))
    assert tick is not None and (tick.mode, tick.last_price, tick.volume) == ("ltp", 999.95, None)


def test_index_packets_are_not_tradable_and_order_high_low_open_close():
    body = struct.pack(">7I", INDEX_TOKEN, 2_431_050, 2_450_000, 2_410_000, 2_420_000, 2_425_000, 6)
    quote = decode_packet(body)
    assert quote is not None and quote.mode == "quote" and quote.tradable is False
    assert (quote.last_price, quote.day_high, quote.day_low) == (24310.5, 24500.0, 24100.0)
    assert (quote.day_open, quote.day_close) == (24200.0, 24250.0)
    full = decode_packet(body + struct.pack(">I", int(AT.timestamp())))
    assert full is not None and full.mode == "full" and full.exchange_time == AT


def test_the_price_divisor_follows_the_tokens_segment():
    assert price_divisor(NSE_TOKEN) == 100.0
    assert price_divisor(CDS_TOKEN) == 10_000_000.0
    assert price_divisor((7 << 8) | 6) == 10_000.0
    assert price_divisor((7 << 8) | 12) == 10_000.0
    tick = decode_packet(struct.pack(">II", CDS_TOKEN, 834_512_500))
    assert tick is not None and tick.last_price == pytest.approx(83.45125)


def test_a_frame_splits_into_its_packets_and_skips_unknown_lengths():
    ltp = struct.pack(">II", NSE_TOKEN, 120_000)
    unknown = bytes(13)
    frame = decode_frame(encode_frame([_full(NFO_TOKEN), unknown, ltp]))
    assert [t.mode for t in frame.ticks] == ["full", "ltp"]
    assert frame.skipped == 1 and not frame.heartbeat


def test_the_one_byte_message_is_the_heartbeat():
    assert decode_frame(b"\x00") == decode_frame(b"")
    assert decode_frame(b"\x00").heartbeat and decode_frame(b"\x00").ticks == ()


def test_a_truncated_frame_is_refused_not_half_read():
    whole = encode_frame([_full(NFO_TOKEN)])
    with pytest.raises(MalformedFrameError):
        decode_frame(whole[:-1])
    with pytest.raises(MalformedFrameError):
        decode_frame(struct.pack(">H", 2) + whole[2:])  # says two packets, holds one


def test_zero_timestamps_are_unknown_not_1970():
    packet = bytearray(_full(NFO_TOKEN))
    packet[44:48] = bytes(4)
    packet[60:64] = bytes(4)
    tick = decode_packet(bytes(packet))
    assert tick is not None and tick.exchange_time is None and tick.last_trade_time is None


def test_text_messages_keep_errors_and_notices_and_drop_order_postbacks():
    assert decode_text('{"type": "error", "data": "Invalid token"}') == ServerMessage(
        "error", "Invalid token"
    )
    assert decode_text('{"type": "message", "data": "Maintenance at 6"}') == ServerMessage(
        "message", "Maintenance at 6"
    )
    order = decode_text(json.dumps({"type": "order", "data": {"order_id": "1", "price": 10}}))
    assert order == ServerMessage("order") and order.text is None
    assert decode_text("not json") is None and decode_text("[1, 2]") is None


def test_requests_are_the_published_json():
    assert json.loads(subscribe_request([1, 2])) == {"a": "subscribe", "v": [1, 2]}
    assert json.loads(unsubscribe_request([1])) == {"a": "unsubscribe", "v": [1]}
    assert json.loads(mode_request("full", [1, 2])) == {"a": "mode", "v": ["full", [1, 2]]}
    with pytest.raises(ValueError):
        mode_request("everything", [1])  # type: ignore[arg-type]


def test_the_encoder_writes_what_the_decoder_reads():
    packet = encode_full_packet(
        token=NFO_TOKEN, last_price=801.35, volume=42, oi=7_500, exchange_time=AT, day_high=805.0
    )
    tick = decode_frame(encode_frame([packet])).ticks[0]
    assert (tick.last_price, tick.volume, tick.oi, tick.exchange_time) == (801.35, 42, 7_500, AT)
    assert tick.day_high == 805.0 and tick.day_low == 801.35
