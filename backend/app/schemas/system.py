"""Pydantic schemas for System endpoints (Dashboard, Command Search, Events, 39 Settings, Diagnostics).

All 64-bit external IDs (`video_id`, `product_id`, `item_id`, `shop_id`, `post_id`, `spc_u`, `affiliate_id`)
are strictly typed `str` to prevent JavaScript Number.MAX_SAFE_INTEGER precision loss.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.auth import QuotaSnapshot


class PipelineStepSummary(BaseModel):
    step: int
    key: str
    label: str
    total: int
    ready: int
    completed: bool


class DashboardAccountDigest(BaseModel):
    id: uuid.UUID
    name: str
    spc_u: str
    nickname: str = ""
    username: str = ""
    avatar_url: str = ""
    cookie_status: str = "UNKNOWN"
    published_today: int = 0
    daily_quota: int = 50
    scheduled_pending: int = 0


class DashboardChannelDigest(BaseModel):
    id: uuid.UUID
    handle: str
    display_name: str = ""
    avatar_url: str = ""
    video_count: int = 0
    ec_video_count: int = 0
    downloaded_count: int = 0
    product_count: int = 0


class DashboardProgressCard(BaseModel):
    job_id: uuid.UUID
    video_id: str = ""
    post_id: str = ""
    thumbnail_url: str = ""
    account_name: str = ""
    channel_handle: str = ""
    caption: str = ""
    stage_label: str = ""
    progress_pct: int = 0
    tone: Literal["success", "info", "warning", "danger", "neutral"] = "info"
    status: str = "QUEUED"
    target_date: date
    scheduled_at: datetime | None = None
    executed_at: datetime | None = None


class ActivityEventItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    level: str
    area: str
    action_status: str
    message: str
    account_name: str = ""
    video_id: str = ""
    job_id: uuid.UUID | None = None
    response_code: int | None = None
    created_at: datetime


class DashboardResponse(BaseModel):
    accounts_total: int = 0
    accounts_live: int = 0
    accounts_expired: int = 0
    channels_total: int = 0
    videos_total: int = 0
    ec_videos_total: int = 0
    videos_downloaded: int = 0
    products_total: int = 0
    matches_confirmed: int = 0
    matches_pending: int = 0
    mixed_videos: int = 0
    presets_count: int = 0
    campaigns_active: int = 0
    published_today: int = 0
    live_published: int = 0
    dryrun_ok_count: int = 0
    scheduled_pending: int = 0
    failed_jobs: int = 0
    desktop_online_count: int = 0
    daily_quota: QuotaSnapshot
    pipeline_steps: list[PipelineStepSummary]
    accounts_digest: list[DashboardAccountDigest]
    channels_digest: list[DashboardChannelDigest]
    video_progress_cards: list[DashboardProgressCard]
    recent_events: list[ActivityEventItem]


class CommandSearchAccount(BaseModel):
    id: uuid.UUID
    name: str
    username: str = ""
    cookie_status: str = "UNKNOWN"
    spc_u: str = ""


class CommandSearchChannel(BaseModel):
    id: uuid.UUID
    handle: str
    display_name: str = ""
    video_count: int = 0


class CommandSearchVideo(BaseModel):
    video_id: str
    caption: str = ""
    handle: str = ""
    local_status: str = "REMOTE"
    mix_status: str = "NOT_DOWNLOADED"


class CommandSearchPublishJob(BaseModel):
    id: uuid.UUID
    video_id: str = ""
    post_id: str = ""
    caption: str = ""
    status: str = "QUEUED"
    account_name: str = ""
    target_date: date
    scheduled_at: datetime | None = None


class CommandSearchMatchingRow(BaseModel):
    product_id: str
    title: str = ""
    row_status: str = "UNMATCHED"
    video_count: int = 0


class CommandSearchResponse(BaseModel):
    query: str
    accounts: list[CommandSearchAccount]
    channels: list[CommandSearchChannel]
    videos: list[CommandSearchVideo]
    publish_jobs: list[CommandSearchPublishJob]
    matching_rows: list[CommandSearchMatchingRow]


class EventsListResponse(BaseModel):
    items: list[ActivityEventItem]
    total: int
    page: int
    page_size: int


class LiveTaskItem(BaseModel):
    id: str
    kind: Literal["pipeline", "download", "mix", "publish", "crawl", "matching", "account", "system"]
    label: str
    detail: str
    status: Literal["queued", "running"]
    progress: int = 0
    updated_at: datetime


class TaskProgressItem(BaseModel):
    id: str
    kind: Literal["pipeline", "download", "mix", "publish", "crawl", "matching", "account", "system"]
    label: str
    detail: str
    status: Literal["queued", "running", "done", "error"]
    progress: int = 0
    updated_at: datetime
    updated_ms: int = 0


class TasksListResponse(BaseModel):
    items: list[TaskProgressItem] = Field(default_factory=list)
    queued_count: int = 0
    running_count: int = 0
    finished_count: int = 0
    error_count: int = 0


class ClearFinishedTasksResponse(BaseModel):
    ok: bool = True
    cleared_count: int = 0


class ActiveTasksSummary(BaseModel):
    downloads_active: int = 0
    downloads_queued: int = 0
    downloads_running: int = 0
    mix_active: int = 0
    mix_queued: int = 0
    mix_running: int = 0
    publish_running: int = 0
    publish_queued: int = 0
    publish_scheduled: int = 0
    total_running: int = 0
    total_queued: int = 0
    live_tasks: list[LiveTaskItem] = Field(default_factory=list)


class EventsSummaryResponse(BaseModel):
    total: int
    area_counts: dict[str, int]
    level_counts: dict[str, int]
    active_tasks: ActiveTasksSummary


class SettingSchemaItem(BaseModel):
    key: str
    section: str
    label: str
    type: Literal["boolean", "integer", "number", "string", "enum"]
    step: float | None = None
    effect: str
    editable: bool = True
    default: bool | int | float | str
    options: list[str] | None = None
    bounds: tuple[float, float] | None = None


class SettingsSchemaResponse(BaseModel):
    total: int
    sections: list[str]
    items: list[SettingSchemaItem]


class SettingsResponse(BaseModel):
    revision: int
    values: dict[str, Any]


class SettingsPatchRequest(BaseModel):
    base_revision: int | None = Field(default=None, ge=1)
    changes: dict[str, Any] = Field(default_factory=dict)
    values: dict[str, Any] = Field(default_factory=dict)


class StorageDiagnostics(BaseModel):
    data_dir: str = ""
    media_bytes: int = 0
    renders_bytes: int = 0
    total_bytes: int = 0
    orphan_parts_count: int = 0
    events_count: int = 0


class HardwareRecommendationSchema(BaseModel):
    hw_accel: str = "cpu"
    preset: str = "veryfast"
    threads: int = 0
    mix_concurrency: int = 2
    download_concurrency: int = 3
    reason: str = ""


class HardwareDiagnostics(BaseModel):
    os: str = ""
    arch: str = ""
    cpu_model: str = ""
    cpu_cores: int = 0
    ram_gb: float = 0.0
    gpu_name: str = ""
    gpu_vendor: str = "unknown"
    gpus: list[str] = Field(default_factory=list)
    ffmpeg_ok: bool = False
    available_encoders: list[str] = Field(default_factory=list)
    recommended: HardwareRecommendationSchema = Field(default_factory=HardwareRecommendationSchema)


class SystemDiagnosticsResponse(BaseModel):
    ok: bool
    version: str
    postgres_ok: bool
    redis_queue_ok: bool
    redis_cache_ok: bool
    signer_ok: bool
    desktop_online: bool
    desktop_online_count: int
    ffmpeg_ok: bool = False
    ffmpeg_path: str = ""
    ffprobe_ok: bool = False
    storage: StorageDiagnostics
    hardware: HardwareDiagnostics | None = None
    checked_at: datetime


class CleanupStorageResponse(BaseModel):
    ok: bool
    desktop_online: bool
    status: str
    message: str
    retention_days: int
    parts_removed: int = 0
    renders_removed: int = 0
    freed_bytes: int = 0


class PruneLogsResponse(BaseModel):
    ok: bool = True
    days: int
    deleted_count: int


class TestWebhookRequest(BaseModel):
    webhook_url: str | None = Field(default=None, max_length=2048)


class TestWebhookResponse(BaseModel):
    ok: bool
    status_code: int | None = None
    detail: str
    target_url: str = ""
