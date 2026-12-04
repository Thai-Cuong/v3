"""Pydantic schemas for Admin customer management, workspace inspection & plans."""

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
    tiktok_crawl_cooldown_sec: int | None = Field(default=None, ge=0)
    tiktok_crawls_per_hour: int | None = Field(default=None, gt=0)


class AdminUserOverviewRow(BaseModel):
    id: uuid.UUID
    email: str
    name: str
    email_verified: bool
    plan_code: str
    plan_display_name: str
    plan_expires_at: datetime | None = None
    is_suspended: bool
    suspended_reason: str = ""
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
    suspended_reason: str | None = Field(default=None, max_length=500)
    reason: str = Field(default="", max_length=500)
    custom_limits: AdminCustomLimitsPayload | None = None
    clear_custom_limits: bool = False


class AdminUpdateUserPlanResponse(BaseModel):
    user: UserProfile
    sessions_revoked: int
    ws_disconnected: bool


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
    fair_use_json: dict[str, Any] = Field(default_factory=dict)
    max_new_channels_per_day: int = 3
    tiktok_crawl_cooldown_sec: int = 180
    tiktok_crawls_per_hour: int = 10
    created_at: datetime
    updated_at: datetime | None = None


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
    reason: str = Field(default="", max_length=500)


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
    reason: str = Field(default="", max_length=500)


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
    create_time: int = 0
    posted_at: datetime | None = None


class AdminShopeeAccountNotificationItem(BaseModel):
    action_id: str
    action_cate: int = 0
    action_type: int = 0
    title: str
    content: str
    images: list[str] = Field(default_factory=list)
    createtime: int = 0
    is_unread: bool = False
    url: str = ""


class AdminShopeeAccountFullDetail(BaseModel):
    id: uuid.UUID
    name: str
    username: str
    nickname: str
    avatar_url: str = ""
    spc_u: str
    shop_id: str
    affiliate_id: str
    email_masked: str = ""
    phone_masked: str = ""
    notes: str = ""
    enabled: bool = True
    cookie_status: str
    cookie_error: str = ""
    cookie_keys: list[str] = Field(default_factory=list)
    has_spc_st: bool = False
    egress_mode: str
    proxy_status: str = "DIRECT"
    proxy_ip: str = ""
    proxy_isp: str = ""
    proxy_country: str = ""
    device_profile_name: str = ""
    device_model: str = ""
    device_android_id: str = ""
    can_post_video: bool | None = None
    can_attach_cart: bool | None = None
    can_live: bool | None = None
    affiliate_frozen_reason: str = ""
    payment_status: str = "UNKNOWN"
    tax_status: str = "UNKNOWN"
    tax_code_tin: str = ""
    bank_account_name: str = ""
    mcn_status: str = "none"
    mcn_name: str = ""
    mcn_fee_rate: float = 0.0
    mcn_end_at: str = ""
    mcn_pending: list[dict[str, Any]] = Field(default_factory=list)
    daily_quota: int = 0
    published_today: int = 0
    perf_range: str = "30d"
    no_cart_policy: str = "inherit"
    orders_30d: int = 0
    clicks_30d: int = 0
    gmv_30d: float = 0.0
    est_commission_30d: float = 0.0
    net_commission_30d: float = 0.0
    channel_video_count: int = 0
    channel_total_views: int = 0
    channel_total_likes: int = 0
    unread_notifications: int = 0
    last_checked_at: datetime | None = None
    last_synced_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    videos: list[AdminShopeeRecentVideoItem] = Field(default_factory=list)
    notifications: list[AdminShopeeAccountNotificationItem] = Field(default_factory=list)


class AdminShopeeAccountFullDetailResponse(BaseModel):
    owner: AdminWorkspaceUserInfo
    account: AdminShopeeAccountFullDetail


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
    email_verified: bool
    plan_code: str
    plan_display_name: str
    plan_expires_at: datetime | None = None
    custom_limits: dict[str, int] = Field(default_factory=dict)
    is_suspended: bool
    suspended_reason: str = ""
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


class AdminWorkspaceUsageOverview(BaseModel):
    usage_date: date
    tiktok_requests_used: int = 0
    shopee_requests_used: int = 0
    shopee_signs_used: int = 0
    publish_total_used: int = 0
    daily_api_units_limit: int = 0
    max_shopee_accounts: int = 0
    max_tiktok_channels: int = 0
    max_desktop_devices: int = 0
    daily_publish_per_account: int = 0
    max_new_channels_per_day: int = 0
    tiktok_crawls_per_hour: int = 0


class AdminUserWorkspaceResponse(BaseModel):
    user: AdminWorkspaceUserInfo
    summary: AdminWorkspaceSummary
    usage: AdminWorkspaceUsageOverview | None = None
    shopee_accounts: list[AdminUserShopeeAccountDetail]
    tiktok_channels: list[AdminUserTiktokChannelItem]
    desktop_devices: list[AdminUserDesktopDeviceItem]
