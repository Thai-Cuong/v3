"""TikTok Channel Bulk Import & Bulk Archive operations."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import quota_guard, vn_today
from app.core.security_guard import (
    consume_daily_new_channel_slot,
    get_daily_new_channel_count,
    record_abuse_event,
)
from app.models.auth import User
from app.models.tiktok import TiktokChannel
from app.schemas.channels import (
    BulkArchiveChannelsRequest,
    BulkArchiveChannelsResponse,
    BulkImportChannelResult,
    BulkImportChannelsRequest,
    BulkImportChannelsResponse,
)
from app.services.infra.activity_log import log_activity
from app.services.tiktok.channel_service import load_user_tiktok_defaults, parse_channel_uuid
from app.services.tiktok.parser import is_valid_tiktok_handle, normalize_tiktok_handle


async def bulk_import_customer_channels(
    session: AsyncSession,
    user: User,
    body: BulkImportChannelsRequest,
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
        _, _, default_video_count, _ = await load_user_tiktok_defaults(session, user.id)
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


async def bulk_archive_customer_channels(
    session: AsyncSession,
    user: User,
    body: BulkArchiveChannelsRequest,
) -> BulkArchiveChannelsResponse:
    uuids = [parse_channel_uuid(cid) for cid in body.channel_ids]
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
