"""orchestrator_trades and nse_daily_lists: the playbooks' paper trades, and NSE's day lists (Phase 3)

`orchestrator_trades`: one row per day trade a playbook took, from its entry to its exit, with
its costs and the odds it was taken on. `nse_daily_lists`: the F&O ban list and the results
calendar, by day, for the day-trading risk budget. Additive: two new tables.

Revision ID: e7a3c9d2b5f1
Revises: c4e8b1d7a2f6
Create Date: 2026-12-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e7a3c9d2b5f1"
down_revision: str | None = "c4e8b1d7a2f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "orchestrator_trades",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("mode", sa.String(length=8), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("playbook", sa.String(length=32), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("side", sa.String(length=4), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("entry_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("entry_price", sa.Float(), nullable=False),
        sa.Column("stop", sa.Float(), nullable=False),
        sa.Column("target", sa.Float(), nullable=False),
        sa.Column("flat_by", sa.String(length=5), nullable=False),
        sa.Column("status", sa.String(length=8), nullable=False),
        sa.Column("exit_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("exit_price", sa.Float(), nullable=True),
        sa.Column("exit_reason", sa.String(length=16), nullable=True),
        sa.Column("gross_pnl", sa.Float(), nullable=True),
        sa.Column("costs", sa.Float(), nullable=False),
        sa.Column("net_pnl", sa.Float(), nullable=True),
        sa.Column("mark_price", sa.Float(), nullable=True),
        sa.Column("mark_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("odds", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("details", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("mode IN ('paper','live','replay')", name="ck_orchestrator_trades_mode"),
        sa.CheckConstraint("side IN ('buy','sell')", name="ck_orchestrator_trades_side"),
        sa.CheckConstraint("status IN ('open','closed')", name="ck_orchestrator_trades_status"),
        sa.CheckConstraint("quantity > 0", name="ck_orchestrator_trades_quantity"),
    )
    op.create_index("ix_orchestrator_trades_day", "orchestrator_trades", ["day"])
    op.create_index("ix_orchestrator_trades_run_id", "orchestrator_trades", ["run_id"])
    op.create_table(
        "nse_daily_lists",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("symbols", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("source", sa.String(length=200), nullable=False),
        sa.Column("details", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column(
            "fetched_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("kind IN ('fno_ban','results')", name="ck_nse_daily_lists_kind"),
        sa.UniqueConstraint("kind", "day", name="uq_nse_daily_lists_kind_day"),
    )


def downgrade() -> None:
    op.drop_table("nse_daily_lists")
    op.drop_index("ix_orchestrator_trades_run_id", table_name="orchestrator_trades")
    op.drop_index("ix_orchestrator_trades_day", table_name="orchestrator_trades")
    op.drop_table("orchestrator_trades")
