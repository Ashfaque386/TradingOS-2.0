"""Where two brokers' daily prices for one symbol disagree, and where the disagreement changes.

Zerodha's and Upstox's adjusted history differ by about 2% on some symbols (INFY, gap G17). If one
adjusts for a corporate action (a dividend, a split, a bonus) and the other does not, or adjusts it
differently, the ratio of their closes is constant across the quiet stretches and *steps* on the
ex-date. So rather than a wall of differences this finds the steps: each date where the ratio moves,
with what it was before and after. A step on a known ex-date says which adjustment differs; a
difference with no step is something else (a different close, a feed error).

Pure: the caller fetches both histories (src/api/routes/market_data.py).
"""

from dataclasses import dataclass
from datetime import date

# A step is a move in the ratio of more than this between consecutive common days.
STEP_THRESHOLD = 0.002
# A day counts as differing when the closes differ by more than this.
DIFFERENCE_THRESHOLD = 0.001


@dataclass(frozen=True, slots=True)
class RatioStep:
    day: date
    ratio_before: float
    ratio_after: float


@dataclass(frozen=True, slots=True)
class DayDifference:
    day: date
    first_close: float
    second_close: float
    difference_pct: float


@dataclass(frozen=True, slots=True)
class Comparison:
    days_compared: int
    days_differing: int
    max_difference_pct: float | None
    steps: list[RatioStep]
    largest: list[DayDifference]
    only_first: int
    only_second: int


def compare_closes(
    first: dict[date, float], second: dict[date, float], *, largest_count: int = 10
) -> Comparison:
    """`first` and `second` are each broker's daily closes. The ratio is first / second."""
    common = sorted(d for d in first.keys() & second.keys() if first[d] > 0 and second[d] > 0)
    ratios = [(d, first[d] / second[d]) for d in common]
    steps: list[RatioStep] = []
    for (_, before), (day, after) in zip(ratios, ratios[1:], strict=False):
        if abs(after / before - 1) > STEP_THRESHOLD:
            steps.append(RatioStep(day, round(before, 6), round(after, 6)))
    differences = [
        DayDifference(d, first[d], second[d], round((first[d] / second[d] - 1) * 100, 4))
        for d in common
    ]
    differing = [x for x in differences if abs(x.difference_pct) > DIFFERENCE_THRESHOLD * 100]
    largest = sorted(differing, key=lambda x: abs(x.difference_pct), reverse=True)[:largest_count]
    return Comparison(
        days_compared=len(common),
        days_differing=len(differing),
        max_difference_pct=max((abs(x.difference_pct) for x in differences), default=None),
        steps=steps,
        largest=largest,
        only_first=len(first.keys() - second.keys()),
        only_second=len(second.keys() - first.keys()),
    )
