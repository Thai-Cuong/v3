"""Pydantic schemas for Admin RBAC endpoints (all 64-bit IDs strictly `str`)."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.auth import UserProfile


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
    is_suspended: bool | None = None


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
    created_at: datetime


class AdminPlansListResponse(BaseModel):
    items: list[PlanResponse]


class AdminUpdatePlanRequest(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=64)
    max_shopee_accounts: int | None = Field(default=None, gt=0)
    daily_publish_per_account: int | None = Field(default=None, gt=0)
    daily_api_units_limit: int | None = Field(default=None, gt=0)
    max_tiktok_channels: int | None = Field(default=None, gt=0)
    max_desktop_devices: int | None = Field(default=None, gt=0)
    price_vnd_monthly: int | None = Field(default=None, ge=0)
    is_active: bool | None = None
