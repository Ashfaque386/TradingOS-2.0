"""fo_underlyings: the F&O universe and its sectors; two pipelines in the provenance check

The Screener ranks every underlying with futures and options on NSE. The list and lot sizes come
from NSE's fo_mktlots.csv and each stock's sector from NSE Indices' Nifty Total Market file
(src/data/fo_universe.py). Each sync is recorded in `market_data_provenance`, so its CHECK
constraint gains 'fo_universe' and 'fo_sectors'.

Revision ID: c7a3f1e8b2d5
Revises: b4e9c2d7a1f3
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c7a3f1e8b2d5"
down_revision: str | None = "b4e9c2d7a1f3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD = (
    "'incremental_daily','corporate_actions','instrument_master',"
    "'intraday_minute','bhavcopy_fallback','catalog_refresh','data_lake_backup',"
    "'history_backfill','history_gap_repair','fundamentals','macro_data'"
)
_NEW = _OLD + ",'fo_universe','fo_sectors'"
_CHECK = "ck_market_data_provenance_pipeline"
_PROVENANCE = "market_data_provenance"


def upgrade() -> None:
    op.create_table(
        "fo_underlyings",
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("lot_size", sa.Integer(), nullable=True),
        sa.Column("lot_month", sa.String(length=8), nullable=True),
        sa.Column("sector", sa.String(length=64), nullable=True),
        sa.Column("sector_source", sa.String(length=120), nullable=True),
        sa.Column("sector_as_of", sa.Date(), nullable=True),
        sa.Column("listed", sa.Boolean(), nullable=False),
        sa.Column("list_source", sa.String(length=120), nullable=False),
        sa.Column("first_seen", sa.Date(), nullable=False),
        sa.Column("last_seen", sa.Date(), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint("kind IN ('index','stock')", name="ck_fo_underlyings_kind"),
        sa.PrimaryKeyConstraint("symbol"),
    )
    op.drop_constraint(_CHECK, _PROVENANCE, type_="check")
    op.create_check_constraint(_CHECK, _PROVENANCE, f"pipeline IN ({_NEW})")


def downgrade() -> None:
    # Rows written by the new pipelines would violate the old constraint: remove them first.
    op.execute(f"DELETE FROM {_PROVENANCE} WHERE pipeline IN ('fo_universe','fo_sectors')")
    op.drop_constraint(_CHECK, _PROVENANCE, type_="check")
    op.create_check_constraint(_CHECK, _PROVENANCE, f"pipeline IN ({_OLD})")
    op.drop_table("fo_underlyings")
