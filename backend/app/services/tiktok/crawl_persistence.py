"""PostgreSQL upsert persistence for crawled TikTok channels, videos, and EC products."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.models.tiktok import TiktokChannel, TiktokProduct, TiktokVideo, TiktokVideoProduct
from app.services.tiktok.parser import safe_int, str_id
from app.services.tiktok.product_extractor import MAX_PRODUCT_IMAGES, normalize_product_image_url


async def persist_crawled_channel_results(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    channel: TiktokChannel,
    filtered_items: list[dict[str, Any]],
    user_info: dict[str, Any],
    first_video_detail: dict[str, Any] | None,
    sec_uid: str,
    first_video_id: str,
    tt_chain_token: str,
    merged_cookies: dict[str, str],
) -> tuple[int, int, int, str, str]:
    """Upsert videos, EC products, video-product links, and channel metadata in one tenant transaction."""
    now = datetime.now(UTC)
    new_videos = 0
    updated_videos = 0
    product_ids_seen: set[str] = set()

    async with with_tenant_tx(session, user_id):
        existing_vids: set[str] = set()
        if filtered_items:
            existing_vids_res = await session.execute(
                select(TiktokVideo.video_id).where(
                    TiktokVideo.user_id == user_id,
                    TiktokVideo.video_id.in_([str_id(it["video_id"]) for it in filtered_items]),
                )
            )
            existing_vids = set(existing_vids_res.scalars().all())

        for it in filtered_items:
            vid_id = str_id(it["video_id"])
            products = it.get("products") or []
            create_ts = safe_int(it.get("create_time"), 0)
            created_dt = datetime.fromtimestamp(create_ts, tz=UTC) if create_ts > 0 else None
            if vid_id in existing_vids:
                updated_videos += 1
            else:
                new_videos += 1

            play_api_url = str(it.get("play_api_url") or "").strip()
            if not play_api_url and first_video_detail and str_id(first_video_detail.get("video_id")) == vid_id:
                play_api_url = str(first_video_detail.get("signed_play_url") or "").strip()

            vid_insert = pg_insert(TiktokVideo).values(
                user_id=user_id,
                channel_id=channel.id,
                video_id=vid_id,
                description=str(it.get("desc") or ""),
                duration_sec=safe_int(it.get("duration_sec"), 0),
                cover_url=str(it.get("cover_url") or ""),
                play_url=str(it.get("play_url") or ""),
                play_api_url=play_api_url,
                tt_chain_token=tt_chain_token or merged_cookies.get("tt_chain_token", ""),
                views=safe_int(it.get("views"), 0),
                likes=safe_int(it.get("likes"), 0),
                comments=safe_int(it.get("comments"), 0),
                shares=safe_int(it.get("shares"), 0),
                has_shop_product=bool(products),
                is_ec_video=bool(it.get("is_ec_video") or products),
                created_time=created_dt,
                updated_at=now,
            )
            vid_stmt = vid_insert.on_conflict_do_update(
                index_elements=["user_id", "video_id"],
                set_={
                    "channel_id": channel.id,
                    "description": func.coalesce(
                        func.nullif(vid_insert.excluded.description, ""),
                        TiktokVideo.description,
                    ),
                    "duration_sec": case(
                        (vid_insert.excluded.duration_sec > 0, vid_insert.excluded.duration_sec),
                        else_=TiktokVideo.duration_sec,
                    ),
                    "cover_url": func.coalesce(
                        func.nullif(vid_insert.excluded.cover_url, ""),
                        TiktokVideo.cover_url,
                    ),
                    "play_url": func.coalesce(
                        func.nullif(vid_insert.excluded.play_url, ""),
                        TiktokVideo.play_url,
                    ),
                    "play_api_url": func.coalesce(
                        func.nullif(vid_insert.excluded.play_api_url, ""),
                        TiktokVideo.play_api_url,
                    ),
                    "views": safe_int(it.get("views"), 0),
                    "likes": safe_int(it.get("likes"), 0),
                    "comments": safe_int(it.get("comments"), 0),
                    "shares": safe_int(it.get("shares"), 0),
                    "has_shop_product": bool(products),
                    "is_ec_video": bool(it.get("is_ec_video") or products),
                    "tt_chain_token": func.coalesce(
                        func.nullif(vid_insert.excluded.tt_chain_token, ""),
                        TiktokVideo.tt_chain_token,
                    ),
                    "updated_at": now,
                },
            )
            await session.execute(vid_stmt)

            for prod in products:
                pid = str_id(prod.get("product_id"))
                if not pid:
                    continue
                product_ids_seen.add(pid)
                raw_images = prod.get("images") if isinstance(prod.get("images"), list) else []
                images = [
                    norm
                    for norm in (normalize_product_image_url(str(u)) for u in raw_images)
                    if norm
                ][:MAX_PRODUCT_IMAGES]
                cover = normalize_product_image_url(str(prod.get("cover_url") or "")) or (
                    images[0] if images else ""
                )
                prod_insert = pg_insert(TiktokProduct).values(
                    user_id=user_id,
                    product_id=pid,
                    title=str(prod.get("title") or ""),
                    anchor_keyword=str(prod.get("anchor_keyword") or prod.get("title") or ""),
                    category_path=str(prod.get("category_path") or ""),
                    cover_url=cover,
                    images_json=images,
                    updated_at=now,
                )
                prod_stmt = prod_insert.on_conflict_do_update(
                    index_elements=["user_id", "product_id"],
                    set_={
                        "title": func.coalesce(
                            func.nullif(prod_insert.excluded.title, ""),
                            TiktokProduct.title,
                        ),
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
                            (func.jsonb_array_length(prod_insert.excluded.images_json) > 0, prod_insert.excluded.images_json),
                            else_=TiktokProduct.images_json,
                        ),
                        "updated_at": now,
                    },
                )
                await session.execute(prod_stmt)
                await session.execute(
                    pg_insert(TiktokVideoProduct)
                    .values(user_id=user_id, video_id=vid_id, product_id=pid)
                    .on_conflict_do_nothing(index_elements=["user_id", "video_id", "product_id"])
                )

        has_valid_user_info = bool(
            user_info
            and (
                str_id(user_info.get("id"))
                or str(user_info.get("uniqueId") or "").strip()
                or str(user_info.get("nickname") or "").strip()
            )
        )
        if not has_valid_user_info and not sec_uid and not first_video_id:
            final_crawl_status = "FAILED"
            final_crawl_error = f"Không tìm thấy kênh TikTok @{channel.handle} hoặc kênh chưa có video công khai."
        else:
            final_crawl_status = "COMPLETED"
            final_crawl_error = ""

        db_ch = await session.get(TiktokChannel, channel.id)
        if db_ch is not None:
            if sec_uid:
                db_ch.sec_uid = sec_uid
            if user_info.get("nickname") or (first_video_detail and first_video_detail.get("nickname")):
                nick = str(user_info.get("nickname") or (first_video_detail or {}).get("nickname") or "").strip()
                if nick:
                    db_ch.nickname = nick
                    if not db_ch.display_name:
                        db_ch.display_name = nick
            uid_str = str_id(user_info.get("id") or (first_video_detail or {}).get("user_id"))
            if uid_str:
                db_ch.tiktok_user_id = uid_str
            avatar = str(
                user_info.get("avatarLarger")
                or user_info.get("avatarMedium")
                or (first_video_detail or {}).get("avatar_url")
                or ""
            ).strip()
            if avatar:
                db_ch.avatar_url = avatar
            if user_info.get("followerCount") is not None:
                db_ch.follower_count = safe_int(user_info.get("followerCount"), db_ch.follower_count)
            if user_info.get("heartCount") is not None:
                db_ch.heart_count = safe_int(user_info.get("heartCount"), db_ch.heart_count)
            if user_info.get("videoCount") is not None:
                db_ch.profile_video_count = safe_int(user_info.get("videoCount"), db_ch.profile_video_count)
            db_ch.crawl_status = final_crawl_status
            db_ch.crawl_error = final_crawl_error
            db_ch.last_crawl_count = len(filtered_items)
            db_ch.last_new_videos = new_videos
            db_ch.last_updated_videos = updated_videos
            db_ch.last_crawled_at = now
            db_ch.updated_at = now
            await session.flush()

    await session.commit()
    return new_videos, updated_videos, len(product_ids_seen), final_crawl_status, final_crawl_error
