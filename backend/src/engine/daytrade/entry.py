"""The entry timer: watches a setup bar by bar and says the moment to get in.

Ported from day-trader-skill's trader-entry/entry.py (MIT, (c) 2026 Jake Schincariol): its
trigger rules and its states. Its Yahoo polling and watch loop are not ported: the orchestrator
already receives closed bars from the brokers' feeds. Added: a sell side (a close below the
range low, or below a level), for intraday shorts and futures.

Setups:
- `orb`, the opening-range breakout: the range is the high and low of the first `or_minutes`
  (15 by default: on NSE the 09:15, 09:20 and 09:25 bars). It triggers on the first COMPLETED
  bar after the range that CLOSES beyond it. A wick beyond the range is not a trigger.
- `level`: the first completed bar that closes beyond a price (a 20-day high, say).
- `min_volume_x`: the trigger bar also needs at least that many times the opening-range bars'
  average volume (the opening bar carries the auction, so 1.0 is already a high bar).

A trigger's time is the bar's CLOSE time and its price that close. States: `triggered`;
`waiting` (not open yet, the range still forming, or no close beyond yet); `expired` (nothing by
`no_entries_after`, which moves up with an early close); `no-data` (the market is shut today, or
no bars). A scan or a trigger is a match, not a buy.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, time, timedelta
from typing import Any, Literal

from src.engine.daytrade.market import (
    NSE,
    NSE_NO_ENTRIES_AFTER,
    NSE_NO_ENTRIES_BEFORE,
    Bar,
    Market,
    Side,
    clock12,
)

Setup = Literal["orb", "level"]


class EntryError(ValueError):
    pass


def _hm(t: datetime | time) -> str:
    return f"{t:%H:%M}"


def evaluate(
    bars: Sequence[Bar],
    now: datetime,
    *,
    market: Market = NSE,
    setup: Setup = "orb",
    side: Side = "buy",
    or_minutes: int = 15,
    level: float | None = None,
    min_volume_x: float | None = None,
    no_entries_before: time = NSE_NO_ENTRIES_BEFORE,
    no_entries_after: time = NSE_NO_ENTRIES_AFTER,
    session_close: time | None = None,
    closed_reason: str | None = None,
) -> dict[str, Any]:
    """The setup's state at `now` (exchange-local) from the day's bars. Bars not closed by
    `now` are ignored. `closed_reason` says the market is shut today (a holiday, a weekend)."""
    step = market.bar_minutes
    if or_minutes <= 0 or or_minutes % step:
        raise EntryError(f"or_minutes must be a whole number of {step}-minute bars")
    if setup not in ("orb", "level"):
        raise EntryError("the setup is orb or level")
    if side not in ("buy", "sell"):
        raise EntryError("the side is buy or sell")
    if setup == "level" and level is None:
        raise EntryError("a level setup needs a level (a 20-day high, say)")
    long = side == "buy"
    n_or = or_minutes // step
    day = now.date()
    res: dict[str, Any] = {
        "setup": setup,
        "side": side,
        "date": day.isoformat(),
        "or_minutes": or_minutes,
        "now": f"{now:%Y-%m-%d %H:%M:%S}",
        "status": "waiting",
        "phase": "",
        "reason": "",
        "opening_range": None,
        "level": None,
        "trigger": None,
        "last": None,
        "min_volume_x": min_volume_x,
    }
    if closed_reason:
        res.update(
            status="no-data", phase="closed", reason=f"the market is closed today ({closed_reason})"
        )
        return res
    close_t = session_close or market.closes
    open_dt = datetime.combine(day, market.opens)
    close_dt = datetime.combine(day, close_t)
    early = close_t != market.closes
    before = datetime.combine(day, no_entries_before)
    cutoff = datetime.combine(day, no_entries_after)
    if early:  # the cutoff moves up with the close
        cutoff -= datetime.combine(day, market.closes) - close_dt
    or_end = open_dt + timedelta(minutes=or_minutes)
    res.update(
        opens=_hm(market.opens),
        closes=_hm(close_t),
        early_close=early,
        no_entries_before=_hm(before),
        no_entries_after=_hm(cutoff),
    )

    closed: dict[int, Bar] = {}
    for b in bars:
        k = market.slot(b.start)
        if k is None or b.start.date() != day or b.start >= close_dt:
            continue
        if b.start + timedelta(minutes=step) <= now:
            closed[k] = b
        elif b.start <= now:
            res["forming"] = {"bar_start": _hm(b.start), "price": round(b.close, 2)}
    rows = [(k, closed[k]) for k in sorted(closed)]
    res["bars_closed"] = len(rows)

    if now < open_dt:
        res.update(
            phase="pre-open",
            reason=f"the market opens at {clock12(market.opens)}"
            + (f" and the {or_minutes}-minute range is set at {clock12(or_end.time())}"
               if setup == "orb" else ""),
        )  # fmt: skip
        return res

    or_rows = [b for k, b in rows if k < n_or]
    avg_vol = sum(b.volume for b in or_rows) / len(or_rows) if or_rows else None
    if or_rows:
        res["opening_range"] = {
            "high": round(max(b.high for b in or_rows), 2),
            "low": round(min(b.low for b in or_rows), 2),
            "minutes": or_minutes,
            "bars": len(or_rows),
            "of": n_or,
            "complete": now >= or_end,
            "avg_volume": round(avg_vol or 0),
        }
    if setup == "orb":
        if now < or_end:
            res.update(
                phase="forming",
                reason=f"{len(or_rows)} of {n_or} range bars closed; the range is set at "
                f"{clock12(or_end.time())}",
            )
            return res
        if not or_rows:
            res.update(status="no-data", phase="open", reason="no bars for the opening range")
            return res
        lvl = max(b.high for b in or_rows) if long else min(b.low for b in or_rows)
    else:
        lvl = float(level)  # type: ignore[arg-type]  # checked above
    res["level"] = round(lvl, 2)
    edge = ("the range high" if long else "the range low") if setup == "orb" else "the level"

    def beyond(price: float) -> bool:
        return price > lvl if long else price < lvl

    first = n_or if setup == "orb" else 0
    trig: tuple[int, Bar] | None = None
    thin: list[Bar] = []
    for k, b in rows:
        end = b.start + timedelta(minutes=step)
        if k < first or end < before or end > cutoff:
            continue
        if beyond(b.close):
            vx = b.volume / avg_vol if avg_vol else None
            if min_volume_x and (vx is None or vx < min_volume_x):
                thin.append(b)
                continue
            trig = (k, b)
            break
    last = rows[-1][1] if rows else None
    if last:
        res["last"] = {
            "bar_start": _hm(last.start),
            "close": round(last.close, 2),
            "vs_level_pct": round(100.0 * (last.close / lvl - 1), 2),
        }
    if trig:
        k, b = trig
        end = b.start + timedelta(minutes=step)
        vx = b.volume / avg_vol if avg_vol else None
        res.update(
            status="triggered",
            phase="open" if now < close_dt else "after-close",
            reason=f"the {_hm(b.start)} bar closed {'above' if long else 'below'} {edge}",
        )
        res["trigger"] = {
            "time": clock12(end.time()),
            "close_time": _hm(end),
            "bar_start": _hm(b.start),
            "bar_index": k,
            "price": round(b.close, 2),
            "close": b.close,
            "volume": b.volume,
            "volume_x": round(vx, 2) if vx is not None else None,
            "pct_over": round(100.0 * (b.close / lvl - 1), 2),
        }
        res["minutes_since"] = int((now - end).total_seconds() // 60)
        return res
    if not rows:
        res.update(status="no-data", phase="open", reason=f"no bars for {day} yet")
        return res
    assert last is not None  # rows is not empty
    if now >= cutoff:
        res.update(
            status="expired",
            phase="after-close" if now >= close_dt else "after-cutoff",
            reason=f"no close {'above' if long else 'below'} {edge} {lvl:.2f} by {_hm(cutoff)}, "
            f"the last time for a new entry{' (an early close today)' if early else ''}",
        )
        return res
    res["phase"] = "open"
    end = last.start + timedelta(minutes=step)
    if beyond(last.close) and last in thin:
        res["reason"] = (
            f"the {_hm(last.start)} bar closed beyond at {last.close:.2f} but on "
            f"{(last.volume / avg_vol) if avg_vol else 0:.2f}x the range's volume, under your "
            f"{min_volume_x:.2f}x"
        )
    elif beyond(last.close) and end < before:
        res["reason"] = (
            f"the {_hm(last.start)} bar closed beyond at {last.close:.2f}, but no entries before "
            f"{_hm(before)}"
        )
    else:
        gap = (lvl - last.close) if long else (last.close - lvl)
        res["reason"] = (
            f"last close {last.close:.2f} ({_hm(last.start)} bar), {abs(gap):.2f} "
            f"{'short of' if gap >= 0 else 'past'} {edge} {lvl:.2f} "
            f"({100.0 * (last.close / lvl - 1):+.2f}%)"
        )
    return res
