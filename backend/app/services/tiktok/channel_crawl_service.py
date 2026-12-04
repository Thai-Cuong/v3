"""TikTok Channel Crawl orchestration with Fair-Use gates, TaskTracker, and AutoPrepare trigger."""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import quota_guard
from app.core.security_guard import (
    check_crawl_cooldown,
    clear_crawl_cooldown,
    consume_hourly_tiktok_crawl,
    refund_hourly_tiktok_crawl,
    set_crawl_cooldown,
)
from app.models.auth import User
from app.models.tiktok import TiktokChannel
from app.schemas.channels import CrawlChannelRequest, CrawlChannelResponse
from app.services.infra.activity_log import log_activity
from app.services.infra.egress_client import TunnelHubProtocol
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.task_tracker import track_task
from app.services.tiktok.channel_service import load_user_tiktok_defaults, parse_channel_uuid
from app.services.tiktok.crawler_service import TiktokCrawlerService


async def crawl_customer_channel(
    session: AsyncSession,
    user: User,
    channel_id: str,
    body: CrawlChannelRequest | None,
    *,
    crawler: TiktokCrawlerService,
    realtime: RealtimeHub,
    tunnel: TunnelHubProtocol,
    auto_prepare: Any,
) -> CrawlChannelResponse:
    cid = parse_channel_uuid(channel_id)
    req = body or CrawlChannelRequest()
    effective = await quota_guard.resolve_effective_plan(session, user)

    async with with_tenant_tx(session, user.id):
        default_only, default_min, _, fallback_cookie = await load_user_tiktok_defaults(session, user.id)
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

        # Fair-Use Gate 2: Cooldown per channel (configurable via plan or custom_limits_json >= 0)
        if effective.tiktok_crawl_cooldown_sec > 0:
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

        if effective.tiktok_crawl_cooldown_sec > 0:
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
            if effective.tiktok_crawl_cooldown_sec > 0:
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
    await realtime.emit(user.id, "crawl.progress", progress_payload)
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
