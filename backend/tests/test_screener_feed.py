"""The minute Screener's price feed (phase g6): Kite's stream feeds the same bar builders the
5-second poll does, behind the `screener_feed` operating value, and the poll takes over whenever
the stream is not delivering. Offline: the stream is a stand-in with the real one's controls (the
real client is tested against a local WebSocket server in tests/test_kite_stream.py); prices and
tokens are test data from tests/screener_fixtures.py."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from typing import Any

import pytest

from src.brokers.base import BrokerCredentials
from src.brokers.kite_ticker import KiteTick
from src.core.config import get_settings
from src.orchestration.screener_minute import (
    OI_READ_SECONDS,
    STREAM_QUIET_SECONDS,
    MinuteScreener,
    ScreenerStore,
    run_close,
    run_sweep,
)
from tests.screener_fixtures import DAY, IST, minute
from tests.test_screener_minute import (
    IN_SESSION,
    VALID,
    FakeReader,
    FakeRedis,
    _configured,
    _futures,
    _list,
    _members,
    _sessions,
)


@dataclass
class _Status:
    state: str = "connecting"
    last_tick_at: datetime | None = None


@dataclass
class FakeStream:
    """The real stream's controls, with its state set by the test."""

    api_key: str
    access_token: str
    tokens: list[int]
    on_ticks: Any
    status: _Status = field(default_factory=_Status)
    started: bool = False
    stopped: bool = False

    def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    def healthy(self, now: datetime, quiet_seconds: float) -> bool:
        last = self.status.last_tick_at
        return (
            self.status.state == "streaming"
            and last is not None
            and (now - last).total_seconds() <= quiet_seconds
        )

    def deliver(self, at: datetime) -> None:
        self.status.state, self.status.last_tick_at = "streaming", at


class StreamingReader(FakeReader):
    """The fake broker, also naming a stream token for each instrument (stocks 1000+, futures
    2000+), as the Zerodha adapter does."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.token_calls = 0

    def token_map(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for i, stock in enumerate(sorted(self.sessions)):
            out[stock] = 1000 + i
            for j, future in enumerate(_futures(stock)):
                out[future] = 2000 + 10 * i + j
        return out

    async def stream_tokens(self, symbols: Sequence[str]) -> dict[str, int]:
        self.token_calls += 1
        tokens = self.token_map()
        return {s: tokens[s] for s in symbols if s in tokens}


def _tick(token: int, price: float, volume: float | None = None, **kw: Any) -> KiteTick:
    return KiteTick(
        token, "full", True, price, volume=int(volume) if volume is not None else None, **kw
    )


@pytest.fixture
def streaming(monkeypatch):
    monkeypatch.setattr(get_settings(), "screener_feed", "streaming")
    monkeypatch.setattr("src.brokers.factory.configured_broker_fingerprint", _configured(VALID))


def _screener(tmp_path) -> tuple[MinuteScreener, list[FakeStream]]:
    screener = MinuteScreener(ScreenerStore(tmp_path))
    made: list[FakeStream] = []

    def factory(**kwargs: Any) -> FakeStream:
        made.append(FakeStream(**kwargs))
        return made[-1]

    screener.stream_factory = factory  # type: ignore[assignment]
    screener.start_day(DAY, _members())
    return screener, made


# ---- the choice between stream and poll ----


async def test_polling_is_the_default_and_opens_no_stream(tmp_path, monkeypatch):
    monkeypatch.setattr("src.brokers.factory.configured_broker_fingerprint", _configured(VALID))
    assert get_settings().screener_feed == "polling"
    screener, made = _screener(tmp_path)
    assert await screener.ensure_feed(StreamingReader(_sessions()), IN_SESSION) is True
    assert made == [] and screener.status.feed == "polling" and screener.status.feed_detail == ""


async def test_streaming_subscribes_every_stock_and_its_futures_and_polls_until_it_delivers(
    tmp_path, streaming
):
    screener, made = _screener(tmp_path)
    reader = StreamingReader(_sessions())
    assert await screener.ensure_feed(reader, IN_SESSION) is True  # connecting: poll
    [stream] = made
    assert stream.started and (stream.api_key, stream.access_token) == ("k", "t")
    assert sorted(stream.tokens) == sorted(reader.token_map().values())  # 4 stocks, 8 futures
    assert screener.status.feed == "polling"
    assert screener.status.feed_detail == (
        "The live stream is connecting. Quotes are read every 5 seconds."
    )

    stream.deliver(IN_SESSION)
    assert await screener.ensure_feed(reader, IN_SESSION + timedelta(seconds=5)) is False
    assert screener.status.feed == "streaming" and screener.status.feed_detail == ""
    assert reader.token_calls == 1 and len(made) == 1  # kept, not rebuilt


@pytest.mark.parametrize(
    ("state", "words"),
    [
        ("reconnecting", "is reconnecting after a drop"),
        ("refused", "was refused by Zerodha (reconnect the broker in Settings > Brokers)"),
        ("streaming", f"has delivered nothing for over {STREAM_QUIET_SECONDS:.0f} seconds"),
    ],
)
async def test_a_stream_that_is_not_delivering_hands_back_to_the_poll(
    tmp_path, streaming, state, words
):
    screener, made = _screener(tmp_path)
    reader = StreamingReader(_sessions())
    await screener.ensure_feed(reader, IN_SESSION)
    made[0].deliver(IN_SESSION)
    made[0].status.state = state
    later = IN_SESSION + timedelta(seconds=STREAM_QUIET_SECONDS + 1)
    assert await screener.ensure_feed(reader, later) is True
    assert screener.status.feed == "polling"
    assert screener.status.feed_detail == (
        f"The live stream {words}. Quotes are read every 5 seconds."
    )
    assert len(made) == 1  # a refused token is not retried until it changes


async def test_a_new_token_or_a_new_day_opens_a_new_stream(tmp_path, streaming, monkeypatch):
    screener, made = _screener(tmp_path)
    reader = StreamingReader(_sessions())
    await screener.ensure_feed(reader, IN_SESSION)
    made[0].status.state = "refused"
    fresh = BrokerCredentials(api_key="k", access_token="t2")
    monkeypatch.setattr("src.brokers.factory.configured_broker_fingerprint", _configured(fresh))
    await screener.ensure_feed(reader, IN_SESSION + timedelta(seconds=5))
    assert made[0].stopped and len(made) == 2 and made[1].access_token == "t2"

    screener.start_day(DAY + timedelta(days=3), _members())
    await screener.ensure_feed(reader, IN_SESSION + timedelta(days=3))
    assert made[1].stopped and len(made) == 3 and reader.token_calls == 3


async def test_switching_back_to_polling_closes_the_stream(tmp_path, streaming, monkeypatch):
    screener, made = _screener(tmp_path)
    reader = StreamingReader(_sessions())
    await screener.ensure_feed(reader, IN_SESSION)
    monkeypatch.setattr(get_settings(), "screener_feed", "polling")
    assert await screener.ensure_feed(reader, IN_SESSION) is True
    assert made[0].stopped and screener.stream is None and screener.status.feed_detail == ""


async def test_upstox_stays_on_the_poll_and_says_why(tmp_path, streaming, monkeypatch):
    monkeypatch.setattr(
        "src.brokers.factory.configured_broker_fingerprint", lambda: (("upstox", VALID),)
    )
    screener, made = _screener(tmp_path)
    assert await screener.ensure_feed(StreamingReader(_sessions()), IN_SESSION) is True
    assert made == []
    assert screener.status.feed_detail == (
        "Streaming reads Zerodha's feed only; the connected broker is read every 5 seconds."
    )


async def test_without_stream_tokens_it_polls_and_tries_again_a_minute_later(tmp_path, streaming):
    screener, made = _screener(tmp_path)
    reader = FakeReader(_sessions())  # names no stream tokens
    assert await screener.ensure_feed(reader, IN_SESSION) is True
    assert screener.status.feed_detail.startswith("The live stream could not start (")
    calls: list[int] = []

    async def tokens(symbols: Sequence[str]) -> dict[str, int]:
        calls.append(len(symbols))
        return {}

    reader.stream_tokens = tokens  # type: ignore[attr-defined]
    await screener.ensure_feed(reader, IN_SESSION + timedelta(seconds=5))
    assert calls == []  # not before the minute is up
    await screener.ensure_feed(reader, IN_SESSION + timedelta(seconds=61))
    assert calls == [14] and made == []  # 4 stocks, 8 futures and the 2 indices
    assert screener.status.feed_detail == (
        "No instrument of the universe has a stream token. Quotes are read every 5 seconds."
    )


# ---- ticks into bars ----


async def test_ticks_build_the_same_bars_as_the_session_they_came_from(tmp_path, streaming):
    """Each fixture bar streamed as its open, high, low and close, with the day's cumulative
    volume: the bars built are the fixture's own (the first minute is never emitted, as for
    the poll)."""
    screener, _ = _screener(tmp_path)
    reader = StreamingReader(_sessions())
    await screener.ensure_feed(reader, IN_SESSION)
    tokens = reader.token_map()
    bars = _sessions()["UPCO"][:20]
    volume = 0.0
    for i, bar in enumerate(bars):
        start = minute(i)
        for second, price in ((1, bar.open), (20, bar.high), (35, bar.low), (50, bar.close)):
            if second == 50:
                volume += bar.volume
            screener.on_ticks(
                [_tick(tokens["UPCO"], price, volume)], start + timedelta(seconds=second)
            )
    screener.symbols["UPCO"].builder.close_through(minute(len(bars)) + timedelta(seconds=5))
    built = screener.symbols["UPCO"].builder.bars
    assert [(b.ts, b.open, b.high, b.low, b.close) for b in built] == [
        (b.ts, b.open, b.high, b.low, b.close) for b in bars[1:]
    ]
    assert [b.volume for b in built[1:]] == [b.volume for b in bars[2:]]
    assert screener.samples == {"polling": 0, "streaming": 80}
    assert screener.status.last_tick_at == (minute(19) + timedelta(seconds=50)).isoformat()


async def test_a_spike_between_two_polls_is_in_the_streamed_bar_only(tmp_path, streaming):
    screener, _ = _screener(tmp_path)
    reader = StreamingReader(_sessions())
    await screener.ensure_feed(reader, IN_SESSION)
    token = reader.token_map()["DOWNCO"]
    prices = {0: 200.0, 5: 200.5, 7: 203.0, 10: 200.4, 59: 200.2}  # 203.0 lasts two seconds
    for warmup in (0, 1):
        screener.on_ticks([_tick(token, 200.0, 0)], minute(warmup))
    for second, price in prices.items():
        screener.on_ticks([_tick(token, price, 0)], minute(2) + timedelta(seconds=second))
    screener.symbols["DOWNCO"].builder.close_through(minute(3) + timedelta(seconds=5))
    bar = screener.symbols["DOWNCO"].builder.bars[-1]
    assert (bar.ts, bar.high, bar.low) == (minute(2), 203.0, 200.0)
    # A 5-second poll at 0, 5, 10 ... 55 never saw 203.0.
    polled = [p for s, p in prices.items() if s % 5 == 0]
    assert max(polled) == 200.5


async def test_futures_ticks_carry_near_plus_next_month_oi_and_unknown_tokens_are_ignored(
    tmp_path, streaming
):
    screener, _ = _screener(tmp_path)
    reader = StreamingReader(_sessions())
    await screener.ensure_feed(reader, IN_SESSION)
    tokens = reader.token_map()
    near, nxt = _futures("UPCO")
    screener.on_ticks([_tick(tokens[near], 101.0, oi=700_000), _tick(999_999, 1.0)], IN_SESSION)
    assert screener.symbols["UPCO"].oi_now is None  # the next month has no OI yet
    screener.on_ticks([_tick(tokens[nxt], 101.5, oi=300_000)], IN_SESSION)
    assert screener.symbols["UPCO"].oi_now == 1_000_000.0
    screener.on_ticks([_tick(tokens["UPCO"], 100.0, 10)], IN_SESSION + timedelta(minutes=1))
    screener.on_ticks([_tick(tokens["UPCO"], 100.5, 20)], IN_SESSION + timedelta(minutes=2))
    screener.on_ticks([_tick(tokens["UPCO"], 100.6, 30)], IN_SESSION + timedelta(minutes=3))
    assert screener.symbols["UPCO"].builder.bars[-1].oi == 1_000_000.0
    assert screener.samples["streaming"] == 3  # futures ticks and unknown tokens are not samples


async def test_a_tick_the_exchange_stamped_minutes_ago_is_not_a_sample(tmp_path, streaming):
    screener, _ = _screener(tmp_path)
    reader = StreamingReader(_sessions())
    await screener.ensure_feed(reader, IN_SESSION)
    token = reader.token_map()["HALTCO"]
    old = (IN_SESSION - timedelta(minutes=5)).astimezone(UTC)
    screener.on_ticks([_tick(token, 400.0, 1, exchange_time=old)], IN_SESSION)
    assert screener.samples["streaming"] == 0 and screener.symbols["HALTCO"].last_sample_at is None
    fresh = IN_SESSION.astimezone(UTC) - timedelta(seconds=1)
    screener.on_ticks([_tick(token, 400.0, 1, exchange_time=fresh)], IN_SESSION)
    assert screener.samples["streaming"] == 1


# ---- the 5-second job ----


async def test_the_job_skips_the_poll_while_the_stream_delivers_and_polls_when_it_stops(
    tmp_path, streaming, monkeypatch, db_session_factory
):
    monkeypatch.setattr(get_settings(), "screener_minute", "on")
    await _list(db_session_factory, ("UPCO", "Autos"), ("DOWNCO", "Banks"))
    screener = MinuteScreener(ScreenerStore(tmp_path))
    made: list[FakeStream] = []
    screener.stream_factory = lambda **kw: made.append(FakeStream(**kw)) or made[-1]  # type: ignore[assignment]
    reader = StreamingReader(_sessions())
    reader.now = IN_SESSION

    await run_sweep(db_session_factory, lambda: reader, screener=screener, now=IN_SESSION)
    await screener._baseline_task
    assert len(reader.quote_calls) == 1  # connecting: polled

    made[0].deliver(IN_SESSION)
    at = IN_SESSION + timedelta(seconds=5)
    await run_sweep(db_session_factory, lambda: reader, screener=screener, now=at)
    # Streaming: no poll, only the minute's futures read for OI (2 stocks, 2 futures each); the
    # first poll also asked for the 2 indices.
    assert screener.status.feed == "streaming"
    assert [n for n, _ in reader.quote_calls] == [8, 4]
    await run_sweep(
        db_session_factory, lambda: reader, screener=screener, now=at + timedelta(seconds=5)
    )
    assert len(reader.quote_calls) == 2  # the next read is a minute later

    made[0].status.state = "reconnecting"
    await run_sweep(db_session_factory, lambda: reader, screener=screener, now=at)
    assert [n for n, _ in reader.quote_calls] == [8, 4, 8] and screener.status.feed == "polling"
    assert screener.status.state == "running"  # the same status words


@pytest.mark.parametrize("why", ["off", "closed", "expired"])
async def test_the_stream_is_closed_when_the_screener_stops_reading(
    tmp_path, streaming, monkeypatch, why
):
    monkeypatch.setattr(get_settings(), "screener_minute", "off" if why == "off" else "on")
    screener, made = _screener(tmp_path)
    await screener.ensure_feed(StreamingReader(_sessions()), IN_SESSION)
    now = IN_SESSION
    if why == "closed":
        now = datetime.combine(DAY, time(16, 0), tzinfo=IST)
    if why == "expired":
        expired = BrokerCredentials(
            api_key="k", access_token="t", token_expires_at="2026-12-04T00:30:00+00:00"
        )
        monkeypatch.setattr(
            "src.brokers.factory.configured_broker_fingerprint", _configured(expired)
        )
    await run_sweep(None, lambda: None, screener=screener, now=now)  # type: ignore[arg-type]
    assert made[0].stopped and screener.stream is None


async def test_the_close_closes_the_stream_and_records_how_the_bars_compared(tmp_path, streaming):
    screener, made = _screener(tmp_path)
    reader = StreamingReader(_sessions())
    await screener.ensure_feed(reader, IN_SESSION)
    tokens = reader.token_map()
    session = _sessions()["UPCO"][:4]
    for i, bar in enumerate(session):
        for second, price in ((1, bar.open), (20, bar.high), (50, bar.close)):  # the low missed
            screener.on_ticks(
                [_tick(tokens["UPCO"], price, 0)], minute(i) + timedelta(seconds=second)
            )
    screener.symbols["UPCO"].builder.close_through(minute(4) + timedelta(seconds=5))
    reader.official = {"UPCO": session}
    final = await run_close(
        FakeRedis(),
        lambda: reader,
        screener=screener,
        now=datetime.combine(DAY, time(15, 45), tzinfo=IST),
    )
    assert made[0].stopped
    check = final["bar_check"]
    assert check["samples"] == {"polling": 0, "streaming": 12}
    assert check["minutes"] == 3  # the first minute is never emitted
    assert check["high_exact_share"] == 1.0
    lows = [b for b in session[1:] if min(b.open, b.close) > b.low]
    assert check["low_exact_share"] == round(1 - len(lows) / 3, 4)
    expected_max = max((min(b.open, b.close) - b.low) / b.close * 100 for b in session[1:])
    assert check["low_gap_pct_max"] == pytest.approx(round(expected_max, 4))


# -- futures OI while streaming (O5 unverified: the minute's futures read keeps it) --

OI_AT_10 = 1_045_000.0  # the fake reader's OI per future at 10:00 (session minute 45)


async def test_while_streaming_the_futures_oi_is_read_once_a_minute(tmp_path, streaming):
    screener, _ = _screener(tmp_path)
    reader = StreamingReader(_sessions())
    reader.now = IN_SESSION
    await screener.read_futures_oi(reader, IN_SESSION)
    futures = sum(len(_futures(s)) for s in _sessions())
    assert [n for n, _ in reader.quote_calls] == [futures]  # futures only, no stock
    assert screener.symbols["UPCO"].oi_now == 2 * OI_AT_10
    assert screener.samples == {"polling": 0, "streaming": 0}  # OI only, no price sample
    await screener.read_futures_oi(reader, IN_SESSION + timedelta(seconds=OI_READ_SECONDS - 1))
    assert len(reader.quote_calls) == 1
    await screener.read_futures_oi(reader, IN_SESSION + timedelta(seconds=OI_READ_SECONDS))
    assert len(reader.quote_calls) == 2


async def test_a_tick_with_oi_and_the_minutes_read_are_added_as_near_plus_next(tmp_path, streaming):
    """Whichever spoke last counts for each future: ticks if full mode carries OI, the read if
    not, or both."""
    screener, _ = _screener(tmp_path)
    reader = StreamingReader(_sessions())
    reader.now = IN_SESSION
    await screener.ensure_feed(reader, IN_SESSION)
    near, _ = _futures("UPCO")
    await screener.read_futures_oi(reader, IN_SESSION)
    screener.on_ticks([_tick(reader.token_map()[near], 101.0, oi=1_100_000)], IN_SESSION)
    assert screener.symbols["UPCO"].oi_now == 1_100_000 + OI_AT_10


async def test_a_failed_futures_read_leaves_the_stream_and_is_tried_a_minute_later(
    tmp_path, streaming
):
    class Failing(StreamingReader):
        async def get_quotes(self, symbols: Any, *, batch_size: int = 250) -> Any:
            self.quote_calls.append((len(symbols), batch_size))
            raise RuntimeError("broker busy")

    screener, _ = _screener(tmp_path)
    reader = Failing(_sessions())
    await screener.read_futures_oi(reader, IN_SESSION)
    assert screener.symbols["UPCO"].oi_now is None
    await screener.read_futures_oi(reader, IN_SESSION + timedelta(seconds=5))
    assert len(reader.quote_calls) == 1
    await screener.read_futures_oi(reader, IN_SESSION + timedelta(seconds=OI_READ_SECONDS))
    assert len(reader.quote_calls) == 2


async def test_the_polls_futures_oi_carries_over_when_the_stream_takes_over(tmp_path, streaming):
    screener, _ = _screener(tmp_path)
    reader = StreamingReader(_sessions())
    reader.now = IN_SESSION
    await screener.sweep(reader, IN_SESSION)
    assert screener.symbols["UPCO"].oi_now == 2 * OI_AT_10
    await screener.ensure_feed(reader, IN_SESSION)
    _, nxt = _futures("UPCO")
    screener.on_ticks([_tick(reader.token_map()[nxt], 101.5, oi=900_000)], IN_SESSION)
    assert screener.symbols["UPCO"].oi_now == OI_AT_10 + 900_000
