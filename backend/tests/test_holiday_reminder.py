"""The calendar says, until it is done, that a year's movable NSE holidays are missing.

The calendar file (config/nse_holidays.json, which the tests read) has 2025 and 2026 and nothing for
2027, which is the situation on the live stack while NSE's 2027 circular is not out.
"""

from datetime import date

from sqlalchemy import select

from src.data.nse_calendar import set_settings_holidays
from src.models.engine_alert_event import EngineAlertEvent
from src.orchestration.holiday_reminder import (
    HOLIDAY_ALERT_PREFIX,
    missing_holiday_conditions,
    sync_holiday_reminders,
)


def _keys(today: date) -> dict[str, str]:
    return {c.key: c.severity for c in missing_holiday_conditions(today)}


def test_a_covered_year_before_december_needs_nothing():
    assert _keys(date(2026, 11, 30)) == {}


def test_from_december_the_coming_year_is_a_warning():
    assert _keys(date(2026, 12, 1)) == {f"{HOLIDAY_ALERT_PREFIX}:2027": "warning"}
    assert _keys(date(2026, 12, 31)) == {f"{HOLIDAY_ALERT_PREFIX}:2027": "warning"}


def test_a_year_already_under_way_without_them_is_critical():
    assert _keys(date(2027, 1, 4)) == {f"{HOLIDAY_ALERT_PREFIX}:2027": "critical"}


def test_a_holiday_entered_in_settings_covers_its_year():
    set_settings_holidays({date(2027, 3, 22): "Holi"})

    assert _keys(date(2026, 12, 4)) == {}
    assert _keys(date(2027, 1, 4)) == {}


def test_the_reminder_says_where_to_add_them():
    (condition,) = missing_holiday_conditions(date(2026, 12, 4))

    assert condition.title == "NSE's 2027 holidays are not in yet"
    assert "Settings > NSE holidays" in condition.detail


async def _open(db_session_factory) -> dict[str, bool]:
    async with db_session_factory() as db:
        rows = (await db.execute(select(EngineAlertEvent))).scalars().all()
    return {row.key: row.resolved_at is None for row in rows}


async def test_the_alert_stays_open_until_the_year_is_in_and_then_clears(db_session_factory):
    today = date(2026, 12, 4)
    async with db_session_factory() as db:
        await sync_holiday_reminders(db, today=today)
    async with db_session_factory() as db:
        await sync_holiday_reminders(db, today=today)  # the next day's look: the same episode
    assert await _open(db_session_factory) == {f"{HOLIDAY_ALERT_PREFIX}:2027": True}

    set_settings_holidays({date(2027, 3, 22): "Holi"})
    async with db_session_factory() as db:
        await sync_holiday_reminders(db, today=today)

    assert await _open(db_session_factory) == {f"{HOLIDAY_ALERT_PREFIX}:2027": False}
