"""2-tier single-video TikTok play URL refresh and clean M0 product upsert."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.models.auth import User
from app.models.tiktok import TiktokChannel, TiktokProduct, TiktokVideo, TiktokVideoProduct
from app.schemas.library import RefreshVideoUrlRequest, RefreshVideoUrlResponse
from app.services.infra.activity_log import log_activity
from app.services.tiktok.channel_service import load_user_fallback_cookie
from app.services.tiktok.crawler_service import TiktokCrawlerService
from app.services.tiktok.product_extractor import (
    MAX_PRODUCT_IMAGES,
)
from app.services.tiktok.product_extractor import (
    normalize_product_image_url as _normalize_product_image_url,
)


@dataclass
class RefreshPlayUrlOutcome:
    play_url: str
    play_api_url: str
    tt_chain_token: str
    http_status: int
    cover_url: str
    products_refreshed: int
    refreshed_via: str


async def upsert_refreshed_video_products(
    session: AsyncSession,
    user_id: uuid.UUID,
    video_id: str,
    products: list[Any],
) -> int:
    """Upsert products extracted from a single video page (M0 clean images, never overwriting with empty)."""
    if not products:
        return 0
    now = datetime.now(UTC)
    refreshed = 0
    async with with_tenant_tx(session, user_id):
        for prod in products:
            if not isinstance(prod, dict):
                continue
            pid = str(prod.get("product_id") or "").strip()
            if not pid:
                continue
            raw_images_val = prod.get("images")
            raw_images: list[Any] = raw_images_val if isinstance(raw_images_val, list) else []
            clean_images = [
                norm
                for norm in (_normalize_product_image_url(str(u)) for u in raw_images)
                if norm
            ][:MAX_PRODUCT_IMAGES]
            clean_cover = _normalize_product_image_url(str(prod.get("cover_url") or "")) or (
                clean_images[0] if clean_images else ""
            )
            prod_insert = pg_insert(TiktokProduct).values(
                user_id=user_id,
                product_id=pid,
                title=str(prod.get("title") or "").strip(),
                anchor_keyword=str(prod.get("anchor_keyword") or prod.get("title") or "").strip(),
                category_path=str(prod.get("category_path") or "").strip(),
                cover_url=clean_cover,
                images_json=clean_images,
                updated_at=now,
            )
            prod_stmt = prod_insert.on_conflict_do_update(
                index_elements=["user_id", "product_id"],
                set_={
                    "title": func.coalesce(func.nullif(prod_insert.excluded.title, ""), TiktokProduct.title),
                    "anchor_keyword": func.coalesce(
                        func.nullif(prod_insert.excluded.anchor_keyword, ""),
                        TiktokProduct.anchor_keyword,
                    ),
                    "category_path": func.coalesce(
                        func.nullif(prod_insert.excluded.category_path, ""),
                        TiktokProduct.category_path,
                    ),
                    "cover_url": func.coalesce(
                        func.nullif(prod_insert.excluded.cover_url, ""),
                        TiktokProduct.cover_url,
                    ),
                    "images_json": case(
                        (
                            func.jsonb_array_length(prod_insert.excluded.images_json) > 0,
                            prod_insert.excluded.images_json,
                        ),
                        else_=TiktokProduct.images_json,
                    ),
                    "updated_at": now,
                },
            )
            await session.execute(prod_stmt)
            await session.execute(
                pg_insert(TiktokVideoProduct)
                .values(user_id=user_id, video_id=video_id, product_id=pid)
                .on_conflict_do_nothing(index_elements=["user_id", "video_id", "product_id"])
            )
            refreshed += 1
    if session.in_transaction():
        await session.commit()
    return refreshed


async def refresh_video_play_url_detailed(
    session: AsyncSession,
    user: User,
    video: TiktokVideo,
    *,
    channel_handle: str,
    crawler: TiktokCrawlerService,
    target_machine_id: str | None = None,
    force_page_refetch: bool = False,
) -> RefreshPlayUrlOutcome:
    """2-tier single-video URL refresh (NEVER crawls whole channel)."""
    play_api_url = (video.play_api_url or "").strip()
    tt_chain = (video.tt_chain_token or "").strip()
    cover_url = (video.cover_url or "").strip()
    cookie_header = f"tt_chain_token={tt_chain}" if tt_chain else ""
    products_refreshed = 0
    refreshed_via = "play_api"

    # Tier 1: Lightweight play_api_url -> 302 Location resolve (0 HTML page fetch)
    if not force_page_refetch and play_api_url:
        res_t1 = await crawler.resolve_nowm_mp4_url(
            session,
            user,
            play_api_url,
            cookie_str=cookie_header,
            target_machine_id=target_machine_id,
        )
        loc_t1 = str(res_t1.get("location") or "").strip()
        status_t1 = int(res_t1.get("http_status") or 0)
        if loc_t1 and status_t1 in (0, 301, 302, 303, 307, 308):
            async with with_tenant_tx(session, user.id):
                db_vid = (
                    await session.execute(
                        select(TiktokVideo).where(
                            TiktokVideo.user_id == user.id,
                            TiktokVideo.video_id == video.video_id,
                        )
                    )
                ).scalar_one_or_none()
                if db_vid is not None:
                    db_vid.play_url = loc_t1
                    db_vid.updated_at = datetime.now(UTC)
                    await session.flush()
            if session.in_transaction():
                await session.commit()
            return RefreshPlayUrlOutcome(
                play_url=loc_t1,
                play_api_url=play_api_url,
                tt_chain_token=tt_chain,
                http_status=status_t1 or 302,
                cover_url=cover_url,
                products_refreshed=0,
                refreshed_via="play_api",
            )

    # Tier 2: Single-video page refetch (`/@{handle}/video/{video_id}`)
    if channel_handle:
        async with with_tenant_tx(session, user.id):
            fallback_cookie = await load_user_fallback_cookie(session, user.id)
        if session.in_transaction():
            await session.commit()

        detail = await crawler.fetch_video_page_detail(
            session,
            user,
            channel_handle,
            video.video_id,
            fallback_cookie=fallback_cookie,
            target_machine_id=target_machine_id,
        )
        if isinstance(detail, dict) and not detail.get("error"):
            refreshed_via = "video_page"
            new_play_api = str(detail.get("signed_play_url") or "").strip()
            if new_play_api:
                play_api_url = new_play_api
            new_cover = str(detail.get("cover_url") or "").strip()
            if new_cover:
                cover_url = new_cover
            raw_cookies = detail.get("cookies")
            cookies_dict: dict[str, Any] = raw_cookies if isinstance(raw_cookies, dict) else {}
            if cookies_dict.get("tt_chain_token"):
                tt_chain = str(cookies_dict["tt_chain_token"]).strip()
                cookie_header = "; ".join(f"{k}={v}" for k, v in cookies_dict.items() if k and v)
            raw_products = detail.get("products")
            if isinstance(raw_products, list) and raw_products:
                products_refreshed = await upsert_refreshed_video_products(
                    session,
                    user.id,
                    video.video_id,
                    raw_products,
                )

    target_url = play_api_url or (video.play_url or "").strip()
    if not target_url:
        raise AppError(
            status_code=400,
            code=ErrorCode.BAD_REQUEST,
            message="Video chưa có đường dẫn play_api_url hoặc play_url để làm mới.",
            details={"video_id": video.video_id},
        )

    res = await crawler.resolve_nowm_mp4_url(
        session,
        user,
        target_url,
        cookie_str=cookie_header,
        target_machine_id=target_machine_id,
    )
    direct_url = str(res.get("location") or res.get("direct_mp4_cdn_url") or target_url).strip()
    http_status = int(res.get("http_status") or 302)

    async with with_tenant_tx(session, user.id):
        db_vid = (
            await session.execute(
                select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == video.video_id)
            )
        ).scalar_one_or_none()
        if db_vid is not None:
            db_vid.play_url = direct_url
            if play_api_url:
                db_vid.play_api_url = play_api_url
            if cover_url:
                db_vid.cover_url = cover_url
            if tt_chain:
                db_vid.tt_chain_token = tt_chain
            db_vid.updated_at = datetime.now(UTC)
            await session.flush()
    if session.in_transaction():
        await session.commit()

    return RefreshPlayUrlOutcome(
        play_url=direct_url,
        play_api_url=play_api_url,
        tt_chain_token=tt_chain,
        http_status=http_status,
        cover_url=cover_url,
        products_refreshed=products_refreshed,
        refreshed_via=refreshed_via,
    )


async def refresh_video_play_url(
    session: AsyncSession,
    user: User,
    video: TiktokVideo,
    *,
    channel_handle: str,
    crawler: TiktokCrawlerService,
    target_machine_id: str | None = None,
    force_page_refetch: bool = False,
) -> tuple[str, str, str, int, str, int]:
    """2-tier single-video URL refresh returning `(direct_url, play_api_url, tt_chain, http_status, cover_url, products_refreshed)`."""
    outcome = await refresh_video_play_url_detailed(
        session,
        user,
        video,
        channel_handle=channel_handle,
        crawler=crawler,
        target_machine_id=target_machine_id,
        force_page_refetch=force_page_refetch,
    )
    return (
        outcome.play_url,
        outcome.play_api_url,
        outcome.tt_chain_token,
        outcome.http_status,
        outcome.cover_url,
        outcome.products_refreshed,
    )


async def refresh_customer_library_video_url(
    session: AsyncSession,
    user: User,
    video_id: str,
    body: RefreshVideoUrlRequest | None,
    *,
    crawler: TiktokCrawlerService,
) -> RefreshVideoUrlResponse:
    req = body or RefreshVideoUrlRequest()
    async with with_tenant_tx(session, user.id):
        video = (
            await session.execute(
                select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == video_id)
            )
        ).scalar_one_or_none()
        if video is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy video trong thư viện.")
        ch_handle = ""
        if video.channel_id is not None:
            ch = await session.get(TiktokChannel, video.channel_id)
            if ch is not None:
                ch_handle = ch.handle
    await session.commit()

    uid = user.id
    vid_str = str(video.video_id)
    try:
        outcome = await refresh_video_play_url_detailed(
            session,
            user,
            video,
            channel_handle=ch_handle,
            crawler=crawler,
            target_machine_id=req.target_machine_id,
            force_page_refetch=req.force_page_refetch,
        )
    except Exception as exc:
        await log_activity(
            uid,
            area="download",
            level="ERROR",
            action_status="DOWNLOAD_FAILED",
            message=f"Làm mới link tải video thất bại: {exc}",
            video_id=vid_str,
        )
        raise
    return RefreshVideoUrlResponse(
        video_id=str(video.video_id),
        has_playable_url=bool((outcome.play_url or "").strip()),
        http_status=outcome.http_status,
        followed_redirects=False,
        cover_url=outcome.cover_url,
        products_refreshed=outcome.products_refreshed,
        refreshed_via=outcome.refreshed_via,
    )
