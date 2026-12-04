"""ORM models for Publishing, Settings, and Activity Events."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class PublishCampaign(Base):
    __tablename__ = "publish_campaigns"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("shopee_accounts.id", ondelete="CASCADE"), nullable=False
    )
    channel_handles_json: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    daily_quota: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("5"))
    start_time_hhmm: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'08:00'"))
    end_time_hhmm: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'22:00'"))
    jitter_minutes: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("15"))
    caption_template: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'{product_title} {hashtags}'")
    )
    auto_attach_product: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("TRUE"))
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("TRUE"))
    last_scheduled_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class PublishJob(Base):
    __tablename__ = "publish_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('QUEUED','SCHEDULED','PREPARING_MIX','READY','RUNNING','RETRY_WAIT','PUBLISHED','DRYRUN_OK','FAILED','OUTCOME_UNKNOWN','CANCELLED')",
            name="ck_publish_jobs_status",
        ),
        ForeignKeyConstraint(
            ["user_id", "tiktok_video_id"],
            ["tiktok_videos.user_id", "tiktok_videos.video_id"],
            name="fk_publish_jobs_video",
        ),
        ForeignKeyConstraint(
            ["user_id", "preset_id"],
            ["mix_presets.user_id", "mix_presets.id"],
            name="fk_publish_jobs_preset",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("shopee_accounts.id", ondelete="CASCADE"), nullable=False
    )
    campaign_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("publish_campaigns.id", ondelete="SET NULL"), nullable=True
    )
    tiktok_video_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    local_asset_id: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    target_machine_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    preset_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    caption: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    shopee_products_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'QUEUED'"))
    checkpoint: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    target_date: Mapped[date] = mapped_column(Date, nullable=False)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    published_post_id: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    published_post_url: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    response_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    error_message: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class PublishJobTransition(Base):
    __tablename__ = "publish_job_transitions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("publish_jobs.id", ondelete="CASCADE"), nullable=False
    )
    from_status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    to_status: Mapped[str] = mapped_column(Text, nullable=False)
    checkpoint: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class UserSetting(Base):
    __tablename__ = "user_settings"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value_json: Mapped[Any] = mapped_column(JSONB, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ActivityEvent(Base):
    __tablename__ = "activity_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    level: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'INFO'"))
    area: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    action_status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    message: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    account_name: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    video_id: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    response_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
