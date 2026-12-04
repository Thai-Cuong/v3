"""Shopee Matcher Engine: Group 4 SEARCH_H2 (okhttp4_h2 + Qiling), Pillow crop, redis-cache, and PG upsert."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.core.redis_client import get_redis_cache
from app.core.ssrf import SSRFBlockedError, async_validate_public_url
from app.models.auth import User
from app.models.shopee import ShopeeAccount
from app.models.tiktok import TiktokProduct
from app.services.infra.egress_client import EgressInternalError
from app.services.matching.image_crop import (
    COMMISSION_BATCH_SIZE,
    MATCH_CACHE_TTL_SEC,
    MAX_CONFIRMED_MATCHES,
    MAX_SHOPEE_PRODUCT_IMAGES,
    PDP_AF_AC_CLI_ID,
    RECOVERABLE_IMAGE_FETCH_STATUSES,
    SHOPEE_CDN_FILE_PREFIX,
    _account_request_context,
    _normalize_price_vnd,
    build_bbox_multipart,
    build_cover_image_multipart,
    build_image_search_multipart,
    calc_pdp_if_none_match,
    crop_image_bytes,
    extract_image_recall_score,
    extract_shopee_images,
    is_image_fetch_recoverable_error,
    normalize_detected_boxes,
    normalize_shopee_image_url,
)
from app.services.matching.pdp_fetcher import fetch_pdp_item_images, refresh_shopee_commissions
from app.services.matching.search_persistence import (
    MatchCandidate,
    SearchExecutionResult,
    parse_image_search_candidates,
    parse_keyword_search_candidates,
    upsert_candidates_and_matches,
)
from app.services.shopee.gateway_timeline import ShopeeGateway, get_shopee_gateway
from app.services.shopee.headers import HeaderGroup

__all__ = [
    "COMMISSION_BATCH_SIZE",
    "MATCH_CACHE_TTL_SEC",
    "MAX_CONFIRMED_MATCHES",
    "MAX_SHOPEE_PRODUCT_IMAGES",
    "PDP_AF_AC_CLI_ID",
    "RECOVERABLE_IMAGE_FETCH_STATUSES",
    "SHOPEE_CDN_FILE_PREFIX",
    "MatchCandidate",
    "MatcherEngine",
    "SearchExecutionResult",
    "_normalize_price_vnd",
    "async_validate_public_url",
    "build_bbox_multipart",
    "build_cover_image_multipart",
    "build_image_search_multipart",
    "calc_pdp_if_none_match",
    "crop_image_bytes",
    "extract_image_recall_score",
    "extract_shopee_images",
    "get_matcher_engine",
    "is_image_fetch_recoverable_error",
    "normalize_detected_boxes",
    "normalize_shopee_image_url",
]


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
        try:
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
        except EgressInternalError as exc:
            raise AppError(
                status_code=exc.status_code,
                code=exc.code,
                message=exc.message,
                details={"image_url": clean_url},
            ) from exc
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
        return parse_image_search_candidates(payload)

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
        """product_search/03 (`POST /api/v4/unisearch/search`) — Group 4 SEARCH_H2 + Qiling."""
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
        return parse_keyword_search_candidates(payload, keyword)

    async def refresh_commissions(
        self,
        session: AsyncSession,
        user: User,
        account: ShopeeAccount,
        pairs: list[tuple[str, str]],
        *,
        target_machine_id: str | None = None,
    ) -> list[dict[str, Any]]:
        return await refresh_shopee_commissions(
            self._gateway,
            session,
            user,
            account,
            pairs,
            target_machine_id=target_machine_id,
        )

    async def fetch_shopee_pdp_images(
        self,
        user: User,
        account: ShopeeAccount | None,
        *,
        shop_id: str,
        item_id: str,
        target_machine_id: str | None = None,
    ) -> list[str]:
        return await fetch_pdp_item_images(
            self._gateway,
            user,
            account,
            shop_id=shop_id,
            item_id=item_id,
            target_machine_id=target_machine_id,
        )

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
        await upsert_candidates_and_matches(
            session,
            user,
            candidates,
            tiktok_product=tiktok_product,
            image_index=image_index,
            crop_box=crop_box,
        )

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
            cropped_jpeg, img_dims = await asyncio.to_thread(crop_image_bytes, image_bytes, crop_box)
            cropped_size = img_dims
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
            norm_boxes = normalize_detected_boxes(boxes, img_dims[0], img_dims[1]) if boxes else []
            if norm_boxes:
                b0 = norm_boxes[0]
                bbox_str = f"{b0['x']},{b0['y']},{b0['w']},{b0['h']}"
            else:
                bbox_str = f"0,0,{img_dims[0]},{img_dims[1]}"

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
                    if c.images:
                        merged_imgs = list(existing.images)
                        for u in c.images:
                            if u not in merged_imgs and len(merged_imgs) < MAX_SHOPEE_PRODUCT_IMAGES:
                                merged_imgs.append(u)
                        existing.images = merged_imgs
                    existing.confidence = round(min(1.0, existing.image_score * 0.6 + c.text_score * 0.4), 4)
                    existing.source = "hybrid"
                else:
                    merged[c.external_id] = c

        ranked = sorted(
            merged.values(),
            key=lambda x: (x.source == "hybrid", x.confidence, x.comm_rate, x.sold_count),
            reverse=True,
        )[:limit]

        await self._upsert_candidates_and_matches(
            session,
            user,
            ranked,
            tiktok_product=tiktok_product,
            image_index=image_index,
            crop_box=crop_box,
        )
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
