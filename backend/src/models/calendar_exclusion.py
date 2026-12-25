import uuid
from datetime import date, datetime

from sqlalchemy import CheckConstraint, Date, DateTime, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base


class CalendarExclusion(Base):
    """A date a person took out of a calendar the app keeps up to date by itself.

    NSE's holidays and the RBI and MOSPI dates are read from their own sites every day, so a date
    that was only deleted would be back the next morning. This row is what keeps it out, with who
    removed it, until somebody puts it back in Settings. `calendar` is `nse` (then `kind` is empty)
    or `macro` (then `kind` is the event's); `source` and `source_url` are what the date had, so
    putting it back restores it as it was.
    """

    __tablename__ = "calendar_exclusions"
    __table_args__ = (
        UniqueConstraint("calendar", "day", "kind", name="uq_calendar_exclusions_date"),
        CheckConstraint("calendar IN ('nse','macro')", name="ck_calendar_exclusions"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    calendar: Mapped[str] = mapped_column(String(8), nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    source_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    removed_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"CalendarExclusion({self.calendar!r}, {self.day.isoformat()!r})"
