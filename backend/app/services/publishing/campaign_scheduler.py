"""SSOT campaign auto-scheduler transaction shared by API endpoints and ARQ cron `run_daily_campaigns_tick`."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.quota import ACTIVE_PUBLISH_STATUSES, EffectivePlan, next_vn_midnight_iso
from app.models.auth import User
from app.models.publishing import PublishCampaign, PublishJob, PublishJobTransition
from app.models.quota import UsageDailyAccount
from app.models.shopee import ShopeeAccount
from app.models.tiktok import TiktokChannel, TiktokVideo
from app.schemas.publishing import PublishJobResponse, ScheduleCampaignResponse
from app.services.publishing.caption_builder import DEFAULT_HASHTAGS, build_publish_caption
from app.services.publishing.executor import MAX_CART_PRODUCTS
from app.services.publishing.slot_planner import (
    acquire_publish_quota_lock,
    compute_effective_account_limit,
    extract_setting_int,
    generate_spread_times,
    load_confirmed_products_for_videos,
    serialize_publish_job,
)


async def schedule_single_campaign_tx(
    session: AsyncSession,
    *,
    user: User,
    effective_plan: EffectivePlan,
    campaign: PublishCampaign,
    target_day: date,
    max_count: int | None,
    settings_map: dict[str, Any],
    raise_on_quota_full: bool,
) -> ScheduleCampaignResponse:
    """Schedule eligible videos for a single campaign inside an active `with_tenant_tx` transaction."""
    account = await session.get(ShopeeAccount, campaign.account_id)
    if account is None or account.archived_at is not None or not account.enabled:
        return ScheduleCampaignResponse(
            campaign_id=str(campaign.id),
            account_id=str(campaign.account_id),
            target_date=target_day.isoformat(),
            created_count=0,
            skipped_count=0,
            notes=["Tài khoản Shopee đang tắt hoặc đã lưu trữ."],
        )

    if effective_plan.hard_expired:
        if raise_on_quota_full:
            raise AppError(
                status_code=403,
                code=ErrorCode.PLAN_EXPIRED,
                message="Gói dịch vụ của bạn đã hết hạn sử dụng. Vui lòng liên hệ quản trị viên để gia hạn.",
                details={"account_id": str(account.id), "plan_expired": True},
            )
        return ScheduleCampaignResponse(
            campaign_id=str(campaign.id),
            account_id=str(account.id),
            target_date=target_day.isoformat(),
            created_count=0,
            skipped_count=0,
            notes=["Gói dịch vụ đã hết hạn sử dụng."],
        )

    if effective_plan.plan_expired:
        first_acc_id = (
            await session.execute(
                select(ShopeeAccount.id)
                .where(
                    ShopeeAccount.user_id == user.id,
                    ShopeeAccount.archived_at.is_(None),
                    ShopeeAccount.enabled.is_(True),
                )
                .order_by(ShopeeAccount.created_at.asc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if first_acc_id is not None and first_acc_id != account.id:
            if raise_on_quota_full:
                raise AppError(
                    status_code=403,
                    code=ErrorCode.PLAN_EXPIRED,
                    message="Gói VIP đã hết hạn. Chỉ tài khoản Shopee đầu tiên được phép lên lịch.",
                    details={
                        "account_id": str(account.id),
                        "allowed_account_id": str(first_acc_id),
                        "plan_expired": True,
                    },
                )
            return ScheduleCampaignResponse(
                campaign_id=str(campaign.id),
                account_id=str(account.id),
                target_date=target_day.isoformat(),
                created_count=0,
                skipped_count=0,
                quota_blocked_count=campaign.daily_quota,
                notes=["PLAN_EXPIRED: Chỉ tài khoản Shopee đầu tiên được phép lên lịch."],
            )

    setting_daily_quota = extract_setting_int(settings_map, "publish.default_daily_quota")
    eff_limit = compute_effective_account_limit(effective_plan, account.daily_quota, setting_daily_quota)

    await acquire_publish_quota_lock(session, account.id, target_day)
    published_count = int(
        (
            await session.execute(
                select(UsageDailyAccount.publish_count).where(
                    UsageDailyAccount.user_id == user.id,
                    UsageDailyAccount.account_id == account.id,
                    UsageDailyAccount.usage_date == target_day,
                )
            )
        ).scalar_one_or_none()
        or 0
    )
    pending_count = int(
        (
            await session.execute(
                select(func.count(PublishJob.id)).where(
                    PublishJob.user_id == user.id,
                    PublishJob.account_id == account.id,
                    PublishJob.target_date == target_day,
                    PublishJob.status.in_(ACTIVE_PUBLISH_STATUSES),
                )
            )
        ).scalar_one()
        or 0
    )
    used_or_reserved = published_count + pending_count
    remaining_slots = max(0, eff_limit - used_or_reserved)
    desired = min(campaign.daily_quota, max_count) if max_count is not None else campaign.daily_quota

    if remaining_slots <= 0:
        if raise_on_quota_full:
            raise AppError(
                status_code=429,
                code=ErrorCode.PUBLISH_QUOTA_EXCEEDED,
                message=f"Tài khoản '{account.name}' đã đạt giới hạn đăng bài cho ngày {target_day.isoformat()}.",
                details={
                    "account_id": str(account.id),
                    "target_date": target_day.isoformat(),
                    "used": used_or_reserved,
                    "limit": eff_limit,
                    "reset_at": next_vn_midnight_iso(target_day),
                    "plan_expired": effective_plan.plan_expired,
                },
            )
        return ScheduleCampaignResponse(
            campaign_id=str(campaign.id),
            account_id=str(account.id),
            target_date=target_day.isoformat(),
            created_count=0,
            skipped_count=0,
            quota_blocked_count=desired,
            notes=[f"PUBLISH_QUOTA_EXCEEDED: Đã dùng {used_or_reserved}/{eff_limit} lượt ngày {target_day.isoformat()}."],
        )

    quota_blocked = max(0, desired - remaining_slots)
    to_schedule = min(desired, remaining_slots)

    handles = [str(h).strip().lstrip("@").lower() for h in (campaign.channel_handles_json or []) if str(h).strip()]
    vid_stmt = select(TiktokVideo).where(TiktokVideo.user_id == user.id)
    if handles:
        chan_ids = (
            await session.execute(
                select(TiktokChannel.id).where(
                    TiktokChannel.user_id == user.id,
                    func.lower(TiktokChannel.handle).in_(handles),
                )
            )
        ).scalars().all()
        if not chan_ids:
            return ScheduleCampaignResponse(
                campaign_id=str(campaign.id),
                account_id=str(account.id),
                target_date=target_day.isoformat(),
                created_count=0,
                skipped_count=0,
                quota_blocked_count=quota_blocked,
                notes=["Không tìm thấy kênh TikTok khớp danh sách kênh của lịch tự động."],
            )
        vid_stmt = vid_stmt.where(TiktokVideo.channel_id.in_(chan_ids))

    already_used_vids = set(
        (
            await session.execute(
                select(PublishJob.tiktok_video_id).where(
                    PublishJob.user_id == user.id,
                    PublishJob.account_id == account.id,
                    PublishJob.tiktok_video_id.is_not(None),
                    PublishJob.status.not_in(("CANCELLED", "FAILED")),
                )
            )
        ).scalars().all()
    )
    candidates = (
        await session.execute(
            vid_stmt.order_by(TiktokVideo.updated_at.desc()).limit(200)
        )
    ).scalars().all()

    priority_order = {"MIXED": 0, "DOWNLOADED": 1, "REMOTE": 2}
    eligible_videos = [v for v in candidates if v.video_id not in already_used_vids]
    eligible_videos.sort(key=lambda v: priority_order.get(v.local_status, 3))

    chosen = eligible_videos[:to_schedule]
    if not chosen:
        return ScheduleCampaignResponse(
            campaign_id=str(campaign.id),
            account_id=str(account.id),
            target_date=target_day.isoformat(),
            created_count=0,
            skipped_count=0,
            quota_blocked_count=quota_blocked,
            notes=["Không còn video khả dụng chưa lên lịch cho tài khoản này."],
        )

    matched_map = (
        await load_confirmed_products_for_videos(session, user.id, [v.video_id for v in chosen])
        if campaign.auto_attach_product
        else {}
    )
    default_hashtags = str(settings_map.get("publish.default_hashtags") or DEFAULT_HASHTAGS)
    spread_times = generate_spread_times(
        target_day,
        len(chosen),
        start_hhmm=campaign.start_time_hhmm,
        end_hhmm=campaign.end_time_hhmm,
        jitter_minutes=campaign.jitter_minutes,
    )

    camp_ch_ids = {v.channel_id for v in chosen if v.channel_id is not None}
    camp_ch_map: dict[uuid.UUID, tuple[str, str]] = {}
    if camp_ch_ids:
        ch_rows = (
            await session.execute(
                select(TiktokChannel.id, TiktokChannel.handle, TiktokChannel.display_name).where(
                    TiktokChannel.user_id == user.id,
                    TiktokChannel.id.in_(camp_ch_ids),
                )
            )
        ).all()
        camp_ch_map = {cid: (str(h or ""), str(dn or "")) for cid, h, dn in ch_rows}

    created_jobs: list[PublishJobResponse] = []
    for vid, sched_dt in zip(chosen, spread_times, strict=True):
        prods = matched_map.get(vid.video_id, [])[:MAX_CART_PRODUCTS]
        prods_dicts = [p.model_dump() for p in prods]
        first_title = prods[0].title if prods else ""
        ch_handle, ch_name = camp_ch_map.get(vid.channel_id, ("", "")) if vid.channel_id else ("", "")
        caption = build_publish_caption(
            campaign.caption_template,
            product_title=first_title,
            video_caption=vid.description,
            hashtags=default_hashtags,
            products=prods_dicts,
            channel_handle=ch_handle,
            channel_name=ch_name,
        )
        asset_id = vid.latest_render_asset_id or vid.asset_id or ""
        job = PublishJob(
            user_id=user.id,
            idempotency_key="",
            account_id=account.id,
            campaign_id=campaign.id,
            tiktok_video_id=vid.video_id,
            local_asset_id=asset_id,
            caption=caption,
            shopee_products_json=[p.model_dump() for p in prods],
            status="SCHEDULED",
            checkpoint="QUEUED",
            target_date=target_day,
            scheduled_at=sched_dt,
        )
        session.add(job)
        await session.flush()
        transition = PublishJobTransition(
            user_id=user.id,
            job_id=job.id,
            from_status="",
            to_status="SCHEDULED",
            checkpoint="QUEUED",
            note=f"Auto-scheduled by campaign '{campaign.name}' for {target_day.isoformat()}",
        )
        session.add(transition)
        await session.flush()
        created_jobs.append(serialize_publish_job(job, account_name=account.name, transitions=[transition]))

    notes: list[str] = []
    if quota_blocked > 0:
        notes.append(
            f"Đã giới hạn theo hạn mức ngày {target_day.isoformat()} ({used_or_reserved + len(created_jobs)}/{eff_limit})."
        )

    return ScheduleCampaignResponse(
        campaign_id=str(campaign.id),
        account_id=str(account.id),
        target_date=target_day.isoformat(),
        created_count=len(created_jobs),
        skipped_count=max(0, to_schedule - len(created_jobs)),
        quota_blocked_count=quota_blocked,
        jobs=created_jobs,
        notes=notes,
    )
