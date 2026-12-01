"""ORM model for Desktop Companion devices."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class DesktopDevice(Base):
    __tablename__ = "desktop_devices"
    __table_args__ = (UniqueConstraint("user_id", "machine_id", name="uq_desktop_devices_user_machine"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    machine_id: Mapped[str] = mapped_column(Text, nullable=False)
    hostname: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    os_label: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    app_version: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    token_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    preview_addr: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    is_online: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("FALSE"))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
