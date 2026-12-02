"""TikTok Channels API Router (/api/v3/channels/*) with JWT+RLS, plan limits, AES-256-GCM fallback cookie, and crawl."""

from __future__ import annotations

import base64
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session, with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import quota_guard
from app.core.security import decrypt_secret, encrypt_secret
from app.models.auth import User
from app.models.publishing import UserSetting
from app.models.tiktok import TiktokChannel, TiktokVideo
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
from app.services.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.tiktok_crawler import (
    TiktokCrawlerService,
    get_tiktok_crawler,
    mask_cookie_preview,
    normalize_tiktok_handle,
)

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

    raw_only = kv.get("tiktok.only_with_products", False)
    only_with_products = bool(raw_only) if isinstance(raw_only, bool) else str(raw_only).lower() == "true"

    raw_min = kv.get("tiktok.min_views", 0)
    try:
        min_views = max(0, int(raw_min)) if raw_min is not None else 0
    except (TypeError, ValueError):
        min_views = 0

    raw_count = kv.get("tiktok.default_video_count", 50)
    try:
        default_video_count = max(1, min(500, int(raw_count))) if raw_count is not None else 50
    except (TypeError, ValueError):
        default_video_count = 50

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
        if channels:
            ch_ids = [c.id for c in channels]
            vc_rows = (
                await session.execute(
                    select(TiktokVideo.channel_id, func.count(TiktokVideo.id))
                    .where(TiktokVideo.user_id == user.id, TiktokVideo.channel_id.in_(ch_ids))
                    .group_by(TiktokVideo.channel_id)
                )
            ).all()
            for cid, cnt in vc_rows:
                if cid is not None:
                    vid_counts[cid] = int(cnt)

    await session.commit()
    items = [
        _serialize_channel(
            ch,
            default_only_with_products=default_only,
            default_min_views=default_min,
            video_count_saved=vid_counts.get(ch.id, 0),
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
    results: list[BulkImportChannelResult] = []
    created = 0
    skipped = 0
    errors = 0

    async with with_tenant_tx(session, user.id):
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
            if not handle:
                errors += 1
                results.append(BulkImportChannelResult(handle=raw_handle, status="ERROR", error="Handle không hợp lệ."))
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
    return BulkArchiveChannelsResponse(archived_count=len(archived_ids), channel_ids=archived_ids)


@router.post("", response_model=ChannelItem, status_code=201)
async def create_channel(
    body: CreateChannelRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ChannelItem:
    handle = normalize_tiktok_handle(body.handle)
    if not handle:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message="Handle hoặc đường dẫn kênh TikTok không hợp lệ.",
        )

    effective = await quota_guard.resolve_effective_plan(session, user)
    async with with_tenant_tx(session, user.id):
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

        ch = TiktokChannel(
            user_id=user.id,
            handle=handle,
            source_url=body.source_url.strip() or f"https://www.tiktok.com/@{handle}",
            display_name=body.display_name.strip() or handle,
            max_videos=eff_max_videos,
            only_with_products=body.only_with_products,
            min_views=body.min_views,
            notes=body.notes.strip(),
        )
        session.add(ch)
        await session.flush()
        await session.refresh(ch)
    await session.commit()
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
    return DeleteChannelResponse(deleted=True, archived=archived, channel_id=str(cid))


@router.post("/{channel_id}/crawl", response_model=CrawlChannelResponse)
async def crawl_channel(
    channel_id: str,
    body: CrawlChannelRequest | None = None,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
    realtime: RealtimeHub = Depends(get_realtime_dep),
) -> CrawlChannelResponse:
    cid = _parse_uuid(channel_id)
    req = body or CrawlChannelRequest()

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
        {"channel_id": str(ch.id), "handle": ch.handle, "status": "CRAWLING"},
    )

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
        async with with_tenant_tx(session, user.id):
            db_ch = await session.get(TiktokChannel, cid)
            if db_ch is not None:
                db_ch.crawl_status = "ERROR"
                db_ch.crawl_error = str(exc)[:500]
                db_ch.updated_at = datetime.now(UTC)
                await session.flush()
        await session.commit()
        await realtime.emit(
            user.id,
            "crawl.progress",
            {"channel_id": str(cid), "handle": ch.handle, "status": "ERROR", "error": str(exc)[:200]},
        )
        raise

    await realtime.emit(
        user.id,
        "crawl.progress",
        {
            "channel_id": summary.channel_id,
            "handle": summary.handle,
            "status": "COMPLETED",
            "new_videos": summary.new_videos,
            "updated_videos": summary.updated_videos,
            "products_found": summary.products_found,
        },
    )
    await realtime.emit(
        user.id,
        "library.synced",
        {"channel_id": summary.channel_id, "new_videos": summary.new_videos},
    )
    return CrawlChannelResponse(
        channel_id=summary.channel_id,
        handle=summary.handle,
        sec_uid=summary.sec_uid,
        requests_made=summary.requests_made,
        total_fetched=summary.total_fetched,
        new_videos=summary.new_videos,
        updated_videos=summary.updated_videos,
        products_found=summary.products_found,
        cookies_captured=sorted(summary.cookies.keys()),
    )
