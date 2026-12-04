"""Matching table query, single-product search, bounding-box detection, and commission refresh service."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import math
import uuid
from datetime import UTC, datetime
from typing import Literal, cast

from PIL import Image
from sqlalchemy import func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.redis_client import get_redis_cache
from app.models.auth import User
from app.models.matching import ProductMatch, ShopeeProduct
from app.models.publishing import UserSetting
from app.models.tiktok import TiktokProduct, TiktokVideo, TiktokVideoProduct
from app.schemas.matching import (
    DetectedBoundingBox,
    DetectImageBoxesRequest,
    DetectImageBoxesResponse,
    MatchedShopeeItem,
    MatchingSearchRequest,
    MatchingSearchResponse,
    MatchingTableResponse,
    MatchingTableRow,
    RefreshCommissionsRequest,
    RefreshCommissionsResponse,
    RefreshedCommissionEntry,
)
from app.services.infra.activity_log import log_activity
from app.services.infra.task_tracker import track_task
from app.services.matching.image_crop import (
    MATCH_CACHE_TTL_SEC,
    is_image_fetch_recoverable_error,
    normalize_detected_boxes,
)
from app.services.matching.media_service import (
    clean_product_images,
    find_tiktok_product,
    needs_image_rescue,
    pick_image_at_index,
    refresh_product_media_from_source_video,
    resolve_shopee_account,
    serialize_match,
)
from app.services.matching.search_engine import MatcherEngine
from app.services.tiktok.crawler_service import TiktokCrawlerService


async def get_customer_matching_table(
    session: AsyncSession,
    user: User,
    *,
    page: int = 1,
    page_size: int = 20,
    status: str = "",
    sort: str = "updated_desc",
    search: str = "",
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
        elif st == "REJECTED":
            rej_sub = select(ProductMatch.tiktok_product_id).where(
                ProductMatch.user_id == user.id,
                ProductMatch.status == "REJECTED",
            )
            active_sub = select(ProductMatch.tiktok_product_id).where(
                ProductMatch.user_id == user.id,
                ProductMatch.status.in_(("CONFIRMED", "REVIEW")),
            )
            stmt = stmt.where(
                (TiktokProduct.auto_match_status == "REJECTED")
                | (TiktokProduct.id.in_(rej_sub) & ~TiktokProduct.id.in_(active_sub))
            )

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
        rejected_by_tp: dict[uuid.UUID, list[MatchedShopeeItem]] = {}
        confirmed_by_tp: dict[uuid.UUID, int] = {}
        if tp_ids:
            m_rows = (
                await session.execute(
                    select(ProductMatch, ShopeeProduct)
                    .join(ShopeeProduct, ShopeeProduct.id == ProductMatch.shopee_product_id)
                    .where(
                        ProductMatch.user_id == user.id,
                        ProductMatch.tiktok_product_id.in_(tp_ids),
                        ProductMatch.status.in_(("CONFIRMED", "REVIEW", "REJECTED")),
                    )
                    .order_by(ProductMatch.status.asc(), ProductMatch.confidence.desc())
                )
            ).all()
            for pm, sp in m_rows:
                if pm.status == "REJECTED":
                    rej_bucket = rejected_by_tp.setdefault(pm.tiktok_product_id, [])
                    if len(rej_bucket) < 8:
                        rej_bucket.append(serialize_match(pm, sp))
                    continue
                bucket = matches_by_tp.setdefault(pm.tiktok_product_id, [])
                if pm.status == "CONFIRMED":
                    confirmed_by_tp[pm.tiktok_product_id] = confirmed_by_tp.get(pm.tiktok_product_id, 0) + 1
                if len(bucket) < 8:
                    bucket.append(serialize_match(pm, sp))
            for tp_id, rej_list in rejected_by_tp.items():
                if not matches_by_tp.get(tp_id):
                    matches_by_tp[tp_id] = rej_list

    await session.commit()
    rows: list[MatchingTableRow] = []
    for p in products:
        clean_cover, clean_images = clean_product_images(p.images_json, p.cover_url)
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


async def search_customer_matching_products(
    session: AsyncSession,
    user: User,
    body: MatchingSearchRequest,
    *,
    matcher: MatcherEngine,
    crawler: TiktokCrawlerService,
) -> MatchingSearchResponse:
    """Workflow-bound Shopee product search (Group 4 SEARCH_H2 + Pillow crop + 20-min `redis-cache`)."""
    account = await resolve_shopee_account(session, user, body.account_id)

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
            tp = await find_tiktok_product(session, user.id, tp_ref)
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
        clean_cover, clean_images = clean_product_images(tp.images_json, tp.cover_url)
        image_url = pick_image_at_index(clean_images, clean_cover, body.image_index)
    elif vid is not None:
        image_url = (vid.cover_url or "").strip()

    did_media_rescue = False
    if eff_mode in ("hybrid", "image") and tp is not None and needs_image_rescue(image_url):
        did_media_rescue = True
        with contextlib.suppress(AppError):
            refreshed = await refresh_product_media_from_source_video(
                session,
                user,
                tp.product_id,
                crawler=crawler,
                target_machine_id=body.target_machine_id,
            )
            rescued_url = pick_image_at_index(refreshed.images, refreshed.cover_url, body.image_index)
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
        if (
            not did_media_rescue
            and eff_mode in ("hybrid", "image")
            and tp is not None
            and is_image_fetch_recoverable_error(exc)
        ):
            refreshed = await refresh_product_media_from_source_video(
                session,
                user,
                tp.product_id,
                crawler=crawler,
                target_machine_id=body.target_machine_id,
            )
            rescued_url = pick_image_at_index(refreshed.images, refreshed.cover_url, body.image_index)
            if not rescued_url or needs_image_rescue(rescued_url):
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


async def detect_customer_image_boxes(
    session: AsyncSession,
    user: User,
    body: DetectImageBoxesRequest,
    *,
    matcher: MatcherEngine,
    crawler: TiktokCrawlerService,
) -> DetectImageBoxesResponse:
    """Workflow-bound bounding box detection via Shopee `get_image_bounding_box` with 20-min redis-cache."""
    resolved_url = ""
    tp: TiktokProduct | None = None
    did_media_rescue = False
    tp_ref = (body.tiktok_product_id or "").strip()
    vid_ref = (body.video_id or "").strip()

    async with with_tenant_tx(session, user.id):
        if tp_ref:
            tp = await find_tiktok_product(session, user.id, tp_ref)
            if tp is None:
                raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy sản phẩm TikTok.")
            clean_cover, clean_images = clean_product_images(tp.images_json, tp.cover_url)
            resolved_url = pick_image_at_index(clean_images, clean_cover, body.image_index)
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

    if tp is not None and needs_image_rescue(resolved_url):
        did_media_rescue = True
        with contextlib.suppress(AppError):
            refreshed = await refresh_product_media_from_source_video(
                session,
                user,
                tp.product_id,
                crawler=crawler,
                target_machine_id=body.target_machine_id,
            )
            resolved_url = pick_image_at_index(refreshed.images, refreshed.cover_url, body.image_index)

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
        account = await resolve_shopee_account(session, user, body.account_id)

    try:
        image_bytes = await matcher.fetch_image_from_url(
            user,
            account,
            resolved_url,
            target_machine_id=body.target_machine_id,
        )
    except AppError as exc:
        if not did_media_rescue and tp is not None and is_image_fetch_recoverable_error(exc):
            refreshed = await refresh_product_media_from_source_video(
                session,
                user,
                tp.product_id,
                crawler=crawler,
                target_machine_id=body.target_machine_id,
            )
            rescued_url = pick_image_at_index(refreshed.images, refreshed.cover_url, body.image_index)
            if not rescued_url or needs_image_rescue(rescued_url):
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


async def refresh_customer_commissions(
    session: AsyncSession,
    user: User,
    body: RefreshCommissionsRequest,
    *,
    matcher: MatcherEngine,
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

    account = await resolve_shopee_account(session, user, body.account_id)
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
