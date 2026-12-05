"""Support and resistance (docs/orderblock-analysis.md 2.6).

Candidates: the edges of unmitigated order blocks, liquidity levels not yet swept or broken, the
session's confirmed swing highs and lows, the previous session's high, low and close, the previous
week's high and low, and the session VWAP. Candidates within tau of each other merge into their
mean, keeping every reason they stood for. Support is the nearest `LEVELS_PER_SIDE` below the last
price, resistance the nearest above; a level exactly at the price is neither.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from src.engine.screener.liquidity import LiquidityLevel
from src.engine.screener.order_blocks import OrderBlock
from src.engine.screener.params import LEVELS_PER_SIDE
from src.engine.screener.swings import Swing


@dataclass(frozen=True, slots=True)
class PriceLevel:
    price: float
    reasons: tuple[str, ...]  # e.g. ("demand OB top", "prev session high")


@dataclass(frozen=True, slots=True)
class SupportResistance:
    support: tuple[PriceLevel, ...]  # nearest first
    resistance: tuple[PriceLevel, ...]


@dataclass(frozen=True, slots=True)
class Reference:
    """Levels from outside today's bars; any may be missing."""

    prev_high: float | None = None
    prev_low: float | None = None
    prev_close: float | None = None
    prev_week_high: float | None = None
    prev_week_low: float | None = None


def candidates(
    blocks: Sequence[OrderBlock],
    liquidity: Sequence[LiquidityLevel],
    swings: Sequence[Swing],
    reference: Reference,
    vwap: float | None,
) -> list[tuple[float, str]]:
    out: list[tuple[float, str]] = []
    for block in blocks:
        if block.mitigated_at is not None:
            continue
        name = "demand OB" if block.direction == 1 else "supply OB"
        if block.prior_session:
            name = f"prior-session {name}"
        out += [(block.top, f"{name} top"), (block.bottom, f"{name} bottom")]
    labels = {
        "equal_highs": "equal highs",
        "equal_lows": "equal lows",
        "prev_high": "prev session high",
        "prev_low": "prev session low",
        "or_high": "opening range high",
        "or_low": "opening range low",
    }
    for level in liquidity:
        if level.status in ("untouched", "pending"):
            out.append((level.level, labels[level.kind]))
    for swing in swings:
        out.append((swing.price, "swing high" if swing.kind == "high" else "swing low"))
    fixed = (
        (reference.prev_high, "prev session high"),
        (reference.prev_low, "prev session low"),
        (reference.prev_close, "prev session close"),
        (reference.prev_week_high, "prev week high"),
        (reference.prev_week_low, "prev week low"),
        (vwap, "VWAP"),
    )
    out += [(price, reason) for price, reason in fixed if price is not None]
    return out


def merge(points: Sequence[tuple[float, str]], tau: float) -> list[PriceLevel]:
    """Group in price order while a group's spread stays within tau; each group becomes its mean."""
    out: list[PriceLevel] = []
    group: list[tuple[float, str]] = []
    for point in sorted(points):
        if group and point[0] - group[0][0] > tau:
            out.append(_merged(group))
            group = []
        group.append(point)
    if group:
        out.append(_merged(group))
    return out


def _merged(group: list[tuple[float, str]]) -> PriceLevel:
    reasons = tuple(dict.fromkeys(reason for _, reason in group))
    return PriceLevel(sum(p for p, _ in group) / len(group), reasons)


def support_resistance(
    last_price: float,
    levels: Sequence[PriceLevel],
    per_side: int = LEVELS_PER_SIDE,
) -> SupportResistance:
    below = sorted((lv for lv in levels if lv.price < last_price), key=lambda lv: -lv.price)
    above = sorted((lv for lv in levels if lv.price > last_price), key=lambda lv: lv.price)
    return SupportResistance(tuple(below[:per_side]), tuple(above[:per_side]))
