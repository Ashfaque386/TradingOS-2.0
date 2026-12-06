"""Market structure: trend state, breaks of structure and changes of character
(docs/orderblock-analysis.md 2.2).

- **Trend state** at bar t, from the last two confirmed swing highs and the last two confirmed
  swing lows: a higher high and a higher low is "up", a lower high and a lower low "down",
  anything else "range" (Dow theory).
- **A break**: bar t *closes* beyond the most recent confirmed swing high (bullish) or low
  (bearish) by at least epsilon = 0.05 x the 1-minute ATR at t. Each swing level can be broken once,
  and only the most recent swing on each side is watched. No break is read before the 1-minute
  ATR exists (the first 14 bars).
- **CHoCH**: the first break against the prevailing trend (a bullish break while the trend state is
  "down", unless the last event was already bullish). Every other break is a **BOS**, including a
  break out of a range, which reverses nothing.

Every event at t uses bars 0..t, swings confirmed by t and the ATR at t only.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from src.engine.screener.bars import Bar
from src.engine.screener.params import BREAK_EPSILON_ATR
from src.engine.screener.swings import Swing

Trend = Literal["up", "down", "range"]
EventKind = Literal["bos", "choch"]


@dataclass(frozen=True, slots=True)
class StructureEvent:
    index: int  # the bar whose close broke the level; known at its close
    kind: EventKind
    direction: int  # +1 bullish, -1 bearish
    swing: Swing  # the swing whose level was broken
    trend_before: Trend


def trend_state(swings: Sequence[Swing]) -> Trend:
    """From swings already filtered to those known at the moment asked about."""
    highs = [s.price for s in swings if s.kind == "high"][-2:]
    lows = [s.price for s in swings if s.kind == "low"][-2:]
    if len(highs) < 2 or len(lows) < 2:
        return "range"
    if highs[1] > highs[0] and lows[1] > lows[0]:
        return "up"
    if highs[1] < highs[0] and lows[1] < lows[0]:
        return "down"
    return "range"


def find_structure_events(
    bars: Sequence[Bar],
    swings: Sequence[Swing],
    atr: Sequence[float | None],
    epsilon_atr: float = BREAK_EPSILON_ATR,
) -> list[StructureEvent]:
    by_confirmation = sorted(swings, key=lambda s: (s.confirmed_at, s.index))
    known: list[Swing] = []
    broken: set[tuple[int, str]] = set()
    events: list[StructureEvent] = []
    last_direction = 0
    cursor = 0
    for t, bar in enumerate(bars):
        while cursor < len(by_confirmation) and by_confirmation[cursor].confirmed_at <= t:
            known.append(by_confirmation[cursor])
            cursor += 1
        atr_t = atr[t]
        if atr_t is None:
            continue
        epsilon = epsilon_atr * atr_t
        trend = trend_state(known)
        last_high = next((s for s in reversed(known) if s.kind == "high"), None)
        last_low = next((s for s in reversed(known) if s.kind == "low"), None)
        for swing, direction in ((last_high, 1), (last_low, -1)):
            if swing is None or (swing.index, swing.kind) in broken:
                continue
            beyond = (
                bar.close >= swing.price + epsilon
                if direction == 1
                else bar.close <= swing.price - epsilon
            )
            if not beyond:
                continue
            against = (trend == "down" and direction == 1) or (trend == "up" and direction == -1)
            kind: EventKind = "choch" if against and last_direction != direction else "bos"
            events.append(StructureEvent(t, kind, direction, swing, trend))
            broken.add((swing.index, swing.kind))
            last_direction = direction
    return events


def events_known_at(events: Sequence[StructureEvent], t: int) -> list[StructureEvent]:
    return [e for e in events if e.index <= t]
