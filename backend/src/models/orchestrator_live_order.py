import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, Float, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base

TICKET_STATUSES = (
    "waiting",  # for a person's yes, until it expires
    "approved",  # a person (or the live autonomy switch) said yes; being sent
    "submitted",  # at the broker
    "filled",
    "rejected",  # by the broker
    "cancelled",  # at the broker
    "failed",  # refused before the broker: a stale quote, the price moved, the kill switch...
    "expired",
    "declined",  # a person said no
    "dry_run",  # a dry run: every check passed; never sent
    "unknown",  # sent, or being sent, with no answer: looked for in the broker's order book
)


class OrchestratorLiveOrder(Base):
    """One live order the orchestrator wants (src.orchestrator.live, Phase 7): a ticket. An entry
    waits for a person's yes that names it, unless the live autonomy switch is on; an exit and a
    stop (which rests at the broker from the moment the entry fills) carry the yes it was given.
    Only the order the risk checks passed can be sent: the ticket keeps that order's fingerprint and
    the words that approve it."""

    __tablename__ = "orchestrator_live_orders"
    __table_args__ = (
        CheckConstraint(
            "status IN (" + ",".join(f"'{s}'" for s in TICKET_STATUSES) + ")",
            name="ck_orchestrator_live_orders_status",
        ),
        CheckConstraint("kind IN ('entry','exit','stop')", name="ck_orchestrator_live_orders_kind"),
        CheckConstraint("side IN ('buy','sell')", name="ck_orchestrator_live_orders_side"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    day: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    trade_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    side: Mapped[str] = mapped_column(String(4), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    product: Mapped[str] = mapped_column(String(8), nullable=False, default="MIS")
    code: Mapped[str] = mapped_column(String(8), nullable=False)
    phrase: Mapped[str] = mapped_column(String(128), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="waiting")
    autonomous: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    words: Mapped[str] = mapped_column(Text, nullable=False)
    plan: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    broker_name: Mapped[str | None] = mapped_column(String(32), nullable=True)
    broker_order_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    quote_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    fill_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    # How many of `quantity` filled, once the order has ended (a part when the rest was cancelled).
    filled_quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    filled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
