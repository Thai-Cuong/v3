"""Canonical 27-setting schema, defaults, and patch validation SSOT."""

from __future__ import annotations

import math
from typing import Any

from app.core.errors import AppError, ErrorCode
from app.core.ssrf import SSRFBlockedError, async_validate_public_url
from app.schemas.system import SettingSchemaItem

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
    # 3. Quét kênh TikTok (3)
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
    # 4. Ghép sản phẩm (2)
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
    # 5. Lịch đăng & Tài khoản (7)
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
    # 6. Hệ thống & Bộ nhớ (2)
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


async def validate_settings_patch(patch: dict[str, Any]) -> None:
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
