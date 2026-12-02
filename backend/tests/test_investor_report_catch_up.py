"""The weekly investor report is made up when the app starts after missing a Monday.

Seen live: the machine was off over Mondays 23 and 30 November 2026, so the process was not
running at 07:00 and neither week got a report (`RUN_LATE_IF_MISSED` only helps a machine that
slept with the process alive). The last report then covered 26 Oct - 1 Nov."""

from datetime import date

from sqlalchemy import select

import src.orchestration.investor_reporting_scheduler as scheduler_module
from src.models.investor_report import InvestorReport
from src.orchestration.investor_reporting_scheduler import (
    investor_report_catch_up,
    make_up_missed_weekly_reports,
    weeks_owed,
)

TODAY = date(2026, 12, 2)  # a Wednesday
NOVEMBER_WEEKS = [
    (date(2026, 11, 2), date(2026, 11, 8)),
    (date(2026, 11, 9), date(2026, 11, 15)),
    (date(2026, 11, 16), date(2026, 11, 22)),
    (date(2026, 11, 23), date(2026, 11, 29)),
]


def test_every_complete_week_after_the_newest_report_is_owed_oldest_first():
    assert weeks_owed(date(2026, 11, 1), TODAY) == NOVEMBER_WEEKS


def test_nothing_is_owed_when_last_weeks_report_exists():
    assert weeks_owed(date(2026, 11, 29), TODAY) == []
    # The week still running (Mon 30 Nov - Sun 6 Dec) is never owed.
    assert weeks_owed(date(2026, 11, 29), date(2026, 12, 6)) == []


def test_nothing_is_owed_before_the_first_report():
    assert weeks_owed(None, TODAY) == []


def test_a_long_gap_makes_up_only_the_most_recent_weeks():
    assert weeks_owed(date(2026, 11, 1), TODAY, limit=2) == NOVEMBER_WEEKS[-2:]


async def _add_report(db_session_factory, start: date, end: date, cadence: str = "weekly") -> None:
    async with db_session_factory() as db:
        db.add(
            InvestorReport(
                period_start=start, period_end=end, cadence=cadence, content_markdown="# seeded\n"
            )
        )
        await db.commit()


async def _weekly_periods(db_session_factory) -> list[tuple[date, date]]:
    async with db_session_factory() as db:
        rows = await db.execute(
            select(InvestorReport.period_start, InvestorReport.period_end)
            .where(InvestorReport.cadence == "weekly")
            .order_by(InvestorReport.period_end)
        )
        return [tuple(row) for row in rows.all()]


async def test_the_missed_weeks_are_written_once(db_session_factory):
    await _add_report(db_session_factory, date(2026, 10, 26), date(2026, 11, 1))

    made = await make_up_missed_weekly_reports(db_session_factory, today=TODAY)

    assert made == NOVEMBER_WEEKS
    assert await _weekly_periods(db_session_factory) == [
        (date(2026, 10, 26), date(2026, 11, 1)),
        *NOVEMBER_WEEKS,
    ]
    async with db_session_factory() as db:
        after_october = InvestorReport.period_end > date(2026, 11, 1)
        made_up = (await db.scalars(select(InvestorReport).where(after_october))).all()
    assert all(report.generated_by == "system:investor-reporting-agent" for report in made_up)
    assert all(report.content_markdown.startswith("# Investor Report: ") for report in made_up)

    # A second start the same week owes nothing.
    assert await make_up_missed_weekly_reports(db_session_factory, today=TODAY) == []
    assert len(await _weekly_periods(db_session_factory)) == 5


async def test_a_fresh_install_and_a_monthly_report_owe_no_weekly_report(db_session_factory):
    assert await make_up_missed_weekly_reports(db_session_factory, today=TODAY) == []
    await _add_report(db_session_factory, date(2026, 10, 1), date(2026, 10, 31), cadence="monthly")
    assert await make_up_missed_weekly_reports(db_session_factory, today=TODAY) == []
    assert await _weekly_periods(db_session_factory) == []


async def test_a_week_written_in_the_meantime_is_not_written_twice(db_session_factory, monkeypatch):
    await _add_report(db_session_factory, date(2026, 10, 26), date(2026, 11, 1))
    # The Monday run (or someone, by hand) writes last week after the make-up decided what was
    # owed: the make-up still holds the list it computed before.
    await _add_report(db_session_factory, *NOVEMBER_WEEKS[-1])
    monkeypatch.setattr(scheduler_module, "weeks_owed", lambda newest, today, **kw: NOVEMBER_WEEKS)

    made = await make_up_missed_weekly_reports(db_session_factory, today=TODAY)

    assert made == NOVEMBER_WEEKS[:-1]
    assert len(await _weekly_periods(db_session_factory)) == 5


async def test_the_start_up_task_writes_the_reports(db_session_factory):
    await _add_report(db_session_factory, date(2026, 11, 16), date(2026, 11, 22))

    await investor_report_catch_up(db_session_factory, delay_seconds=0)

    periods = await _weekly_periods(db_session_factory)
    assert periods[0] == (date(2026, 11, 16), date(2026, 11, 22))
    assert len(periods) >= 2  # at least 23-29 Nov, more if the test runs after that week


async def test_a_failure_never_escapes_the_start_up_task(db_session_factory, monkeypatch):
    await _add_report(db_session_factory, date(2026, 10, 26), date(2026, 11, 1))

    async def _broken(*args, **kwargs):
        raise RuntimeError("database went away")

    monkeypatch.setattr(scheduler_module, "generate_investor_report", _broken)

    await investor_report_catch_up(db_session_factory, delay_seconds=0)  # does not raise

    assert len(await _weekly_periods(db_session_factory)) == 1
