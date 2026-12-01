"""ORM models for Shopee products, product matches, and match audit."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class ShopeeProduct(Base):
    __tablename__ = "shopee_products"
    __table_args__ = (UniqueConstraint("user_id", "external_id", name="uq_shopee_products_user_ext"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    external_id: Mapped[str] = mapped_column(Text, nullable=False)
    item_id: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    shop_id: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    shop_name: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    is_mall: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("FALSE"))
    title: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    price_vnd: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    sold_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    rating_star: Mapped[Decimal] = mapped_column(Numeric(3, 2), nullable=False, server_default=text("0"))
    comm_rate: Mapped[Decimal] = mapped_column(Numeric(6, 4), nullable=False, server_default=text("0"))
    offer_link: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    image_url: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    images_json: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ProductMatch(Base):
    __tablename__ = "product_matches"
    __table_args__ = (
        CheckConstraint(
            "status IN ('CONFIRMED', 'REVIEW', 'REJECTED', 'INVALIDATED')",
            name="ck_product_matches_status",
        ),
        UniqueConstraint("user_id", "tiktok_product_id", "shopee_product_id", name="uq_product_matches_pair"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    tiktok_product_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tiktok_products.id", ondelete="CASCADE"), nullable=False
    )
    shopee_product_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("shopee_products.id", ondelete="CASCADE"), nullable=False
    )
    confidence: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False, server_default=text("0"))
    image_score: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False, server_default=text("0"))
    text_score: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False, server_default=text("0"))
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'REVIEW'"))
    source: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'hybrid'"))
    image_index: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    crop_box_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class MatchAudit(Base):
    __tablename__ = "match_audit"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    tiktok_product_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    shopee_product_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    old_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    new_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    meta_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
