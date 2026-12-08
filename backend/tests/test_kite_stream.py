"""The read-only Kite stream (phase g6) against a real local WebSocket server standing in for
ws.kite.trade: it subscribes in full mode, delivers ticks, ignores heartbeats and order postbacks,
reconnects after a drop, stops on a refused token, and never shows the token. The server's frames
are built from the published layout; the tokens and prices are test data."""

import asyncio
import json
import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any

import pytest
from websockets.asyncio.server import ServerConnection, serve

from src.brokers.kite_stream import KiteStream
from src.brokers.kite_ticker import KiteTick, encode_frame, encode_full_packet

API_KEY = "test-api-key-1"
ACCESS_TOKEN = "test-access-token-SECRET"
TOKENS = [738561, 3584002]
AT = datetime(2026, 12, 9, 4, 1, 7, tzinfo=UTC)


def _frame(price: float, volume: int) -> bytes:
    return encode_frame(
        [
            encode_full_packet(token=t, last_price=price, volume=volume, exchange_time=AT)
            for t in TOKENS
        ]
    )


class FakeKite:
    """Records each connection's requests and plays a script of messages to it."""

    def __init__(self, scripts: list[list[Any]], refuse: HTTPStatus | None = None):
        self.scripts = scripts
        self.refuse = refuse
        self.requests: list[list[dict[str, Any]]] = []
        self.paths: list[str] = []

    def process_request(self, connection: ServerConnection, request: Any) -> Any:
        self.paths.append(request.path)
        if self.refuse is not None:
            return connection.respond(self.refuse, "refused\n")
        return None

    async def handler(self, ws: ServerConnection) -> None:
        index = len(self.requests)
        received: list[dict[str, Any]] = []
        self.requests.append(received)
        for _ in range(2):  # subscribe, then mode
            received.append(json.loads(await ws.recv()))
        script = self.scripts[min(index, len(self.scripts) - 1)]
        for item in script:
            if item == "close":
                return
            await ws.send(item)
        await ws.wait_closed()  # stay open until either side closes


class Collector:
    def __init__(self) -> None:
        self.batches: list[tuple[list[KiteTick], datetime]] = []
        self.arrived = asyncio.Event()

    def __call__(self, ticks: Sequence[KiteTick], received_at: datetime) -> None:
        self.batches.append((list(ticks), received_at))
        self.arrived.set()

    def prices(self) -> list[float]:
        return [t.last_price for batch, _ in self.batches for t in batch]


async def _until(predicate, timeout: float = 5.0) -> None:
    async def wait() -> None:
        while not predicate():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(wait(), timeout)


async def _stream(fake: FakeKite, collector: Collector) -> tuple[KiteStream, Any]:
    server = await serve(fake.handler, "127.0.0.1", 0, process_request=fake.process_request)
    port = server.sockets[0].getsockname()[1]
    stream = KiteStream(
        api_key=API_KEY,
        access_token=ACCESS_TOKEN,
        tokens=TOKENS,
        on_ticks=collector,
        url=f"ws://127.0.0.1:{port}",
        first_retry_seconds=0.05,
        max_retry_seconds=0.2,
        connect_options={"proxy": None},
    )
    return stream, server


async def test_it_subscribes_in_full_mode_and_delivers_ticks_with_their_arrival_time():
    fake = FakeKite([[_frame(1200.5, 10)]])
    collector = Collector()
    stream, server = await _stream(fake, collector)
    async with server:
        stream.start()
        await asyncio.wait_for(collector.arrived.wait(), 5)
        await stream.stop()
    assert fake.requests[0] == [
        {"a": "subscribe", "v": TOKENS},
        {"a": "mode", "v": ["full", TOKENS]},
    ]
    assert fake.paths[0] == f"/?api_key={API_KEY}&access_token={ACCESS_TOKEN}"
    ticks, received_at = collector.batches[0]
    assert [(t.token, t.last_price, t.volume) for t in ticks] == [
        (738561, 1200.5, 10),
        (3584002, 1200.5, 10),
    ]
    assert received_at.tzinfo is not None
    assert stream.status.ticks == 2 and stream.status.connections == 1
    assert stream.status.state == "stopped"


async def test_heartbeats_order_postbacks_and_unknown_packets_are_not_ticks():
    order = json.dumps({"type": "order", "data": {"order_id": "1"}})
    notice = json.dumps({"type": "message", "data": "hello"})
    odd = encode_frame([bytes(13)])
    fake = FakeKite([[b"\x00", order, notice, odd, _frame(800.0, 5)]])
    collector = Collector()
    stream, server = await _stream(fake, collector)
    async with server:
        stream.start()
        await asyncio.wait_for(collector.arrived.wait(), 5)
        await stream.stop()
    assert collector.prices() == [800.0, 800.0]
    assert stream.status.skipped_packets == 1


async def test_a_server_error_is_recorded_with_the_credentials_masked():
    error = json.dumps({"type": "error", "data": f"bad session {ACCESS_TOKEN} for {API_KEY}"})
    fake = FakeKite([[error, _frame(1.0, 1)]])
    collector = Collector()
    stream, server = await _stream(fake, collector)
    async with server:
        stream.start()
        await asyncio.wait_for(collector.arrived.wait(), 5)
        await stream.stop()
    assert stream.status.last_error == "Kite: bad session *** for ***"


async def test_a_dropped_connection_is_reconnected_and_resubscribed():
    fake = FakeKite([[_frame(100.0, 1), "close"], [_frame(101.0, 2)]])
    collector = Collector()
    stream, server = await _stream(fake, collector)
    async with server:
        stream.start()
        await _until(lambda: 101.0 in collector.prices())
        await stream.stop()
    assert stream.status.connections == 2
    assert fake.requests[1][0] == {"a": "subscribe", "v": TOKENS}
    assert fake.requests[1][1] == {"a": "mode", "v": ["full", TOKENS]}


@pytest.mark.parametrize("status", [HTTPStatus.FORBIDDEN, HTTPStatus.UNAUTHORIZED])
async def test_a_refused_token_stops_the_stream_instead_of_retrying(status):
    fake = FakeKite([[]], refuse=status)
    stream, server = await _stream(fake, Collector())
    async with server:
        stream.start()
        await _until(lambda: stream.status.state == "refused")
        await asyncio.sleep(0.3)  # longer than several retry waits
        assert not stream.running
    assert len(fake.paths) == 1
    assert stream.status.last_error == f"handshake refused: HTTP {int(status)}"
    await stream.stop()
    assert stream.status.state == "refused"


async def test_other_handshake_failures_are_retried():
    fake = FakeKite([[]], refuse=HTTPStatus.SERVICE_UNAVAILABLE)
    stream, server = await _stream(fake, Collector())
    async with server:
        stream.start()
        await _until(lambda: len(fake.paths) >= 3)
        await stream.stop()
    assert stream.status.state == "stopped"


async def test_health_is_streaming_with_a_recent_tick():
    fake = FakeKite([[_frame(10.0, 1)]])
    collector = Collector()
    stream, server = await _stream(fake, collector)
    async with server:
        assert not stream.healthy(datetime.now(UTC), 10)
        stream.start()
        await asyncio.wait_for(collector.arrived.wait(), 5)
        last = stream.status.last_tick_at
        assert last is not None
        assert stream.healthy(last, 10)
        assert not stream.healthy(last.replace(year=2030), 10)
        await stream.stop()
    assert not stream.healthy(last, 10)


async def test_a_handler_that_raises_does_not_end_the_stream():
    fake = FakeKite([[_frame(1.0, 1), _frame(2.0, 2)]])
    seen: list[float] = []

    def handler(ticks: Sequence[KiteTick], _at: datetime) -> None:
        seen.extend(t.last_price for t in ticks)
        if len(seen) == 2:
            raise RuntimeError("consumer bug")

    stream, server = await _stream(fake, handler)  # type: ignore[arg-type]
    async with server:
        stream.start()
        await _until(lambda: len(seen) == 4)
        await stream.stop()
    assert stream.status.connections == 1


async def test_every_binary_message_reaches_the_frame_handler_even_when_it_raises():
    """The recorder's hook: each binary message as it came, heartbeats included, and a failing
    recorder neither stops the stream nor the ticks."""
    first, second = _frame(1.0, 1), _frame(2.0, 2)
    fake = FakeKite([[first, b"\x00", second]])
    frames: list[bytes] = []

    def on_frame(data: bytes, _at: datetime) -> None:
        frames.append(data)
        raise RuntimeError("recorder bug")

    collector = Collector()
    server = await serve(fake.handler, "127.0.0.1", 0, process_request=fake.process_request)
    port = server.sockets[0].getsockname()[1]
    stream = KiteStream(
        api_key=API_KEY,
        access_token=ACCESS_TOKEN,
        tokens=TOKENS,
        on_ticks=collector,
        on_frame=on_frame,
        url=f"ws://127.0.0.1:{port}",
        connect_options={"proxy": None},
    )
    async with server:
        stream.start()
        await _until(lambda: len(collector.prices()) == 4)
        await stream.stop()
    assert frames == [first, b"\x00", second]
    assert stream.status.connections == 1


async def test_the_token_never_reaches_the_logs(caplog, capsys):
    caplog.set_level(logging.DEBUG)
    fake = FakeKite([[_frame(1.0, 1), "close"], [_frame(2.0, 2)]])
    collector = Collector()
    stream, server = await _stream(fake, collector)
    async with server:
        stream.start()
        await _until(lambda: 2.0 in collector.prices())
        await stream.stop()
    printed = capsys.readouterr()
    # The fake server's own log prints the request line it received; that side is Kite's.
    ours = [r.getMessage() for r in caplog.records if not r.name.startswith("websockets.server")]
    assert any("kite_stream" in r.name or "websockets" in r.name for r in caplog.records)
    for text in (*ours, printed.out, printed.err):
        assert ACCESS_TOKEN not in text and API_KEY not in text
    # The control: at debug level the library prints the request line, query string and all.
    assert any(ACCESS_TOKEN in r.getMessage() for r in caplog.records)


def test_the_instrument_list_is_kites_published_limit_at_most():
    with pytest.raises(ValueError, match="3000"):
        KiteStream(api_key="k", access_token="t", tokens=range(3001), on_ticks=lambda *_: None)
    with pytest.raises(ValueError):
        KiteStream(api_key="k", access_token="t", tokens=[], on_ticks=lambda *_: None)
    stream = KiteStream(api_key="k", access_token="t", tokens=[5, 5, 6], on_ticks=lambda *_: None)
    assert stream.tokens == [5, 6]
