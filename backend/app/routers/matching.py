"""Shopee Product Matching API Router (/api/v3/matching/*) with H2 search, Pillow crop, redis-cache, and max-5 lock."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import math
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal, cast

from fastapi import APIRouter, Depends, Query, Request
from PIL import Image
from sqlalchemy import case, func, select, text, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db_session, get_session_factory, with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import vn_today
from app.core.redis_client import check_rate_limit, get_redis_cache, get_redis_queue
from app.core.security_guard import record_abuse_event
from app.models.auth import User
from app.models.matching import MatchAudit, ProductMatch, ShopeeProduct
from app.models.publishing import UserSetting
from app.models.shopee import ShopeeAccount
from app.models.tiktok import TiktokChannel, TiktokProduct, TiktokVideo, TiktokVideoProduct
from app.routers.auth import get_current_user
from app.routers.channels import load_user_fallback_cookie
from app.schemas.matching import (
    BulkAutoMatchRequest,
    BulkAutoMatchStatusResponse,
    BulkConfirmMatchesRequest,
    ConfirmMatchRequest,
    DetectedBoundingBox,
    DetectImageBoxesRequest,
    DetectImageBoxesResponse,
    MatchActionResponse,
    MatchedShopeeItem,
    MatchingSearchRequest,
    MatchingSearchResponse,
    MatchingTableResponse,
    MatchingTableRow,
    RefreshCommissionsRequest,
    RefreshCommissionsResponse,
    RefreshedCommissionEntry,
    RefreshProductMediaRequest,
    RefreshProductMediaResponse,
    RejectMatchesRequest,
    SaveProductMatchesRequest,
    SaveProductMatchesResponse,
    ShopeeItemImagesResponse,
)
from app.services.activity_log import log_activity
from app.services.auto_prepare import AutoPrepareManager, get_auto_prepare_manager
from app.services.egress_client import TunnelHubProtocol
from app.services.matcher_engine import (
    MATCH_CACHE_TTL_SEC,
    MAX_CONFIRMED_MATCHES,
    MAX_SHOPEE_PRODUCT_IMAGES,
    MatcherEngine,
    extract_shopee_images,
    get_matcher_engine,
    is_image_fetch_recoverable_error,
    normalize_detected_boxes,
)
from app.services.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.shopee_gateway import ShopeeGateway
from app.services.task_tracker import track_task
from app.services.tiktok_crawler import (
    MAX_PRODUCT_IMAGES,
    PLACEHOLDER_SHOP_ICON_SUBSTR,
    TiktokCrawlerService,
    _normalize_product_image_url,
    get_tiktok_crawler,
)
from app.services.tunnel_hub import get_tunnel_hub

router = APIRouter(prefix="/api/v3/matching", tags=["matching"])

MATCH_LIMIT_ERROR_CODE = "MATCH_LIMIT_REACHED"


def get_matcher_dep(request: Request) -> MatcherEngine:
    custom = getattr(request.app.state, "matcher_engine", None)
    if isinstance(custom, MatcherEngine):
        return custom
    gw = getattr(request.app.state, "shopee_gateway", None)
    if isinstance(gw, ShopeeGateway):
        return MatcherEngine(gateway=gw)
    return get_matcher_engine()


def get_realtime_dep(request: Request) -> RealtimeHub:
    custom = getattr(request.app.state, "realtime_hub", None)
    if isinstance(custom, RealtimeHub):
        return custom
    return get_realtime_hub()


def get_crawler_dep(request: Request) -> TiktokCrawlerService:
    custom = getattr(request.app.state, "tiktok_crawler", None)
    if isinstance(custom, TiktokCrawlerService):
        return custom
    return get_tiktok_crawler()


def get_tunnel_dep(request: Request) -> TunnelHubProtocol:
    custom = getattr(request.app.state, "tunnel_hub", None)
    if custom is not None and isinstance(custom, TunnelHubProtocol):
        return custom
    return get_tunnel_hub()


def get_auto_prepare_dep(request: Request) -> AutoPrepareManager:
    custom = getattr(request.app.state, "auto_prepare_manager", None)
    if isinstance(custom, AutoPrepareManager):
        return custom
    return get_auto_prepare_manager()


def _clean_product_images(raw_images: Any, raw_cover: str = "") -> tuple[str, list[str]]:
    """Filter out fake TikTok cart icon placeholder and cap product images at MAX_PRODUCT_IMAGES (9)."""
    cleaned: list[str] = []
    seen: set[str] = set()
    if isinstance(raw_images, list):
        for entry in raw_images:
            if not isinstance(entry, str):
                continue
            norm = _normalize_product_image_url(entry)
            if norm and norm not in seen:
                seen.add(norm)
                cleaned.append(norm)
                if len(cleaned) >= MAX_PRODUCT_IMAGES:
                    break
    cover = _normalize_product_image_url(raw_cover or "")
    if not cover and cleaned:
        cover = cleaned[0]
    return cover, cleaned


def _needs_image_rescue(image_url: str) -> bool:
    u = (image_url or "").strip()
    return (not u) or (PLACEHOLDER_SHOP_ICON_SUBSTR in u.lower())


def _pick_image_at_index(images: list[str], cover_url: str, image_index: int) -> str:
    if 0 <= image_index < len(images):
        return images[image_index]
    if images:
        return images[0]
    return cover_url


async def _refresh_product_media_from_source_video(
    session: AsyncSession,
    user: User,
    product_ref: str,
    *,
    crawler: TiktokCrawlerService,
    target_machine_id: str | None = None,
) -> RefreshProductMediaResponse:
    """Refresh 1 TikTok product's images from ONLY its newest linked source video (NEVER crawls whole channel, 0 bytes on VPS)."""
    if session.in_transaction():
        await session.commit()

    async with with_tenant_tx(session, user.id):
        tp = await _find_tiktok_product(session, user.id, product_ref)
        if tp is None:
            raise AppError(
                status_code=404,
                code=ErrorCode.NOT_FOUND,
                message="Không tìm thấy sản phẩm TikTok để làm mới ảnh.",
            )
        link_row = (
            await session.execute(
                select(TiktokVideo, TiktokChannel)
                .join(
                    TiktokVideoProduct,
                    (TiktokVideoProduct.user_id == TiktokVideo.user_id)
                    & (TiktokVideoProduct.video_id == TiktokVideo.video_id),
                )
                .join(
                    TiktokChannel,
                    (TiktokChannel.user_id == TiktokVideo.user_id)
                    & (TiktokChannel.id == TiktokVideo.channel_id),
                )
                .where(
                    TiktokVideoProduct.user_id == user.id,
                    TiktokVideoProduct.product_id == tp.product_id,
                )
                .order_by(TiktokVideo.created_time.desc().nullslast(), TiktokVideo.updated_at.desc())
                .limit(1)
            )
        ).first()
        fallback_cookie = await load_user_fallback_cookie(session, user.id)
        tp_uuid = tp.id
        tp_pid = str(tp.product_id)
        if link_row is None:
            raise AppError(
                status_code=404,
                code=ErrorCode.NOT_FOUND,
                message="Không tìm thấy video nguồn liên kết với sản phẩm này để làm mới ảnh.",
                details={"product_id": tp_pid},
            )
        source_vid_id = str(link_row[0].video_id)
        source_ch_handle = str(link_row[1].handle)
    if session.in_transaction():
        await session.commit()

    detail = await crawler.fetch_video_page_detail(
        session,
        user,
        source_ch_handle,
        source_vid_id,
        fallback_cookie=fallback_cookie,
        target_machine_id=target_machine_id,
    )
    if not isinstance(detail, dict) or detail.get("error"):
        err_txt = str(detail.get("error") if isinstance(detail, dict) else "invalid_response")
        raise AppError(
            status_code=502,
            code=ErrorCode.BAD_REQUEST,
            message=f"Không thể làm mới ảnh sản phẩm từ video nguồn {source_vid_id}: {err_txt}",
            details={"product_id": tp_pid, "video_id": source_vid_id},
        )

    matched_prod: dict[str, Any] | None = None
    raw_products = detail.get("products")
    if isinstance(raw_products, list):
        for p_item in raw_products:
            if isinstance(p_item, dict) and str(p_item.get("product_id") or "").strip() == tp_pid:
                matched_prod = p_item
                break

    new_cover = ""
    new_images: list[str] = []
    if matched_prod is not None:
        new_cover, new_images = _clean_product_images(
            matched_prod.get("images"),
            str(matched_prod.get("cover_url") or ""),
        )

    vid_cover = str(detail.get("cover_url") or "").strip()
    vid_play_api = str(detail.get("signed_play_url") or "").strip()
    raw_cookies = detail.get("cookies")
    vid_tt_chain = (
        str(raw_cookies.get("tt_chain_token") or "").strip() if isinstance(raw_cookies, dict) else ""
    )

    now = datetime.now(UTC)
    async with with_tenant_tx(session, user.id):
        db_tp = await session.get(TiktokProduct, tp_uuid)
        if db_tp is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy sản phẩm TikTok.")

        if new_images:
            db_tp.images_json = new_images
            db_tp.cover_url = new_cover
            db_tp.updated_at = now
            final_cover, final_images = new_cover, new_images
        else:
            # Strip any legacy placeholder without clobbering valid existing URLs
            existing_cover, existing_images = _clean_product_images(db_tp.images_json, db_tp.cover_url)
            if existing_images != (db_tp.images_json or []) or existing_cover != db_tp.cover_url:
                db_tp.images_json = existing_images
                db_tp.cover_url = existing_cover
                db_tp.updated_at = now
            final_cover, final_images = existing_cover, existing_images

        db_vid = (
            await session.execute(
                select(TiktokVideo).where(
                    TiktokVideo.user_id == user.id,
                    TiktokVideo.video_id == source_vid_id,
                )
            )
        ).scalar_one_or_none()
        if db_vid is not None:
            changed_vid = False
            if vid_cover:
                db_vid.cover_url = vid_cover
                changed_vid = True
            if vid_play_api:
                db_vid.play_api_url = vid_play_api
                changed_vid = True
            if vid_tt_chain:
                db_vid.tt_chain_token = vid_tt_chain
                changed_vid = True
            if changed_vid:
                db_vid.updated_at = now
        await session.flush()
    if session.in_transaction():
        await session.commit()

    return RefreshProductMediaResponse(
        product_id=tp_pid,
        cover_url=final_cover,
        images=final_images,
        refreshed_from_video_id=source_vid_id,
    )


def _parse_uuid(raw: str, label: str = "id") -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message=f"Giá trị {label} không hợp lệ.",
            details={"field": label, "value": raw},
        ) from exc


async def _resolve_shopee_account(
    session: AsyncSession,
    user: User,
    account_id: str | None = None,
) -> ShopeeAccount:
    async with with_tenant_tx(session, user.id):
        if account_id:
            aid = _parse_uuid(account_id, "account_id")
            acc = (
                await session.execute(
                    select(ShopeeAccount).where(
                        ShopeeAccount.id == aid,
                        ShopeeAccount.user_id == user.id,
                        ShopeeAccount.archived_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
        else:
            acc = (
                await session.execute(
                    select(ShopeeAccount)
                    .where(
                        ShopeeAccount.user_id == user.id,
                        ShopeeAccount.archived_at.is_(None),
                        ShopeeAccount.enabled.is_(True),
                    )
                    .order_by(ShopeeAccount.created_at.asc())
                    .limit(1)
                )
            ).scalar_one_or_none()
    if acc is None:
        raise AppError(
            status_code=400,
            code=ErrorCode.BAD_REQUEST,
            message="Cần có ít nhất 1 tài khoản Shopee đang hoạt động để tìm kiếm sản phẩm.",
        )
    return acc


async def _find_tiktok_product(
    session: AsyncSession,
    user_id: uuid.UUID,
    product_ref: str,
) -> TiktokProduct | None:
    clean = product_ref.strip()
    if not clean:
        return None
    by_pid = (
        await session.execute(
            select(TiktokProduct).where(
                TiktokProduct.user_id == user_id,
                TiktokProduct.product_id == clean,
            )
        )
    ).scalar_one_or_none()
    if by_pid is not None:
        return by_pid
    try:
        uid = uuid.UUID(clean)
    except ValueError:
        return None
    return (
        await session.execute(
            select(TiktokProduct).where(
                TiktokProduct.user_id == user_id,
                TiktokProduct.id == uid,
            )
        )
    ).scalar_one_or_none()


def _serialize_match(pm: ProductMatch, sp: ShopeeProduct) -> MatchedShopeeItem:
    raw_imgs = sp.images_json if isinstance(sp.images_json, list) else []
    album = extract_shopee_images({"images": raw_imgs}, primary_url=sp.image_url)
    return MatchedShopeeItem(
        match_id=str(pm.id),
        shopee_product_id=str(sp.id),
        item_id=str(sp.item_id),
        shop_id=str(sp.shop_id),
        external_id=str(sp.external_id),
        title=sp.title,
        shop_name=sp.shop_name,
        is_mall=bool(sp.is_mall),
        price_vnd=int(sp.price_vnd),
        sold_count=int(sp.sold_count),
        rating_star=float(sp.rating_star),
        comm_rate=float(sp.comm_rate),
        offer_link=sp.offer_link,
        image_url=sp.image_url or (album[0] if album else ""),
        images=album,
        confidence=float(pm.confidence),
        image_score=float(pm.image_score),
        text_score=float(pm.text_score),
        status=pm.status,
        source=pm.source,
    )


@router.get("/table", response_model=MatchingTableResponse)
async def get_matching_table(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=50),
    status: str = Query(default=""),
    sort: str = Query(default="updated_desc"),
    search: str = Query(default=""),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MatchingTableResponse:
    """Lightweight server-paginated matching table (< 60 KB for 20 rows, 64-bit string IDs)."""
    async with with_tenant_tx(session, user.id):
        stmt = select(TiktokProduct).where(TiktokProduct.user_id == user.id)

        st = status.strip().upper()
        if st == "CONFIRMED":
            conf_sub = select(ProductMatch.tiktok_product_id).where(
                ProductMatch.user_id == user.id,
                ProductMatch.status == "CONFIRMED",
            )
            stmt = stmt.where(TiktokProduct.id.in_(conf_sub))
        elif st in ("PENDING", "UNMATCHED"):
            conf_sub = select(ProductMatch.tiktok_product_id).where(
                ProductMatch.user_id == user.id,
                ProductMatch.status == "CONFIRMED",
            )
            stmt = stmt.where(~TiktokProduct.id.in_(conf_sub))
        elif st == "REVIEW":
            rev_sub = select(ProductMatch.tiktok_product_id).where(
                ProductMatch.user_id == user.id,
                ProductMatch.status == "REVIEW",
            )
            stmt = stmt.where(TiktokProduct.id.in_(rev_sub))

        if search.strip():
            q = f"%{search.strip().lower()}%"
            stmt = stmt.where(
                func.lower(TiktokProduct.title).like(q)
                | func.lower(TiktokProduct.anchor_keyword).like(q)
                | func.lower(TiktokProduct.product_id).like(q)
            )

        total = int((await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one() or 0)

        if sort == "title_asc":
            stmt = stmt.order_by(TiktokProduct.title.asc())
        elif sort == "videos_desc":
            vid_cnt_sub = (
                select(func.count(TiktokVideoProduct.video_id))
                .where(
                    TiktokVideoProduct.user_id == user.id,
                    TiktokVideoProduct.product_id == TiktokProduct.product_id,
                )
                .correlate(TiktokProduct)
                .scalar_subquery()
            )
            stmt = stmt.order_by(vid_cnt_sub.desc(), TiktokProduct.updated_at.desc())
        else:
            stmt = stmt.order_by(TiktokProduct.updated_at.desc())

        products = list(
            (await session.execute(stmt.offset((page - 1) * page_size).limit(page_size))).scalars().all()
        )

        tp_ids = [p.id for p in products]
        pids = [p.product_id for p in products]

        vid_counts: dict[str, int] = {}
        if pids:
            vc_rows = (
                await session.execute(
                    select(TiktokVideoProduct.product_id, func.count(TiktokVideoProduct.video_id))
                    .where(
                        TiktokVideoProduct.user_id == user.id,
                        TiktokVideoProduct.product_id.in_(pids),
                    )
                    .group_by(TiktokVideoProduct.product_id)
                )
            ).all()
            vid_counts = {str(pid): int(cnt) for pid, cnt in vc_rows}

        matches_by_tp: dict[uuid.UUID, list[MatchedShopeeItem]] = {}
        confirmed_by_tp: dict[uuid.UUID, int] = {}
        if tp_ids:
            m_rows = (
                await session.execute(
                    select(ProductMatch, ShopeeProduct)
                    .join(ShopeeProduct, ShopeeProduct.id == ProductMatch.shopee_product_id)
                    .where(
                        ProductMatch.user_id == user.id,
                        ProductMatch.tiktok_product_id.in_(tp_ids),
                        ProductMatch.status.in_(("CONFIRMED", "REVIEW")),
                    )
                    .order_by(ProductMatch.status.asc(), ProductMatch.confidence.desc())
                )
            ).all()
            for pm, sp in m_rows:
                bucket = matches_by_tp.setdefault(pm.tiktok_product_id, [])
                if pm.status == "CONFIRMED":
                    confirmed_by_tp[pm.tiktok_product_id] = confirmed_by_tp.get(pm.tiktok_product_id, 0) + 1
                if len(bucket) < 8:  # keep table payload strictly compact (< 60 KB)
                    bucket.append(_serialize_match(pm, sp))

    await session.commit()
    rows: list[MatchingTableRow] = []
    for p in products:
        clean_cover, clean_images = _clean_product_images(p.images_json, p.cover_url)
        rows.append(
            MatchingTableRow(
                id=str(p.id),
                product_id=str(p.product_id),
                title=p.title,
                anchor_keyword=p.anchor_keyword,
                category_path=p.category_path,
                cover_url=clean_cover,
                images=clean_images,
                selected_image_index=int(p.selected_image_index),
                crop_box=p.crop_box_json if isinstance(p.crop_box_json, dict) else None,
                auto_match_status=p.auto_match_status,
                video_count=vid_counts.get(str(p.product_id), 0),
                confirmed_count=confirmed_by_tp.get(p.id, 0),
                matches=matches_by_tp.get(p.id, []),
                updated_at=p.updated_at,
            )
        )
    total_pages = math.ceil(total / page_size) if total > 0 else 0
    return MatchingTableResponse(
        items=rows,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


@router.post("/products/{product_id}/refresh-media", response_model=RefreshProductMediaResponse)
async def refresh_product_media(
    product_id: str,
    body: RefreshProductMediaRequest | None = None,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
) -> RefreshProductMediaResponse:
    """Refresh a TikTok product's real 800x800 images from 1 linked source video (0 bytes on VPS)."""
    req = body or RefreshProductMediaRequest()
    return await _refresh_product_media_from_source_video(
        session,
        user,
        product_id,
        crawler=crawler,
        target_machine_id=req.target_machine_id,
    )


@router.post("/search", response_model=MatchingSearchResponse)
async def search_matching_products(
    body: MatchingSearchRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    matcher: MatcherEngine = Depends(get_matcher_dep),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
) -> MatchingSearchResponse:
    """Workflow-bound Shopee product search (Group 4 SEARCH_H2 + Pillow crop + 20-min `redis-cache`)."""
    account = await _resolve_shopee_account(session, user, body.account_id)

    tp: TiktokProduct | None = None
    vid: TiktokVideo | None = None
    crop_dict = body.crop_box.model_dump() if body.crop_box is not None else None
    eff_mode: Literal["hybrid", "image", "text"] = body.mode
    eff_limit = body.limit
    tp_ref = (body.tiktok_product_id or body.product_id or "").strip()
    vid_ref = (body.video_id or "").strip()

    async with with_tenant_tx(session, user.id):
        if "mode" not in body.model_fields_set or "limit" not in body.model_fields_set:
            s_rows = (
                await session.execute(
                    select(UserSetting).where(
                        UserSetting.user_id == user.id,
                        UserSetting.key.in_(("matching.default_mode", "shopee.search_result_limit")),
                    )
                )
            ).scalars().all()
            kv = {r.key: r.value_json for r in s_rows}
            if "mode" not in body.model_fields_set and isinstance(kv.get("matching.default_mode"), str):
                cand_mode = str(kv["matching.default_mode"]).strip().lower()
                if cand_mode in ("hybrid", "image", "text"):
                    eff_mode = cast(Literal["hybrid", "image", "text"], cand_mode)
            if "limit" not in body.model_fields_set and kv.get("shopee.search_result_limit") is not None:
                with contextlib.suppress(TypeError, ValueError):
                    eff_limit = max(1, min(50, int(kv["shopee.search_result_limit"])))

        if tp_ref:
            tp = await _find_tiktok_product(session, user.id, tp_ref)
            if tp is None:
                raise AppError(
                    status_code=404,
                    code=ErrorCode.NOT_FOUND,
                    message="Không tìm thấy sản phẩm TikTok thuộc không gian làm việc của bạn.",
                )
            tp.selected_image_index = body.image_index
            if crop_dict is not None:
                tp.crop_box_json = crop_dict
            tp.updated_at = datetime.now(UTC)
            await session.flush()
        elif vid_ref:
            vid = (
                await session.execute(
                    select(TiktokVideo).where(
                        TiktokVideo.user_id == user.id,
                        TiktokVideo.video_id == vid_ref,
                    )
                )
            ).scalar_one_or_none()
            if vid is None:
                raise AppError(
                    status_code=404,
                    code=ErrorCode.NOT_FOUND,
                    message="Không tìm thấy video TikTok thuộc không gian làm việc của bạn.",
                )
    await session.commit()

    keyword = body.keyword.strip() or (
        tp.title if tp is not None else (vid.description if vid is not None else "")
    )
    image_url = ""
    if tp is not None:
        clean_cover, clean_images = _clean_product_images(tp.images_json, tp.cover_url)
        image_url = _pick_image_at_index(clean_images, clean_cover, body.image_index)
    elif vid is not None:
        image_url = (vid.cover_url or "").strip()

    # M4: Pre-flight 1-time auto-rescue if product image is empty or legacy fake cart icon
    did_media_rescue = False
    if (
        eff_mode in ("hybrid", "image")
        and tp is not None
        and _needs_image_rescue(image_url)
    ):
        did_media_rescue = True
        with contextlib.suppress(AppError):
            refreshed = await _refresh_product_media_from_source_video(
                session,
                user,
                tp.product_id,
                crawler=crawler,
                target_machine_id=body.target_machine_id,
            )
            rescued_url = _pick_image_at_index(refreshed.images, refreshed.cover_url, body.image_index)
            if rescued_url:
                image_url = rescued_url

    if not keyword and not (eff_mode in ("hybrid", "image") and image_url):
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message="Sản phẩm/video chưa có từ khóa hoặc ảnh hợp lệ để tìm kiếm trên Shopee.",
        )

    try:
        result = await matcher.search_and_rank(
            session,
            user,
            account,
            mode=eff_mode,
            keyword=keyword,
            image_url=image_url,
            image_bytes=None,
            image_index=body.image_index,
            crop_box=crop_dict,
            limit=eff_limit,
            tiktok_product=tp,
            target_machine_id=body.target_machine_id,
        )
    except AppError as exc:
        # M4: 1-time auto-rescue when shop deleted/changed product image (HTTP 401/403/404/410)
        if (
            not did_media_rescue
            and eff_mode in ("hybrid", "image")
            and tp is not None
            and is_image_fetch_recoverable_error(exc)
        ):
            refreshed = await _refresh_product_media_from_source_video(
                session,
                user,
                tp.product_id,
                crawler=crawler,
                target_machine_id=body.target_machine_id,
            )
            rescued_url = _pick_image_at_index(refreshed.images, refreshed.cover_url, body.image_index)
            if not rescued_url or _needs_image_rescue(rescued_url):
                raise
            result = await matcher.search_and_rank(
                session,
                user,
                account,
                mode=eff_mode,
                keyword=keyword,
                image_url=rescued_url,
                image_bytes=None,
                image_index=body.image_index,
                crop_box=crop_dict,
                limit=eff_limit,
                tiktok_product=tp,
                target_machine_id=body.target_machine_id,
            )
        else:
            raise

    cands_out = [
        MatchedShopeeItem(
            item_id=str(c.item_id),
            shop_id=str(c.shop_id),
            external_id=str(c.external_id),
            title=c.title,
            shop_name=c.shop_name,
            is_mall=c.is_mall,
            price_vnd=c.price_vnd,
            sold_count=c.sold_count,
            rating_star=c.rating_star,
            comm_rate=c.comm_rate,
            offer_link=c.offer_link,
            image_url=c.image_url,
            images=list(c.images) if c.images else ([c.image_url] if c.image_url else []),
            confidence=c.confidence,
            image_score=c.image_score,
            text_score=c.text_score,
            status="REVIEW",
            source=c.source,
        )
        for c in result.candidates
    ]
    return MatchingSearchResponse(
        product_id=str(tp.product_id) if tp is not None else (tp_ref or None),
        mode=eff_mode,
        cached=result.cached,
        requests_made=result.requests_made,
        cropped_width=result.cropped_size[0] if result.cropped_size else None,
        cropped_height=result.cropped_size[1] if result.cropped_size else None,
        candidates=cands_out,
    )


@router.post("/detect-boxes", response_model=DetectImageBoxesResponse)
async def detect_image_boxes(
    body: DetectImageBoxesRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    matcher: MatcherEngine = Depends(get_matcher_dep),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
) -> DetectImageBoxesResponse:
    """Workflow-bound bounding box detection via Shopee `get_image_bounding_box` with 20-min redis-cache."""
    resolved_url = ""
    tp: TiktokProduct | None = None
    did_media_rescue = False
    tp_ref = (body.tiktok_product_id or "").strip()
    vid_ref = (body.video_id or "").strip()

    async with with_tenant_tx(session, user.id):
        if tp_ref:
            tp = await _find_tiktok_product(session, user.id, tp_ref)
            if tp is None:
                raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy sản phẩm TikTok.")
            clean_cover, clean_images = _clean_product_images(tp.images_json, tp.cover_url)
            resolved_url = _pick_image_at_index(clean_images, clean_cover, body.image_index)
        elif vid_ref:
            vid = (
                await session.execute(
                    select(TiktokVideo).where(
                        TiktokVideo.user_id == user.id,
                        TiktokVideo.video_id == vid_ref,
                    )
                )
            ).scalar_one_or_none()
            if vid is None:
                raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy video TikTok.")
            resolved_url = (vid.cover_url or "").strip()

    if tp is not None and _needs_image_rescue(resolved_url):
        did_media_rescue = True
        with contextlib.suppress(AppError):
            refreshed = await _refresh_product_media_from_source_video(
                session,
                user,
                tp.product_id,
                crawler=crawler,
                target_machine_id=body.target_machine_id,
            )
            resolved_url = _pick_image_at_index(refreshed.images, refreshed.cover_url, body.image_index)

    if not resolved_url:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message="Sản phẩm hoặc video TikTok này chưa có ảnh hợp lệ để nhận diện vật thể.",
        )

    url_hash = hashlib.sha256(resolved_url.encode("utf-8")).hexdigest()
    cache_key = get_settings().prefixed_key(f"img_boxes:{url_hash}")
    rc = get_redis_cache()
    cached_raw = await rc.get(cache_key)
    if isinstance(cached_raw, str) and cached_raw:
        with contextlib.suppress(Exception):
            cached_obj = json.loads(cached_raw)
            if isinstance(cached_obj, dict) and isinstance(cached_obj.get("boxes"), list):
                return DetectImageBoxesResponse(
                    image_url=str(cached_obj.get("image_url") or resolved_url),
                    img_w=int(cached_obj.get("img_w") or 1),
                    img_h=int(cached_obj.get("img_h") or 1),
                    cached=True,
                    boxes=[DetectedBoundingBox(**b) for b in cached_obj["boxes"] if isinstance(b, dict)],
                )

    async with with_tenant_tx(session, user.id):
        account = await _resolve_shopee_account(session, user, body.account_id)

    try:
        image_bytes = await matcher.fetch_image_from_url(
            user,
            account,
            resolved_url,
            target_machine_id=body.target_machine_id,
        )
    except AppError as exc:
        if not did_media_rescue and tp is not None and is_image_fetch_recoverable_error(exc):
            refreshed = await _refresh_product_media_from_source_video(
                session,
                user,
                tp.product_id,
                crawler=crawler,
                target_machine_id=body.target_machine_id,
            )
            rescued_url = _pick_image_at_index(refreshed.images, refreshed.cover_url, body.image_index)
            if not rescued_url or _needs_image_rescue(rescued_url):
                raise
            resolved_url = rescued_url
            url_hash = hashlib.sha256(resolved_url.encode("utf-8")).hexdigest()
            cache_key = get_settings().prefixed_key(f"img_boxes:{url_hash}")
            image_bytes = await matcher.fetch_image_from_url(
                user,
                account,
                resolved_url,
                target_machine_id=body.target_machine_id,
            )
        else:
            raise

    def _decode_to_jpeg(raw_img: bytes) -> tuple[int, int, bytes]:
        with Image.open(io.BytesIO(raw_img)) as img:
            w, h = img.size
            rgb_buf = io.BytesIO()
            img.convert("RGB").save(rgb_buf, format="JPEG", quality=90)
            return w, h, rgb_buf.getvalue()

    try:
        img_w, img_h, jpeg_bytes = await asyncio.to_thread(_decode_to_jpeg, image_bytes)
    except Exception as exc:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message=f"Không thể đọc kích thước ảnh đầu vào: {exc}",
        ) from exc

    raw_boxes = await matcher.detect_image_bounding_box(
        session,
        user,
        account,
        jpeg_bytes,
        target_machine_id=body.target_machine_id,
    )
    normalized = normalize_detected_boxes(raw_boxes, img_w, img_h)
    boxes_out = [DetectedBoundingBox(**b) for b in normalized]

    cache_payload = {
        "image_url": resolved_url,
        "img_w": int(img_w),
        "img_h": int(img_h),
        "boxes": [b.model_dump() for b in boxes_out],
    }
    await rc.set(cache_key, json.dumps(cache_payload, ensure_ascii=False), ex=MATCH_CACHE_TTL_SEC)

    return DetectImageBoxesResponse(
        image_url=resolved_url,
        img_w=int(img_w),
        img_h=int(img_h),
        cached=False,
        boxes=boxes_out,
    )


@router.get("/shopee-item/{shop_id}/{item_id}/images", response_model=ShopeeItemImagesResponse)
async def get_shopee_item_images(
    shop_id: str,
    item_id: str,
    account_id: str | None = Query(default=None),
    target_machine_id: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    matcher: MatcherEngine = Depends(get_matcher_dep),
) -> ShopeeItemImagesResponse:
    """Lazy-fetch up to 8 Shopee product images (DB -> 20m redis-cache -> pure-Python PDP `if-none-match-`, 0 Qiling)."""
    clean_shop = shop_id.strip()
    clean_item = item_id.strip()
    if not clean_shop or not clean_item:
        raise AppError(status_code=422, code=ErrorCode.VALIDATION_ERROR, message="Thiếu shop_id hoặc item_id.")

    db_images: list[str] = []
    db_sp_id: uuid.UUID | None = None
    async with with_tenant_tx(session, user.id):
        sp = (
            await session.execute(
                select(ShopeeProduct).where(
                    ShopeeProduct.user_id == user.id,
                    ShopeeProduct.shop_id == clean_shop,
                    ShopeeProduct.item_id == clean_item,
                )
            )
        ).scalar_one_or_none()
        if sp is None:
            raise AppError(
                status_code=403,
                code=ErrorCode.FORBIDDEN,
                message="Sản phẩm Shopee này chưa có trong kho ghép của tài khoản bạn.",
                details={"shop_id": clean_shop, "item_id": clean_item},
            )
        db_sp_id = sp.id
        raw_imgs = sp.images_json if isinstance(sp.images_json, list) else []
        db_images = extract_shopee_images({"images": raw_imgs}, primary_url=sp.image_url)

    if len(db_images) >= 2:
        return ShopeeItemImagesResponse(shop_id=clean_shop, item_id=clean_item, images=db_images, source="db")

    settings = get_settings()
    cache_key = settings.prefixed_key(f"shopee_pdp_imgs:{clean_shop}:{clean_item}")
    rc = get_redis_cache()
    cached_raw = await rc.get(cache_key)
    if isinstance(cached_raw, str) and cached_raw:
        with contextlib.suppress(Exception):
            cached_imgs = json.loads(cached_raw)
            if isinstance(cached_imgs, list) and cached_imgs:
                norm_cached = extract_shopee_images({"images": cached_imgs})
                if norm_cached:
                    if db_sp_id is not None and len(norm_cached) > len(db_images):
                        async with with_tenant_tx(session, user.id):
                            sp_upd = await session.get(ShopeeProduct, db_sp_id)
                            if sp_upd is not None:
                                sp_upd.images_json = norm_cached
                                sp_upd.updated_at = datetime.now(UTC)
                                await session.flush()
                        await session.commit()
                    return ShopeeItemImagesResponse(
                        shop_id=clean_shop,
                        item_id=clean_item,
                        images=norm_cached,
                        source="cache",
                    )

    # Wave 8 Pillar 1: Live PDP uses pure-Python MD5 (0 Qiling, 0 daily_api_units_limit deduction)
    # guarded by lightweight Redis rate-limit (30 live req/min/user) + telemetry counter.
    redis_q = get_redis_queue(settings)
    rl_res = await check_rate_limit(
        key=f"pdp_live:{user.id}",
        limit=30,
        window_seconds=60,
        redis_client=redis_q,
        settings=settings,
    )
    if not rl_res.allowed:
        await record_abuse_event(user.id, "replay_or_rl", settings=settings)
        raise AppError(
            status_code=429,
            code=ErrorCode.RATE_LIMIT_EXCEEDED,
            message="Bạn soi ảnh Shopee trực tiếp quá nhanh (tối đa 30 lượt/phút). Vui lòng thử lại sau.",
            details={"limit": rl_res.limit, "retry_after_sec": rl_res.retry_after_sec},
        )
    with contextlib.suppress(Exception):
        stat_key = settings.prefixed_key(f"pdp_live_stats:{user.id}:{vn_today().isoformat()}")
        cnt = int(await redis_q.incr(stat_key))
        if cnt == 1:
            await redis_q.expire(stat_key, 48 * 3600)

    account: ShopeeAccount | None = None
    with contextlib.suppress(AppError):
        async with with_tenant_tx(session, user.id):
            account = await _resolve_shopee_account(session, user, account_id)

    pdp_images = await matcher.fetch_shopee_pdp_images(
        user,
        account,
        shop_id=clean_shop,
        item_id=clean_item,
        target_machine_id=target_machine_id,
    )
    final_images = pdp_images if pdp_images else db_images

    if pdp_images:
        await rc.set(cache_key, json.dumps(pdp_images, ensure_ascii=False), ex=MATCH_CACHE_TTL_SEC)
        if db_sp_id is not None:
            async with with_tenant_tx(session, user.id):
                sp_upd = await session.get(ShopeeProduct, db_sp_id)
                if sp_upd is not None:
                    sp_upd.images_json = pdp_images
                    if not sp_upd.image_url and pdp_images:
                        sp_upd.image_url = pdp_images[0]
                    sp_upd.updated_at = datetime.now(UTC)
                    await session.flush()
            await session.commit()

    return ShopeeItemImagesResponse(
        shop_id=clean_shop,
        item_id=clean_item,
        images=final_images,
        source="pdp" if pdp_images else "db",
    )


@router.post("/bulk-auto", response_model=BulkAutoMatchStatusResponse)
async def bulk_auto_match(
    body: BulkAutoMatchRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    matcher: MatcherEngine = Depends(get_matcher_dep),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
    realtime: RealtimeHub = Depends(get_realtime_dep),
) -> BulkAutoMatchStatusResponse:
    """Method A bulk search: reuse always-on product memory or find & rank Shopee candidates for 1-click user review."""
    account = await _resolve_shopee_account(session, user, body.account_id)

    eff_mode: Literal["hybrid", "image", "text"] = body.mode
    eff_limit = 30
    match_conc = 2
    async with with_tenant_tx(session, user.id):
        s_rows = (
            await session.execute(
                select(UserSetting).where(
                    UserSetting.user_id == user.id,
                    UserSetting.key.in_(
                        (
                            "matching.default_mode",
                            "matching.max_concurrency",
                            "shopee.search_result_limit",
                        )
                    ),
                )
            )
        ).scalars().all()
        kv = {r.key: r.value_json for r in s_rows}
        if "mode" not in body.model_fields_set and isinstance(kv.get("matching.default_mode"), str):
            cand_mode = str(kv["matching.default_mode"]).strip().lower()
            if cand_mode in ("hybrid", "image", "text"):
                eff_mode = cast(Literal["hybrid", "image", "text"], cand_mode)

        raw_conc = kv.get("matching.max_concurrency")
        if raw_conc is not None and not isinstance(raw_conc, bool):
            with contextlib.suppress(TypeError, ValueError):
                match_conc = max(1, min(4, int(raw_conc)))

        raw_lim = kv.get("shopee.search_result_limit")
        if raw_lim is not None and not isinstance(raw_lim, bool):
            with contextlib.suppress(TypeError, ValueError):
                eff_limit = max(5, min(50, int(raw_lim)))

        stmt = select(TiktokProduct).where(TiktokProduct.user_id == user.id)
        if body.product_ids:
            stmt = stmt.where(TiktokProduct.product_id.in_(body.product_ids))
        else:
            stmt = stmt.where(TiktokProduct.auto_match_status == "PENDING").limit(50)
        targets = list((await session.execute(stmt)).scalars().all())
    await session.commit()

    async def _process_one(work_session: AsyncSession, target_id: uuid.UUID) -> tuple[int, int, int]:
        """Returns `(reused_confirmed, review_needed, error_inc)` for a single TikTok product."""
        try:
            async with with_tenant_tx(work_session, user.id):
                tp = await work_session.get(TiktokProduct, target_id)
                if tp is None or tp.user_id != user.id:
                    return 0, 0, 0
                # Always-on product matching memory: if already confirmed across any channel/video, mark MATCHED immediately.
                confirmed_now = int(
                    (
                        await work_session.execute(
                            select(func.count(ProductMatch.id)).where(
                                ProductMatch.user_id == user.id,
                                ProductMatch.tiktok_product_id == tp.id,
                                ProductMatch.status == "CONFIRMED",
                            )
                        )
                    ).scalar_one()
                    or 0
                )
                if confirmed_now > 0:
                    tp.auto_match_status = "MATCHED"
                    tp.updated_at = datetime.now(UTC)
                    await work_session.flush()
                    reused = True
                else:
                    reused = False
            await work_session.commit()
            if reused:
                return 1, 0, 0

            kw = (tp.title or tp.anchor_keyword or "").strip()
            clean_cover, clean_imgs = _clean_product_images(tp.images_json, tp.cover_url)
            tp_image_url = _pick_image_at_index(clean_imgs, clean_cover, 0)
            did_rescue = False
            if eff_mode in ("hybrid", "image") and _needs_image_rescue(tp_image_url):
                did_rescue = True
                with contextlib.suppress(AppError):
                    refreshed = await _refresh_product_media_from_source_video(
                        work_session,
                        user,
                        tp.product_id,
                        crawler=crawler,
                        target_machine_id=body.target_machine_id,
                    )
                    rescued = _pick_image_at_index(refreshed.images, refreshed.cover_url, 0)
                    if rescued:
                        tp_image_url = rescued
            if not kw and not (eff_mode in ("hybrid", "image") and tp_image_url):
                return 0, 0, 0

            try:
                res = await matcher.search_and_rank(
                    work_session,
                    user,
                    account,
                    mode=eff_mode,
                    keyword=kw,
                    image_url=tp_image_url if eff_mode in ("hybrid", "image") else "",
                    limit=eff_limit,
                    tiktok_product=tp,
                    target_machine_id=body.target_machine_id,
                )
            except AppError as exc:
                if (
                    not did_rescue
                    and eff_mode in ("hybrid", "image")
                    and is_image_fetch_recoverable_error(exc)
                ):
                    refreshed = await _refresh_product_media_from_source_video(
                        work_session,
                        user,
                        tp.product_id,
                        crawler=crawler,
                        target_machine_id=body.target_machine_id,
                    )
                    rescued = _pick_image_at_index(refreshed.images, refreshed.cover_url, 0)
                    if not rescued or _needs_image_rescue(rescued):
                        raise
                    res = await matcher.search_and_rank(
                        work_session,
                        user,
                        account,
                        mode=eff_mode,
                        keyword=kw,
                        image_url=rescued,
                        limit=eff_limit,
                        tiktok_product=tp,
                        target_machine_id=body.target_machine_id,
                    )
                else:
                    raise

            # Best-effort enrich commission for top image candidates lacking comm_rate so user can compare quickly.
            missing_comm_pairs = [
                (c.item_id, c.shop_id)
                for c in res.candidates[:10]
                if c.comm_rate <= 0 and c.item_id.isdigit() and c.shop_id.isdigit()
            ]
            if missing_comm_pairs:
                with contextlib.suppress(Exception):
                    await matcher.refresh_commissions(
                        work_session,
                        user,
                        account,
                        missing_comm_pairs,
                        target_machine_id=body.target_machine_id,
                    )

            # Method A: NEVER blind auto-confirm by rank position. Always move candidates to REVIEW for fast user verification.
            async with with_tenant_tx(work_session, user.id):
                db_tp = await work_session.get(TiktokProduct, tp.id)
                if db_tp is not None:
                    db_tp.auto_match_status = "REVIEW"
                    db_tp.updated_at = datetime.now(UTC)
                    await work_session.flush()
            await work_session.commit()
            return 0, 1, 0
        except Exception:
            if work_session.in_transaction():
                with contextlib.suppress(Exception):
                    await work_session.rollback()
            return 0, 0, 1

    uid = user.id
    target_ids = [tp.id for tp in targets]
    total_targets = len(target_ids)
    rc = get_redis_cache()
    key = get_settings().prefixed_key(f"match_bulk:{uid}")

    done_counter = 0
    outcomes: list[tuple[int, int, int]] = []
    batch_finished = False

    async with track_task(
        uid,
        task_id="matching_batch",
        kind="matching",
        label="Ghép sản phẩm tự động",
        detail=f"Đang tìm ghép tự động {total_targets} sản phẩm Shopee...",
        initial_progress=5,
        timeout_sec=900,
        enabled=total_targets > 0,
        realtime=realtime,
    ) as match_task:
        try:
            if total_targets > 0:
                start_payload = BulkAutoMatchStatusResponse(
                    running=True,
                    total=total_targets,
                    processed=0,
                    auto_confirmed=0,
                    review_needed=0,
                    errors=0,
                    updated_at=datetime.now(UTC).isoformat(),
                )
                await rc.set(key, start_payload.model_dump_json(), ex=3600)
                await realtime.emit(
                    uid,
                    "matching.updated",
                    {
                        **start_payload.model_dump(),
                        "status": "RUNNING",
                        "progress": 5,
                        "message": f"Đang tìm ghép tự động {total_targets} sản phẩm Shopee...",
                    },
                )

            async def _track_progress(tid: uuid.UUID, work_session: AsyncSession) -> tuple[int, int, int]:
                nonlocal done_counter
                res_tuple = await _process_one(work_session, tid)
                done_counter += 1
                if total_targets > 1 and done_counter < total_targets:
                    pct = max(10, min(95, int((done_counter / total_targets) * 100)))
                    prog_msg = f"Đang tìm ghép sản phẩm ({done_counter}/{total_targets})..."
                    await match_task.update(progress=pct, detail=prog_msg)
                    await realtime.emit(
                        uid,
                        "matching.updated",
                        {
                            "running": True,
                            "status": "RUNNING",
                            "total": total_targets,
                            "processed": done_counter,
                            "progress": pct,
                            "message": prog_msg,
                            "updated_at": datetime.now(UTC).isoformat(),
                        },
                    )
                return res_tuple

            if len(target_ids) <= 1 or match_conc <= 1:
                outcomes = [await _track_progress(tid, session) for tid in target_ids]
            else:
                sem = asyncio.Semaphore(match_conc)
                factory = get_session_factory()

                async def _worker(tid: uuid.UUID) -> tuple[int, int, int]:
                    async with sem, factory() as worker_session:
                        return await _track_progress(tid, worker_session)

                outcomes = list(await asyncio.gather(*(_worker(tid) for tid in target_ids)))

            processed = len(outcomes)
            auto_confirmed = sum(o[0] for o in outcomes)
            review_needed = sum(o[1] for o in outcomes)
            errors = sum(o[2] for o in outcomes)

            summary_msg = (
                f"Tìm ghép tự động {processed} sản phẩm: "
                f"{auto_confirmed} tự khớp, {review_needed} chờ duyệt, {errors} lỗi."
            )
            status_payload = BulkAutoMatchStatusResponse(
                running=False,
                total=len(targets),
                processed=processed,
                auto_confirmed=auto_confirmed,
                review_needed=review_needed,
                errors=errors,
                updated_at=datetime.now(UTC).isoformat(),
            )
            await rc.set(key, status_payload.model_dump_json(), ex=3600)
            batch_finished = True
            if total_targets > 0:
                is_all_failed = errors > 0 and auto_confirmed == 0 and review_needed == 0
                if is_all_failed:
                    await match_task.fail(summary_msg)
                else:
                    await match_task.complete(summary_msg)
                await realtime.emit(
                    uid,
                    "matching.updated",
                    {
                        **status_payload.model_dump(),
                        "status": "FAILED" if is_all_failed else "COMPLETED",
                        "progress": 100,
                        "message": summary_msg,
                    },
                )
                lvl = "SUCCESS" if errors == 0 else ("ERROR" if is_all_failed else "WARNING")
                await log_activity(
                    uid,
                    area="matching",
                    level=lvl,
                    action_status="MATCHED" if lvl != "ERROR" else "FAILED",
                    message=summary_msg,
                    realtime=realtime,
                )
            return status_payload
        finally:
            if not batch_finished and total_targets > 0:
                with contextlib.suppress(Exception):
                    aborted_payload = BulkAutoMatchStatusResponse(
                        running=False,
                        total=total_targets,
                        processed=done_counter,
                        auto_confirmed=0,
                        review_needed=0,
                        errors=max(1, total_targets - done_counter),
                        updated_at=datetime.now(UTC).isoformat(),
                    )
                    await rc.set(key, aborted_payload.model_dump_json(), ex=3600)


@router.get("/bulk-status", response_model=BulkAutoMatchStatusResponse)
async def get_bulk_auto_status(
    user: User = Depends(get_current_user),
) -> BulkAutoMatchStatusResponse:
    rc = get_redis_cache()
    key = get_settings().prefixed_key(f"match_bulk:{user.id}")
    raw = await rc.get(key)
    if isinstance(raw, str) and raw:
        try:
            return BulkAutoMatchStatusResponse(**json.loads(raw))
        except Exception:
            pass
    return BulkAutoMatchStatusResponse()


@router.post("/refresh-commissions", response_model=RefreshCommissionsResponse)
async def refresh_commissions(
    body: RefreshCommissionsRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    matcher: MatcherEngine = Depends(get_matcher_dep),
) -> RefreshCommissionsResponse:
    """Workflow-bound batch refresh commissions (only for `(shop_id, item_id)` in user's `shopee_products`)."""
    pairs = [(it.item_id.strip(), it.shop_id.strip()) for it in body.items]
    requested_pairs = {(sid, iid) for iid, sid in pairs if iid and sid}

    async with with_tenant_tx(session, user.id):
        owned_rows = (
            await session.execute(
                select(ShopeeProduct.shop_id, ShopeeProduct.item_id).where(
                    ShopeeProduct.user_id == user.id,
                    tuple_(ShopeeProduct.shop_id, ShopeeProduct.item_id).in_(list(requested_pairs)),
                )
            )
        ).all()
        owned_pairs = {(str(row[0]), str(row[1])) for row in owned_rows}
    await session.commit()

    unauthorized = sorted(f"{sid}:{iid}" for (sid, iid) in (requested_pairs - owned_pairs))
    if unauthorized or not owned_pairs:
        raise AppError(
            status_code=403,
            code=ErrorCode.FORBIDDEN,
            message="Chỉ được làm mới hoa hồng cho các sản phẩm Shopee đã có trong kho của tài khoản bạn.",
            details={"unauthorized_items": unauthorized[:20]},
        )

    account = await _resolve_shopee_account(session, user, body.account_id)
    uid = user.id
    acc_name = account.name
    comm_task_id = f"refresh_comm_{len(pairs)}"
    async with track_task(
        uid,
        task_id=comm_task_id,
        kind="matching",
        label=f"Cập nhật hoa hồng ({len(pairs)} SP)",
        detail=f"Đang tra cứu tỷ lệ hoa hồng mới nhất cho {len(pairs)} sản phẩm...",
        initial_progress=40,
        timeout_sec=300,
        enabled=len(pairs) >= 5,
    ) as comm_task:
        try:
            updated = await matcher.refresh_commissions(
                session,
                user,
                account,
                pairs,
                target_machine_id=body.target_machine_id,
            )
        except Exception as exc:
            err_msg = exc.message if isinstance(exc, AppError) else str(exc)
            await comm_task.fail(f"Cập nhật hoa hồng thất bại: {err_msg[:200]}")
            await log_activity(
                uid,
                area="matching",
                level="ERROR",
                action_status="FAILED",
                message=f"Làm mới hoa hồng cho {len(pairs)} sản phẩm thất bại: {err_msg[:250]}",
                account_name=acc_name,
            )
            raise
        entries = [RefreshedCommissionEntry(**row) for row in updated]
        done_comm_msg = f"Đã cập nhật hoa hồng cho {len(entries)}/{len(pairs)} sản phẩm."
        await comm_task.complete(done_comm_msg)
        if len(pairs) >= 5:
            await log_activity(
                uid,
                area="matching",
                level="SUCCESS",
                action_status="SYNCED",
                message=f"Đã làm mới hoa hồng cho {len(entries)}/{len(pairs)} sản phẩm Shopee.",
                account_name=acc_name,
            )
    return RefreshCommissionsResponse(updated_count=len(entries), items=entries)


@router.post("/confirm", response_model=MatchActionResponse)
async def confirm_match(
    body: ConfirmMatchRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    realtime: RealtimeHub = Depends(get_realtime_dep),
    tunnel: TunnelHubProtocol = Depends(get_tunnel_dep),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
    auto_prepare: AutoPrepareManager = Depends(get_auto_prepare_dep),
) -> MatchActionResponse:
    mid = _parse_uuid(body.match_id, "match_id")
    async with with_tenant_tx(session, user.id):
        pm = (
            await session.execute(
                select(ProductMatch).where(ProductMatch.id == mid, ProductMatch.user_id == user.id)
            )
        ).scalar_one_or_none()
        if pm is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy cặp ghép sản phẩm.")

        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('plan_cap:confirm_match:' || :uid || ':' || :tpid, 0))"),
            {"uid": str(user.id), "tpid": str(pm.tiktok_product_id)},
        )

        confirmed_count = int(
            (
                await session.execute(
                    select(func.count(ProductMatch.id)).where(
                        ProductMatch.user_id == user.id,
                        ProductMatch.tiktok_product_id == pm.tiktok_product_id,
                        ProductMatch.status == "CONFIRMED",
                    )
                )
            ).scalar_one()
            or 0
        )

        if pm.status != "CONFIRMED" and confirmed_count >= MAX_CONFIRMED_MATCHES:
            # Persist audit in an independent short session so raising 409 never rolls back MatchAudit!
            audit_factory = get_session_factory()
            async with audit_factory() as audit_session, with_tenant_tx(audit_session, user.id):
                audit_session.add(
                    MatchAudit(
                        user_id=user.id,
                        tiktok_product_id=pm.tiktok_product_id,
                        shopee_product_id=pm.shopee_product_id,
                        action="CONFIRM_BLOCKED_MAX_5",
                        old_status=pm.status,
                        new_status=pm.status,
                        meta_json={"max_matches": MAX_CONFIRMED_MATCHES, "current_confirmed": confirmed_count},
                    )
                )
            await log_activity(
                user.id,
                area="matching",
                level="WARNING",
                action_status="MATCH_BLOCKED",
                message=f"Bị chặn duyệt sản phẩm: mỗi sản phẩm TikTok chỉ được khóa tối đa {MAX_CONFIRMED_MATCHES} sản phẩm Shopee.",
                response_code=409,
                realtime=realtime,
            )
            raise AppError(
                status_code=409,
                code=MATCH_LIMIT_ERROR_CODE,
                message=f"Mỗi sản phẩm TikTok chỉ được khóa tối đa {MAX_CONFIRMED_MATCHES} sản phẩm Shopee.",
                details={
                    "max_matches": MAX_CONFIRMED_MATCHES,
                    "current_confirmed": confirmed_count,
                    "tiktok_product_id": str(pm.tiktok_product_id),
                },
            )

        old_status = pm.status
        pm.status = "CONFIRMED"
        pm.updated_at = datetime.now(UTC)
        if old_status != "CONFIRMED":
            confirmed_count += 1
        session.add(
            MatchAudit(
                user_id=user.id,
                tiktok_product_id=pm.tiktok_product_id,
                shopee_product_id=pm.shopee_product_id,
                action="CONFIRM",
                old_status=old_status,
                new_status="CONFIRMED",
                meta_json={},
            )
        )
        confirmed_tp_id = pm.tiktok_product_id
        await session.flush()
    await session.commit()
    await realtime.emit(user.id, "matching.updated", {"match_id": str(mid), "status": "CONFIRMED", "silent_tray": True})
    with contextlib.suppress(Exception):
        await auto_prepare.schedule_for_confirmed_products(
            user=user,
            tiktok_product_uuids=[confirmed_tp_id],
            tunnel=tunnel,
            realtime=realtime,
            crawler=crawler,
        )
    return MatchActionResponse(updated=1, confirmed_count=confirmed_count, match_ids=[str(mid)])


@router.post("/bulk-confirm", response_model=MatchActionResponse)
async def bulk_confirm_matches(
    body: BulkConfirmMatchesRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    realtime: RealtimeHub = Depends(get_realtime_dep),
    tunnel: TunnelHubProtocol = Depends(get_tunnel_dep),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
    auto_prepare: AutoPrepareManager = Depends(get_auto_prepare_dep),
) -> MatchActionResponse:
    mids = [_parse_uuid(m, "match_id") for m in body.match_ids]
    confirmed_ids: list[str] = []
    confirmed_tp_uuids: list[uuid.UUID] = []
    async with with_tenant_tx(session, user.id):
        rows = list(
            (
                await session.execute(
                    select(ProductMatch).where(
                        ProductMatch.user_id == user.id,
                        ProductMatch.id.in_(mids),
                    )
                )
            )
            .scalars()
            .all()
        )
        # Lock per (user_id, tiktok_product_id) in deterministic sorted order to prevent MAX_CONFIRMED_MATCHES races & deadlocks
        for tpid in sorted({str(pm.tiktok_product_id) for pm in rows}):
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended('plan_cap:confirm_match:' || :uid || ':' || :tpid, 0))"),
                {"uid": str(user.id), "tpid": tpid},
            )
        for pm in rows:
            if pm.status == "CONFIRMED":
                confirmed_ids.append(str(pm.id))
                confirmed_tp_uuids.append(pm.tiktok_product_id)
                continue
            current_confirmed = int(
                (
                    await session.execute(
                        select(func.count(ProductMatch.id)).where(
                            ProductMatch.user_id == user.id,
                            ProductMatch.tiktok_product_id == pm.tiktok_product_id,
                            ProductMatch.status == "CONFIRMED",
                        )
                    )
                ).scalar_one()
                or 0
            )
            if current_confirmed >= MAX_CONFIRMED_MATCHES:
                raise AppError(
                    status_code=409,
                    code=MATCH_LIMIT_ERROR_CODE,
                    message=f"Mỗi sản phẩm TikTok chỉ được khóa tối đa {MAX_CONFIRMED_MATCHES} sản phẩm Shopee.",
                    details={
                        "max_matches": MAX_CONFIRMED_MATCHES,
                        "current_confirmed": current_confirmed,
                        "tiktok_product_id": str(pm.tiktok_product_id),
                    },
                )
            old_st = pm.status
            pm.status = "CONFIRMED"
            pm.updated_at = datetime.now(UTC)
            session.add(
                MatchAudit(
                    user_id=user.id,
                    tiktok_product_id=pm.tiktok_product_id,
                    shopee_product_id=pm.shopee_product_id,
                    action="BULK_CONFIRM",
                    old_status=old_st,
                    new_status="CONFIRMED",
                    meta_json={},
                )
            )
            await session.flush()
            confirmed_ids.append(str(pm.id))
            confirmed_tp_uuids.append(pm.tiktok_product_id)
    await session.commit()
    await realtime.emit(user.id, "matching.updated", {"bulk_confirmed": len(confirmed_ids), "silent_tray": True})
    if confirmed_ids:
        await log_activity(
            user.id,
            area="matching",
            level="SUCCESS",
            action_status="MATCHED",
            message=f"Đã duyệt hàng loạt {len(confirmed_ids)} sản phẩm ghép Shopee.",
            realtime=realtime,
        )
    if confirmed_tp_uuids:
        with contextlib.suppress(Exception):
            await auto_prepare.schedule_for_confirmed_products(
                user=user,
                tiktok_product_uuids=confirmed_tp_uuids,
                tunnel=tunnel,
                realtime=realtime,
                crawler=crawler,
            )
    return MatchActionResponse(updated=len(confirmed_ids), match_ids=confirmed_ids)


@router.post("/reject", response_model=MatchActionResponse)
async def reject_matches(
    body: RejectMatchesRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    realtime: RealtimeHub = Depends(get_realtime_dep),
) -> MatchActionResponse:
    mids = [_parse_uuid(m, "match_id") for m in body.match_ids]
    rejected_ids: list[str] = []
    async with with_tenant_tx(session, user.id):
        rows = list(
            (
                await session.execute(
                    select(ProductMatch).where(
                        ProductMatch.user_id == user.id,
                        ProductMatch.id.in_(mids),
                    )
                )
            )
            .scalars()
            .all()
        )
        now = datetime.now(UTC)
        for pm in rows:
            old_st = pm.status
            pm.status = "REJECTED"
            pm.updated_at = now
            session.add(
                MatchAudit(
                    user_id=user.id,
                    tiktok_product_id=pm.tiktok_product_id,
                    shopee_product_id=pm.shopee_product_id,
                    action="REJECT",
                    old_status=old_st,
                    new_status="REJECTED",
                    meta_json={},
                )
            )
            rejected_ids.append(str(pm.id))
        await session.flush()
    await session.commit()
    await realtime.emit(user.id, "matching.updated", {"rejected": len(rejected_ids), "silent_tray": True})
    if rejected_ids:
        await log_activity(
            user.id,
            area="matching",
            level="INFO",
            action_status="UPDATED",
            message=f"Đã từ chối {len(rejected_ids)} gợi ý sản phẩm Shopee.",
            realtime=realtime,
        )
    return MatchActionResponse(updated=len(rejected_ids), match_ids=rejected_ids)


@router.post("/{product_id}/save-matches", response_model=SaveProductMatchesResponse)
@router.put("/products/{product_id}/matches", response_model=SaveProductMatchesResponse)
async def save_product_matches(
    product_id: str,
    body: SaveProductMatchesRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    realtime: RealtimeHub = Depends(get_realtime_dep),
    tunnel: TunnelHubProtocol = Depends(get_tunnel_dep),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
    auto_prepare: AutoPrepareManager = Depends(get_auto_prepare_dep),
) -> SaveProductMatchesResponse:
    """Atomically lock up to 5 Shopee products (64-bit str IDs) for a TikTok product (TC-5.2)."""
    # Deduplicate by (shop_id, item_id) while preserving order
    unique_items: list[Any] = []
    seen_ext: set[str] = set()
    for it in body.items:
        ext = f"{it.shop_id.strip()}:{it.item_id.strip()}"
        if ext not in seen_ext:
            seen_ext.add(ext)
            unique_items.append(it)

    if len(unique_items) > MAX_CONFIRMED_MATCHES:
        async with with_tenant_tx(session, user.id):
            tp_chk = await _find_tiktok_product(session, user.id, product_id)
            session.add(
                MatchAudit(
                    user_id=user.id,
                    tiktok_product_id=tp_chk.id if tp_chk else None,
                    shopee_product_id=None,
                    action="SAVE_MATCHES_BLOCKED_MAX_5",
                    old_status=None,
                    new_status=None,
                    meta_json={"requested_count": len(unique_items), "max_matches": MAX_CONFIRMED_MATCHES},
                )
            )
            await session.flush()
        await session.commit()
        await log_activity(
            user.id,
            area="matching",
            level="WARNING",
            action_status="MATCH_BLOCKED",
            message=f"Bị chặn khóa {len(unique_items)} sản phẩm: tối đa {MAX_CONFIRMED_MATCHES} sản phẩm Shopee/SP TikTok.",
            response_code=409,
            realtime=realtime,
        )
        raise AppError(
            status_code=409,
            code=MATCH_LIMIT_ERROR_CODE,
            message=f"Mỗi sản phẩm TikTok chỉ được khóa tối đa {MAX_CONFIRMED_MATCHES} sản phẩm Shopee.",
            details={
                "max_matches": MAX_CONFIRMED_MATCHES,
                "requested_count": len(unique_items),
                "product_id": product_id,
            },
        )

    now = datetime.now(UTC)
    saved_matches: list[MatchedShopeeItem] = []

    async with with_tenant_tx(session, user.id):
        tp = await _find_tiktok_product(session, user.id, product_id)
        if tp is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy sản phẩm TikTok.")

        if body.selected_image_index is not None:
            tp.selected_image_index = body.selected_image_index
        if body.crop_box is not None:
            tp.crop_box_json = body.crop_box.model_dump()
        tp.auto_match_status = "MATCHED" if unique_items else "PENDING"
        tp.updated_at = now

        # Downgrade previously CONFIRMED matches not in the new locked list to REVIEW
        keep_sp_ids: list[uuid.UUID] = []
        for it in unique_items:
            iid = it.item_id.strip()
            sid = it.shop_id.strip()
            ext = f"{sid}:{iid}"
            it_images = extract_shopee_images({"images": list(it.images)}, primary_url=it.image_url)
            base_sp_insert = pg_insert(ShopeeProduct).values(
                user_id=user.id,
                external_id=ext,
                item_id=iid,
                shop_id=sid,
                shop_name=it.shop_name,
                is_mall=it.is_mall,
                title=it.title,
                price_vnd=it.price_vnd,
                sold_count=it.sold_count,
                rating_star=Decimal(str(it.rating_star)),
                comm_rate=Decimal(str(it.comm_rate)),
                offer_link=it.offer_link or f"https://shopee.vn/product/{sid}/{iid}",
                image_url=it.image_url or (it_images[0] if it_images else ""),
                images_json=it_images[:MAX_SHOPEE_PRODUCT_IMAGES],
                updated_at=now,
            )
            sp_stmt = base_sp_insert.on_conflict_do_update(
                index_elements=["user_id", "external_id"],
                set_={
                    "title": it.title if it.title else ShopeeProduct.title,
                    "shop_name": it.shop_name if it.shop_name else ShopeeProduct.shop_name,
                    "is_mall": it.is_mall,
                    "price_vnd": it.price_vnd if it.price_vnd > 0 else ShopeeProduct.price_vnd,
                    "sold_count": it.sold_count if it.sold_count > 0 else ShopeeProduct.sold_count,
                    "rating_star": Decimal(str(it.rating_star)),
                    "comm_rate": Decimal(str(it.comm_rate)),
                    "offer_link": it.offer_link or f"https://shopee.vn/product/{sid}/{iid}",
                    "image_url": it.image_url if it.image_url else ShopeeProduct.image_url,
                    "images_json": case(
                        (
                            func.jsonb_array_length(ShopeeProduct.images_json)
                            > func.jsonb_array_length(base_sp_insert.excluded.images_json),
                            ShopeeProduct.images_json,
                        ),
                        else_=base_sp_insert.excluded.images_json,
                    ),
                    "updated_at": now,
                },
            ).returning(ShopeeProduct)
            sp = (await session.execute(sp_stmt)).scalar_one()
            keep_sp_ids.append(sp.id)

            pm = (
                await session.execute(
                    select(ProductMatch).where(
                        ProductMatch.user_id == user.id,
                        ProductMatch.tiktok_product_id == tp.id,
                        ProductMatch.shopee_product_id == sp.id,
                    )
                )
            ).scalar_one_or_none()
            if pm is None:
                pm = ProductMatch(
                    user_id=user.id,
                    tiktok_product_id=tp.id,
                    shopee_product_id=sp.id,
                    confidence=Decimal(str(it.confidence)),
                    status="CONFIRMED",
                    source="manual",
                    image_index=tp.selected_image_index,
                    crop_box_json=tp.crop_box_json,
                )
                session.add(pm)
                await session.flush()
                old_st = None
            else:
                old_st = pm.status
                pm.status = "CONFIRMED"
                pm.confidence = Decimal(str(it.confidence))
                pm.updated_at = now
                await session.flush()

            session.add(
                MatchAudit(
                    user_id=user.id,
                    tiktok_product_id=tp.id,
                    shopee_product_id=sp.id,
                    action="SAVE_MATCH",
                    old_status=old_st,
                    new_status="CONFIRMED",
                    meta_json={"item_id": iid, "shop_id": sid},
                )
            )
            saved_matches.append(_serialize_match(pm, sp))

        # Unconfirm any older CONFIRMED matches not in keep_sp_ids
        old_stmt = select(ProductMatch).where(
            ProductMatch.user_id == user.id,
            ProductMatch.tiktok_product_id == tp.id,
            ProductMatch.status == "CONFIRMED",
        )
        if keep_sp_ids:
            old_stmt = old_stmt.where(~ProductMatch.shopee_product_id.in_(keep_sp_ids))
        old_confirmed = (await session.execute(old_stmt)).scalars().all()
        for old_pm in old_confirmed:
            old_pm.status = "REVIEW"
            old_pm.updated_at = now
            session.add(
                MatchAudit(
                    user_id=user.id,
                    tiktok_product_id=tp.id,
                    shopee_product_id=old_pm.shopee_product_id,
                    action="UNCONFIRM_ON_SAVE",
                    old_status="CONFIRMED",
                    new_status="REVIEW",
                    meta_json={},
                )
            )
        await session.flush()
    await session.commit()

    await realtime.emit(
        user.id,
        "matching.updated",
        {"product_id": str(tp.product_id), "confirmed_count": len(saved_matches), "silent_tray": True},
    )
    await log_activity(
        user.id,
        area="matching",
        level="SUCCESS",
        action_status="MATCHED",
        message=f"Đã khóa {len(saved_matches)} sản phẩm Shopee cho sản phẩm TikTok #{tp.product_id}.",
        realtime=realtime,
    )
    if saved_matches:
        with contextlib.suppress(Exception):
            await auto_prepare.schedule_for_confirmed_products(
                user=user,
                tiktok_product_uuids=[tp.id],
                tunnel=tunnel,
                realtime=realtime,
                crawler=crawler,
            )
    return SaveProductMatchesResponse(
        product_id=str(tp.product_id),
        confirmed_count=len(saved_matches),
        matches=saved_matches,
    )
