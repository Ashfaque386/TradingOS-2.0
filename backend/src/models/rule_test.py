import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base


class RuleTest(Base):
    """One trading rule with one set of settings, tested once on years of prices
    (src.orchestrator.rule_tests). `key` names the rule, what it was tested on and its settings;
    `version` is the test code's: the same test runs again only when that changes, so a rule's
    hidden year is looked at once. A pass changes nothing by itself."""

    __tablename__ = "rule_tests"
    __table_args__ = (
        UniqueConstraint("key", "version", name="uq_rule_tests_key_version"),
        CheckConstraint("status IN ('waiting','done','failed')", name="ck_rule_tests_status"),
        CheckConstraint("source IN ('standard','agent')", name="ck_rule_tests_source"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    key: Mapped[str] = mapped_column(String(300), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    rule: Mapped[str] = mapped_column(String(32), nullable=False)
    universe: Mapped[str] = mapped_column(String(16), nullable=False)
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    why: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    status: Mapped[str] = mapped_column(String(8), nullable=False, default="waiting")
    passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    results: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
