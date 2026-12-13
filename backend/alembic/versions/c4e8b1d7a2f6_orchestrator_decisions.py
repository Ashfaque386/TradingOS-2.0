"""orchestrator_decisions: the Trading Day Orchestrator's decision log (Phase 2)

Every step the orchestrator takes, with its verdict and reason: the "why" feed on the Today
screen and the daily report read it. Additive: one new table.

Revision ID: c4e8b1d7a2f6
Revises: a9d4c2f7e1b3
Create Date: 2026-12-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c4e8b1d7a2f6"
down_revision: str | None = "a9d4c2f7e1b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "orchestrator_decisions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("mode", sa.String(length=8), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("step", sa.String(length=24), nullable=False),
        sa.Column("verdict", sa.String(length=24), nullable=False),
        sa.Column("agent", sa.String(length=64), nullable=True),
        sa.Column("symbol", sa.String(length=64), nullable=True),
        sa.Column("playbook", sa.String(length=64), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("details", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column(
            "recorded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "mode IN ('paper','live','replay')", name="ck_orchestrator_decisions_mode"
        ),
    )
    op.create_index("ix_orchestrator_decisions_at", "orchestrator_decisions", ["at"])
    op.create_index("ix_orchestrator_decisions_run_id", "orchestrator_decisions", ["run_id"])


def downgrade() -> None:
    op.drop_index("ix_orchestrator_decisions_run_id", table_name="orchestrator_decisions")
    op.drop_index("ix_orchestrator_decisions_at", table_name="orchestrator_decisions")
    op.drop_table("orchestrator_decisions")
