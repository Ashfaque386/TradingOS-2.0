"""The minute Screener's history backfill (src.orchestration.screener_minute, phase g3, gap D2) and
the Kite pieces it needs (a future's history, the universe cross-check, gap D3).

The backfill writes the sessions the volume and OI baselines need from the broker's official
candles, so the first prepared day scores on all five inputs. It is read-only at the broker, goes
through the shared rate limiter, never overwrites a session file, and leaves an input missing (never
invented) when the broker has nothing for it.
"""

import json
from datetime import date, datetime, time, timedelta
from typing import Any

import httpx
import pytest

import src.brokers.zerodha as zerodha_module
from scripts import seed_e2e_screener as seed
from src.brokers.base import (
    BrokerCredentials,
    Candle,
    FuturesContract,
    InstrumentNotFoundError,
    futures_symbol,
    parse_futures_symbol,
)
from src.brokers.rate_limit import set_rate_limiting
from src.brokers.zerodha import ZerodhaKiteAdapter
from src.data.nse_calendar import is_nse_trading_day
from src.engine.screener.analyze import analyze
from src.engine.screener.bar_builder import IST, bars_from_candles
from src.orchestration import screener_minute as sm
from src.orchestration.screener_minute import Member, MinuteScreener, ScreenerStore

DAY = date(2026, 12, 4)  # a Friday
SYMBOLS = ("AAA", "BBB")
NEAR, NEXT, FAR = DAY + timedelta(days=25), DAY + timedelta(days=53), DAY + timedelta(days=88)


def trading_days_before(day: date, n: int) -> list[date]:
    out: list[date] = []
    cursor = day - timedelta(days=1)
    while len(out) < n:
        if is_nse_trading_day(cursor):
            out.append(cursor)
        cursor -= timedelta(days=1)
    return sorted(out)


EXPECTED = trading_days_before(DAY, sm.BACKFILL_SESSIONS)


def minute_candles(day: date, base: float) -> list[Candle]:
    start = datetime.combine(day, time(9, 15), IST)
    return [
        Candle(start + timedelta(minutes=i), base, base + 1, base - 1, base, 1000 + i)
        for i in range(375)
    ]


class HistoryReader:
    """A broker's history as the backfill reads it: each stock's minute cash candles, daily cash
    candles, and three monthly futures with daily OI. `far_listed`: the first day the third month
    has a candle (the day after the last expiry)."""

    def __init__(
        self,
        *,
        far_listed: date | None,
        fail: frozenset[str] = frozenset(),
        nothing: bool = False,
    ):
        self.far_listed = far_listed
        self.fail = fail
        self.nothing = nothing
        self.calls: list[tuple[str, str, date, date]] = []

    async def get_futures_contracts(self, underlying: str) -> list[FuturesContract]:
        return [
            FuturesContract(futures_symbol(underlying, e), underlying, e, 100, 0.05)
            for e in (NEAR, NEXT, FAR)
        ]

    def _days(self, start: date, end: date) -> list[date]:
        return [
            start + timedelta(days=i)
            for i in range((end - start).days + 1)
            if is_nse_trading_day(start + timedelta(days=i))
        ]

    async def get_historical_candles(
        self, symbol: str, interval: str, start: date, end: date
    ) -> list[Candle]:
        self.calls.append((symbol, interval, start, end))
        future = parse_futures_symbol(symbol)
        underlying = future[0] if future else symbol
        if underlying in self.fail:
            raise RuntimeError("history unavailable")
        if self.nothing:
            return []
        if future is None and interval == "minute":
            return [c for d in self._days(start, end) for c in minute_candles(d, 100.0)]
        if future is None:  # daily cash candles: a steady range for the daily ATR
            return [
                Candle(datetime.combine(d, time(0, 0), IST), 99.0, 103.0, 97.0, 100.0, 375_000)
                for d in self._days(start, end)
            ]
        expiry_month = future[2]
        if expiry_month == FAR.month:
            listed = self.far_listed
            days = [d for d in self._days(start, end) if listed is not None and d >= listed]
            return [Candle(datetime.combine(d, time(0, 0), IST), 1, 1, 1, 1, 0, 10) for d in days]
        near = expiry_month == NEAR.month
        return [
            Candle(
                datetime.combine(d, time(0, 0), IST),
                1,
                1,
                1,
                1,
                0,
                # OI that moves by a varying share each day, so the median change is not zero.
                (1_000_000 if near else 400_000) + 7_000 * (d.toordinal() % 9),
            )
            for d in self._days(start, end)
        ]

    async def get_quotes(self, symbols: Any, *, batch_size: int = 250) -> dict[str, Any]:
        return {}


def screener(tmp_path) -> MinuteScreener:
    s = MinuteScreener(ScreenerStore(tmp_path))
    s.start_day(DAY, [Member(sym, "Autos", ()) for sym in SYMBOLS])
    return s


def session_file(tmp_path, day: date) -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(
        (tmp_path / "sessions" / f"{day.isoformat()}.json").read_text()
    )
    return payload


async def test_the_missing_sessions_are_written_marked_and_a_stored_one_is_never_overwritten(
    tmp_path,
):
    s = screener(tmp_path)
    kept = EXPECTED[5]
    s.store.save_session(kept, {"AAA": []}, {"AAA": 1.0}, {})
    before = (tmp_path / "sessions" / f"{kept.isoformat()}.json").read_bytes()

    written = await s.backfill_history(HistoryReader(far_listed=EXPECTED[0]), DAY)

    assert written == sm.BACKFILL_SESSIONS - 1
    assert (tmp_path / "sessions" / f"{kept.isoformat()}.json").read_bytes() == before
    for d in EXPECTED:
        if d == kept:
            continue
        stored = session_file(tmp_path, d)
        assert stored["backfilled"] is True and stored["recovered"] is False
        assert set(stored["bars"]) == set(SYMBOLS) and len(stored["bars"]["AAA"]) == 375
    # Run again: everything is there, so not one broker call.
    again = HistoryReader(far_listed=EXPECTED[0])
    assert await s.backfill_history(again, DAY) == 0
    assert again.calls == []


async def test_oi_is_kept_only_for_days_after_the_last_expiry_and_is_near_plus_next(tmp_path):
    s = screener(tmp_path)
    expiry_after = EXPECTED[12]  # the third month was first traded here
    await s.backfill_history(HistoryReader(far_listed=expiry_after), DAY)

    for d in EXPECTED:
        oi = session_file(tmp_path, d)["closing_oi"]
        if d < expiry_after:
            assert oi == {}  # the then near month has expired: nothing put in its place
        else:
            wiggle = 7_000 * (d.toordinal() % 9)
            assert oi["AAA"] == 1_000_000 + wiggle + 400_000 + wiggle


async def test_the_first_prepared_day_scores_on_all_five_inputs(tmp_path):
    s = screener(tmp_path)
    reader = HistoryReader(far_listed=EXPECTED[0])
    await s.prepare_history(reader, DAY, datetime.combine(DAY, time(9, 0), IST))

    baselines = s.symbols["AAA"].baselines
    assert len(baselines.volume_curve) == 375
    assert baselines.oi_median_abs_change is not None and baselines.daily_atr is not None
    stock = seed.FixtureStock("AAA", "Autos", "rise", 100.0)
    today = bars_from_candles(seed.fixture_candles(stock, DAY), DAY)
    result = analyze(today, baselines, oi_now=baselines.oi_prev_close * 1.01).result
    assert result.state == "scored" and result.missing == ()


async def test_without_history_the_inputs_stay_missing_and_the_backfill_stops(tmp_path):
    s = screener(tmp_path)
    reader = HistoryReader(far_listed=EXPECTED[0], fail=frozenset(SYMBOLS))
    assert await s.backfill_history(reader, DAY) == 0
    assert not (tmp_path / "sessions").exists()
    assert s.symbols["AAA"].baselines.volume_curve == ()
    # Every call failed for the first days asked: it stopped, rather than spend the budget.
    minute_calls = [c for c in reader.calls if c[1] == "minute"]
    stocks = [c for c in minute_calls if c[0] in SYMBOLS]  # the indices have their own backfill
    assert len(stocks) == len(SYMBOLS)

    empty = HistoryReader(far_listed=None, nothing=True)
    assert await s.backfill_history(empty, DAY) == 0
    stock = seed.FixtureStock("AAA", "Autos", "rise", 100.0)
    today = bars_from_candles(seed.fixture_candles(stock, DAY), DAY)
    missing = analyze(today, s.symbols["AAA"].baselines).result.missing
    assert {"OI", "volume"} <= set(missing)


def test_the_days_asked_for_skip_holidays_and_stored_sessions(tmp_path):
    s = screener(tmp_path)
    assert s.backfill_days(DAY) == EXPECTED
    s.store.save_session(EXPECTED[-1], {}, {}, {})
    assert s.backfill_days(DAY) == EXPECTED[:-1]
    assert all(is_nse_trading_day(d) for d in EXPECTED)


# ---- through the real Kite adapter: futures history and the rate limiter ----

KITE = BrokerCredentials(api_key="test-key", access_token="test-token")
NSE_DUMP = (
    "instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,tick_size,"
    "lot_size,instrument_type,segment,exchange\n"
    "5001,1,AAA,AAA LTD,0,,0,0.05,1,EQ,NSE,NSE\n"
    "5002,1,BBB,BBB LTD,0,,0,0.05,1,EQ,NSE,NSE\n"
)


def nfo_dump() -> str:
    rows = [
        "instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,"
        "tick_size,lot_size,instrument_type,segment,exchange"
    ]
    token = 7000
    for sym in SYMBOLS:
        for expiry in (NEAR, NEXT, FAR):
            token += 1
            rows.append(
                f"{token},1,{sym}{expiry:%y%b}FUT,{sym},0,{expiry.isoformat()},0,0.05,100,"
                "FUT,NFO-FUT,NFO"
            )
    return "\n".join(rows) + "\n"


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture(autouse=True)
def _fresh_kite_caches():
    zerodha_module._nse_token_cache = None
    zerodha_module._nfo_instruments_cache = None
    zerodha_module._nfo_instruments_cache_at = 0.0
    yield
    zerodha_module._nse_token_cache = None
    zerodha_module._nfo_instruments_cache = None
    zerodha_module._nfo_instruments_cache_at = 0.0


class Kite:
    def __init__(self, clock: FakeClock | None = None):
        self.clock = clock
        self.history: list[tuple[str, float]] = []  # (path, when)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/instruments/NSE":
            return httpx.Response(200, text=NSE_DUMP)
        if path == "/instruments/NFO":
            return httpx.Response(200, text=nfo_dump())
        if path.startswith("/instruments/historical/"):
            self.history.append((path, self.clock.now if self.clock else 0.0))
            frm = date.fromisoformat(request.url.params["from"][:10])
            day = frm
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": {"candles": [[f"{day.isoformat()}T09:15:00+0530", 1, 1, 1, 1, 10, 5]]},
                },
            )
        return httpx.Response(404, text="unexpected")


async def test_a_futures_history_is_asked_for_by_its_nfo_token_and_an_unlisted_one_is_refused():
    kite = Kite()
    adapter = ZerodhaKiteAdapter(KITE, transport=httpx.MockTransport(kite))
    candles = await adapter.get_historical_candles(
        futures_symbol("BBB", NEXT), "day", DAY - timedelta(days=3), DAY - timedelta(days=1)
    )
    assert candles[0].open_interest == 5
    assert kite.history[0][0] == "/instruments/historical/7005/day"  # BBB's next month
    with pytest.raises(InstrumentNotFoundError):
        await adapter.get_historical_candles(
            futures_symbol("ZZZ", NEXT), "day", DAY - timedelta(days=3), DAY
        )
    assert await adapter.futures_underlyings() == set(SYMBOLS)


async def test_the_backfill_through_kite_stays_within_its_history_rate(tmp_path):
    clock = FakeClock()
    set_rate_limiting(True, clock=clock, sleep=clock.sleep)
    try:
        kite = Kite(clock)
        adapter = ZerodhaKiteAdapter(KITE, transport=httpx.MockTransport(kite))
        s = screener(tmp_path)
        await s.backfill_history(adapter, DAY)
    finally:
        set_rate_limiting(False)
    times = [when for _path, when in kite.history]
    # 2 stocks: 3 futures calls each for the OI, then one minute call per 5 days each.
    groups = -(-len(EXPECTED) // sm.BACKFILL_DAYS_PER_CALL)
    assert len(times) <= len(SYMBOLS) * (3 + groups)
    most = max(sum(1 for t in times if start <= t < start + 1.0) for start in times)
    assert most <= 3  # Kite's historical-data limit: 3 a second


# ---------------------------------------------------------------- a stock new to the F&O list


def with_new_stocks(tmp_path, *new: str) -> MinuteScreener:
    s = MinuteScreener(ScreenerStore(tmp_path))
    s.start_day(DAY, [Member(sym, "Autos", ()) for sym in (*SYMBOLS, *new)])
    return s


def minute_calls(reader: HistoryReader) -> set[str]:
    return {c[0] for c in reader.calls if c[1] == "minute"}


async def test_a_stock_new_to_the_list_gets_its_own_past_sessions(tmp_path):
    """30 Dec 2026: CUPID, GROWW and WOCKPHARMA joined the F&O list. Every past day had a session
    file, so nothing was downloaded for them, and they had no odds for a month."""
    await screener(tmp_path).backfill_history(HistoryReader(far_listed=None), DAY)
    before = {p.name: p.read_bytes() for p in (tmp_path / "sessions").iterdir()}

    s = with_new_stocks(tmp_path, "NEWCO")
    assert s.symbols["NEWCO"].baselines.volume_curve == ()
    reader = HistoryReader(far_listed=None)
    assert await s.backfill_history(reader, DAY) == 0  # no day is missing
    assert await s.add_missing_sessions(reader, DAY) == {"NEWCO": sm.STORED_SESSIONS}
    assert minute_calls(reader) == {"NEWCO"}  # the others have enough: nothing is asked for them
    assert len(s.symbols["NEWCO"].baselines.volume_curve) == 375
    assert s.symbols["NEWCO"].baselines.oi_median_abs_change is None  # it had no future then

    # what the Screener kept of those days is untouched; the new stock's are in files of their own
    assert {p.name: p.read_bytes() for p in (tmp_path / "sessions").iterdir()} == before
    added = json.loads((tmp_path / "added_sessions" / f"{EXPECTED[0]}.json").read_text())
    assert set(added["bars"]) == {"NEWCO"} and len(added["bars"]["NEWCO"]) == 375

    # the next day asks for nothing again, and another new stock joins it in the same files
    again = with_new_stocks(tmp_path, "NEWCO", "LATER")
    assert len(again.symbols["NEWCO"].baselines.volume_curve) == 375
    reader = HistoryReader(far_listed=None)
    assert set(await again.add_missing_sessions(reader, DAY)) == {"LATER"}
    assert minute_calls(reader) == {"LATER"}
    added = json.loads((tmp_path / "added_sessions" / f"{EXPECTED[0]}.json").read_text())
    assert set(added["bars"]) == {"NEWCO", "LATER"}


async def test_a_new_stock_without_history_stops_nobody_and_is_asked_again(tmp_path):
    await screener(tmp_path).backfill_history(HistoryReader(far_listed=None), DAY)
    s = with_new_stocks(tmp_path, "BADCO", "NEWCO")
    failing = HistoryReader(far_listed=None, fail=frozenset({"BADCO"}))
    assert await s.add_missing_sessions(failing, DAY) == {"BADCO": 0, "NEWCO": sm.STORED_SESSIONS}
    assert len([c for c in failing.calls if c[0] == "BADCO"]) == 1  # one refusal is enough
    again = HistoryReader(far_listed=None)
    assert await s.add_missing_sessions(again, DAY) == {"BADCO": sm.STORED_SESSIONS}


async def test_an_empty_store_is_the_backfills_work_not_every_stocks(tmp_path):
    s = with_new_stocks(tmp_path)
    reader = HistoryReader(far_listed=None)
    assert await s.add_missing_sessions(reader, DAY) == {} and reader.calls == []


async def test_the_days_set_up_fetches_a_new_stocks_history(tmp_path, monkeypatch):
    await screener(tmp_path).backfill_history(HistoryReader(far_listed=None), DAY)
    s = with_new_stocks(tmp_path, "NEWCO")
    now = datetime.combine(DAY, time(9, 0), IST)
    await s.prepare_history(HistoryReader(far_listed=None), DAY, now)
    assert len(s.symbols["NEWCO"].baselines.volume_curve) == 375

    async def broken(reader, day):
        raise OSError("disk full")

    monkeypatch.setattr(s, "add_missing_sessions", broken)
    await s.prepare_history(HistoryReader(far_listed=None), DAY, now)  # never stops the board
    assert s.status.baselines_ready
