import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, Float, Index, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base


class JournalEntry(Base):
    """A trade the operator writes down in Screener > Journal: what was bought or sold, when, at
    what price, and why (src.orchestration.screener_journal). Entered by a person, never by the
    system: no order is placed or read from here, and the trading layer never reads this table.

    `screener_context` is a copy of where the stock stood on the Screener's board at the entry
    time: the latest board at or before `entered_at` on that IST day (its time, whether it was the
    final board of the session, the side, rank and score, or why the stock was on neither board).
    A copy, so the entry keeps it whatever happens to the snapshot files. With no board to link to
    (none kept for that day, or none yet at that minute) it is empty and `screener_context_note`
    says why: nothing is made up.

    The P&L is the price difference times the quantity, gross of charges; an open entry (no exit
    yet) has none. `instrument` says what was traded (the cash market, futures or options: for
    options the prices are the premium), which is what the charges are estimated from;
    `actual_charges`, from the contract note, replaces the estimate when entered (gap P1).
    """

    __tablename__ = "journal_entries"
    __table_args__ = (
        CheckConstraint("side IN ('long','short')", name="ck_journal_entries_side"),
        CheckConstraint(
            "instrument IN ('equity','futures','options')", name="ck_journal_entries_instrument"
        ),
        CheckConstraint(
            "actual_charges IS NULL OR actual_charges >= 0",
            name="ck_journal_entries_actual_charges",
        ),
        CheckConstraint("quantity > 0", name="ck_journal_entries_quantity"),
        CheckConstraint("entry_price > 0", name="ck_journal_entries_entry_price"),
        CheckConstraint(
            "(exited_at IS NULL) = (exit_price IS NULL)", name="ck_journal_entries_exit_pair"
        ),
        CheckConstraint(
            "exit_price IS NULL OR exit_price > 0", name="ck_journal_entries_exit_price"
        ),
        CheckConstraint(
            "exited_at IS NULL OR exited_at >= entered_at", name="ck_journal_entries_exit_after"
        ),
        Index("ix_journal_entries_entered_at", "entered_at"),
        Index("ix_journal_entries_exited_at", "exited_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    instrument: Mapped[str] = mapped_column(
        String(8), nullable=False, default="equity", server_default="equity"
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    entered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    entry_price: Mapped[float] = mapped_column(Float, nullable=False)
    exited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    exit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    actual_charges: Mapped[float | None] = mapped_column(Float, nullable=True)
    tags: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    screener_context: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    screener_context_note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_by: Mapped[str] = mapped_column(String(320), nullable=False)
    updated_by: Mapped[str] = mapped_column(String(320), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"JournalEntry({self.symbol!r}, {self.side!r}, {self.entered_at.isoformat()!r})"


class ScreenerWatch(Base):
    """A stock the operator watches on the Screener: when its price reaches one of its order
    blocks, a `scanner` alert goes to the channels subscribed to that level
    (src.orchestration.screener_alerts). Analytics only: nothing here trades."""

    __tablename__ = "screener_watchlist"

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    added_by: Mapped[str] = mapped_column(String(320), nullable=False)
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"ScreenerWatch({self.symbol!r})"
