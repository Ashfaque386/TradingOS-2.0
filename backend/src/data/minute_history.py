"""Years of one-minute prices, kept to test trading rules on: the F&O stocks, NIFTY, BANKNIFTY and
India VIX, from the broker (`<data lake>/minute_history/<symbol>/<year>.parquet`).

The Screener keeps the last weeks of sessions, which say little: over 34 of them the index breakout
looked good, over six years it was no better than chance (1 January 2027). This is a separate store
that nothing in the trading day reads.

- **It resumes.** `index.json` says how far each symbol has come; a stop loses at most the year
  being read. `update` goes on until everything is up to the last session, `stop()` says to stop,
  or the broker no longer answers.
- **Splits and bonuses.** The broker's past prices are adjusted for them as of today, so a later
  split changes every earlier price. The last day kept is read again with the new ones: when its
  prices differ, the symbol is fetched again from the start.
- **Not backed up**: it can be fetched again (src.data.backup leaves it out).

Prices are whole paise, minutes count from 09:15 IST, and nothing is made up: a minute without a
trade is a minute without a row.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import duckdb
import numpy as np
import pandas as pd
import structlog

from src.brokers.base import BrokerAuthError, BrokerRequestError, Candle

if TYPE_CHECKING:
    from numpy.typing import NDArray

logger = structlog.get_logger(__name__)

SUBDIR = "minute_history"
INDEX_FILE = "index.json"
INDICES = ("NIFTY", "BANKNIFTY")
VIX = "INDIAVIX"
YEARS = 5
CHUNK_DAYS = 330  # what is read between two saves: six of the broker's requests
MINUTES = 375  # a regular session, 09:15 to 15:30
OPEN_MINUTE = 9 * 60 + 15
COLUMNS = ("day", "minute", "open", "high", "low", "close", "volume")
LEAST_FREE_BYTES = 5_000_000_000
SAME_PRICE = 0.002  # the last day read again: further apart than this is a split or a bonus
TOO_MANY_REQUESTS = 429
LONGER = timedelta(days=30)  # asked for more years than were fetched: by at least this much
MAX_FAILURES = 3  # symbols in a row the broker did not answer for: it is not answering
NEAR_DAYS = 10  # a test may start with prices this old: a night's new minutes can wait
EPOCH = date(1970, 1, 1)


class Reader(Protocol):
    async def get_historical_candles(
        self, symbol: str, interval: Any, start: date, end: date
    ) -> list[Candle]: ...


@dataclass
class Progress:
    """What a run did, and where everything stands."""

    wanted: int = 0
    complete: int = 0  # symbols whose prices reach the last session
    updated: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)  # symbol: why
    stopped: str | None = None  # why it ended before it was done

    @property
    def done(self) -> bool:
        return self.stopped is None and self.complete + len(self.failed) >= self.wanted


# ---------------------------------------------------------------- the files


def _folder(root: Path, symbol: str) -> Path:
    # a symbol is a name such as M&M or BAJAJ-AUTO; anything that is not one never becomes a path
    if not symbol or not all(c.isalnum() or c in "&-_" for c in symbol):
        raise ValueError(f"not a symbol: {symbol!r}")
    return root / SUBDIR / symbol


def read_index(root: Path) -> dict[str, dict[str, Any]]:
    try:
        found = json.loads((root / SUBDIR / INDEX_FILE).read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _write_index(root: Path, index: Mapping[str, Any]) -> None:
    path = root / SUBDIR / INDEX_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    part.write_text(json.dumps(index, indent=0, sort_keys=True), "utf-8")
    os.replace(part, path)


def to_frame(candles: Iterable[Candle]) -> pd.DataFrame:
    """The regular session's minutes as whole numbers: days since 1970, minutes since 09:15,
    paise, shares."""
    rows = []
    for c in candles:
        minute = c.timestamp.hour * 60 + c.timestamp.minute - OPEN_MINUTE
        if 0 <= minute < MINUTES:
            day = (c.timestamp.date() - EPOCH).days
            paise = (round(x * 100) for x in (c.open, c.high, c.low, c.close))
            rows.append((day, minute, *paise, int(c.volume or 0)))
    frame = pd.DataFrame(rows, columns=list(COLUMNS))
    kinds = {"day": "int32", "minute": "int16", "volume": "int64"}
    return frame.astype({c: kinds.get(c, "int32") for c in COLUMNS})


def _year(day: int) -> int:
    return (EPOCH + timedelta(days=int(day))).year


def _load(paths: Sequence[Path]) -> pd.DataFrame:
    con = duckdb.connect(":memory:")
    try:
        return con.execute(
            "SELECT * FROM read_parquet(?) ORDER BY day, minute", [[str(p) for p in paths]]
        ).df()
    finally:
        con.close()


def _save(path: Path, frame: pd.DataFrame) -> None:
    part = path.with_suffix(".part")
    con = duckdb.connect(":memory:")
    try:
        con.register("minutes", frame)
        con.execute("COPY minutes TO ? (FORMAT PARQUET, COMPRESSION ZSTD)", [str(part)])
    finally:
        con.close()
    os.replace(part, path)


def write(root: Path, symbol: str, frame: pd.DataFrame, first: date, last: date) -> None:
    """`frame` in place of everything kept for `first` to `last`."""
    folder = _folder(root, symbol)
    folder.mkdir(parents=True, exist_ok=True)
    lo, hi = (first - EPOCH).days, (last - EPOCH).days
    years = frame["day"].map(_year) if len(frame) else pd.Series(dtype="int64")
    for year in range(first.year, last.year + 1):
        path = folder / f"{year}.parquet"
        mine = frame[years == year] if len(frame) else frame
        if path.is_file():
            kept = _load([path])
            kept = kept[(kept["day"] < lo) | (kept["day"] > hi)]
            mine = pd.concat([kept, mine], ignore_index=True)
        if not len(mine):
            continue
        mine = mine.sort_values(["day", "minute"]).drop_duplicates(["day", "minute"], keep="last")
        _save(path, mine)


def read(root: Path, symbol: str) -> pd.DataFrame:
    """Every minute kept for a symbol, oldest first; empty when there is none."""
    paths = sorted(_folder(root, symbol).glob("*.parquet"))
    if not paths:
        return pd.DataFrame({c: pd.Series(dtype="int64") for c in COLUMNS})
    return _load(paths)


def _forget(root: Path, symbol: str) -> None:
    for path in _folder(root, symbol).glob("*.parquet"):
        path.unlink()


def _closes(frame: pd.DataFrame, day: date) -> NDArray[np.int64]:
    mine = frame[frame["day"] == (day - EPOCH).days].sort_values("minute")
    return np.asarray(mine["close"], dtype=np.int64)


# ---------------------------------------------------------------- the download


def first_wanted(last_session: date, years: int) -> date:
    return last_session - timedelta(days=round(365.25 * years))


def _is_whole(entry: Mapping[str, Any], last_session: date, start: date) -> bool:
    return (
        date.fromisoformat(entry["last"]) >= last_session
        and date.fromisoformat(entry["from"]) <= start + LONGER
    )


def standing(
    root: Path, symbols: Sequence[str], last_session: date, years: int = YEARS
) -> dict[str, Any]:
    """How far the history has come, for the page."""
    index = read_index(root)
    start = first_wanted(last_session, years)
    mine = {s: index[s] for s in symbols if s in index}
    whole = [s for s, e in mine.items() if _is_whole(e, last_session, start)]
    lasts = [e["last"] for e in mine.values()]
    return {
        "wanted": len(symbols),
        "started": len(mine),
        "complete": len(whole),
        "last_session": last_session.isoformat(),
        "through": max(lasts) if lasts else None,
        "years": years,
        "days": max((int(e.get("days") or 0) for e in mine.values()), default=0),
    }


def ready(root: Path, symbols: Sequence[str], last_session: date, years: int = YEARS) -> list[str]:
    """The symbols whose every wanted year is here, up to about now: what a test may play."""
    index = read_index(root)
    near = last_session - timedelta(days=NEAR_DAYS)
    start = first_wanted(last_session, years) + timedelta(days=NEAR_DAYS)
    return [
        s
        for s in symbols
        if (e := index.get(s)) is not None
        and date.fromisoformat(e["last"]) >= near
        and date.fromisoformat(e["from"]) <= start
    ]


async def _one(
    reader: Reader,
    root: Path,
    symbol: str,
    start: date,
    last_session: date,
    index: dict[str, dict[str, Any]],
    stop: Callable[[], str | None],
) -> str | None:
    """A symbol up to `last_session`; why it stopped early, or None."""
    entry = index.get(symbol)
    if entry is not None and date.fromisoformat(entry["from"]) > start + LONGER:
        entry = None  # more years are wanted than were asked for: from the start
    if entry is not None:
        # the last day kept, again: another price means everything before it was adjusted since
        last = date.fromisoformat(entry["last"])
        again = to_frame(await reader.get_historical_candles(symbol, "minute", last, last))
        kept = _closes(await asyncio.to_thread(read, root, symbol), last)
        now = _closes(again, last)
        if len(now) and len(kept) and abs(int(now[-1]) / int(kept[-1]) - 1) > SAME_PRICE:
            logger.info(
                "minute_history.adjusted", symbol=symbol, was=int(kept[-1]), now=int(now[-1])
            )
            entry = None
    if entry is None:
        cursor, days = start, 0
        if index.pop(symbol, None) is not None:  # nothing of the old prices may stay beside the new
            await asyncio.to_thread(_write_index, root, index)
        await asyncio.to_thread(_forget, root, symbol)
    else:
        cursor = date.fromisoformat(entry["last"]) + timedelta(days=1)
        days = int(entry.get("days") or 0)
    while cursor <= last_session:
        if (why := stop()) is not None:
            return why
        end = min(last_session, cursor + timedelta(days=CHUNK_DAYS))
        candles = await reader.get_historical_candles(symbol, "minute", cursor, end)
        frame = await asyncio.to_thread(to_frame, candles)
        await asyncio.to_thread(write, root, symbol, frame, cursor, end)
        days += int(frame["day"].nunique())
        index[symbol] = {"from": start.isoformat(), "last": end.isoformat(), "days": days}
        await asyncio.to_thread(_write_index, root, index)
        cursor = end + timedelta(days=1)
    return None


async def update(
    reader: Reader,
    root: Path,
    symbols: Sequence[str],
    last_session: date,
    *,
    years: int = YEARS,
    stop: Callable[[], str | None] = lambda: None,
) -> Progress:
    """Every symbol up to `last_session`, the ones furthest behind last, so a day's new minutes are
    kept before a new name's years. Never raises for the broker's answers."""
    index = await asyncio.to_thread(read_index, root)
    start = first_wanted(last_session, years)
    out = Progress(wanted=len(symbols))
    root.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(root).free < LEAST_FREE_BYTES:
        out.stopped = "under 5 GB of disk is free"
        return out
    in_a_row = 0
    for symbol in sorted(symbols, key=lambda s: (index.get(s) or {}).get("last", ""), reverse=True):
        entry = index.get(symbol)
        if entry is not None and _is_whole(entry, last_session, start):
            out.complete += 1
            continue
        if (why := stop()) is not None:
            out.stopped = why
            break
        try:
            why = await _one(reader, root, symbol, start, last_session, index, stop)
        except BrokerAuthError:
            out.stopped = "the broker is not signed in"
            break
        except Exception as exc:  # noqa: BLE001 - kept with the symbol, and tried again next time
            out.failed[symbol] = str(exc)[:200]
            too_many = isinstance(exc, BrokerRequestError) and exc.status_code == TOO_MANY_REQUESTS
            if isinstance(exc, BrokerRequestError | ValueError) and not too_many:
                continue  # this symbol only: the next may do
            in_a_row += 1
            if in_a_row >= MAX_FAILURES:
                out.stopped = f"the broker did not answer {MAX_FAILURES} times in a row"
                break
            continue
        in_a_row = 0
        if why is not None:
            out.stopped = why
            break
        out.updated.append(symbol)
        out.complete += 1
    return out


def last_finished_session(now: datetime) -> date:
    """The last session whose every minute the broker has, by `now` (IST)."""
    from src.data.nse_calendar import is_nse_trading_day, previous_nse_trading_day

    today = now.date()
    if is_nse_trading_day(today) and (now.hour, now.minute) >= (16, 0):
        return today
    return previous_nse_trading_day(today)
