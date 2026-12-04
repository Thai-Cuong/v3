"""Pydantic schemas for Admin Shopee global accounts, UIDs, Usage, System Health, and Audit Logs."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, Field


class AdminUsageActionItem(BaseModel):
    provider: str
    action: str
    is_signed: bool
    units: int


class AdminUsageSummaryRow(BaseModel):
    usage_date: date
    user_id: uuid.UUID
    email: str
    plan_code: str
    tiktok_requests_used: int
    shopee_requests_used: int
    shopee_signs_used: int
    publish_total_used: int
    top_actions: list[AdminUsageActionItem]


class AdminUsageSummaryResponse(BaseModel):
    date_from: date
    date_to: date
    items: list[AdminUsageSummaryRow]
    total_tiktok_requests: int
    total_shopee_requests: int
    total_shopee_signs: int
    total_publish_used: int


class AdminShopeeUidRow(BaseModel):
    spc_u: str
    owner_user_id: uuid.UUID | None = None
    owner_email: str | None = None
    last_owner_user_id: uuid.UUID | None = None
    last_owner_email: str | None = None
    device_profile_name: str
    hw_model: str
    bound_at: datetime
    unbound_at: datetime | None = None
    cooldown_until: datetime | None = None


class AdminShopeeUidListResponse(BaseModel):
    items: list[AdminShopeeUidRow]
    total: int


class AdminReleaseUidResponse(BaseModel):
    spc_u: str
    device_profile_name: str
    released_from_user_id: uuid.UUID | None = None
    accounts_archived: int
    jobs_cancelled: int
    message: str


class AdminGlobalShopeeAccountRow(BaseModel):
    id: uuid.UUID
    owner_user_id: uuid.UUID
    owner_email: str
    owner_name: str
    owner_plan_code: str
    name: str
    username: str
    nickname: str
    spc_u: str
    shop_id: str
    affiliate_id: str
    cookie_status: str
    can_post_video: bool | None = None
    can_attach_cart: bool | None = None
    can_live: bool | None = None
    egress_mode: str
    device_model: str
    channel_video_count: int
    channel_total_views: int
    channel_total_likes: int
    orders_30d: int
    clicks_30d: int
    gmv_30d: float
    est_commission_30d: float
    net_commission_30d: float
    last_synced_at: datetime | None = None
    updated_at: datetime


class AdminGlobalShopeeAccountsResponse(BaseModel):
    items: list[AdminGlobalShopeeAccountRow]
    total: int
    limit: int
    offset: int


class AdminAuditLogRow(BaseModel):
    id: int
    admin_id: uuid.UUID | None = None
    admin_email: str | None = None
    action: str
    target_type: str
    target_id: str
    before_json: dict[str, Any] | None = None
    after_json: dict[str, Any] | None = None
    reason: str
    ip_address: str
    created_at: datetime


class AdminAuditLogsResponse(BaseModel):
    items: list[AdminAuditLogRow]
    total: int
    limit: int
    offset: int


class AdminSystemHealthResponse(BaseModel):
    status: str
    postgres_ok: bool
    redis_queue_ok: bool
    redis_cache_ok: bool
    signer_pool_ok: bool
    active_admins: int
    total_customers: int
    online_desktops: int
    checked_at: datetime
    details: dict[str, Any] = Field(default_factory=dict)
