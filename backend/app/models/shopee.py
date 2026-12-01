"""ORM models for Shopee UID registry, Prewarmed Profiles, Device Profiles, Accounts, and Account Videos."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class ShopeeUidRegistry(Base):
    __tablename__ = "shopee_uid_registry"

    spc_u: Mapped[str] = mapped_column(Text, primary_key=True)
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    last_owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    device_profile_name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    hw_model: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    bound_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    unbound_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class PrewarmedProfile(Base):
    __tablename__ = "prewarmed_profiles"
    __table_args__ = (
        CheckConstraint("b1_len = 76", name="ck_prewarmed_profiles_b1_len"),
        CheckConstraint("status IN ('READY', 'ASSIGNED', 'CORRUPT')", name="ck_prewarmed_profiles_status"),
    )

    profile_name: Mapped[str] = mapped_column(Text, primary_key=True)
    hw_key: Mapped[str] = mapped_column(Text, nullable=False)
    hw_model: Mapped[str] = mapped_column(Text, nullable=False)
    android_id: Mapped[str] = mapped_column(Text, nullable=False)
    b1_len: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'READY'"))
    assigned_spc_u: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    assigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ShopeeDeviceProfile(Base):
    __tablename__ = "shopee_device_profiles"
    __table_args__ = (
        CheckConstraint("b1_len = 76", name="ck_shopee_device_profiles_b1_len"),
        UniqueConstraint("user_id", "profile_name", name="uq_shopee_device_profiles_user_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    profile_name: Mapped[str] = mapped_column(Text, nullable=False)
    spc_u: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    hw_model: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    android_id: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    properties_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    b1_len: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ShopeeAccount(Base):
    __tablename__ = "shopee_accounts"
    __table_args__ = (
        CheckConstraint("egress_mode IN ('pc_tunnel', 'proxy')", name="ck_shopee_accounts_egress_mode"),
        CheckConstraint(
            "no_cart_policy IN ('inherit', 'block', 'post_without_cart')",
            name="ck_shopee_accounts_no_cart_policy",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    spc_u: Mapped[str] = mapped_column(Text, nullable=False)
    username: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    nickname: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    avatar_url: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    shop_id: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    affiliate_id: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    cookie_raw_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    cookie_whitelist_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    cookie_preview: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    cookie_keys_json: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    has_spc_st: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("FALSE"))
    cookie_status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'UNKNOWN'"))
    cookie_error: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    egress_mode: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'pc_tunnel'"))
    proxy_url_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    proxy_meta_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    device_profile_name: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    device_model: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    device_android_id: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    permissions_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    finance_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    perf_30d_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    notifications_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    notifications_read_ids_json: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    daily_quota: Mapped[int | None] = mapped_column(Integer, nullable=True)
    perf_range: Mapped[str | None] = mapped_column(Text, nullable=True)
    no_cart_policy: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'inherit'"))
    group_name: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("TRUE"))
    requires_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("FALSE"))
    min_interval_sec: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    timeline_next_cursor: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    timeline_has_more: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("FALSE"))
    notes: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ShopeeAccountVideo(Base):
    __tablename__ = "shopee_account_videos"
    __table_args__ = (UniqueConstraint("user_id", "account_id", "post_id", name="uq_shopee_account_videos"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("shopee_accounts.id", ondelete="CASCADE"), nullable=False
    )
    post_id: Mapped[str] = mapped_column(Text, nullable=False)
    video_id: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    caption: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    cover_url: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    video_url: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    products_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    products_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    stats_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
