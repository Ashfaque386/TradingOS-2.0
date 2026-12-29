"""The minute Screener service, its jobs' gates and its API (src/orchestration/screener_minute.py,
src/api/routes/screener.py). Offline: a fake broker serves quotes and candles worked out from the
fixture sessions in tests/screener_fixtures.py (made-up test data, not market data).

The acceptance test replays a session through the real sweep and minute code: twelve quotes a
minute per stock, the boards built each minute, and checks them at chosen minutes.
"""

import asyncio
import json
import threading
import uuid
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient

from src.brokers.base import BrokerCredentials, BrokerQuote, Candle, FuturesContract, futures_symbol
from src.core.config import get_settings
from src.core.roles import Role
from src.engine.screener.bar_builder import session_minute
from src.engine.screener.bars import Bar
from src.engine.screener.baselines import mean_curve, volume_curve
from src.models.fo_underlying import FoUnderlying
from src.orchestration import screener_minute as sm
from src.orchestration.screener_minute import (
    DISCLAIMER,
    Member,
    MinuteScreener,
    ScreenerStore,
    current_status,
    reset_minute_screener,
    run_close,
    run_minute,
    run_sweep,
    symbol_detail,
)
from tests.screener_fixtures import (
    DAY,
    IST,
    chop_steps,
    minute,
    session,
    strong_down_steps,
    strong_up_steps,
)

SATURDAY = date(2026, 12, 5)
MONDAY = date(2026, 12, 7)
EXPIRIES = (date(2026, 11, 24), date(2026, 12, 29), date(2027, 1, 26), date(2027, 2, 23))
HALT_AFTER = 40  # HALTCO's last quoted minute


def _sessions() -> dict[str, list[Bar]]:
    return {
        "UPCO": session(strong_up_steps()),
        "DOWNCO": session(strong_down_steps(), start=200.0),
        "CHOPCO": session(chop_steps(), start=300.0)[:74],  # all four end at the same minute
        "HALTCO": session(strong_up_steps(), start=400.0),
    }


SECTORS = {"UPCO": "Autos", "DOWNCO": "Banks", "CHOPCO": "Autos", "HALTCO": None}


def _futures(symbol: str) -> tuple[str, ...]:
    return tuple(futures_symbol(symbol, e) for e in EXPIRIES[1:3])


def _members() -> list[Member]:
    return [Member(s, SECTORS[s], _futures(s)) for s in _sessions()]


class FakeReader:
    """Quotes taken from each fixture bar: the open in the minute's first 15 seconds, then the
    high, the low, and the close from 45 seconds on, so the sampled bars are the fixture's own.
    Cumulative day volume as the brokers send it; futures OI that grows a little each minute."""

    def __init__(self, sessions: dict[str, list[Bar]], *, halt_after: int | None = HALT_AFTER):
        self.sessions = sessions
        self.halt_after = halt_after
        self.now = datetime.combine(DAY, time(9, 14, 55), tzinfo=IST)
        self.exchange_time_lag: timedelta | None = None
        self.official: dict[str, list[Bar]] = {}
        self.quote_calls: list[tuple[int, int]] = []
        self.future_of = {f: s for s in sessions for f in _futures(s)}

    def _price(self, bars: list[Bar], i: int, second: int) -> tuple[float, float]:
        if i < 0:
            return bars[0].open, 0.0
        bar = bars[min(i, len(bars) - 1)]
        before = sum(b.volume for b in bars[:i])
        if second < 15:
            return bar.open, before
        if second < 30:
            return bar.high, before
        if second < 45:
            return bar.low, before
        return bar.close, before + bar.volume

    async def get_quotes(self, symbols: Any, *, batch_size: int = 250) -> dict[str, BrokerQuote]:
        self.quote_calls.append((len(symbols), batch_size))
        local = self.now.astimezone(IST)
        i = session_minute(local)
        out: dict[str, BrokerQuote] = {}
        stamp = None if self.exchange_time_lag is None else self.now - self.exchange_time_lag
        for symbol in symbols:
            underlying = self.future_of.get(symbol, symbol)
            if underlying not in self.sessions:  # a broker leaves out what it has no price for
                continue
            if underlying == "HALTCO" and self.halt_after is not None and i > self.halt_after:
                continue
            price, volume = self._price(self.sessions[underlying], i, local.second)
            if symbol in self.future_of:
                oi = 1_000_000.0 + 1000.0 * max(i, 0)
                out[symbol] = BrokerQuote(symbol, price, None, None, self.now, open_interest=oi)
            else:
                out[symbol] = BrokerQuote(
                    symbol, price, None, None, self.now, exchange_time=stamp, day_volume=volume
                )
        return out

    async def get_historical_candles(
        self, symbol: str, interval: str, start: date, end: date
    ) -> list[Candle]:
        if interval == "day":
            # 30 sessions, each with a true range of 6.0, the last closing at 99.0
            return [
                Candle(
                    datetime.combine(end - timedelta(days=30 - k), time(0), tzinfo=IST),
                    96.0,
                    102.0,
                    96.0,
                    99.0,
                    50_000,
                )
                for k in range(30)
            ]
        return [
            Candle(b.ts, b.open, b.high, b.low, b.close, int(b.volume))
            for b in self.official.get(symbol, [])
        ]

    async def get_futures_contracts(self, underlying: str) -> list[FuturesContract]:
        return [
            FuturesContract(futures_symbol(underlying, e), underlying, e, 100, 0.05)
            for e in EXPIRIES
        ]


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def set(self, key: str, value: str) -> None:
        self.values[key] = value

    async def get(self, key: str) -> str | None:
        return self.values.get(key)


async def _replay(
    screener: MinuteScreener, reader: FakeReader, minutes: int
) -> dict[int, dict[str, Any]]:
    """Sweeps every 5 seconds from 09:14:55 and the board after each minute; the board built
    after minute i is keyed i."""
    screener.start_day(DAY, _members())
    await screener.load_daily_baselines(reader, DAY, reader.now)
    await screener.sweep(reader, reader.now)
    boards: dict[int, dict[str, Any]] = {}
    for i in range(minutes):
        for second in range(0, 60, 5):
            reader.now = minute(i) + timedelta(seconds=second)
            await screener.sweep(reader, reader.now)
        boards[i] = screener.build_minute(minute(i + 1) + timedelta(seconds=5), None)
    return boards


def _board(snapshot: dict[str, Any], side: str) -> list[str]:
    return [row["symbol"] for row in snapshot[side]]


# ---- the replayed session ----


async def test_a_replayed_session_ranks_the_trends_and_says_why_the_rest_are_off(tmp_path):
    screener = MinuteScreener(ScreenerStore(tmp_path))
    reader = FakeReader(_sessions())
    boards = await _replay(screener, reader, 70)

    # the sampled bars are the fixture's bars, minute for minute: nothing added, nothing lost,
    # and each carries the minute's futures OI (near + next) as last sampled
    sampled = screener.session_bars("UPCO")
    assert [replace(b, oi=None) for b in sampled] == _sessions()["UPCO"][:70]
    assert [b.oi for b in sampled] == [2 * (1_000_000.0 + 1000.0 * i) for i in range(70)]
    # one quote call a sweep for 4 stocks, 8 futures and the 2 indices, at the largest batch the
    # brokers take
    assert set(reader.quote_calls) == {(14, 500)}

    early = boards[9]  # 09:25, ten bars: everyone is still warming up
    assert _board(early, "bullish") == [] and _board(early, "bearish") == []
    assert early["off_board"]["UPCO"] == "warming up (scores start at 09:30)"
    assert early["as_of"] == minute(10).isoformat()

    late = boards[69]
    assert _board(late, "bullish") == ["UPCO"] and _board(late, "bearish") == ["DOWNCO"]
    assert late["off_board"]["CHOPCO"] in ("choppy", "no clear direction")
    assert late["off_board"]["HALTCO"] == "stale quote"
    assert late["stale"] == 1 and late["partial_data"] is True  # 1 of 4 is over 20%
    [up] = late["bullish"]
    # day one: no 20-session history, so relative volume and the OI baseline are missing, by name
    assert set(up["missing"]) == {"OI", "volume"} and up["score"] > 0
    assert up["sector"] == "Autos" and up["previous_rank"] == 1
    assert late["disclaimer"] == DISCLAIMER and late["baselines_ready"] is True
    assert {p["symbol"] for p in late["overview"]["points"]} == {"UPCO", "DOWNCO", "CHOPCO"}


async def test_the_board_at_a_minute_uses_nothing_after_it(tmp_path):
    full = await _replay(MinuteScreener(ScreenerStore(tmp_path / "a")), FakeReader(_sessions()), 50)
    cut = await _replay(MinuteScreener(ScreenerStore(tmp_path / "b")), FakeReader(_sessions()), 31)
    assert full[30] == cut[30]


async def test_a_quote_the_exchange_stamped_minutes_ago_is_not_a_new_sample(tmp_path):
    screener = MinuteScreener(ScreenerStore(tmp_path))
    reader = FakeReader(_sessions(), halt_after=None)
    reader.exchange_time_lag = timedelta(
        minutes=5
    )  # a frozen feed: prices keep coming, stamped old
    boards = await _replay(screener, reader, 20)
    assert screener.session_bars("UPCO") == []
    assert boards[19]["off_board"]["UPCO"] == "no data yet"


async def test_futures_oi_is_near_plus_next_month_and_missing_if_either_is():
    member = Member("UPCO", "Autos", _futures("UPCO"))
    near, nxt = member.futures

    def quote(symbol: str, oi: float | None) -> BrokerQuote:
        return BrokerQuote(symbol, 1.0, None, None, datetime.now(UTC), open_interest=oi)

    assert sm.futures_oi(member, {near: quote(near, 10.0), nxt: quote(nxt, 5.0)}) == 15.0
    assert sm.futures_oi(member, {near: quote(near, 10.0)}) is None
    assert sm.futures_oi(member, {near: quote(near, 10.0), nxt: quote(nxt, None)}) is None
    assert sm.futures_oi(Member("X", None, ()), {}) is None


# ---- after the close ----


async def test_after_the_close_the_official_candles_make_the_final_board_and_are_kept(tmp_path):
    store = ScreenerStore(tmp_path)
    screener = MinuteScreener(store)
    reader = FakeReader(_sessions())
    await _replay(screener, reader, 70)
    reader.official = {s: bars for s, bars in _sessions().items()}  # all 74+ official candles
    redis = FakeRedis()

    early = datetime.combine(DAY, time(15, 0), tzinfo=IST)
    assert await run_close(redis, lambda: reader, screener=screener, now=early) is None

    after = datetime.combine(DAY, time(15, 35), tzinfo=IST)
    final = await run_close(redis, lambda: reader, screener=screener, now=after)
    assert final is not None and final["final"] is True
    assert json.loads(redis.values[sm.REDIS_LATEST_KEY])["final"] is True
    assert store.last_snapshot() == final
    assert screener.status.state == "closed" and DAY.isoformat() in screener.status.detail
    # the halted stock's official candles fill its gap: it is back on the final board
    assert "HALTCO" not in final["off_board"] or final["off_board"]["HALTCO"] != "stale quote"
    # once only
    assert await run_close(redis, lambda: reader, screener=screener, now=after) is None

    kept = store.last_session()
    assert kept is not None and kept["day"] == DAY.isoformat()
    assert len(kept["bars"]["UPCO"]) == len(_sessions()["UPCO"])
    # how the sampled bars compared with the official candles is kept with the session (phase g7)
    assert kept["bar_check"] == final["bar_check"]
    assert kept["bar_check"]["samples"]["polling"] > 0 and kept["bar_check"]["minutes"] > 0
    assert kept["closing_oi"]["UPCO"] == 2 * (1_000_000.0 + 1000.0 * 69)
    # each sampled minute keeps its futures OI (near + next) for the validation replay; the
    # minutes only the official candles have carry none
    upco = kept["bars"]["UPCO"]
    assert upco[5][6] == 2 * (1_000_000.0 + 1000.0 * 5)
    assert upco[69][6] == 2 * (1_000_000.0 + 1000.0 * 69)
    assert all(row[6] is None for row in upco[70:])

    # the market is closed: the detail is the kept session, analysed as it was for the final board
    detail, source = symbol_detail("UPCO", MinuteScreener(store))
    assert source == DAY.isoformat() and detail is not None
    final_row = next(r for r in final["bullish"] if r["symbol"] == "UPCO")
    assert detail["score"]["score"] == final_row["score"]
    assert detail["score"]["missing"] == final_row["missing"]

    # the next session starts from what was kept: yesterday's OI and its open order blocks
    monday = MinuteScreener(store)
    monday.start_day(MONDAY, _members())
    baselines = monday.symbols["UPCO"].baselines
    assert baselines.oi_prev_close == kept["closing_oi"]["UPCO"]
    assert baselines.oi_median_abs_change is None  # one change is not twenty
    assert [b.top for b in baselines.prior_blocks] == [b["top"] for b in kept["blocks"]["UPCO"]]
    assert baselines.volume_curve == ()  # one session is not twenty


# ---- a restart after the close ----

AFTER_CLOSE = datetime.combine(DAY, time(15, 45), tzinfo=IST)


async def _restarted(
    tmp_path, monkeypatch, db_session_factory
) -> tuple[MinuteScreener, FakeReader]:
    """A fresh process after the close: nothing in memory, the official candles available."""
    monkeypatch.setattr(get_settings(), "screener_minute", "on")
    monkeypatch.setattr("src.brokers.factory.configured_broker_fingerprint", _configured(VALID))
    await _list(db_session_factory, *SECTORS.items())
    reader = FakeReader(_sessions())
    reader.official = {s: bars for s, bars in _sessions().items()}
    reader.now = AFTER_CLOSE
    return MinuteScreener(ScreenerStore(tmp_path / "restarted")), reader


async def test_a_restart_after_the_close_recovers_the_final_board_once(
    tmp_path, monkeypatch, db_session_factory
):
    screener, reader = await _restarted(tmp_path, monkeypatch, db_session_factory)
    redis = FakeRedis()
    final = await run_close(
        redis,
        lambda: reader,
        screener=screener,
        now=AFTER_CLOSE,
        session_factory=db_session_factory,
    )
    assert final is not None and final["final"] is True and final["recovered"] is True
    assert json.loads(redis.values[sm.REDIS_LATEST_KEY])["recovered"] is True
    assert screener.status.state == "closed"
    kept = screener.store.last_session()
    assert kept is not None and kept["day"] == DAY.isoformat() and kept["recovered"] is True
    # no in-session bars after a restart: nothing was compared, and the check says so
    assert kept["bar_check"]["minutes"] == 0 and kept["bar_check"]["high_exact_share"] is None
    # closing OI from one quote call; the halted stock had no quote, so it has none (not a guess)
    assert set(kept["closing_oi"]) == {"UPCO", "DOWNCO", "CHOPCO"}

    # the same board an uninterrupted day gives from the same official candles
    whole = MinuteScreener(ScreenerStore(tmp_path / "whole"))
    await _replay(whole, FakeReader(_sessions()), 70)
    official = FakeReader(_sessions())
    official.official = {s: bars for s, bars in _sessions().items()}
    expected = await run_close(FakeRedis(), lambda: official, screener=whole, now=AFTER_CLOSE)
    assert expected is not None
    for side in ("bullish", "bearish"):
        assert [(r["symbol"], r["score"]) for r in final[side]] == [
            (r["symbol"], r["score"]) for r in expected[side]
        ]
    assert final["as_of"] == expected["as_of"]

    # once: the kept session file means there is nothing left to do, even in another process
    again = MinuteScreener(screener.store)
    assert (
        await run_close(
            redis, _never, screener=again, now=AFTER_CLOSE, session_factory=db_session_factory
        )
        is None
    )


@pytest.mark.parametrize("case", ["switched off", "before the close", "no session", "no broker"])
async def test_nothing_is_recovered_without_a_closed_session_the_switch_and_a_broker(
    tmp_path, monkeypatch, db_session_factory, case
):
    screener, _reader = await _restarted(tmp_path, monkeypatch, db_session_factory)
    now = AFTER_CLOSE
    if case == "switched off":
        monkeypatch.setattr(get_settings(), "screener_minute", "off")
    elif case == "before the close":
        now = datetime.combine(DAY, time(15, 0), tzinfo=IST)
    elif case == "no session":
        now = datetime.combine(SATURDAY, time(16, 0), tzinfo=IST)
    else:
        monkeypatch.setattr(
            "src.brokers.factory.configured_broker_fingerprint", _configured(EXPIRED)
        )
    assert (
        await run_close(
            FakeRedis(), _never, screener=screener, now=now, session_factory=db_session_factory
        )
        is None
    )
    assert screener.day is None and not screener.store.has_session(DAY)


def test_old_snapshot_files_are_pruned_and_kept_sessions_never_are(tmp_path):
    store = ScreenerStore(tmp_path)
    days = [date(2026, 8, 31), date(2026, 9, 1), date(2026, 12, 4)]
    for day in days:
        store.append_snapshot(
            day, {"as_of": datetime.combine(day, time(15, 30), tzinfo=IST).isoformat()}
        )
        store.save_session(day, {"UPCO": []}, {}, {})
    stray = tmp_path / "snapshots" / "2026" / "08" / "notes.ndjson"
    stray.write_text("", encoding="utf-8")  # not a day's file: left alone

    assert store.prune_snapshots(date(2026, 9, 1)) == 1
    assert not (tmp_path / "snapshots" / "2026" / "08" / "31.ndjson").exists()
    assert stray.exists()
    assert store.snapshot_at(datetime.combine(days[1], time(23), tzinfo=IST)) is not None
    assert [s["day"] for s in store.sessions_before(date(2027, 1, 1))] == [
        d.isoformat() for d in days
    ]
    stray.unlink()
    assert store.prune_snapshots(date(2027, 1, 1)) == 2
    assert not (tmp_path / "snapshots").exists() or not any((tmp_path / "snapshots").iterdir())
    assert store.last_session() is not None


async def test_the_nightly_prune_keeps_the_operating_values_days(tmp_path, monkeypatch):
    from src.orchestration import screener_minute_scheduler as jobs

    store = ScreenerStore(tmp_path)
    for day in (date(2026, 11, 26), date(2026, 11, 27), date(2026, 12, 4)):
        store.append_snapshot(
            day, {"as_of": datetime.combine(day, time(15, 30), tzinfo=IST).isoformat()}
        )
    reset_minute_screener(MinuteScreener(store))
    monkeypatch.setattr(get_settings(), "screener_snapshot_keep_days", 7)
    try:
        assert await jobs.prune_job(datetime.combine(DAY, time(18, 20), tzinfo=IST)) == 1
        assert store.snapshot_at(datetime.combine(date(2026, 11, 27), time(23), tzinfo=IST))
    finally:
        reset_minute_screener(None)


async def test_the_session_file_round_trips_its_bars(tmp_path):
    store = ScreenerStore(tmp_path)
    bars = session([1, -1, 1])
    store.save_session(DAY, {"UPCO": bars}, {}, {})
    [kept] = store.sessions_before(MONDAY)
    assert [sm._row_bar(r) for r in kept["bars"]["UPCO"]] == bars
    assert store.sessions_before(DAY) == []  # only sessions before the day asked about


# ---- the jobs' gates: nothing is computed without a switch, a session and a broker ----


def _never() -> None:
    raise AssertionError("the broker must not be touched")


def _configured(credentials: BrokerCredentials | None):
    if credentials is None:
        return lambda: None
    return lambda: (("zerodha", credentials),)


IN_SESSION = datetime.combine(DAY, time(10, 0), tzinfo=IST)
VALID = BrokerCredentials(api_key="k", access_token="t")
EXPIRED = BrokerCredentials(
    api_key="k", access_token="t", token_expires_at="2026-12-04T00:30:00+00:00"
)


async def test_switched_off_the_sweep_does_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "screener_minute", "off")
    screener = MinuteScreener(ScreenerStore(tmp_path))
    await run_sweep(None, _never, screener=screener, now=IN_SESSION)  # type: ignore[arg-type]
    assert screener.status.state == "off" and "switched off" in screener.status.detail


async def test_outside_a_session_the_sweep_does_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "screener_minute", "on")
    monkeypatch.setattr("src.brokers.factory.configured_broker_fingerprint", _configured(VALID))
    screener = MinuteScreener(ScreenerStore(tmp_path))
    saturday = datetime.combine(SATURDAY, time(10, 0), tzinfo=IST)
    await run_sweep(None, _never, screener=screener, now=saturday)  # type: ignore[arg-type]
    assert screener.day is None
    status = current_status(screener, saturday)
    assert status.state == "closed" and "No session has been screened yet" in status.detail


@pytest.mark.parametrize(
    ("credentials", "state", "words"),
    [
        (None, "no_broker", "No broker connected"),
        (BrokerCredentials(api_key="k"), "no_broker", "never been connected"),
        (EXPIRED, "token_expired", "06:00 IST"),
    ],
)
async def test_without_a_usable_broker_the_status_says_so_and_nothing_is_read(
    tmp_path, monkeypatch, credentials, state, words
):
    monkeypatch.setattr(get_settings(), "screener_minute", "on")
    monkeypatch.setattr(
        "src.brokers.factory.configured_broker_fingerprint", _configured(credentials)
    )
    screener = MinuteScreener(ScreenerStore(tmp_path))
    await run_sweep(None, _never, screener=screener, now=IN_SESSION)  # type: ignore[arg-type]
    assert screener.status.state == state and words in screener.status.detail
    assert screener.day is None and screener.snapshot is None
    assert current_status(screener, IN_SESSION).state == state
    assert await run_minute(FakeRedis(), screener=screener, now=IN_SESSION) is None


async def _list(db_session_factory, *symbols: tuple[str, str | None]) -> None:
    async with db_session_factory() as db:
        for symbol, sector in symbols:
            db.add(
                FoUnderlying(
                    symbol=symbol,
                    kind="stock",
                    name=f"{symbol} LIMITED",
                    sector=sector,
                    listed=True,
                    list_source="test",
                    first_seen=DAY,
                    last_seen=DAY,
                )
            )
        db.add(
            FoUnderlying(
                symbol="NIFTY",
                kind="index",
                name="NIFTY 50",
                listed=True,
                list_source="test",
                first_seen=DAY,
                last_seen=DAY,
            )
        )
        await db.commit()


async def test_in_session_with_a_broker_it_prepares_the_universe_then_sweeps(
    tmp_path, monkeypatch, db_session_factory
):
    monkeypatch.setattr(get_settings(), "screener_minute", "on")
    monkeypatch.setattr("src.brokers.factory.configured_broker_fingerprint", _configured(VALID))
    await _list(db_session_factory, ("UPCO", "Autos"), ("DOWNCO", "Banks"))
    screener = MinuteScreener(ScreenerStore(tmp_path))
    reader = FakeReader(_sessions())
    reader.now = IN_SESSION

    await run_sweep(db_session_factory, lambda: reader, screener=screener, now=IN_SESSION)
    assert screener._baseline_task is not None
    await screener._baseline_task

    # the index is not screened; each stock has its two nearest unexpired futures
    assert [m.symbol for m in screener.members] == ["DOWNCO", "UPCO"]
    assert screener.members[1].futures == _futures("UPCO")
    assert screener.status.state == "running" and screener.status.universe == 2
    assert screener.status.session == "regular" and screener.status.baselines_ready
    assert screener.symbols["UPCO"].baselines.daily_atr == pytest.approx(6.0)
    assert screener.symbols["UPCO"].baselines.prev_close == 99.0


async def test_an_empty_universe_is_said_in_words(tmp_path, monkeypatch, db_session_factory):
    monkeypatch.setattr(get_settings(), "screener_minute", "on")
    monkeypatch.setattr("src.brokers.factory.configured_broker_fingerprint", _configured(VALID))
    screener = MinuteScreener(ScreenerStore(tmp_path))
    reader = FakeReader(_sessions())
    await run_sweep(db_session_factory, lambda: reader, screener=screener, now=IN_SESSION)
    assert screener.status.state == "idle" and "F&O list" in screener.status.detail
    assert reader.quote_calls == []


# ---- the API ----

PASSWORD = "supersecret1"  # nosec B105 -- a test user's password


async def _token(client: AsyncClient, email: str) -> dict[str, str]:
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.fixture
async def viewer(client: AsyncClient, make_user) -> dict[str, str]:
    email = "screener-viewer@example.com"
    await make_user(email, PASSWORD, Role.READ_ONLY_AUDITOR)
    return await _token(client, email)


@pytest.fixture
def fresh_screener(tmp_path: Path, monkeypatch):
    """A service of the test's own, and a Redis key no other run has written."""
    screener = MinuteScreener(ScreenerStore(tmp_path))
    reset_minute_screener(screener)
    monkeypatch.setattr(sm, "REDIS_LATEST_KEY", f"screener:test:{uuid.uuid4()}")
    yield screener
    reset_minute_screener(None)


async def test_with_nothing_screened_the_api_says_so_and_shows_no_prices(
    client, viewer, fresh_screener, monkeypatch, db_session_factory
):
    monkeypatch.setattr(get_settings(), "screener_minute", "off")
    # A listed stock with no session screened yet: no bars, said in words, nothing made up.
    await _list(db_session_factory, ("UPCO", "Autos"))
    detail = await client.get("/api/v1/screener/symbol/UPCO", headers=viewer)
    assert detail.status_code == 404 and "No bars for this stock yet" in detail.text
    status = (await client.get("/api/v1/screener/status", headers=viewer)).json()
    assert status["state"] == "off" and status["disclaimer"] == DISCLAIMER

    board = (await client.get("/api/v1/screener/board", headers=viewer)).json()
    assert board["live"] is False and board["as_of"] is None
    assert board["bullish"] == [] and board["bearish"] == [] and board["off_board"] == {}
    assert board["disclaimer"] == DISCLAIMER

    overview = (await client.get("/api/v1/screener/overview", headers=viewer)).json()
    assert overview["points"] == [] and overview["breadth"]["advancers"] == 0


async def test_the_api_serves_the_live_board_overview_and_a_stocks_detail(
    client, viewer, fresh_screener, monkeypatch, db_session_factory
):
    monkeypatch.setattr(get_settings(), "screener_minute", "on")
    monkeypatch.setattr("src.brokers.factory.configured_broker_fingerprint", _configured(VALID))
    monkeypatch.setattr(sm, "session_at", lambda now=None: sm.sessions_on(DAY)[0])
    await _list(db_session_factory, ("UPCO", "Autos"), ("DOWNCO", "Banks"), ("CHOPCO", "Autos"))
    await _replay(fresh_screener, FakeReader(_sessions()), 70)
    fresh_screener.status.state = "running"

    board = (await client.get("/api/v1/screener/board", headers=viewer)).json()
    assert board["live"] is True and board["status"]["state"] == "running"
    assert [r["symbol"] for r in board["bullish"]] == ["UPCO"]
    assert board["off_board"]["HALTCO"] == "stale quote"

    overview = (await client.get("/api/v1/screener/overview", headers=viewer)).json()
    assert {p["symbol"] for p in overview["points"]} == {"UPCO", "DOWNCO", "CHOPCO"}

    detail = (await client.get("/api/v1/screener/symbol/upco", headers=viewer)).json()
    assert detail["source"] == "live" and detail["symbol"] == "UPCO"
    assert len(detail["bars"]) == 70 and detail["score"]["direction"] == 1
    assert detail["disclaimer"] == DISCLAIMER
    assert all(b["formed_at"] for b in detail["order_blocks"] if not b["prior_session"])

    missing = await client.get("/api/v1/screener/symbol/NOTLISTED", headers=viewer)
    assert missing.status_code == 404 and "not a stock on the F&O list" in missing.text
    index = await client.get("/api/v1/screener/symbol/NIFTY", headers=viewer)
    assert index.status_code == 404


async def test_the_screener_api_needs_a_signed_in_user(client, fresh_screener):
    for path in ("status", "board", "overview", "symbol/UPCO", "feed-quality"):
        assert (await client.get(f"/api/v1/screener/{path}")).status_code == 401


async def test_the_websocket_sends_the_status_then_each_new_board_once(fresh_screener, monkeypatch):
    from src.api.routes import websockets

    monkeypatch.setattr(get_settings(), "screener_minute", "off")
    sent: list[dict[str, Any]] = []

    class Socket:
        async def send_json(self, message: dict[str, Any]) -> None:
            sent.append(message)

    class Stop(Exception):
        pass

    polls = 0

    async def fake_sleep(_seconds: float) -> None:
        nonlocal polls
        polls += 1
        if polls == 1:
            fresh_screener.snapshot = {"as_of": "09:31", "day": DAY.isoformat(), "bullish": []}
        if polls == 3:
            raise Stop

    monkeypatch.setattr(websockets.asyncio, "sleep", fake_sleep)
    with pytest.raises(Stop):
        await websockets._stream_screener(Socket(), FakeRedis())  # type: ignore[arg-type]

    # the status once (it did not change), then the board once it appeared, and not again
    assert [m["type"] for m in sent] == ["status", "board"]
    assert sent[0]["status"]["state"] == "off" and sent[0]["status"]["disclaimer"] == DISCLAIMER
    assert sent[1]["board"]["as_of"] == "09:31"


async def test_the_minute_job_publishes_and_keeps_each_board(tmp_path):
    store = ScreenerStore(tmp_path)
    screener = MinuteScreener(store)
    await _replay(screener, FakeReader(_sessions()), 30)
    screener.status.state = "running"
    redis = FakeRedis()

    snapshot = await run_minute(redis, screener=screener, now=minute(31) + timedelta(seconds=5))
    assert snapshot is not None and snapshot["session"]["kind"] == "regular"
    assert json.loads(redis.values[sm.REDIS_LATEST_KEY]) == snapshot
    assert store.last_snapshot() == snapshot
    # the thread-built board is the same as the one built in line
    again = screener.build_minute(minute(31) + timedelta(seconds=5), None)
    assert again["bullish"] == snapshot["bullish"] and again["off_board"] == snapshot["off_board"]


# ---- the scheduler ----


async def test_the_scheduler_registers_its_four_jobs_and_shuts_down(db_session_factory):
    from src.orchestration import screener_minute_scheduler as jobs

    scheduler = jobs.start_screener_minute_scheduler(db_session_factory, redis=FakeRedis())
    try:
        assert {job.id for job in scheduler.get_jobs()} == {
            jobs.SWEEP_JOB_ID,
            jobs.MINUTE_JOB_ID,
            jobs.CLOSE_JOB_ID,
            jobs.PRUNE_JOB_ID,
        }
        assert all(job.max_instances == 1 and job.coalesce for job in scheduler.get_jobs())
    finally:
        scheduler.shutdown(wait=False)


def test_the_reader_is_kept_while_the_credentials_stay_the_same(monkeypatch):
    from src.orchestration import screener_minute_scheduler as jobs

    built: list[object] = []
    current: list[Any] = [None]

    def build(**_kwargs: Any) -> object:
        built.append(object())
        return built[-1]

    monkeypatch.setattr("src.brokers.factory.configured_broker_fingerprint", lambda: current[0])
    monkeypatch.setattr("src.brokers.factory.build_configured_adapter", build)
    cache = jobs._CachedReader()
    assert cache() is None and built == []  # no broker: nothing built
    current[0] = (("zerodha", VALID),)
    first = cache()
    assert first is built[0] and cache() is first  # the same adapter, its breaker kept
    current[0] = (("zerodha", BrokerCredentials(api_key="k", access_token="new")),)
    assert cache() is built[1]  # new credentials: a new adapter


async def test_a_failing_sweep_or_close_is_logged_not_raised(monkeypatch):
    from src.orchestration import screener_minute_scheduler as jobs

    async def boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("broker unreachable")

    monkeypatch.setattr(jobs, "run_sweep", boom)
    monkeypatch.setattr(jobs, "run_close", boom)
    await jobs.sweep_job(None)  # type: ignore[arg-type]
    await jobs.close_job(FakeRedis())


async def test_the_minute_job_does_nothing_while_the_screener_is_not_running(tmp_path):
    from src.orchestration import screener_minute_scheduler as jobs

    reset_minute_screener(MinuteScreener(ScreenerStore(tmp_path)))
    try:
        redis = FakeRedis()
        await jobs.minute_job(redis)
        assert redis.values == {}
    finally:
        reset_minute_screener(None)


# ---- feed quality: each kept session's bar_check (phase g7) ----

CHECK = {
    "samples": {"polling": 900, "streaming": 0},
    "minutes": 74,
    "high_exact_share": 0.6,
    "low_exact_share": 0.55,
    "high_gap_pct_mean": 0.02,
    "low_gap_pct_mean": 0.03,
    "high_gap_pct_max": 0.2,
    "low_gap_pct_max": 0.25,
}


def test_feed_checks_list_the_kept_sessions_newest_first_and_name_what_has_no_check(tmp_path):
    store = ScreenerStore(tmp_path)
    bars = {"UPCO": _sessions()["UPCO"][:3]}
    store.save_session(DAY - timedelta(days=2), bars, {}, {}, backfilled=True)
    store.save_session(DAY - timedelta(days=1), bars, {}, {}, bar_check=CHECK)
    store.save_session(DAY, bars, {}, {}, recovered=True, bar_check={**CHECK, "minutes": 0})
    (tmp_path / "sessions" / "2026-11-30.json").write_text("{ not json")
    checks = store.feed_checks()
    assert [c["day"] for c in checks] == [
        DAY.isoformat(),
        (DAY - timedelta(days=1)).isoformat(),
        (DAY - timedelta(days=2)).isoformat(),
    ]  # the unreadable file is left out (and logged), not guessed at
    assert checks[0]["recovered"] is True and checks[0]["bar_check"]["minutes"] == 0
    assert checks[1]["bar_check"] == CHECK and checks[1]["stocks"] == 1
    assert checks[2]["backfilled"] is True and checks[2]["bar_check"] is None
    assert [c["day"] for c in store.feed_checks(limit=1)] == [DAY.isoformat()]


def test_feed_checks_parse_a_session_file_once_until_it_changes(tmp_path, monkeypatch):
    store = ScreenerStore(tmp_path)
    store.save_session(DAY, {"UPCO": _sessions()["UPCO"][:3]}, {}, {}, bar_check=CHECK)
    parsed: list[str] = []
    real_loads = json.loads

    def counting_loads(text: str, *args: Any, **kwargs: Any) -> Any:
        parsed.append("x")
        return real_loads(text, *args, **kwargs)

    monkeypatch.setattr(sm.json, "loads", counting_loads)
    store.feed_checks()
    store.feed_checks()
    assert len(parsed) == 1
    store.save_session(DAY, {"UPCO": _sessions()["UPCO"][:4]}, {}, {}, bar_check=None)
    assert store.feed_checks()[0]["bar_check"] is None and len(parsed) == 2


def test_feed_checks_of_an_empty_store_are_empty(tmp_path):
    assert ScreenerStore(tmp_path).feed_checks() == []


async def test_the_api_serves_the_feed_checks_to_every_role(client, viewer, fresh_screener):
    assert (await client.get("/api/v1/screener/feed-quality", headers=viewer)).json() == {
        "sessions": [],
        "disclaimer": DISCLAIMER,
    }
    fresh_screener.store.save_session(
        DAY, {"UPCO": _sessions()["UPCO"][:3]}, {}, {}, bar_check=CHECK
    )
    body = (await client.get("/api/v1/screener/feed-quality", headers=viewer)).json()
    assert body["sessions"] == [
        {
            "day": DAY.isoformat(),
            "recovered": False,
            "backfilled": False,
            "stocks": 1,
            "bar_check": CHECK,
        }
    ]


# ---- the indices' minute bars (Phase 4) ----


async def test_the_indices_bars_are_sampled_kept_apart_and_backfilled(tmp_path):
    """NIFTY is quoted with the stocks and its bars kept in `index_sessions/`, never on the boards
    or in the stocks' session file; BANKNIFTY, with no quote, has none. A missing past day is
    backfilled from the broker's minute candles."""
    sessions = {**_sessions(), "NIFTY": session(strong_up_steps(), start=26_000.0)}
    store = ScreenerStore(tmp_path)
    screener = MinuteScreener(store)
    reader = FakeReader(sessions)
    await _replay(screener, reader, 70)
    assert "NIFTY" in screener.instruments() and "BANKNIFTY" in screener.instruments()
    nifty = screener.index_bars("NIFTY")
    assert len(nifty) >= 69 and nifty[0].open == sessions["NIFTY"][0].open
    assert screener.index_bars("BANKNIFTY") == [] and screener.index_bars("NOPE") == []
    assert "NIFTY" not in screener.symbols
    assert all(
        r["symbol"] != "NIFTY" for r in screener.snapshot["bullish"] + screener.snapshot["bearish"]
    )

    reader.official = {s: bars for s, bars in sessions.items()}
    after = datetime.combine(DAY, time(15, 35), tzinfo=IST)
    await run_close(FakeRedis(), lambda: reader, screener=screener, now=after)
    kept = json.loads((tmp_path / "index_sessions" / f"{DAY.isoformat()}.json").read_text())
    assert list(kept["bars"]) == ["NIFTY"] and len(kept["bars"]["NIFTY"]) == len(sessions["NIFTY"])
    assert kept["backfilled"] is False
    assert "NIFTY" not in store.last_session()["bars"]

    # the broker's candles for a missing past day
    earlier = DAY - timedelta(days=1)
    while not sm.is_nse_trading_day(earlier):
        earlier -= timedelta(days=1)
    past = [replace(b, ts=b.ts - (DAY - earlier)) for b in sessions["NIFTY"]]
    reader.official = {"NIFTY": past + sessions["NIFTY"]}
    written = await screener.backfill_indices(reader, DAY, sessions=1, lookback_days=7)
    assert written == 1 and store.has_index_session(earlier)
    again = await screener.backfill_indices(reader, DAY, sessions=1, lookback_days=7)
    assert again == 0  # never fetched twice


def test_a_streamed_index_tick_is_an_index_sample(tmp_path):
    from src.brokers.kite_ticker import KiteTick

    screener = MinuteScreener(ScreenerStore(tmp_path))
    screener.start_day(DAY, _members())
    screener._stream_index = {7: ("NIFTY", None)}
    first = datetime.combine(DAY, time(9, 59, 30), tzinfo=IST)  # the first minute is never a bar
    screener.on_ticks(
        [KiteTick(token=7, mode="full", tradable=False, last_price=26_000.0, exchange_time=first)],
        first,
    )
    at = datetime.combine(DAY, time(10, 0, 5), tzinfo=IST)
    screener.on_ticks(
        [KiteTick(token=7, mode="full", tradable=False, last_price=26_010.5, exchange_time=at)], at
    )
    screener.on_ticks(
        [
            KiteTick(
                token=7,
                mode="full",
                tradable=False,
                last_price=1.0,
                exchange_time=at - timedelta(minutes=10),
            )
        ],
        at,
    )  # stale: not a sample
    screener.indices["NIFTY"].close_through(at + timedelta(minutes=1))
    bars = screener.index_bars("NIFTY")
    assert len(bars) == 1 and bars[0].close == 26_010.5


async def test_an_index_backfill_with_no_history_stops_after_one_group(tmp_path):
    asked: list[str] = []

    class NoHistory:
        async def get_historical_candles(self, symbol, interval, start, end):
            asked.append(symbol)
            if symbol == "BANKNIFTY":
                raise RuntimeError("no historical-data access")
            return []

    screener = MinuteScreener(ScreenerStore(tmp_path))
    assert await screener.backfill_indices(NoHistory(), DAY, sessions=15, lookback_days=40) == 0
    assert sorted(asked) == ["BANKNIFTY", "NIFTY"]
    assert not (tmp_path / "index_sessions").exists()


# ---- the stored sessions, read off the event loop (28 Dec 2026: reading them at the first sweep
# held the whole app from 09:15:05 to 09:15:22) ----


def _keep_sessions(store: ScreenerStore, count: int) -> list[date]:
    days = [DAY - timedelta(days=count - i) for i in range(count)]
    for n, day in enumerate(days):
        moved = [
            replace(b, ts=b.ts + (day - DAY), volume=b.volume + 10 * n) for b in _sessions()["UPCO"]
        ]
        store.save_session(day, {"UPCO": moved, "QUIET": []}, {"UPCO": 1000.0 + n}, {})
    return days


def test_a_digest_gives_the_same_baselines_as_the_bars_themselves(tmp_path):
    store = ScreenerStore(tmp_path)
    days = _keep_sessions(store, 22)
    digests = store.digests_before(DAY)
    bars = [[sm._row_bar(r) for r in kept["bars"]["UPCO"]] for kept in store.sessions_before(DAY)]
    assert [d.day for d in digests] == days
    curve = volume_curve(bars)
    assert len(curve) == 375 and curve[-1] > 0
    assert mean_curve([d.volumes["UPCO"] for d in digests]) == curve
    assert "QUIET" not in digests[0].volumes  # a stock with no bars counts for no session

    screener = MinuteScreener(store)
    screener.start_day(DAY, _members())
    assert screener.symbols["UPCO"].baselines.volume_curve == curve
    assert screener.symbols["UPCO"].baselines.oi_prev_close == 1021.0


def test_a_session_file_is_read_once_until_it_changes_and_a_broken_one_is_left_out(
    tmp_path, monkeypatch
):
    store = ScreenerStore(tmp_path)
    days = _keep_sessions(store, 3)
    read: list[int] = []
    real = sm._digest
    monkeypatch.setattr(sm, "_digest", lambda payload: read.append(1) or real(payload))

    assert len(store.digests_before(DAY)) == 3 and len(read) == 3
    assert len(store.digests_before(DAY)) == 3 and len(read) == 3
    store.save_session(days[1], {"UPCO": _sessions()["UPCO"][:5]}, {"UPCO": 5.0}, {})
    assert store.digests_before(DAY)[1].closing_oi == {"UPCO": 5.0} and len(read) == 4
    (tmp_path / "sessions" / f"{days[0]}.json").write_text("{}", encoding="utf-8")
    assert [d.day for d in store.digests_before(DAY)] == days[1:]


async def test_the_history_is_read_before_the_open_and_never_on_the_event_loop(
    tmp_path, monkeypatch, db_session_factory
):
    monkeypatch.setattr(get_settings(), "screener_minute", "on")
    monkeypatch.setattr("src.brokers.factory.configured_broker_fingerprint", _configured(VALID))
    await _list(db_session_factory, ("UPCO", "Autos"))
    store = ScreenerStore(tmp_path)
    _keep_sessions(store, 3)
    threads: list[threading.Thread] = []
    real = sm._digest

    def digest(payload):
        threads.append(threading.current_thread())
        return real(payload)

    monkeypatch.setattr(sm, "_digest", digest)
    screener = MinuteScreener(store)
    early = datetime.combine(DAY, time(8, 0), tzinfo=IST)
    for _ in range(2):  # once a day, not at every sweep
        await run_sweep(None, _never, screener=screener, now=early)  # type: ignore[arg-type]
    assert len(threads) == 3 and screener.day is None
    assert screener.status.state != "running"

    reader = FakeReader(_sessions())
    reader.now = IN_SESSION
    await run_sweep(db_session_factory, lambda: reader, screener=screener, now=IN_SESSION)
    assert screener.day == DAY and len(threads) == 3  # nothing left to read at the open
    assert screener.symbols["UPCO"].baselines.oi_prev_close == 1002.0
    assert threading.main_thread() not in threads
    assert screener._baseline_task is not None
    await screener._baseline_task


async def test_nothing_is_read_ahead_after_the_close_or_on_a_day_off(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "screener_minute", "on")
    store = ScreenerStore(tmp_path)
    monkeypatch.setattr(store, "digests_before", _never)
    screener = MinuteScreener(store)
    for moment in (
        datetime.combine(DAY, time(16, 0), tzinfo=IST),
        datetime.combine(SATURDAY, time(8, 0), tzinfo=IST),
    ):
        await run_sweep(None, _never, screener=screener, now=moment)  # type: ignore[arg-type]


# ---- the minutes missed at the start of a day's sweeps ----


async def test_an_on_time_start_reads_the_first_minutes_back(
    tmp_path, monkeypatch, db_session_factory
):
    """The first sweep comes just after 9:15 and the bar builder never keeps the minute it starts
    in, so the 9:15 bar can only come from the broker's official candles."""
    monkeypatch.setattr(get_settings(), "screener_minute", "on")
    monkeypatch.setattr("src.brokers.factory.configured_broker_fingerprint", _configured(VALID))
    await _list(db_session_factory, ("UPCO", "Autos"), ("DOWNCO", "Banks"))
    screener = MinuteScreener(ScreenerStore(tmp_path))
    reader = FakeReader(_sessions())
    official = [replace(b, high=b.high + 0.05) for b in _sessions()["UPCO"]]  # told apart by this
    reader.official = {"UPCO": official, "NIFTY": official}

    async def sweeps(first: int, last: int) -> None:
        for second in range(first, last, 5):
            reader.now = minute(0) + timedelta(seconds=second)
            await run_sweep(db_session_factory, lambda: reader, screener=screener, now=reader.now)

    slept: list[float] = []
    loaded = asyncio.Event()

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        await loaded.wait()  # the first minute passes, and part of the third

    real_sleep = asyncio.sleep
    monkeypatch.setattr(sm.asyncio, "sleep", sleep)
    screener.clock = lambda: reader.now
    await sweeps(5, 10)
    while not slept:  # the background set-up reaches its wait for the first minute to end
        await real_sleep(0)
    await sweeps(10, 150)  # to 9:17:25
    assert screener.minutes_whole is False
    assert [b.ts for b in screener.session_bars("UPCO")] == [minute(1)]  # no 9:15 bar

    loaded.set()
    assert screener._baseline_task is not None
    await screener._baseline_task
    assert screener.minutes_whole is True and slept == [60.0]  # until 9:16:05
    # the two finished minutes are the official ones; the minute still trading is left alone
    assert [replace(b, oi=None) for b in screener.session_bars("UPCO")] == official[:2]
    assert [b.ts for b in screener.index_bars("NIFTY")] == [minute(0), minute(1)]
    assert [b.ts for b in screener.session_bars("DOWNCO")] == [minute(1)]  # the broker had none


async def test_a_late_start_reads_again_only_what_was_read_too_early(tmp_path, monkeypatch):
    """Started at 9:45:20. The broker already lists a 9:45 candle, but it is half a minute: a stock
    read before 9:46:05 is read again after it, one read later is not."""
    screener = MinuteScreener(ScreenerStore(tmp_path))
    screener.start_day(DAY, _members())
    reader = FakeReader(_sessions())
    reader.official = _sessions()
    now = [minute(30) + timedelta(seconds=20)]
    asked: list[str] = []
    real = reader.get_historical_candles

    async def candles(symbol, interval, start, end):
        if interval == "minute":
            asked.append(symbol)
            if len(asked) == 2:  # the broker's pace: the second stock's turn comes at 9:46:10
                now[0] = minute(31) + timedelta(seconds=10)
        return await real(symbol, interval, start, end)

    async def sleep(seconds: float) -> None:
        now[0] += timedelta(seconds=seconds)

    monkeypatch.setattr(reader, "get_historical_candles", candles)
    monkeypatch.setattr(sm.asyncio, "sleep", sleep)
    screener.clock = lambda: now[0]
    await screener.load_daily_baselines(reader, DAY, now[0])
    first, second = asked[:2]
    assert screener.session_bars(first)[-1].ts == minute(29)  # not the half minute
    assert screener.session_bars(second)[-1].ts == minute(30)
    before = len(asked)
    await screener.load_missed_minutes(reader, DAY, minute(30) + timedelta(seconds=20))
    assert first in asked[before:] and second not in asked[before:]
    assert [b.ts for b in screener.session_bars(first)] == [minute(i) for i in range(31)]


@pytest.mark.parametrize(("timeouts", "loaded"), [(1, True), (2, True), (9, False)])
async def test_a_stock_whose_daily_candles_timed_out_is_asked_for_again(
    tmp_path, monkeypatch, timeouts, loaded
):
    """PNBHOUSING on 29 Dec 2026: one timeout, and its daily levels were missing all day."""
    screener = MinuteScreener(ScreenerStore(tmp_path))
    screener.start_day(DAY, _members())
    reader = FakeReader(_sessions())
    real = reader.get_historical_candles
    asked: list[str] = []
    slept: list[float] = []

    async def candles(symbol, interval, start, end):
        if interval == "day":
            asked.append(symbol)
            if symbol == "UPCO" and asked.count("UPCO") <= timeouts:
                raise TimeoutError("ConnectTimeout")
        return await real(symbol, interval, start, end)

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(reader, "get_historical_candles", candles)
    monkeypatch.setattr(sm.asyncio, "sleep", sleep)
    monkeypatch.setattr(screener, "backfill_history", lambda reader, day: sleep(0))
    first = screener.members[0].symbol
    await screener.prepare_history(reader, DAY, reader.now)
    assert (screener.symbols["UPCO"].baselines.daily_atr is not None) is loaded
    # the others are asked for once, and the desk never waits for the one that failed
    assert asked.count("UPCO") == min(timeouts, sm.BASELINE_RETRIES) + 1
    assert first == "UPCO" or asked.count(first) == 1
    assert screener.status.baselines_ready and screener.minutes_whole
    assert slept.count(sm.BASELINE_RETRY_WAIT_SECONDS) == (0 if timeouts == 1 else 1)


async def test_a_late_start_waits_for_the_minute_it_began_in(tmp_path, monkeypatch):
    screener = MinuteScreener(ScreenerStore(tmp_path))
    screener.start_day(DAY, _members())
    reader = FakeReader(_sessions())
    reader.official = _sessions()
    now = [minute(30) + timedelta(seconds=20)]
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        assert screener.minutes_whole is False
        slept.append(seconds)
        now[0] += timedelta(seconds=seconds)

    monkeypatch.setattr(sm.asyncio, "sleep", sleep)
    screener.clock = lambda: now[0]
    await screener.prepare_history(reader, DAY, now[0])
    assert slept[0] == 45.0 and screener.minutes_whole is True  # until 9:46:05
    assert [b.ts for b in screener.session_bars("UPCO")] == [minute(i) for i in range(31)]
