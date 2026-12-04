"""Pydantic v2 schemas for TikTok Channels (/api/v3/channels/*)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

ChannelCrawlStatus = Literal["IDLE", "CRAWLING", "COMPLETED", "FAILED", "ERROR"]


class ChannelItem(BaseModel):
    id: str
    handle: str
    source_url: str = ""
    display_name: str = ""
    nickname: str = ""
    sec_uid: str = ""
    tiktok_user_id: str = ""
    avatar_url: str = ""
    follower_count: int = 0
    heart_count: int = 0
    profile_video_count: int = 0
    video_count_saved: int = 0
    ec_video_count: int = 0
    product_count: int = 0
    downloaded_video_count: int = 0
    max_videos: int = 30
    only_with_products: bool | None = None
    min_views: int | None = None
    effective_only_with_products: bool = True
    effective_min_views: int = 0
    crawl_status: str = "IDLE"
    crawl_error: str = ""
    last_crawl_count: int = 0
    last_new_videos: int = 0
    last_updated_videos: int = 0
    last_crawled_at: datetime | None = None
    notes: str = ""
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class ChannelListResponse(BaseModel):
    items: list[ChannelItem] = Field(default_factory=list)
    total: int = 0
    active_count: int = 0
    max_tiktok_channels: int = 3
    plan_expired: bool = False
    default_only_with_products: bool = True
    default_min_views: int = 0


class CreateChannelRequest(BaseModel):
    handle: str = Field(..., min_length=1, max_length=255)
    source_url: str = Field(default="", max_length=512)
    display_name: str = Field(default="", max_length=255)
    max_videos: int = Field(default=30, ge=1, le=500)
    only_with_products: bool | None = None
    min_views: int | None = Field(default=None, ge=0, le=2_000_000_000)
    notes: str = Field(default="", max_length=1000)


class UpdateChannelRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=255)
    max_videos: int | None = Field(default=None, ge=1, le=500)
    only_with_products: bool | None = None
    min_views: int | None = Field(default=None, ge=0, le=2_000_000_000)
    notes: str | None = Field(default=None, max_length=1000)


class BulkImportChannelsRequest(BaseModel):
    handles: list[str] = Field(..., min_length=1, max_length=100)
    max_videos: int = Field(default=30, ge=1, le=500)
    only_with_products: bool | None = None
    min_views: int | None = Field(default=None, ge=0, le=2_000_000_000)


class BulkImportChannelResult(BaseModel):
    handle: str
    status: Literal["CREATED", "SKIPPED", "ERROR"]
    channel_id: str | None = None
    error: str = ""


class BulkImportChannelsResponse(BaseModel):
    created: int = 0
    skipped: int = 0
    errors: int = 0
    results: list[BulkImportChannelResult] = Field(default_factory=list)


class BulkArchiveChannelsRequest(BaseModel):
    channel_ids: list[str] = Field(..., min_length=1, max_length=100)


class BulkArchiveChannelsResponse(BaseModel):
    archived_count: int = 0
    channel_ids: list[str] = Field(default_factory=list)


class DeleteChannelResponse(BaseModel):
    deleted: bool = True
    archived: bool = True
    channel_id: str


class FallbackCookieResponse(BaseModel):
    has_cookie: bool = False
    preview: str = ""
    updated_at: datetime | None = None


class UpdateFallbackCookieRequest(BaseModel):
    cookie: str = Field(default="", max_length=16384)


class CrawlChannelRequest(BaseModel):
    max_videos: int | None = Field(default=None, ge=1, le=500)
    target_machine_id: str | None = Field(default=None, max_length=128)


class CrawlChannelResponse(BaseModel):
    channel_id: str
    handle: str
    sec_uid: str = ""
    crawl_status: str = "COMPLETED"
    crawl_error: str = ""
    requests_made: int = 0
    total_fetched: int = 0
    new_videos: int = 0
    updated_videos: int = 0
    products_found: int = 0
    cookies_captured: list[str] = Field(default_factory=list)
