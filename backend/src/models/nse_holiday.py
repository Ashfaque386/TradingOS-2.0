from datetime import date, datetime

from sqlalchemy import CheckConstraint, Date, DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base


class NseHoliday(Base):
    """A trading holiday read from NSE (`source` 'nse', src.data.nse_holiday_fetch) or entered by
    an administrator in Settings > NSE calendar (`source` 'settings').

    The calendar (`src.data.nse_calendar`) combines these with the fixed-date holidays it
    generates and the dates in `config/nse_holidays.json`. The daily fetch only ever changes rows
    it added itself: one a person entered or edited is theirs.
    """

    __tablename__ = "nse_holidays"
    __table_args__ = (
        CheckConstraint("source IN ('settings','nse')", name="ck_nse_holidays_source"),
    )

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    added_by: Mapped[str] = mapped_column(String(64), nullable=False)
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default="settings", server_default="settings"
    )
    source_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"NseHoliday({self.day.isoformat()!r})"
