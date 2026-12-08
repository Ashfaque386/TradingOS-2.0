"""journal_entries.instrument and .actual_charges: charges in the Screener's journal (gap P1)

A journal trade now says what was traded (the cash market, futures or options), which is what its
charges are estimated from, and can carry the charges the contract note shows, which replace the
estimate. Additive: two columns; every existing entry becomes a cash-market trade with no actual
charges entered, which is what the journal assumed until now.

Revision ID: a9d4c2f7e1b3
Revises: d2e6a9c4f1b8
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a9d4c2f7e1b3"
down_revision: str | None = "d2e6a9c4f1b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "journal_entries",
        sa.Column("instrument", sa.String(length=8), nullable=False, server_default="equity"),
    )
    op.add_column("journal_entries", sa.Column("actual_charges", sa.Float(), nullable=True))
    op.create_check_constraint(
        "ck_journal_entries_instrument",
        "journal_entries",
        "instrument IN ('equity','futures','options')",
    )
    op.create_check_constraint(
        "ck_journal_entries_actual_charges",
        "journal_entries",
        "actual_charges IS NULL OR actual_charges >= 0",
    )


def downgrade() -> None:
    op.drop_constraint("ck_journal_entries_actual_charges", "journal_entries", type_="check")
    op.drop_constraint("ck_journal_entries_instrument", "journal_entries", type_="check")
    op.drop_column("journal_entries", "actual_charges")
    op.drop_column("journal_entries", "instrument")
