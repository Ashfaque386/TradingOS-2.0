"""The Screener's e2e fixture (scripts/seed_e2e_screener.py): its candles give the boards the
browser spec expects, it refuses to run unasked, and `--remove` never deletes a file that holds a
real stock."""

import json
from datetime import date

import pytest

from scripts import seed_e2e_screener as seed
from src.engine.screener.analyze import analyze
from src.engine.screener.bar_builder import bars_from_candles
from src.orchestration.screener_minute import ScreenerStore

DAY = date(2026, 12, 4)


def test_fixture_day_is_the_last_weekday_before_today():
    assert seed.fixture_day(date(2026, 12, 7)) == date(2026, 12, 4)  # Monday -> Friday
    assert seed.fixture_day(date(2026, 12, 6)) == date(2026, 12, 4)  # Sunday -> Friday
    assert seed.fixture_day(date(2026, 12, 9)) == date(2026, 12, 8)


def test_every_fixture_symbol_is_marked_as_a_fixture():
    assert all(s.symbol.startswith("E2E") for s in seed.STOCKS)
    assert "not market data" in seed.SOURCE


def test_the_fixture_gives_two_bullish_two_bearish_and_three_off_board():
    results = {}
    for stock in seed.STOCKS:
        bars = bars_from_candles(seed.fixture_candles(stock, DAY), DAY)
        assert len(bars) == seed.SESSION_MINUTES
        results[stock.symbol] = analyze(bars, seed.fixture_baselines(stock)).result
    assert {s for s, r in results.items() if r.state == "scored" and r.direction > 0} == {
        "E2EUPA",
        "E2EUPB",
    }
    assert {s for s, r in results.items() if r.state == "scored" and r.direction < 0} == {
        "E2EDNA",
        "E2EDNB",
    }
    assert results["E2ECHOP"].state == "no_direction"
    # A direction, but the chop gate (efficiency ratio below 0.30) holds it off both boards.
    assert results["E2EWAVE"].state == "choppy"
    assert results["E2EWAVE"].direction == 1
    assert (results["E2EWAVE"].efficiency_ratio or 1) < 0.30
    assert results["E2ENOHIST"].state == "insufficient_data"
    # A fixture has no 20 past sessions: those components are named missing, never made up.
    assert set(results["E2EUPA"].missing) == {"OI", "volume"}


def test_it_refuses_without_the_explicit_switch(monkeypatch):
    monkeypatch.delenv(seed.ALLOW_ENV, raising=False)
    with pytest.raises(SystemExit, match="refusing"):
        seed.require_explicit_permission()


def test_remove_deletes_fixture_files_and_keeps_any_with_a_real_stock(tmp_path):
    store = ScreenerStore(tmp_path)
    fixture_snapshot = {"bullish": [{"symbol": "E2EUPA"}], "bearish": [], "off_board": {}}
    store.append_snapshot(DAY, fixture_snapshot)
    session = tmp_path / "sessions" / f"{DAY.isoformat()}.json"
    session.parent.mkdir(parents=True)
    session.write_text(json.dumps({"bars": {"E2EUPA": [], "RELIANCE": []}}), encoding="utf-8")

    removed = seed.remove_files(store, DAY)

    assert len(removed) == 1 and removed[0].endswith("04.ndjson")
    assert session.is_file()  # it holds RELIANCE: not ours to delete


def test_remove_keeps_a_snapshot_file_with_any_real_line(tmp_path):
    store = ScreenerStore(tmp_path)
    store.append_snapshot(DAY, {"bullish": [{"symbol": "E2EUPA"}]})
    store.append_snapshot(DAY, {"bullish": [{"symbol": "INFY"}]})
    assert seed.remove_files(store, DAY) == []
