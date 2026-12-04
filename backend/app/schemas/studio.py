"""Pydantic v2 schemas for Video Mix Studio (/api/v3/studio/*) with strict 64-bit string video_id."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

StudioMixStatus = Literal["NOT_DOWNLOADED", "UNMIXED", "MIXED", "FAILED"]
StudioProductMatchStatus = Literal["CONFIRMED", "REVIEW", "UNMATCHED"]


class StudioVideoProductSummary(BaseModel):
    title: str = ""
    shopee_title: str = ""
    match_status: StudioProductMatchStatus = "UNMATCHED"


class StudioVideoItem(BaseModel):
    id: str
    video_id: str
    channel_handle: str = ""
    description: str = ""
    cover_url: str = ""
    duration_sec: int = 0
    local_status: str = "REMOTE"
    mix_status: StudioMixStatus = "NOT_DOWNLOADED"
    asset_id: str = ""
    latest_render_id: str | None = None
    latest_render_asset_id: str = ""
    last_preset_name: str = ""
    device_machine_id: str = ""
    first_product: StudioVideoProductSummary | None = None
    updated_at: datetime


class StudioVideoListResponse(BaseModel):
    items: list[StudioVideoItem] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 20
    total_pages: int = 0
    counts: dict[str, int] = Field(default_factory=dict)


class MixPresetItem(BaseModel):
    id: str
    name: str
    description: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    is_default: bool = False
    created_at: datetime
    updated_at: datetime


class MixPresetListResponse(BaseModel):
    items: list[MixPresetItem] = Field(default_factory=list)
    total: int = 0


class CreateMixPresetRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    params: dict[str, Any] = Field(default_factory=dict)
    is_default: bool = False


class UpdateMixPresetRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    params: dict[str, Any] | None = None
    is_default: bool | None = None


class DeleteMixPresetResponse(BaseModel):
    deleted: bool = True
    preset_id: str


class ApplyMixBulkRequest(BaseModel):
    video_ids: list[str] = Field(..., min_length=1, max_length=50)
    preset_id: str = Field(..., min_length=1, max_length=64)


class TestPresetRequest(BaseModel):
    video_id: str = Field(..., min_length=1, max_length=64)
    preset_id: str | None = Field(default=None, max_length=64)
    params: dict[str, Any] | None = None


class RenderJobResultItem(BaseModel):
    render_job_id: str
    video_id: str
    preset_id: str | None = None
    preset_name: str = ""
    device_machine_id: str = ""
    status: str = "COMPLETED"
    output_asset_id: str = ""
    byte_size: int = 0
    duration_ms: int = 0
    error: str = ""


class ApplyMixBulkResponse(BaseModel):
    completed: int = 0
    failed: int = 0
    results: list[RenderJobResultItem] = Field(default_factory=list)
