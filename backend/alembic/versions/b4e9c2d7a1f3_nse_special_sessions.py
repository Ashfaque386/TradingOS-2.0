"""nse_special_sessions: trading sessions outside 09:15-15:30 IST, entered in Settings

NSE announces sessions outside its regular hours by circular: Muhurat trading on Diwali, Saturday
sessions for a switch-over to its disaster-recovery site. An administrator enters them in
Settings > NSE holidays; the Screener's session clock honours them. The trading layer's market
hours do not read this table.

Revision ID: b4e9c2d7a1f3
Revises: d8b4f2a6c9e1
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b4e9c2d7a1f3"
down_revision: str | None = "d8b4f2a6c9e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "nse_special_sessions",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("opens", sa.Time(), nullable=False),
        sa.Column("closes", sa.Time(), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("added_by", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("day", "opens"),
    )


def downgrade() -> None:
    op.drop_table("nse_special_sessions")
