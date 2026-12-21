from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List

from sqlalchemy import JSON, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.validators import utcnow
from app.db.session import Base


class CertificateType(Base):
    """A saved certificate kind ("Natural Gemstone", "Natural Rudraksha", …).

    `name` is the title printed at the top of the certificate; `fields` is the
    admin's list of rows: [{"id", "label", "icon", "enabled"}], in print order.
    Issued certificates keep their own copy of all of this, so editing or
    deleting a type never changes a certificate that was already issued.
    """

    __tablename__ = "certificate_types"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(60), unique=True, nullable=False)
    name_label: Mapped[str] = mapped_column(String(60), nullable=False)
    photo_label: Mapped[str] = mapped_column(String(60), nullable=False)
    fields: Mapped[List[Dict[str, Any]]] = mapped_column(JSON, nullable=False)
    position: Mapped[int] = mapped_column(Integer, default=0)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
