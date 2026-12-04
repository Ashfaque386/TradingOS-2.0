from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base


class EncryptionKeyCustody(Base):
    """An administrator's word that the encryption key with this fingerprint is stored somewhere
    other than this machine (src.security.key_custody). One row per key; a new key asks again."""

    __tablename__ = "encryption_key_custody"

    fingerprint: Mapped[str] = mapped_column(String(16), primary_key=True)
    confirmed_by: Mapped[str] = mapped_column(String(64), nullable=False)
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    def __repr__(self) -> str:
        return f"EncryptionKeyCustody({self.fingerprint!r})"
