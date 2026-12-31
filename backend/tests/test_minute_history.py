"""The years of one-minute prices (src.data.minute_history) and the job that fetches them."""

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from src.brokers.base import BrokerAuthError, Candle, InstrumentNotFoundError
from src.data import minute_history as mh
from src.data.backup import _backed_up_files
from src.engine.paper_trading.market_hours import IST
from src.orchestration import minute_history_job as job

LAST = date(2026, 12, 31)


class Broker:
    """A session of three minutes every day, at 100 rupees and a paisa more each day."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, date, date]] = []
        self.scale = 1.0
        self.fails: dict[str, Exception] = {}

    async def get_historical_candles(
        self, symbol: str, interval: Any, start: date, end: date
    ) -> list[Candle]:
        assert interval == "minute"
        self.asked.append((symbol, start, end))
        if symbol in self.fails:
            raise self.fails[symbol]
        out = []
        for n in range((end - start).days + 1):
            day = start + timedelta(days=n)
            price = round((100 + (day - date(2020, 1, 1)).days / 100) * self.scale, 2)
            for minute in (-1, 0, 1, 374, 375):
                at = datetime(day.year, day.month, day.day, 9, 15, tzinfo=IST)
                at += timedelta(minutes=minute)
                out.append(Candle(at, price, price + 1, price - 1, price, 50.0))
        return out


async def test_it_keeps_the_regular_session_and_goes_on_from_there(tmp_path: Path) -> None:
    broker = Broker()
    done = await mh.update(broker, tmp_path, ["NIFTY", "M&M"], LAST, years=1)
    assert done.done and sorted(done.updated) == ["M&M", "NIFTY"]
    kept = mh.read(tmp_path, "M&M")
    assert set(kept["minute"]) == {0, 1, 374}
    assert kept["day"].nunique() == 366 and kept["day"].is_monotonic_increasing
    assert int(kept["close"].iloc[-1]) == round((100 + (LAST - date(2020, 1, 1)).days / 100) * 100)
    assert (await mh.update(broker, tmp_path, ["NIFTY", "M&M"], LAST, years=1)).updated == []

    broker.asked.clear()
    after = LAST + timedelta(days=3)
    done = await mh.update(broker, tmp_path, ["NIFTY"], after, years=1)
    assert broker.asked == [("NIFTY", LAST, LAST), ("NIFTY", LAST + timedelta(days=1), after)]
    assert mh.read(tmp_path, "NIFTY")["day"].nunique() == 369
    assert mh.standing(tmp_path, ["NIFTY", "M&M"], after, 1)["complete"] == 1
    assert mh.ready(tmp_path, ["NIFTY", "M&M", "NEW"], after, 1) == ["NIFTY", "M&M"]


async def test_a_split_fetches_the_symbol_again_from_the_start(tmp_path: Path) -> None:
    broker = Broker()
    await mh.update(broker, tmp_path, ["TCS"], LAST, years=1)
    broker.scale = 0.5
    await mh.update(broker, tmp_path, ["TCS"], LAST + timedelta(days=1), years=1)
    kept = mh.read(tmp_path, "TCS")
    assert kept["close"].max() < 7000 and kept["day"].nunique() == 366


async def test_more_years_are_fetched_from_the_start(tmp_path: Path) -> None:
    broker = Broker()
    await mh.update(broker, tmp_path, ["TCS"], LAST, years=1)
    assert mh.ready(tmp_path, ["TCS"], LAST, 2) == []
    await mh.update(broker, tmp_path, ["TCS"], LAST, years=2)
    assert mh.read(tmp_path, "TCS")["day"].nunique() == 731


async def test_it_stops_when_told_and_keeps_what_it_has(tmp_path: Path) -> None:
    broker = Broker()
    words = iter([None, None, None, "the study started"])
    done = await mh.update(
        broker, tmp_path, ["NIFTY"], LAST, years=3, stop=lambda: next(words, "over")
    )
    assert done.stopped == "the study started" and not done.done
    had = mh.read(tmp_path, "NIFTY")["day"].nunique()
    assert had == 2 * (mh.CHUNK_DAYS + 1)
    broker.asked.clear()
    assert (await mh.update(broker, tmp_path, ["NIFTY"], LAST, years=3)).done
    assert broker.asked[0][1] > mh.first_wanted(LAST, 3) + timedelta(days=mh.CHUNK_DAYS)


async def test_an_unknown_name_is_passed_over_and_a_silent_broker_is_not_asked_on(
    tmp_path: Path,
) -> None:
    broker = Broker()
    broker.fails = {"OLD": InstrumentNotFoundError("zerodha", "OLD")}
    done = await mh.update(broker, tmp_path, ["OLD", "TCS"], LAST, years=1)
    assert done.done and set(done.failed) == {"OLD"} and done.updated == ["TCS"]

    broker.fails = {s: ConnectionError("no route") for s in "ABCDE"}
    done = await mh.update(broker, tmp_path, list("ABCDE"), LAST, years=1)
    assert done.stopped == "the broker did not answer 3 times in a row" and len(done.failed) == 3

    broker.fails = {"A": BrokerAuthError(403)}
    done = await mh.update(broker, tmp_path, ["A", "B"], LAST, years=1)
    assert done.stopped == "the broker is not signed in" and not done.updated


async def test_a_full_disk_is_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mh, "LEAST_FREE_BYTES", 10**18)
    broker = Broker()
    done = await mh.update(broker, tmp_path, ["TCS"], LAST, years=1)
    assert done.stopped == "under 5 GB of disk is free" and not broker.asked


def test_a_symbol_never_leaves_its_folder(tmp_path: Path) -> None:
    for name in ("../x", "a/b", "", ".", "a\\b"):
        with pytest.raises(ValueError, match="not a symbol"):
            mh.read(tmp_path, name)


async def test_the_nightly_backup_leaves_it_out(tmp_path: Path) -> None:
    await mh.update(Broker(), tmp_path, ["TCS"], LAST, years=1)
    other = tmp_path / "daily" / "symbol=TCS"
    other.mkdir(parents=True)
    (other / "a.parquet").write_bytes(b"x")
    assert _backed_up_files(tmp_path) == [other / "a.parquet"]


def test_the_last_finished_session() -> None:
    def at(day: int, hour: int) -> date:
        return mh.last_finished_session(datetime(2026, 12, day, hour, tzinfo=IST))

    assert at(31, 12) == date(2026, 12, 30) and at(31, 16) == LAST
    assert at(27, 12) == date(2026, 12, 24)  # a Sunday, after Christmas Day


# ---------------------------------------------------------------- when it may run


@pytest.fixture
def evening(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from src.orchestrator import research

    state: dict[str, Any] = {"due": False, "busy": False}

    async def due(*_: Any) -> bool:
        return bool(state["due"])

    monkeypatch.setattr(research, "due", due)
    monkeypatch.setattr(research, "busy", lambda: state["busy"])
    return state


async def test_it_waits_for_the_evening_and_for_the_study(evening: dict[str, Any]) -> None:
    async def why(day: int, hour: int) -> str | None:
        return await job.why_not_now(None, datetime(2026, 12, day, hour, tzinfo=IST))  # type: ignore[arg-type]

    assert await why(31, 11) == "trading days are kept for trading until 7 PM"
    assert await why(31, 20) is None and await why(31, 3) is None
    assert await why(27, 11) is None  # a Sunday
    evening["due"] = True
    assert await why(31, 20) == "the day's study runs first"
    evening["busy"] = True
    assert await why(31, 20) == "a study, a backtest or a rule test is running"


async def test_the_job_fetches_and_says_how_far_it_is(
    tmp_path: Path, evening: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.core.config import get_settings

    monkeypatch.setattr(get_settings(), "data_lake_path", str(tmp_path))
    monkeypatch.setattr(get_settings(), "minute_history_years", 1)

    async def names(_: Any) -> list[str]:
        return ["NIFTY", "TCS"]

    monkeypatch.setattr(job, "symbols", names)
    now = datetime(2026, 12, 31, 21, tzinfo=IST)
    factory: Any = None
    done = await job.run_minute_history_job(factory, reader=Broker(), now=now)
    assert done is not None and done.done
    said = await job.status(factory, now)
    assert (said["complete"], said["wanted"], said["through"]) == (2, 2, "2026-12-31")
    assert said["note"] is None and said["running"] is False
    assert await job.run_minute_history_job(factory, reader=Broker(), now=now) is None

    monkeypatch.setattr(get_settings(), "minute_history_years", 0)
    assert await job.run_minute_history_job(factory, reader=Broker(), now=now) is None
    assert (await job.status(factory, now))["note"].startswith("it is switched off")
