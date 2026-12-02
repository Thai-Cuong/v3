"""System endpoints (Dashboard, unaccent_vi Command Search, Events, 39 Settings, Diagnostics, Cleanup, Prune, Webhook)."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import math
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db_session, ping_postgres, with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import ACTIVE_PUBLISH_STATUSES, quota_guard, vn_today
from app.core.redis_client import ping_redis_cache, ping_redis_queue
from app.core.ssrf import SSRFBlockedError, async_validate_public_url, safe_http_request
from app.models.auth import User
from app.models.desktop import DesktopDevice
from app.models.matching import ProductMatch
from app.models.publishing import ActivityEvent, PublishCampaign, PublishJob, UserSetting
from app.models.studio import MixPreset, RenderJob
from app.models.tiktok import DownloadJob, TiktokChannel, TiktokProduct
from app.routers.auth import get_current_user
from app.schemas.auth import QuotaSnapshot
from app.schemas.system import (
    ActiveTasksSummary,
    ActivityEventItem,
    CleanupStorageResponse,
    CommandSearchAccount,
    CommandSearchChannel,
    CommandSearchMatchingRow,
    CommandSearchPublishJob,
    CommandSearchResponse,
    CommandSearchVideo,
    DashboardAccountDigest,
    DashboardChannelDigest,
    DashboardProgressCard,
    DashboardResponse,
    EventsListResponse,
    EventsSummaryResponse,
    PipelineStepSummary,
    PruneLogsResponse,
    SettingSchemaItem,
    SettingsPatchRequest,
    SettingsResponse,
    SettingsSchemaResponse,
    StorageDiagnostics,
    SystemDiagnosticsResponse,
    TestWebhookRequest,
    TestWebhookResponse,
)
from app.services.media_gc import get_protected_asset_ids, trigger_missing_asset_sync

router = APIRouter(prefix="/api/v3", tags=["system"])

# 45 standard settings across 7 sections (Wave 7 UX parity + Dynamic Concurrency & Auto-Prepare)
ACTIVE_SETTINGS_SCHEMA: tuple[SettingSchemaItem, ...] = (
    # 1. Thu thập TikTok (3)
    SettingSchemaItem(
        key="tiktok.default_video_count",
        section="Thu thập TikTok",
        label="Số video mặc định mỗi lần quét kênh",
        type="integer",
        step=1,
        effect="Số lượng video tối đa lấy mỗi lần thêm/cập nhật kênh TikTok",
        editable=True,
        default=50,
        bounds=(1, 500),
    ),
    SettingSchemaItem(
        key="tiktok.only_with_products",
        section="Thu thập TikTok",
        label="Chỉ lưu video có gắn sản phẩm giỏ hàng",
        type="boolean",
        effect="Bỏ qua các video không gắn sản phẩm TikTok Shop khi quét kênh",
        editable=True,
        default=False,
    ),
    SettingSchemaItem(
        key="tiktok.min_views",
        section="Thu thập TikTok",
        label="Lượt xem tối thiểu để lưu video",
        type="integer",
        step=100,
        effect="Chỉ giữ lại các video đạt từ số lượt xem này trở lên (0 = lấy tất cả)",
        editable=True,
        default=0,
        bounds=(0, 2000000000),
    ),
    # 2. Ghép sản phẩm (4)
    SettingSchemaItem(
        key="matching.default_mode",
        section="Ghép sản phẩm",
        label="Chế độ tìm kiếm sản phẩm mặc định",
        type="enum",
        effect="HYBRID kết hợp cả hình ảnh + tên sản phẩm cho độ chính xác cao nhất",
        editable=True,
        default="HYBRID",
        options=["HYBRID", "IMAGE", "TEXT"],
    ),
    SettingSchemaItem(
        key="shopee.search_result_limit",
        section="Ghép sản phẩm",
        label="Số sản phẩm Shopee gợi ý tối đa",
        type="integer",
        step=1,
        effect="Giới hạn số ứng viên Shopee trả về mỗi lượt tìm kiếm",
        editable=True,
        default=20,
        bounds=(5, 40),
    ),
    SettingSchemaItem(
        key="matching.high_confidence",
        section="Ghép sản phẩm",
        label="Ngưỡng tự động duyệt (%) khi chạy hàng loạt",
        type="integer",
        step=1,
        effect="Tự động xác nhận sản phẩm khi độ khớp đạt từ ngưỡng này trở lên",
        editable=True,
        default=85,
        bounds=(50, 100),
    ),
    SettingSchemaItem(
        key="memory.enabled",
        section="Ghép sản phẩm",
        label="Ghi nhớ sản phẩm đã ghép (Matching Memory)",
        type="boolean",
        effect="Tự động tái sử dụng kết quả đã duyệt cho các video dùng cùng sản phẩm nguồn",
        editable=True,
        default=True,
    ),
    # 3. Video Mix & FFmpeg (19)
    SettingSchemaItem(
        key="studio.default_resolution",
        section="Video Mix & FFmpeg",
        label="Độ phân giải xuất video mặc định",
        type="enum",
        effect="Chuẩn dọc 9:16 cho Shopee Video (1080x1920 sắc nét hoặc 720x1280 nhanh)",
        editable=True,
        default="1080x1920",
        options=["720x1280", "1080x1920", "1280x720", "1920x1080"],
    ),
    SettingSchemaItem(
        key="studio.timeline_fps",
        section="Video Mix & FFmpeg",
        label="Tốc độ khung hình (FPS)",
        type="integer",
        step=1,
        effect="Chuẩn Shopee Video là 30 FPS",
        editable=True,
        default=30,
        bounds=(12, 60),
    ),
    SettingSchemaItem(
        key="ffmpeg.video_codec",
        section="Video Mix & FFmpeg",
        label="Bộ mã hóa video (Codec)",
        type="enum",
        effect="H.264 tương thích tốt nhất với Shopee Android APK",
        editable=True,
        default="h264",
        options=["h264", "hevc"],
    ),
    SettingSchemaItem(
        key="ffmpeg.crf",
        section="Video Mix & FFmpeg",
        label="Chất lượng nén CRF (16-30)",
        type="integer",
        step=1,
        effect="Số càng nhỏ video càng nét (khuyên dùng 22-24)",
        editable=True,
        default=23,
        bounds=(16, 35),
    ),
    SettingSchemaItem(
        key="mix.android_clean",
        section="Video Mix & FFmpeg",
        label="Xóa dấu vết FFmpeg (Chuẩn Android-Clean)",
        type="boolean",
        effect="Loại bỏ metadata Lavf/x264 SEI để video giống quay trực tiếp từ điện thoại Android",
        editable=True,
        default=True,
    ),
    SettingSchemaItem(
        key="mix.flip_h",
        section="Video Mix & FFmpeg",
        label="Lật ngang video mặc định",
        type="boolean",
        effect="Tránh bật nếu video có nhiều chữ hoặc nhãn sản phẩm cần đọc rõ",
        editable=True,
        default=False,
    ),
    SettingSchemaItem(
        key="mix.speed",
        section="Video Mix & FFmpeg",
        label="Tốc độ phát video (x)",
        type="number",
        step=0.01,
        effect="1.03 - 1.05 giúp đổi nhịp chống trùng mà vẫn tự nhiên",
        editable=True,
        default=1.04,
        bounds=(0.75, 1.5),
    ),
    SettingSchemaItem(
        key="mix.crop_zoom",
        section="Video Mix & FFmpeg",
        label="Phóng cắt viền chống trùng (%)",
        type="number",
        step=0.5,
        effect="Cắt nhẹ viền xung quanh 2-4% để đổi hash khung hình",
        editable=True,
        default=3.0,
        bounds=(0, 15),
    ),
    SettingSchemaItem(
        key="mix.start_trim",
        section="Video Mix & FFmpeg",
        label="Cắt bỏ đoạn đầu (giây)",
        type="number",
        step=0.1,
        effect="Bỏ 0.2 - 0.4 giây đầu để loại bỏ khung hình mở đầu giống bản gốc",
        editable=True,
        default=0.3,
        bounds=(0, 30),
    ),
    SettingSchemaItem(
        key="mix.end_trim",
        section="Video Mix & FFmpeg",
        label="Cắt bỏ đoạn cuối (giây)",
        type="number",
        step=0.1,
        effect="Bỏ 0.3 - 0.5 giây cuối (đoạn logo TikTok nếu có)",
        editable=True,
        default=0.4,
        bounds=(0, 30),
    ),
    SettingSchemaItem(
        key="mix.fit",
        section="Video Mix & FFmpeg",
        label="Kiểu căn khung hình",
        type="enum",
        effect="cover phủ kín màn hình không viền đen; contain giữ nguyên tỷ lệ có viền",
        editable=True,
        default="cover",
        options=["cover", "contain"],
    ),
    SettingSchemaItem(
        key="mix.brightness",
        section="Video Mix & FFmpeg",
        label="Độ sáng (Brightness)",
        type="number",
        step=0.01,
        effect="Tăng nhẹ +0.02 giúp video sáng tươi hơn bản gốc",
        editable=True,
        default=0.02,
        bounds=(-0.5, 0.5),
    ),
    SettingSchemaItem(
        key="mix.contrast",
        section="Video Mix & FFmpeg",
        label="Độ tương phản (Contrast)",
        type="number",
        step=0.01,
        effect="Mặc định 1.05 tạo chiều sâu hình ảnh",
        editable=True,
        default=1.05,
        bounds=(0.5, 2.0),
    ),
    SettingSchemaItem(
        key="mix.saturation",
        section="Video Mix & FFmpeg",
        label="Độ bão hòa màu (Saturation)",
        type="number",
        step=0.01,
        effect="Mặc định 1.06 làm màu sản phẩm bắt mắt hơn",
        editable=True,
        default=1.06,
        bounds=(0, 3.0),
    ),
    SettingSchemaItem(
        key="mix.sharpen",
        section="Video Mix & FFmpeg",
        label="Độ sắc nét (Unsharp)",
        type="number",
        step=0.05,
        effect="Tăng độ nét nhẹ 0.3 - 0.4",
        editable=True,
        default=0.35,
        bounds=(0, 1.5),
    ),
    SettingSchemaItem(
        key="mix.audio_pitch",
        section="Video Mix & FFmpeg",
        label="Cao độ âm thanh (Pitch)",
        type="number",
        step=0.01,
        effect="1.02 thay đổi phổ âm thanh chống trùng mà vẫn giữ tự nhiên",
        editable=True,
        default=1.02,
        bounds=(0.9, 1.1),
    ),
    SettingSchemaItem(
        key="mix.volume",
        section="Video Mix & FFmpeg",
        label="Âm lượng (Volume)",
        type="number",
        step=0.05,
        effect="1.0 giữ nguyên âm lượng gốc",
        editable=True,
        default=1.0,
        bounds=(0.1, 3.0),
    ),
    SettingSchemaItem(
        key="mix.mute",
        section="Video Mix & FFmpeg",
        label="Tắt tiếng video mặc định",
        type="boolean",
        effect="Xóa bỏ hoàn toàn kênh âm thanh khi xuất video",
        editable=True,
        default=False,
    ),
    SettingSchemaItem(
        key="mix.text_position",
        section="Video Mix & FFmpeg",
        label="Vị trí chữ chèn mặc định",
        type="enum",
        effect="bottom_safe tránh đè lên giỏ hàng và mô tả Shopee Video",
        editable=True,
        default="bottom_safe",
        options=["bottom_safe", "top", "center"],
    ),
    # 4. Đăng & Lịch Shopee (9)
    SettingSchemaItem(
        key="publish.default_daily_quota",
        section="Đăng & Lịch Shopee",
        label="Số video đăng mỗi ngày mặc định / tài khoản",
        type="integer",
        step=1,
        effect="Giá trị mặc định khi tạo Quy tắc đăng tự động mới",
        editable=True,
        default=5,
        bounds=(1, 50),
    ),
    SettingSchemaItem(
        key="publish.default_interval_minutes",
        section="Đăng & Lịch Shopee",
        label="Khoảng cách giữa các bài đăng (phút)",
        type="integer",
        step=5,
        effect="Giãn cách an toàn khi lên lịch nhiều video liên tiếp",
        editable=True,
        default=120,
        bounds=(5, 1440),
    ),
    SettingSchemaItem(
        key="publish.auto_attach_cart",
        section="Đăng & Lịch Shopee",
        label="Tự động gắn giỏ hàng sản phẩm Shopee",
        type="boolean",
        effect="Gắn kèm sản phẩm Shopee đã khớp vào bài đăng video",
        editable=True,
        default=True,
    ),
    SettingSchemaItem(
        key="publish.no_cart_policy",
        section="Đăng & Lịch Shopee",
        label="Khi tài khoản không có quyền gắn giỏ hàng",
        type="enum",
        effect="Áp dụng mặc định khi đăng video có sản phẩm nhưng tài khoản chưa mở giỏ hàng",
        editable=True,
        default="block",
        options=["block", "post_without_cart"],
    ),
    SettingSchemaItem(
        key="publish.default_window_start",
        section="Đăng & Lịch Shopee",
        label="Giờ bắt đầu khung đăng mặc định",
        type="string",
        effect="Giờ mở khung rải lịch đăng tự động mỗi ngày (HH:MM)",
        editable=True,
        default="08:00",
    ),
    SettingSchemaItem(
        key="publish.default_window_end",
        section="Đăng & Lịch Shopee",
        label="Giờ kết thúc khung đăng mặc định",
        type="string",
        effect="Giờ đóng khung rải lịch đăng tự động mỗi ngày (HH:MM)",
        editable=True,
        default="22:00",
    ),
    SettingSchemaItem(
        key="publish.default_jitter_minutes",
        section="Đăng & Lịch Shopee",
        label="Độ lệch giờ ngẫu nhiên mặc định (± phút)",
        type="integer",
        step=1,
        effect="Tự động xê dịch giờ đăng để lịch tự nhiên, tránh trùng phút",
        editable=True,
        default=10,
        bounds=(0, 60),
    ),
    SettingSchemaItem(
        key="publish.caption_template",
        section="Đăng & Lịch Shopee",
        label="Mẫu mô tả (Caption) mặc định",
        type="string",
        effect="Hỗ trợ {product_name}, {hashtags}, {video_desc} (tương thích {product_title}, {video_caption}); tự gói gọn tối đa 150 ký tự",
        editable=True,
        default="{product_title} — xem ngay giỏ hàng góc trái {hashtags}",
    ),
    SettingSchemaItem(
        key="publish.default_hashtags",
        section="Đăng & Lịch Shopee",
        label="Hashtag mặc định cho bài đăng",
        type="string",
        effect="Chèn vào biến {hashtags} hoặc nối cuối mô tả nếu chưa có hashtag",
        editable=True,
        default="#shopeevideo #review #sanphamhay",
    ),
    # 5. Tài khoản Shopee (1)
    SettingSchemaItem(
        key="accounts.default_perf_range",
        section="Tài khoản Shopee",
        label="Khoảng thời gian thống kê Affiliate mặc định",
        type="enum",
        effect="Áp dụng cho cột doanh thu / hoa hồng trên trang Quản lý tài khoản",
        editable=True,
        default="7d",
        options=["yesterday", "7d", "30d"],
    ),
    # 6. Lưu trữ & Cảnh báo (3)
    SettingSchemaItem(
        key="storage.retention_days",
        section="Lưu trữ & Cảnh báo",
        label="Tự dọn video đã mix trên PC sau (ngày)",
        type="integer",
        step=1,
        effect="0 = không tự xóa; >0 = dọn file render cũ trên ShopeeVideo.exe khi bấm Dọn bộ nhớ",
        editable=True,
        default=0,
        bounds=(0, 365),
    ),
    SettingSchemaItem(
        key="storage.max_backups",
        section="Lưu trữ & Cảnh báo",
        label="Số bản sao lưu tối đa giữ lại",
        type="integer",
        step=1,
        effect="Giới hạn lưu trữ bản dự phòng",
        editable=True,
        default=5,
        bounds=(1, 50),
    ),
    SettingSchemaItem(
        key="alerts.webhook_url",
        section="Lưu trữ & Cảnh báo",
        label="Webhook cảnh báo lỗi (Discord / Telegram / Custom)",
        type="string",
        effect="Nhận thông báo tức thì khi có lệnh đăng bài thất bại",
        editable=True,
        default="",
    ),
    # 7. Hiệu năng & Tự động hóa (6)
    SettingSchemaItem(
        key="download.max_concurrency",
        section="Hiệu năng & Tự động hóa",
        label="Số luồng tải video MP4 song song",
        type="integer",
        step=1,
        effect="Số video tải về máy tính đồng thời (tăng quá cao trên máy yếu có thể chậm mạng)",
        editable=True,
        default=3,
        bounds=(1, 8),
    ),
    SettingSchemaItem(
        key="mix.max_concurrency",
        section="Hiệu năng & Tự động hóa",
        label="Số luồng Mix video song song",
        type="integer",
        step=1,
        effect="Số video xử lý FFmpeg cùng lúc trên máy tính (tăng quá cao có thể tốn CPU)",
        editable=True,
        default=2,
        bounds=(1, 6),
    ),
    SettingSchemaItem(
        key="publish.max_concurrency",
        section="Hiệu năng & Tự động hóa",
        label="Số tài khoản Shopee đăng bài song song",
        type="integer",
        step=1,
        effect="Số tài khoản khác nhau được phép đăng cùng lúc (mỗi tài khoản luôn chỉ đăng tuần tự 1 bài)",
        editable=True,
        default=2,
        bounds=(1, 4),
    ),
    SettingSchemaItem(
        key="sync.max_concurrency",
        section="Hiệu năng & Tự động hóa",
        label="Số luồng quét kênh & đồng bộ song song",
        type="integer",
        step=1,
        effect="Số kênh TikTok hoặc tài khoản Shopee được kiểm tra/đồng bộ cùng lúc",
        editable=True,
        default=2,
        bounds=(1, 4),
    ),
    SettingSchemaItem(
        key="pipeline.auto_prepare_on_match",
        section="Hiệu năng & Tự động hóa",
        label="Tự động tải & Mix video sau khi khóa sản phẩm",
        type="boolean",
        effect="Tự động tải MP4 và Mix theo mẫu mặc định ngay khi khóa sản phẩm Shopee (khi máy tính trực tuyến)",
        editable=True,
        default=True,
    ),
    SettingSchemaItem(
        key="pipeline.auto_prepare_no_cart_videos",
        section="Hiệu năng & Tự động hóa",
        label="Tự chuẩn bị cả video không gắn giỏ hàng",
        type="boolean",
        effect="Mở rộng tự động tải & Mix cho video không gắn sản phẩm giỏ hàng",
        editable=True,
        default=False,
    ),
)

CONCURRENCY_SETTING_KEYS: frozenset[str] = frozenset(
    {
        "download.max_concurrency",
        "mix.max_concurrency",
        "publish.max_concurrency",
    }
)

_EXTRA_INTERNAL_SETTINGS: dict[str, SettingSchemaItem] = {
    "ui.sidebar_collapsed": SettingSchemaItem(
        key="ui.sidebar_collapsed",
        section="Giao diện",
        label="Thu gọn thanh điều hướng",
        type="boolean",
        effect="Trạng thái thu gọn sidebar trên trình duyệt",
        editable=True,
        default=False,
    ),
    "mix.default_preset_name": SettingSchemaItem(
        key="mix.default_preset_name",
        section="Video Mix & FFmpeg",
        label="Preset Mix mặc định",
        type="string",
        effect="Tên Preset chống trùng lặp mặc định",
        editable=True,
        default="Chống trùng nhẹ — Chuẩn Shopee",
    ),
}

SETTINGS_SCHEMA_INDEX: dict[str, SettingSchemaItem] = {
    **{item.key: item for item in ACTIVE_SETTINGS_SCHEMA},
    **_EXTRA_INTERNAL_SETTINGS,
}

SETTINGS_SECTIONS: tuple[str, ...] = tuple(dict.fromkeys(item.section for item in ACTIVE_SETTINGS_SCHEMA))


def default_settings_values() -> dict[str, Any]:
    values: dict[str, Any] = {item.key: item.default for item in ACTIVE_SETTINGS_SCHEMA}
    for key, extra in _EXTRA_INTERNAL_SETTINGS.items():
        values[key] = extra.default
    return values


def _is_valid_hhmm(raw: str) -> bool:
    s = raw.strip()
    if len(s) != 5 or s[2] != ":":
        return False
    hh_s, mm_s = s[:2], s[3:]
    if not (hh_s.isdigit() and mm_s.isdigit()):
        return False
    hh, mm = int(hh_s), int(mm_s)
    return 0 <= hh <= 23 and 0 <= mm <= 59


def _escape_like(raw: str) -> str:
    return raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def _validate_settings_patch(patch: dict[str, Any]) -> None:
    for key, val in patch.items():
        definition = SETTINGS_SCHEMA_INDEX.get(key)
        if definition is None or not definition.editable:
            raise AppError(
                status_code=422,
                code=ErrorCode.VALIDATION_ERROR,
                message=f"Không hỗ trợ khóa cài đặt: '{key}'.",
                details={"key": key},
            )

        if definition.type == "boolean":
            if not isinstance(val, bool):
                raise AppError(
                    status_code=422,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Giá trị '{key}' phải là kiểu boolean.",
                    details={"key": key},
                )
        elif definition.type == "integer":
            if isinstance(val, bool) or not isinstance(val, int):
                raise AppError(
                    status_code=422,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Giá trị '{key}' phải là số nguyên hợp lệ.",
                    details={"key": key},
                )
            if definition.bounds is not None and not (definition.bounds[0] <= val <= definition.bounds[1]):
                raise AppError(
                    status_code=422,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Giá trị '{key}' phải nằm trong khoảng [{int(definition.bounds[0])}, {int(definition.bounds[1])}].",
                    details={"key": key, "bounds": list(definition.bounds)},
                )
        elif definition.type == "number":
            if isinstance(val, bool) or not isinstance(val, (int, float)) or math.isnan(val) or math.isinf(val):
                raise AppError(
                    status_code=422,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Giá trị '{key}' phải là số hợp lệ.",
                    details={"key": key},
                )
            if definition.bounds is not None and not (definition.bounds[0] <= float(val) <= definition.bounds[1]):
                raise AppError(
                    status_code=422,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Giá trị '{key}' phải nằm trong khoảng [{definition.bounds[0]:g}, {definition.bounds[1]:g}].",
                    details={"key": key, "bounds": list(definition.bounds)},
                )
        elif definition.type == "enum":
            if not isinstance(val, str) or (definition.options is not None and val not in definition.options):
                raise AppError(
                    status_code=422,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Giá trị '{key}' không nằm trong danh sách lựa chọn hợp lệ.",
                    details={"key": key, "options": definition.options or []},
                )
        elif definition.type == "string":
            if not isinstance(val, str):
                raise AppError(
                    status_code=422,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Giá trị '{key}' phải là chuỗi.",
                    details={"key": key},
                )
            if len(val) > 2048:
                raise AppError(
                    status_code=422,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Giá trị '{key}' vượt quá 2048 ký tự.",
                    details={"key": key},
                )
            if key in {"publish.default_window_start", "publish.default_window_end"} and not _is_valid_hhmm(val):
                raise AppError(
                    status_code=422,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Giá trị '{key}' phải đúng định dạng HH:MM (00:00 - 23:59).",
                    details={"key": key},
                )
            if key == "alerts.webhook_url" and val.strip():
                try:
                    await async_validate_public_url(val.strip(), require_https=True)
                except SSRFBlockedError as exc:
                    raise AppError(
                        status_code=422,
                        code=ErrorCode.VALIDATION_ERROR,
                        message=f"alerts.webhook_url bị chặn bởi SSRF Guard: {exc}",
                        details={"key": key, "reason": exc.reason},
                    ) from exc


async def _ping_signer_tcp(host: str, port: int, timeout_sec: float = 1.5) -> bool:
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout_sec)
        _ = reader
        writer.close()
        await writer.wait_closed()
        return True
    except Exception:
        return False


def _get_online_desktop_devices(request: Request, user_id: str) -> list[dict[str, Any]]:
    hub = getattr(request.app.state, "tunnel_hub", None)
    if hub is None:
        return []
    for method_name in ("get_online_devices", "online_devices", "list_online_devices"):
        fn = getattr(hub, method_name, None)
        if callable(fn):
            res = fn(user_id)
            if isinstance(res, list):
                return res
    return []


async def _dispatch_tunnel_action(
    hub: Any,
    *,
    user_id: str,
    action: str,
    payload: dict[str, Any],
    target_machine_id: str | None = None,
    timeout_sec: float = 20.0,
) -> dict[str, Any]:
    dispatch_fn = getattr(hub, "dispatch", None)
    if not callable(dispatch_fn):
        raise RuntimeError("tunnel_hub does not expose callable dispatch()")
    call_result = dispatch_fn(
        user_id=user_id,
        action=action,
        payload=payload,
        target_machine_id=target_machine_id,
        timeout_sec=timeout_sec,
    )
    resolved = await call_result if inspect.isawaitable(call_result) else call_result
    return resolved if isinstance(resolved, dict) else {"ok": False, "error": "invalid_tunnel_response"}


def _job_stage_meta(status: str) -> tuple[str, str, int]:
    mapping: dict[str, tuple[str, str, int]] = {
        "RUNNING": ("Đang tải lên Shopee", "info", 88),
        "PREPARING_MIX": ("Đang chuẩn bị Mix video", "info", 65),
        "READY": ("Sẵn sàng đăng", "info", 80),
        "SCHEDULED": ("Đã lên lịch", "info", 75),
        "QUEUED": ("Đang chờ xử lý", "neutral", 55),
        "RETRY_WAIT": ("Chờ thử lại", "warning", 70),
        "PUBLISHED": ("Đã đăng thành công", "success", 100),
        "DRYRUN_OK": ("Kiểm thử thành công", "success", 95),
        "FAILED": ("Đăng thất bại", "danger", 60),
        "OUTCOME_UNKNOWN": ("Cần đối soát kết quả", "warning", 90),
        "CANCELLED": ("Đã hủy", "neutral", 0),
    }
    return mapping.get(status, ("Đang chờ", "neutral", 50))


@router.get("/dashboard", response_model=DashboardResponse)
async def get_dashboard(
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> DashboardResponse:
    """Aggregate 5-step pipeline KPIs and single-source daily_quota snapshot under FORCE RLS."""
    quota_dict = await quota_guard.get_user_quota_snapshot(session, current_user)
    daily_quota = QuotaSnapshot.model_validate(quota_dict)
    today = vn_today()

    async with with_tenant_tx(session, current_user.id):
        acc_row = (
            await session.execute(
                text(
                    """
                    SELECT
                        COUNT(*) AS total,
                        COUNT(*) FILTER (WHERE cookie_status = 'LIVE') AS live_cnt,
                        COUNT(*) FILTER (WHERE cookie_status IN ('EXPIRED', 'DEAD', 'INVALID')) AS expired_cnt
                    FROM shopee_accounts
                    WHERE user_id = :uid AND archived_at IS NULL
                    """
                ),
                {"uid": current_user.id},
            )
        ).mappings().one()

        channels_total = int(
            (
                await session.execute(
                    select(func.count(TiktokChannel.id)).where(
                        TiktokChannel.user_id == current_user.id,
                        TiktokChannel.archived_at.is_(None),
                    )
                )
            ).scalar_one()
            or 0
        )

        vid_row = (
            await session.execute(
                text(
                    """
                    SELECT
                        COUNT(*) AS total,
                        COUNT(*) FILTER (WHERE is_ec_video OR has_shop_product) AS ec_cnt,
                        COUNT(*) FILTER (WHERE local_status IN ('DOWNLOADED', 'MIXED')) AS dl_cnt,
                        COUNT(*) FILTER (WHERE mix_status = 'MIXED' OR local_status = 'MIXED') AS mixed_cnt
                    FROM tiktok_videos
                    WHERE user_id = :uid
                    """
                ),
                {"uid": current_user.id},
            )
        ).mappings().one()

        products_total = int(
            (
                await session.execute(
                    select(func.count(TiktokProduct.id)).where(TiktokProduct.user_id == current_user.id)
                )
            ).scalar_one()
            or 0
        )

        matches_confirmed = int(
            (
                await session.execute(
                    select(func.count(func.distinct(ProductMatch.tiktok_product_id))).where(
                        ProductMatch.user_id == current_user.id,
                        ProductMatch.status == "CONFIRMED",
                    )
                )
            ).scalar_one()
            or 0
        )

        matches_pending = int(
            (
                await session.execute(
                    text(
                        """
                        SELECT COUNT(*)
                        FROM tiktok_products tp
                        WHERE tp.user_id = :uid
                          AND tp.auto_match_status <> 'REJECTED'
                          AND NOT EXISTS (
                              SELECT 1 FROM product_matches pm
                              WHERE pm.user_id = tp.user_id
                                AND pm.tiktok_product_id = tp.id
                                AND pm.status = 'CONFIRMED'
                          )
                        """
                    ),
                    {"uid": current_user.id},
                )
            ).scalar_one()
            or 0
        )

        presets_count = int(
            (
                await session.execute(
                    select(func.count(MixPreset.id)).where(MixPreset.user_id == current_user.id)
                )
            ).scalar_one()
            or 0
        )

        campaigns_active = int(
            (
                await session.execute(
                    select(func.count(PublishCampaign.id)).where(
                        PublishCampaign.user_id == current_user.id,
                        PublishCampaign.enabled.is_(True),
                    )
                )
            ).scalar_one()
            or 0
        )

        jobs_row = (
            await session.execute(
                text(
                    """
                    SELECT
                        COUNT(*) FILTER (WHERE status = 'PUBLISHED') AS live_pub,
                        COUNT(*) FILTER (WHERE status = 'DRYRUN_OK') AS dryrun_cnt,
                        COUNT(*) FILTER (
                            WHERE status IN ('QUEUED', 'SCHEDULED', 'PREPARING_MIX', 'READY', 'RETRY_WAIT')
                        ) AS pending_cnt,
                        COUNT(*) FILTER (WHERE status IN ('FAILED', 'OUTCOME_UNKNOWN')) AS failed_cnt
                    FROM publish_jobs
                    WHERE user_id = :uid
                    """
                ),
                {"uid": current_user.id},
            )
        ).mappings().one()

        setting_dq = (
            await session.execute(
                select(UserSetting.value_json).where(
                    UserSetting.user_id == current_user.id,
                    UserSetting.key == "publish.default_daily_quota",
                )
            )
        ).scalar_one_or_none()
        default_dq = int(setting_dq) if isinstance(setting_dq, int) and setting_dq > 0 else 5

        acc_digest_rows = (
            await session.execute(
                text(
                    """
                    SELECT
                        a.id, a.name, a.spc_u, a.nickname, a.username, a.avatar_url, a.cookie_status,
                        COALESCE((
                            SELECT u.publish_count
                            FROM usage_daily_accounts u
                            WHERE u.user_id = a.user_id
                              AND u.account_id = a.id
                              AND u.usage_date = :today
                        ), 0) AS published_today,
                        (
                            SELECT COUNT(*)
                            FROM publish_jobs j
                            WHERE j.user_id = a.user_id
                              AND j.account_id = a.id
                              AND j.status IN ('QUEUED', 'SCHEDULED', 'PREPARING_MIX', 'READY', 'RETRY_WAIT')
                        ) AS scheduled_pending,
                        LEAST(
                            COALESCE(NULLIF(a.daily_quota, 0), :default_dq),
                            :plan_cap
                        ) AS effective_quota
                    FROM shopee_accounts a
                    WHERE a.user_id = :uid AND a.archived_at IS NULL
                    ORDER BY a.created_at DESC
                    LIMIT 8
                    """
                ),
                {
                    "uid": current_user.id,
                    "today": today,
                    "default_dq": default_dq,
                    "plan_cap": daily_quota.daily_publish_per_account,
                },
            )
        ).mappings().all()

        ch_digest_rows = (
            await session.execute(
                text(
                    """
                    SELECT
                        c.id, c.handle, COALESCE(NULLIF(c.display_name, ''), c.nickname, '') AS display_name,
                        c.avatar_url,
                        (SELECT COUNT(*) FROM tiktok_videos v WHERE v.user_id = c.user_id AND v.channel_id = c.id) AS video_count,
                        (SELECT COUNT(*) FROM tiktok_videos v WHERE v.user_id = c.user_id AND v.channel_id = c.id AND (v.is_ec_video OR v.has_shop_product)) AS ec_video_count,
                        (SELECT COUNT(*) FROM tiktok_videos v WHERE v.user_id = c.user_id AND v.channel_id = c.id AND v.local_status IN ('DOWNLOADED', 'MIXED')) AS downloaded_count,
                        (
                            SELECT COUNT(DISTINCT tvp.product_id)
                            FROM tiktok_video_products tvp
                            JOIN tiktok_videos v ON v.user_id = tvp.user_id AND v.video_id = tvp.video_id
                            WHERE v.user_id = c.user_id AND v.channel_id = c.id
                        ) AS product_count
                    FROM tiktok_channels c
                    WHERE c.user_id = :uid AND c.archived_at IS NULL
                    ORDER BY c.created_at DESC
                    LIMIT 6
                    """
                ),
                {"uid": current_user.id},
            )
        ).mappings().all()

        card_rows = (
            await session.execute(
                text(
                    """
                    SELECT
                        j.id, COALESCE(j.tiktok_video_id, '') AS video_id, j.published_post_id AS post_id,
                        COALESCE(v.cover_url, '') AS thumbnail_url,
                        COALESCE(a.name, '') AS account_name,
                        COALESCE(c.handle, '') AS channel_handle,
                        j.caption, j.status, j.target_date, j.scheduled_at, j.executed_at
                    FROM publish_jobs j
                    LEFT JOIN shopee_accounts a ON a.id = j.account_id AND a.user_id = j.user_id
                    LEFT JOIN tiktok_videos v ON v.user_id = j.user_id AND v.video_id = j.tiktok_video_id
                    LEFT JOIN tiktok_channels c ON c.id = v.channel_id AND c.user_id = v.user_id
                    WHERE j.user_id = :uid
                    ORDER BY
                        CASE j.status
                            WHEN 'RUNNING' THEN 0
                            WHEN 'SCHEDULED' THEN 1
                            WHEN 'READY' THEN 2
                            WHEN 'FAILED' THEN 3
                            ELSE 4
                        END,
                        COALESCE(j.scheduled_at, j.created_at) DESC
                    LIMIT 8
                    """
                ),
                {"uid": current_user.id},
            )
        ).mappings().all()

        recent_event_models = (
            await session.execute(
                select(ActivityEvent)
                .where(ActivityEvent.user_id == current_user.id)
                .order_by(ActivityEvent.created_at.desc(), ActivityEvent.id.desc())
                .limit(10)
            )
        ).scalars().all()

        db_online_devices = int(
            (
                await session.execute(
                    select(func.count(DesktopDevice.id)).where(
                        DesktopDevice.user_id == current_user.id,
                        DesktopDevice.is_online.is_(True),
                    )
                )
            ).scalar_one()
            or 0
        )

    ram_devices = _get_online_desktop_devices(request, str(current_user.id))
    desktop_online_count = len(ram_devices) if getattr(request.app.state, "tunnel_hub", None) is not None else db_online_devices

    accounts_total = int(acc_row["total"])
    accounts_live = int(acc_row["live_cnt"])
    accounts_expired = int(acc_row["expired_cnt"])
    videos_total = int(vid_row["total"])
    ec_videos_total = int(vid_row["ec_cnt"])
    videos_downloaded = int(vid_row["dl_cnt"])
    mixed_videos = int(vid_row["mixed_cnt"])
    live_published = int(jobs_row["live_pub"])
    dryrun_ok_count = int(jobs_row["dryrun_cnt"])
    scheduled_pending = int(jobs_row["pending_cnt"])
    failed_jobs = int(jobs_row["failed_cnt"])

    pipeline_steps = [
        PipelineStepSummary(
            step=1,
            key="accounts",
            label="Tài khoản Shopee",
            total=accounts_total,
            ready=accounts_live,
            completed=accounts_live > 0,
        ),
        PipelineStepSummary(
            step=2,
            key="channels",
            label="Kênh & Video TikTok",
            total=videos_total,
            ready=videos_downloaded,
            completed=videos_downloaded > 0,
        ),
        PipelineStepSummary(
            step=3,
            key="matching",
            label="Ghép sản phẩm Shopee",
            total=products_total,
            ready=matches_confirmed,
            completed=matches_confirmed > 0,
        ),
        PipelineStepSummary(
            step=4,
            key="studio",
            label="Video Mix Studio",
            total=videos_downloaded,
            ready=mixed_videos,
            completed=mixed_videos > 0,
        ),
        PipelineStepSummary(
            step=5,
            key="publishing",
            label="Đăng & Lịch Shopee",
            total=scheduled_pending + live_published,
            ready=live_published,
            completed=live_published > 0,
        ),
    ]

    progress_cards: list[DashboardProgressCard] = []
    for r in card_rows:
        stage_label, tone_str, pct = _job_stage_meta(str(r["status"]))
        tone_typed: Any = tone_str
        progress_cards.append(
            DashboardProgressCard(
                job_id=r["id"],
                video_id=str(r["video_id"] or ""),
                post_id=str(r["post_id"] or ""),
                thumbnail_url=str(r["thumbnail_url"] or ""),
                account_name=str(r["account_name"] or ""),
                channel_handle=str(r["channel_handle"] or ""),
                caption=str(r["caption"] or ""),
                stage_label=stage_label,
                progress_pct=pct,
                tone=tone_typed,
                status=str(r["status"]),
                target_date=r["target_date"],
                scheduled_at=r["scheduled_at"],
                executed_at=r["executed_at"],
            )
        )

    return DashboardResponse(
        accounts_total=accounts_total,
        accounts_live=accounts_live,
        accounts_expired=accounts_expired,
        channels_total=channels_total,
        videos_total=videos_total,
        ec_videos_total=ec_videos_total,
        videos_downloaded=videos_downloaded,
        products_total=products_total,
        matches_confirmed=matches_confirmed,
        matches_pending=matches_pending,
        mixed_videos=mixed_videos,
        presets_count=presets_count,
        campaigns_active=campaigns_active,
        published_today=daily_quota.publish_total_used,
        live_published=live_published,
        dryrun_ok_count=dryrun_ok_count,
        scheduled_pending=scheduled_pending,
        failed_jobs=failed_jobs,
        desktop_online_count=desktop_online_count,
        daily_quota=daily_quota,
        pipeline_steps=pipeline_steps,
        accounts_digest=[
            DashboardAccountDigest(
                id=r["id"],
                name=str(r["name"]),
                spc_u=str(r["spc_u"] or ""),
                nickname=str(r["nickname"] or ""),
                username=str(r["username"] or ""),
                avatar_url=str(r["avatar_url"] or ""),
                cookie_status=str(r["cookie_status"] or "UNKNOWN"),
                published_today=int(r["published_today"]),
                daily_quota=int(r["effective_quota"]),
                scheduled_pending=int(r["scheduled_pending"]),
            )
            for r in acc_digest_rows
        ],
        channels_digest=[
            DashboardChannelDigest(
                id=r["id"],
                handle=str(r["handle"]),
                display_name=str(r["display_name"] or ""),
                avatar_url=str(r["avatar_url"] or ""),
                video_count=int(r["video_count"]),
                ec_video_count=int(r["ec_video_count"]),
                downloaded_count=int(r["downloaded_count"]),
                product_count=int(r["product_count"]),
            )
            for r in ch_digest_rows
        ],
        video_progress_cards=progress_cards,
        recent_events=[ActivityEventItem.model_validate(ev) for ev in recent_event_models],
    )


@router.get("/command-search", response_model=CommandSearchResponse)
async def command_search(
    q: str = Query(default="", max_length=120),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> CommandSearchResponse:
    """Global Vietnamese accent-insensitive search powered by PostgreSQL `unaccent_vi()` under FORCE RLS."""
    cleaned = q.strip()
    if not cleaned:
        return CommandSearchResponse(
            query="",
            accounts=[],
            channels=[],
            videos=[],
            publish_jobs=[],
            matching_rows=[],
        )

    pattern = f"%{_escape_like(cleaned)}%"

    async with with_tenant_tx(session, current_user.id):
        account_rows = (
            await session.execute(
                text(
                    """
                    SELECT id, name, username, group_name, cookie_status, spc_u
                    FROM shopee_accounts
                    WHERE user_id = :uid
                      AND archived_at IS NULL
                      AND (
                          unaccent_vi(name) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR unaccent_vi(username) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR unaccent_vi(nickname) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR unaccent_vi(group_name) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR spc_u ILIKE :pat ESCAPE '\\'
                      )
                    ORDER BY updated_at DESC, created_at DESC
                    LIMIT 8
                    """
                ),
                {"uid": current_user.id, "pat": pattern},
            )
        ).mappings().all()

        channel_rows = (
            await session.execute(
                text(
                    """
                    SELECT
                        c.id, c.handle,
                        COALESCE(NULLIF(c.display_name, ''), c.nickname, '') AS display_name,
                        (SELECT COUNT(*) FROM tiktok_videos v WHERE v.user_id = c.user_id AND v.channel_id = c.id) AS video_count
                    FROM tiktok_channels c
                    WHERE c.user_id = :uid
                      AND c.archived_at IS NULL
                      AND (
                          unaccent_vi(c.handle) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR unaccent_vi(c.display_name) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR unaccent_vi(c.nickname) LIKE unaccent_vi(:pat) ESCAPE '\\'
                      )
                    ORDER BY c.created_at DESC
                    LIMIT 8
                    """
                ),
                {"uid": current_user.id, "pat": pattern},
            )
        ).mappings().all()

        video_rows = (
            await session.execute(
                text(
                    """
                    SELECT
                        v.video_id, v.description AS caption,
                        COALESCE(c.handle, '') AS handle,
                        v.local_status, v.mix_status
                    FROM tiktok_videos v
                    LEFT JOIN tiktok_channels c ON c.id = v.channel_id AND c.user_id = v.user_id
                    WHERE v.user_id = :uid
                      AND (
                          v.video_id ILIKE :pat ESCAPE '\\'
                          OR unaccent_vi(v.description) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR unaccent_vi(COALESCE(c.handle, '')) LIKE unaccent_vi(:pat) ESCAPE '\\'
                      )
                    ORDER BY v.updated_at DESC
                    LIMIT 8
                    """
                ),
                {"uid": current_user.id, "pat": pattern},
            )
        ).mappings().all()

        job_rows = (
            await session.execute(
                text(
                    """
                    SELECT
                        j.id,
                        COALESCE(j.tiktok_video_id, '') AS video_id,
                        j.published_post_id AS post_id,
                        j.caption,
                        j.status,
                        COALESCE(a.name, '') AS account_name,
                        j.target_date,
                        j.scheduled_at
                    FROM publish_jobs j
                    LEFT JOIN shopee_accounts a ON a.id = j.account_id AND a.user_id = j.user_id
                    WHERE j.user_id = :uid
                      AND (
                          unaccent_vi(j.caption) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR unaccent_vi(COALESCE(a.name, '')) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR COALESCE(j.tiktok_video_id, '') ILIKE :pat ESCAPE '\\'
                          OR j.published_post_id ILIKE :pat ESCAPE '\\'
                      )
                    ORDER BY COALESCE(j.scheduled_at, j.created_at) DESC
                    LIMIT 8
                    """
                ),
                {"uid": current_user.id, "pat": pattern},
            )
        ).mappings().all()

        matching_rows = (
            await session.execute(
                text(
                    """
                    SELECT
                        tp.product_id,
                        tp.title,
                        CASE
                            WHEN EXISTS (
                                SELECT 1 FROM product_matches pm
                                WHERE pm.user_id = tp.user_id AND pm.tiktok_product_id = tp.id AND pm.status = 'CONFIRMED'
                            ) THEN 'CONFIRMED'
                            WHEN EXISTS (
                                SELECT 1 FROM product_matches pm
                                WHERE pm.user_id = tp.user_id AND pm.tiktok_product_id = tp.id AND pm.status = 'REVIEW'
                            ) THEN 'REVIEW'
                            WHEN tp.auto_match_status = 'REJECTED' THEN 'REJECTED'
                            ELSE 'UNMATCHED'
                        END AS row_status,
                        (
                            SELECT COUNT(DISTINCT tvp.video_id)
                            FROM tiktok_video_products tvp
                            WHERE tvp.user_id = tp.user_id AND tvp.product_id = tp.product_id
                        ) AS video_count
                    FROM tiktok_products tp
                    WHERE tp.user_id = :uid
                      AND (
                          tp.product_id ILIKE :pat ESCAPE '\\'
                          OR unaccent_vi(tp.title) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR unaccent_vi(tp.anchor_keyword) LIKE unaccent_vi(:pat) ESCAPE '\\'
                      )
                    ORDER BY tp.updated_at DESC
                    LIMIT 8
                    """
                ),
                {"uid": current_user.id, "pat": pattern},
            )
        ).mappings().all()

    return CommandSearchResponse(
        query=cleaned,
        accounts=[
            CommandSearchAccount(
                id=r["id"],
                name=str(r["name"]),
                username=str(r["username"] or ""),
                group_name=str(r["group_name"] or ""),
                cookie_status=str(r["cookie_status"] or "UNKNOWN"),
                spc_u=str(r["spc_u"] or ""),
            )
            for r in account_rows
        ],
        channels=[
            CommandSearchChannel(
                id=r["id"],
                handle=str(r["handle"]),
                display_name=str(r["display_name"] or ""),
                video_count=int(r["video_count"]),
            )
            for r in channel_rows
        ],
        videos=[
            CommandSearchVideo(
                video_id=str(r["video_id"]),
                caption=str(r["caption"] or ""),
                handle=str(r["handle"] or ""),
                local_status=str(r["local_status"] or "REMOTE"),
                mix_status=str(r["mix_status"] or "NOT_DOWNLOADED"),
            )
            for r in video_rows
        ],
        publish_jobs=[
            CommandSearchPublishJob(
                id=r["id"],
                video_id=str(r["video_id"] or ""),
                post_id=str(r["post_id"] or ""),
                caption=str(r["caption"] or ""),
                status=str(r["status"] or "QUEUED"),
                account_name=str(r["account_name"] or ""),
                target_date=r["target_date"],
                scheduled_at=r["scheduled_at"],
            )
            for r in job_rows
        ],
        matching_rows=[
            CommandSearchMatchingRow(
                product_id=str(r["product_id"]),
                title=str(r["title"] or ""),
                row_status=str(r["row_status"] or "UNMATCHED"),
                video_count=int(r["video_count"]),
            )
            for r in matching_rows
        ],
    )


@router.get("/events", response_model=EventsListResponse)
async def list_events(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    level: str | None = Query(default=None, max_length=32),
    area: str | None = Query(default=None, max_length=64),
    search: str | None = Query(default=None, max_length=200),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> EventsListResponse:
    """Paginated tenant activity logs with level, area, and Vietnamese unaccent search."""
    conditions = ["user_id = :uid"]
    params: dict[str, Any] = {
        "uid": current_user.id,
        "limit": page_size,
        "offset": (page - 1) * page_size,
    }

    norm_level = (level or "").strip().upper()
    if norm_level and norm_level != "ALL":
        conditions.append("UPPER(level) = :level")
        params["level"] = norm_level

    norm_area = (area or "").strip().lower()
    if norm_area and norm_area != "all":
        conditions.append("LOWER(area) = :area")
        params["area"] = norm_area

    norm_search = (search or "").strip()
    if norm_search:
        params["pat"] = f"%{_escape_like(norm_search)}%"
        conditions.append(
            "(unaccent_vi(message) LIKE unaccent_vi(:pat) ESCAPE '\\' "
            "OR unaccent_vi(account_name) LIKE unaccent_vi(:pat) ESCAPE '\\' "
            "OR unaccent_vi(action_status) LIKE unaccent_vi(:pat) ESCAPE '\\' "
            "OR video_id ILIKE :pat ESCAPE '\\')"
        )

    where_sql = " AND ".join(conditions)

    async with with_tenant_tx(session, current_user.id):
        total = int(
            (await session.execute(text(f"SELECT COUNT(*) FROM activity_events WHERE {where_sql}"), params)).scalar_one()
            or 0
        )
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT id, level, area, action_status, message, account_name,
                           video_id, job_id, response_code, created_at
                    FROM activity_events
                    WHERE {where_sql}
                    ORDER BY created_at DESC, id DESC
                    LIMIT :limit OFFSET :offset
                    """
                ),
                params,
            )
        ).mappings().all()

    return EventsListResponse(
        items=[
            ActivityEventItem(
                id=int(r["id"]),
                level=str(r["level"]),
                area=str(r["area"]),
                action_status=str(r["action_status"]),
                message=str(r["message"]),
                account_name=str(r["account_name"] or ""),
                video_id=str(r["video_id"] or ""),
                job_id=r["job_id"],
                response_code=r["response_code"],
                created_at=r["created_at"],
            )
            for r in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/events/summary", response_model=EventsSummaryResponse)
async def get_events_summary(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> EventsSummaryResponse:
    """Return event counts grouped by area & level plus currently active background tasks."""
    async with with_tenant_tx(session, current_user.id):
        level_rows = (
            await session.execute(
                text(
                    """
                    SELECT UPPER(level) AS lvl, COUNT(*) AS cnt
                    FROM activity_events
                    WHERE user_id = :uid
                    GROUP BY UPPER(level)
                    """
                ),
                {"uid": current_user.id},
            )
        ).mappings().all()

        area_rows = (
            await session.execute(
                text(
                    """
                    SELECT LOWER(COALESCE(NULLIF(area, ''), 'system')) AS ar, COUNT(*) AS cnt
                    FROM activity_events
                    WHERE user_id = :uid
                    GROUP BY LOWER(COALESCE(NULLIF(area, ''), 'system'))
                    """
                ),
                {"uid": current_user.id},
            )
        ).mappings().all()

        downloads_active = int(
            (
                await session.execute(
                    select(func.count(DownloadJob.id)).where(
                        DownloadJob.user_id == current_user.id,
                        DownloadJob.status.in_(("QUEUED", "DOWNLOADING")),
                    )
                )
            ).scalar_one()
            or 0
        )

        mix_active = int(
            (
                await session.execute(
                    select(func.count(RenderJob.id)).where(
                        RenderJob.user_id == current_user.id,
                        RenderJob.status.in_(("QUEUED", "RUNNING")),
                    )
                )
            ).scalar_one()
            or 0
        )

        publish_running = int(
            (
                await session.execute(
                    select(func.count(PublishJob.id)).where(
                        PublishJob.user_id == current_user.id,
                        PublishJob.status == "RUNNING",
                    )
                )
            ).scalar_one()
            or 0
        )

        publish_scheduled = int(
            (
                await session.execute(
                    select(func.count(PublishJob.id)).where(
                        PublishJob.user_id == current_user.id,
                        PublishJob.status.in_(ACTIVE_PUBLISH_STATUSES),
                    )
                )
            ).scalar_one()
            or 0
        )

    level_counts: dict[str, int] = {"ALL": 0, "INFO": 0, "SUCCESS": 0, "WARNING": 0, "ERROR": 0}
    total = 0
    for r in level_rows:
        lvl = str(r["lvl"])
        cnt = int(r["cnt"])
        level_counts[lvl] = cnt
        total += cnt
    level_counts["ALL"] = total

    area_counts: dict[str, int] = {
        "all": total,
        "publish": 0,
        "download": 0,
        "mix": 0,
        "matching": 0,
        "tiktok": 0,
        "account": 0,
        "system": 0,
    }
    for r in area_rows:
        ar = str(r["ar"])
        area_counts[ar] = int(r["cnt"])

    return EventsSummaryResponse(
        total=total,
        area_counts=area_counts,
        level_counts=level_counts,
        active_tasks=ActiveTasksSummary(
            downloads_active=downloads_active,
            mix_active=mix_active,
            publish_running=publish_running,
            publish_scheduled=publish_scheduled,
            total_running=downloads_active + mix_active + publish_running,
        ),
    )


def _coerce_bounded_int(raw: Any, default: int, lo: int, hi: int) -> int:
    if raw is None or isinstance(raw, bool):
        return default
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, val))


async def load_user_concurrency_limits(
    session: AsyncSession,
    user_id: uuid.UUID,
) -> dict[str, int]:
    """Load clamped `(download, mix, upload, sync)` concurrency limits from `user_settings`."""
    async with with_tenant_tx(session, user_id):
        rows = (
            await session.execute(
                select(UserSetting.key, UserSetting.value_json).where(
                    UserSetting.user_id == user_id,
                    UserSetting.key.in_(
                        (
                            "download.max_concurrency",
                            "mix.max_concurrency",
                            "publish.max_concurrency",
                            "sync.max_concurrency",
                        )
                    ),
                )
            )
        ).all()
    kv = {str(k): v for k, v in rows}
    return {
        "download": _coerce_bounded_int(kv.get("download.max_concurrency"), 3, 1, 8),
        "mix": _coerce_bounded_int(kv.get("mix.max_concurrency"), 2, 1, 6),
        "upload": _coerce_bounded_int(kv.get("publish.max_concurrency"), 2, 1, 4),
        "sync": _coerce_bounded_int(kv.get("sync.max_concurrency"), 2, 1, 4),
    }


async def push_concurrency_to_desktops(
    session: AsyncSession,
    user_id: uuid.UUID,
    tunnel_hub: Any,
    *,
    target_machine_id: str | None = None,
) -> int:
    """Best-effort push `set_concurrency` RPC (`download`, `mix`, `upload`) to online Desktop PCs."""
    if tunnel_hub is None:
        return 0
    limits = await load_user_concurrency_limits(session, user_id)
    rpc_payload = {
        "download": limits["download"],
        "mix": limits["mix"],
        "upload": limits["upload"],
    }

    machine_ids: list[str] = []
    if target_machine_id:
        machine_ids = [target_machine_id]
    else:
        for method_name in ("get_online_devices", "online_devices", "list_online_devices"):
            fn = getattr(tunnel_hub, method_name, None)
            if callable(fn):
                res = fn(str(user_id))
                if not res:
                    res = fn(user_id)
                if isinstance(res, list):
                    for dev in res:
                        if isinstance(dev, dict) and dev.get("machine_id"):
                            machine_ids.append(str(dev["machine_id"]))
                    break

    pushed = 0
    for mid in machine_ids:
        try:
            await _dispatch_tunnel_action(
                tunnel_hub,
                user_id=str(user_id),
                action="set_concurrency",
                payload=rpc_payload,
                target_machine_id=mid,
                timeout_sec=10.0,
            )
            pushed += 1
        except Exception:
            continue
    return pushed


@router.get("/settings/schema", response_model=SettingsSchemaResponse)
async def get_settings_schema(
    current_user: User = Depends(get_current_user),
) -> SettingsSchemaResponse:
    """Return the complete 45-setting schema across 7 sections."""
    _ = current_user
    return SettingsSchemaResponse(
        total=len(ACTIVE_SETTINGS_SCHEMA),
        sections=list(SETTINGS_SECTIONS),
        items=list(ACTIVE_SETTINGS_SCHEMA),
    )


async def _load_user_settings(session: AsyncSession, user: User) -> SettingsResponse:
    values = default_settings_values()
    revision = 1
    async with with_tenant_tx(session, user.id):
        rows = (
            await session.execute(
                select(UserSetting.key, UserSetting.value_json, UserSetting.revision).where(
                    UserSetting.user_id == user.id
                )
            )
        ).all()
        for key, val_json, rev in rows:
            values[str(key)] = val_json
            if int(rev) > revision:
                revision = int(rev)
    return SettingsResponse(revision=revision, values=values)


@router.get("/settings", response_model=SettingsResponse)
async def get_user_settings(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> SettingsResponse:
    """Load current tenant settings merged with defaults and optimistic revision number."""
    return await _load_user_settings(session, current_user)


@router.patch("/settings", response_model=SettingsResponse)
async def patch_user_settings(
    request: Request,
    payload: SettingsPatchRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> SettingsResponse:
    """Validate and atomically update tenant settings with optimistic revision locking."""
    patch = payload.changes if payload.changes else payload.values
    if patch:
        await _validate_settings_patch(patch)

    now = datetime.now(UTC)
    async with with_tenant_tx(session, current_user.id):
        existing_rows = (
            await session.execute(
                text(
                    """
                    SELECT key, revision
                    FROM user_settings
                    WHERE user_id = :uid
                    FOR UPDATE
                    """
                ),
                {"uid": current_user.id},
            )
        ).mappings().all()

        cur_rev = max((int(r["revision"]) for r in existing_rows), default=1)
        if payload.base_revision is not None and payload.base_revision != cur_rev:
            raise AppError(
                status_code=409,
                code=ErrorCode.CONFLICT,
                message="Cài đặt vừa được cập nhật ở tab hoặc phiên khác. Vui lòng tải lại.",
                details={
                    "current_revision": cur_rev,
                    "base_revision": payload.base_revision,
                },
            )

        if patch:
            new_rev = cur_rev + 1
            for key, val in patch.items():
                stmt = (
                    pg_insert(UserSetting)
                    .values(
                        user_id=current_user.id,
                        key=key,
                        value_json=val,
                        revision=new_rev,
                        updated_at=now,
                    )
                    .on_conflict_do_update(
                        index_elements=[UserSetting.user_id, UserSetting.key],
                        set_={
                            "value_json": val,
                            "revision": new_rev,
                            "updated_at": now,
                        },
                    )
                )
                await session.execute(stmt)

            session.add(
                ActivityEvent(
                    user_id=current_user.id,
                    level="INFO",
                    area="system",
                    action_status="SETTINGS_SAVED",
                    message=f"Đã lưu {len(patch)} thay đổi trong Cài đặt chung",
                    created_at=now,
                )
            )

    if session.in_transaction():
        await session.commit()

    if patch and any(k in CONCURRENCY_SETTING_KEYS for k in patch):
        tunnel_hub = getattr(request.app.state, "tunnel_hub", None)
        if tunnel_hub is not None:
            with contextlib.suppress(Exception):
                await push_concurrency_to_desktops(session, current_user.id, tunnel_hub)

    return await _load_user_settings(session, current_user)


@router.get("/system/diagnostics", response_model=SystemDiagnosticsResponse)
async def get_system_diagnostics(
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> SystemDiagnosticsResponse:
    """Return infrastructure health (PG, 2 Redis, Signer Pool) & tenant Desktop status without leaking secrets."""
    settings = get_settings()
    pg_ok, rq_ok, rc_ok, signer_ok = await asyncio.gather(
        ping_postgres(),
        ping_redis_queue(),
        ping_redis_cache(),
        _ping_signer_tcp(settings.signer_pool_host, settings.signer_pool_port),
    )

    async with with_tenant_tx(session, current_user.id):
        events_count = int(
            (
                await session.execute(
                    select(func.count(ActivityEvent.id)).where(ActivityEvent.user_id == current_user.id)
                )
            ).scalar_one()
            or 0
        )
        db_online_count = int(
            (
                await session.execute(
                    select(func.count(DesktopDevice.id)).where(
                        DesktopDevice.user_id == current_user.id,
                        DesktopDevice.is_online.is_(True),
                    )
                )
            ).scalar_one()
            or 0
        )

    hub = getattr(request.app.state, "tunnel_hub", None)
    ram_devices = _get_online_desktop_devices(request, str(current_user.id))
    desktop_online_count = len(ram_devices) if hub is not None else db_online_count
    desktop_online = desktop_online_count > 0

    ffmpeg_ok = False
    ffprobe_ok = False
    ffmpeg_path = ""
    media_bytes = 0
    renders_bytes = 0
    total_bytes = 0
    orphan_parts_count = 0

    if hub is not None and desktop_online:
        try:
            rpc_res = await _dispatch_tunnel_action(
                hub,
                user_id=str(current_user.id),
                action="disk_stats",
                payload={},
                timeout_sec=5.0,
            )
            data = rpc_res.get("data", rpc_res) if isinstance(rpc_res, dict) else {}
            if isinstance(data, dict) and rpc_res.get("ok", True):
                ffmpeg_ok = bool(data.get("ffmpeg_ok", False))
                ffprobe_ok = bool(data.get("ffprobe_ok", False))
                ffmpeg_path = str(data.get("ffmpeg_path", "") or "")
                media_bytes = int(data.get("media_bytes", 0) or 0)
                renders_bytes = int(data.get("renders_bytes", 0) or 0)
                total_bytes = int(data.get("total_bytes", 0) or 0)
                orphan_parts_count = int(data.get("orphan_parts_count", 0) or 0)
        except Exception:
            ffmpeg_ok = False

    return SystemDiagnosticsResponse(
        ok=bool(pg_ok and rq_ok and rc_ok),
        version=settings.app_version,
        postgres_ok=bool(pg_ok),
        redis_queue_ok=bool(rq_ok),
        redis_cache_ok=bool(rc_ok),
        signer_ok=bool(signer_ok),
        desktop_online=desktop_online,
        desktop_online_count=desktop_online_count,
        ffmpeg_ok=ffmpeg_ok,
        ffmpeg_path=ffmpeg_path,
        ffprobe_ok=ffprobe_ok,
        storage=StorageDiagnostics(
            media_bytes=media_bytes,
            renders_bytes=renders_bytes,
            total_bytes=total_bytes,
            orphan_parts_count=orphan_parts_count,
            events_count=events_count,
        ),
        checked_at=datetime.now(UTC),
    )


@router.post("/system/cleanup-storage", response_model=CleanupStorageResponse)
async def cleanup_storage(
    request: Request,
    retention_days: int | None = Query(default=None, ge=0, le=365),
    target_machine_id: str | None = Query(default=None, max_length=128),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> CleanupStorageResponse:
    """Dispatch `cleanup_storage` to an online Desktop Companion via `tunnel_hub`, or report offline status."""
    resolved_days = retention_days
    if resolved_days is None or resolved_days <= 0:
        async with with_tenant_tx(session, current_user.id):
            saved_days = (
                await session.execute(
                    select(UserSetting.value_json).where(
                        UserSetting.user_id == current_user.id,
                        UserSetting.key == "storage.retention_days",
                    )
                )
            ).scalar_one_or_none()
        resolved_days = saved_days if isinstance(saved_days, int) and saved_days > 0 else 14

    hub = getattr(request.app.state, "tunnel_hub", None)
    online_devices = _get_online_desktop_devices(request, str(current_user.id))
    if hub is None or not online_devices:
        return CleanupStorageResponse(
            ok=False,
            desktop_online=False,
            status="desktop_offline",
            message="Chưa có máy tính ShopeeVideo.exe nào đang trực tuyến để dọn bộ nhớ.",
            retention_days=resolved_days,
        )

    protected_ids = sorted(await get_protected_asset_ids(session, current_user.id))
    effective_machine_id = (target_machine_id or "").strip()
    if not effective_machine_id:
        ordered_devices = sorted(
            (d for d in online_devices if isinstance(d, dict) and d.get("machine_id")),
            key=lambda d: str(d.get("connected_at") or ""),
        )
        if ordered_devices:
            effective_machine_id = str(ordered_devices[0]["machine_id"]).strip()

    try:
        rpc_res = await _dispatch_tunnel_action(
            hub,
            user_id=str(current_user.id),
            action="cleanup_storage",
            payload={
                "retention_days": resolved_days,
                "clean_parts": True,
                "protected_asset_ids": protected_ids,
            },
            target_machine_id=effective_machine_id or target_machine_id,
            timeout_sec=20.0,
        )
    except Exception as exc:
        async with with_tenant_tx(session, current_user.id):
            session.add(
                ActivityEvent(
                    user_id=current_user.id,
                    level="ERROR",
                    area="system",
                    action_status="CLEANUP_FAILED",
                    message=f"Dọn bộ nhớ trên PC thất bại: {exc}",
                )
            )
        if session.in_transaction():
            await session.commit()
        return CleanupStorageResponse(
            ok=False,
            desktop_online=True,
            status="cleanup_failed",
            message=f"Không thể hoàn tất lệnh dọn bộ nhớ trên PC: {exc}",
            retention_days=resolved_days,
        )

    if rpc_res.get("ok") is False:
        err_msg = str(rpc_res.get("error") or "Dọn bộ nhớ trên PC thất bại.")
        async with with_tenant_tx(session, current_user.id):
            session.add(
                ActivityEvent(
                    user_id=current_user.id,
                    level="ERROR",
                    area="system",
                    action_status="CLEANUP_FAILED",
                    message=err_msg,
                )
            )
        if session.in_transaction():
            await session.commit()
        return CleanupStorageResponse(
            ok=False,
            desktop_online=True,
            status="cleanup_failed",
            message=err_msg,
            retention_days=resolved_days,
        )

    raw_data = rpc_res.get("data")
    data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else rpc_res
    parts_removed = int(data.get("parts_removed", 0) or 0)
    renders_removed = int(data.get("renders_removed", 0) or 0)
    freed_bytes = int(data.get("freed_bytes", 0) or 0)
    raw_removed_ids = data.get("removed_asset_ids")
    removed_asset_ids = [str(aid) for aid in raw_removed_ids] if isinstance(raw_removed_ids, list) else []
    freed_mb = freed_bytes / (1024 * 1024)

    async with with_tenant_tx(session, current_user.id):
        session.add(
            ActivityEvent(
                user_id=current_user.id,
                level="INFO",
                area="system",
                action_status="CLEANED",
                message=f"Đã dọn bộ nhớ tạm trên ShopeeVideo.exe (giải phóng {freed_mb:.1f} MB)",
            )
        )
    if session.in_transaction():
        await session.commit()

    # M5: Auto-sync media_assets + video status + emit WS `library.synced` when renders were removed
    if (renders_removed > 0 or len(removed_asset_ids) > 0) and effective_machine_id:
        await trigger_missing_asset_sync(
            hub,
            user_id=current_user.id,
            machine_id=effective_machine_id,
            realtime_hub=getattr(request.app.state, "realtime_hub", None),
        )

    return CleanupStorageResponse(
        ok=True,
        desktop_online=True,
        status="cleaned",
        message=f"Đã dọn bộ nhớ tạm thành công (giải phóng {freed_mb:.1f} MB).",
        retention_days=resolved_days,
        parts_removed=parts_removed,
        renders_removed=renders_removed,
        freed_bytes=freed_bytes,
    )


@router.post("/system/prune-logs", response_model=PruneLogsResponse)
async def prune_logs(
    days: int = Query(default=30, ge=1, le=365),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> PruneLogsResponse:
    """Delete expired `activity_events` older than `days` strictly for the current tenant under FORCE RLS."""
    cutoff = datetime.now(UTC) - timedelta(days=days)
    async with with_tenant_tx(session, current_user.id):
        deleted_ids = (
            await session.execute(
                delete(ActivityEvent)
                .where(
                    ActivityEvent.user_id == current_user.id,
                    ActivityEvent.created_at < cutoff,
                )
                .returning(ActivityEvent.id)
            )
        ).all()
        deleted_count = len(deleted_ids)

    if session.in_transaction():
        await session.commit()

    return PruneLogsResponse(ok=True, days=days, deleted_count=deleted_count)


@router.post("/system/test-webhook", response_model=TestWebhookResponse)
async def test_webhook(
    payload: TestWebhookRequest | None = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> TestWebhookResponse:
    """Validate webhook URL with strict HTTPS + post-DNS SSRF guard and send a test alert."""
    raw_url = (payload.webhook_url or "").strip() if payload is not None else ""
    if not raw_url:
        async with with_tenant_tx(session, current_user.id):
            saved = (
                await session.execute(
                    select(UserSetting.value_json).where(
                        UserSetting.user_id == current_user.id,
                        UserSetting.key == "alerts.webhook_url",
                    )
                )
            ).scalar_one_or_none()
        if isinstance(saved, str):
            raw_url = saved.strip()

    if not raw_url:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message="Bạn chưa nhập alerts.webhook_url để kiểm tra.",
        )

    try:
        validated_url = await async_validate_public_url(raw_url, require_https=True)
    except SSRFBlockedError as exc:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message=f"Webhook URL bị chặn bởi SSRF Guard: {exc}",
            details={"reason": exc.reason},
        ) from exc

    msg = "[Shopee Video Studio V3] Kiểm tra kết nối Webhook thành công!"
    body_payload: dict[str, Any] = {
        "content": msg,
        "text": msg,
        "title": "Test Webhook",
        "message": msg,
        "level": "INFO",
        "source": "ShopeeVideoStudioV3",
    }

    try:
        resp = await safe_http_request(
            "POST",
            validated_url,
            require_https=True,
            max_redirects=3,
            timeout_sec=10.0,
            json_body=body_payload,
        )
    except SSRFBlockedError as exc:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message=f"Chuyển hướng Webhook bị chặn bởi SSRF Guard: {exc}",
            details={"reason": exc.reason},
        ) from exc
    except Exception as exc:
        raise AppError(
            status_code=502,
            code=ErrorCode.BAD_REQUEST,
            message=f"Không thể kết nối tới Webhook đích: {exc}",
        ) from exc

    if resp.status_code >= 300:
        return TestWebhookResponse(
            ok=False,
            status_code=resp.status_code,
            detail=f"Webhook trả về HTTP {resp.status_code}",
            target_url=validated_url,
        )

    return TestWebhookResponse(
        ok=True,
        status_code=resp.status_code,
        detail=f"HTTP {resp.status_code}",
        target_url=validated_url,
    )
