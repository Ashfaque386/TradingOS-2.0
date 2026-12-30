"""Where the orchestrator's bars come from: the session in progress, or a recorded one.

Both give one-minute bars as `src.engine.daytrade.market.Bar` (start in IST, naive), only the
bars complete by the moment asked about, so a replay sees exactly what the live loop would have.

- `LiveScreenerSource`: the minute Screener's bars for today (src.orchestration.screener_minute),
  which needs `screener_minute` on and a connected broker. Without them there are no bars, and
  the orchestrator says so instead of guessing.
- `StoreSource`: a kept session in a Screener store (`<data lake>/screener/sessions`, or the
  60-session validation download in `<data lake>/screener-validation/sessions`).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from src.engine.daytrade.market import Bar

IST = ZoneInfo("Asia/Kolkata")
ONE_MINUTE = timedelta(minutes=1)


class BarSource(Protocol):
    name: str

    def symbols(self, day: date) -> list[str]: ...

    def minute_bars(self, day: date, symbol: str, now: datetime) -> list[Bar]: ...

    def history(self, day: date, symbols: Sequence[str], sessions: int) -> dict[str, list[Bar]]: ...


HISTORY_SESSIONS = 30


def load_history(
    root: Path | Sequence[Path],
    day: date,
    symbols: Sequence[str],
    sessions: int = HISTORY_SESSIONS,
) -> dict[str, list[Bar]]:
    """The one-minute bars of `symbols` in the last `sessions` kept sessions before `day`, oldest
    first: the Time Machine's pool. Each session file holds every stock (and each index file both
    indices), so a file is read once for all of them. Several stores: a day kept in more than
    one is read from the first. A stock that joined the F&O list later has its earlier days in
    files of their own (`added_sessions`), read where the session's file does not have it."""
    kept: dict[str, dict[date, list[Bar]]] = {s: {} for s in symbols}
    roots = [root] if isinstance(root, Path) else list(root)
    if not kept:
        return {}
    for sub in ("sessions", "added_sessions", "index_sessions"):
        found: dict[date, Path] = {}
        for base in roots:
            folder = base / sub
            if not folder.is_dir():
                continue
            for path in folder.glob("*.json"):
                try:
                    d = date.fromisoformat(path.stem)
                except ValueError:
                    continue
                if d < day:
                    found.setdefault(d, path)
        for d in sorted(found)[-sessions:]:
            payload: dict[str, Any] = json.loads(found[d].read_text("utf-8"))
            for symbol, rows in (payload.get("bars") or {}).items():
                if symbol in kept and rows and d not in kept[symbol]:
                    kept[symbol][d] = _rows(rows)
    return {s: [b for d in sorted(days)[-sessions:] for b in days[d]] for s, days in kept.items()}


def _rows(rows: Sequence[Sequence[Any]]) -> list[Bar]:
    return [
        Bar(_naive_ist(datetime.fromisoformat(r[0])), *(float(x) for x in r[1:6])) for r in rows
    ]


def _naive_ist(ts: datetime) -> datetime:
    return ts.astimezone(IST).replace(tzinfo=None) if ts.tzinfo else ts


def _complete(bars: Sequence[Bar], now: datetime) -> list[Bar]:
    return [b for b in bars if b.start + ONE_MINUTE <= now]


class StoreSource:
    """A recorded session: `<root>/sessions/<day>.json`, as the Screener keeps them, and the
    indices' bars that day from `<root>/index_sessions/<day>.json` when there are any."""

    def __init__(self, root: Path, name: str = "recorded", also: Sequence[Path] = ()) -> None:
        self.root = root
        self.name = name
        # other stores whose sessions count as history: a day the Screener kept early on has
        # fewer than the Time Machine's 20 sessions of its own before it (seen 2026-12-15: a
        # backtest of 9-11 December traded only on the 11th), the validation download has more
        self.also = list(also)
        self._day: date | None = None
        self._bars: dict[str, list[Bar]] = {}
        self._index: dict[str, list[Bar]] = {}

    def days(self) -> list[date]:
        folder = self.root / "sessions"
        if not folder.is_dir():
            return []
        out = []
        for path in folder.glob("*.json"):
            try:
                out.append(date.fromisoformat(path.stem))
            except ValueError:
                continue
        return sorted(out)

    def _load(self, day: date) -> None:
        if self._day == day:
            return
        path = self.root / "sessions" / f"{day.isoformat()}.json"
        payload: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        bars = {s: _rows(rows) for s, rows in (payload.get("bars") or {}).items()}
        index: dict[str, list[Bar]] = {}
        index_path = self.root / "index_sessions" / f"{day.isoformat()}.json"
        if index_path.is_file():
            kept: dict[str, Any] = json.loads(index_path.read_text(encoding="utf-8"))
            index = {s: _rows(rows) for s, rows in (kept.get("bars") or {}).items()}
        self._day, self._bars, self._index = day, bars, index

    def symbols(self, day: date) -> list[str]:
        self._load(day)
        return sorted(self._bars)

    def minute_bars(self, day: date, symbol: str, now: datetime) -> list[Bar]:
        self._load(day)
        return _complete(self._bars.get(symbol) or self._index.get(symbol, []), now)

    def history(self, day: date, symbols: Sequence[str], sessions: int) -> dict[str, list[Bar]]:
        return load_history([self.root, *self.also], day, symbols, sessions)


class LiveScreenerSource:
    """Today's bars from the minute Screener in this process."""

    name = "live"

    def ready(self, day: date) -> bool:
        """Whether the Screener has loaded the day's minutes so far for every stock. Started after
        the open it loads them one stock at a time at the broker's history rate; a choice made
        before then would rank only the stocks loaded first (seen 2026-12-14: ten names from A).
        The minutes missed at the start are read back a little later."""
        from src.orchestration.screener_minute import get_minute_screener

        screener = get_minute_screener()
        return screener.day == day and screener.status.baselines_ready and screener.minutes_whole

    def symbols(self, day: date) -> list[str]:
        from src.orchestration.screener_minute import get_minute_screener

        screener = get_minute_screener()
        return sorted(screener.symbols) if screener.day == day else []

    def minute_bars(self, day: date, symbol: str, now: datetime) -> list[Bar]:
        from src.orchestration.screener_minute import get_minute_screener

        screener = get_minute_screener()
        if screener.day != day:
            return []
        if symbol in getattr(screener, "indices", {}):
            rows = screener.index_bars(symbol)
        elif symbol in screener.symbols:
            rows = screener.session_bars(symbol)
        else:
            return []
        bars = [Bar(_naive_ist(b.ts), b.open, b.high, b.low, b.close, b.volume) for b in rows]
        return _complete(bars, now)

    def history(self, day: date, symbols: Sequence[str], sessions: int) -> dict[str, list[Bar]]:
        """From the minute Screener's own kept sessions (it keeps 25, and backfills 21), and,
        for the days before those, the Screener validation download beside it."""
        from src.orchestration.screener_minute import default_store

        root = default_store().root
        return load_history([root, root.parent / "screener-validation"], day, symbols, sessions)
