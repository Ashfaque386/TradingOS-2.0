from datetime import date, datetime, time

from sqlalchemy import Date, DateTime, String, Time, func
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base


class NseSpecialSession(Base):
    """A trading session outside the regular 09:15-15:30 IST, entered by an administrator in
    Settings > NSE holidays from the NSE circular that announces it: Muhurat trading on Diwali, a
    Saturday session for a disaster-recovery switch-over, and the like.

    Read only by the Screener's session clock (`src.data.session_clock`). The trading layer's
    market hours (`src.engine.paper_trading.market_hours`), which the live-order path and the
    schedulers consult, do not change: a session entered here can never open a window for orders.
    """

    __tablename__ = "nse_special_sessions"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    opens: Mapped[time] = mapped_column(Time, primary_key=True)
    closes: Mapped[time] = mapped_column(Time, nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    added_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"NseSpecialSession({self.day.isoformat()!r}, {self.opens.isoformat('minutes')!r})"
