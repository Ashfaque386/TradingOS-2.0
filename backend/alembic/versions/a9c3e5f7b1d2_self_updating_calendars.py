"""self-updating calendars: where a holiday came from, and the dates a person left out

Additive: two columns on `nse_holidays`, one new table, and two check constraints that allow more
values than before ('mospi' as the source of a macro date; the two calendar fetches as pipelines).
Every holiday already there was entered by a person, which is what the new column's default says.

Revision ID: a9c3e5f7b1d2
Revises: f3b9d7e1a2c4
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a9c3e5f7b1d2"
down_revision: str | None = "f3b9d7e1a2c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PIPELINES = (
    "incremental_daily",
    "corporate_actions",
    "instrument_master",
    "intraday_minute",
    "bhavcopy_fallback",
    "catalog_refresh",
    "data_lake_backup",
    "history_backfill",
    "history_gap_repair",
    "fundamentals",
    "macro_data",
    "fo_universe",
    "fo_sectors",
)
_NEW_PIPELINES = ("nse_calendar", "macro_dates")


def _one_of(column: str, values: Sequence[str]) -> str:
    return f"{column} IN (" + ",".join(f"'{v}'" for v in values) + ")"


def _replace_check(table: str, name: str, condition: str) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, condition)


def upgrade() -> None:
    op.add_column(
        "nse_holidays",
        sa.Column("source", sa.String(length=16), nullable=False, server_default="settings"),
    )
    op.add_column("nse_holidays", sa.Column("source_url", sa.String(length=512), nullable=True))
    op.create_check_constraint(
        "ck_nse_holidays_source", "nse_holidays", _one_of("source", ("settings", "nse"))
    )
    _replace_check(
        "macro_events",
        "ck_macro_events_source",
        _one_of("source", ("rbi", "mospi", "settings")),
    )
    _replace_check(
        "market_data_provenance",
        "ck_market_data_provenance_pipeline",
        _one_of("pipeline", _PIPELINES + _NEW_PIPELINES),
    )
    op.create_table(
        "calendar_exclusions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("calendar", sa.String(length=8), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("source_url", sa.String(length=512), nullable=True),
        sa.Column("removed_by", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("calendar", "day", "kind", name="uq_calendar_exclusions_date"),
        sa.CheckConstraint(_one_of("calendar", ("nse", "macro")), name="ck_calendar_exclusions"),
    )


def downgrade() -> None:
    op.drop_table("calendar_exclusions")
    op.execute("DELETE FROM market_data_provenance WHERE pipeline IN ('nse_calendar','macro_dates')")
    _replace_check(
        "market_data_provenance",
        "ck_market_data_provenance_pipeline",
        _one_of("pipeline", _PIPELINES),
    )
    op.execute("DELETE FROM macro_events WHERE source = 'mospi'")
    _replace_check("macro_events", "ck_macro_events_source", _one_of("source", ("rbi", "settings")))
    op.drop_constraint("ck_nse_holidays_source", "nse_holidays", type_="check")
    op.drop_column("nse_holidays", "source_url")
    op.drop_column("nse_holidays", "source")
