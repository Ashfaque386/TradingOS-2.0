"""A live trade's stop as an order at the broker, and an order whose answer was lost

Widens two check constraints of the live orders: a ticket may be a `stop`, and its status may be
`unknown` (sent, or being sent, with no answer yet). Adds how much of an order filled.

Revision ID: c7f2a9d5e1b4
Revises: b6e1d4f8a3c9
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c7f2a9d5e1b4"
down_revision: str | None = "b6e1d4f8a3c9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "orchestrator_live_orders"
STATUSES = (
    "waiting", "approved", "submitted", "filled", "rejected", "cancelled", "failed", "expired",
    "declined", "dry_run",
)  # fmt: skip


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ",".join(f"'{v}'" for v in values) + ")"


def _checks(kinds: tuple[str, ...], statuses: tuple[str, ...]) -> None:
    for name, condition in (("status", _in("status", statuses)), ("kind", _in("kind", kinds))):
        op.drop_constraint(f"ck_{TABLE}_{name}", TABLE, type_="check")
        op.create_check_constraint(f"ck_{TABLE}_{name}", TABLE, condition)


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("filled_quantity", sa.Integer(), nullable=True))
    _checks(("entry", "exit", "stop"), (*STATUSES, "unknown"))


def downgrade() -> None:
    op.execute("DELETE FROM orchestrator_live_orders WHERE kind = 'stop' OR status = 'unknown'")
    _checks(("entry", "exit"), STATUSES)
    op.drop_column(TABLE, "filled_quantity")
