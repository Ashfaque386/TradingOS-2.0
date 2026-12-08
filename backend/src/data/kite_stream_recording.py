"""A Kite market-data stream recorded as it arrived, and what the recording shows (Screener gaps
plan, phase g6).

Three questions about Zerodha's stream have no published answer and decide how far the streaming
feed can be trusted; one recorded session settles them:

- How often a stock's tick comes (every trade, or a snapshot every so often): the gaps between
  ticks, per instrument.
- Whether a future's full-mode tick carries its open interest (open question O5): the Screener
  adds near and next month OI for its OI gate, and reads it from the stream when streaming.
- How close the bars built from the ticks come to the official minute candles: the same
  comparison the Screener records at every close (`bar_check`), here for one chosen list.

The recording is a JSON-lines file: a header (when it started, the stocks and their futures with
their instrument tokens), then one line per binary message, its arrival time and its bytes in
base64, heartbeats included, exactly as the socket gave them. It never holds the API key or the
access token. Replaying it builds bars the way `MinuteScreener.on_ticks` does (a test holds the
two to the same bars), so a recording made today can be re-read by tomorrow's decoder.

Run from `scripts/record_kite_stream.py`. Market data only: nothing here can place an order.
"""

import asyncio
import base64
import json
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import IO, Any, Protocol

from src.brokers.base import Candle, CandleInterval, FuturesContract
from src.brokers.kite_stream import KiteStream
from src.brokers.kite_ticker import KiteTick, MalformedFrameError, decode_frame
from src.engine.screener.bar_builder import (
    IST,
    BarAgreement,
    MinuteBarBuilder,
    QuoteSample,
    agreement,
    bars_from_candles,
)
from src.engine.screener.bars import Bar
from src.engine.screener.params import STALE_AFTER_MINUTES

FORMAT = "kite-stream-recording/1"


class RecorderReader(Protocol):
    """The broker reads a recording needs: the futures to add, their tokens, and afterwards the
    official candles. No order method."""

    async def get_futures_contracts(self, underlying: str) -> list[FuturesContract]: ...

    async def stream_tokens(self, symbols: Sequence[str]) -> dict[str, int]: ...

    async def get_historical_candles(
        self, symbol: str, interval: CandleInterval, start: date, end: date
    ) -> list[Candle]: ...


@dataclass(frozen=True, slots=True)
class RecordedFrame:
    at: datetime
    data: bytes


@dataclass(frozen=True, slots=True)
class StreamRecording:
    started_at: datetime
    stocks: dict[str, int]  # stock -> instrument token
    futures: dict[str, dict[str, int]]  # stock -> {future (near, next): instrument token}
    frames: list[RecordedFrame] = field(default_factory=list)

    @property
    def day(self) -> date:
        return self.started_at.astimezone(IST).date()


class RecordingWriter:
    """A `KiteStream` frame handler that appends each message to the file as it arrives (a
    crash keeps everything up to the last line)."""

    def __init__(
        self,
        path: Path,
        *,
        started_at: datetime,
        stocks: dict[str, int],
        futures: dict[str, dict[str, int]],
    ):
        self.path = path
        self.frames = 0
        self._file: IO[str] = path.open("w", encoding="utf-8")
        header = {
            "format": FORMAT,
            "broker": "zerodha",
            "mode": "full",
            "started_at_utc": started_at.astimezone(UTC).isoformat(),
            "stocks": stocks,
            "futures": futures,
        }
        self._file.write(json.dumps(header, sort_keys=True) + "\n")
        self._file.flush()

    def __call__(self, data: bytes, at: datetime) -> None:
        line = {"at": at.astimezone(UTC).isoformat(), "frame": base64.b64encode(data).decode()}
        self._file.write(json.dumps(line) + "\n")
        self._file.flush()
        self.frames += 1

    def close(self) -> None:
        self._file.close()


def read_recording(path: Path) -> StreamRecording:
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        raise ValueError(f"{path.name} is empty")
    header = json.loads(lines[0])
    if header.get("format") != FORMAT:
        raise ValueError(f"{path.name} is not a {FORMAT} file")
    frames = []
    for number, line in enumerate(lines[1:], start=2):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
            at = datetime.fromisoformat(item["at"])
            data = base64.b64decode(item["frame"], validate=True)
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"{path.name} line {number}: {exc}") from exc
        frames.append(RecordedFrame(at, data))
    return StreamRecording(
        datetime.fromisoformat(header["started_at_utc"]),
        {str(k): int(v) for k, v in header["stocks"].items()},
        {
            str(stock): {str(f): int(t) for f, t in futures.items()}
            for stock, futures in header["futures"].items()
        },
        frames,
    )


def _decoded(recording: StreamRecording) -> tuple[list[tuple[datetime, Sequence[KiteTick]]], int]:
    """Each frame's ticks with its arrival time, and how many frames could not be decoded."""
    out: list[tuple[datetime, Sequence[KiteTick]]] = []
    malformed = 0
    for frame in recording.frames:
        try:
            out.append((frame.at, decode_frame(frame.data).ticks))
        except MalformedFrameError:
            malformed += 1
    return out, malformed


def replay_bars(recording: StreamRecording) -> dict[str, list[Bar]]:
    """Each stock's bars from the recorded ticks, built as `MinuteScreener.on_ticks` builds them:
    a stock's tick is one sample timed when it arrived, a tick the exchange stamped more than
    `STALE_AFTER_MINUTES` earlier is not, and the OI is near plus next month from the futures'
    latest ticks (None until every one has a positive OI). The minute being built when the
    recording ends is closed."""
    stock_of = {token: stock for stock, token in recording.stocks.items()}
    future_of = {
        token: (stock, future)
        for stock, futures in recording.futures.items()
        for future, token in futures.items()
    }
    builders = {stock: MinuteBarBuilder() for stock in recording.stocks}
    latest_oi: dict[str, float] = {}

    def oi_now(stock: str) -> float | None:
        futures = recording.futures.get(stock) or {}
        values = [latest_oi.get(f) for f in futures]
        if not values or any(not v or v <= 0 for v in values):
            return None
        return float(sum(v for v in values if v))

    ticks_by_frame, _ = _decoded(recording)
    for received_at, ticks in ticks_by_frame:
        stale_before = received_at - timedelta(minutes=STALE_AFTER_MINUTES)
        stock_ticks = []
        for tick in ticks:
            if tick.token in future_of:
                if tick.oi:
                    latest_oi[future_of[tick.token][1]] = float(tick.oi)
            elif tick.token in stock_of:
                stock_ticks.append(tick)
        for tick in stock_ticks:
            if tick.exchange_time is not None and tick.exchange_time < stale_before:
                continue
            stock = stock_of[tick.token]
            volume = float(tick.volume) if tick.volume is not None else None
            builders[stock].add(QuoteSample(received_at, tick.last_price, volume, oi_now(stock)))
    if ticks_by_frame:
        end = ticks_by_frame[-1][0] + timedelta(minutes=1)
        for builder in builders.values():
            builder.close_through(end)
    return {stock: list(builder.bars) for stock, builder in builders.items()}


def _gaps(times: list[datetime]) -> dict[str, float | None]:
    gaps = [(b - a).total_seconds() for a, b in zip(times, times[1:], strict=False)]
    return {
        "median_gap_seconds": round(statistics.median(gaps), 3) if gaps else None,
        "max_gap_seconds": round(max(gaps), 3) if gaps else None,
    }


def tick_report(recording: StreamRecording) -> dict[str, Any]:
    """What the recording shows about the stream itself: how often each instrument ticked, how
    many ticks carried the exchange's timestamp, and per future how many carried its OI (O5)."""
    ticks_by_frame, malformed = _decoded(recording)
    heartbeats = sum(1 for frame in recording.frames if len(frame.data) < 2)
    times: dict[int, list[datetime]] = {}
    stamped: dict[int, int] = {}
    with_oi: dict[int, int] = {}
    for received_at, ticks in ticks_by_frame:
        for tick in ticks:
            times.setdefault(tick.token, []).append(received_at)
            stamped[tick.token] = stamped.get(tick.token, 0) + int(tick.exchange_time is not None)
            with_oi[tick.token] = with_oi.get(tick.token, 0) + int(bool(tick.oi))

    def instrument(token: int) -> dict[str, Any]:
        seen = times.get(token, [])
        return {
            "token": token,
            "ticks": len(seen),
            "exchange_time_share": round(stamped.get(token, 0) / len(seen), 4) if seen else None,
            **_gaps(seen),
        }

    futures: dict[str, Any] = {}
    for stock, contracts in recording.futures.items():
        for future, token in contracts.items():
            entry = instrument(token)
            entry["stock"] = stock
            entry["ticks_with_oi"] = with_oi.get(token, 0)
            futures[future] = entry
    ticked = [f for f in futures.values() if f["ticks"]]
    first = recording.frames[0].at if recording.frames else None
    last = recording.frames[-1].at if recording.frames else None
    return {
        "day": recording.day.isoformat(),
        "frames": len(recording.frames),
        "heartbeats": heartbeats,
        "malformed_frames": malformed,
        "seconds": round((last - first).total_seconds(), 1) if first and last else 0.0,
        "stocks": {stock: instrument(token) for stock, token in recording.stocks.items()},
        "futures": futures,
        # O5: True when every future that ticked carried a positive OI at least once; False when
        # one ticked and never did; None when no future ticked at all.
        "futures_oi_in_full_mode": (
            all(f["ticks_with_oi"] > 0 for f in ticked) if ticked else None
        ),
    }


async def official_bars(
    reader: RecorderReader, stocks: Sequence[str], day: date
) -> dict[str, list[Bar]]:
    out: dict[str, list[Bar]] = {}
    for stock in stocks:
        candles = await reader.get_historical_candles(stock, "minute", day, day)
        out[stock] = bars_from_candles(candles, day)
    return out


def compare(built: dict[str, list[Bar]], official: dict[str, list[Bar]]) -> dict[str, Any]:
    """Per stock and over all of them, the `bar_check` measures: the share of minutes whose high
    and low the stream caught exactly, and how much of the range it missed."""
    total = BarAgreement()
    per_stock: dict[str, Any] = {}
    for stock, bars in built.items():
        check = agreement(bars, official.get(stock, []))
        per_stock[stock] = check.summary()
        total = total + check
    return {"all": total.summary(), "stocks": per_stock}


async def resolve_instruments(
    reader: RecorderReader, stocks: Sequence[str], day: date
) -> tuple[dict[str, int], dict[str, dict[str, int]]]:
    """The stocks' and their near and next month futures' stream tokens, the futures chosen as
    the Screener chooses them. A stock without a token is left out (and said so by the caller)."""
    futures_of: dict[str, list[str]] = {}
    for stock in stocks:
        contracts = await reader.get_futures_contracts(stock)
        months = sorted((c for c in contracts if c.expiry >= day), key=lambda c: c.expiry)
        futures_of[stock] = [c.symbol for c in months[:2]]
    names = list(stocks) + [f for futures in futures_of.values() for f in futures]
    tokens = await reader.stream_tokens(names)
    stock_tokens = {s: tokens[s] for s in stocks if s in tokens}
    future_tokens = {
        stock: {f: tokens[f] for f in futures if f in tokens}
        for stock, futures in futures_of.items()
        if stock in stock_tokens
    }
    return stock_tokens, future_tokens


async def record(
    reader: RecorderReader,
    *,
    api_key: str,
    access_token: str,
    stocks: Sequence[str],
    path: Path,
    seconds: float,
    now: datetime | None = None,
    stream_factory: Callable[..., KiteStream] = KiteStream,
) -> dict[str, Any]:
    """Streams the stocks and their futures for `seconds` into `path`; returns what happened (the
    stream's own counts and last error, credentials masked)."""
    started = now or datetime.now(UTC)
    stock_tokens, future_tokens = await resolve_instruments(
        reader, stocks, started.astimezone(IST).date()
    )
    if not stock_tokens:
        raise ValueError("none of the stocks has a stream token")
    writer = RecordingWriter(path, started_at=started, stocks=stock_tokens, futures=future_tokens)
    tokens = list(stock_tokens.values()) + [
        t for futures in future_tokens.values() for t in futures.values()
    ]
    stream = stream_factory(
        api_key=api_key,
        access_token=access_token,
        tokens=tokens,
        on_ticks=lambda _ticks, _at: None,
        on_frame=writer,
    )
    try:
        stream.start()
        await asyncio.sleep(seconds)
    finally:
        await stream.stop()
        writer.close()
    status = stream.status
    return {
        "file": path.name,
        "frames": writer.frames,
        "instruments": len(tokens),
        "missing": sorted(set(stocks) - set(stock_tokens)),
        "connections": status.connections,
        "ticks": status.ticks,
        "state": status.state,
        "last_error": status.last_error,
    }


def official_path(recording_path: Path) -> Path:
    """Where the official candles of a recording's stocks are kept beside it."""
    return recording_path.with_name(recording_path.stem + ".official.json")


def save_official(path: Path, official: dict[str, list[Bar]]) -> None:
    rows = {
        stock: [[b.ts.isoformat(), b.open, b.high, b.low, b.close, b.volume, b.oi] for b in bars]
        for stock, bars in official.items()
    }
    path.write_text(json.dumps(rows, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def load_official(path: Path) -> dict[str, list[Bar]]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    return {
        str(stock): [
            Bar(datetime.fromisoformat(ts), o, h, low, c, v, oi) for ts, o, h, low, c, v, oi in bars
        ]
        for stock, bars in rows.items()
    }
