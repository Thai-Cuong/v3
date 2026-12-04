"""Image cropping, bounding-box normalization, multipart builders, and score helpers for Shopee Matching."""

from __future__ import annotations

import hashlib
import io
import json
import math
import re
import secrets
import uuid
from typing import Any, Literal, cast

from PIL import Image

from app.core.errors import AppError, ErrorCode
from app.core.security import decrypt_secret
from app.models.shopee import ShopeeAccount
from app.services.shopee.headers import DEFAULT_DEVICE_SDK, DeviceInfo

MATCH_CACHE_TTL_SEC = 1200  # 20 minutes per TC-5.1
MAX_CONFIRMED_MATCHES = 5  # Max 5 Shopee products per TikTok product per TC-5.2
MAX_SHOPEE_PRODUCT_IMAGES = 8
SHOPEE_CDN_FILE_PREFIX = "https://down-vn.img.susercontent.com/file/"
PDP_AF_AC_CLI_ID = "34b3055fd7b9089bae7b8f6ac2f26ca6"
COMMISSION_BATCH_SIZE = 20
RECOVERABLE_IMAGE_FETCH_STATUSES: frozenset[int] = frozenset({401, 403, 404, 410})

_WORD_RE = re.compile(r"[0-9a-zA-ZÀ-ỹ]+")


def _as_dict(val: Any) -> dict[str, Any]:
    return val if isinstance(val, dict) else {}


def _str_id(value: Any) -> str:
    """Strictly preserve 64-bit IDs as strings without float rounding."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, int):
        return str(value)
    return str(value).strip()


def _safe_int(value: Any, default: int = 0) -> int:
    if value is None or value == "" or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return default
        try:
            return int(s)
        except ValueError:
            return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "" or isinstance(value, bool):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _normalize_price_vnd(raw_price: Any) -> int:
    val = _safe_int(raw_price, 0)
    if val >= 100_000_000:
        return val // 100_000
    return max(0, val)


def _normalize_comm_rate(raw_rate: Any) -> float:
    """Convert Shopee affiliate comm_rate (e.g. 10000 -> 10.0%) into Decimal(6,4)-safe percentage."""
    if raw_rate is None or raw_rate == "":
        return 0.0
    val = _safe_float(raw_rate, 0.0)
    if val < 0:
        return 0.0
    if val > 100:
        val = val / 1000.0
    return round(min(val, 99.9999), 4)


def _text_similarity(query: str, title: str) -> float:
    q_tokens = {t.lower() for t in _WORD_RE.findall(query or "") if len(t) > 1}
    t_tokens = {t.lower() for t in _WORD_RE.findall(title or "") if len(t) > 1}
    if not q_tokens or not t_tokens:
        return 0.0
    overlap = len(q_tokens & t_tokens)
    return round(min(1.0, overlap / max(1, len(q_tokens))), 4)


def normalize_shopee_image_url(raw: Any) -> str:
    """Normalize a Shopee image hash or URL into a full `https://down-vn.img.susercontent.com/file/<hash>` URL."""
    if not isinstance(raw, str):
        return ""
    ref = raw.strip()
    if not ref:
        return ""
    if ref.startswith("http://") or ref.startswith("https://"):
        return ref
    return f"{SHOPEE_CDN_FILE_PREFIX}{ref.lstrip('/')}"


def extract_shopee_images(
    item_obj: dict[str, Any] | None,
    primary_url: str = "",
    *,
    max_images: int = MAX_SHOPEE_PRODUCT_IMAGES,
) -> list[str]:
    """Extract up to `max_images` deduplicated Shopee product image URLs from search/PDP item objects."""
    seen: set[str] = set()
    out: list[str] = []

    def _add(val: Any) -> None:
        if len(out) >= max_images:
            return
        url = normalize_shopee_image_url(val)
        if url and url not in seen:
            seen.add(url)
            out.append(url)

    if primary_url:
        _add(primary_url)
    if isinstance(item_obj, dict):
        raw_list = item_obj.get("images")
        if isinstance(raw_list, list):
            for entry in raw_list:
                _add(entry)
        _add(item_obj.get("image"))
        _add(item_obj.get("image_url"))
    return out


def calc_pdp_if_none_match(query_str: str) -> str:
    """Pure-Python Shopee PDP `if-none-match-` signature (`55b03-md5("55b03" + md5(qs) + "55b03")`, 0 Qiling)."""
    q_md5 = hashlib.md5((query_str or "").encode()).hexdigest()
    inner = hashlib.md5(f"55b03{q_md5}55b03".encode()).hexdigest()
    return f"55b03-{inner}"


def normalize_detected_boxes(
    raw_boxes: list[dict[str, Any]],
    img_w: int,
    img_h: int,
) -> list[dict[str, Any]]:
    """Normalize Shopee bounding boxes from pixel (>1.0) or normalized ([0..1]) into standard box dicts."""
    safe_w = max(1, int(img_w))
    safe_h = max(1, int(img_h))
    parsed: list[dict[str, Any]] = []

    for raw in raw_boxes:
        if not isinstance(raw, dict):
            continue
        if "xmin" in raw or "xmax" in raw or "ymin" in raw or "ymax" in raw:
            x1 = _safe_float(raw.get("xmin"), 0.0)
            y1 = _safe_float(raw.get("ymin"), 0.0)
            x2 = _safe_float(raw.get("xmax"), 0.0)
            y2 = _safe_float(raw.get("ymax"), 0.0)
            rx, ry, rw, rh = x1, y1, max(0.0, x2 - x1), max(0.0, y2 - y1)
            is_pixel = max(abs(x1), abs(y1), abs(x2), abs(y2)) > 1.0
        else:
            rx = _safe_float(raw.get("left", raw.get("x", 0.0)), 0.0)
            ry = _safe_float(raw.get("top", raw.get("y", 0.0)), 0.0)
            rw = _safe_float(raw.get("width", raw.get("w", 0.0)), 0.0)
            rh = _safe_float(raw.get("height", raw.get("h", 0.0)), 0.0)
            is_pixel = max(abs(rx), abs(ry), abs(rw), abs(rh)) > 1.0

        if rw <= 0.0 or rh <= 0.0:
            continue

        if is_pixel:
            n_left = rx / safe_w
            n_top = ry / safe_h
            n_width = rw / safe_w
            n_height = rh / safe_h
        else:
            n_left = rx
            n_top = ry
            n_width = rw
            n_height = rh

        n_left = max(0.0, min(1.0, n_left))
        n_top = max(0.0, min(1.0, n_top))
        n_width = max(0.0, min(1.0 - n_left, n_width))
        n_height = max(0.0, min(1.0 - n_top, n_height))
        if n_width <= 0.0 or n_height <= 0.0:
            continue

        px_x = max(0, min(safe_w - 1, int(round(n_left * safe_w))))
        px_y = max(0, min(safe_h - 1, int(round(n_top * safe_h))))
        px_w = max(1, min(safe_w - px_x, int(round(n_width * safe_w))))
        px_h = max(1, min(safe_h - px_y, int(round(n_height * safe_h))))

        score = max(0.0, round(_safe_float(raw.get("score"), 0.0), 4))
        label = str(raw.get("label") or raw.get("category") or "product").strip() or "product"
        parsed.append(
            {
                "index": 0,
                "left": round(n_left, 4),
                "top": round(n_top, 4),
                "width": round(n_width, 4),
                "height": round(n_height, 4),
                "x": px_x,
                "y": px_y,
                "w": px_w,
                "h": px_h,
                "score": score,
                "label": label,
            }
        )

    parsed.sort(key=lambda b: b["score"], reverse=True)
    for idx, box in enumerate(parsed):
        box["index"] = idx
    return parsed


def is_image_fetch_recoverable_error(exc: Exception) -> bool:
    """Return True when `fetch_image_from_url` failed with HTTP 401/403/404/410 (shop changed/deleted product image)."""
    if not isinstance(exc, AppError) or not isinstance(exc.details, dict):
        return False
    if not exc.details.get("image_url"):
        return False
    status = exc.details.get("status_code")
    return isinstance(status, int) and status in RECOVERABLE_IMAGE_FETCH_STATUSES


def extract_image_recall_score(raw_item: dict[str, Any] | None) -> float | None:
    """Extract Shopee's real AI visual similarity score from `raw_item["search_info"].recall_score_list`."""
    if not isinstance(raw_item, dict):
        return None
    raw_info = raw_item.get("search_info")
    info_obj: dict[str, Any] | None = None
    if isinstance(raw_info, dict):
        info_obj = raw_info
    elif isinstance(raw_info, str) and raw_info.strip():
        try:
            parsed = json.loads(raw_info)
            if isinstance(parsed, dict):
                info_obj = parsed
        except (TypeError, ValueError, json.JSONDecodeError):
            info_obj = None
    if not info_obj:
        return None

    recall_list = info_obj.get("recall_score_list")
    if not isinstance(recall_list, list) or not recall_list:
        return None

    def _valid_score(entry: Any) -> float | None:
        if not isinstance(entry, dict):
            return None
        val = _safe_float(entry.get("score"), -1.0)
        if not math.isfinite(val) or val <= 0.0:
            return None
        if 1.0 < val <= 100.0:
            val = val / 100.0
        return round(min(1.0, max(0.0, val)), 4)

    for entry in recall_list:
        if isinstance(entry, dict) and _safe_int(entry.get("recall_level"), -1) == 0:
            score = _valid_score(entry)
            if score is not None:
                return score

    for entry in recall_list:
        score = _valid_score(entry)
        if score is not None:
            return score
    return None


def crop_image_bytes(
    image_bytes: bytes,
    crop_box: dict[str, Any] | None = None,
    *,
    max_side: int = 1024,
) -> tuple[bytes, tuple[int, int]]:
    """Crop image bytes with Pillow using normalized (0..1) or pixel `{x,y,w,h}`/`{left,top,width,height}` box."""
    if not image_bytes:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message="Dữ liệu ảnh trống, không thể cắt ảnh tìm kiếm.",
        )
    try:
        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    except Exception as exc:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message=f"Không thể giải mã ảnh đầu vào: {exc}",
        ) from exc

    orig_w, orig_h = img.size
    if orig_w <= 0 or orig_h <= 0:
        raise AppError(status_code=422, code=ErrorCode.VALIDATION_ERROR, message="Kích thước ảnh không hợp lệ.")

    if isinstance(crop_box, dict) and crop_box:
        raw_x = _safe_float(crop_box.get("x", crop_box.get("left", 0.0)), 0.0)
        raw_y = _safe_float(crop_box.get("y", crop_box.get("top", 0.0)), 0.0)
        raw_w = _safe_float(crop_box.get("w", crop_box.get("width", 0.0)), 0.0)
        raw_h = _safe_float(crop_box.get("h", crop_box.get("height", 0.0)), 0.0)

        is_normalized = (
            0.0 <= raw_x <= 1.0
            and 0.0 <= raw_y <= 1.0
            and 0.0 < raw_w <= 1.0
            and 0.0 < raw_h <= 1.0
        )
        if is_normalized:
            left = int(round(raw_x * orig_w))
            top = int(round(raw_y * orig_h))
            width = int(round(raw_w * orig_w))
            height = int(round(raw_h * orig_h))
        else:
            left = int(round(raw_x))
            top = int(round(raw_y))
            width = int(round(raw_w)) if raw_w > 0 else orig_w
            height = int(round(raw_h)) if raw_h > 0 else orig_h

        left = max(0, min(left, max(0, orig_w - 1)))
        top = max(0, min(top, max(0, orig_h - 1)))
        right = max(left + 1, min(orig_w, left + max(16, width)))
        bottom = max(top + 1, min(orig_h, top + max(16, height)))
        if right > left and bottom > top:
            img = img.crop((left, top, right, bottom))

    cur_w, cur_h = img.size
    if max(cur_w, cur_h) > max_side:
        img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)

    out_buf = io.BytesIO()
    img.save(out_buf, format="JPEG", quality=90)
    return out_buf.getvalue(), img.size


def build_bbox_multipart(jpeg_bytes: bytes) -> tuple[bytes, str]:
    """Build multipart/form-data payload for `product_search/01_get_image_bounding_box`."""
    boundary = f"----ShopeeRNFormBoundary{uuid.uuid4().hex[:16]}"
    parts = [
        f"--{boundary}\r\n".encode("ascii"),
        b'Content-Disposition: form-data; name="file"; filename="image.jpg"\r\n',
        b"Content-Type: image/jpeg\r\n\r\n",
        jpeg_bytes,
        f"\r\n--{boundary}--\r\n".encode("ascii"),
    ]
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def build_cover_image_multipart(jpeg_bytes: bytes) -> tuple[bytes, str]:
    """Build multipart/form-data payload for `video_upload/07_upload_cover_image` (`POST /api/v2/biz/file/image`)."""
    boundary = f"----OkHttpFormBoundary{secrets.token_hex(8)}"
    parts = [
        f"--{boundary}\r\n".encode("ascii"),
        b'Content-Disposition: form-data; name="file"; filename="cover.jpg"\r\n',
        b"Content-Type: image/jpeg\r\n\r\n",
        jpeg_bytes,
        f"\r\n--{boundary}--\r\n".encode("ascii"),
    ]
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def build_image_search_multipart(fields: dict[str, str]) -> tuple[bytes, str]:
    """Build text-only multipart/form-data payload for `product_search/02_image_search` (omits empty optional fields)."""
    optional_keys = frozenset({"cat_id", "sort_type", "is_mall", "is_cod"})
    boundary = f"----ShopeeRNFormBoundary{uuid.uuid4().hex[:16]}"
    chunks: list[bytes] = []
    for k, v in fields.items():
        if k in optional_keys and not str(v).strip():
            continue
        chunks.append(f"--{boundary}\r\n".encode("ascii"))
        chunks.append(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode())
        chunks.append(f"{v}\r\n".encode())
    chunks.append(f"--{boundary}--\r\n".encode("ascii"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _account_request_context(account: ShopeeAccount) -> tuple[str, str, Literal["pc_tunnel", "proxy"], DeviceInfo]:
    cookie_str = ""
    if account.cookie_whitelist_enc:
        cookie_str = decrypt_secret(account.cookie_whitelist_enc)
    elif account.cookie_raw_enc:
        cookie_str = decrypt_secret(account.cookie_raw_enc)
    proxy_url = decrypt_secret(account.proxy_url_enc) if account.proxy_url_enc else ""
    egress_mode = cast(
        Literal["pc_tunnel", "proxy"],
        account.egress_mode if account.egress_mode in ("pc_tunnel", "proxy") else "pc_tunnel",
    )
    dev = DeviceInfo(
        device_id=account.device_android_id or "",
        device_model=account.device_model or "",
        sdk=DEFAULT_DEVICE_SDK,
    ).normalized()
    return cookie_str, proxy_url, egress_mode, dev
