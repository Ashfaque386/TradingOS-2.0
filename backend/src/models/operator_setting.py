from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base


class OperatorSetting(Base):
    """A value an administrator set in Settings > Operating values, kept across restarts.

    The keys are fields of `src.core.config.Settings` listed in `src.core.operator_settings`. A row
    replaces the environment's (or the code's) value for that field from startup on, and the
    moment it is saved; deleting it ("restore the default") puts that value back. The operator
    configures the app here, not through `.env`.
    """

    __tablename__ = "operator_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    # JSON so a number, a choice and "not set" (null) are all one column.
    value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    updated_by: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"OperatorSetting({self.key!r})"
