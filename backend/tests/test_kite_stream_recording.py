"""The stream recorder and its report (phase g6, `src.data.kite_stream_recording`): a recording
holds each message as it arrived and never a credential, replays into the bars the Screener builds
from the same ticks, and reports tick gaps, the futures' OI (O5) and the agreement with official
candles. Offline: frames are built with the codec's own encoder from test prices, and the live
recorder runs against a local WebSocket server (tests/test_kite_stream.py's FakeKite)."""

import base64
import json
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from websockets.asyncio.server import serve

from scripts import record_kite_stream
from src.brokers.base import Candle, FuturesContract
from src.brokers.kite_stream import KiteStream
from src.brokers.kite_ticker import decode_frame, encode_frame, encode_full_packet
from src.data.kite_stream_recording import (
    RecordedFrame,
    RecordingWriter,
    StreamRecording,
    compare,
    load_official,
    official_bars,
    official_path,
    read_recording,
    record,
    replay_bars,
    resolve_instruments,
    save_official,
    tick_report,
)
from src.engine.screener.bars import Bar
from tests.screener_fixtures import DAY, minute
from tests.test_kite_stream import ACCESS_TOKEN, API_KEY, FakeKite
from tests.test_screener_feed import StreamingReader, _screener
from tests.test_screener_minute import _futures, _sessions

STOCK, NEAR, NEXT = 101, 201, 202
STOCKS = {"UPCO": STOCK}
FUTURES = {"UPCO": {"NFO:UPCO26DECFUT": NEAR, "NFO:UPCO27JANFUT": NEXT}}


def _packet(token: int, price: float, volume: int = 0, oi: int = 0, **kw: Any) -> bytes:
    return encode_full_packet(token=token, last_price=price, volume=volume, oi=oi, **kw)


def _recording(frames: list[tuple[datetime, list[bytes]]]) -> StreamRecording:
    return StreamRecording(
        minute(0),
        dict(STOCKS),
        {k: dict(v) for k, v in FUTURES.items()},
        [RecordedFrame(at, encode_frame(packets)) for at, packets in frames],
    )


def _minutes_of_ticks(prices: list[list[float]]) -> list[tuple[datetime, list[bytes]]]:
    """One stock tick per price, the prices of minute i spread over its first 50 seconds."""
    frames = []
    volume = 0
    for i, minute_prices in enumerate(prices):
        for k, price in enumerate(minute_prices):
            volume += 10
            at = minute(i) + timedelta(seconds=1 + 10 * k)
            frames.append((at, [_packet(STOCK, price, volume, exchange_time=at)]))
    return frames


# -- the file --


def test_the_writer_and_reader_round_trip_every_message_and_hold_no_credential(tmp_path):
    path = tmp_path / "rec.jsonl"
    writer = RecordingWriter(path, started_at=minute(0), stocks=STOCKS, futures=FUTURES)
    frame = encode_frame([_packet(STOCK, 100.25, 5)])
    writer(frame, minute(0) + timedelta(seconds=1))
    writer(b"\x00", minute(0) + timedelta(seconds=2))  # a heartbeat, kept as it came
    writer.close()
    recording = read_recording(path)
    assert writer.frames == 2
    assert recording.stocks == STOCKS and recording.futures == FUTURES
    assert recording.started_at == minute(0) and recording.day == DAY
    assert [(f.at, f.data) for f in recording.frames] == [
        (minute(0) + timedelta(seconds=1), frame),
        (minute(0) + timedelta(seconds=2), b"\x00"),
    ]
    header = json.loads(path.read_text().splitlines()[0])
    assert set(header) == {"format", "broker", "mode", "started_at_utc", "stocks", "futures"}


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("", "is empty"),
        ('{"format": "something-else"}\n', "is not a kite-stream-recording/1 file"),
        (
            '{"format": "kite-stream-recording/1", "started_at_utc": "2026-12-09T03:45:00+00:00",'
            ' "stocks": {}, "futures": {}}\n{"at": "2026-12-09T03:45:01+00:00", "frame": "**"}\n',
            "line 2",
        ),
    ],
)
def test_a_file_that_is_not_a_recording_is_refused(tmp_path, content, message):
    path = tmp_path / "bad.jsonl"
    path.write_text(content)
    with pytest.raises(ValueError, match=message):
        read_recording(path)


def test_blank_lines_are_skipped(tmp_path):
    path = tmp_path / "rec.jsonl"
    RecordingWriter(path, started_at=minute(0), stocks=STOCKS, futures=FUTURES).close()
    line = {"at": minute(0).isoformat(), "frame": base64.b64encode(b"\x00").decode()}
    path.write_text(path.read_text() + "\n" + json.dumps(line) + "\n")
    assert len(read_recording(path).frames) == 1


# -- replay --


def test_replay_builds_minute_bars_from_the_stock_ticks():
    recording = _recording(_minutes_of_ticks([[100, 101, 99, 100.5], [100.5, 102, 100.2, 101]]))
    bars = replay_bars(recording)["UPCO"]
    # The first minute seen is never a bar (it may have started before the stream).
    assert [(b.ts, b.open, b.high, b.low, b.close, b.volume) for b in bars] == [
        (minute(1), 100.5, 102.0, 100.2, 101.0, 40.0)
    ]
    assert bars[0].oi is None  # no future has ticked


def test_replay_adds_near_and_next_month_oi_once_both_have_ticked():
    frames = _minutes_of_ticks([[100.0], [100.0], [100.0]])
    frames.insert(1, (minute(0) + timedelta(seconds=30), [_packet(NEAR, 101.0, oi=600)]))
    frames.insert(3, (minute(1) + timedelta(seconds=30), [_packet(NEXT, 101.5, oi=400)]))
    bars = replay_bars(_recording(sorted(frames, key=lambda f: f[0])))["UPCO"]
    assert [(b.ts, b.oi) for b in bars] == [(minute(1), None), (minute(2), 1000.0)]


def test_replay_drops_stale_ticks_unknown_tokens_and_undecodable_frames():
    stale = minute(1) - timedelta(minutes=5)
    frames = _minutes_of_ticks([[100.0], [100.0], [100.0]])
    frames.append((minute(1) + timedelta(seconds=40), [_packet(STOCK, 150.0, exchange_time=stale)]))
    frames.append((minute(1) + timedelta(seconds=41), [_packet(999, 1.0)]))
    recording = _recording(sorted(frames, key=lambda f: f[0]))
    recording.frames.append(RecordedFrame(minute(2) + timedelta(seconds=55), b"\x00\x05\x00"))
    assert [b.high for b in replay_bars(recording)["UPCO"]] == [100.0, 100.0]


def test_an_empty_recording_has_no_bars():
    assert replay_bars(_recording([])) == {"UPCO": []}


async def test_replay_builds_the_same_bars_as_the_screener_from_the_same_frames(tmp_path):
    """The drift guard: the recorder re-implements `MinuteScreener.on_ticks` without the
    Screener, so both are fed the same frames and must agree, OI included."""
    screener, _ = _screener(tmp_path)
    tokens = StreamingReader(_sessions()).token_map()
    screener._stream_index = {tokens["UPCO"]: ("UPCO", None)}
    near, nxt = _futures("UPCO")
    screener._stream_index |= {tokens[near]: ("UPCO", near), tokens[nxt]: ("UPCO", nxt)}
    frames: list[RecordedFrame] = []
    volume = 0
    for i, bar in enumerate(_sessions()["UPCO"][:12]):
        for second, price in ((2, bar.open), (17, bar.high), (31, bar.low), (48, bar.close)):
            volume += 7
            at = minute(i) + timedelta(seconds=second)
            packets = [_packet(tokens["UPCO"], price, volume, exchange_time=at)]
            if second == 17:
                packets.append(_packet(tokens[near], price, oi=500_000 + i))
            if second == 31 and i >= 3:
                packets.append(_packet(tokens[nxt], price, oi=200_000))
            frames.append(RecordedFrame(at, encode_frame(packets)))
    for frame in frames:
        screener.on_ticks(decode_frame(frame.data).ticks, frame.at)
    screener.symbols["UPCO"].builder.close_through(frames[-1].at + timedelta(minutes=1))
    recording = StreamRecording(
        minute(0),
        {"UPCO": tokens["UPCO"]},
        {"UPCO": {near: tokens[near], nxt: tokens[nxt]}},
        frames,
    )
    replayed = replay_bars(recording)["UPCO"]
    assert replayed == screener.symbols["UPCO"].builder.bars
    assert len(replayed) == 11 and replayed[-1].oi is not None


# -- the report --


def test_the_report_gives_tick_gaps_exchange_stamps_and_heartbeats():
    frames = _minutes_of_ticks([[100.0, 100.5, 101.0]])
    frames.append((minute(0) + timedelta(seconds=40), [_packet(STOCK, 101.2)]))  # unstamped
    recording = _recording(frames)
    recording.frames.append(RecordedFrame(minute(0) + timedelta(seconds=45), b"\x00"))
    recording.frames.append(RecordedFrame(minute(0) + timedelta(seconds=46), b"\x00\x01"))
    report = tick_report(recording)
    assert (report["frames"], report["heartbeats"], report["malformed_frames"]) == (6, 1, 1)
    assert report["seconds"] == 45.0 and report["day"] == DAY.isoformat()
    assert report["stocks"]["UPCO"] == {
        "token": STOCK,
        "ticks": 4,
        "exchange_time_share": 0.75,
        "median_gap_seconds": 10.0,
        "max_gap_seconds": 19.0,
    }
    # No future ticked: O5 stays open.
    assert report["futures_oi_in_full_mode"] is None
    assert report["futures"]["NFO:UPCO26DECFUT"]["ticks"] == 0


@pytest.mark.parametrize(("next_oi", "answer"), [(400, True), (0, False)])
def test_the_report_says_whether_futures_ticks_carry_oi(next_oi, answer):
    at = minute(0)
    recording = _recording(
        [
            (at, [_packet(NEAR, 101.0, oi=600), _packet(NEXT, 101.5, oi=next_oi)]),
            (at + timedelta(seconds=3), [_packet(NEAR, 101.1, oi=610)]),
        ]
    )
    report = tick_report(recording)
    assert report["futures_oi_in_full_mode"] is answer
    near = report["futures"]["NFO:UPCO26DECFUT"]
    assert (near["stock"], near["ticks"], near["ticks_with_oi"]) == ("UPCO", 2, 2)
    assert near["median_gap_seconds"] == 3.0


def test_an_empty_recording_reports_nothing_seen():
    report = tick_report(_recording([]))
    assert (report["frames"], report["seconds"]) == (0, 0.0)
    assert report["stocks"]["UPCO"]["median_gap_seconds"] is None


def test_compare_gives_the_bar_check_per_stock_and_over_all():
    built = {"UPCO": [Bar(minute(1), 100, 101, 99.5, 100.5, 10)], "DOWNCO": []}
    official = {"UPCO": [Bar(minute(1), 100, 102, 99.5, 100.5, 12)]}
    result = compare(built, official)
    assert result["all"]["minutes"] == 1
    assert result["stocks"]["UPCO"]["high_exact_share"] == 0.0
    assert result["stocks"]["UPCO"]["low_exact_share"] == 1.0
    assert result["stocks"]["DOWNCO"]["minutes"] == 0


# -- the broker side --


class RecorderReader:
    def __init__(self) -> None:
        self.candle_calls: list[tuple[str, str, date, date]] = []

    async def get_futures_contracts(self, underlying: str) -> list[FuturesContract]:
        if underlying != "UPCO":
            return []
        return [
            FuturesContract("NFO:UPCO26NOVFUT", "UPCO", date(2026, 11, 26), 500, 0.05),  # expired
            FuturesContract("NFO:UPCO27JANFUT", "UPCO", date(2027, 1, 28), 500, 0.05),
            FuturesContract("NFO:UPCO27FEBFUT", "UPCO", date(2027, 2, 25), 500, 0.05),
            FuturesContract("NFO:UPCO26DECFUT", "UPCO", date(2026, 12, 31), 500, 0.05),
        ]

    async def stream_tokens(self, symbols):
        known = {"UPCO": STOCK, "NFO:UPCO26DECFUT": NEAR, "NFO:UPCO27JANFUT": NEXT}
        return {s: known[s] for s in symbols if s in known}

    async def get_historical_candles(self, symbol, interval, start, end):
        self.candle_calls.append((symbol, interval, start, end))
        ts = minute(1)
        return [Candle(ts, 100.0, 102.0, 99.5, 100.5, 12, None)]


async def test_instruments_are_the_stock_and_its_near_and_next_month_futures():
    stocks, futures = await resolve_instruments(RecorderReader(), ["UPCO", "GONE"], DAY)
    assert stocks == STOCKS
    assert futures == FUTURES


async def test_official_candles_are_read_for_the_recorded_day_and_kept_beside_it(tmp_path):
    reader = RecorderReader()
    official = await official_bars(reader, ["UPCO"], DAY)
    assert reader.candle_calls == [("UPCO", "minute", DAY, DAY)]
    path = official_path(tmp_path / "rec.jsonl")
    assert path.name == "rec.official.json"
    save_official(path, official)
    assert load_official(path) == official


async def test_record_streams_the_instruments_into_the_file_without_the_credentials(tmp_path):
    at = datetime(2026, 12, 9, 4, 1, 7, tzinfo=UTC)
    frame = encode_frame([_packet(STOCK, 1200.5, 10, exchange_time=at)])
    fake = FakeKite([[frame, b"\x00", frame]])
    server = await serve(fake.handler, "127.0.0.1", 0, process_request=fake.process_request)
    port = server.sockets[0].getsockname()[1]
    factory = partial(KiteStream, url=f"ws://127.0.0.1:{port}", connect_options={"proxy": None})
    path = tmp_path / "rec.jsonl"
    async with server:
        result = await record(
            RecorderReader(),
            api_key=API_KEY,
            access_token=ACCESS_TOKEN,
            stocks=["UPCO", "GONE"],
            path=path,
            seconds=0.5,
            now=at,
            stream_factory=factory,
        )
    assert fake.requests[0][0] == {"a": "subscribe", "v": [STOCK, NEAR, NEXT]}
    assert result["frames"] == 3 and result["ticks"] == 2 and result["instruments"] == 3
    assert result["missing"] == ["GONE"] and result["state"] == "stopped"
    text = path.read_text()
    assert ACCESS_TOKEN not in text and API_KEY not in text
    recording = read_recording(path)
    assert [f.data for f in recording.frames] == [frame, b"\x00", frame]


async def test_record_refuses_a_list_with_no_stream_token(tmp_path):
    with pytest.raises(ValueError, match="none of the stocks has a stream token"):
        await record(
            RecorderReader(),
            api_key=API_KEY,
            access_token=ACCESS_TOKEN,
            stocks=["GONE"],
            path=tmp_path / "rec.jsonl",
            seconds=0.1,
        )


# -- the script --


def _write(path: Path, frames: list[tuple[datetime, list[bytes]]]) -> None:
    writer = RecordingWriter(path, started_at=minute(0), stocks=STOCKS, futures=FUTURES)
    for at, packets in frames:
        writer(encode_frame(packets), at)
    writer.close()


def test_the_script_reports_on_a_recording_with_no_broker(tmp_path, capsys):
    path = tmp_path / "rec.jsonl"
    _write(path, _minutes_of_ticks([[100.0, 101.0], [100.5, 102.0, 100.0]]))
    record_kite_stream.main(["report", str(path)])
    report = json.loads(capsys.readouterr().out)
    assert set(report) == {"stream"} and report["stream"]["stocks"]["UPCO"]["ticks"] == 5


def test_the_script_compares_with_official_candles_kept_beside_the_recording(tmp_path, capsys):
    path = tmp_path / "rec.jsonl"
    _write(path, _minutes_of_ticks([[100.0], [100.5, 102.0, 100.0], [101.0]]))
    save_official(official_path(path), {"UPCO": [Bar(minute(1), 100.5, 102.0, 100.0, 100.0, 30)]})
    out = tmp_path / "report.json"
    record_kite_stream.main(["report", str(path), "--official", "--out", str(out)])
    report = json.loads(out.read_text())
    assert report == json.loads(capsys.readouterr().out)
    assert report["bars"]["all"]["minutes"] == 1
    assert report["bars"]["all"]["high_exact_share"] == 1.0


def test_the_script_needs_zerodha_connected(tmp_path, monkeypatch):
    class NoCredentials:
        def get_credentials(self, broker: str) -> None:
            return None

    monkeypatch.setattr(record_kite_stream, "get_secrets_store", NoCredentials)
    with pytest.raises(SystemExit, match="Zerodha is not connected"):
        record_kite_stream.main(["record", str(tmp_path / "rec.jsonl"), "UPCO"])
