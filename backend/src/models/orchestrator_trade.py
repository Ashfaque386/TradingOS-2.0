import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base


class OrchestratorTrade(Base):
    """One day trade the orchestrator's playbooks took (src.orchestrator.trading).

    Opened only after the exit plan, the Time Machine's odds, the size, the day-trading risk budget
    and (on a real day) the risk gate all passed; closed at the stop, the target or the flat-by
    time, whichever came first. `mode` is `paper` on a real day and `replay` for a recorded session
    played back (its rows share the replay's `run_id` and never count in the paper account). The
    paper rows are part of the paper account the kill switch measures (src.orchestration.equity).
    `mark_price` is the last minute's close while the trade is open.
    """

    __tablename__ = "orchestrator_trades"
    __table_args__ = (
        CheckConstraint("mode IN ('paper','live','replay')", name="ck_orchestrator_trades_mode"),
        CheckConstraint("side IN ('buy','sell')", name="ck_orchestrator_trades_side"),
        CheckConstraint("status IN ('open','closed')", name="ck_orchestrator_trades_status"),
        CheckConstraint("quantity > 0", name="ck_orchestrator_trades_quantity"),
        CheckConstraint(
            "instrument IN ('equity','future','option')", name="ck_orchestrator_trades_instrument"
        ),
        Index("ix_orchestrator_trades_day", "day"),
        Index("ix_orchestrator_trades_run_id", "run_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    mode: Mapped[str] = mapped_column(String(8), nullable=False)
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    playbook: Mapped[str] = mapped_column(String(32), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    side: Mapped[str] = mapped_column(String(4), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    entry_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    entry_price: Mapped[float] = mapped_column(Float, nullable=False)
    stop: Mapped[float] = mapped_column(Float, nullable=False)
    target: Mapped[float] = mapped_column(Float, nullable=False)
    flat_by: Mapped[str] = mapped_column(String(5), nullable=False)  # "HH:MM", IST
    status: Mapped[str] = mapped_column(String(8), nullable=False, default="open")
    exit_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    exit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    exit_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    gross_pnl: Mapped[float | None] = mapped_column(Float, nullable=True)
    costs: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    net_pnl: Mapped[float | None] = mapped_column(Float, nullable=True)
    mark_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    mark_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    odds: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    # Phase 4: what was traded. The stop, target, entry and exit prices above are the underlying's
    # (every playbook plans on it); the values below are the instrument's, a unit each.
    instrument: Mapped[str] = mapped_column(
        String(8), nullable=False, default="equity", server_default="equity"
    )
    contract: Mapped[str | None] = mapped_column(String(120), nullable=True)
    lot_size: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    legs: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    entry_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    exit_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    mark_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_source: Mapped[str | None] = mapped_column(String(300), nullable=True)
    modelled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
