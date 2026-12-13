"""Setups: rules a chart matches. A setup is a match, not a buy.

Ported from day-trader-skill's trader-scanner/scan.py (MIT, (c) 2026 Jake Schincariol): its five
daily setups and its opening-range breakout. Its universe rules (Nasdaq Trader's lists) and its
Yahoo fetching are not ported: the universe is the NSE F&O list, and the bars come from the
app's data layer. The daily setups become tags on the Screener board, beside order blocks and
liquidity sweeps.

Daily setups, from COMPLETE daily closes only (today's bar counts only once the session closed):
  breakout_20d     the last close is above every close of the 20 before it
  bull_flag        up more than 10 % over the 10 sessions before the last 5, then the last 5
                   closes inside a 5 % range
  reclaim_ma20     closed under the 20-day average, then closed above it
  oversold         RSI 14 (Wilder) under 30
  oversold_bounce  RSI 14 was under 30 yesterday and today closed up
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from src.engine.daytrade.market import Bar, Side

MIN_DAILY_BARS = 30
SETUPS = {
    "breakout_20d": "20-day closing-high breakout",
    "bull_flag": "bull flag",
    "reclaim_ma20": "reclaimed the 20-day average",
    "oversold": "oversold (RSI under 30)",
    "oversold_bounce": "oversold bounce",
}


def rsi(closes: Sequence[float], n: int = 14) -> float | None:
    """Wilder's RSI on closes."""
    if len(closes) < n + 1:
        return None
    gains = [max(0.0, closes[i] - closes[i - 1]) for i in range(1, len(closes))]
    losses = [max(0.0, closes[i - 1] - closes[i]) for i in range(1, len(closes))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    for i in range(n, len(gains)):
        ag = (ag * (n - 1) + gains[i]) / n
        al = (al * (n - 1) + losses[i]) / n
    return 100 - 100 / (1 + ag / al) if al else 100.0


def find_setups(closes: Sequence[float]) -> tuple[list[str], dict[str, Any]]:
    """Daily closes, oldest first (at least 30) -> (setup keys, the numbers behind them)."""
    if len(closes) < MIN_DAILY_BARS:
        raise ValueError(f"the daily setups need at least {MIN_DAILY_BARS} closes")
    c = list(closes)
    last = c[-1]
    hi20 = max(c[-21:-1])
    ma20 = sum(c[-20:]) / 20.0
    ma20_prev = sum(c[-21:-1]) / 20.0
    run = c[-6] / c[-16] - 1
    rng5 = (max(c[-5:]) - min(c[-5:])) / last
    r = rsi(c)
    r_prev = rsi(c[:-1])
    tags = []
    if last > hi20:
        tags.append("breakout_20d")
    if run > 0.10 and rng5 < 0.05:
        tags.append("bull_flag")
    if c[-2] < ma20_prev and last > ma20:
        tags.append("reclaim_ma20")
    if r is not None and r < 30:
        tags.append("oversold")
    if r_prev is not None and r_prev < 30 and last > c[-2]:
        tags.append("oversold_bounce")
    return tags, {
        "rsi": r,
        "rsi_prev": r_prev,
        "high20": hi20,
        "ma20": ma20,
        "run_pct": run * 100,
        "range5_pct": rng5 * 100,
    }


def orb_hit(bars: Sequence[Bar], n_range: int, side: Side = "buy") -> dict[str, Any] | None:
    """The first completed bar after the opening range to CLOSE beyond it (above the high for a
    buy, below the low for a sell). `bars` are one session's bars from its first, in order."""
    if len(bars) <= n_range:
        return None
    rng = bars[:n_range]
    oh = max(b.high for b in rng)
    ol = min(b.low for b in rng)
    for k in range(n_range, len(bars)):
        b = bars[k]
        if (b.close > oh) if side == "buy" else (b.close < ol):
            edge = oh if side == "buy" else ol
            return {
                "price": round(b.close, 2),
                "bar_start": f"{b.start:%H:%M}",
                "bar_index": k,
                "or_high": round(oh, 2),
                "or_low": round(ol, 2),
                "pct_over": round((b.close / edge - 1) * 100, 2),
            }
    return None
