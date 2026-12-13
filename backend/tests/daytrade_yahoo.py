"""Reads the Yahoo chart files day-trader-skill's tests are built on, for the parity tests only.

The app never reads Yahoo: its bars come from the brokers and the Screener's store. These
fixtures (MIT, (c) 2026 Jake Schincariol, from github.com/Jakeschincariol/day-trader-skill) are
here so the port can be checked against the original's published numbers.
"""

from __future__ import annotations

import gzip
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from src.engine.daytrade.market import Bar

FIXTURES = Path(__file__).parent / "fixtures" / "day_trader_skill"
NEW_YORK = ZoneInfo("America/New_York")


def read_chart(name: str) -> dict[str, Any]:
    path = FIXTURES / name
    opener = gzip.open if name.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as fh:  # type: ignore[operator]
        doc: dict[str, Any] = json.load(fh)
    return doc


def new_york(text: str) -> datetime:
    """'2026-10-19 10:50' (New York) -> naive New York time."""
    return datetime.fromisoformat(text)


def spark_closes(doc: dict[str, Any], now: datetime) -> dict[str, list[float]]:
    """{symbol: complete daily closes, oldest first} from a Yahoo spark answer, read at `now`
    (New York): today's bar counts only once the 16:00 close has passed."""
    out: dict[str, list[float]] = {}
    for r in doc["spark"]["result"]:
        resp = r["response"][0]
        by_day: dict[Any, float] = {}
        closes = resp["indicators"]["quote"][0]["close"]
        for ts, c in zip(resp["timestamp"], closes, strict=True):
            if c is None:
                continue
            d = datetime.fromtimestamp(int(ts), UTC).astimezone(NEW_YORK).date()
            if d > now.date() or (d == now.date() and now.hour < 16):
                continue
            by_day[d] = float(c)
        out[r["symbol"].replace("-", ".")] = [by_day[d] for d in sorted(by_day)]
    return out


def bars_of(doc: dict[str, Any], now: datetime, interval: int = 300) -> list[Bar]:
    """Completed bars on the interval grid, as naive New York times. A bar counts once its
    start plus the interval is at or before the earlier of `now` (New York) and the data's own
    last trade time: the original's rule, so its live in-progress bar is dropped too."""
    result = doc["chart"]["result"][0]
    meta = result.get("meta") or {}
    q = result["indicators"]["quote"][0]
    as_of = now
    rmt = meta.get("regularMarketTime")
    if isinstance(rmt, int | float):
        last_trade = datetime.fromtimestamp(rmt, UTC).astimezone(NEW_YORK).replace(tzinfo=None)
        as_of = min(as_of, last_trade)
    out: dict[int, Bar] = {}
    for i, ts in enumerate(result["timestamp"]):
        o, h, lo, c = (q[k][i] for k in ("open", "high", "low", "close"))
        v = (q.get("volume") or [0] * len(result["timestamp"]))[i] or 0
        if ts is None or None in (o, h, lo, c) or int(ts) % interval:
            continue
        start = datetime.fromtimestamp(int(ts), UTC).astimezone(NEW_YORK).replace(tzinfo=None)
        if start + timedelta(seconds=interval) > as_of:
            continue
        out[int(ts)] = Bar(start, float(o), float(h), float(lo), float(c), float(v))
    return [out[t] for t in sorted(out)]
