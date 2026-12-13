from datetime import date, datetime
from typing import Any

from sqlalchemy import CheckConstraint, Date, DateTime, String, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base


class NseDailyList(Base):
    """A list NSE publishes for a day (src.data.nse_lists), as the day-trading risk budget reads it.

    `fno_ban`: the securities in the F&O ban period for that trade date (no new derivative
    positions in them). `results`: the companies whose board meets that day to approve financial
    results (no new intraday entry in them). One row per kind and day, replaced by a newer
    download of the same day.
    """

    __tablename__ = "nse_daily_lists"
    __table_args__ = (
        CheckConstraint("kind IN ('fno_ban','results')", name="ck_nse_daily_lists_kind"),
        UniqueConstraint("kind", "day", name="uq_nse_daily_lists_kind_day"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    symbols: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    source: Mapped[str] = mapped_column(String(200), nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
