"""journal_entries and screener_watchlist: the Screener's trade journal and watched stocks

The operator writes trades down in Screener > Journal, each linked to a copy of where the stock
stood on the Screener's board at the entry time; watched stocks raise a `scanner` alert when their
price reaches an order block. Both are analytics: the trading layer reads neither table. Additive:
two new tables, nothing else changes.

Revision ID: d2e6a9c4f1b8
Revises: c7a3f1e8b2d5
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d2e6a9c4f1b8"
down_revision: str | None = "c7a3f1e8b2d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "journal_entries",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("side", sa.String(length=8), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("entered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("entry_price", sa.Float(), nullable=False),
        sa.Column("exited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("exit_price", sa.Float(), nullable=True),
        sa.Column("tags", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("screener_context", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("screener_context_note", sa.String(length=200), nullable=True),
        sa.Column("created_by", sa.String(length=320), nullable=False),
        sa.Column("updated_by", sa.String(length=320), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint("side IN ('long','short')", name="ck_journal_entries_side"),
        sa.CheckConstraint("quantity > 0", name="ck_journal_entries_quantity"),
        sa.CheckConstraint("entry_price > 0", name="ck_journal_entries_entry_price"),
        sa.CheckConstraint(
            "(exited_at IS NULL) = (exit_price IS NULL)", name="ck_journal_entries_exit_pair"
        ),
        sa.CheckConstraint(
            "exit_price IS NULL OR exit_price > 0", name="ck_journal_entries_exit_price"
        ),
        sa.CheckConstraint(
            "exited_at IS NULL OR exited_at >= entered_at", name="ck_journal_entries_exit_after"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_journal_entries_entered_at", "journal_entries", ["entered_at"])
    op.create_index("ix_journal_entries_exited_at", "journal_entries", ["exited_at"])
    op.create_index("ix_journal_entries_symbol", "journal_entries", ["symbol"])
    op.create_table(
        "screener_watchlist",
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("added_by", sa.String(length=320), nullable=False),
        sa.Column(
            "added_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("symbol"),
    )


def downgrade() -> None:
    op.drop_table("screener_watchlist")
    op.drop_index("ix_journal_entries_symbol", table_name="journal_entries")
    op.drop_index("ix_journal_entries_exited_at", table_name="journal_entries")
    op.drop_index("ix_journal_entries_entered_at", table_name="journal_entries")
    op.drop_table("journal_entries")
