"""Kite Connect's WebSocket market-data messages, decoded (Screener gaps plan, phase g6).

Pure functions: no network, no credentials. The layout is Zerodha's published one
(<https://kite.trade/docs/connect/v3/websocket/>, read 2026-12-08), and what that page leaves out
is taken from Zerodha's own client, pykiteconnect (`kiteconnect/ticker.py`, MIT licence, read the
same day): integers are big-endian and unsigned, timestamps are Unix seconds, and the price
divisor follows the segment in the token's low byte.

A binary message is a 2-byte packet count, then for each packet a 2-byte length and the packet.
Every packet starts with the 4-byte instrument token. The length says the mode:

- 8 bytes, `ltp`: the last traded price only.
- 28 or 32 bytes, an index (`quote` or `full`): price, the day's high, low, open and close,
  the change, and in `full` the exchange's timestamp.
- 44 bytes, `quote`: price, last traded quantity, average price, the day's volume, total buy and
  sell quantity, the day's open, high, low and close.
- 184 bytes, `full`: `quote` plus the last trade time, open interest with its day high and low,
  the exchange's timestamp, and five levels of depth on each side.

Prices are in paise (divided by 100), except in the currency segment (10,000,000) and the BSE
currency and NCO segments (10,000). A message of a byte or so is the keep-alive heartbeat sent
when nothing is streaming. A packet of any other length is skipped and counted, never guessed at.

Text messages are JSON: `{"type": "order" | "error" | "message", "data": ...}`. The Screener
reads market data only: an order postback is dropped unread (`ServerMessage.kind` only).
"""

import json
import struct
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

Mode = Literal["ltp", "quote", "full"]
MODES: tuple[Mode, ...] = ("ltp", "quote", "full")

# The token's low byte is its segment (pykiteconnect's EXCHANGE_MAP).
SEGMENT_CDS = 3  # NSE currency
SEGMENT_BCD = 6  # BSE currency
SEGMENT_INDICES = 9
SEGMENT_NCO = 12

LTP_PACKET = 8
INDEX_QUOTE_PACKET = 28
INDEX_FULL_PACKET = 32
QUOTE_PACKET = 44
FULL_PACKET = 184
DEPTH_LEVELS = 5
DEPTH_ENTRY_BYTES = 12  # quantity (4), price (4), orders (2), two bytes of padding

# Kite's published limits: 3,000 instruments a connection, 3 connections an API key.
MAX_TOKENS_PER_CONNECTION = 3000


@dataclass(frozen=True, slots=True)
class DepthEntry:
    quantity: int
    price: float
    orders: int


@dataclass(frozen=True, slots=True)
class KiteTick:
    """One instrument's packet. Fields its mode does not carry are None."""

    token: int
    mode: Mode
    tradable: bool
    last_price: float
    last_quantity: int | None = None
    average_price: float | None = None
    volume: int | None = None  # the day's traded volume so far
    buy_quantity: int | None = None
    sell_quantity: int | None = None
    day_open: float | None = None
    day_high: float | None = None
    day_low: float | None = None
    day_close: float | None = None  # the previous session's close while the market is open
    last_trade_time: datetime | None = None
    oi: int | None = None
    oi_day_high: int | None = None
    oi_day_low: int | None = None
    exchange_time: datetime | None = None
    bids: tuple[DepthEntry, ...] = field(default_factory=tuple)
    asks: tuple[DepthEntry, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class Frame:
    """What one binary message held. `heartbeat` is the keep-alive; `skipped` counts packets of a
    length this decoder does not know."""

    ticks: tuple[KiteTick, ...] = ()
    heartbeat: bool = False
    skipped: int = 0


@dataclass(frozen=True, slots=True)
class ServerMessage:
    """A text message. Only `error` and `message` carry their text here; an `order` postback's
    payload is not kept (the Screener has no use for orders)."""

    kind: str
    text: str | None = None


class MalformedFrameError(ValueError):
    """The message is shorter than its own headers say: a corrupt or truncated frame."""


def _u32(data: bytes, start: int) -> int:
    return int(struct.unpack_from(">I", data, start)[0])


def _u16(data: bytes, start: int) -> int:
    return int(struct.unpack_from(">H", data, start)[0])


def price_divisor(token: int) -> float:
    segment = token & 0xFF
    if segment == SEGMENT_CDS:
        return 10_000_000.0
    if segment in (SEGMENT_BCD, SEGMENT_NCO):
        return 10_000.0
    return 100.0


def _timestamp(seconds: int) -> datetime | None:
    """Unix seconds as an aware time; 0 (not set) is None."""
    if seconds <= 0:
        return None
    return datetime.fromtimestamp(seconds, tz=UTC)


def _depth(packet: bytes, start: int, divisor: float) -> tuple[DepthEntry, ...]:
    return tuple(
        DepthEntry(
            quantity=_u32(packet, offset),
            price=_u32(packet, offset + 4) / divisor,
            orders=_u16(packet, offset + 8),
        )
        for offset in range(start, start + DEPTH_LEVELS * DEPTH_ENTRY_BYTES, DEPTH_ENTRY_BYTES)
    )


def decode_packet(packet: bytes) -> KiteTick | None:
    """One packet as a tick, or None for a length this decoder does not know."""
    size = len(packet)
    if size not in (LTP_PACKET, INDEX_QUOTE_PACKET, INDEX_FULL_PACKET, QUOTE_PACKET, FULL_PACKET):
        return None
    token = _u32(packet, 0)
    divisor = price_divisor(token)
    tradable = (token & 0xFF) != SEGMENT_INDICES
    last_price = _u32(packet, 4) / divisor
    if size == LTP_PACKET:
        return KiteTick(token, "ltp", tradable, last_price)
    if size in (INDEX_QUOTE_PACKET, INDEX_FULL_PACKET):
        return KiteTick(
            token,
            "full" if size == INDEX_FULL_PACKET else "quote",
            tradable,
            last_price,
            day_high=_u32(packet, 8) / divisor,
            day_low=_u32(packet, 12) / divisor,
            day_open=_u32(packet, 16) / divisor,
            day_close=_u32(packet, 20) / divisor,
            exchange_time=_timestamp(_u32(packet, 28)) if size == INDEX_FULL_PACKET else None,
        )
    full = size == FULL_PACKET
    return KiteTick(
        token,
        "full" if full else "quote",
        tradable,
        last_price,
        last_quantity=_u32(packet, 8),
        average_price=_u32(packet, 12) / divisor,
        volume=_u32(packet, 16),
        buy_quantity=_u32(packet, 20),
        sell_quantity=_u32(packet, 24),
        day_open=_u32(packet, 28) / divisor,
        day_high=_u32(packet, 32) / divisor,
        day_low=_u32(packet, 36) / divisor,
        day_close=_u32(packet, 40) / divisor,
        last_trade_time=_timestamp(_u32(packet, 44)) if full else None,
        oi=_u32(packet, 48) if full else None,
        oi_day_high=_u32(packet, 52) if full else None,
        oi_day_low=_u32(packet, 56) if full else None,
        exchange_time=_timestamp(_u32(packet, 60)) if full else None,
        bids=_depth(packet, 64, divisor) if full else (),
        asks=_depth(packet, 64 + DEPTH_LEVELS * DEPTH_ENTRY_BYTES, divisor) if full else (),
    )


def decode_frame(message: bytes) -> Frame:
    """A binary message's packets. A message under two bytes is the heartbeat; one that ends
    before its headers say it should raises `MalformedFrameError` (nothing half-read is kept)."""
    if len(message) < 2:
        return Frame(heartbeat=True)
    count = _u16(message, 0)
    ticks: list[KiteTick] = []
    skipped = 0
    offset = 2
    for _ in range(count):
        if offset + 2 > len(message):
            raise MalformedFrameError(f"frame ends inside packet header at byte {offset}")
        length = _u16(message, offset)
        start, end = offset + 2, offset + 2 + length
        if end > len(message):
            raise MalformedFrameError(f"packet of {length} bytes runs past the frame's end")
        tick = decode_packet(message[start:end])
        if tick is None:
            skipped += 1
        else:
            ticks.append(tick)
        offset = end
    return Frame(tuple(ticks), skipped=skipped)


def decode_text(message: str | bytes) -> ServerMessage | None:
    """A text message's kind, and the text of an error or a broker message. None for anything
    that is not a JSON object with a `type`."""
    try:
        data = json.loads(message)
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("type"), str):
        return None
    kind = data["type"]
    if kind in ("error", "message"):
        return ServerMessage(kind, str(data.get("data", "")))
    return ServerMessage(kind)


def subscribe_request(tokens: list[int]) -> str:
    return json.dumps({"a": "subscribe", "v": tokens})


def unsubscribe_request(tokens: list[int]) -> str:
    return json.dumps({"a": "unsubscribe", "v": tokens})


def mode_request(mode: Mode, tokens: list[int]) -> str:
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")
    return json.dumps({"a": "mode", "v": [mode, tokens]})


# ---- encoding, for tests and recordings replayed through a local server ----


def encode_frame(packets: list[bytes]) -> bytes:
    """The inverse of `decode_frame`'s framing."""
    out = bytearray(struct.pack(">H", len(packets)))
    for packet in packets:
        out += struct.pack(">H", len(packet)) + packet
    return bytes(out)


def encode_full_packet(
    *,
    token: int,
    last_price: float,
    volume: int,
    oi: int = 0,
    exchange_time: datetime | None = None,
    last_trade_time: datetime | None = None,
    day_high: float | None = None,
    day_low: float | None = None,
) -> bytes:
    """A 184-byte `full` packet in the published layout (depth left empty)."""
    divisor = price_divisor(token)

    def paise(value: float) -> int:
        return round(value * divisor)

    def seconds(moment: datetime | None) -> int:
        return int(moment.timestamp()) if moment is not None else 0

    head = struct.pack(
        ">16I",
        token,
        paise(last_price),
        1,  # last traded quantity
        paise(last_price),  # average price
        volume,
        0,  # total buy quantity
        0,  # total sell quantity
        paise(last_price),  # day open
        paise(day_high if day_high is not None else last_price),
        paise(day_low if day_low is not None else last_price),
        paise(last_price),  # previous close
        seconds(last_trade_time),
        oi,
        oi,  # OI day high
        oi,  # OI day low
        seconds(exchange_time),
    )
    return head + bytes(FULL_PACKET - len(head))


def describe(tick: KiteTick) -> dict[str, Any]:
    """A tick as plain values (recordings, logs)."""
    return {
        "token": tick.token,
        "mode": tick.mode,
        "last_price": tick.last_price,
        "volume": tick.volume,
        "oi": tick.oi,
        "exchange_time": tick.exchange_time.isoformat() if tick.exchange_time else None,
        "last_trade_time": tick.last_trade_time.isoformat() if tick.last_trade_time else None,
    }
