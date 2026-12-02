"""Shopee Matcher Engine: Pillow Crop, Group 4 SEARCH_H2 (okhttp4_h2 + Qiling), Group 2 Unsigned Commission, and redis-cache."""

from __future__ import annotations

import hashlib
import io
import json
import re
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal, cast

from PIL import Image
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.redis_client import get_redis_cache
from app.core.security import decrypt_secret
from app.core.ssrf import SSRFBlockedError, async_validate_public_url
from app.models.auth import User
from app.models.matching import ProductMatch, ShopeeProduct
from app.models.shopee import ShopeeAccount
from app.models.tiktok import TiktokProduct
from app.services.shopee_gateway import ShopeeGateway, get_shopee_gateway
from app.services.shopee_headers import DEFAULT_DEVICE_SDK, DeviceInfo, HeaderGroup

MATCH_CACHE_TTL_SEC = 1200  # 20 minutes per TC-5.1
MAX_CONFIRMED_MATCHES = 5   # Max 5 Shopee products per TikTok product per TC-5.2
COMMISSION_BATCH_SIZE = 20
RECOVERABLE_IMAGE_FETCH_STATUSES: frozenset[int] = frozenset({401, 403, 404, 410})


def is_image_fetch_recoverable_error(exc: Exception) -> bool:
    """Return True when `fetch_image_from_url` failed with HTTP 401/403/404/410 (shop changed/deleted product image)."""
    if not isinstance(exc, AppError) or not isinstance(exc.details, dict):
        return False
    if not exc.details.get("image_url"):
        return False
    status = exc.details.get("status_code")
    return isinstance(status, int) and status in RECOVERABLE_IMAGE_FETCH_STATUSES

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
    egress_mode = cast(Literal["pc_tunnel", "proxy"], account.egress_mode if account.egress_mode in ("pc_tunnel", "proxy") else "pc_tunnel")
    dev = DeviceInfo(
        device_id=account.device_android_id or "",
        device_model=account.device_model or "",
        sdk=DEFAULT_DEVICE_SDK,
    ).normalized()
    return cookie_str, proxy_url, egress_mode, dev


@dataclass
class MatchCandidate:
    item_id: str
    shop_id: str
    external_id: str
    title: str
    shop_name: str = ""
    is_mall: bool = False
    price_vnd: int = 0
    sold_count: int = 0
    rating_star: float = 0.0
    comm_rate: float = 0.0
    offer_link: str = ""
    image_url: str = ""
    image_score: float = 0.0
    text_score: float = 0.0
    confidence: float = 0.0
    source: str = "hybrid"

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "shop_id": self.shop_id,
            "external_id": self.external_id,
            "title": self.title,
            "shop_name": self.shop_name,
            "is_mall": self.is_mall,
            "price_vnd": self.price_vnd,
            "sold_count": self.sold_count,
            "rating_star": self.rating_star,
            "comm_rate": self.comm_rate,
            "offer_link": self.offer_link,
            "image_url": self.image_url,
            "image_score": self.image_score,
            "text_score": self.text_score,
            "confidence": self.confidence,
            "source": self.source,
        }


@dataclass
class SearchExecutionResult:
    candidates: list[MatchCandidate] = field(default_factory=list)
    cached: bool = False
    cache_key: str = ""
    requests_made: int = 0
    cropped_size: tuple[int, int] | None = None


class MatcherEngine:
    """Executes Shopee product matching via Group 4 SEARCH_H2, Group 2 Unsigned commission, Pillow crop, and redis-cache."""

    def __init__(self, *, gateway: ShopeeGateway | None = None) -> None:
        self._gateway = gateway or get_shopee_gateway()

    def _build_cache_key(
        self,
        user_id: uuid.UUID,
        *,
        mode: str,
        keyword: str,
        image_ref: str,
        image_index: int,
        crop_box: dict[str, Any] | None,
        limit: int,
    ) -> str:
        canonical = json.dumps(
            {
                "mode": mode.lower(),
                "keyword": keyword.strip().lower(),
                "image_ref": image_ref.strip(),
                "image_index": image_index,
                "crop_box": crop_box or {},
                "limit": limit,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]
        return get_settings().prefixed_key(f"match_search:{user_id}:{digest}")

    async def fetch_image_from_url(
        self,
        user: User,
        account: ShopeeAccount,
        image_url: str,
        *,
        target_machine_id: str | None = None,
    ) -> bytes:
        """Download public product image URL via EgressClient after SSRF validation (0 Shopee/TikTok quota)."""
        clean_url = image_url.strip()
        if not clean_url:
            raise AppError(status_code=422, code=ErrorCode.VALIDATION_ERROR, message="URL ảnh không được để trống.")
        try:
            await async_validate_public_url(clean_url, require_https=False)
        except SSRFBlockedError as exc:
            raise AppError(
                status_code=400,
                code=ErrorCode.BAD_REQUEST,
                message=f"URL ảnh bị chặn bởi chính sách chống SSRF: {exc}",
            ) from exc

        _, proxy_url, egress_mode, _ = _account_request_context(account)
        resp = await self._gateway._egress.request(
            user_id=user.id,
            egress_mode=egress_mode,
            method="GET",
            url=clean_url,
            headers=[
                ("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0"),
                ("Accept", "image/*,*/*;q=0.8"),
            ],
            body_bytes=None,
            tls_profile="standard",
            proxy_url=proxy_url or None,
            target_machine_id=target_machine_id,
            follow_redirects=False,
            timeout_sec=20.0,
        )
        if resp.status_code < 200 or resp.status_code >= 300 or not resp.body_bytes:
            raise AppError(
                status_code=502,
                code=ErrorCode.BAD_REQUEST,
                message=f"Không thể tải ảnh sản phẩm từ URL (HTTP {resp.status_code}).",
                details={"image_url": clean_url, "status_code": resp.status_code},
            )
        return resp.body_bytes

    async def upload_search_image(
        self,
        session: AsyncSession,
        user: User,
        account: ShopeeAccount,
        jpeg_bytes: bytes,
        *,
        target_machine_id: str | None = None,
    ) -> str:
        """video_upload/07 (`POST /api/v2/biz/file/image`) — Group 2 UNSIGNED_MOBILE returning CDN `file_id`."""
        cookie_str, proxy_url, egress_mode, dev = _account_request_context(account)
        mp_body, mp_ct = build_cover_image_multipart(jpeg_bytes)
        resp = await self._gateway.request(
            session,
            user,
            method="POST",
            url="https://sv.shopee.vn/api/v2/biz/file/image",
            action="shopee.search.upload_image",
            cookie_str=cookie_str,
            egress_mode=egress_mode,
            proxy_url=proxy_url or None,
            account_id=account.id,
            device_profile_name=account.device_profile_name,
            device_info=dev,
            header_group=HeaderGroup.UNSIGNED_MOBILE,
            body_bytes=mp_body,
            content_type=mp_ct,
            target_machine_id=target_machine_id,
        )
        try:
            payload = resp.json()
        except Exception:
            payload = {}
        file_id = ""
        if isinstance(payload, dict):
            data_field = payload.get("data")
            if isinstance(data_field, list) and data_field and isinstance(data_field[0], dict):
                file_id = str(data_field[0].get("file_id") or "").strip()
            elif isinstance(data_field, dict):
                file_id = str(data_field.get("file_id") or "").strip()
        if file_id.endswith("_tn"):
            file_id = file_id[:-3]
        if not file_id:
            raise AppError(
                status_code=502,
                code=ErrorCode.BAD_REQUEST,
                message="Upload ảnh lên Shopee CDN không trả về file_id hợp lệ.",
                details={"status_code": resp.status_code},
            )
        return file_id

    async def detect_image_bounding_box(
        self,
        session: AsyncSession,
        user: User,
        account: ShopeeAccount,
        jpeg_bytes: bytes,
        *,
        target_machine_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """product_search/01 (`POST /api/v4/search/get_image_bounding_box`) — Group 4 SEARCH_H2 + Qiling."""
        cookie_str, proxy_url, egress_mode, dev = _account_request_context(account)
        mp_body, mp_ct = build_bbox_multipart(jpeg_bytes)
        resp = await self._gateway.request(
            session,
            user,
            method="POST",
            url="https://shopee.vn/api/v4/search/get_image_bounding_box",
            action="shopee.search.bbox",
            cookie_str=cookie_str,
            egress_mode=egress_mode,
            proxy_url=proxy_url or None,
            account_id=account.id,
            device_profile_name=account.device_profile_name,
            device_info=dev,
            header_group=HeaderGroup.SEARCH_H2,
            body_bytes=mp_body,
            content_type=mp_ct,
            search_kind="bbox",
            target_machine_id=target_machine_id,
        )
        try:
            data = resp.json()
        except Exception:
            data = {}
        if not isinstance(data, dict):
            return []
        cand_boxes = data.get("candidate_boxes")
        if isinstance(cand_boxes, dict) and isinstance(cand_boxes.get("list"), list):
            return [b for b in cand_boxes["list"] if isinstance(b, dict)]
        return []

    async def search_by_image(
        self,
        session: AsyncSession,
        user: User,
        account: ShopeeAccount,
        *,
        image_md5: str,
        bounding_box: str,
        limit: int = 20,
        target_machine_id: str | None = None,
    ) -> list[MatchCandidate]:
        """product_search/02 (`POST /api/v4/search/image_search/image_search`) — Group 4 SEARCH_H2 + Qiling."""
        cookie_str, proxy_url, egress_mode, dev = _account_request_context(account)
        fields = {
            "md5": image_md5,
            "language": "vi",
            "offset": "0",
            "limit": str(limit),
            "result_type": "SimilarProducts",
            "bounding_box": bounding_box,
            "cat_id": "",
            "sort_type": "",
            "is_mall": "",
            "is_cod": "",
        }
        mp_body, mp_ct = build_image_search_multipart(fields)
        resp = await self._gateway.request(
            session,
            user,
            method="POST",
            url="https://mall.shopee.vn/api/v4/search/image_search/image_search",
            action="shopee.search.image",
            cookie_str=cookie_str,
            egress_mode=egress_mode,
            proxy_url=proxy_url or None,
            account_id=account.id,
            device_profile_name=account.device_profile_name,
            device_info=dev,
            header_group=HeaderGroup.SEARCH_H2,
            body_bytes=mp_body,
            content_type=mp_ct,
            search_kind="image_search",
            target_machine_id=target_machine_id,
        )
        try:
            payload = resp.json()
        except Exception:
            payload = {}
        raw_items = (
            payload.get("data", {}).get("items", [])
            if isinstance(payload, dict) and isinstance(payload.get("data"), dict)
            else []
        )
        candidates: list[MatchCandidate] = []
        for idx, raw in enumerate(raw_items):
            if not isinstance(raw, dict):
                continue
            item_obj = _as_dict(raw.get("item_basic")) or raw
            item_id = _str_id(item_obj.get("itemid") or item_obj.get("item_id"))
            shop_id = _str_id(item_obj.get("shopid") or item_obj.get("shop_id"))
            if not item_id or not shop_id:
                continue
            img_score = round(max(0.45, 0.96 - idx * 0.03), 4)
            img_ref = str(item_obj.get("image") or item_obj.get("image_url") or "").strip()
            if img_ref and not img_ref.startswith("http"):
                img_ref = f"https://down-vn.img.susercontent.com/file/{img_ref}"
            item_rating = _as_dict(item_obj.get("item_rating"))
            rating_val = item_rating.get("rating_star") if item_rating else item_obj.get("rating_star")
            candidates.append(
                MatchCandidate(
                    item_id=item_id,
                    shop_id=shop_id,
                    external_id=f"{shop_id}:{item_id}",
                    title=str(item_obj.get("name") or item_obj.get("title") or "").strip(),
                    shop_name=str(item_obj.get("shop_name") or "").strip(),
                    is_mall=bool(item_obj.get("shopee_verified") or item_obj.get("is_official_shop") or item_obj.get("is_mall")),
                    price_vnd=_normalize_price_vnd(item_obj.get("price")),
                    sold_count=_safe_int(item_obj.get("historical_sold") or item_obj.get("sold"), 0),
                    rating_star=min(9.99, max(0.0, round(_safe_float(rating_val, 0.0), 2))),
                    comm_rate=_normalize_comm_rate(item_obj.get("comm_rate")),
                    offer_link=f"https://shopee.vn/product/{shop_id}/{item_id}",
                    image_url=img_ref,
                    image_score=img_score,
                    text_score=0.0,
                    confidence=img_score,
                    source="image",
                )
            )
        return candidates

    async def search_by_keyword(
        self,
        session: AsyncSession,
        user: User,
        account: ShopeeAccount,
        *,
        keyword: str,
        limit: int = 20,
        offset: int = 0,
        target_machine_id: str | None = None,
    ) -> list[MatchCandidate]:
        """product_search/03 (`POST /api/v4/unisearch/search`) — Group 4 SEARCH_H2 + Qiling (`{"body": {...}}`)."""
        cookie_str, proxy_url, egress_mode, dev = _account_request_context(account)
        body_json: dict[str, Any] = {
            "body": {
                "cmd": "video_affiliate",
                "limit": int(limit),
                "offset": int(offset),
                "keyword": keyword.strip(),
                "sort_list": [],
                "extra_param": [{"key": "need_one_clip_preview_video", "val": "false"}],
                "common_field": {
                    "search_request_id": str(uuid.uuid4()),
                    "search_session_id": str(uuid.uuid4()),
                },
            }
        }
        resp = await self._gateway.request(
            session,
            user,
            method="POST",
            url="https://sv.shopee.vn/api/v4/unisearch/search",
            action="shopee.search.unisearch",
            cookie_str=cookie_str,
            egress_mode=egress_mode,
            proxy_url=proxy_url or None,
            account_id=account.id,
            device_profile_name=account.device_profile_name,
            device_info=dev,
            header_group=HeaderGroup.SEARCH_H2,
            body_json=body_json,
            search_kind="unisearch",
            target_machine_id=target_machine_id,
        )
        try:
            payload = resp.json()
        except Exception:
            payload = {}
        data_dict = _as_dict(payload.get("data")) if isinstance(payload, dict) else {}
        results = data_dict.get("search_result") or (payload.get("search_result") if isinstance(payload, dict) else None) or []
        if not isinstance(results, list):
            results = []
        candidates: list[MatchCandidate] = []
        for idx, row in enumerate(results):
            if not isinstance(row, dict):
                continue
            info = _as_dict(row.get("item_info")) or row
            aff = _as_dict(row.get("affiliate")) or _as_dict(info.get("affiliate"))
            item_id = _str_id(info.get("item_id") or info.get("itemid"))
            shop_id = _str_id(info.get("shop_id") or info.get("shopid"))
            if not item_id or not shop_id:
                continue
            title = str(info.get("name") or info.get("title") or "").strip()
            t_score = max(_text_similarity(keyword, title), round(max(0.4, 0.90 - idx * 0.03), 4))
            img_ref = str(info.get("image") or info.get("image_url") or "").strip()
            if img_ref and not img_ref.startswith("http"):
                img_ref = f"https://down-vn.img.susercontent.com/file/{img_ref}"
            raw_price = info.get("price") or info.get("price_min") or 0
            rating_clamped = min(9.99, max(0.0, round(_safe_float(info.get("rating_star"), 0.0), 2)))
            candidates.append(
                MatchCandidate(
                    item_id=item_id,
                    shop_id=shop_id,
                    external_id=f"{shop_id}:{item_id}",
                    title=title,
                    shop_name=str(info.get("shop_name") or "").strip(),
                    is_mall=bool(info.get("is_mall") or info.get("is_official_shop")),
                    price_vnd=_normalize_price_vnd(raw_price),
                    sold_count=_safe_int(info.get("sold") or info.get("historical_sold"), 0),
                    rating_star=rating_clamped,
                    comm_rate=_normalize_comm_rate(aff.get("comm_rate")),
                    offer_link=str(aff.get("offer_link") or f"https://shopee.vn/product/{shop_id}/{item_id}"),
                    image_url=img_ref,
                    image_score=0.0,
                    text_score=t_score,
                    confidence=t_score,
                    source="text",
                )
            )
        return candidates

    async def refresh_commissions(
        self,
        session: AsyncSession,
        user: User,
        account: ShopeeAccount,
        pairs: list[tuple[str, str]],
        *,
        target_machine_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """commission/01 (`POST /api/v1/affiliate/item/list`) — Group 2 UNSIGNED_MOBILE (NEVER attaches af-ac-enc-dat)."""
        if not pairs:
            return []
        cookie_str, proxy_url, egress_mode, dev = _account_request_context(account)
        uid_int = int(account.spc_u) if account.spc_u.isdigit() else 0
        updated_items: list[dict[str, Any]] = []

        for start in range(0, len(pairs), COMMISSION_BATCH_SIZE):
            chunk = pairs[start : start + COMMISSION_BATCH_SIZE]
            shop_item_ids: list[dict[str, Any]] = []
            for iid, sid in chunk:
                if iid.isdigit() and sid.isdigit():
                    shop_item_ids.append(
                        {
                            "item_id": int(iid),
                            "shop_id": int(sid),
                            "campaign_token": "",
                            "free_sample_proof_status": 0,
                        }
                    )
            if not shop_item_ids:
                continue

            resp = await self._gateway.request(
                session,
                user,
                method="POST",
                url="https://sv.shopee.vn/api/v1/affiliate/item/list",
                action="shopee.commission.item_list",
                cookie_str=cookie_str,
                egress_mode=egress_mode,
                proxy_url=proxy_url or None,
                account_id=account.id,
                device_profile_name=account.device_profile_name,
                device_info=dev,
                header_group=HeaderGroup.SIGNED_MOBILE,
                body_json={
                    "uid": uid_int,
                    "shop_item_ids": shop_item_ids,
                    "need_item_info": True,
                },
                target_machine_id=target_machine_id,
            )
            try:
                payload = resp.json()
            except Exception:
                payload = {}
            raw_list = (
                payload.get("data", {}).get("items", [])
                if isinstance(payload, dict) and isinstance(payload.get("data"), dict)
                else []
            )
            now = datetime.now(UTC)
            async with with_tenant_tx(session, user.id):
                for entry in raw_list:
                    if not isinstance(entry, dict):
                        continue
                    item_info = _as_dict(entry.get("item"))
                    aff_info = _as_dict(entry.get("affiliate"))
                    iid_str = _str_id(item_info.get("item_id"))
                    sid_str = _str_id(item_info.get("shop_id"))
                    if not iid_str or not sid_str:
                        continue
                    ext_id = f"{sid_str}:{iid_str}"
                    comm_val = _normalize_comm_rate(aff_info.get("comm_rate"))
                    price_vnd = _normalize_price_vnd(item_info.get("price"))
                    title = str(item_info.get("name") or "").strip()

                    stmt = (
                        pg_insert(ShopeeProduct)
                        .values(
                            user_id=user.id,
                            external_id=ext_id,
                            item_id=iid_str,
                            shop_id=sid_str,
                            title=title,
                            price_vnd=price_vnd,
                            comm_rate=Decimal(str(comm_val)),
                            updated_at=now,
                        )
                        .on_conflict_do_update(
                            index_elements=["user_id", "external_id"],
                            set_={
                                "comm_rate": Decimal(str(comm_val)),
                                "price_vnd": price_vnd if price_vnd > 0 else ShopeeProduct.price_vnd,
                                "title": title if title else ShopeeProduct.title,
                                "updated_at": now,
                            },
                        )
                    )
                    await session.execute(stmt)
                    updated_items.append(
                        {
                            "item_id": iid_str,
                            "shop_id": sid_str,
                            "comm_rate": comm_val,
                            "price_vnd": price_vnd,
                            "title": title,
                        }
                    )
            await session.commit()

        return updated_items

    async def _upsert_candidates_and_matches(
        self,
        session: AsyncSession,
        user: User,
        candidates: list[MatchCandidate],
        *,
        tiktok_product: TiktokProduct | None = None,
        image_index: int = 0,
        crop_box: dict[str, Any] | None = None,
    ) -> None:
        if not candidates:
            return
        now = datetime.now(UTC)
        async with with_tenant_tx(session, user.id):
            for cand in candidates:
                sp_stmt = (
                    pg_insert(ShopeeProduct)
                    .values(
                        user_id=user.id,
                        external_id=cand.external_id,
                        item_id=cand.item_id,
                        shop_id=cand.shop_id,
                        shop_name=cand.shop_name,
                        is_mall=cand.is_mall,
                        title=cand.title,
                        price_vnd=cand.price_vnd,
                        sold_count=cand.sold_count,
                        rating_star=Decimal(str(cand.rating_star)),
                        comm_rate=Decimal(str(cand.comm_rate)),
                        offer_link=cand.offer_link,
                        image_url=cand.image_url,
                        updated_at=now,
                    )
                    .on_conflict_do_update(
                        index_elements=["user_id", "external_id"],
                        set_={
                            "title": cand.title,
                            "price_vnd": cand.price_vnd,
                            "sold_count": cand.sold_count,
                            "rating_star": Decimal(str(cand.rating_star)),
                            "comm_rate": Decimal(str(cand.comm_rate)),
                            "offer_link": cand.offer_link,
                            "image_url": cand.image_url,
                            "updated_at": now,
                        },
                    )
                    .returning(ShopeeProduct.id)
                )
                sp_id = (await session.execute(sp_stmt)).scalar_one()

                if tiktok_product is not None:
                    existing_match = (
                        await session.execute(
                            select(ProductMatch).where(
                                ProductMatch.user_id == user.id,
                                ProductMatch.tiktok_product_id == tiktok_product.id,
                                ProductMatch.shopee_product_id == sp_id,
                            )
                        )
                    ).scalar_one_or_none()
                    if existing_match is None:
                        session.add(
                            ProductMatch(
                                user_id=user.id,
                                tiktok_product_id=tiktok_product.id,
                                shopee_product_id=sp_id,
                                confidence=Decimal(str(cand.confidence)),
                                image_score=Decimal(str(cand.image_score)),
                                text_score=Decimal(str(cand.text_score)),
                                status="REVIEW",
                                source=cand.source,
                                image_index=image_index,
                                crop_box_json=crop_box,
                            )
                        )
                    elif existing_match.status != "CONFIRMED":
                        existing_match.confidence = Decimal(str(cand.confidence))
                        existing_match.image_score = Decimal(str(cand.image_score))
                        existing_match.text_score = Decimal(str(cand.text_score))
                        existing_match.source = cand.source
                        existing_match.image_index = image_index
                        existing_match.crop_box_json = crop_box
                        existing_match.updated_at = now
            await session.flush()
        await session.commit()

    async def search_and_rank(
        self,
        session: AsyncSession,
        user: User,
        account: ShopeeAccount,
        *,
        mode: Literal["hybrid", "image", "text"] = "hybrid",
        keyword: str = "",
        image_url: str = "",
        image_bytes: bytes | None = None,
        image_index: int = 0,
        crop_box: dict[str, Any] | None = None,
        limit: int = 20,
        tiktok_product: TiktokProduct | None = None,
        target_machine_id: str | None = None,
    ) -> SearchExecutionResult:
        """Execute Shopee product search with Pillow crop + 20-minute `redis-cache` (0 quota on hit)."""
        image_ref = image_url or (hashlib.sha256(image_bytes).hexdigest()[:16] if image_bytes else "")
        cache_key = self._build_cache_key(
            user.id,
            mode=mode,
            keyword=keyword,
            image_ref=image_ref,
            image_index=image_index,
            crop_box=crop_box,
            limit=limit,
        )

        # 1. Check redis-cache FIRST -> 0 quota & 0 remote image fetches on cache HIT (TC-5.1)
        rc = get_redis_cache()
        cached_raw = await rc.get(cache_key)
        if isinstance(cached_raw, str) and cached_raw:
            try:
                cached_list = json.loads(cached_raw)
                if isinstance(cached_list, list):
                    candidates = [MatchCandidate(**item) for item in cached_list if isinstance(item, dict)]
                    await self._upsert_candidates_and_matches(
                        session,
                        user,
                        candidates,
                        tiktok_product=tiktok_product,
                        image_index=image_index,
                        crop_box=crop_box,
                    )
                    return SearchExecutionResult(
                        candidates=candidates,
                        cached=True,
                        cache_key=cache_key,
                        requests_made=0,
                    )
            except Exception:
                pass

        # 2. Cache MISS -> fetch remote image_url only when needed, then run Pillow crop & Group 4 SEARCH_H2 calls
        if mode in ("hybrid", "image") and image_bytes is None and image_url.strip():
            image_bytes = await self.fetch_image_from_url(
                user,
                account,
                image_url.strip(),
                target_machine_id=target_machine_id,
            )

        cropped_size: tuple[int, int] | None = None
        requests_made = 0
        merged: dict[str, MatchCandidate] = {}

        if mode in ("hybrid", "image") and image_bytes:
            cropped_jpeg, cropped_size = crop_image_bytes(image_bytes, crop_box)
            cdn_file_id = await self.upload_search_image(
                session,
                user,
                account,
                cropped_jpeg,
                target_machine_id=target_machine_id,
            )
            requests_made += 1
            boxes = await self.detect_image_bounding_box(
                session,
                user,
                account,
                cropped_jpeg,
                target_machine_id=target_machine_id,
            )
            requests_made += 1
            if boxes:
                b0 = boxes[0]
                bbox_str = (
                    f"{_safe_int(b0.get('left'), 0)},{_safe_int(b0.get('top'), 0)},"
                    f"{_safe_int(b0.get('width'), cropped_size[0])},{_safe_int(b0.get('height'), cropped_size[1])}"
                )
            else:
                bbox_str = f"0,0,{cropped_size[0]},{cropped_size[1]}"

            img_cands = await self.search_by_image(
                session,
                user,
                account,
                image_md5=cdn_file_id,
                bounding_box=bbox_str,
                limit=limit,
                target_machine_id=target_machine_id,
            )
            requests_made += 1
            for c in img_cands:
                merged[c.external_id] = c

        if mode in ("hybrid", "text") and keyword.strip():
            txt_cands = await self.search_by_keyword(
                session,
                user,
                account,
                keyword=keyword.strip(),
                limit=limit,
                target_machine_id=target_machine_id,
            )
            requests_made += 1
            for c in txt_cands:
                existing = merged.get(c.external_id)
                if existing is not None:
                    existing.text_score = c.text_score
                    existing.comm_rate = max(existing.comm_rate, c.comm_rate)
                    if c.offer_link:
                        existing.offer_link = c.offer_link
                    existing.confidence = round(min(1.0, existing.image_score * 0.6 + c.text_score * 0.4), 4)
                    existing.source = "hybrid"
                else:
                    merged[c.external_id] = c

        ranked = sorted(merged.values(), key=lambda x: (x.confidence, x.comm_rate, x.sold_count), reverse=True)[:limit]

        # 3. Upsert ShopeeProduct & ProductMatch (REVIEW) in PG if tiktok_product is linked
        await self._upsert_candidates_and_matches(
            session,
            user,
            ranked,
            tiktok_product=tiktok_product,
            image_index=image_index,
            crop_box=crop_box,
        )

        # 4. Store in redis-cache (TTL 20 min = 1200s)
        await rc.set(cache_key, json.dumps([c.to_dict() for c in ranked], ensure_ascii=False), ex=MATCH_CACHE_TTL_SEC)

        return SearchExecutionResult(
            candidates=ranked,
            cached=False,
            cache_key=cache_key,
            requests_made=requests_made,
            cropped_size=cropped_size,
        )


_matcher_singleton: MatcherEngine | None = None


def get_matcher_engine() -> MatcherEngine:
    global _matcher_singleton
    if _matcher_singleton is None:
        _matcher_singleton = MatcherEngine()
    return _matcher_singleton
