"""encryption_key_custody: who said the encryption key is kept off this machine, and when

SECRETS_ENCRYPTION_KEY is in no backup, on purpose. An administrator now confirms, once per key
(named by a fingerprint), that it is stored elsewhere; until then an engine alert stays open.

Revision ID: c5f2a9d7e3b1
Revises: b3e8f1a6c2d4
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c5f2a9d7e3b1"
down_revision: str | None = "b3e8f1a6c2d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "encryption_key_custody",
        sa.Column("fingerprint", sa.String(length=16), nullable=False),
        sa.Column("confirmed_by", sa.String(length=64), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("fingerprint"),
    )


def downgrade() -> None:
    op.drop_table("encryption_key_custody")
