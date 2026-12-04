"""Pydantic V2 schemas for Shopee Accounts API (/api/v3/accounts/*).

All 64-bit external IDs (`spc_u`, `shop_id`, `affiliate_id`, `post_id`, `video_id`, `item_id`,
`mcn_id`, `request_id`, `action_id`) are strictly typed as `str` to prevent JS IEEE-754 precision loss.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

ShopeeCookieStatus = Literal["LIVE", "NO_SPC_ST", "EXPIRED", "UNVERIFIED", "UNKNOWN", "ERROR"]
ShopeeNoCartPolicy = Literal["inherit", "block", "post_without_cart"]
ShopeePaymentStatus = Literal["UNKNOWN", "APPROVED", "PENDING", "UNSUBMITTED", "REJECTED"]
AccountPerfRange = Literal["2d", "yesterday", "7d", "30d"]
EgressMode = Literal["pc_tunnel", "proxy"]
ProxyStatus = Literal["DIRECT", "OK", "ERROR", "UNCHECKED"]


class AccountCustomOverrides(BaseModel):
    daily_quota: bool = False
    perf_range: bool = False
    no_cart_policy: bool = False


class ShopeeAccountRow(BaseModel):
    id: str
    name: str
    region: str = "VN"
    notes: str = ""
    enabled: bool = True
    requires_approval: bool = False
    min_interval_sec: int = 0
    spc_u: str
    has_spc_st: bool = False
    cookie_status: ShopeeCookieStatus = "UNKNOWN"
    cookie_error: str = ""
    cookie_keys: list[str] = Field(default_factory=list)
    cookie_preview: str = ""
    username: str = ""
    nickname: str = ""
    avatar_url: str = ""
    shop_id: str = ""
    affiliate_id: str = ""
    email_masked: str = ""
    phone_masked: str = ""
    egress_mode: EgressMode = "pc_tunnel"
    proxy_url: str = ""
    proxy_status: ProxyStatus = "DIRECT"
    proxy_ip: str = ""
    proxy_country: str = ""
    proxy_isp: str = ""
    proxy_latency_ms: int | None = None
    device_profile: str = ""
    device_model: str = ""
    device_android_id: str = ""
    can_post_video: bool | None = None
    video_post_state: int | None = None
    can_attach_cart: bool | None = None
    no_cart_policy: ShopeeNoCartPolicy = "inherit"
    can_live: bool | None = None
    live_permission_msg: str = ""
    affiliate_frozen_reason: str = ""
    payment_lock_status: int | None = None
    affiliate_item_cnt: int = 0
    max_post_duration: int | None = None
    precheck_ready: bool | None = None
    risk_flag: int = 0
    remaining_post_count: int | None = None
    monetization_permission: int | None = None
    payment_status: ShopeePaymentStatus = "UNKNOWN"
    tax_status: ShopeePaymentStatus = "UNKNOWN"
    tax_code_tin: str = ""
    bank_account_name: str = ""
    ewt_rate: float | None = None
    vat_rate: float | None = None
    payment_reject_reason: str = ""
    mcn_status: str = "none"
    mcn_id: str = ""
    mcn_name: str = ""
    mcn_fee_rate: float = 0.0
    mcn_end_at: str = ""
    mcn_left_days: int | None = None
    mcn_pending_count: int = 0
    channel_video_count: int = 0
    channel_total_views: int = 0
    channel_total_likes: int = 0
    timeline_next_cursor: str = ""
    timeline_has_more: bool = False
    orders_30d: int = 0
    clicks_30d: int = 0
    gmv_30d: float = 0.0
    est_commission_30d: float = 0.0
    net_commission_30d: float = 0.0
    unread_notifications: int = 0
    last_checked_at: str | None = None
    last_synced_at: str = ""
    daily_quota: int = 50
    perf_range: AccountPerfRange = "7d"
    custom_overrides: AccountCustomOverrides = Field(default_factory=AccountCustomOverrides)
    published_today: int = 0
    scheduled_pending: int = 0


class AccountSummary(BaseModel):
    total: int = 0
    enabled_count: int = 0
    live: int = 0
    no_spc_st: int = 0
    expired: int = 0
    unverified: int = 0
    can_post: int = 0
    can_cart: int = 0
    tax_approved: int = 0
    total_videos: int = 0
    total_views: int = 0
    total_likes: int = 0


class AccountListResponse(BaseModel):
    items: list[ShopeeAccountRow]
    summary: AccountSummary


class ParseCookieRequest(BaseModel):
    cookie: str = Field(..., min_length=1, max_length=65536)


class ParseCookieResponse(BaseModel):
    valid_syntax: bool
    spc_u: str
    has_spc_st: bool
    cookie_keys: list[str]
    whitelist_keys: list[str]
    cookie_preview: str
    warnings: list[str]
    uid_status: Literal["AVAILABLE", "DUPLICATE_IN_WORKSPACE", "BOUND_OTHER_USER", "COOLDOWN_OTHER_USER", "REBIND_SELF"]
    owner_email_masked: str | None = None
    cooldown_until: str | None = None


class TestProxyRequest(BaseModel):
    proxy_url: str = Field(..., min_length=1, max_length=1024)


class TestProxyResponse(BaseModel):
    ok: bool
    proxy_status: ProxyStatus
    proxy_ip: str = ""
    proxy_country: str = ""
    proxy_isp: str = ""
    proxy_latency_ms: int | None = None
    error: str = ""


class AccountCheckIpResponse(BaseModel):
    ok: bool
    egress_mode: EgressMode
    ip: str = ""
    country: str = ""
    isp: str = ""
    latency_ms: int | None = None
    desktop_offline: bool = False
    error: str = ""


class CreateAccountRequest(BaseModel):
    name: str = Field(default="", max_length=120)
    cookie: str = Field(..., min_length=1, max_length=65536)
    egress_mode: EgressMode = "pc_tunnel"
    proxy_url: str | None = Field(default=None, max_length=1024)
    notes: str = Field(default="", max_length=2000)
    daily_quota: int | None = Field(default=None, ge=1, le=500)
    perf_range: AccountPerfRange | None = None
    no_cart_policy: ShopeeNoCartPolicy = "inherit"
    enabled: bool = True
    requires_approval: bool = False
    min_interval_sec: int = Field(default=0, ge=0, le=86400)


class BulkImportAccountsRequest(BaseModel):
    items: list[CreateAccountRequest] = Field(..., min_length=1, max_length=50)


class BulkImportAccountResultItem(BaseModel):
    index: int
    spc_u: str = ""
    ok: bool
    account_id: str | None = None
    error_code: str | None = None
    error_message: str | None = None


class BulkImportAccountsResponse(BaseModel):
    created_count: int
    failed_count: int
    results: list[BulkImportAccountResultItem]


class UpdateAccountRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    cookie: str | None = Field(default=None, min_length=1, max_length=65536)
    egress_mode: EgressMode | None = None
    proxy_url: str | None = Field(default=None, max_length=1024)
    notes: str | None = Field(default=None, max_length=2000)
    daily_quota: int | None = Field(default=None, ge=1, le=500)
    clear_daily_quota: bool = False
    perf_range: AccountPerfRange | None = None
    clear_perf_range: bool = False
    no_cart_policy: ShopeeNoCartPolicy | None = None
    enabled: bool | None = None
    requires_approval: bool | None = None
    min_interval_sec: int | None = Field(default=None, ge=0, le=86400)


class DeleteAccountResponse(BaseModel):
    id: str
    spc_u: str
    archived: bool = True
    jobs_cancelled: int = 0
    cooldown_until: str


class BulkDeleteAccountsRequest(BaseModel):
    account_ids: list[str] = Field(..., min_length=1, max_length=100)


class BulkDeleteAccountsResponse(BaseModel):
    deleted_count: int
    jobs_cancelled: int
    results: list[DeleteAccountResponse]


class AccountCookieResponse(BaseModel):
    id: str
    spc_u: str
    cookie_whitelist: str
    cookie_raw: str
    cookie_preview: str


class DeviceProfileReadOnly(BaseModel):
    profile_name: str
    hw_model: str
    android_id: str
    b1_len: int
    is_3layer_76b: bool
    read_only: bool = True


class AccountDetailResponse(BaseModel):
    account: ShopeeAccountRow
    device: DeviceProfileReadOnly
    permissions: dict[str, Any] = Field(default_factory=dict)
    finance: dict[str, Any] = Field(default_factory=dict)
    perf_30d: dict[str, Any] = Field(default_factory=dict)
    notifications_count: int = 0


class AccountCheckResponse(BaseModel):
    account: ShopeeAccountRow
    cookie_status: ShopeeCookieStatus
    cookie_error: str = ""
    precheck_ready: bool | None = None
    requests_made: int = 0


class BulkCheckAccountsRequest(BaseModel):
    account_ids: list[str] = Field(..., min_length=1, max_length=50)
    target_machine_id: str | None = None


class BulkCheckItemResult(BaseModel):
    account_id: str
    ok: bool
    cookie_status: ShopeeCookieStatus = "UNKNOWN"
    error: str = ""


class BulkCheckAccountsResponse(BaseModel):
    checked_count: int
    results: list[BulkCheckItemResult]


class AccountPerformanceResponse(BaseModel):
    account_id: str
    range: AccountPerfRange
    orders: int = 0
    clicks: int = 0
    gmv: float = 0.0
    est_commission: float = 0.0
    net_commission: float = 0.0
    latest_data_date: str = ""


class McnReplyRequest(BaseModel):
    mcn_id: str = Field(..., min_length=1, max_length=32, pattern=r"^\d+$")
    request_id: str = Field(..., min_length=1, max_length=32, pattern=r"^\d+$")
    request_type: str = Field(..., min_length=1, max_length=64)
    is_accept: bool
    target_machine_id: str | None = None


class McnReplyResponse(BaseModel):
    ok: bool
    mcn_id: str
    request_id: str
    status_code: int


class AccountNotificationItem(BaseModel):
    action_id: str
    action_cate: int = 0
    action_type: int = 0
    title: str = ""
    content: str = ""
    images: list[str] = Field(default_factory=list)
    createtime: int = 0
    is_unread: bool = False
    url: str = ""


class AccountNotificationsResponse(BaseModel):
    account_id: str
    unread_count: int = 0
    items: list[AccountNotificationItem] = Field(default_factory=list)


class MarkNotificationsReadRequest(BaseModel):
    action_ids: list[str] = Field(default_factory=list)
    category_data: list[dict[str, Any]] = Field(default_factory=list)
    target_machine_id: str | None = None


class MarkNotificationsReadResponse(BaseModel):
    ok: bool
    marked_count: int = 0


class AccountVideoProductItem(BaseModel):
    item_id: str = ""
    shop_id: str = ""
    name: str = ""


class AccountVideoItem(BaseModel):
    post_id: str
    video_id: str = ""
    caption: str = ""
    cover_url: str = ""
    video_url: str = ""
    create_time: int = 0
    views: int = 0
    likes: int = 0
    comments: int = 0
    shares: int = 0
    products_count: int = 0
    published_post_url: str = ""


class AccountVideosResponse(BaseModel):
    account_id: str
    items: list[AccountVideoItem] = Field(default_factory=list)
    has_more: bool = False
    page_context: str = ""


class DeleteAccountVideoResponse(BaseModel):
    ok: bool
    account_id: str
    post_id: str
    error: str = ""


class BulkDeleteAccountVideosRequest(BaseModel):
    post_ids: list[str] = Field(..., min_length=1, max_length=100)
    target_machine_id: str | None = None


class BulkDeleteAccountVideoFailure(BaseModel):
    post_id: str
    error: str = ""


class BulkDeleteAccountVideosResponse(BaseModel):
    account_id: str
    requested: int
    deleted_count: int
    failed_count: int
    deleted_post_ids: list[str] = Field(default_factory=list)
    failures: list[BulkDeleteAccountVideoFailure] = Field(default_factory=list)
