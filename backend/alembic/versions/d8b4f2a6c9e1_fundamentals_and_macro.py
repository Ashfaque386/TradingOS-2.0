"""company_fundamentals, macro_events, macro_indicators; two pipelines in the provenance check

Gap G28: the fundamentals, valuation and macro agents had no data. Quarterly results now come from
the XBRL of each company's integrated filing on NSE, released CPI and IIP figures from MOSPI's API,
past Monetary Policy Committee meetings from RBI's site, and upcoming macro dates from Settings.
Each fetch is recorded in `market_data_provenance` like every other pipeline, so its CHECK
constraint gains 'fundamentals' and 'macro_data'.

Revision ID: d8b4f2a6c9e1
Revises: c5f2a9d7e3b1
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d8b4f2a6c9e1"
down_revision: str | None = "c5f2a9d7e3b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD = (
    "'incremental_daily','corporate_actions','instrument_master',"
    "'intraday_minute','bhavcopy_fallback','catalog_refresh','data_lake_backup',"
    "'history_backfill','history_gap_repair'"
)
_NEW = _OLD + ",'fundamentals','macro_data'"
_CHECK = "ck_market_data_provenance_pipeline"
_PROVENANCE = "market_data_provenance"


def upgrade() -> None:
    op.create_table(
        "company_fundamentals",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("consolidated", sa.Boolean(), nullable=False),
        sa.Column("revenue", sa.Numeric(20, 2), nullable=True),
        sa.Column("revenue_basis", sa.String(length=32), nullable=False),
        sa.Column("net_profit", sa.Numeric(20, 2), nullable=True),
        sa.Column("eps_basic", sa.Numeric(14, 4), nullable=True),
        sa.Column("share_count", sa.Numeric(20, 0), nullable=True),
        sa.Column("audited", sa.Boolean(), nullable=True),
        sa.Column("filed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source", sa.String(length=48), nullable=False),
        sa.Column("filing_url", sa.String(length=512), nullable=False),
        sa.Column(
            "fetched_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "revenue_basis IN ('revenue_from_operations','total_income')",
            name="ck_company_fundamentals_revenue_basis",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "symbol", "period_end", "consolidated", name="uq_company_fundamentals_quarter"
        ),
    )
    op.create_index(
        op.f("ix_company_fundamentals_symbol"), "company_fundamentals", ["symbol"], unique=False
    )
    op.create_table(
        "macro_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("source_url", sa.String(length=512), nullable=True),
        sa.Column("added_by", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "kind IN ('rbi_policy','cpi','iip','gdp','other')", name="ck_macro_events_kind"
        ),
        sa.CheckConstraint("source IN ('rbi','settings')", name="ck_macro_events_source"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("day", "kind", "title", name="uq_macro_events_day_kind_title"),
    )
    op.create_index(op.f("ix_macro_events_day"), "macro_events", ["day"], unique=False)
    op.create_table(
        "macro_indicators",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("indicator", sa.String(length=32), nullable=False),
        sa.Column("period", sa.Date(), nullable=False),
        sa.Column("value", sa.Numeric(10, 2), nullable=False),
        sa.Column("index_value", sa.Numeric(10, 2), nullable=True),
        sa.Column("base_year", sa.String(length=16), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column(
            "fetched_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "indicator IN ('cpi_inflation','iip_growth')", name="ck_macro_indicators_indicator"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("indicator", "period", name="uq_macro_indicators_indicator_period"),
    )
    op.drop_constraint(_CHECK, _PROVENANCE, type_="check")
    op.create_check_constraint(_CHECK, _PROVENANCE, f"pipeline IN ({_NEW})")


def downgrade() -> None:
    # Rows written by the new pipelines would violate the old constraint: remove them first.
    op.execute(f"DELETE FROM {_PROVENANCE} WHERE pipeline IN ('fundamentals','macro_data')")
    op.drop_constraint(_CHECK, _PROVENANCE, type_="check")
    op.create_check_constraint(_CHECK, _PROVENANCE, f"pipeline IN ({_OLD})")
    op.drop_table("macro_indicators")
    op.drop_index(op.f("ix_macro_events_day"), table_name="macro_events")
    op.drop_table("macro_events")
    op.drop_index(op.f("ix_company_fundamentals_symbol"), table_name="company_fundamentals")
    op.drop_table("company_fundamentals")
