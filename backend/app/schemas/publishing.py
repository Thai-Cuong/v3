"""Pydantic V2 schemas for Publishing, Campaigns, Future-Day Quota, Outcome Review, and Excel/Sheets API (/api/v3/publishing/*).

All 64-bit external IDs (`video_id`, `product_id`, `item_id`, `shop_id`, `post_id`, `spc_u`, `affiliate_id`)
are strictly typed as `str` to prevent JavaScript IEEE-754 integer precision loss.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator

PublishJobStatus = Literal[
    "QUEUED",
    "SCHEDULED",
    "PREPARING_MIX",
    "READY",
    "RUNNING",
    "RETRY_WAIT",
    "PUBLISHED",
    "DRYRUN_OK",
    "FAILED",
    "OUTCOME_UNKNOWN",
    "CANCELLED",
]

PublishCheckpoint = Literal[
    "",
    "QUEUED",
    "CLAIMED",
    "PRECHECKED",
    "UPLOAD_DISPATCHED",
    "UPLOAD_RECEIPTED",
    "REPORTED",
    "PUBLISH_SENT",
]


class PublishProductInput(BaseModel):
    item_id: str = Field(..., min_length=1, max_length=64)
    shop_id: str = Field(default="", max_length=64)
    title: str = Field(default="", max_length=300)
    custom_name: str = Field(default="", max_length=120)
    image_url: str = Field(default="", max_length=1024)
    price_vnd: int = Field(default=0, ge=0)
    comm_rate: float = Field(default=0.0, ge=0.0)
    shop_name: str = Field(default="", max_length=200)
    offer_link: str = Field(default="", max_length=1024)
    source_tab: int = Field(default=2, ge=1, le=2)
    mcn_campaign_token: str = Field(default="", max_length=256)

    @field_validator("item_id", "shop_id", mode="before")
    @classmethod
    def _coerce_id_str(cls, val: Any) -> str:
        if val is None:
            return ""
        return str(val).strip()


class PublishProductItem(BaseModel):
    item_id: str
    shop_id: str = ""
    title: str = ""
    custom_name: str = ""
    image_url: str = ""
    price_vnd: int = 0
    comm_rate: float = 0.0
    shop_name: str = ""
    offer_link: str = ""
    source_tab: int = 2
    mcn_campaign_token: str = ""


class PublishJobTransitionItem(BaseModel):
    id: int
    from_status: str = ""
    to_status: str
    checkpoint: str = ""
    note: str = ""
    created_at: str


class PublishJobResponse(BaseModel):
    id: str
    idempotency_key: str = ""
    account_id: str
    account_name: str = ""
    campaign_id: str | None = None
    video_id: str | None = None
    local_asset_id: str = ""
    target_machine_id: str | None = None
    preset_id: str | None = None
    caption: str = ""
    products: list[PublishProductItem] = Field(default_factory=list)
    status: PublishJobStatus
    checkpoint: str = ""
    attempt_count: int = 0
    next_retry_at: str | None = None
    target_date: str
    scheduled_at: str | None = None
    executed_at: str | None = None
    published_post_id: str = ""
    published_post_url: str = ""
    response_code: int | None = None
    error_code: str = ""
    error_message: str = ""
    created_at: str
    updated_at: str
    transitions: list[PublishJobTransitionItem] = Field(default_factory=list)


class PublishCampaignResponse(BaseModel):
    id: str
    name: str
    account_id: str
    account_name: str = ""
    account_username: str = ""
    account_cookie_status: str = "UNKNOWN"
    channel_handles: list[str] = Field(default_factory=list)
    daily_quota: int
    start_time_hhmm: str
    end_time_hhmm: str
    jitter_minutes: int
    caption_template: str
    auto_attach_product: bool
    enabled: bool
    published_today: int = 0
    scheduled_count: int = 0
    last_scheduled_count: int = 0
    last_schedule_notes: list[str] = Field(default_factory=list)
    created_at: str
    updated_at: str


class PublishingAccountSummary(BaseModel):
    id: str
    name: str
    spc_u: str
    username: str = ""
    nickname: str = ""
    cookie_status: str = "UNKNOWN"
    enabled: bool = True
    can_post_video: bool | None = None
    can_attach_cart: bool | None = None
    no_cart_policy: str = "inherit"
    daily_quota: int = 50
    published_today: int = 0
    scheduled_pending: int = 0


class PublishingChannelSummary(BaseModel):
    id: str
    handle: str
    display_name: str = ""
    nickname: str = ""


class PublishingReadyVideo(BaseModel):
    id: str
    video_id: str
    channel_handle: str = ""
    description: str = ""
    cover_url: str = ""
    duration_sec: int = 0
    local_status: str = "REMOTE"
    asset_id: str = ""
    latest_render_asset_id: str = ""
    mix_status: str = "NOT_DOWNLOADED"
    matched_products: list[PublishProductItem] = Field(default_factory=list)


class AccountDailyQuotaItem(BaseModel):
    account_id: str
    account_name: str
    target_date: str
    published_count: int
    pending_count: int
    used_or_reserved: int
    effective_limit: int
    remaining: int


class PublishingOverviewResponse(BaseModel):
    jobs: list[PublishJobResponse]
    campaigns: list[PublishCampaignResponse]
    accounts: list[PublishingAccountSummary]
    channels: list[PublishingChannelSummary]
    ready_videos: list[PublishingReadyVideo]
    daily_quota_by_account: list[AccountDailyQuotaItem]


class CreatePublishJobRequest(BaseModel):
    account_id: str = Field(..., min_length=1)
    video_id: str | None = Field(default=None, max_length=64)
    local_asset_id: str = Field(default="", max_length=128)
    caption: str = Field(default="", max_length=600)
    products: list[PublishProductInput] = Field(default_factory=list, max_length=5)
    scheduled_at: datetime | None = None
    campaign_id: str | None = None
    target_machine_id: str | None = Field(default=None, max_length=128)
    idempotency_key: str = Field(default="", max_length=128)

    @field_validator("video_id", mode="before")
    @classmethod
    def _coerce_video_id(cls, val: Any) -> str | None:
        if val is None:
            return None
        s = str(val).strip()
        return s or None


class ReschedulePublishJobRequest(BaseModel):
    scheduled_at: datetime | None = None
    caption: str | None = Field(default=None, max_length=600)


class PreviewSlotsRequest(BaseModel):
    target_date: date | None = None
    count: int = Field(..., ge=1, le=200)
    start_time_hhmm: str = Field(default="08:00", pattern=r"^\d{2}:\d{2}$")
    end_time_hhmm: str = Field(default="22:00", pattern=r"^\d{2}:\d{2}$")
    jitter_minutes: int = Field(default=10, ge=0, le=60)
    seed: int | None = None


class PreviewSlotsResponse(BaseModel):
    target_date: str
    slots: list[str] = Field(default_factory=list)
    display_times: list[str] = Field(default_factory=list)
    avg_interval_minutes: float = 0.0
    requested_jitter: int = 0
    effective_jitter: int = 0
    jitter_clamped: bool = False
    too_dense: bool = False
    warning_level: Literal["none", "info", "danger"] = "none"
    summary_text: str = ""


class BatchCreatePublishJobsRequest(BaseModel):
    account_id: str = Field(..., min_length=1)
    video_ids: list[str] = Field(..., min_length=1, max_length=50)
    target_date: date
    start_time_hhmm: str = Field(default="08:00", pattern=r"^\d{2}:\d{2}$")
    end_time_hhmm: str = Field(default="22:00", pattern=r"^\d{2}:\d{2}$")
    jitter_minutes: int = Field(default=10, ge=0, le=60)
    scheduled_slots: list[datetime] | None = None
    caption_template: str = Field(default="", max_length=600)
    auto_attach_product: bool = True
    no_cart_policy: Literal["block", "post_without_cart"] = "post_without_cart"
    target_machine_id: str | None = None
    campaign_id: str | None = None


class BatchCreatePublishJobsResponse(BaseModel):
    created_count: int = 0
    skipped_count: int = 0
    jobs: list[PublishJobResponse] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class DeletePublishJobResponse(BaseModel):
    ok: bool = True
    job_id: str
    action: Literal["CANCELLED", "DELETED"]
    status: str


class ExecutePublishJobResponse(BaseModel):
    ok: bool
    dry_run: bool = False
    job: PublishJobResponse
    dry_run_payload: dict[str, Any] | None = None
    steps_completed: list[str] = Field(default_factory=list)


class OutcomeReviewRequest(BaseModel):
    decision: Literal["PUBLISHED", "FAILED"]
    post_id: str = Field(default="", max_length=128)
    published_post_id: str = Field(default="", max_length=128)
    published_post_url: str = Field(default="", max_length=512)
    note: str = Field(default="", max_length=500)

    @field_validator("published_post_url", mode="before")
    @classmethod
    def _validate_published_post_url(cls, value: Any) -> str:
        if value is None:
            return ""
        raw = str(value).strip()
        if not raw:
            return ""
        parsed = urlparse(raw)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("https", "http") or not parsed.netloc:
            raise ValueError("published_post_url chỉ chấp nhận URL hợp lệ bắt đầu bằng https:// hoặc http://.")
        return raw


class CreateCampaignRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    account_id: str = Field(..., min_length=1)
    channel_handles: list[str] = Field(default_factory=list, max_length=100)
    daily_quota: int = Field(default=50, ge=1, le=200)
    start_time_hhmm: str = Field(default="08:00", pattern=r"^\d{2}:\d{2}$")
    end_time_hhmm: str = Field(default="22:00", pattern=r"^\d{2}:\d{2}$")
    jitter_minutes: int = Field(default=10, ge=0, le=60)
    caption_template: str = Field(
        default="{product_name} — xem ngay giỏ hàng góc trái {hashtags}",
        max_length=300,
    )
    auto_attach_product: bool = True
    enabled: bool = True
    auto_schedule_today: bool = True


class UpdateCampaignRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    account_id: str | None = Field(default=None, min_length=1)
    channel_handles: list[str] | None = Field(default=None, max_length=100)
    daily_quota: int | None = Field(default=None, ge=1, le=200)
    start_time_hhmm: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    end_time_hhmm: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    jitter_minutes: int | None = Field(default=None, ge=0, le=60)
    caption_template: str | None = Field(default=None, max_length=300)
    auto_attach_product: bool | None = None
    enabled: bool | None = None
    auto_schedule_today: bool | None = None


class ToggleCampaignRequest(BaseModel):
    enabled: bool | None = None
    auto_schedule_today: bool = True


class DeleteCampaignResponse(BaseModel):
    ok: bool = True
    campaign_id: str


class ScheduleCampaignRequest(BaseModel):
    target_date: date | None = None
    max_count: int | None = Field(default=None, ge=1, le=200)


class ScheduleCampaignResponse(BaseModel):
    campaign_id: str
    account_id: str
    target_date: str
    created_count: int
    skipped_count: int
    quota_blocked_count: int = 0
    jobs: list[PublishJobResponse] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class ScheduleAllCampaignsRequest(BaseModel):
    target_date: date | None = None


class ScheduleAllCampaignsResponse(BaseModel):
    target_date: str
    campaigns_processed: int
    total_created: int
    total_quota_blocked: int
    results: list[ScheduleCampaignResponse] = Field(default_factory=list)


class SheetRowIssueResponse(BaseModel):
    row_number: int
    field: str
    severity: Literal["error", "warning"]
    message: str


class SheetPreviewRowResponse(BaseModel):
    row_number: int
    account_name: str
    account_id: str | None = None
    video_source: str
    video_id: str
    shop_id: str = ""
    item_id: str = ""
    caption: str
    preset_mix: str = "KHONG_MIX"
    scheduled_raw: str = ""
    scheduled_at: str | None = None
    target_date: str | None = None
    idempotency_note: str = ""
    validation_status: Literal["VALID", "WARNING", "ERROR"]
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class SheetPreviewResponse(BaseModel):
    ok: bool = True
    source_type: Literal["xlsx", "csv", "google_sheets"]
    total_rows: int
    valid_rows: int
    warning_rows: int
    error_rows: int
    rows: list[SheetPreviewRowResponse] = Field(default_factory=list)
    issues: list[SheetRowIssueResponse] = Field(default_factory=list)


class SheetImportRowResult(BaseModel):
    row_number: int
    ok: bool
    job_id: str | None = None
    target_date: str | None = None
    error_code: str | None = None
    error_message: str | None = None


class SheetImportResponse(BaseModel):
    ok: bool = True
    source_type: Literal["xlsx", "csv", "google_sheets"]
    total_rows: int
    created_count: int
    skipped_count: int
    quota_blocked_count: int
    error_count: int
    jobs: list[PublishJobResponse] = Field(default_factory=list)
    results: list[SheetImportRowResult] = Field(default_factory=list)


class SheetExportRequest(BaseModel):
    account_id: str | None = None
    status: PublishJobStatus | None = None
    target_date_from: date | None = None
    target_date_to: date | None = None
