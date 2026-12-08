"""A read-only Kite Connect market-data stream (Screener gaps plan, phase g6).

One WebSocket connection to `wss://ws.kite.trade`, subscribed in `full` mode to a fixed list of
instrument tokens (Kite allows 3,000 a connection), handing each binary message's ticks to a
callback with the moment they arrived. Decoding is `src.brokers.kite_ticker`.

It reads market data and nothing else. It never sends anything but the subscribe and mode
requests, and it drops the order postbacks Kite also sends down this connection unread. It does
not import a broker adapter, so it has no order method to reach
(tests/test_screener_import_closure.py).

Liveness and recovery:
- WebSocket pings every 2.5 s, and the connection is dropped when no pong comes within 5 s (the
  same intervals as Zerodha's own client).
- A dropped connection is retried after 1, 2, 4 ... seconds, at most 60 apart, for as long as the
  caller keeps the stream running; the wait goes back to 1 s once a connection has delivered data.
- A handshake refused with 401 or 403 (an expired or wrong access token) stops the stream as
  `refused`: retrying cannot help until the operator reconnects the broker, and the caller falls
  back to polling, which reports the expired session in its own words.

The access token travels in the URL, as Kite requires. It is never logged: errors are recorded
with both credentials masked, and the websockets library's own logger is kept above debug level,
where it would print the request line.
"""

import asyncio
import contextlib
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urlencode

import structlog
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from src.brokers.kite_ticker import (
    MAX_TOKENS_PER_CONNECTION,
    KiteTick,
    MalformedFrameError,
    decode_frame,
    decode_text,
    mode_request,
    subscribe_request,
)

logger = structlog.get_logger(__name__)

DEFAULT_URL = "wss://ws.kite.trade"
PING_INTERVAL_SECONDS = 2.5
PING_TIMEOUT_SECONDS = 5.0
OPEN_TIMEOUT_SECONDS = 30.0
FIRST_RETRY_SECONDS = 1.0
MAX_RETRY_SECONDS = 60.0
MAX_MESSAGE_BYTES = 4 * 1024 * 1024  # a full frame for every instrument is ~186 bytes each

# The library logs the request line, query string and all, at debug level.
_websockets_logger = logging.getLogger("src.brokers.kite_stream.websockets")
_websockets_logger.setLevel(logging.WARNING)

StreamState = Literal["stopped", "connecting", "streaming", "reconnecting", "refused"]
TickHandler = Callable[[Sequence[KiteTick], datetime], None]
# Every binary message as it arrived, before decoding (heartbeats included): for a recorder.
FrameHandler = Callable[[bytes, datetime], None]


@dataclass
class StreamStatus:
    state: StreamState = "stopped"
    connected_at: datetime | None = None
    last_tick_at: datetime | None = None
    connections: int = 0
    ticks: int = 0
    skipped_packets: int = 0
    malformed_frames: int = 0
    last_error: str | None = None


class KiteStream:
    def __init__(
        self,
        *,
        api_key: str,
        access_token: str,
        tokens: Sequence[int],
        on_ticks: TickHandler,
        on_frame: FrameHandler | None = None,
        url: str = DEFAULT_URL,
        first_retry_seconds: float = FIRST_RETRY_SECONDS,
        max_retry_seconds: float = MAX_RETRY_SECONDS,
        ping_interval: float = PING_INTERVAL_SECONDS,
        ping_timeout: float = PING_TIMEOUT_SECONDS,
        connect_options: dict[str, Any] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        unique = list(dict.fromkeys(int(t) for t in tokens))
        if not unique:
            raise ValueError("a stream needs at least one instrument token")
        if len(unique) > MAX_TOKENS_PER_CONNECTION:
            raise ValueError(
                f"{len(unique)} instruments: Kite allows {MAX_TOKENS_PER_CONNECTION} a connection"
            )
        self.tokens = unique
        self.status = StreamStatus()
        self._secrets = tuple(s for s in (api_key, access_token) if s)
        self._url = f"{url}?{urlencode({'api_key': api_key, 'access_token': access_token})}"
        self._on_ticks = on_ticks
        self._on_frame = on_frame
        self._first_retry = first_retry_seconds
        self._max_retry = max_retry_seconds
        self._ping_interval = ping_interval
        self._ping_timeout = ping_timeout
        self._connect_options = connect_options or {}
        self._now = now
        self._task: asyncio.Task[None] | None = None

    # -- the caller's controls --

    def start(self) -> None:
        if self._task is None or self._task.done():
            self.status.state = "connecting"
            self._task = asyncio.create_task(self._run(), name="kite-stream")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if self.status.state != "refused":
            self.status.state = "stopped"

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def healthy(self, now: datetime, quiet_seconds: float) -> bool:
        """Connected, and a tick arrived within `quiet_seconds`."""
        last = self.status.last_tick_at
        return (
            self.status.state == "streaming"
            and last is not None
            and (now - last).total_seconds() <= quiet_seconds
        )

    # -- the connection --

    def _mask(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, "***")
        return text

    async def _run(self) -> None:
        delay = self._first_retry
        while True:
            self.status.state = "connecting" if self.status.connections == 0 else "reconnecting"
            delivered = False
            try:
                async with connect(
                    self._url,
                    ping_interval=self._ping_interval,
                    ping_timeout=self._ping_timeout,
                    open_timeout=OPEN_TIMEOUT_SECONDS,
                    max_size=MAX_MESSAGE_BYTES,
                    logger=_websockets_logger,
                    **self._connect_options,
                ) as ws:
                    self.status.connections += 1
                    self.status.connected_at = self._now()
                    await ws.send(subscribe_request(self.tokens))
                    await ws.send(mode_request("full", self.tokens))
                    self.status.state = "streaming"
                    logger.info(
                        "kite_stream.connected",
                        instruments=len(self.tokens),
                        connection=self.status.connections,
                    )
                    delivered = await self._read(ws)
            except asyncio.CancelledError:
                raise
            except InvalidStatus as exc:
                code = exc.response.status_code
                self.status.last_error = f"handshake refused: HTTP {code}"
                if code in (401, 403):
                    self.status.state = "refused"
                    logger.warning("kite_stream.refused", status=code)
                    return
                logger.warning("kite_stream.handshake_failed", status=code)
            except (ConnectionClosed, OSError, TimeoutError) as exc:
                self.status.last_error = self._mask(f"{type(exc).__name__}: {exc}")
                logger.warning("kite_stream.disconnected", error=self.status.last_error)
            if delivered:
                delay = self._first_retry
            self.status.state = "reconnecting"
            await asyncio.sleep(delay)
            delay = min(delay * 2, self._max_retry)

    async def _read(self, ws: ClientConnection) -> bool:
        """Reads until the connection closes (raising ConnectionClosed); returns whether any tick
        came, for the retry wait."""
        delivered = False
        try:
            async for message in ws:
                received_at = self._now()
                if isinstance(message, str):
                    self._text(message)
                    continue
                if self._on_frame is not None:
                    try:
                        self._on_frame(message, received_at)
                    except Exception as exc:  # a recorder's failure must not end the stream
                        logger.exception("kite_stream.frame_handler_failed", error=str(exc))
                try:
                    frame = decode_frame(message)
                except MalformedFrameError as exc:
                    self.status.malformed_frames += 1
                    logger.warning("kite_stream.malformed_frame", error=str(exc))
                    continue
                self.status.skipped_packets += frame.skipped
                if not frame.ticks:
                    continue
                delivered = True
                self.status.ticks += len(frame.ticks)
                self.status.last_tick_at = received_at
                try:
                    self._on_ticks(frame.ticks, received_at)
                except Exception as exc:  # a consumer bug must not end the stream
                    logger.exception("kite_stream.handler_failed", error=str(exc))
        except ConnectionClosed:
            if not delivered:
                raise
            # The data arrived; a later drop is an ordinary reconnect with a short wait.
            self.status.last_error = "connection closed"
            logger.warning("kite_stream.disconnected", error="connection closed")
        return delivered

    def _text(self, message: str) -> None:
        parsed = decode_text(message)
        if parsed is None or parsed.kind == "order":
            return  # postbacks are not market data and are not read
        if parsed.kind == "error":
            self.status.last_error = self._mask(f"Kite: {parsed.text}")
            logger.warning("kite_stream.server_error", error=self.status.last_error)
        else:
            logger.info("kite_stream.server_message", message=self._mask(parsed.text or ""))


__all__ = [
    "DEFAULT_URL",
    "KiteStream",
    "StreamState",
    "StreamStatus",
    "FrameHandler",
    "TickHandler",
]
