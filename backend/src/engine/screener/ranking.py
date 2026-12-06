"""The two boards (docs/orderblock-analysis.md 2.8).

Bullish board: d = +1 with a score above 0, highest first; the bearish board mirrors it; the top 20
of each. Ties are broken by (1) the higher OI component, (2) the higher relative volume, (3) the
higher efficiency ratio, (4) the symbol, A to Z, so the order is the same every time. Each row
carries its rank a minute earlier. A symbol not on either board carries the reason why.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from src.engine.screener.params import BOARD_SIZE
from src.engine.screener.score import ScoreResult


@dataclass(frozen=True, slots=True)
class BoardRow:
    rank: int
    symbol: str
    score: int
    previous_rank: int | None  # None: not on this board a minute ago


@dataclass(frozen=True, slots=True)
class Boards:
    bullish: tuple[BoardRow, ...]
    bearish: tuple[BoardRow, ...]
    off_board: dict[str, str]  # symbol -> why it is on neither board


def _neg(value: float | None) -> float:
    """Sort key part: higher first, a missing value last."""
    return float("inf") if value is None else -value


def _key(item: tuple[str, ScoreResult]) -> tuple[float, float, float, float, str]:
    symbol, result = item
    return (
        -(result.score or 0),
        _neg(result.components.get("oi")),
        _neg(result.rvol),
        _neg(result.efficiency_ratio),
        symbol,
    )


def rank_boards(
    results: Mapping[str, ScoreResult],
    *,
    excluded: Mapping[str, str] | None = None,
    previous: Boards | None = None,
    size: int = BOARD_SIZE,
) -> Boards:
    """`excluded`: symbols left out before scoring (a stale quote, no data), with the reason."""
    off: dict[str, str] = dict(excluded or {})
    boards: dict[int, list[BoardRow]] = {}
    before = {
        1: {r.symbol: r.rank for r in previous.bullish} if previous else {},
        -1: {r.symbol: r.rank for r in previous.bearish} if previous else {},
    }
    for d, name in ((1, "bullish"), (-1, "bearish")):
        candidates = sorted(
            (
                (s, r)
                for s, r in results.items()
                if r.state == "scored" and r.direction == d and (r.score or 0) > 0
            ),
            key=_key,
        )
        boards[d] = [
            BoardRow(rank, symbol, result.score or 0, before[d].get(symbol))
            for rank, (symbol, result) in enumerate(candidates[:size], start=1)
        ]
        for symbol, _ in candidates[size:]:
            off[symbol] = f"below the {name} top {size}"
    for symbol, result in results.items():
        if symbol in off or any(r.symbol == symbol for rows in boards.values() for r in rows):
            continue
        if result.state == "scored":
            off[symbol] = "score 0"
        else:
            off[symbol] = result.reason
    return Boards(tuple(boards[1]), tuple(boards[-1]), dict(sorted(off.items())))
