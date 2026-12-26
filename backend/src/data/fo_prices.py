"""NSE's own end-of-day prices for every future and option, kept a file a day in the data lake
(`<data lake>/fo_prices/<day>.parquet`).

NSE publishes one zipped CSV after each session (its F&O "bhavcopy") with every contract's close,
volume, open interest and lot size, and the underlying's price. Two readers need it:

- **what fits the money** (src.orchestrator.fit): which futures and option spreads one lot of can
  be had within the operator's limits, worked out on real strikes, lots and prices;
- **a replayed day** (src.orchestrator.instruments): its options are priced at the volatility the
  market's own closes of the session before imply, on the strikes that were listed, instead of the
  stock's past volatility on a made-up grid. Always the session *before*: a replay must not see
  its own day's close.

They are closing prices: real, but one a day and without the gap between what buyers bid and
sellers ask. What a trade pays to cross that gap is an operating value
(`orchestrator_option_slippage_pct`), and a replayed option still says it is modelled.

Past days stay published, so the days the Screener has recorded are fetched too, a few at a time.
Nothing here trades, and nothing is made up: a day NSE does not have is a day without a file.
"""

from __future__ import annotations

import asyncio
import csv
import io
import os
import zipfile
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pandas as pd
import structlog

from src.data.nse_lists import USER_AGENT

logger = structlog.get_logger(__name__)

SUBDIR = "fo_prices"
SOURCE = "NSE's end-of-day futures and options file"
URL = (
    "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{day:%Y%m%d}_F_0000.csv.zip"
)
KINDS = {"STF": "future", "IDF": "future", "STO": "option", "IDO": "option"}
INDEX_KINDS = ("IDF", "IDO")
COLUMNS = (
    "symbol", "is_index", "kind", "expiry", "strike", "option_type",
    "close", "volume", "open_interest", "lot", "spot",
)  # fmt: skip
MAX_CSV_BYTES = 60_000_000  # today's is 8 MB; a much bigger one is not this file
MIN_ROWS = 1_000  # a full day has over 40,000
KEEP_EXPIRIES_DAYS = 100  # later contracts are never traded here
STALE_DAYS = 7  # closes older than this say nothing about today
PAUSE_SECONDS = 1.0  # between two files, so NSE is not hurried


class FoPricesError(ValueError):
    """NSE's answer was not that day's file; the message says how."""


class NotPublished(FoPricesError):
    """NSE has no file for the day (a holiday, or not out yet)."""


# ---------------------------------------------------------------- the file


def parse(text: str, day: date) -> pd.DataFrame:
    """The day's contracts that somebody traded or holds, up to `KEEP_EXPIRIES_DAYS` ahead."""
    reader = csv.DictReader(io.StringIO(text))
    needed = {
        "TradDt", "FinInstrmTp", "TckrSymb", "XpryDt", "StrkPric", "OptnTp", "ClsPric",
        "TtlTradgVol", "OpnIntrst", "NewBrdLotQty", "UndrlygPric",
    }  # fmt: skip
    if missing := needed - set(reader.fieldnames or ()):
        raise FoPricesError(f"the file has no {', '.join(sorted(missing))} column")
    last = day + timedelta(days=KEEP_EXPIRIES_DAYS)
    rows: list[tuple[Any, ...]] = []
    seen = 0
    for r in reader:
        kind = KINDS.get(r["FinInstrmTp"])
        if kind is None:
            continue
        if r["TradDt"] != day.isoformat():
            raise FoPricesError(f"the file is for {r['TradDt'][:20]}, not {day}")
        seen += 1
        try:
            expiry = date.fromisoformat(r["XpryDt"])
            close, spot = float(r["ClsPric"]), float(r["UndrlygPric"])
            volume, held = int(float(r["TtlTradgVol"])), int(float(r["OpnIntrst"]))
            lot = int(float(r["NewBrdLotQty"]))
            strike = float(r["StrkPric"] or 0) if kind == "option" else 0.0
        except ValueError as exc:
            raise FoPricesError(f"a row could not be read: {str(exc)[:80]}") from exc
        side = r["OptnTp"] if kind == "option" else ""
        if kind == "option" and (side not in ("CE", "PE") or strike <= 0):
            continue
        if not day <= expiry <= last or lot < 1 or min(close, spot) <= 0 or not (volume or held):
            continue
        index = r["FinInstrmTp"] in INDEX_KINDS
        rows.append(
            (r["TckrSymb"], index, kind, expiry, strike, side, close, volume, held, lot, spot)
        )
    if seen < MIN_ROWS:
        raise FoPricesError(f"the file has only {seen} contracts")
    return pd.DataFrame(rows, columns=list(COLUMNS))


def unzip(content: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            members = archive.infolist()
            if len(members) != 1 or not members[0].filename.lower().endswith(".csv"):
                raise FoPricesError("the download does not hold one CSV file")
            if members[0].file_size > MAX_CSV_BYTES:
                raise FoPricesError("the file is far larger than a day's prices")
            return archive.read(members[0]).decode("utf-8")
    except (zipfile.BadZipFile, UnicodeDecodeError) as exc:
        raise FoPricesError("the download is not a zip of text") from exc


async def fetch(day: date, transport: httpx.AsyncBaseTransport | None = None) -> pd.DataFrame:
    async with httpx.AsyncClient(
        transport=transport, timeout=60.0, headers={"User-Agent": USER_AGENT}
    ) as client:
        response = await client.get(URL.format(day=day))
    if response.status_code == 404:
        raise NotPublished(f"NSE has no futures and options prices for {day}")
    if response.status_code != 200:
        raise FoPricesError(f"NSE answered {response.status_code} for {day}")
    return await asyncio.to_thread(lambda: parse(unzip(response.content), day))


# ---------------------------------------------------------------- kept days


def _path(root: Path, day: date) -> Path:
    return root / SUBDIR / f"{day.isoformat()}.parquet"


def store(root: Path, day: date, frame: pd.DataFrame) -> Path:
    """Written beside its place and moved in, so a reader never sees half a file."""
    path = _path(root, day)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    with duckdb.connect(":memory:") as con:
        con.register("frame", frame)
        con.sql("SELECT * FROM frame ORDER BY symbol, expiry, strike").write_parquet(
            str(part), compression="zstd"
        )
    os.replace(part, path)
    return path


def kept_days(root: Path) -> list[date]:
    """The days with a file, oldest first."""
    out = []
    for path in (root / SUBDIR).glob("*.parquet"):
        try:
            out.append(date.fromisoformat(path.stem))
        except ValueError:
            continue
    return sorted(out)


@dataclass(frozen=True, slots=True)
class Quote:
    close: float
    volume: int  # contracts traded that day; 0: the close is an older day's


@dataclass(slots=True)
class Underlying:
    """One stock's or index's contracts at a day's close."""

    symbol: str
    spot: float
    lot: int
    is_index: bool = False
    futures: dict[date, Quote] = field(default_factory=dict)
    options: dict[date, dict[tuple[str, float], Quote]] = field(default_factory=dict)

    def expiry_after(self, day: date, min_days: int, *, options: bool) -> date | None:
        """The soonest listed expiry with `min_days` to run (never `day` itself)."""
        listed = self.options if options else self.futures
        return min((e for e in listed if (e - day).days >= max(1, min_days)), default=None)

    def strikes(self, expiry: date) -> list[float]:
        return sorted({strike for _, strike in self.options.get(expiry, {})})


@dataclass(frozen=True, slots=True)
class DayPrices:
    day: date
    underlyings: dict[str, Underlying]


def load(root: Path, day: date) -> DayPrices | None:
    path = _path(root, day)
    return _load(str(path), path.stat().st_mtime_ns) if path.exists() else None


@lru_cache(maxsize=4)  # a study plays its days in order, and the app asks for the last one
def _load(path: str, _written: int) -> DayPrices:
    with duckdb.connect(":memory:") as con:
        rows = con.execute(
            f"SELECT {', '.join(COLUMNS)} FROM read_parquet(?)",  # noqa: S608  # nosec B608
            [path],
        ).fetchall()
    out: dict[str, Underlying] = {}
    for symbol, index, kind, expiry, strike, side, close, volume, _held, lot, spot in rows:
        u = out.setdefault(symbol, Underlying(symbol, float(spot), int(lot), bool(index)))
        when = expiry.date() if hasattr(expiry, "date") else expiry
        quote = Quote(float(close), int(volume))
        if kind == "future":
            u.futures[when] = quote
        else:
            u.options.setdefault(when, {})[(side, float(strike))] = quote
    return DayPrices(date.fromisoformat(Path(path).stem), out)


def written(root: Path, day: date) -> int:
    return _path(root, day).stat().st_mtime_ns


def day_before(root: Path, day: date) -> date | None:
    """The last kept session before `day`, unless it is too old to say anything about it."""
    known = [d for d in kept_days(root) if d < day and (day - d).days <= STALE_DAYS]
    return known[-1] if known else None


def before(root: Path, day: date) -> DayPrices | None:
    """The closes of the last kept session before `day`: what was known when it opened."""
    known = day_before(root, day)
    return load(root, known) if known else None


# ---------------------------------------------------------------- keeping up


Fetch = Callable[[date], Awaitable[pd.DataFrame]]


async def keep_up(
    root: Path,
    wanted: Iterable[date],
    *,
    fetch_day: Fetch = fetch,
    most: int = 100,
    pause: float = PAUSE_SECONDS,
) -> tuple[list[date], str | None]:
    """Fetches the wanted days that are not kept yet, newest first, at most `most` of them.
    Returns the days it added and why it stopped early, if it did. A day NSE does not have is
    passed over; any other refusal ends the run, and the next one goes on from there."""
    have = set(kept_days(root))
    added: list[date] = []
    for day in sorted(set(wanted) - have, reverse=True)[:most]:
        if added:
            await asyncio.sleep(pause)
        try:
            frame = await fetch_day(day)
        except NotPublished:
            continue
        except (FoPricesError, httpx.HTTPError) as exc:
            logger.warning("fo_prices.fetch_failed", day=str(day), reason=str(exc)[:200])
            return added, str(exc)[:200] or type(exc).__name__
        await asyncio.to_thread(store, root, day, frame)
        added.append(day)
    return added, None
