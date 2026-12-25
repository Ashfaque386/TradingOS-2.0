import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, Date, DateTime, Numeric, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base

MACRO_EVENT_KINDS = ("rbi_policy", "cpi", "iip", "gdp", "other")
MACRO_EVENT_SOURCES = ("rbi", "mospi", "settings")
MACRO_INDICATORS = ("cpi_inflation", "iip_growth")


class MacroEvent(Base):
    """A dated macro event (gap G28): an RBI Monetary Policy Committee decision, or the release of
    CPI, IIP or GDP figures.

    The meetings, past and coming, are read from RBI's site (`source` 'rbi') and the release dates
    from MOSPI's Advance Release Calendar ('mospi'), both by src.data.macro_dates. A person can add
    or edit one in Settings > Economic calendar ('settings', with who did); those are never changed
    by a fetch.
    """

    __tablename__ = "macro_events"
    __table_args__ = (
        UniqueConstraint("day", "kind", "title", name="uq_macro_events_day_kind_title"),
        CheckConstraint(
            "kind IN (" + ",".join(f"'{k}'" for k in MACRO_EVENT_KINDS) + ")",
            name="ck_macro_events_kind",
        ),
        CheckConstraint(
            "source IN (" + ",".join(f"'{s}'" for s in MACRO_EVENT_SOURCES) + ")",
            name="ck_macro_events_source",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    day: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    source_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    added_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"MacroEvent({self.day.isoformat()!r}, {self.kind!r})"


class MacroIndicator(Base):
    """One month of a released macro figure, from MOSPI's API (gap G28): all-India CPI inflation
    (combined, year on year) and IIP growth (general index, year on year), in per cent.

    `period` is the first day of the month the figure is for. The figure is MOSPI's own, never
    interpolated; a month MOSPI has not published is simply absent.
    """

    __tablename__ = "macro_indicators"
    __table_args__ = (
        UniqueConstraint("indicator", "period", name="uq_macro_indicators_indicator_period"),
        CheckConstraint(
            "indicator IN (" + ",".join(f"'{k}'" for k in MACRO_INDICATORS) + ")",
            name="ck_macro_indicators_indicator",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    indicator: Mapped[str] = mapped_column(String(32), nullable=False)
    period: Mapped[date] = mapped_column(Date, nullable=False)
    value: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    index_value: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    base_year: Mapped[str] = mapped_column(String(16), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"MacroIndicator({self.indicator!r}, {self.period.isoformat()!r})"
