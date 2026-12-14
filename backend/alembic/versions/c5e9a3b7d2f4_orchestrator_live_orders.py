"""orchestrator_live_orders: the orchestrator's live order tickets (Phase 7)

Additive: one new table.

Revision ID: c5e9a3b7d2f4
Revises: b4d8f2a6c1e7
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c5e9a3b7d2f4"
down_revision: str | None = "b4d8f2a6c1e7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUSES = (
    "waiting", "approved", "submitted", "filled", "rejected", "cancelled", "failed", "expired",
    "declined",
)  # fmt: skip


def upgrade() -> None:
    op.create_table(
        "orchestrator_live_orders",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("trade_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("side", sa.String(length=4), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("product", sa.String(length=8), nullable=False),
        sa.Column("code", sa.String(length=8), nullable=False),
        sa.Column("phrase", sa.String(length=128), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=12), nullable=False),
        sa.Column("autonomous", sa.Boolean(), nullable=False),
        sa.Column("words", sa.Text(), nullable=False),
        sa.Column("plan", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_by", sa.String(length=128), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("broker_name", sa.String(length=32), nullable=True),
        sa.Column("broker_order_id", sa.String(length=128), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("quote_price", sa.Float(), nullable=True),
        sa.Column("fill_price", sa.Float(), nullable=True),
        sa.Column("filled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN (" + ",".join(f"'{s}'" for s in STATUSES) + ")",
            name="ck_orchestrator_live_orders_status",
        ),
        sa.CheckConstraint("kind IN ('entry','exit')", name="ck_orchestrator_live_orders_kind"),
        sa.CheckConstraint("side IN ('buy','sell')", name="ck_orchestrator_live_orders_side"),
    )
    op.create_index("ix_orchestrator_live_orders_day", "orchestrator_live_orders", ["day"])


def downgrade() -> None:
    op.drop_index("ix_orchestrator_live_orders_day", table_name="orchestrator_live_orders")
    op.drop_table("orchestrator_live_orders")
