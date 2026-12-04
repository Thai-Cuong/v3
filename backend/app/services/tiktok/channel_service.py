"""TikTok Channel CRUD, Bulk Import/Archive, and Fallback Cookie service."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import quota_guard, vn_today
from app.core.security_guard import consume_daily_new_channel_slot
from app.models.auth import User
from app.models.publishing import UserSetting
from app.models.tiktok import TiktokChannel, TiktokVideo, TiktokVideoProduct
from app.schemas.channels import (
    ChannelItem,
    ChannelListResponse,
    CreateChannelRequest,
    DeleteChannelResponse,
    FallbackCookieResponse,
    UpdateChannelRequest,
    UpdateFallbackCookieRequest,
)
from app.services.infra.activity_log import log_activity
from app.services.settings import FALLBACK_COOKIE_KEY, settings_service
from app.services.tiktok.parser import (
    is_valid_tiktok_handle,
    mask_cookie_preview,
    normalize_tiktok_handle,
)

FALLBACK_COOKIE_SETTING_KEY = FALLBACK_COOKIE_KEY


def parse_channel_uuid(raw: str, label: str = "channel_id") -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message=f"Giá trị {label} không hợp lệ.",
            details={"field": label, "value": raw},
        ) from exc


async def load_user_fallback_cookie(session: AsyncSession, user_id: uuid.UUID) -> str:
    """Load and decrypt AES-256-GCM TikTok fallback cookie via SSOT SettingsService."""
    row = (
        await session.execute(
            select(UserSetting.value_json).where(
                UserSetting.user_id == user_id,
                UserSetting.key == FALLBACK_COOKIE_SETTING_KEY,
            )
        )
    ).scalar_one_or_none()
    return settings_service.decode_fallback_cookie_value(row)


async def load_user_tiktok_defaults(session: AsyncSession, user_id: uuid.UUID) -> tuple[bool, int, int, str]:
    """Load user_settings defaults (`tiktok.only_with_products`, `tiktok.min_views`, `tiktok.default_video_count`, decrypted fallback cookie)."""
    rows = (
        await session.execute(
            select(UserSetting).where(
                UserSetting.user_id == user_id,
                UserSetting.key.in_(
                    (
                        "tiktok.only_with_products",
                        "tiktok.min_views",
                        "tiktok.default_video_count",
                        FALLBACK_COOKIE_SETTING_KEY,
                    )
                ),
            )
        )
    ).scalars().all()
    kv = {r.key: r.value_json for r in rows}

    raw_only = kv.get("tiktok.only_with_products", True)
    only_with_products = bool(raw_only) if isinstance(raw_only, bool) else str(raw_only).lower() == "true"

    raw_min = kv.get("tiktok.min_views", 0)
    try:
        min_views = max(0, int(raw_min)) if raw_min is not None else 0
    except (TypeError, ValueError):
        min_views = 0

    raw_count = kv.get("tiktok.default_video_count", 30)
    try:
        default_video_count = max(1, min(500, int(raw_count))) if raw_count is not None else 30
    except (TypeError, ValueError):
        default_video_count = 30

    fallback_cookie = settings_service.decode_fallback_cookie_value(kv.get(FALLBACK_COOKIE_SETTING_KEY))
    return only_with_products, min_views, default_video_count, fallback_cookie


def serialize_channel(
    ch: TiktokChannel,
    *,
    default_only_with_products: bool,
    default_min_views: int,
    video_count_saved: int = 0,
    ec_video_count: int = 0,
    product_count: int = 0,
    downloaded_video_count: int = 0,
) -> ChannelItem:
    eff_only = ch.only_with_products if ch.only_with_products is not None else default_only_with_products
    eff_min = ch.min_views if ch.min_views is not None else default_min_views
    return ChannelItem(
        id=str(ch.id),
        handle=ch.handle,
        source_url=ch.source_url,
        display_name=ch.display_name,
        nickname=ch.nickname,
        sec_uid=ch.sec_uid,
        tiktok_user_id=ch.tiktok_user_id,
        avatar_url=ch.avatar_url,
        follower_count=int(ch.follower_count),
        heart_count=int(ch.heart_count),
        profile_video_count=int(ch.profile_video_count),
        video_count_saved=video_count_saved,
        ec_video_count=ec_video_count,
        product_count=product_count,
        downloaded_video_count=downloaded_video_count,
        max_videos=int(ch.max_videos),
        only_with_products=ch.only_with_products,
        min_views=ch.min_views,
        effective_only_with_products=bool(eff_only),
        effective_min_views=int(eff_min),
        crawl_status=ch.crawl_status,
        crawl_error=ch.crawl_error,
        last_crawl_count=int(ch.last_crawl_count),
        last_new_videos=int(ch.last_new_videos),
        last_updated_videos=int(ch.last_updated_videos),
        last_crawled_at=ch.last_crawled_at,
        notes=ch.notes,
        archived_at=ch.archived_at,
        created_at=ch.created_at,
        updated_at=ch.updated_at,
    )


async def list_customer_channels(
    session: AsyncSession,
    user: User,
    *,
    include_archived: bool = False,
    search: str = "",
) -> ChannelListResponse:
    effective = await quota_guard.resolve_effective_plan(session, user)
    async with with_tenant_tx(session, user.id):
        default_only, default_min, _, _ = await load_user_tiktok_defaults(session, user.id)
        stmt = select(TiktokChannel).where(TiktokChannel.user_id == user.id)
        if not include_archived:
            stmt = stmt.where(TiktokChannel.archived_at.is_(None))
        if search.strip():
            q = f"%{search.strip().lower()}%"
            stmt = stmt.where(
                func.lower(TiktokChannel.handle).like(q)
                | func.lower(TiktokChannel.display_name).like(q)
                | func.lower(TiktokChannel.nickname).like(q)
            )
        stmt = stmt.order_by(TiktokChannel.created_at.desc())
        channels = list((await session.execute(stmt)).scalars().all())

        active_count = int(
            (
                await session.execute(
                    select(func.count(TiktokChannel.id)).where(
                        TiktokChannel.user_id == user.id,
                        TiktokChannel.archived_at.is_(None),
                    )
                )
            ).scalar_one()
            or 0
        )

        vid_counts: dict[uuid.UUID, int] = {}
        ec_counts: dict[uuid.UUID, int] = {}
        dl_counts: dict[uuid.UUID, int] = {}
        prod_counts: dict[uuid.UUID, int] = {}
        if channels:
            ch_ids = [c.id for c in channels]
            vc_rows = (
                await session.execute(
                    select(
                        TiktokVideo.channel_id,
                        func.count(TiktokVideo.id),
                        func.count(TiktokVideo.id).filter(
                            TiktokVideo.is_ec_video.is_(True) | TiktokVideo.has_shop_product.is_(True)
                        ),
                        func.count(TiktokVideo.id).filter(
                            TiktokVideo.local_status.in_(("DOWNLOADED", "MIXED"))
                        ),
                    )
                    .where(TiktokVideo.user_id == user.id, TiktokVideo.channel_id.in_(ch_ids))
                    .group_by(TiktokVideo.channel_id)
                )
            ).all()
            for cid, cnt, ec_cnt, dl_cnt in vc_rows:
                if cid is not None:
                    vid_counts[cid] = int(cnt or 0)
                    ec_counts[cid] = int(ec_cnt or 0)
                    dl_counts[cid] = int(dl_cnt or 0)

            pc_rows = (
                await session.execute(
                    select(
                        TiktokVideo.channel_id,
                        func.count(func.distinct(TiktokVideoProduct.product_id)),
                    )
                    .join(
                        TiktokVideoProduct,
                        (TiktokVideoProduct.user_id == TiktokVideo.user_id)
                        & (TiktokVideoProduct.video_id == TiktokVideo.video_id),
                    )
                    .where(TiktokVideo.user_id == user.id, TiktokVideo.channel_id.in_(ch_ids))
                    .group_by(TiktokVideo.channel_id)
                )
            ).all()
            for cid, p_cnt in pc_rows:
                if cid is not None:
                    prod_counts[cid] = int(p_cnt or 0)

    await session.commit()
    items = [
        serialize_channel(
            ch,
            default_only_with_products=default_only,
            default_min_views=default_min,
            video_count_saved=vid_counts.get(ch.id, 0),
            ec_video_count=ec_counts.get(ch.id, 0),
            product_count=prod_counts.get(ch.id, 0),
            downloaded_video_count=dl_counts.get(ch.id, 0),
        )
        for ch in channels
    ]
    return ChannelListResponse(
        items=items,
        total=len(items),
        active_count=active_count,
        max_tiktok_channels=effective.max_tiktok_channels,
        plan_expired=effective.plan_expired,
        default_only_with_products=default_only,
        default_min_views=default_min,
    )


async def get_customer_fallback_cookie(session: AsyncSession, user: User) -> FallbackCookieResponse:
    plaintext, updated_at = await settings_service.get_fallback_cookie_with_meta(session, user.id)
    if not plaintext.strip():
        return FallbackCookieResponse(has_cookie=False, preview="", updated_at=updated_at if plaintext else None)
    return FallbackCookieResponse(
        has_cookie=True,
        preview=mask_cookie_preview(plaintext),
        updated_at=updated_at,
    )


async def set_customer_fallback_cookie(
    session: AsyncSession,
    user: User,
    body: UpdateFallbackCookieRequest,
) -> FallbackCookieResponse:
    raw = body.cookie.strip()
    now = await settings_service.set_fallback_cookie(session, user.id, raw)
    await log_activity(
        user.id,
        area="tiktok",
        level="INFO",
        action_status="UPDATED",
        message="Đã cập nhật Cookie TikTok dự phòng." if raw else "Đã xóa Cookie TikTok dự phòng.",
    )
    return FallbackCookieResponse(
        has_cookie=bool(raw),
        preview=mask_cookie_preview(raw) if raw else "",
        updated_at=now if raw else None,
    )


async def create_customer_channel(
    session: AsyncSession,
    user: User,
    body: CreateChannelRequest,
) -> ChannelItem:
    raw_handle_input = body.handle.strip()
    raw_source_url = body.source_url.strip()
    inferred_display_name = body.display_name.strip()

    handle = normalize_tiktok_handle(raw_handle_input)
    if (not handle or not is_valid_tiktok_handle(handle)) and "tiktok.com/" in raw_source_url.lower():
        extracted = normalize_tiktok_handle(raw_source_url)
        if is_valid_tiktok_handle(extracted):
            if not inferred_display_name and raw_handle_input and "tiktok.com/" not in raw_handle_input.lower():
                inferred_display_name = raw_handle_input.lstrip("@").strip()
            handle = extracted

    if not handle or not is_valid_tiktok_handle(handle):
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message=(
                "ID kênh TikTok (@handle) không hợp lệ — chỉ cho phép chữ cái không dấu, chữ số, "
                "dấu chấm (.), gạch dưới (_) hoặc gạch ngang (-), hoặc dán đường dẫn https://www.tiktok.com/@..."
            ),
            details={"field": "handle", "value": body.handle},
        )

    effective = await quota_guard.resolve_effective_plan(session, user)
    if effective.hard_expired:
        raise AppError(
            status_code=403,
            code=ErrorCode.PLAN_EXPIRED,
            message="Gói dịch vụ của bạn đã hết hạn sử dụng. Vui lòng liên hệ quản trị viên để gia hạn.",
            details={"plan_code": effective.plan_code, "plan_expired": True},
        )
    async with with_tenant_tx(session, user.id):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('plan_cap:tiktok_channel:' || :uid, 0))"),
            {"uid": str(user.id)},
        )
        default_only, default_min, default_video_count, _ = await load_user_tiktok_defaults(session, user.id)
        eff_max_videos = body.max_videos if "max_videos" in body.model_fields_set else default_video_count
        active_count = int(
            (
                await session.execute(
                    select(func.count(TiktokChannel.id)).where(
                        TiktokChannel.user_id == user.id,
                        TiktokChannel.archived_at.is_(None),
                    )
                )
            ).scalar_one()
            or 0
        )
        if active_count >= effective.max_tiktok_channels:
            raise AppError(
                status_code=429,
                code=ErrorCode.CHANNEL_LIMIT_REACHED,
                message=f"Bạn đã đạt giới hạn {effective.max_tiktok_channels} kênh TikTok của gói hiện tại.",
                details={
                    "used": active_count,
                    "limit": effective.max_tiktok_channels,
                    "plan_code": effective.effective_plan_code,
                    "plan_expired": effective.plan_expired,
                },
            )

        dup = (
            await session.execute(
                select(TiktokChannel).where(
                    TiktokChannel.user_id == user.id,
                    func.lower(TiktokChannel.handle) == handle.lower(),
                    TiktokChannel.archived_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if dup is not None:
            raise AppError(
                status_code=409,
                code=ErrorCode.CONFLICT,
                message=f"Kênh @{handle} đã tồn tại trong không gian làm việc.",
                details={"channel_id": str(dup.id), "handle": handle},
            )

        daily_ok, daily_used = await consume_daily_new_channel_slot(
            user.id, effective.max_new_channels_per_day
        )
        if not daily_ok:
            raise AppError(
                status_code=429,
                code=ErrorCode.CHANNEL_DAILY_CREATE_LIMIT,
                message=(
                    f"Bạn đã đạt giới hạn thêm mới {effective.max_new_channels_per_day} kênh TikTok trong ngày hôm nay "
                    "(xóa kênh cũ không hoàn lượt)."
                ),
                details={
                    "used": daily_used,
                    "limit": effective.max_new_channels_per_day,
                    "date": vn_today().isoformat(),
                },
            )

        ch = TiktokChannel(
            user_id=user.id,
            handle=handle,
            source_url=raw_source_url if "tiktok.com/" in raw_source_url.lower() else f"https://www.tiktok.com/@{handle}",
            display_name=inferred_display_name or handle,
            max_videos=eff_max_videos,
            only_with_products=body.only_with_products,
            min_views=body.min_views,
            notes=body.notes.strip(),
        )
        session.add(ch)
        await session.flush()
        await session.refresh(ch)
    await session.commit()
    await log_activity(
        user.id,
        area="tiktok",
        level="SUCCESS",
        action_status="CREATED",
        message=f"Đã thêm kênh TikTok @{ch.handle}.",
    )
    return serialize_channel(ch, default_only_with_products=default_only, default_min_views=default_min)


async def update_customer_channel(
    session: AsyncSession,
    user: User,
    channel_id: str,
    body: UpdateChannelRequest,
) -> ChannelItem:
    cid = parse_channel_uuid(channel_id)
    async with with_tenant_tx(session, user.id):
        default_only, default_min, _, _ = await load_user_tiktok_defaults(session, user.id)
        ch = (
            await session.execute(
                select(TiktokChannel).where(TiktokChannel.id == cid, TiktokChannel.user_id == user.id)
            )
        ).scalar_one_or_none()
        if ch is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy kênh TikTok.")

        fields = body.model_fields_set
        if "display_name" in fields and body.display_name is not None:
            ch.display_name = body.display_name.strip()
        if "max_videos" in fields and body.max_videos is not None:
            ch.max_videos = body.max_videos
        if "only_with_products" in fields:
            ch.only_with_products = body.only_with_products
        if "min_views" in fields:
            ch.min_views = body.min_views
        if "notes" in fields and body.notes is not None:
            ch.notes = body.notes.strip()
        ch.updated_at = datetime.now(UTC)
        await session.flush()
        await session.refresh(ch)
    await session.commit()
    return serialize_channel(ch, default_only_with_products=default_only, default_min_views=default_min)


async def delete_customer_channel(
    session: AsyncSession,
    user: User,
    channel_id: str,
    *,
    hard: bool = False,
) -> DeleteChannelResponse:
    cid = parse_channel_uuid(channel_id)
    async with with_tenant_tx(session, user.id):
        ch = (
            await session.execute(
                select(TiktokChannel).where(TiktokChannel.id == cid, TiktokChannel.user_id == user.id)
            )
        ).scalar_one_or_none()
        if ch is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy kênh TikTok.")

        ch_handle = ch.handle
        if hard:
            await session.delete(ch)
            archived = False
        else:
            now = datetime.now(UTC)
            ch.archived_at = now
            ch.updated_at = now
            archived = True
        await session.flush()
    await session.commit()
    await log_activity(
        user.id,
        area="tiktok",
        level="INFO",
        action_status="DELETED",
        message=f"Đã {'xóa vĩnh viễn' if not archived else 'lưu trữ'} kênh TikTok @{ch_handle}.",
    )
    return DeleteChannelResponse(deleted=True, archived=archived, channel_id=str(cid))
