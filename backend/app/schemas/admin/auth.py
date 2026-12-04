"""Pydantic schemas for Admin Authentication & Admin Accounts management."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.auth import EmailAddress


class AdminProfile(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    full_name: str
    role: Literal["super_admin", "operator"]
    is_active: bool
    last_login_at: datetime | None = None
    created_at: datetime


class AdminLoginRequest(BaseModel):
    email: EmailAddress
    password: str = Field(min_length=1, max_length=128)


class AdminTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    admin: AdminProfile


class AdminMeResponse(BaseModel):
    admin: AdminProfile


class AdminChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class AdminCreateRequest(BaseModel):
    email: EmailAddress
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(default="", max_length=120)
    role: Literal["super_admin", "operator"] = "operator"


class AdminUpdateRequest(BaseModel):
    full_name: str | None = Field(default=None, max_length=120)
    role: Literal["super_admin", "operator"] | None = None
    is_active: bool | None = None
    reason: str = Field(default="", max_length=500)


class AdminListResponse(BaseModel):
    items: list[AdminProfile]
    total: int
