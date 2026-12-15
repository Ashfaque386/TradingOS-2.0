"""The clean dry-run streak behind the Go-Live Readiness Gate's fourth condition.

The orchestrator's go-live evidence (src.orchestrator.go_live) is worked out from what it recorded:
closed paper trades on real prices, the calendar days since the first, the win rate against the
latest research study's, and this: consecutive NSE trading days, ending at the latest one, on each
of which at least one dry-run ticket was checked against the broker and none failed. A day nobody
tried is not a clean day; a trading day with no dry run ends the streak (weekends and holidays are
skipped, and today, which may not have been tried yet, does not break it).

Nothing here is a cached pass: it is recomputed from the records on every call. (Until December
2026 this module also derived the older strategy pipeline's evidence from its paper fills,
backtests and Shadow Mode runs; those went with that pipeline.)
"""

from collections.abc import Callable
from datetime import date, timedelta

from src.data.nse_calendar import is_nse_trading_day

__all__ = ["clean_shadow_streak"]

_STREAK_LOOKBACK_DAYS = 120


def clean_shadow_streak(
    worked_days: set[date],
    failed_days: set[date],
    today: date,
    *,
    is_trading_day: Callable[[date], bool] = is_nse_trading_day,
) -> int:
    """Consecutive trading days of clean dry runs, ending at the latest one.

    `worked_days` are the IST dates with at least one dry run that worked, `failed_days` those with
    at least one that failed. A day is clean when it is in the first and not in the second. Today
    is not held against the orchestrator if nothing has been tried yet today, but a failed run
    today is: the streak is then 0.
    """
    streak = 0
    day = today
    if is_trading_day(day):
        if day in failed_days:
            return 0
        if day in worked_days:
            streak = 1
        # neither: today simply has not been tried yet
        day -= timedelta(days=1)
    for _ in range(_STREAK_LOOKBACK_DAYS):
        if not is_trading_day(day):
            day -= timedelta(days=1)
            continue
        if day in failed_days or day not in worked_days:
            break
        streak += 1
        day -= timedelta(days=1)
    return streak
