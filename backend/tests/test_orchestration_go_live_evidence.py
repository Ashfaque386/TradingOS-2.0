"""The clean dry-run streak behind the go-live gate's fourth condition (the orchestrator's evidence
is tested in tests/test_orchestrator_safety.py)."""

from datetime import date, timedelta

from src.orchestration.go_live_evidence import clean_shadow_streak


def weekdays_only(day: date) -> bool:
    return day.weekday() < 5


# ---- the streak


def d(day: int) -> date:  # 2026-10-<day>: the 26th is a Monday
    return date(2026, 10, day)


def streak(worked, failed=(), today=30, **kwargs):
    return clean_shadow_streak(
        {d(x) for x in worked},
        {d(x) for x in failed},
        d(today),
        is_trading_day=weekdays_only,
        **kwargs,
    )


def test_no_runs_is_no_streak():
    assert streak([]) == 0


def test_consecutive_clean_trading_days_count_and_weekends_are_skipped():
    # Fri 30, Thu 29, Wed 28, Tue 27, Mon 26, then the weekend, then Fri 23.
    assert streak([30, 29, 28, 27, 26, 23]) == 6


def test_a_trading_day_with_no_run_ends_the_streak():
    assert streak([30, 29, 27]) == 2  # nothing on Wed 28


def test_a_failed_run_ends_the_streak_even_on_a_day_that_also_worked():
    assert streak([30, 29, 28], failed=[29]) == 1


def test_today_not_yet_tried_does_not_break_the_streak_but_a_failure_today_zeroes_it():
    assert streak([29, 28]) == 2
    assert streak([30, 29, 28], failed=[30]) == 0
    assert streak([], failed=[30]) == 0


def test_when_today_is_not_a_trading_day_the_count_starts_from_the_last_one():
    assert streak([30, 29], today=31) == 2  # Saturday
    assert streak([31, 30, 29], today=31) == 2  # a run on the Saturday itself does not count


def test_a_holiday_in_the_middle_is_skipped_not_held_against_the_orchestrator():
    def holiday_on_29(day: date) -> bool:
        return weekdays_only(day) and day != d(29)

    assert clean_shadow_streak({d(30), d(28)}, set(), d(30), is_trading_day=holiday_on_29) == 2


def test_the_lookback_is_bounded():
    every_day = {date(2026, 10, 30) - timedelta(days=n) for n in range(0, 400)}

    count = clean_shadow_streak(every_day, set(), d(30), is_trading_day=lambda day: True)

    assert count == 121  # today plus the 120 days looked back over


def test_a_streak_of_one_is_one():
    assert streak([30]) == 1
    assert streak([29]) == 1  # only yesterday, today not yet tried
