"""Minute sessions for the Screener's tests, built offline from a path of closes.

`session(steps)` turns +1/-1/0 steps into bars whose true range is always exactly 1.0: each bar
opens at the previous close, moves `step x 0.5`, and has a 0.25 wick on each side. So the 1-minute
ATR is exactly 1.0 from bar 14 on and every expected swing, break and block can be worked out by
hand. `random_session(seed)` is a seeded random walk with uneven steps, wicks and volume for the
property tests. All of it is made-up test data, not market data.
"""

import random
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from src.engine.screener.bars import Bar

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 12, 4)  # a Friday and an NSE trading day
STEP = 0.5
WICK = 0.25


def minute(i: int, day: date = DAY) -> datetime:
    return datetime.combine(day, time(9, 15), tzinfo=IST) + timedelta(minutes=i)


def session(
    steps: list[int], *, start: float = 100.0, volume: float = 1000.0, day: date = DAY
) -> list[Bar]:
    bars: list[Bar] = []
    price = start
    for i, step in enumerate(steps):
        close = price + step * STEP
        bars.append(
            Bar(
                minute(i, day),
                price,
                max(price, close) + WICK,
                min(price, close) - WICK,
                close,
                volume,
            )
        )
        price = close
    return bars


FLAT_WARM_UP = [1, -1] * 8  # 16 bars that move but make no swing: ATR is 1.0 by bar 14


# Four steps with the trend and three against: every peak and trough is a swing (three bars of
# the run before it), and each one is half a point past the last.
def trend_up_steps() -> list[int]:
    return FLAT_WARM_UP + [1, 1, 1, 1, -1, -1, -1] * 10


def trend_down_steps() -> list[int]:
    return FLAT_WARM_UP + [-1, -1, -1, -1, 1, 1, 1] * 10


# A steeper trend: eight steps with it, three against. The zigzags above go somewhere but waste
# most of their path (efficiency ratio ~0.14, so the score's chop gate rightly calls them choppy);
# this one keeps ~0.45 of it.
def strong_up_steps() -> list[int]:
    return [1] * 8 + ([-1] * 3 + [1] * 8) * 6


def strong_down_steps() -> list[int]:
    return [-x for x in strong_up_steps()]


def chop_steps() -> list[int]:
    return FLAT_WARM_UP + [1, 1, -1, -1] * 15


def random_session(seed: int, n: int = 150, start: float = 500.0) -> list[Bar]:
    rng = random.Random(seed)
    bars: list[Bar] = []
    price = start
    for i in range(n):
        close = round(price + rng.gauss(0, 1.2) + 0.15 * rng.choice((-1, 1)), 2)
        high = round(max(price, close) + abs(rng.gauss(0, 0.6)), 2)
        low = round(min(price, close) - abs(rng.gauss(0, 0.6)), 2)
        bars.append(Bar(minute(i), price, high, low, close, float(rng.randint(200, 5000))))
        price = close
    return bars
