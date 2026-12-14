import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import CheckConstraint, Date, DateTime, String, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base


class OrchestratorReport(Base):
    """The playbooks' daily and weekly reports (src.orchestrator.reports, Phase 5): the paper
    trades of a period and what was skipped and why, in words and in numbers. One a kind, period
    and mode; written again replaces it."""

    __tablename__ = "orchestrator_reports"
    __table_args__ = (
        CheckConstraint("kind IN ('daily','weekly')", name="ck_orchestrator_reports_kind"),
        UniqueConstraint("kind", "period_start", "mode", name="uq_orchestrator_reports_period"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    mode: Mapped[str] = mapped_column(String(8), nullable=False, default="paper")
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    numbers: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
