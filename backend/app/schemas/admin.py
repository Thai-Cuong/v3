"""Pydantic schemas for Admin RBAC endpoints (all 64-bit IDs strictly `str`)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.auth import UserProfile


class AdminCustomLimitsPayload(BaseModel):
    max_shopee_accounts: int | None = Field(default=None, gt=0)
    daily_publish_per_account: int | None = Field(default=None, gt=0)
    daily_api_units_limit: int | None = Field(default=None, gt=0)
    max_tiktok_channels: int | None = Field(default=None, gt=0)
    max_desktop_devices: int | None = Field(default=None, gt=0)
    max_new_channels_per_day: int | None = Field(default=None, gt=0)
    tiktok_crawls_per_hour: int | None = Field(default=None, gt=0)


class AdminUserOverviewRow(BaseModel):
    id: uuid.UUID
    email: str
    name: str
    role: str
    email_verified: bool
    plan_code: str
    plan_display_name: str
    plan_expires_at: datetime | None = None
    is_suspended: bool
    created_at: datetime
    shopee_accounts_count: int
    tiktok_requests_used: int
    shopee_requests_used: int
    shopee_signs_used: int
    publish_total_used: int
    daily_api_units_limit: int
    custom_limits: dict[str, int] = Field(default_factory=dict)
    abuse_flags: list[str] = Field(default_factory=list)


class AdminUsersListResponse(BaseModel):
    items: list[AdminUserOverviewRow]
    total: int
    limit: int
    offset: int
    usage_date: date


class AdminUpdateUserPlanRequest(BaseModel):
    plan_code: str | None = Field(default=None, min_length=1, max_length=32)
    plan_expires_at: datetime | None = None
    clear_plan_expiry: bool = False
    duration_days: int | None = Field(default=None, ge=1, le=3650)
    apply_plan_default_duration: bool | None = None
    is_suspended: bool | None = None
    custom_limits: AdminCustomLimitsPayload | None = None
    clear_custom_limits: bool = False


class AdminUpdateUserPlanResponse(BaseModel):
    user: UserProfile
    sessions_revoked: int
    ws_disconnected: bool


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


class PlanResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: str
    display_name: str
    max_shopee_accounts: int
    daily_publish_per_account: int
    daily_api_units_limit: int
    max_tiktok_channels: int
    max_desktop_devices: int
    price_vnd_monthly: int
    is_active: bool
    duration_days: int | None = None
    users_count: int = 0
    extra_limits_json: dict[str, Any] = Field(default_factory=dict)
    max_new_channels_per_day: int = 3
    tiktok_crawl_cooldown_sec: int = 180
    tiktok_crawls_per_hour: int = 10
    created_at: datetime


class AdminPlansListResponse(BaseModel):
    items: list[PlanResponse]


class AdminCreatePlanRequest(BaseModel):
    code: str = Field(..., min_length=2, max_length=32, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    display_name: str = Field(..., min_length=1, max_length=64)
    max_shopee_accounts: int = Field(..., gt=0)
    daily_publish_per_account: int = Field(..., gt=0)
    daily_api_units_limit: int = Field(..., gt=0)
    max_tiktok_channels: int = Field(..., gt=0)
    max_desktop_devices: int = Field(..., gt=0)
    price_vnd_monthly: int = Field(default=0, ge=0)
    is_active: bool = True
    duration_days: int | None = Field(default=None, ge=0, le=3650)
    max_new_channels_per_day: int = Field(default=3, gt=0)
    tiktok_crawl_cooldown_sec: int = Field(default=180, ge=0)
    tiktok_crawls_per_hour: int = Field(default=10, gt=0)


class AdminUpdatePlanRequest(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=64)
    max_shopee_accounts: int | None = Field(default=None, gt=0)
    daily_publish_per_account: int | None = Field(default=None, gt=0)
    daily_api_units_limit: int | None = Field(default=None, gt=0)
    max_tiktok_channels: int | None = Field(default=None, gt=0)
    max_desktop_devices: int | None = Field(default=None, gt=0)
    price_vnd_monthly: int | None = Field(default=None, ge=0)
    is_active: bool | None = None
    duration_days: int | None = Field(default=None, ge=0, le=3650)
    clear_duration: bool | None = None
    max_new_channels_per_day: int | None = Field(default=None, gt=0)
    tiktok_crawl_cooldown_sec: int | None = Field(default=None, ge=0)
    tiktok_crawls_per_hour: int | None = Field(default=None, gt=0)


class AdminDeletePlanResponse(BaseModel):
    deleted_code: str
    reassigned_users_count: int
    fallback_plan_code: str = "free"
    message: str


class AdminShopeeRecentVideoItem(BaseModel):
    post_id: str
    video_id: str
    caption: str
    cover_url: str
    video_url: str
    products_count: int
    views: int
    likes: int
    comments: int
    shares: int
    posted_at: datetime | None = None


class AdminUserShopeeAccountDetail(BaseModel):
    id: uuid.UUID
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
    affiliate_frozen_reason: str
    payment_status: str
    tax_status: str
    egress_mode: str
    device_model: str
    daily_quota: int
    published_today: int
    orders_30d: int
    clicks_30d: int
    gmv_30d: float
    est_commission_30d: float
    net_commission_30d: float
    channel_video_count: int
    channel_total_views: int
    channel_total_likes: int
    unread_notifications: int
    last_synced_at: datetime | None = None
    recent_videos: list[AdminShopeeRecentVideoItem]


class AdminUserTiktokChannelItem(BaseModel):
    id: uuid.UUID
    handle: str
    display_name: str
    follower_count: int
    video_count_saved: int
    downloaded_video_count: int
    mixed_video_count: int
    crawl_status: str
    crawl_error: str
    last_crawled_at: datetime | None = None


class AdminUserDesktopDeviceItem(BaseModel):
    machine_id: str
    hostname: str
    os_label: str
    app_version: str
    is_online: bool
    last_seen_at: datetime | None = None


class AdminWorkspaceUserInfo(BaseModel):
    id: uuid.UUID
    email: str
    name: str
    role: str
    email_verified: bool
    plan_code: str
    plan_display_name: str
    plan_expires_at: datetime | None = None
    custom_limits: dict[str, int] = Field(default_factory=dict)
    is_suspended: bool
    created_at: datetime


class AdminWorkspaceSummary(BaseModel):
    orders_30d: int
    clicks_30d: int
    gmv_30d: float
    est_commission_30d: float
    net_commission_30d: float
    shopee_accounts_count: int
    tiktok_channels_count: int
    total_videos_count: int


class AdminUserWorkspaceResponse(BaseModel):
    user: AdminWorkspaceUserInfo
    summary: AdminWorkspaceSummary
    shopee_accounts: list[AdminUserShopeeAccountDetail]
    tiktok_channels: list[AdminUserTiktokChannelItem]
    desktop_devices: list[AdminUserDesktopDeviceItem]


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
