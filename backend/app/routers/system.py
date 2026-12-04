"""System endpoints (Dashboard, unaccent_vi Command Search, Events, 27 Settings, Diagnostics, Cleanup, Prune, Webhook)."""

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
from app.core.quota import quota_guard, vn_today
from app.core.redis_client import ping_redis_cache, ping_redis_queue
from app.core.ssrf import SSRFBlockedError, async_validate_public_url, safe_http_request
from app.models.auth import User
from app.models.desktop import DesktopDevice
from app.models.matching import ProductMatch
from app.models.publishing import ActivityEvent, PublishCampaign, UserSetting
from app.models.studio import MixPreset
from app.models.tiktok import TiktokChannel, TiktokProduct
from app.routers.auth import get_current_user
from app.schemas.auth import QuotaSnapshot
from app.schemas.system import (
    ActiveTasksSummary,
    ActivityEventItem,
    CleanupStorageResponse,
    ClearFinishedTasksResponse,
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
    HardwareDiagnostics,
    HardwareRecommendationSchema,
    LiveTaskItem,
    PipelineStepSummary,
    PruneLogsResponse,
    SettingSchemaItem,
    SettingsPatchRequest,
    SettingsResponse,
    SettingsSchemaResponse,
    StorageDiagnostics,
    SystemDiagnosticsResponse,
    TaskProgressItem,
    TasksListResponse,
    TestWebhookRequest,
    TestWebhookResponse,
)
from app.services.activity_log import emit_event_logged, log_activity
from app.services.media_gc import get_protected_asset_ids, trigger_missing_asset_sync
from app.services.task_tracker import (
    build_unified_tasks_for_user,
    clear_finished_tasks,
    track_task,
)

router = APIRouter(prefix="/api/v3", tags=["system"])

# 27 canonical settings across 6 clean, balanced sections (100% wired, zero duplicates with Mix Presets)
ACTIVE_SETTINGS_SCHEMA: tuple[SettingSchemaItem, ...] = (
    # 1. Tối ưu FFmpeg (5)
    SettingSchemaItem(
        key="ffmpeg.hw_accel",
        section="Tối ưu FFmpeg",
        label="Ưu tiên VGA khi Mix (FFmpeg)",
        type="enum",
        effect="Tự động ưu tiên card đồ họa (NVIDIA/Intel/AMD) để Mix nhanh gấp 3–5 lần, tự chuyển CPU nếu VGA bận.",
        editable=True,
        default="auto",
        options=["auto", "nvenc", "qsv", "amf", "cpu"],
    ),
    SettingSchemaItem(
        key="ffmpeg.preset",
        section="Tối ưu FFmpeg",
        label="Tốc độ xử lý FFmpeg",
        type="enum",
        effect="Rất nhanh (Khuyên dùng) cân bằng tốt nhất giữa tốc độ Mix và dung lượng video.",
        editable=True,
        default="veryfast",
        options=["superfast", "veryfast", "fast", "medium"],
    ),
    SettingSchemaItem(
        key="ffmpeg.threads",
        section="Tối ưu FFmpeg",
        label="Số luồng CPU / 1 video Mix",
        type="integer",
        step=1,
        effect="0 = Tự động. Giới hạn số luồng CPU mỗi video Mix để máy tính không bị giật lag.",
        editable=True,
        default=0,
        bounds=(0, 16),
    ),
    SettingSchemaItem(
        key="studio.timeline_fps",
        section="Tối ưu FFmpeg",
        label="Khung hình (FPS)",
        type="integer",
        step=1,
        effect="Chuẩn mượt cho Shopee Video là 30 FPS.",
        editable=True,
        default=30,
        bounds=(12, 60),
    ),
    SettingSchemaItem(
        key="ffmpeg.crf",
        section="Tối ưu FFmpeg",
        label="Mức nén chất lượng (CRF)",
        type="integer",
        step=1,
        effect="Số càng nhỏ video càng nét nhưng file nặng hơn (khuyên dùng 22–24).",
        editable=True,
        default=23,
        bounds=(16, 35),
    ),
    # 2. Luồng chạy & Tự động (8)
    SettingSchemaItem(
        key="download.max_concurrency",
        section="Luồng chạy & Tự động",
        label="Số video tải cùng lúc",
        type="integer",
        step=1,
        effect="Từ 1–8 video. Máy yếu hoặc mạng chậm nên để 2–3 để tránh nghẽn mạng.",
        editable=True,
        default=3,
        bounds=(1, 8),
    ),
    SettingSchemaItem(
        key="mix.max_concurrency",
        section="Luồng chạy & Tự động",
        label="Số video Mix cùng lúc",
        type="integer",
        step=1,
        effect="Từ 1–6 video. Tăng cao cần nhiều CPU hoặc có VGA hỗ trợ.",
        editable=True,
        default=2,
        bounds=(1, 6),
    ),
    SettingSchemaItem(
        key="matching.max_concurrency",
        section="Luồng chạy & Tự động",
        label="Số luồng tìm ghép sản phẩm",
        type="integer",
        step=1,
        effect="Từ 1–4 sản phẩm tìm song song khi chạy Tìm ghép tự động.",
        editable=True,
        default=2,
        bounds=(1, 4),
    ),
    SettingSchemaItem(
        key="publish.max_concurrency",
        section="Luồng chạy & Tự động",
        label="Số tài khoản đăng cùng lúc",
        type="integer",
        step=1,
        effect="Từ 1–4 tài khoản. Mỗi tài khoản luôn đăng lần lượt từng bài.",
        editable=True,
        default=2,
        bounds=(1, 4),
    ),
    SettingSchemaItem(
        key="tiktok.sync_max_concurrency",
        section="Luồng chạy & Tự động",
        label="Số luồng quét kênh TikTok",
        type="integer",
        step=1,
        effect="Từ 1–4 kênh TikTok quét song song cùng lúc.",
        editable=True,
        default=2,
        bounds=(1, 4),
    ),
    SettingSchemaItem(
        key="shopee.sync_max_concurrency",
        section="Luồng chạy & Tự động",
        label="Số luồng đồng bộ tài khoản Shopee",
        type="integer",
        step=1,
        effect="Từ 1–4 tài khoản Shopee kiểm tra và đồng bộ song song.",
        editable=True,
        default=2,
        bounds=(1, 4),
    ),
    SettingSchemaItem(
        key="pipeline.auto_prepare_on_match",
        section="Luồng chạy & Tự động",
        label="Tự tải & Mix sau khi ghép SP",
        type="boolean",
        effect="Khi ghép xong sản phẩm Shopee, tự tải MP4 và Mix sẵn trên máy tính.",
        editable=True,
        default=True,
    ),
    SettingSchemaItem(
        key="pipeline.auto_prepare_no_cart_videos",
        section="Luồng chạy & Tự động",
        label="Tự tải & Mix cả video không giỏ",
        type="boolean",
        effect="Áp dụng tự tải & Mix cho cả video không có giỏ hàng.",
        editable=True,
        default=False,
    ),
    # 2. Quét kênh TikTok (3)
    SettingSchemaItem(
        key="tiktok.default_video_count",
        section="Quét kênh TikTok",
        label="Số video mặc định / lần quét",
        type="integer",
        step=15,
        effect="Mỗi trang API TikTok trả về 15 video (30 = 2 trang, 45 = 3 trang).",
        editable=True,
        default=30,
        bounds=(15, 450),
    ),
    SettingSchemaItem(
        key="tiktok.only_with_products",
        section="Quét kênh TikTok",
        label="Chỉ quét video có giỏ hàng",
        type="boolean",
        effect="Bỏ qua video không gắn sản phẩm TikTok Shop.",
        editable=True,
        default=True,
    ),
    SettingSchemaItem(
        key="tiktok.min_views",
        section="Quét kênh TikTok",
        label="Lượt xem tối thiểu",
        type="integer",
        step=100,
        effect="Chỉ lấy video từ mức lượt xem này trở lên (0 = lấy hết).",
        editable=True,
        default=0,
        bounds=(0, 2000000000),
    ),
    # 3. Ghép sản phẩm (2)
    SettingSchemaItem(
        key="matching.default_mode",
        section="Ghép sản phẩm",
        label="Cách tìm sản phẩm mặc định",
        type="enum",
        effect="Kết hợp ảnh + từ khóa cho độ chính xác cao nhất. Hệ thống luôn tự ghi nhớ sản phẩm đã duyệt cho mọi kênh.",
        editable=True,
        default="HYBRID",
        options=["HYBRID", "IMAGE", "TEXT"],
    ),
    SettingSchemaItem(
        key="shopee.search_result_limit",
        section="Ghép sản phẩm",
        label="Số sản phẩm tìm tối đa",
        type="integer",
        step=5,
        effect="Số sản phẩm Shopee hiển thị mỗi lần tìm (10–50, tối đa 50 SP/trang).",
        editable=True,
        default=30,
        bounds=(10, 50),
    ),
    # 4. Lịch đăng & Tài khoản (7)
    SettingSchemaItem(
        key="publish.default_daily_quota",
        section="Lịch đăng & Tài khoản",
        label="Số bài đăng / ngày mặc định",
        type="integer",
        step=1,
        effect="Áp dụng mặc định cho tài khoản mới và khi tạo Lịch tự động.",
        editable=True,
        default=50,
        bounds=(1, 200),
    ),
    SettingSchemaItem(
        key="publish.default_window_start",
        section="Lịch đăng & Tài khoản",
        label="Giờ bắt đầu đăng",
        type="string",
        effect="Giờ mở khung đăng mặc định mỗi ngày (HH:MM).",
        editable=True,
        default="08:00",
    ),
    SettingSchemaItem(
        key="publish.default_window_end",
        section="Lịch đăng & Tài khoản",
        label="Giờ kết thúc đăng",
        type="string",
        effect="Giờ dừng đăng mặc định mỗi ngày (HH:MM). Giãn cách và độ lệch được tự co giãn theo số video.",
        editable=True,
        default="22:00",
    ),
    SettingSchemaItem(
        key="publish.no_cart_policy",
        section="Lịch đăng & Tài khoản",
        label="Khi không có giỏ",
        type="enum",
        effect="Áp dụng khi tài khoản chưa có quyền giỏ hàng hoặc bài không gắn sản phẩm.",
        editable=True,
        default="post_without_cart",
        options=["post_without_cart", "block"],
    ),
    SettingSchemaItem(
        key="publish.caption_template",
        section="Lịch đăng & Tài khoản",
        label="Mẫu mô tả mặc định",
        type="string",
        effect="Dùng biến {product_name}, {video_desc}, {hashtags}. Tự lọc ký tự rác, tên shop/kênh và rút gọn tối đa 150 ký tự.",
        editable=True,
        default="{product_name} — xem ngay giỏ hàng góc trái {hashtags}",
    ),
    SettingSchemaItem(
        key="publish.default_hashtags",
        section="Lịch đăng & Tài khoản",
        label="Hashtag mặc định",
        type="string",
        effect="Tự chèn vào vị trí {hashtags} hoặc cuối mô tả (giữ nguyên vẹn từng hashtag).",
        editable=True,
        default="#shopeevideo #review #sanphamhay",
    ),
    SettingSchemaItem(
        key="accounts.default_perf_range",
        section="Lịch đăng & Tài khoản",
        label="Khung thống kê hiệu suất",
        type="enum",
        effect="Mặc định khi xem đơn hàng và hoa hồng (chọn 2 ngày gần nhất để tránh trễ dữ liệu chuyển đổi).",
        editable=True,
        default="7d",
        options=["2d", "7d", "30d"],
    ),
    # 5. Hệ thống & Bộ nhớ (2)
    SettingSchemaItem(
        key="storage.retention_days",
        section="Hệ thống & Bộ nhớ",
        label="Xóa bản Mix cũ sau (ngày)",
        type="integer",
        step=1,
        effect="0 = chỉ dọn file tải dở (.part), giữ nguyên bản Mix; > 0 = xóa bản Mix cũ quá số ngày này khi bấm Dọn bộ nhớ.",
        editable=True,
        default=14,
        bounds=(0, 365),
    ),
    SettingSchemaItem(
        key="alerts.webhook_url",
        section="Hệ thống & Bộ nhớ",
        label="Link Webhook báo lỗi",
        type="string",
        effect="Nhận thông báo qua Discord / Telegram khi đăng bài lỗi hoặc hết Cookie.",
        editable=True,
        default="",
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
        effect="Trạng thái thu gọn thanh bên trên trình duyệt",
        editable=True,
        default=False,
    ),
    "mix.default_preset_name": SettingSchemaItem(
        key="mix.default_preset_name",
        section="Mix video",
        label="Mẫu Mix mặc định",
        type="string",
        effect="Tên Mẫu Mix mặc định",
        editable=True,
        default="Mix chuẩn (Khuyên dùng)",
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

        label = definition.label or key
        if definition.type == "boolean":
            if not isinstance(val, bool):
                raise AppError(
                    status_code=422,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Mục '{label}' phải là giá trị bật/tắt.",
                    details={"key": key},
                )
        elif definition.type == "integer":
            if isinstance(val, bool) or not isinstance(val, int):
                raise AppError(
                    status_code=422,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Mục '{label}' phải là số nguyên hợp lệ.",
                    details={"key": key},
                )
            if definition.bounds is not None and not (definition.bounds[0] <= val <= definition.bounds[1]):
                raise AppError(
                    status_code=422,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Mục '{label}' phải nằm trong khoảng [{int(definition.bounds[0])}, {int(definition.bounds[1])}].",
                    details={"key": key, "bounds": list(definition.bounds)},
                )
        elif definition.type == "number":
            if isinstance(val, bool) or not isinstance(val, (int, float)) or math.isnan(val) or math.isinf(val):
                raise AppError(
                    status_code=422,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Mục '{label}' phải là số hợp lệ.",
                    details={"key": key},
                )
            if definition.bounds is not None and not (definition.bounds[0] <= float(val) <= definition.bounds[1]):
                raise AppError(
                    status_code=422,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Mục '{label}' phải nằm trong khoảng [{definition.bounds[0]:g}, {definition.bounds[1]:g}].",
                    details={"key": key, "bounds": list(definition.bounds)},
                )
        elif definition.type == "enum":
            if not isinstance(val, str) or (definition.options is not None and val not in definition.options):
                raise AppError(
                    status_code=422,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Mục '{label}' không nằm trong danh sách lựa chọn hợp lệ.",
                    details={"key": key, "options": definition.options or []},
                )
        elif definition.type == "string":
            if not isinstance(val, str):
                raise AppError(
                    status_code=422,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Mục '{label}' phải là văn bản.",
                    details={"key": key},
                )
            if len(val) > 2048:
                raise AppError(
                    status_code=422,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Mục '{label}' vượt quá 2048 ký tự.",
                    details={"key": key},
                )
            if key in {"publish.default_window_start", "publish.default_window_end"} and not _is_valid_hhmm(val):
                raise AppError(
                    status_code=422,
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"Mục '{label}' phải đúng định dạng HH:MM (00:00 - 23:59).",
                    details={"key": key},
                )
            if key == "alerts.webhook_url" and val.strip():
                try:
                    await async_validate_public_url(val.strip(), require_https=True)
                except SSRFBlockedError as exc:
                    raise AppError(
                        status_code=422,
                        code=ErrorCode.VALIDATION_ERROR,
                        message="Link Webhook báo lỗi không hợp lệ (chỉ chấp nhận đường dẫn HTTPS công khai).",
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
        default_dq = int(setting_dq) if isinstance(setting_dq, int) and setting_dq > 0 else 50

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
                    SELECT id, name, username, cookie_status, spc_u
                    FROM shopee_accounts
                    WHERE user_id = :uid
                      AND archived_at IS NULL
                      AND (
                          unaccent_vi(name) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR unaccent_vi(username) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR unaccent_vi(nickname) LIKE unaccent_vi(:pat) ESCAPE '\\'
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
    days: int | None = Query(default=None, ge=1, le=365),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> EventsListResponse:
    """Paginated tenant activity logs with level, area, time-range, and Vietnamese unaccent search."""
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
        conditions.append("LOWER(COALESCE(NULLIF(area, ''), 'system')) = :area")
        params["area"] = norm_area

    if days is not None:
        cutoff = datetime.now(UTC) - timedelta(days=days)
        conditions.append("created_at >= :cutoff")
        params["cutoff"] = cutoff

    norm_search = (search or "").strip()
    if norm_search:
        params["pat"] = f"%{_escape_like(norm_search)}%"
        conditions.append(
            "(unaccent_vi(message) LIKE unaccent_vi(:pat) ESCAPE '\\' "
            "OR unaccent_vi(account_name) LIKE unaccent_vi(:pat) ESCAPE '\\' "
            "OR unaccent_vi(action_status) LIKE unaccent_vi(:pat) ESCAPE '\\' "
            "OR video_id ILIKE :pat ESCAPE '\\' "
            "OR CAST(job_id AS TEXT) ILIKE :pat ESCAPE '\\' "
            "OR CAST(response_code AS TEXT) ILIKE :pat ESCAPE '\\')"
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
                area=str(r["area"] or "system"),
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
    request: Request,
    days: int | None = Query(default=None, ge=1, le=365),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> EventsSummaryResponse:
    """Return event counts grouped by area & level (optionally filtered by `days`) plus active tasks."""
    now = datetime.now(UTC)
    ev_params: dict[str, Any] = {"uid": current_user.id}
    date_clause = ""
    if days is not None:
        ev_params["cutoff"] = now - timedelta(days=days)
        date_clause = " AND created_at >= :cutoff"

    async with with_tenant_tx(session, current_user.id):
        level_rows = (
            await session.execute(
                text(
                    f"""
                    SELECT UPPER(level) AS lvl, COUNT(*) AS cnt
                    FROM activity_events
                    WHERE user_id = :uid{date_clause}
                    GROUP BY UPPER(level)
                    """
                ),
                ev_params,
            )
        ).mappings().all()

        area_rows = (
            await session.execute(
                text(
                    f"""
                    SELECT LOWER(COALESCE(NULLIF(area, ''), 'system')) AS ar, COUNT(*) AS cnt
                    FROM activity_events
                    WHERE user_id = :uid{date_clause}
                    GROUP BY LOWER(COALESCE(NULLIF(area, ''), 'system'))
                    """
                ),
                ev_params,
            )
        ).mappings().all()

    all_tasks, counts = await build_unified_tasks_for_user(
        session,
        current_user.id,
        auto_prepare_mgr=getattr(request.app.state, "auto_prepare_manager", None),
        recover_stale_downloads=False,
    )

    live_tasks: list[LiveTaskItem] = []
    for t in all_tasks:
        st_val = str(t["status"])
        if st_val not in ("queued", "running"):
            continue
        try:
            upd_dt = datetime.fromisoformat(str(t["updated_at"]))
        except ValueError:
            upd_dt = now
        live_tasks.append(
            LiveTaskItem(
                id=str(t["id"]),
                kind=t["kind"],
                label=str(t["label"]),
                detail=str(t["detail"]),
                status="queued" if st_val == "queued" else "running",
                progress=int(t["progress"]),
                updated_at=upd_dt,
            )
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
        "auth": 0,
        "system": 0,
    }
    for r in area_rows:
        ar = str(r["ar"])
        area_counts[ar] = int(r["cnt"])

    extra_ap_running = sum(1 for t in live_tasks if t.kind == "pipeline" and t.status == "running")

    return EventsSummaryResponse(
        total=total,
        area_counts=area_counts,
        level_counts=level_counts,
        active_tasks=ActiveTasksSummary(
            downloads_active=counts["downloads_active"],
            downloads_queued=counts["downloads_queued"],
            downloads_running=counts["downloads_running"],
            mix_active=counts["mix_active"],
            mix_queued=counts["mix_queued"],
            mix_running=counts["mix_running"],
            publish_running=counts["publish_running"],
            publish_queued=counts["publish_queued"],
            publish_scheduled=counts["publish_scheduled"],
            total_running=counts["total_running"] + extra_ap_running,
            total_queued=counts["total_queued"],
            live_tasks=live_tasks[:40],
        ),
    )


@router.get("/tasks", response_model=TasksListResponse)
async def list_tasks_endpoint(
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> TasksListResponse:
    """Unified Single-Source-of-Truth endpoint for the 3-tab Progress Dialog (queued / running / done / error)."""
    now = datetime.now(UTC)
    all_tasks, _counts = await build_unified_tasks_for_user(
        session,
        current_user.id,
        auto_prepare_mgr=getattr(request.app.state, "auto_prepare_manager", None),
        recover_stale_downloads=True,
    )
    items: list[TaskProgressItem] = []
    for t in all_tasks:
        try:
            upd_dt = datetime.fromisoformat(str(t["updated_at"]))
        except ValueError:
            upd_dt = now
        items.append(
            TaskProgressItem(
                id=str(t["id"]),
                kind=t["kind"],
                label=str(t["label"]),
                detail=str(t["detail"]),
                status=t["status"],
                progress=int(t["progress"]),
                updated_at=upd_dt,
                updated_ms=int(t["updated_ms"]),
            )
        )
    queued_cnt = sum(1 for i in items if i.status == "queued")
    running_cnt = sum(1 for i in items if i.status == "running")
    finished_cnt = sum(1 for i in items if i.status in ("done", "error"))
    error_cnt = sum(1 for i in items if i.status == "error")
    return TasksListResponse(
        items=items,
        queued_count=queued_cnt,
        running_count=running_cnt,
        finished_count=finished_cnt,
        error_count=error_cnt,
    )


@router.delete("/tasks/finished", response_model=ClearFinishedTasksResponse)
async def clear_finished_tasks_endpoint(
    request: Request,
    current_user: User = Depends(get_current_user),
) -> ClearFinishedTasksResponse:
    """Atomically clear ONLY `done` & `error` tasks in Redis for the current user and sync across tabs."""
    cleared = await clear_finished_tasks(
        current_user.id,
        realtime=getattr(request.app.state, "realtime_hub", None),
    )
    return ClearFinishedTasksResponse(ok=True, cleared_count=cleared)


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
    """Load clamped per-module concurrency limits from `user_settings`."""
    async with with_tenant_tx(session, user_id):
        rows = (
            await session.execute(
                select(UserSetting.key, UserSetting.value_json).where(
                    UserSetting.user_id == user_id,
                    UserSetting.key.in_(
                        (
                            "download.max_concurrency",
                            "mix.max_concurrency",
                            "matching.max_concurrency",
                            "publish.max_concurrency",
                            "tiktok.sync_max_concurrency",
                            "shopee.sync_max_concurrency",
                            "sync.max_concurrency",
                        )
                    ),
                )
            )
        ).all()
    kv = {str(k): v for k, v in rows}
    legacy_sync = _coerce_bounded_int(kv.get("sync.max_concurrency"), 2, 1, 4)
    tiktok_sync = _coerce_bounded_int(kv.get("tiktok.sync_max_concurrency"), legacy_sync, 1, 4)
    shopee_sync = _coerce_bounded_int(kv.get("shopee.sync_max_concurrency"), legacy_sync, 1, 4)
    return {
        "download": _coerce_bounded_int(kv.get("download.max_concurrency"), 3, 1, 8),
        "mix": _coerce_bounded_int(kv.get("mix.max_concurrency"), 2, 1, 6),
        "matching": _coerce_bounded_int(kv.get("matching.max_concurrency"), 2, 1, 4),
        "upload": _coerce_bounded_int(kv.get("publish.max_concurrency"), 2, 1, 4),
        "tiktok_sync": tiktok_sync,
        "shopee_sync": shopee_sync,
        "sync": shopee_sync,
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
    """Return the complete 27-setting schema across 5 unified sections."""
    _ = current_user
    return SettingsSchemaResponse(
        total=len(ACTIVE_SETTINGS_SCHEMA),
        sections=list(SETTINGS_SECTIONS),
        items=list(ACTIVE_SETTINGS_SCHEMA),
    )


_INTERNAL_HIDDEN_SETTING_KEYS: frozenset[str] = frozenset({"tiktok.fallback_cookie_enc"})


async def _load_user_settings(session: AsyncSession, user: User) -> SettingsResponse:
    values = default_settings_values()
    revision = 1
    db_keys: set[str] = set()
    async with with_tenant_tx(session, user.id):
        rows = (
            await session.execute(
                select(UserSetting.key, UserSetting.value_json, UserSetting.revision).where(
                    UserSetting.user_id == user.id,
                    UserSetting.key.notin_(_INTERNAL_HIDDEN_SETTING_KEYS),
                )
            )
        ).all()
        for key, val_json, rev in rows:
            k_str = str(key)
            db_keys.add(k_str)
            values[k_str] = val_json
            if int(rev) > revision:
                revision = int(rev)
    # Graceful migration for legacy DB values
    if values.get("accounts.default_perf_range") == "yesterday":
        values["accounts.default_perf_range"] = "2d"
    if values.get("ffmpeg.preset") == "faster":
        values["ffmpeg.preset"] = "fast"
    legacy_sync = values.get("sync.max_concurrency")
    if isinstance(legacy_sync, int) and not isinstance(legacy_sync, bool) and 1 <= legacy_sync <= 4:
        if "tiktok.sync_max_concurrency" not in db_keys:
            values["tiktok.sync_max_concurrency"] = legacy_sync
        if "shopee.sync_max_concurrency" not in db_keys:
            values["shopee.sync_max_concurrency"] = legacy_sync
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
                      AND NOT (key = ANY(:hidden_keys))
                    FOR UPDATE
                    """
                ),
                {"uid": current_user.id, "hidden_keys": list(_INTERNAL_HIDDEN_SETTING_KEYS)},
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

            changed_labels = [
                SETTINGS_SCHEMA_INDEX[k].label if k in SETTINGS_SCHEMA_INDEX else k
                for k in list(patch.keys())[:4]
            ]
            suffix = f" (+{len(patch) - 4} mục khác)" if len(patch) > 4 else ""
            session.add(
                ActivityEvent(
                    user_id=current_user.id,
                    level="INFO",
                    area="system",
                    action_status="SETTINGS_SAVED",
                    message=f"Đã lưu {len(patch)} mục cài đặt: {', '.join(changed_labels)}{suffix}",
                    created_at=now,
                )
            )

    if session.in_transaction():
        await session.commit()

    if patch:
        await emit_event_logged(
            current_user.id,
            area="system",
            level="INFO",
            action_status="SETTINGS_SAVED",
            realtime=getattr(request.app.state, "realtime_hub", None),
        )

    if patch and any(k in CONCURRENCY_SETTING_KEYS for k in patch):
        tunnel_hub = getattr(request.app.state, "tunnel_hub", None)
        if tunnel_hub is not None:
            with contextlib.suppress(Exception):
                await push_concurrency_to_desktops(session, current_user.id, tunnel_hub)

    return await _load_user_settings(session, current_user)


@router.get("/system/diagnostics", response_model=SystemDiagnosticsResponse)
async def get_system_diagnostics(
    request: Request,
    refresh: bool = Query(default=False),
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
    data_dir = ""
    hardware_diag: HardwareDiagnostics | None = None

    if hub is not None and desktop_online:
        gather_results: tuple[Any, Any] = await asyncio.gather(
            _dispatch_tunnel_action(
                hub,
                user_id=str(current_user.id),
                action="disk_stats",
                payload={},
                timeout_sec=5.0,
            ),
            _dispatch_tunnel_action(
                hub,
                user_id=str(current_user.id),
                action="hardware_profile",
                payload={"refresh": bool(refresh)},
                timeout_sec=8.0,
            ),
            return_exceptions=True,
        )
        disk_res, hw_res = gather_results
        if isinstance(disk_res, dict):
            data = disk_res.get("data", disk_res)
            if isinstance(data, dict) and disk_res.get("ok", True):
                ffmpeg_ok = bool(data.get("ffmpeg_ok", False))
                ffprobe_ok = bool(data.get("ffprobe_ok", False))
                ffmpeg_path = str(data.get("ffmpeg_path", "") or "")
                media_bytes = int(data.get("media_bytes", 0) or 0)
                renders_bytes = int(data.get("renders_bytes", 0) or 0)
                total_bytes = int(data.get("total_bytes", 0) or 0)
                orphan_parts_count = int(data.get("orphan_parts_count", 0) or 0)
                raw_data_dir = str(data.get("data_dir", "") or "").strip()
                if not raw_data_dir:
                    raw_bin = str(data.get("ffmpeg_bin_dir", "") or "").strip().rstrip("/\\")
                    if raw_bin:
                        sep = "\\" if "\\" in raw_bin else "/"
                        if sep in raw_bin:
                            raw_data_dir = raw_bin.rsplit(sep, 1)[0]
                data_dir = raw_data_dir
        if isinstance(hw_res, dict):
            hw_data = hw_res.get("data", hw_res)
            if isinstance(hw_data, dict) and hw_res.get("ok", True) and hw_data.get("cpu_cores"):
                rec_candidate = hw_data.get("recommended")
                rec_raw: dict[str, Any] = rec_candidate if isinstance(rec_candidate, dict) else {}
                hardware_diag = HardwareDiagnostics(
                    os=str(hw_data.get("os") or ""),
                    arch=str(hw_data.get("arch") or ""),
                    cpu_model=str(hw_data.get("cpu_model") or ""),
                    cpu_cores=int(hw_data.get("cpu_cores") or 0),
                    ram_gb=float(hw_data.get("ram_gb") or 0.0),
                    gpu_name=str(hw_data.get("gpu_name") or ""),
                    gpu_vendor=str(hw_data.get("gpu_vendor") or "unknown"),
                    gpus=[str(g) for g in (hw_data.get("gpus") or []) if str(g).strip()],
                    ffmpeg_ok=bool(hw_data.get("ffmpeg_ok", ffmpeg_ok)),
                    available_encoders=[str(e) for e in (hw_data.get("available_encoders") or []) if str(e).strip()],
                    recommended=HardwareRecommendationSchema(
                        hw_accel=str(rec_raw.get("hw_accel") or "cpu"),
                        preset=str(rec_raw.get("preset") or "veryfast"),
                        threads=int(rec_raw.get("threads") or 0),
                        mix_concurrency=int(rec_raw.get("mix_concurrency") or 2),
                        download_concurrency=int(rec_raw.get("download_concurrency") or 3),
                        reason=str(rec_raw.get("reason") or ""),
                    ),
                )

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
            data_dir=data_dir,
            media_bytes=media_bytes,
            renders_bytes=renders_bytes,
            total_bytes=total_bytes,
            orphan_parts_count=orphan_parts_count,
            events_count=events_count,
        ),
        hardware=hardware_diag,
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
    if resolved_days is None:
        async with with_tenant_tx(session, current_user.id):
            saved_days = (
                await session.execute(
                    select(UserSetting.value_json).where(
                        UserSetting.user_id == current_user.id,
                        UserSetting.key == "storage.retention_days",
                    )
                )
            ).scalar_one_or_none()
        if isinstance(saved_days, int) and not isinstance(saved_days, bool) and 0 <= saved_days <= 365:
            resolved_days = saved_days
        else:
            resolved_days = 14

    rt_hub = getattr(request.app.state, "realtime_hub", None)
    hub = getattr(request.app.state, "tunnel_hub", None)
    online_devices = _get_online_desktop_devices(request, str(current_user.id))
    if hub is None or not online_devices:
        await log_activity(
            current_user.id,
            area="system",
            level="WARNING",
            action_status="CLEANUP_FAILED",
            message="Không thể dọn bộ nhớ tạm vì App máy tính ShopeeVideo.exe đang tắt.",
            realtime=rt_hub,
        )
        return CleanupStorageResponse(
            ok=False,
            desktop_online=False,
            status="desktop_offline",
            message="App máy tính chưa kết nối. Hãy mở ShopeeVideo.exe để dọn bộ nhớ.",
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

    cleanup_task_id = f"cleanup_{effective_machine_id or 'pc'}"
    async with track_task(
        current_user.id,
        task_id=cleanup_task_id,
        kind="system",
        label="Dọn bộ nhớ trên máy tính",
        detail=f"Đang xóa file tạm và bản Mix cũ hơn {resolved_days} ngày...",
        initial_progress=35,
        timeout_sec=120,
        realtime=rt_hub,
    ) as task_handle:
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
            err_detail = f"Dọn bộ nhớ trên PC thất bại: {exc}"
            await task_handle.fail(err_detail)
            await log_activity(
                current_user.id,
                area="system",
                level="ERROR",
                action_status="CLEANUP_FAILED",
                message=err_detail,
                realtime=rt_hub,
            )
            return CleanupStorageResponse(
                ok=False,
                desktop_online=True,
                status="cleanup_failed",
                message=f"Không thể hoàn tất lệnh dọn bộ nhớ trên PC: {exc}",
                retention_days=resolved_days,
            )

        if rpc_res.get("ok") is False:
            err_msg = str(rpc_res.get("error") or "Dọn bộ nhớ trên PC thất bại.")
            await task_handle.fail(err_msg)
            await log_activity(
                current_user.id,
                area="system",
                level="ERROR",
                action_status="CLEANUP_FAILED",
                message=err_msg,
                realtime=rt_hub,
            )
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

        summary_msg = (
            f"Đã dọn {parts_removed} file tạm và {renders_removed} bản Mix cũ "
            f"trên ShopeeVideo.exe (giải phóng {freed_mb:.1f} MB)."
        )
        await task_handle.complete(summary_msg)
        await log_activity(
            current_user.id,
            area="system",
            level="SUCCESS",
            action_status="CLEANED",
            message=summary_msg,
            realtime=rt_hub,
        )

    # M5: Auto-sync media_assets + video status + emit WS `library.synced` when renders were removed
    if (renders_removed > 0 or len(removed_asset_ids) > 0) and effective_machine_id:
        await trigger_missing_asset_sync(
            hub,
            user_id=current_user.id,
            machine_id=effective_machine_id,
            realtime_hub=rt_hub,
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
    request: Request,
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

    if deleted_count > 0:
        await log_activity(
            current_user.id,
            area="system",
            level="INFO",
            action_status="PRUNED",
            message=f"Đã xóa {deleted_count} dòng nhật ký cũ hơn {days} ngày.",
            realtime=getattr(request.app.state, "realtime_hub", None),
        )

    return PruneLogsResponse(ok=True, days=days, deleted_count=deleted_count)


@router.post("/system/test-webhook", response_model=TestWebhookResponse)
async def test_webhook(
    request: Request,
    payload: TestWebhookRequest | None = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> TestWebhookResponse:
    """Validate webhook URL with strict HTTPS + post-DNS SSRF guard and send a test alert."""
    rt_hub = getattr(request.app.state, "realtime_hub", None)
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
            message="Bạn chưa nhập Link Webhook báo lỗi để kiểm tra.",
        )

    try:
        validated_url = await async_validate_public_url(raw_url, require_https=True)
    except SSRFBlockedError as exc:
        await log_activity(
            current_user.id,
            area="system",
            level="WARNING",
            action_status="WEBHOOK_FAILED",
            message="Kiểm tra Webhook bị chặn: chỉ chấp nhận đường dẫn HTTPS công khai.",
            response_code=422,
            realtime=rt_hub,
        )
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message="Link Webhook báo lỗi không hợp lệ (chỉ chấp nhận đường dẫn HTTPS công khai).",
            details={"reason": exc.reason},
        ) from exc

    msg = "[Shopee Video Studio] Kiểm tra kết nối Webhook thành công!"
    body_payload: dict[str, Any] = {
        "content": msg,
        "text": msg,
        "title": "Kiểm tra Webhook",
        "message": msg,
        "level": "INFO",
        "source": "ShopeeVideoStudio",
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
        await log_activity(
            current_user.id,
            area="system",
            level="WARNING",
            action_status="WEBHOOK_FAILED",
            message="Kiểm tra Webhook bị chặn ở bước chuyển hướng không hợp lệ.",
            response_code=422,
            realtime=rt_hub,
        )
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message="Link chuyển hướng Webhook không hợp lệ (chỉ chấp nhận đường dẫn công khai).",
            details={"reason": exc.reason},
        ) from exc
    except Exception as exc:
        await log_activity(
            current_user.id,
            area="system",
            level="ERROR",
            action_status="WEBHOOK_FAILED",
            message=f"Không thể kết nối tới Link Webhook: {exc}",
            response_code=502,
            realtime=rt_hub,
        )
        raise AppError(
            status_code=502,
            code=ErrorCode.BAD_REQUEST,
            message=f"Không thể kết nối tới Link Webhook: {exc}",
        ) from exc

    if resp.status_code >= 300:
        await log_activity(
            current_user.id,
            area="system",
            level="ERROR",
            action_status="WEBHOOK_FAILED",
            message=f"Gửi thử Webhook thất bại (HTTP {resp.status_code}).",
            response_code=resp.status_code,
            realtime=rt_hub,
        )
        return TestWebhookResponse(
            ok=False,
            status_code=resp.status_code,
            detail=f"Webhook phản hồi lỗi (HTTP {resp.status_code})",
            target_url=validated_url,
        )

    await log_activity(
        current_user.id,
        area="system",
        level="SUCCESS",
        action_status="WEBHOOK_OK",
        message=f"Kiểm tra kết nối Webhook thành công (HTTP {resp.status_code}).",
        response_code=resp.status_code,
        realtime=rt_hub,
    )
    return TestWebhookResponse(
        ok=True,
        status_code=resp.status_code,
        detail=f"HTTP {resp.status_code}",
        target_url=validated_url,
    )
