"""The equity intraday playbooks: what each one looks for, and where its stop goes.

A playbook is one setup with one rule for the stop. Each minute the orchestrator asks each
playbook whether its setup fired on the bar that just closed; a fired setup is a `Signal`, which
the trade pipeline (src.orchestrator.trading) turns into a plan, odds, a size and, if every
check passes, a paper order. A setup is a match, not a buy: most signals stop at the odds or the
risk budget.

- `orb`, the opening-range breakout: the first 5-minute close beyond the 15-minute opening range
  (src.engine.daytrade.entry). Stop: the range's midpoint.
- `ob_retest`, an order-block retest: price comes back into a fresh order block that formed today
  and the minute closes there (the Screener's own blocks, src.engine.screener.order_blocks), in
  the block's direction. Stop: just beyond the block.
- `sweep_reversal`, a liquidity sweep: price pokes through a liquidity level (equal highs or lows,
  yesterday's high or low, the opening range) and closes back inside it within the confirmation
  bars (src.engine.screener.liquidity). The trade goes against the poke. Stop: just beyond the
  poke's extreme.

Pure: the bars come in, the signals go out.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from src.engine.daytrade.market import Bar, Side, away_from_entry
from src.engine.screener.bars import Bar as ScreenerBar
from src.engine.screener.bars import atr_series
from src.engine.screener.fvg import find_fvgs
from src.engine.screener.liquidity import liquidity_at
from src.engine.screener.order_blocks import find_order_blocks
from src.engine.screener.structure import find_structure_events
from src.engine.screener.swings import find_swings

IST = ZoneInfo("Asia/Kolkata")
Playbook = Literal["orb", "ob_retest", "sweep_reversal"]
PLAYBOOKS: tuple[Playbook, ...] = ("orb", "ob_retest", "sweep_reversal")
LABELS: dict[str, str] = {
    "orb": "opening-range breakout",
    "ob_retest": "order-block retest",
    "sweep_reversal": "liquidity-sweep reversal",
}
LEVEL_WORDS = {
    "equal_highs": "equal highs",
    "equal_lows": "equal lows",
    "prev_high": "yesterday's high",
    "prev_low": "yesterday's low",
    "or_high": "the opening-range high",
    "or_low": "the opening-range low",
}


@dataclass(frozen=True, slots=True)
class Signal:
    symbol: str
    playbook: Playbook
    side: Side
    at: datetime  # the close of the bar it fired on (IST, naive)
    price: float  # that close: the entry
    stop: float  # where the playbook puts the stop
    stop_label: str
    reason: str  # one sentence: what was seen
    details: dict[str, Any] = field(default_factory=dict)


def _screener_bars(bars: Sequence[Bar]) -> list[ScreenerBar]:
    out = []
    for b in bars:
        lo, hi = min(b.low, b.open, b.close), max(b.high, b.open, b.close)
        out.append(ScreenerBar(b.start.replace(tzinfo=IST), b.open, hi, lo, b.close, b.volume))
    return out


def structure_signals(
    symbol: str,
    minute_bars: Sequence[Bar],
    *,
    tick: float = 0.05,
    prev_high: float | None = None,
    prev_low: float | None = None,
    buffer_atr: float = 0.1,
) -> list[Signal]:
    """The order-block retests and liquidity sweeps that fired on the last 1-minute bar."""
    if len(minute_bars) < 20:  # the Screener's structure needs some history first
        return []
    bars = _screener_bars(minute_bars)
    t = len(bars) - 1
    last = bars[t]
    at = minute_bars[-1].start + timedelta(minutes=1)
    atr = atr_series(bars)
    swings = find_swings(bars)
    events = find_structure_events(bars, swings, atr)
    out: list[Signal] = []
    for block in find_order_blocks(bars, events, atr, find_fvgs(bars), upto=t):
        if block.tested_at != t or block.mitigated_at is not None:
            continue
        side: Side = "buy" if block.direction > 0 else "sell"
        buffer = max(tick, (atr[t] or 0.0) * buffer_atr)
        raw = block.bottom - buffer if side == "buy" else block.top + buffer
        word = "demand" if side == "buy" else "supply"
        out.append(
            Signal(
                symbol, "ob_retest", side, at, last.close, away_from_entry(raw, tick, side),
                f"just beyond the {word} block",
                f"{symbol} came back into a fresh {word} block "
                f"({block.bottom:,.2f} to {block.top:,.2f}, formed at bar {block.formed_at}) and "
                f"the minute closed at {last.close:,.2f}.",
                {"atr": atr[t], "edge": block.bottom if side == "buy" else block.top,
                 "block": {"bottom": block.bottom, "top": block.top, "formed_at": block.formed_at,
                           "event": block.event_kind, "fvg": block.has_fvg}},
            )
        )  # fmt: skip
    for level in liquidity_at(bars, swings, atr, t, prev_high=prev_high, prev_low=prev_low):
        if level.status != "swept" or level.event_at != t:
            continue
        side = "sell" if level.side == "buy" else "buy"  # trade against the poke
        poke = bars[max(level.known_at + 1, 0) : t + 1]
        extreme = max(b.high for b in poke) if side == "sell" else min(b.low for b in poke)
        pad = max(tick, (atr[t] or 0.0) * (buffer_atr - 0.1)) if buffer_atr > 0.1 else tick
        raw = extreme + pad if side == "sell" else extreme - pad
        where = LEVEL_WORDS.get(level.kind, level.kind)
        out.append(
            Signal(
                symbol, "sweep_reversal", side, at, last.close, away_from_entry(raw, tick, side),
                "just beyond the sweep's extreme",
                f"{symbol} poked {'above' if side == 'sell' else 'below'} {where} at "
                f"{level.level:,.2f} and closed back inside at {last.close:,.2f}.",
                {"atr": atr[t], "edge": extreme,
                 "level": {"kind": level.kind, "level": level.level, "extreme": extreme}},
            )
        )  # fmt: skip
    return out


def with_buffer(signal: Signal, buffer_atr: float, tick: float = 0.05) -> Signal:
    """The same setup with its stop placed for another buffer (the research's variants): an order
    block's stop `buffer_atr` ATR beyond the block (at least a tick), a sweep's a tick beyond its
    extreme plus whatever the buffer adds over 0.1 ATR. An opening-range breakout, or a setup that
    kept no edge, is unchanged."""
    from dataclasses import replace

    atr, edge = signal.details.get("atr"), signal.details.get("edge")
    if signal.playbook == "orb" or atr is None or edge is None:
        return signal
    if signal.playbook == "ob_retest":
        pad = max(tick, float(atr) * buffer_atr)
    else:
        pad = max(tick, float(atr) * (buffer_atr - 0.1)) if buffer_atr > 0.1 else tick
    raw = float(edge) - pad if signal.side == "buy" else float(edge) + pad
    return replace(signal, stop=away_from_entry(raw, tick, signal.side))


def orb_signal(symbol: str, look: dict[str, Any], tick: float = 0.05) -> Signal | None:
    """The opening-range breakout from the entry timer's result (src.engine.daytrade.entry), with
    its stop at the range's midpoint."""
    if look.get("status") != "triggered" or not look.get("opening_range"):
        return None
    t = look["trigger"]
    rng = look["opening_range"]
    side: Side = look["side"]
    stop = away_from_entry((rng["high"] + rng["low"]) / 2, tick, side)
    at = datetime.fromisoformat(f"{look['date']}T{t['close_time']}:00")
    return Signal(
        symbol, "orb", side, at, float(t["price"]), stop, "the opening-range midpoint",
        f"{symbol} closed {'above' if side == 'buy' else 'below'} its opening range "
        f"({rng['low']:,.2f} to {rng['high']:,.2f}) at {t['time']}.",
        {"opening_range": rng, "trigger": t},
    )  # fmt: skip
