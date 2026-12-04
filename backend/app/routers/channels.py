"""TikTok Channels API Router (/api/v3/channels/*) with JWT+RLS, plan limits, AES-256-GCM fallback cookie, and crawl."""

from __future__ import annotations

import base64
import contextlib
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session, with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import quota_guard, vn_today
from app.core.security import decrypt_secret, encrypt_secret
from app.core.security_guard import (
    check_crawl_cooldown,
    clear_crawl_cooldown,
    consume_daily_new_channel_slot,
    consume_hourly_tiktok_crawl,
    get_daily_new_channel_count,
    record_abuse_event,
    refund_hourly_tiktok_crawl,
    set_crawl_cooldown,
)
from app.models.auth import User
from app.models.publishing import UserSetting
from app.models.tiktok import TiktokChannel, TiktokVideo, TiktokVideoProduct
from app.routers.auth import get_current_user
from app.schemas.channels import (
    BulkArchiveChannelsRequest,
    BulkArchiveChannelsResponse,
    BulkImportChannelResult,
    BulkImportChannelsRequest,
    BulkImportChannelsResponse,
    ChannelItem,
    ChannelListResponse,
    CrawlChannelRequest,
    CrawlChannelResponse,
    CreateChannelRequest,
    DeleteChannelResponse,
    FallbackCookieResponse,
    UpdateChannelRequest,
    UpdateFallbackCookieRequest,
)
from app.services.activity_log import log_activity
from app.services.egress_client import TunnelHubProtocol
from app.services.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.task_tracker import track_task
from app.services.tiktok_crawler import (
    TiktokCrawlerService,
    get_tiktok_crawler,
    is_valid_tiktok_handle,
    mask_cookie_preview,
    normalize_tiktok_handle,
)
from app.services.tunnel_hub import get_tunnel_hub

router = APIRouter(prefix="/api/v3/channels", tags=["channels"])

FALLBACK_COOKIE_SETTING_KEY = "tiktok.fallback_cookie_enc"


def get_crawler_dep(request: Request) -> TiktokCrawlerService:
    custom = getattr(request.app.state, "tiktok_crawler", None)
    if isinstance(custom, TiktokCrawlerService):
        return custom
    return get_tiktok_crawler()


def get_realtime_dep(request: Request) -> RealtimeHub:
    custom = getattr(request.app.state, "realtime_hub", None)
    if isinstance(custom, RealtimeHub):
        return custom
    return get_realtime_hub()


def get_tunnel_dep(request: Request) -> TunnelHubProtocol:
    custom = getattr(request.app.state, "tunnel_hub", None)
    if custom is not None and isinstance(custom, TunnelHubProtocol):
        return custom
    return get_tunnel_hub()


def get_auto_prepare_dep(request: Request) -> Any:
    from app.services.auto_prepare import AutoPrepareManager, get_auto_prepare_manager

    custom = getattr(request.app.state, "auto_prepare_manager", None)
    if isinstance(custom, AutoPrepareManager):
        return custom
    return get_auto_prepare_manager()


def _parse_uuid(raw: str, label: str = "channel_id") -> uuid.UUID:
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
    """Load and decrypt AES-256-GCM TikTok fallback cookie from user_settings."""
    row = (
        await session.execute(
            select(UserSetting).where(
                UserSetting.user_id == user_id,
                UserSetting.key == FALLBACK_COOKIE_SETTING_KEY,
            )
        )
    ).scalar_one_or_none()
    if row is None or not isinstance(row.value_json, dict):
        return ""
    ct_b64 = row.value_json.get("ciphertext_b64")
    if not isinstance(ct_b64, str) or not ct_b64:
        return ""
    try:
        return decrypt_secret(base64.b64decode(ct_b64))
    except Exception:
        return ""


async def _load_user_tiktok_defaults(session: AsyncSession, user_id: uuid.UUID) -> tuple[bool, int, int, str]:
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

    fallback_cookie = ""
    raw_enc = kv.get(FALLBACK_COOKIE_SETTING_KEY)
    if isinstance(raw_enc, dict) and isinstance(raw_enc.get("ciphertext_b64"), str) and raw_enc["ciphertext_b64"]:
        try:
            blob = base64.b64decode(raw_enc["ciphertext_b64"])
            fallback_cookie = decrypt_secret(blob)
        except Exception:
            fallback_cookie = ""

    return only_with_products, min_views, default_video_count, fallback_cookie


def _serialize_channel(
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


@router.get("", response_model=ChannelListResponse)
async def list_channels(
    include_archived: bool = Query(default=False),
    search: str = Query(default=""),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ChannelListResponse:
    effective = await quota_guard.resolve_effective_plan(session, user)
    async with with_tenant_tx(session, user.id):
        default_only, default_min, _, _ = await _load_user_tiktok_defaults(session, user.id)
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
        _serialize_channel(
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


@router.get("/fallback-cookie", response_model=FallbackCookieResponse)
async def get_fallback_cookie(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> FallbackCookieResponse:
    async with with_tenant_tx(session, user.id):
        row = (
            await session.execute(
                select(UserSetting).where(
                    UserSetting.user_id == user.id,
                    UserSetting.key == FALLBACK_COOKIE_SETTING_KEY,
                )
            )
        ).scalar_one_or_none()
    await session.commit()

    if row is None or not isinstance(row.value_json, dict) or not row.value_json.get("ciphertext_b64"):
        return FallbackCookieResponse(has_cookie=False, preview="", updated_at=None)

    try:
        plaintext = decrypt_secret(base64.b64decode(str(row.value_json["ciphertext_b64"])))
    except Exception:
        return FallbackCookieResponse(has_cookie=False, preview="", updated_at=row.updated_at)

    return FallbackCookieResponse(
        has_cookie=bool(plaintext.strip()),
        preview=mask_cookie_preview(plaintext),
        updated_at=row.updated_at,
    )


@router.put("/fallback-cookie", response_model=FallbackCookieResponse)
async def put_fallback_cookie(
    body: UpdateFallbackCookieRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> FallbackCookieResponse:
    raw = body.cookie.strip()
    now = datetime.now(UTC)
    async with with_tenant_tx(session, user.id):
        if not raw:
            value_json: dict[str, Any] = {"ciphertext_b64": ""}
        else:
            enc = encrypt_secret(raw)
            value_json = {"ciphertext_b64": base64.b64encode(enc).decode("ascii")}

        stmt = (
            pg_insert(UserSetting)
            .values(
                user_id=user.id,
                key=FALLBACK_COOKIE_SETTING_KEY,
                value_json=value_json,
                revision=1,
                updated_at=now,
            )
            .on_conflict_do_update(
                index_elements=["user_id", "key"],
                set_={
                    "value_json": value_json,
                    "revision": UserSetting.revision + 1,
                    "updated_at": now,
                },
            )
        )
        await session.execute(stmt)
    await session.commit()
    await log_activity(
        user.id,
        area="tiktok",
        level="INFO",
        action_status="UPDATED",
        message=(
            "Đã cập nhật Cookie TikTok dự phòng."
            if raw
            else "Đã xóa Cookie TikTok dự phòng."
        ),
    )

    return FallbackCookieResponse(
        has_cookie=bool(raw),
        preview=mask_cookie_preview(raw) if raw else "",
        updated_at=now if raw else None,
    )


@router.post("/bulk-import", response_model=BulkImportChannelsResponse)
async def bulk_import_channels(
    body: BulkImportChannelsRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> BulkImportChannelsResponse:
    effective = await quota_guard.resolve_effective_plan(session, user)
    if effective.hard_expired:
        raise AppError(
            status_code=403,
            code=ErrorCode.PLAN_EXPIRED,
            message="Gói dịch vụ của bạn đã hết hạn sử dụng. Vui lòng liên hệ quản trị viên để gia hạn.",
            details={"plan_code": effective.plan_code, "plan_expired": True},
        )
    daily_new_before = await get_daily_new_channel_count(user.id)
    if daily_new_before >= effective.max_new_channels_per_day:
        await record_abuse_event(user.id, "channel_cap_hit")
        raise AppError(
            status_code=429,
            code=ErrorCode.CHANNEL_DAILY_CREATE_LIMIT,
            message=(
                f"Bạn đã đạt giới hạn thêm mới {effective.max_new_channels_per_day} kênh TikTok trong ngày hôm nay "
                "(xóa kênh cũ không hoàn lượt)."
            ),
            details={
                "used": daily_new_before,
                "limit": effective.max_new_channels_per_day,
                "date": vn_today().isoformat(),
            },
        )

    results: list[BulkImportChannelResult] = []
    created = 0
    skipped = 0
    errors = 0

    async with with_tenant_tx(session, user.id):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('plan_cap:tiktok_channel:' || :uid, 0))"),
            {"uid": str(user.id)},
        )
        _, _, default_video_count, _ = await _load_user_tiktok_defaults(session, user.id)
        eff_max_videos = body.max_videos if "max_videos" in body.model_fields_set else default_video_count
        active_rows = (
            await session.execute(
                select(TiktokChannel).where(
                    TiktokChannel.user_id == user.id,
                    TiktokChannel.archived_at.is_(None),
                )
            )
        ).scalars().all()
        existing_handles = {c.handle.lower(): c for c in active_rows}
        active_count = len(active_rows)

        for raw_handle in body.handles:
            handle = normalize_tiktok_handle(raw_handle)
            if not handle or not is_valid_tiktok_handle(handle):
                errors += 1
                results.append(
                    BulkImportChannelResult(
                        handle=raw_handle,
                        status="ERROR",
                        error="ID kênh TikTok (@handle) không hợp lệ (chỉ gồm chữ cái không dấu, số, ., _, -).",
                    )
                )
                continue
            if handle.lower() in existing_handles:
                skipped += 1
                results.append(
                    BulkImportChannelResult(
                        handle=handle,
                        status="SKIPPED",
                        channel_id=str(existing_handles[handle.lower()].id),
                        error="Kênh đã tồn tại.",
                    )
                )
                continue
            if active_count >= effective.max_tiktok_channels:
                errors += 1
                results.append(
                    BulkImportChannelResult(
                        handle=handle,
                        status="ERROR",
                        error=f"Đã đạt giới hạn {effective.max_tiktok_channels} kênh TikTok của gói hiện tại.",
                    )
                )
                continue

            daily_ok, _ = await consume_daily_new_channel_slot(user.id, effective.max_new_channels_per_day)
            if not daily_ok:
                errors += 1
                results.append(
                    BulkImportChannelResult(
                        handle=handle,
                        status="ERROR",
                        error=(
                            f"Đã đạt giới hạn thêm mới {effective.max_new_channels_per_day} kênh TikTok/ngày "
                            "(xóa kênh không hoàn lượt)."
                        ),
                    )
                )
                continue

            ch = TiktokChannel(
                user_id=user.id,
                handle=handle,
                source_url=raw_handle.strip() if "tiktok.com/" in raw_handle.lower() else f"https://www.tiktok.com/@{handle}",
                display_name=handle,
                max_videos=eff_max_videos,
                only_with_products=body.only_with_products,
                min_views=body.min_views,
            )
            session.add(ch)
            await session.flush()
            existing_handles[handle.lower()] = ch
            active_count += 1
            created += 1
            results.append(BulkImportChannelResult(handle=handle, status="CREATED", channel_id=str(ch.id)))

    await session.commit()
    if created > 0 or errors > 0:
        lvl = "SUCCESS" if errors == 0 else ("ERROR" if created == 0 else "WARNING")
        await log_activity(
            user.id,
            area="tiktok",
            level=lvl,
            action_status="CREATED" if created > 0 else "WARNING",
            message=f"Nhập hàng loạt kênh TikTok: {created} mới, {skipped} bỏ qua, {errors} lỗi.",
        )
    return BulkImportChannelsResponse(created=created, skipped=skipped, errors=errors, results=results)


@router.post("/bulk-archive", response_model=BulkArchiveChannelsResponse)
async def bulk_archive_channels(
    body: BulkArchiveChannelsRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> BulkArchiveChannelsResponse:
    uuids = [_parse_uuid(cid) for cid in body.channel_ids]
    now = datetime.now(UTC)
    archived_ids: list[str] = []
    async with with_tenant_tx(session, user.id):
        rows = (
            await session.execute(
                select(TiktokChannel).where(
                    TiktokChannel.user_id == user.id,
                    TiktokChannel.id.in_(uuids),
                    TiktokChannel.archived_at.is_(None),
                )
            )
        ).scalars().all()
        for ch in rows:
            ch.archived_at = now
            ch.updated_at = now
            archived_ids.append(str(ch.id))
        await session.flush()
    await session.commit()
    if archived_ids:
        await log_activity(
            user.id,
            area="tiktok",
            level="INFO",
            action_status="DELETED",
            message=f"Đã lưu trữ {len(archived_ids)} kênh TikTok.",
        )
    return BulkArchiveChannelsResponse(archived_count=len(archived_ids), channel_ids=archived_ids)


@router.post("", response_model=ChannelItem, status_code=201)
async def create_channel(
    body: CreateChannelRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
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
        default_only, default_min, default_video_count, _ = await _load_user_tiktok_defaults(session, user.id)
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
    return _serialize_channel(ch, default_only_with_products=default_only, default_min_views=default_min)


@router.patch("/{channel_id}", response_model=ChannelItem)
async def update_channel(
    channel_id: str,
    body: UpdateChannelRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ChannelItem:
    cid = _parse_uuid(channel_id)
    async with with_tenant_tx(session, user.id):
        default_only, default_min, _, _ = await _load_user_tiktok_defaults(session, user.id)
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
    return _serialize_channel(ch, default_only_with_products=default_only, default_min_views=default_min)


@router.delete("/{channel_id}", response_model=DeleteChannelResponse)
async def delete_channel(
    channel_id: str,
    hard: bool = Query(default=False),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> DeleteChannelResponse:
    cid = _parse_uuid(channel_id)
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


@router.post("/{channel_id}/crawl", response_model=CrawlChannelResponse)
async def crawl_channel(
    channel_id: str,
    body: CrawlChannelRequest | None = None,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
    realtime: RealtimeHub = Depends(get_realtime_dep),
    tunnel: TunnelHubProtocol = Depends(get_tunnel_dep),
    auto_prepare: Any = Depends(get_auto_prepare_dep),
) -> CrawlChannelResponse:
    cid = _parse_uuid(channel_id)
    req = body or CrawlChannelRequest()
    effective = await quota_guard.resolve_effective_plan(session, user)

    async with with_tenant_tx(session, user.id):
        default_only, default_min, _, fallback_cookie = await _load_user_tiktok_defaults(session, user.id)
        ch = (
            await session.execute(
                select(TiktokChannel).where(
                    TiktokChannel.id == cid,
                    TiktokChannel.user_id == user.id,
                    TiktokChannel.archived_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if ch is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy kênh TikTok.")

        # Fair-Use Gate 2: Cooldown per channel (Admin exempt)
        if user.role != "admin" and effective.tiktok_crawl_cooldown_sec > 0:
            cd_ttl = await check_crawl_cooldown(user.id, ch.id)
            if cd_ttl > 0:
                await log_activity(
                    user.id,
                    area="tiktok",
                    level="WARNING",
                    action_status="WARNING",
                    message=f"Tạm chặn quét kênh @{ch.handle} do vừa quét (chờ {cd_ttl} giây).",
                    response_code=429,
                    realtime=realtime,
                )
                raise AppError(
                    status_code=429,
                    code=ErrorCode.CRAWL_COOLDOWN,
                    message=f"Kênh @{ch.handle} vừa được quét. Vui lòng đợi {cd_ttl} giây trước khi quét lại.",
                    details={
                        "channel_id": str(ch.id),
                        "retry_after_sec": cd_ttl,
                        "cooldown_sec": effective.tiktok_crawl_cooldown_sec,
                    },
                )

        # Fair-Use Gate 3: Max TikTok crawls per hour per user
        hr_ok, hr_used, hr_retry = await consume_hourly_tiktok_crawl(
            user.id, effective.tiktok_crawls_per_hour
        )
        if not hr_ok:
            await log_activity(
                user.id,
                area="tiktok",
                level="WARNING",
                action_status="WARNING",
                message=f"Đạt giới hạn {effective.tiktok_crawls_per_hour} lượt quét kênh TikTok/giờ (kênh @{ch.handle}).",
                response_code=429,
                realtime=realtime,
            )
            raise AppError(
                status_code=429,
                code=ErrorCode.CRAWL_HOURLY_LIMIT,
                message=(
                    f"Bạn đã đạt giới hạn {effective.tiktok_crawls_per_hour} lượt quét kênh TikTok trong giờ này. "
                    "Vui lòng thử lại sau."
                ),
                details={
                    "used": hr_used,
                    "limit": effective.tiktok_crawls_per_hour,
                    "retry_after_sec": hr_retry,
                },
            )

        if user.role != "admin" and effective.tiktok_crawl_cooldown_sec > 0:
            await set_crawl_cooldown(user.id, ch.id, effective.tiktok_crawl_cooldown_sec)

        ch.crawl_status = "CRAWLING"
        ch.crawl_error = ""
        ch.updated_at = datetime.now(UTC)
        await session.flush()
    await session.commit()

    eff_only = ch.only_with_products if ch.only_with_products is not None else default_only
    eff_min = ch.min_views if ch.min_views is not None else default_min

    await realtime.emit(
        user.id,
        "crawl.progress",
        {
            "channel_id": str(ch.id),
            "handle": ch.handle,
            "status": "CRAWLING",
            "progress": 30,
            "message": f"Đang quét danh sách video kênh @{ch.handle}...",
        },
    )

    uid = user.id
    user_role = user.role
    ch_handle = ch.handle
    async with track_task(
        uid,
        task_id=f"crawl_{ch_handle}",
        kind="crawl",
        label=f"Quét kênh @{ch_handle}",
        detail=f"Đang quét danh sách video kênh @{ch_handle}...",
        initial_progress=30,
        realtime=realtime,
    ) as crawl_task:
        try:
            summary = await crawler.crawl_channel(
                session,
                user,
                ch,
                fallback_cookie=fallback_cookie,
                only_with_products_effective=bool(eff_only),
                min_views_effective=int(eff_min),
                max_videos_override=req.max_videos,
                target_machine_id=req.target_machine_id,
            )
        except Exception as exc:
            if user_role != "admin" and effective.tiktok_crawl_cooldown_sec > 0:
                await clear_crawl_cooldown(uid, cid)
            if isinstance(exc, AppError) and exc.status_code == 503:
                await refund_hourly_tiktok_crawl(uid)
            err_text = exc.message if isinstance(exc, AppError) else str(exc)
            async with with_tenant_tx(session, uid):
                db_ch = await session.get(TiktokChannel, cid)
                if db_ch is not None:
                    db_ch.crawl_status = "ERROR"
                    db_ch.crawl_error = err_text[:500]
                    db_ch.updated_at = datetime.now(UTC)
                    await session.flush()
            await session.commit()
            await crawl_task.fail(f"Quét kênh @{ch_handle} gặp lỗi: {err_text[:200]}")
            await realtime.emit(
                uid,
                "crawl.progress",
                {
                    "channel_id": str(cid),
                    "handle": ch_handle,
                    "status": "ERROR",
                    "progress": 100,
                    "error": err_text[:200],
                    "message": f"Quét kênh @{ch_handle} gặp lỗi: {err_text[:200]}",
                },
            )
            await log_activity(
                uid,
                area="tiktok",
                level="ERROR",
                action_status="CRAWL_FAILED",
                message=f"Quét kênh @{ch_handle} gặp lỗi: {err_text[:300]}",
                realtime=realtime,
            )
            raise

        done_msg = (
            f"Quét kênh @{summary.handle} xong: {summary.new_videos} video mới, "
            f"{summary.updated_videos} cập nhật, {summary.products_found} sản phẩm."
            if summary.crawl_status == "COMPLETED"
            else f"Quét kênh @{summary.handle} thất bại: {summary.crawl_error or 'Không lấy được danh sách video.'}"
        )
        if summary.crawl_status == "COMPLETED":
            await crawl_task.complete(done_msg)
        else:
            await crawl_task.fail(done_msg)
    progress_payload: dict[str, Any] = {
        "channel_id": summary.channel_id,
        "handle": summary.handle,
        "status": summary.crawl_status,
        "progress": 100,
        "message": done_msg,
        "new_videos": summary.new_videos,
        "updated_videos": summary.updated_videos,
        "products_found": summary.products_found,
    }
    if summary.crawl_error:
        progress_payload["error"] = summary.crawl_error
    await realtime.emit(
        user.id,
        "crawl.progress",
        progress_payload,
    )
    await log_activity(
        user.id,
        area="tiktok",
        level="SUCCESS" if summary.crawl_status == "COMPLETED" else "ERROR",
        action_status="CRAWLED" if summary.crawl_status == "COMPLETED" else "CRAWL_FAILED",
        message=done_msg,
        realtime=realtime,
    )
    if summary.crawl_status == "COMPLETED":
        await realtime.emit(
            user.id,
            "library.synced",
            {"channel_id": summary.channel_id, "new_videos": summary.new_videos},
        )
        if summary.crawled_video_ids:
            with contextlib.suppress(Exception):
                await auto_prepare.schedule_for_crawled_videos(
                    user=user,
                    video_ids=summary.crawled_video_ids,
                    tunnel=tunnel,
                    realtime=realtime,
                    crawler=crawler,
                )
    return CrawlChannelResponse(
        channel_id=summary.channel_id,
        handle=summary.handle,
        sec_uid=summary.sec_uid,
        crawl_status=summary.crawl_status,
        crawl_error=summary.crawl_error,
        requests_made=summary.requests_made,
        total_fetched=summary.total_fetched,
        new_videos=summary.new_videos,
        updated_videos=summary.updated_videos,
        products_found=summary.products_found,
        cookies_captured=sorted(summary.cookies.keys()),
    )
