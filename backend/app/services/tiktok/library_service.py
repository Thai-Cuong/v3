"""Server-paginated TikTok Video Library query service."""

from __future__ import annotations

import math
import uuid
from typing import cast

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.models.auth import User
from app.models.matching import ProductMatch
from app.models.studio import MediaAsset
from app.models.tiktok import TiktokChannel, TiktokProduct, TiktokVideo, TiktokVideoProduct
from app.schemas.library import (
    LibraryVideoItem,
    LibraryVideoListResponse,
    LibraryVideoProductItem,
    LocalVideoStatus,
)
from app.services.tiktok.product_extractor import PLACEHOLDER_SHOP_ICON_SUBSTR


async def list_customer_library_videos(
    session: AsyncSession,
    user: User,
    *,
    page: int = 1,
    page_size: int = 20,
    channel: str = "",
    downloaded: str = "",
    mapping: str = "",
    search: str = "",
) -> LibraryVideoListResponse:
    """Server-paginated Video Library (no `> 100K` / `min_views` dropdown filter)."""
    async with with_tenant_tx(session, user.id):
        stmt = select(TiktokVideo).where(TiktokVideo.user_id == user.id)

        ch_filter = channel.strip()
        if ch_filter and ch_filter.lower() != "all":
            try:
                ch_uuid = uuid.UUID(ch_filter)
                stmt = stmt.where(TiktokVideo.channel_id == ch_uuid)
            except ValueError:
                clean_h = ch_filter.lstrip("@").lower()
                ch_sub = select(TiktokChannel.id).where(
                    TiktokChannel.user_id == user.id,
                    func.lower(TiktokChannel.handle) == clean_h,
                )
                stmt = stmt.where(TiktokVideo.channel_id.in_(ch_sub))

        dl_filter = downloaded.strip().lower()
        if dl_filter in ("downloaded", "yes", "true"):
            stmt = stmt.where(TiktokVideo.local_status.in_(("DOWNLOADED", "MIXED")))
        elif dl_filter in ("remote", "no", "false", "not_downloaded"):
            stmt = stmt.where(TiktokVideo.local_status == "REMOTE")
        elif dl_filter == "mixed":
            stmt = stmt.where(TiktokVideo.local_status == "MIXED")

        map_filter = mapping.strip().lower()
        if map_filter == "has_products":
            stmt = stmt.where(TiktokVideo.has_shop_product.is_(True))
        elif map_filter in ("mapped", "unmapped"):
            mapped_vids = (
                select(TiktokVideoProduct.video_id)
                .join(
                    TiktokProduct,
                    (TiktokProduct.user_id == TiktokVideoProduct.user_id)
                    & (TiktokProduct.product_id == TiktokVideoProduct.product_id),
                )
                .join(
                    ProductMatch,
                    (ProductMatch.user_id == TiktokProduct.user_id)
                    & (ProductMatch.tiktok_product_id == TiktokProduct.id)
                    & (ProductMatch.status == "CONFIRMED"),
                )
                .where(TiktokVideoProduct.user_id == user.id)
            )
            if map_filter == "mapped":
                stmt = stmt.where(TiktokVideo.video_id.in_(mapped_vids))
            else:
                stmt = stmt.where(TiktokVideo.has_shop_product.is_(True), ~TiktokVideo.video_id.in_(mapped_vids))
        elif map_filter == "no_products":
            stmt = stmt.where(TiktokVideo.has_shop_product.is_(False))

        if search.strip():
            q = f"%{search.strip().lower()}%"
            stmt = stmt.where(
                func.lower(TiktokVideo.description).like(q) | func.lower(TiktokVideo.video_id).like(q)
            )

        total = int((await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one() or 0)
        offset = (page - 1) * page_size
        videos = list(
            (
                await session.execute(
                    stmt.order_by(TiktokVideo.created_time.desc().nullslast(), TiktokVideo.updated_at.desc())
                    .offset(offset)
                    .limit(page_size)
                )
            )
            .scalars()
            .all()
        )

        ch_ids = {v.channel_id for v in videos if v.channel_id is not None}
        ch_map: dict[uuid.UUID, str] = {}
        if ch_ids:
            ch_rows = (
                await session.execute(
                    select(TiktokChannel.id, TiktokChannel.handle).where(
                        TiktokChannel.user_id == user.id, TiktokChannel.id.in_(ch_ids)
                    )
                )
            ).all()
            ch_map = {cid: h for cid, h in ch_rows}

        asset_ids = [v.asset_id for v in videos if v.asset_id]
        asset_machine_map: dict[str, str] = {}
        if asset_ids:
            asset_rows = (
                await session.execute(
                    select(MediaAsset.asset_id, MediaAsset.device_machine_id).where(
                        MediaAsset.user_id == user.id,
                        MediaAsset.asset_id.in_(asset_ids),
                    )
                )
            ).all()
            for aid, mid in asset_rows:
                asset_machine_map.setdefault(aid, mid)

        vid_ids = [v.video_id for v in videos]
        products_by_vid: dict[str, list[LibraryVideoProductItem]] = {}
        if vid_ids:
            link_rows = (
                await session.execute(
                    select(TiktokVideoProduct.video_id, TiktokProduct)
                    .join(
                        TiktokProduct,
                        (TiktokProduct.user_id == TiktokVideoProduct.user_id)
                        & (TiktokProduct.product_id == TiktokVideoProduct.product_id),
                    )
                    .where(
                        TiktokVideoProduct.user_id == user.id,
                        TiktokVideoProduct.video_id.in_(vid_ids),
                    )
                )
            ).all()

            tp_uuids = [tp.id for _, tp in link_rows]
            confirmed_counts: dict[uuid.UUID, int] = {}
            if tp_uuids:
                cm_rows = (
                    await session.execute(
                        select(ProductMatch.tiktok_product_id, func.count(ProductMatch.id))
                        .where(
                            ProductMatch.user_id == user.id,
                            ProductMatch.tiktok_product_id.in_(tp_uuids),
                            ProductMatch.status == "CONFIRMED",
                        )
                        .group_by(ProductMatch.tiktok_product_id)
                    )
                ).all()
                confirmed_counts = {tp_id: int(cnt) for tp_id, cnt in cm_rows}

            for vid_key, tp in link_rows:
                clean_prod_cover = (
                    ""
                    if PLACEHOLDER_SHOP_ICON_SUBSTR in (tp.cover_url or "").lower()
                    else (tp.cover_url or "")
                )
                products_by_vid.setdefault(vid_key, []).append(
                    LibraryVideoProductItem(
                        product_id=str(tp.product_id),
                        title=tp.title,
                        anchor_keyword=tp.anchor_keyword,
                        cover_url=clean_prod_cover,
                        confirmed_match_count=confirmed_counts.get(tp.id, 0),
                    )
                )

    await session.commit()
    items = [
        LibraryVideoItem(
            id=str(v.id),
            video_id=str(v.video_id),
            channel_id=str(v.channel_id) if v.channel_id else None,
            channel_handle=ch_map.get(v.channel_id, "") if v.channel_id else "",
            description=v.description,
            duration_sec=int(v.duration_sec),
            cover_url=v.cover_url,
            has_playable_url=bool((v.play_url or "").strip() or (v.play_api_url or "").strip()),
            views=int(v.views),
            likes=int(v.likes),
            comments=int(v.comments),
            shares=int(v.shares),
            has_shop_product=bool(v.has_shop_product),
            is_ec_video=bool(v.is_ec_video),
            local_status=cast(
                LocalVideoStatus,
                v.local_status if v.local_status in ("REMOTE", "DOWNLOADED", "MIXED") else "REMOTE",
            ),
            mix_status=v.mix_status,
            asset_id=v.asset_id,
            latest_render_asset_id=v.latest_render_asset_id,
            device_machine_id=asset_machine_map.get(v.asset_id, ""),
            products=products_by_vid.get(v.video_id, []),
            created_time=v.created_time,
            updated_at=v.updated_at,
        )
        for v in videos
    ]
    total_pages = math.ceil(total / page_size) if total > 0 else 0
    return LibraryVideoListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )
