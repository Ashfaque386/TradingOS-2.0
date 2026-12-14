"""The orchestrator's dry run (one pipeline, stage B): a decision's mode and a ticket's status

Widens two check constraints: decisions may be `dry_run`, and a ticket may end `dry_run`.

Revision ID: d6f0b4c8e3a5
Revises: c5e9a3b7d2f4
Create Date: 2026-12-15
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d6f0b4c8e3a5"
down_revision: str | None = "c5e9a3b7d2f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUSES = (
    "waiting", "approved", "submitted", "filled", "rejected", "cancelled", "failed", "expired",
    "declined",
)  # fmt: skip


def _statuses(extra: tuple[str, ...]) -> str:
    return "status IN (" + ",".join(f"'{s}'" for s in STATUSES + extra) + ")"


def upgrade() -> None:
    op.drop_constraint("ck_orchestrator_decisions_mode", "orchestrator_decisions", type_="check")
    op.create_check_constraint(
        "ck_orchestrator_decisions_mode",
        "orchestrator_decisions",
        "mode IN ('paper','live','dry_run','replay')",
    )
    op.drop_constraint(
        "ck_orchestrator_live_orders_status", "orchestrator_live_orders", type_="check"
    )
    op.create_check_constraint(
        "ck_orchestrator_live_orders_status", "orchestrator_live_orders", _statuses(("dry_run",))
    )


def downgrade() -> None:
    op.execute("DELETE FROM orchestrator_decisions WHERE mode = 'dry_run'")
    op.execute("DELETE FROM orchestrator_live_orders WHERE status = 'dry_run'")
    op.drop_constraint("ck_orchestrator_decisions_mode", "orchestrator_decisions", type_="check")
    op.create_check_constraint(
        "ck_orchestrator_decisions_mode",
        "orchestrator_decisions",
        "mode IN ('paper','live','replay')",
    )
    op.drop_constraint(
        "ck_orchestrator_live_orders_status", "orchestrator_live_orders", type_="check"
    )
    op.create_check_constraint(
        "ck_orchestrator_live_orders_status", "orchestrator_live_orders", _statuses(())
    )
