from datetime import date, datetime

from sqlalchemy import Date, DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base


class NseHoliday(Base):
    """A trading holiday an administrator entered in Settings > NSE holidays, from NSE's circular.

    The calendar (`src.data.nse_calendar`) combines these with the fixed-date holidays it
    generates and the dates in `config/nse_holidays.json`. A new year's movable holidays (Holi,
    Eid, Diwali ...) are entered here when NSE publishes them, without a file edit or a rebuild.
    """

    __tablename__ = "nse_holidays"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    added_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"NseHoliday({self.day.isoformat()!r})"
