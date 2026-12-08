"""Real Kite stream recordings, replayed (phase g6). Each `tests/fixtures/kite_stream/*.jsonl` is
a session recorded with `scripts/record_kite_stream.py` during market hours; beside it are the
official candles (`<name>.official.json`) and the report the script wrote after the close
(`<name>.report.json`, from `report --official --out`).

Every real frame must decode, every stock tick must carry a positive price, and the report
recomputed today must equal the one written then: a decoder or bar-builder change that would read
the same bytes differently fails here. Until an operator records a session (docs/runbooks), there
is nothing to replay and the test says so instead of passing on test data."""

import json
from pathlib import Path

import pytest

from src.brokers.kite_ticker import decode_frame
from src.data.kite_stream_recording import (
    compare,
    load_official,
    official_path,
    read_recording,
    replay_bars,
    tick_report,
)

RECORDINGS = sorted((Path(__file__).parent / "fixtures" / "kite_stream").glob("*.jsonl"))


@pytest.mark.parametrize("path", RECORDINGS or [None], ids=lambda p: p.stem if p else "none")
def test_a_recorded_session_decodes_and_reports_as_it_did_when_recorded(path):
    if path is None:
        pytest.skip("no live Kite recording yet (open question O5): see the g6 runbook steps")
    recording = read_recording(path)
    stocks = set(recording.stocks.values())
    for frame in recording.frames:
        for tick in decode_frame(frame.data).ticks:
            if tick.token in stocks:
                assert tick.last_price > 0
    report = {"stream": tick_report(recording)}
    assert report["stream"]["malformed_frames"] == 0
    kept = official_path(path)
    if kept.is_file():
        report["bars"] = compare(replay_bars(recording), load_official(kept))
    expected = path.with_name(path.stem + ".report.json")
    if expected.is_file():
        assert report == json.loads(expected.read_text(encoding="utf-8"))
