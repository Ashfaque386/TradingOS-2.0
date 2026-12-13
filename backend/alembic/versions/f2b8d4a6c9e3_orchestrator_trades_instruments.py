"""orchestrator_trades: what was traded (Phase 4: futures and options)

The instrument (equity, future, option), its contract in words, lot size, option legs, the
instrument's own entry, exit and mark values a unit, where its prices came from, and whether they
were modelled. Additive: new columns, the existing rows are equity trades.

Revision ID: f2b8d4a6c9e3
Revises: e7a3c9d2b5f1
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f2b8d4a6c9e3"
down_revision: str | None = "e7a3c9d2b5f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "orchestrator_trades",
        sa.Column("instrument", sa.String(length=8), nullable=False, server_default="equity"),
    )
    op.add_column("orchestrator_trades", sa.Column("contract", sa.String(length=120), nullable=True))
    op.add_column(
        "orchestrator_trades",
        sa.Column("lot_size", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "orchestrator_trades",
        sa.Column("legs", postgresql.JSONB(), nullable=False, server_default="[]"),
    )
    op.add_column("orchestrator_trades", sa.Column("entry_value", sa.Float(), nullable=True))
    op.add_column("orchestrator_trades", sa.Column("exit_value", sa.Float(), nullable=True))
    op.add_column("orchestrator_trades", sa.Column("mark_value", sa.Float(), nullable=True))
    op.add_column(
        "orchestrator_trades", sa.Column("price_source", sa.String(length=300), nullable=True)
    )
    op.add_column(
        "orchestrator_trades",
        sa.Column("modelled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.create_check_constraint(
        "ck_orchestrator_trades_instrument",
        "orchestrator_trades",
        "instrument IN ('equity','future','option')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_orchestrator_trades_instrument", "orchestrator_trades", type_="check")
    for column in (
        "modelled",
        "price_source",
        "mark_value",
        "exit_value",
        "entry_value",
        "legs",
        "lot_size",
        "contract",
        "instrument",
    ):
        op.drop_column("orchestrator_trades", column)
