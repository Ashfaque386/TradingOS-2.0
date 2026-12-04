"""Says, until it is done, that a year's movable NSE holidays have not been entered.

The fixed-date holidays are always in the calendar; Holi, Eid, Diwali and the rest are only known
once NSE publishes its circular, usually in December, and are added in Settings > NSE holidays. A
year with none of them treats every one as a trading day: the schedulers run, the backtest gate
expects a bar, the Paper Desk's clock says open. So:

- from 1 December, next year missing is a warning: the circular is due;
- the current year missing is critical: it is already wrong today.

Each is an engine alert that stays open while the year is missing and closes itself once a holiday
of that year is in (the daily look, and straight after a holiday is added or removed in Settings).
"""

from datetime import date, datetime

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.data.nse_calendar import calendar_file_covers_year
from src.engine.paper_trading.market_hours import IST
from src.orchestration.engine_alerts import AlertCandidate, sync_conditions_safely

logger = structlog.get_logger(__name__)

HOLIDAY_ALERT_PREFIX = "calendar:holidays"
HOLIDAY_REMINDER_JOB_ID = "nse_holiday_reminder"
REMINDER_FROM_MONTH = 12


def missing_holiday_conditions(today: date) -> list[AlertCandidate]:
    """The years that need their movable holidays entered, as of `today` (IST)."""
    missing: list[AlertCandidate] = []
    if not calendar_file_covers_year(today.year):
        missing.append(
            AlertCandidate(
                key=f"{HOLIDAY_ALERT_PREFIX}:{today.year}",
                kind="nse_holidays_missing",
                severity="critical",
                title=f"NSE's {today.year} holidays are not in the calendar",
                detail=(
                    f"Every movable holiday of {today.year} (Holi, Eid, Diwali ...) is treated as "
                    "a trading day: the schedulers run and the backtest gate expects a bar. Add "
                    "them in Settings > NSE holidays from NSE's holiday circular."
                ),
            )
        )
    following = today.year + 1
    if today.month >= REMINDER_FROM_MONTH and not calendar_file_covers_year(following):
        missing.append(
            AlertCandidate(
                key=f"{HOLIDAY_ALERT_PREFIX}:{following}",
                kind="nse_holidays_missing",
                severity="warning",
                title=f"NSE's {following} holidays are not in yet",
                detail=(
                    f"NSE publishes the {following} holiday circular in December. Add its movable "
                    "holidays in Settings > NSE holidays before 1 January, or each of them will be "
                    "treated as a trading day."
                ),
            )
        )
    return missing


async def sync_holiday_reminders(db: AsyncSession, *, today: date | None = None) -> None:
    """Opens the reminders that hold today and closes the rest. Commits, never raises."""
    day = today or datetime.now(IST).date()
    await sync_conditions_safely(
        db, source="event", prefix=HOLIDAY_ALERT_PREFIX, present=missing_holiday_conditions(day)
    )


async def run_holiday_reminder_job(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as db:
        await sync_holiday_reminders(db)
    logger.info("nse_holidays.reminder_checked")
