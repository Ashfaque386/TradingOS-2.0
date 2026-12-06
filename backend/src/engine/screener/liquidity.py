"""Liquidity zones (docs/orderblock-analysis.md 2.5).

- **Equal highs / lows**: two or more confirmed swing highs (buy-side liquidity) or swing lows
  (sell-side) within tau = 0.10 x the 1-minute ATR of each other. Level: their mean; zone:
  [min - tau/2, max + tau/2]. Swings are grouped in price order, a group growing while its spread
  stays within tau. The zone is known when its second swing is confirmed.
- **Fixed references**: the previous session's high and low (known from the open), and today's
  opening range 09:15-09:29 (known at the 09:29 bar's close).
- **Swept**: price trades beyond the level by more than tau/2 and a close comes back inside
  (at or within the level's side of the zone) within 3 bars of that bar. **Broken**: 3 closes in a
  row beyond the zone. The first excursion decides; until then the level is `untouched`, and
  while its 3 bars are still running, `pending`.

tau is read at the moment asked about (bar t), so a zone at t uses bars, swings and the ATR known by
t only. Without a 1-minute ATR (the first 14 bars) tau is 0: only exactly equal swings group.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal

from src.engine.screener.bars import Bar
from src.engine.screener.params import (
    LIQUIDITY_CONFIRM_BARS,
    LIQUIDITY_TOLERANCE_ATR,
    OPENING_RANGE_BARS,
)
from src.engine.screener.swings import Swing

Side = Literal["buy", "sell"]  # buy-side liquidity rests above highs, sell-side below lows
LevelKind = Literal["equal_highs", "equal_lows", "prev_high", "prev_low", "or_high", "or_low"]
LiquidityStatus = Literal["untouched", "pending", "swept", "broken"]


@dataclass(frozen=True, slots=True)
class LiquidityLevel:
    kind: LevelKind
    side: Side
    level: float
    bottom: float
    top: float
    known_at: int  # bar index; -1 for a reference known before the session opened
    members: tuple[int, ...] = ()  # the swing bars an equal-highs/lows zone is made of
    status: LiquidityStatus = "untouched"
    event_at: int | None = None  # the bar that settled a sweep or a break


def tolerance(atr_t: float | None, factor: float = LIQUIDITY_TOLERANCE_ATR) -> float:
    return 0.0 if atr_t is None else factor * atr_t


def equal_levels(swings: Sequence[Swing], tau: float) -> list[LiquidityLevel]:
    out: list[LiquidityLevel] = []
    sides: tuple[tuple[str, Side, LevelKind], ...] = (
        ("high", "buy", "equal_highs"),
        ("low", "sell", "equal_lows"),
    )
    for kind, side, label in sides:
        group: list[Swing] = []
        for swing in sorted(
            (s for s in swings if s.kind == kind), key=lambda s: (s.price, s.index)
        ):
            if group and swing.price - group[0].price > tau:
                out.extend(_zone(group, side, label, tau))
                group = []
            group.append(swing)
        out.extend(_zone(group, side, label, tau))
    return sorted(out, key=lambda z: (z.known_at, z.level))


def _zone(group: list[Swing], side: Side, label: LevelKind, tau: float) -> list[LiquidityLevel]:
    if len(group) < 2:
        return []
    prices = [s.price for s in group]
    known = sorted(s.confirmed_at for s in group)[1]
    return [
        LiquidityLevel(
            kind=label,
            side=side,
            level=sum(prices) / len(prices),
            bottom=min(prices) - tau / 2,
            top=max(prices) + tau / 2,
            known_at=known,
            members=tuple(sorted(s.index for s in group)),
        )
    ]


def reference_levels(
    bars: Sequence[Bar],
    t: int,
    tau: float,
    *,
    prev_high: float | None,
    prev_low: float | None,
    opening_range_bars: int = OPENING_RANGE_BARS,
) -> list[LiquidityLevel]:
    out: list[LiquidityLevel] = []
    if prev_high is not None:
        out.append(_point("prev_high", "buy", prev_high, -1, tau))
    if prev_low is not None:
        out.append(_point("prev_low", "sell", prev_low, -1, tau))
    last_or_bar = opening_range_bars - 1
    if t >= last_or_bar and len(bars) > last_or_bar:
        opening = bars[:opening_range_bars]
        out.append(_point("or_high", "buy", max(b.high for b in opening), last_or_bar, tau))
        out.append(_point("or_low", "sell", min(b.low for b in opening), last_or_bar, tau))
    return out


def _point(kind: LevelKind, side: Side, level: float, known_at: int, tau: float) -> LiquidityLevel:
    return LiquidityLevel(kind, side, level, level - tau / 2, level + tau / 2, known_at)


def settle(
    level: LiquidityLevel,
    bars: Sequence[Bar],
    t: int,
    confirm: int = LIQUIDITY_CONFIRM_BARS,
) -> LiquidityLevel:
    """The level's status at bar t, from the bars after it became known."""
    above = level.side == "buy"
    for i in range(max(level.known_at + 1, 0), t + 1):
        bar = bars[i]
        poked = bar.high > level.top if above else bar.low < level.bottom
        if not poked:
            continue
        last = min(i + confirm - 1, t)
        for j in range(i, last + 1):
            inside = bars[j].close <= level.top if above else bars[j].close >= level.bottom
            if inside:
                return replace(level, status="swept", event_at=j)
        if i + confirm - 1 > t:
            return replace(level, status="pending", event_at=None)
        return replace(level, status="broken", event_at=i + confirm - 1)
    return replace(level, status="untouched", event_at=None)


def liquidity_at(
    bars: Sequence[Bar],
    swings: Sequence[Swing],
    atr: Sequence[float | None],
    t: int,
    *,
    prev_high: float | None = None,
    prev_low: float | None = None,
) -> list[LiquidityLevel]:
    """Every liquidity level known at bar t, with its status at t."""
    tau = tolerance(atr[t])
    known = [s for s in swings if s.confirmed_at <= t]
    levels = equal_levels(known, tau) + reference_levels(
        bars, t, tau, prev_high=prev_high, prev_low=prev_low
    )
    return [settle(level, bars, t) for level in levels]
