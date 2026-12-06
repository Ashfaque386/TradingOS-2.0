"""E2E test fixture: one screened session of six made-up stocks, for e2e/screener.spec.ts.

FIXTURE DATA, for a test database and a test data lake only. The six stocks do not exist: their
symbols all start with E2E, their names say "fixture", and their candles are drawn from fixed
formulas below (a clean rise, a clean fall, a sideways chop, a rise with no daily history). Nothing
here is presented as live: the board it leaves behind is a past session's *final* board, which the
API reports with `live: false`, and the pages label as "not live".

What it does, through the Screener's own code rather than a hand-written board:

1. Lists the six stocks in `fo_underlyings` (the Screener's universe and the chart's 404 check).
2. Runs `MinuteScreener.close_session` for the last weekday before today with a reader that hands
   back the fixture candles. That is the after-the-close path the service itself takes: the final
   board is ranked by the real detectors and score, appended to the snapshot file, and the session
   kept for the chart (data_lake/screener/...).

`--remove` takes all of it away again: the six rows, and that day's snapshot and session files when
they hold only fixture stocks. The spec removes it after itself, so the fixture never lingers for a
real screener (or the F&O universe spec) to meet.

Refuses to run unless TRADINGOS_E2E_SEED=1 (the caller says DATABASE_URL is a test database).

Usage:
    TRADINGOS_E2E_SEED=1 python scripts/seed_e2e_screener.py
    TRADINGOS_E2E_SEED=1 python scripts/seed_e2e_screener.py --remove
"""

import argparse
import asyncio
import json
import math
import os
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select

from src.brokers.base import Candle
from src.core.db import get_session_factory
from src.engine.screener.analyze import Baselines
from src.engine.screener.levels import Reference
from src.models.fo_underlying import FoUnderlying
from src.orchestration.screener_minute import Member, MinuteScreener, ScreenerStore, default_store

IST = ZoneInfo("Asia/Kolkata")
SOURCE = "e2e fixture (backend/scripts/seed_e2e_screener.py), not market data"
SESSION_MINUTES = 375  # 09:15 to 15:29
ALLOW_ENV = "TRADINGOS_E2E_SEED"  # the same switch as scripts/seed_e2e_users.py


def require_explicit_permission() -> None:
    if os.environ.get(ALLOW_ENV) != "1":
        raise SystemExit(
            f"refusing to write the Screener fixture: set {ALLOW_ENV}=1 if DATABASE_URL and "
            "DATA_LAKE_PATH are a test database and lake. Never run this against a real deployment."
        )


@dataclass(frozen=True)
class FixtureStock:
    symbol: str
    sector: str | None
    shape: str  # rise, rise_slow, fall, fall_slow, chop, chop_drift, rise_no_history
    base: float


STOCKS = (
    FixtureStock("E2EUPA", "E2E Fixture Sector One", "rise", 1000.0),
    FixtureStock("E2EUPB", "E2E Fixture Sector One", "rise_slow", 500.0),
    FixtureStock("E2EDNA", "E2E Fixture Sector Two", "fall", 800.0),
    FixtureStock("E2EDNB", "E2E Fixture Sector Two", "fall_slow", 300.0),
    FixtureStock("E2ECHOP", "E2E Fixture Sector One", "chop", 200.0),
    # A slight rise under a wide wave: a direction, but an efficiency ratio far below 0.30, so the
    # chop gate gives "choppy". No sector, so the sector figures are unchanged.
    FixtureStock("E2EWAVE", None, "chop_drift", 400.0),
    FixtureStock("E2ENOHIST", None, "rise_no_history", 150.0),
)
SYMBOLS = {s.symbol for s in STOCKS}


def _price(stock: FixtureStock, minute: int) -> float:
    """The close at `minute` (0 = 09:15): a drift plus a wave, so swings and breaks form."""
    drift = {"rise": 0.00015, "rise_slow": 0.0001, "fall": -0.00015, "fall_slow": -0.0001,
             "chop": 0.0, "chop_drift": 0.00003,
             "rise_no_history": 0.00015}[stock.shape]  # fmt: skip
    # The wave is steeper than the drift, so the price turns and leaves swings to break.
    wave = 0.004 if stock.shape in ("chop", "chop_drift") else 0.002
    return stock.base * (1 + drift * minute + wave * math.sin(2 * math.pi * minute / 30))


def fixture_candles(stock: FixtureStock, day: date) -> list[Candle]:
    start = datetime.combine(day, time(9, 15), IST)
    candles = []
    previous = _price(stock, 0)
    for minute in range(SESSION_MINUTES):
        close = _price(stock, minute)
        wick = stock.base * 0.0003
        candles.append(
            Candle(
                timestamp=start + timedelta(minutes=minute),
                open=round(previous, 2),
                high=round(max(previous, close) + wick, 2),
                low=round(min(previous, close) - wick, 2),
                close=round(close, 2),
                volume=1000 + 10 * minute,
            )
        )
        previous = close
    return candles


def fixture_baselines(stock: FixtureStock) -> Baselines:
    """A daily ATR and the previous day's levels, so momentum and volatility can be computed; no
    volume curve or OI history (a fixture has no 20 past sessions), so those two are named missing.
    The stock without history has none of it, and its score is "insufficient data"."""
    if stock.shape == "rise_no_history":
        return Baselines()
    prev_close = stock.base * 0.998
    return Baselines(
        daily_atr=stock.base * 0.04,
        prev_close=prev_close,
        reference=Reference(
            prev_high=stock.base * 1.006,
            prev_low=stock.base * 0.99,
            prev_close=prev_close,
            prev_week_high=stock.base * 1.03,
            prev_week_low=stock.base * 0.97,
        ),
    )


class FixtureReader:
    """The QuoteReader `close_session` reads: the fixture candles, nothing else."""

    def __init__(self, day: date):
        self.day = day

    async def get_quotes(self, symbols: list[str]) -> dict[str, object]:
        return {}

    async def get_historical_candles(
        self, symbol: str, interval: str, start: date, end: date
    ) -> list[Candle]:
        stock = next(s for s in STOCKS if s.symbol == symbol)
        return fixture_candles(stock, self.day)

    async def get_futures_contracts(self, underlying: str) -> list[object]:
        return []


def fixture_day(today: date | None = None) -> date:
    """The last weekday before today (IST)."""
    day = (today or datetime.now(IST).date()) - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _only_fixture(payload: dict[str, object]) -> bool:
    symbols: set[str] = set()
    for key in ("bars", "off_board"):
        value = payload.get(key)
        if isinstance(value, dict):
            symbols |= set(value)
    for key in ("bullish", "bearish"):
        value = payload.get(key)
        if isinstance(value, list):
            symbols |= {row["symbol"] for row in value if isinstance(row, dict)}
    return bool(symbols) and symbols <= SYMBOLS


def remove_files(store: ScreenerStore, day: date) -> list[str]:
    removed = []
    session = store.root / "sessions" / f"{day.isoformat()}.json"
    snapshots = store.root / "snapshots" / f"{day:%Y}" / f"{day:%m}" / f"{day:%d}.ndjson"
    if session.is_file() and _only_fixture(json.loads(session.read_text(encoding="utf-8"))):
        session.unlink()
        removed.append(str(session))
    if snapshots.is_file():
        lines = snapshots.read_text(encoding="utf-8").strip().splitlines()
        if lines and all(_only_fixture(json.loads(line)) for line in lines):
            snapshots.unlink()
            removed.append(str(snapshots))
    return removed


async def seed(remove: bool) -> None:
    require_explicit_permission()
    day = fixture_day()
    store = default_store()
    session_factory = get_session_factory()
    async with session_factory() as db:
        await db.execute(delete(FoUnderlying).where(FoUnderlying.symbol.in_(SYMBOLS)))
        if not remove:
            for stock in STOCKS:
                db.add(
                    FoUnderlying(
                        symbol=stock.symbol,
                        kind="stock",
                        name=f"{stock.symbol} (e2e fixture, not a real company)",
                        sector=stock.sector,
                        sector_source=SOURCE if stock.sector else None,
                        listed=True,
                        list_source=SOURCE,
                        first_seen=day,
                        last_seen=day,
                    )
                )
        await db.commit()
        # Read back, so a typo in the rows above fails here rather than in the browser.
        listed = (
            await db.execute(select(FoUnderlying.symbol).where(FoUnderlying.symbol.in_(SYMBOLS)))
        ).scalars()
        count = len(list(listed))

    if remove:
        for path in remove_files(store, day):
            print(f"removed={path}")
        print(f"rows={count}")
        return

    remove_files(store, day)  # a rerun starts from a clean day
    screener = MinuteScreener(store)
    screener.start_day(day, [Member(s.symbol, s.sector, ()) for s in STOCKS])
    for stock in STOCKS:
        screener.symbols[stock.symbol].baselines = fixture_baselines(stock)
    screener.status.baselines_ready = True
    closed_at = datetime.combine(day, time(15, 31), IST).astimezone(UTC)
    final = await screener.close_session(FixtureReader(day), day, closed_at)

    print(f"day={day.isoformat()}")
    print(f"rows={count}")
    print("bullish=" + ",".join(r["symbol"] for r in final["bullish"]))
    print("bearish=" + ",".join(r["symbol"] for r in final["bearish"]))
    print("off=" + ",".join(f"{s}:{reason}" for s, reason in sorted(final["off_board"].items())))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--remove", action="store_true", help="take the fixture away again")
    asyncio.run(seed(parser.parse_args().remove))


if __name__ == "__main__":
    main()
