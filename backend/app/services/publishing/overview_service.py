"""Publishing overview service: jobs, campaigns, accounts, channels, ready videos, and daily quota."""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.quota import ACTIVE_PUBLISH_STATUSES, quota_guard, vn_today
from app.models.auth import User
from app.models.publishing import PublishCampaign, PublishJob
from app.models.quota import UsageDailyAccount
from app.models.shopee import ShopeeAccount
from app.models.tiktok import TiktokChannel, TiktokVideo
from app.schemas.publishing import (
    AccountDailyQuotaItem,
    PublishingAccountSummary,
    PublishingChannelSummary,
    PublishingOverviewResponse,
    PublishingReadyVideo,
)
from app.services.publishing.slot_planner import (
    compute_effective_account_limit,
    extract_setting_int,
    load_confirmed_products_for_videos,
    load_publish_settings,
    serialize_publish_campaign,
    serialize_publish_job,
    tenant_commit_tx,
)


async def get_customer_publishing_overview(
    session: AsyncSession,
    *,
    current_user: User,
    target_date: date | None = None,
    limit: int = 200,
) -> PublishingOverviewResponse:
    effective_plan = await quota_guard.resolve_effective_plan(session, current_user)
    quota_day = target_date or vn_today()

    async with tenant_commit_tx(session, current_user.id):
        settings_map = await load_publish_settings(session, current_user.id)
        setting_daily_quota = extract_setting_int(settings_map, "publish.default_daily_quota")

        accounts = (
            await session.execute(
                select(ShopeeAccount)
                .where(
                    ShopeeAccount.user_id == current_user.id,
                    ShopeeAccount.archived_at.is_(None),
                )
                .order_by(ShopeeAccount.created_at.asc())
            )
        ).scalars().all()
        account_map = {acc.id: acc for acc in accounts}

        channels = (
            await session.execute(
                select(TiktokChannel)
                .where(
                    TiktokChannel.user_id == current_user.id,
                    TiktokChannel.archived_at.is_(None),
                )
                .order_by(TiktokChannel.created_at.desc())
            )
        ).scalars().all()
        channel_by_id = {ch.id: ch for ch in channels}

        jobs = (
            await session.execute(
                select(PublishJob)
                .where(PublishJob.user_id == current_user.id)
                .order_by(PublishJob.created_at.desc())
                .limit(limit)
            )
        ).scalars().all()

        campaigns = (
            await session.execute(
                select(PublishCampaign)
                .where(PublishCampaign.user_id == current_user.id)
                .order_by(PublishCampaign.created_at.desc())
            )
        ).scalars().all()

        usage_rows = (
            await session.execute(
                select(UsageDailyAccount.account_id, UsageDailyAccount.publish_count).where(
                    UsageDailyAccount.user_id == current_user.id,
                    UsageDailyAccount.usage_date == quota_day,
                )
            )
        ).all()
        published_by_acc: dict[uuid.UUID, int] = {row[0]: int(row[1]) for row in usage_rows}

        pending_rows = (
            await session.execute(
                select(PublishJob.account_id, func.count(PublishJob.id))
                .where(
                    PublishJob.user_id == current_user.id,
                    PublishJob.target_date == quota_day,
                    PublishJob.status.in_(ACTIVE_PUBLISH_STATUSES),
                )
                .group_by(PublishJob.account_id)
            )
        ).all()
        pending_by_acc: dict[uuid.UUID, int] = {row[0]: int(row[1]) for row in pending_rows}

        camp_sched_rows = (
            await session.execute(
                select(PublishJob.campaign_id, func.count(PublishJob.id))
                .where(
                    PublishJob.user_id == current_user.id,
                    PublishJob.campaign_id.is_not(None),
                    PublishJob.status.in_(ACTIVE_PUBLISH_STATUSES),
                )
                .group_by(PublishJob.campaign_id)
            )
        ).all()
        sched_by_camp: dict[uuid.UUID, int] = {
            row[0]: int(row[1]) for row in camp_sched_rows if row[0] is not None
        }

        ready_vids = (
            await session.execute(
                select(TiktokVideo)
                .where(
                    TiktokVideo.user_id == current_user.id,
                    TiktokVideo.local_status.in_(("DOWNLOADED", "MIXED")),
                )
                .order_by(TiktokVideo.updated_at.desc())
                .limit(100)
            )
        ).scalars().all()
        matched_map = await load_confirmed_products_for_videos(
            session,
            current_user.id,
            [v.video_id for v in ready_vids],
        )

    job_responses = [
        serialize_publish_job(
            j,
            account_name=account_map[j.account_id].name if j.account_id in account_map else "",
        )
        for j in jobs
    ]
    campaign_responses = [
        serialize_publish_campaign(
            c,
            account=account_map.get(c.account_id),
            published_today=published_by_acc.get(c.account_id, 0),
            scheduled_count=sched_by_camp.get(c.id, 0),
        )
        for c in campaigns
    ]

    account_summaries: list[PublishingAccountSummary] = []
    daily_quota_items: list[AccountDailyQuotaItem] = []
    for acc in accounts:
        perms = acc.permissions_json if isinstance(acc.permissions_json, dict) else {}
        eff_limit = compute_effective_account_limit(effective_plan, acc.daily_quota, setting_daily_quota)
        pub_cnt = published_by_acc.get(acc.id, 0)
        pend_cnt = pending_by_acc.get(acc.id, 0)
        used_total = pub_cnt + pend_cnt
        account_summaries.append(
            PublishingAccountSummary(
                id=str(acc.id),
                name=acc.name,
                spc_u=acc.spc_u,
                username=acc.username,
                nickname=acc.nickname,
                cookie_status=acc.cookie_status,
                enabled=acc.enabled,
                can_post_video=perms.get("can_post_video"),
                can_attach_cart=perms.get("can_attach_cart"),
                no_cart_policy=acc.no_cart_policy,
                daily_quota=eff_limit,
                published_today=pub_cnt,
                scheduled_pending=pend_cnt,
            )
        )
        daily_quota_items.append(
            AccountDailyQuotaItem(
                account_id=str(acc.id),
                account_name=acc.name,
                target_date=quota_day.isoformat(),
                published_count=pub_cnt,
                pending_count=pend_cnt,
                used_or_reserved=used_total,
                effective_limit=eff_limit,
                remaining=max(0, eff_limit - used_total),
            )
        )

    channel_summaries = [
        PublishingChannelSummary(
            id=str(ch.id),
            handle=ch.handle,
            display_name=ch.display_name,
            nickname=ch.nickname,
        )
        for ch in channels
    ]
    ready_video_items = [
        PublishingReadyVideo(
            id=str(v.id),
            video_id=v.video_id,
            channel_handle=channel_by_id[v.channel_id].handle if v.channel_id in channel_by_id else "",
            description=v.description,
            cover_url=v.cover_url,
            duration_sec=v.duration_sec,
            local_status=v.local_status,
            asset_id=v.asset_id,
            latest_render_asset_id=v.latest_render_asset_id,
            mix_status=v.mix_status,
            matched_products=matched_map.get(v.video_id, []),
        )
        for v in ready_vids
    ]

    return PublishingOverviewResponse(
        jobs=job_responses,
        campaigns=campaign_responses,
        accounts=account_summaries,
        channels=channel_summaries,
        ready_videos=ready_video_items,
        daily_quota_by_account=daily_quota_items,
    )
