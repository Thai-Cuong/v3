"""Pydantic v2 schemas for Video Library, Downloads, and Quick-Run Pipeline."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

LocalVideoStatus = Literal["REMOTE", "DOWNLOADED", "MIXED"]


class LibraryVideoProductItem(BaseModel):
    product_id: str
    title: str = ""
    anchor_keyword: str = ""
    cover_url: str = ""
    confirmed_match_count: int = 0


class LibraryVideoItem(BaseModel):
    id: str
    video_id: str
    channel_id: str | None = None
    channel_handle: str = ""
    description: str = ""
    duration_sec: int = 0
    cover_url: str = ""
    has_playable_url: bool = False
    views: int = 0
    likes: int = 0
    comments: int = 0
    shares: int = 0
    has_shop_product: bool = False
    is_ec_video: bool = False
    local_status: LocalVideoStatus = "REMOTE"
    mix_status: str = "NOT_DOWNLOADED"
    asset_id: str = ""
    latest_render_asset_id: str = ""
    device_machine_id: str = ""
    products: list[LibraryVideoProductItem] = Field(default_factory=list)
    created_time: datetime | None = None
    updated_at: datetime


class LibraryVideoListResponse(BaseModel):
    items: list[LibraryVideoItem] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 20
    total_pages: int = 0


class RefreshVideoUrlRequest(BaseModel):
    target_machine_id: str | None = Field(default=None, max_length=128)
    force_page_refetch: bool = True


class RefreshVideoUrlResponse(BaseModel):
    video_id: str
    has_playable_url: bool = False
    http_status: int = 302
    followed_redirects: bool = False
    cover_url: str = ""
    products_refreshed: int = 0
    refreshed_via: str = "play_api"


class DownloadJobItem(BaseModel):
    id: str
    video_id: str
    device_machine_id: str = ""
    status: str = "QUEUED"
    asset_id: str = ""
    byte_size: int = 0
    error: str = ""
    created_at: datetime
    updated_at: datetime


class DownloadJobListResponse(BaseModel):
    items: list[DownloadJobItem] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 20


class CreateDownloadsRequest(BaseModel):
    video_ids: list[str] = Field(default_factory=list, max_length=50)
    video_id: str | None = Field(default=None, max_length=64)
    target_machine_id: str | None = Field(default=None, max_length=128)
    refresh_url: bool = False


class CreateDownloadsResponse(BaseModel):
    jobs: list[DownloadJobItem] = Field(default_factory=list)
    completed: int = 0
    failed: int = 0


class QuickRunRequest(BaseModel):
    video_id: str = Field(..., min_length=1, max_length=64)
    preset_id: str | None = Field(default=None, max_length=64)
    account_id: str | None = Field(default=None, max_length=64)
    caption: str = Field(default="", max_length=500)
    scheduled_at: datetime | None = None
    target_machine_id: str | None = Field(default=None, max_length=128)


class QuickRunResponse(BaseModel):
    video_id: str
    download_job_id: str | None = None
    render_job_id: str | None = None
    publish_job_id: str | None = None
    local_status: LocalVideoStatus = "REMOTE"
    asset_id: str = ""
    latest_render_asset_id: str = ""
    steps_completed: list[str] = Field(default_factory=list)
