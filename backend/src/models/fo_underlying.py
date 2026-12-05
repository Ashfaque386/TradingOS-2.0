from datetime import date, datetime

from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base


class FoUnderlying(Base):
    """An underlying with futures and options on NSE: the Screener's universe
    (src.data.fo_universe).

    The list and lot sizes come from NSE's own `fo_mktlots.csv`; the sector of a stock from the
    `Industry` column of NSE Indices' Nifty Total Market constituents file. A stock that file does
    not list keeps `sector` empty: it is shown as unclassified, never guessed. An underlying NSE
    stops listing is kept with `listed` false, so history that names it still resolves.
    """

    __tablename__ = "fo_underlyings"
    __table_args__ = (CheckConstraint("kind IN ('index','stock')", name="ck_fo_underlyings_kind"),)

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    # As NSE's file names it: "NIFTY 50", "360 ONE WAM LIMITED".
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    # The lot size of the nearest month the file lists, and that month ("DEC-26").
    lot_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    lot_month: Mapped[str | None] = mapped_column(String(8), nullable=True)
    sector: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sector_source: Mapped[str | None] = mapped_column(String(120), nullable=True)
    sector_as_of: Mapped[date | None] = mapped_column(Date, nullable=True)
    listed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    list_source: Mapped[str] = mapped_column(String(120), nullable=False)
    first_seen: Mapped[date] = mapped_column(Date, nullable=False)
    last_seen: Mapped[date] = mapped_column(Date, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"FoUnderlying({self.symbol!r}, {self.kind!r})"
