"""ORM models for TikTok channels, videos, products, video-product links, and download jobs."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class TiktokChannel(Base):
    __tablename__ = "tiktok_channels"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    handle: Mapped[str] = mapped_column(Text, nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    display_name: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    nickname: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    sec_uid: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    tiktok_user_id: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    avatar_url: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    follower_count: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    heart_count: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    profile_video_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    max_videos: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("50"))
    only_with_products: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    min_views: Mapped[int | None] = mapped_column(Integer, nullable=True)
    crawl_status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'IDLE'"))
    crawl_error: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    last_crawl_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    last_new_videos: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    last_updated_videos: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    last_crawled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class TiktokVideo(Base):
    __tablename__ = "tiktok_videos"
    __table_args__ = (
        CheckConstraint("local_status IN ('REMOTE', 'DOWNLOADED', 'MIXED')", name="ck_tiktok_videos_local_status"),
        UniqueConstraint("user_id", "video_id", name="uq_tiktok_videos_user_video"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    channel_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tiktok_channels.id", ondelete="SET NULL"), nullable=True
    )
    video_id: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    duration_sec: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    cover_url: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    play_url: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    play_api_url: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    tt_chain_token: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    views: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    likes: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    comments: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    shares: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    has_shop_product: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("FALSE"))
    is_ec_video: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("FALSE"))
    local_status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'REMOTE'"))
    asset_id: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    mix_status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'NOT_DOWNLOADED'"))
    latest_render_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    latest_render_asset_id: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    last_preset_name: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    created_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class TiktokProduct(Base):
    __tablename__ = "tiktok_products"
    __table_args__ = (UniqueConstraint("user_id", "product_id", name="uq_tiktok_products_user_product"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    product_id: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    anchor_keyword: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    category_path: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    cover_url: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    images_json: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    selected_image_index: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    crop_box_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    auto_match_status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'PENDING'"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class TiktokVideoProduct(Base):
    __tablename__ = "tiktok_video_products"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "video_id"],
            ["tiktok_videos.user_id", "tiktok_videos.video_id"],
            ondelete="CASCADE",
            name="fk_tvp_video",
        ),
        ForeignKeyConstraint(
            ["user_id", "product_id"],
            ["tiktok_products.user_id", "tiktok_products.product_id"],
            ondelete="CASCADE",
            name="fk_tvp_product",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    video_id: Mapped[str] = mapped_column(Text, primary_key=True)
    product_id: Mapped[str] = mapped_column(Text, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class DownloadJob(Base):
    __tablename__ = "download_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('QUEUED', 'DOWNLOADING', 'COMPLETED', 'FAILED', 'CANCELLED')",
            name="ck_download_jobs_status",
        ),
        ForeignKeyConstraint(
            ["user_id", "video_id"],
            ["tiktok_videos.user_id", "tiktok_videos.video_id"],
            ondelete="CASCADE",
            name="fk_download_jobs_video",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    video_id: Mapped[str] = mapped_column(Text, nullable=False)
    device_machine_id: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'QUEUED'"))
    asset_id: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    byte_size: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    error: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
