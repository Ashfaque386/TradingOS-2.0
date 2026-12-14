"""orchestrator_reports: the playbooks' daily and weekly reports (Phase 5)

Additive: one new table.

Revision ID: a3c7e9b1d5f2
Revises: f2b8d4a6c9e3
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a3c7e9b1d5f2"
down_revision: str | None = "f2b8d4a6c9e3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "orchestrator_reports",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("mode", sa.String(length=8), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("numbers", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("kind IN ('daily','weekly')", name="ck_orchestrator_reports_kind"),
        sa.UniqueConstraint("kind", "period_start", "mode", name="uq_orchestrator_reports_period"),
    )


def downgrade() -> None:
    op.drop_table("orchestrator_reports")
