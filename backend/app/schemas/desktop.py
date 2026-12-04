"""Pydantic schemas for Desktop Companion pairing, devices, and internal RPC."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator


def sanitize_loopback_preview_addr(raw: str) -> str:
    """Allow ONLY clean loopback preview origins `http://(127.0.0.1|localhost):<port>` (or empty)."""
    cleaned = str(raw or "").strip()[:256]
    if not cleaned:
        return ""
    try:
        parsed = urlparse(cleaned)
    except ValueError:
        return ""
    if (parsed.scheme or "").lower() != "http":
        return ""
    host = (parsed.hostname or "").strip().lower()
    if host not in ("127.0.0.1", "localhost"):
        return ""
    if parsed.username is not None or parsed.password is not None:
        return ""
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return ""
    try:
        port = parsed.port
    except ValueError:
        return ""
    if port is None or not (1 <= port <= 65535):
        return ""
    return f"http://{host}:{port}"


class DesktopDownloadInfoResponse(BaseModel):
    version: str
    download_url: str
    platform: str = "windows"
    arch: str = "amd64"
    filename: str = "ShopeeVideo.exe"


class PairCodeResponse(BaseModel):
    pair_code: str
    code: str
    expires_in_sec: int
    deep_link: str


class PairExchangeRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    pair_code: str = Field(
        min_length=4,
        max_length=32,
        validation_alias=AliasChoices("pair_code", "code"),
    )
    machine_id: str = Field(min_length=1, max_length=128)
    hostname: str = Field(default="", max_length=128)
    os_label: str = Field(default="", max_length=128)
    app_version: str = Field(default="", max_length=64)
    preview_addr: str = Field(default="", max_length=256)

    @field_validator("preview_addr", mode="before")
    @classmethod
    def _validate_loopback_preview_addr(cls, value: Any) -> str:
        if value is None:
            return ""
        raw = str(value).strip()
        if not raw:
            return ""
        sanitized = sanitize_loopback_preview_addr(raw)
        if not sanitized:
            raise ValueError("preview_addr phải là địa chỉ loopback http://127.0.0.1:<port> hoặc http://localhost:<port>")
        return sanitized


class PairExchangeResponse(BaseModel):
    device_token: str
    machine_id: str
    user_id: str
    hostname: str


class DesktopDeviceItem(BaseModel):
    machine_id: str
    hostname: str
    os_label: str
    app_version: str
    online: bool
    preview_addr: str
    preview_token: str
    connected_at: datetime | None = None
    last_seen_at: datetime | None = None
    created_at: datetime


class DesktopDevicesListResponse(BaseModel):
    items: list[DesktopDeviceItem]
    max_desktop_devices: int


class DesktopDeviceDeleteResponse(BaseModel):
    ok: bool
    machine_id: str


class InternalTunnelDispatchRequest(BaseModel):
    user_id: str = Field(min_length=1, max_length=64)
    action: str = Field(min_length=1, max_length=64)
    payload: dict[str, Any] = Field(default_factory=dict)
    target_machine_id: str | None = Field(default=None, max_length=128)
    timeout_sec: float | None = Field(default=None, gt=0.0, le=600.0)
    message_id: str | None = Field(default=None, max_length=128)
    correlation_id: str | None = Field(default=None, max_length=64)
    job_id: str | None = Field(default=None, max_length=64)


class InternalTunnelDispatchResponse(BaseModel):
    ok: bool = True
    data: dict[str, Any] = Field(default_factory=dict)


class InternalRealtimeEmitRequest(BaseModel):
    user_id: str = Field(min_length=1, max_length=64)
    event: str = Field(min_length=1, max_length=64)
    data: dict[str, Any] = Field(default_factory=dict)


class InternalRealtimeEmitResponse(BaseModel):
    ok: bool = True
    delivered: int = 0
