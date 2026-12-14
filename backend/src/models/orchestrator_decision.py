import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import CheckConstraint, Date, DateTime, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base


class OrchestratorDecision(Base):
    """One step the Trading Day Orchestrator took, and why (src.orchestrator).

    Append-only: the "why" feed on the Today screen and the daily report are read from here.
    `step` is what kind of step it was (the day's state changing, a setup seen, later the plan,
    the odds, the size, the risk gate, an order); `verdict` is how it came out, `reason` says it
    in one plain sentence, and `details` holds the numbers behind it. `agent` names the roster
    agent the step belongs to (`screener-agent`, `risk-manager` ...). `mode` is `paper`, `live`,
    or `replay` for a recorded session played back; a replay's rows share its `run_id` and its
    `at` is the session's own time, so they never mix with a real day.
    """

    __tablename__ = "orchestrator_decisions"
    __table_args__ = (
        CheckConstraint(
            "mode IN ('paper','live','dry_run','replay')", name="ck_orchestrator_decisions_mode"
        ),
        Index("ix_orchestrator_decisions_at", "at"),
        Index("ix_orchestrator_decisions_run_id", "run_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    mode: Mapped[str] = mapped_column(String(8), nullable=False)
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    step: Mapped[str] = mapped_column(String(24), nullable=False)
    verdict: Mapped[str] = mapped_column(String(24), nullable=False)
    agent: Mapped[str | None] = mapped_column(String(64), nullable=True)
    symbol: Mapped[str | None] = mapped_column(String(64), nullable=True)
    playbook: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
