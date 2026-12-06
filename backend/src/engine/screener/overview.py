"""Market overview coordinates, breadth and sector lead/lag (docs/orderblock-analysis.md 2.9, 2.10).

One point per F&O stock: x is the day's move in daily ATRs, (C - C_prev) / ATR_d, signed; y is the
signed strength d x score (-100 to 100). Breadth counts advancers, decliners and unchanged against
the previous close. Per sector: the median x of its stocks, the share of advancers and the mean
signed strength; a sector with fewer than 3 stocks with data is "n/a". The leading sectors are the
top 2 by median, the lagging the bottom 2. The median, so one outlier cannot carry a sector.
"""

import statistics
from collections.abc import Sequence
from dataclasses import dataclass

from src.engine.screener.params import SECTOR_MIN_MEMBERS, SECTORS_SHOWN


@dataclass(frozen=True, slots=True)
class OverviewPoint:
    symbol: str
    sector: str | None  # None: unclassified (phase (b): never guessed)
    x: float | None  # day move in daily ATRs; None without a daily ATR or previous close
    y: int | None  # signed strength; None when the score is null
    rvol: float | None
    change: int  # +1 above the previous close, -1 below, 0 unchanged or unknown


def overview_point(
    symbol: str,
    sector: str | None,
    *,
    close: float,
    prev_close: float | None,
    daily_atr: float | None,
    direction: int,
    score: int | None,
    rvol: float | None,
) -> OverviewPoint:
    x = None
    change = 0
    if prev_close is not None:
        change = (close > prev_close) - (close < prev_close)
        if daily_atr is not None and daily_atr > 0:
            x = (close - prev_close) / daily_atr
    y = None if score is None else direction * score
    return OverviewPoint(symbol, sector, x, y, rvol, change)


@dataclass(frozen=True, slots=True)
class Breadth:
    advancers: int
    decliners: int
    unchanged: int


def breadth(points: Sequence[OverviewPoint]) -> Breadth:
    with_close = [p for p in points if p.x is not None or p.change != 0]
    return Breadth(
        sum(1 for p in points if p.change > 0),
        sum(1 for p in points if p.change < 0),
        sum(1 for p in with_close if p.change == 0),
    )


@dataclass(frozen=True, slots=True)
class SectorRow:
    sector: str
    members: int  # stocks with data
    median_move: float | None  # None: fewer than 3 members, "n/a"
    advancers_share: float | None
    mean_strength: float | None


@dataclass(frozen=True, slots=True)
class SectorView:
    rows: tuple[SectorRow, ...]  # every classified sector, A to Z
    leading: tuple[str, ...]
    lagging: tuple[str, ...]


def sector_view(points: Sequence[OverviewPoint]) -> SectorView:
    by_sector: dict[str, list[OverviewPoint]] = {}
    for p in points:
        if p.sector is not None and p.x is not None:
            by_sector.setdefault(p.sector, []).append(p)
    rows: list[SectorRow] = []
    for sector in sorted(by_sector):
        members = by_sector[sector]
        if len(members) < SECTOR_MIN_MEMBERS:
            rows.append(SectorRow(sector, len(members), None, None, None))
            continue
        strengths = [p.y for p in members if p.y is not None]
        rows.append(
            SectorRow(
                sector,
                len(members),
                statistics.median(p.x for p in members if p.x is not None),
                sum(1 for p in members if p.change > 0) / len(members),
                statistics.fmean(strengths) if strengths else None,
            )
        )
    ranked = sorted(
        (r for r in rows if r.median_move is not None),
        key=lambda r: (-(r.median_move or 0.0), r.sector),
    )
    shown = min(SECTORS_SHOWN, len(ranked) // 2)
    leading = tuple(r.sector for r in ranked[:shown])
    lagging = tuple(r.sector for r in reversed(ranked[len(ranked) - shown :])) if shown else ()
    return SectorView(tuple(rows), leading, lagging)
