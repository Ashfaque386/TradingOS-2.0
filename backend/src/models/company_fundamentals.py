import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base


class CompanyFundamentals(Base):
    """One quarter of a listed company's reported results (gap G28), read from the XBRL file of
    its integrated filing on NSE (src/data/fundamentals.py).

    The figures are the filing's own, in rupees, for the quarter alone (not year to date). A figure
    the filing does not carry is null, never estimated. `revenue_basis` says which line `revenue`
    is: revenue from operations for most companies, total income for a bank (whose results format
    has no revenue-from-operations line). `share_count` is the filing's paid-up capital over its
    face value.
    """

    __tablename__ = "company_fundamentals"
    __table_args__ = (
        UniqueConstraint(
            "symbol", "period_end", "consolidated", name="uq_company_fundamentals_quarter"
        ),
        CheckConstraint(
            "revenue_basis IN ('revenue_from_operations','total_income')",
            name="ck_company_fundamentals_revenue_basis",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    consolidated: Mapped[bool] = mapped_column(Boolean, nullable=False)
    revenue: Mapped[Decimal | None] = mapped_column(Numeric(20, 2), nullable=True)
    revenue_basis: Mapped[str] = mapped_column(String(32), nullable=False)
    net_profit: Mapped[Decimal | None] = mapped_column(Numeric(20, 2), nullable=True)
    eps_basic: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    # Paid-up equity capital over face value, from the same filing: what tells a quarter before a
    # split or bonus from one after it (src.data.fundamentals.trailing_eps).
    share_count: Mapped[Decimal | None] = mapped_column(Numeric(20, 0), nullable=True)
    audited: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    filed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source: Mapped[str] = mapped_column(String(48), nullable=False)
    filing_url: Mapped[str] = mapped_column(String(512), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"CompanyFundamentals({self.symbol!r}, {self.period_end.isoformat()!r})"
