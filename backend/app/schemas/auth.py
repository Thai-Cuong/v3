"""Pydantic schemas for authentication, user profile, and quota endpoints."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

_EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")


def _validate_email_address(value: str) -> str:
    cleaned = value.strip()
    if len(cleaned) > 254 or not _EMAIL_RE.match(cleaned):
        raise ValueError("Email không hợp lệ. Vui lòng kiểm tra lại.")
    local, domain = cleaned.rsplit("@", 1)
    if len(local) > 64 or ".." in local or ".." in domain:
        raise ValueError("Email không hợp lệ. Vui lòng kiểm tra lại.")
    return cleaned


EmailAddress = Annotated[str, AfterValidator(_validate_email_address)]


class RegisterRequest(BaseModel):
    email: EmailAddress
    password: str = Field(min_length=8, max_length=128)
    name: str = Field(default="", max_length=120)


class RegisterResponse(BaseModel):
    user_id: uuid.UUID
    email: str
    email_verified: bool
    plan_code: str
    message: str


class VerifyEmailRequest(BaseModel):
    email: EmailAddress
    code: str = Field(default="", max_length=128)
    token: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def ensure_code_or_token(self) -> VerifyEmailRequest:
        resolved = (self.code or self.token or "").strip()
        if len(resolved) < 4:
            raise ValueError("Mã xác nhận không hợp lệ.")
        self.code = resolved
        return self


class ResendVerificationRequest(BaseModel):
    email: EmailAddress


class LoginRequest(BaseModel):
    email: EmailAddress
    password: str = Field(min_length=1, max_length=128)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class ForgotPasswordRequest(BaseModel):
    email: EmailAddress


class ResetPasswordRequest(BaseModel):
    email: EmailAddress
    code: str = Field(default="", max_length=128)
    token: str | None = Field(default=None, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)

    @model_validator(mode="after")
    def ensure_code_or_token(self) -> ResetPasswordRequest:
        resolved = (self.code or self.token or "").strip()
        if len(resolved) < 4:
            raise ValueError("Mã xác nhận không hợp lệ.")
        self.code = resolved
        return self


class UserProfile(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    name: str
    avatar_url: str
    email_verified: bool
    plan_code: str
    plan_expires_at: datetime | None = None
    custom_limits_json: dict[str, int] = Field(default_factory=dict)
    is_suspended: bool
    suspended_reason: str = ""
    created_at: datetime


class QuotaSnapshot(BaseModel):
    plan_code: str
    effective_plan_code: str
    plan_display_name: str
    plan_expired: bool
    plan_expires_at: datetime | None = None
    max_shopee_accounts: int
    shopee_accounts_used: int
    daily_publish_per_account: int
    max_tiktok_channels: int
    tiktok_channels_used: int
    max_desktop_devices: int
    desktop_devices_used: int
    tiktok_requests_used: int
    shopee_requests_used: int
    shopee_signs_used: int
    total_api_units_used: int
    daily_api_units_limit: int
    max_new_channels_per_day: int = 3
    tiktok_crawl_cooldown_sec: int = 180
    tiktok_crawls_per_hour: int = 10
    publish_total_used: int
    reset_at: str


class AuthTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserProfile
    quota: QuotaSnapshot


class MeResponse(BaseModel):
    user: UserProfile
    quota: QuotaSnapshot


class WsTicketResponse(BaseModel):
    ticket: str
    expires_in: int


class MessageResponse(BaseModel):
    ok: bool = True
    message: str
    details: dict[str, Any] | None = None
