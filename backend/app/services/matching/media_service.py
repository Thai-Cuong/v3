"""Shared matching helpers, TikTok product media refresh, and Shopee item PDP image lookup."""

from __future__ import annotations

import contextlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import vn_today
from app.core.redis_client import check_rate_limit, get_redis_cache, get_redis_queue
from app.core.security_guard import record_abuse_event
from app.models.auth import User
from app.models.matching import ProductMatch, ShopeeProduct
from app.models.shopee import ShopeeAccount
from app.models.tiktok import TiktokChannel, TiktokProduct, TiktokVideo, TiktokVideoProduct
from app.schemas.matching import (
    MatchedShopeeItem,
    RefreshProductMediaResponse,
    ShopeeItemImagesResponse,
)
from app.services.matching.image_crop import MATCH_CACHE_TTL_SEC, extract_shopee_images
from app.services.matching.search_engine import MatcherEngine
from app.services.tiktok.channel_service import load_user_fallback_cookie
from app.services.tiktok.crawler_service import (
    MAX_PRODUCT_IMAGES,
    PLACEHOLDER_SHOP_ICON_SUBSTR,
    TiktokCrawlerService,
    _normalize_product_image_url,
)


def parse_matching_uuid(raw: str, label: str = "id") -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message=f"Giá trị {label} không hợp lệ.",
            details={"field": label, "value": raw},
        ) from exc


def clean_product_images(raw_images: Any, raw_cover: str = "") -> tuple[str, list[str]]:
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


def needs_image_rescue(image_url: str) -> bool:
    u = (image_url or "").strip()
    return (not u) or (PLACEHOLDER_SHOP_ICON_SUBSTR in u.lower())


def pick_image_at_index(images: list[str], cover_url: str, image_index: int) -> str:
    if 0 <= image_index < len(images):
        return images[image_index]
    if images:
        return images[0]
    return cover_url


async def resolve_shopee_account(
    session: AsyncSession,
    user: User,
    account_id: str | None = None,
) -> ShopeeAccount:
    async with with_tenant_tx(session, user.id):
        if account_id:
            aid = parse_matching_uuid(account_id, "account_id")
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


async def find_tiktok_product(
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


def serialize_match(pm: ProductMatch, sp: ShopeeProduct) -> MatchedShopeeItem:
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


async def refresh_product_media_from_source_video(
    session: AsyncSession,
    user: User,
    product_ref: str,
    *,
    crawler: TiktokCrawlerService,
    target_machine_id: str | None = None,
) -> RefreshProductMediaResponse:
    """Refresh 1 TikTok product's images from ONLY its newest linked source video (NEVER crawls whole channel)."""
    if session.in_transaction():
        await session.commit()

    async with with_tenant_tx(session, user.id):
        tp = await find_tiktok_product(session, user.id, product_ref)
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
        new_cover, new_images = clean_product_images(
            matched_prod.get("images"),
            str(matched_prod.get("cover_url") or ""),
        )

    vid_cover = str(detail.get("cover_url") or "").strip()
    vid_play_api = str(detail.get("signed_play_url") or "").strip()
    raw_cookies = detail.get("cookies")
    vid_tt_chain = str(raw_cookies.get("tt_chain_token") or "").strip() if isinstance(raw_cookies, dict) else ""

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
            existing_cover, existing_images = clean_product_images(db_tp.images_json, db_tp.cover_url)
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


async def get_customer_shopee_item_images(
    session: AsyncSession,
    user: User,
    shop_id: str,
    item_id: str,
    *,
    account_id: str | None = None,
    target_machine_id: str | None = None,
    matcher: MatcherEngine,
) -> ShopeeItemImagesResponse:
    """Lazy-fetch up to 8 Shopee product images (DB -> 20m redis-cache -> pure-Python PDP, 0 Qiling)."""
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
            account = await resolve_shopee_account(session, user, account_id)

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
