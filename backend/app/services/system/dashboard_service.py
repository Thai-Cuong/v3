"""Dashboard KPI aggregation & Vietnamese `unaccent_vi()` global command search service."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.quota import quota_guard, vn_today
from app.models.auth import User
from app.models.desktop import DesktopDevice
from app.models.matching import ProductMatch
from app.models.publishing import ActivityEvent, PublishCampaign, UserSetting
from app.models.studio import MixPreset
from app.models.tiktok import TiktokChannel, TiktokProduct
from app.schemas.auth import QuotaSnapshot
from app.schemas.system import (
    ActivityEventItem,
    DashboardAccountDigest,
    DashboardChannelDigest,
    DashboardProgressCard,
    DashboardResponse,
    PipelineStepSummary,
)
from app.services.settings.desktop_sync import get_online_desktop_devices_from_hub


def _job_stage_meta(status: str) -> tuple[str, str, int]:
    mapping: dict[str, tuple[str, str, int]] = {
        "RUNNING": ("Đang tải lên Shopee", "info", 88),
        "PREPARING_MIX": ("Đang chuẩn bị Mix video", "info", 65),
        "READY": ("Sẵn sàng đăng", "info", 80),
        "SCHEDULED": ("Đã lên lịch", "info", 75),
        "QUEUED": ("Đang chờ xử lý", "neutral", 55),
        "RETRY_WAIT": ("Chờ thử lại", "warning", 70),
        "PUBLISHED": ("Đã đăng thành công", "success", 100),
        "DRYRUN_OK": ("Kiểm thử thành công", "success", 95),
        "FAILED": ("Đăng thất bại", "danger", 60),
        "OUTCOME_UNKNOWN": ("Cần đối soát kết quả", "warning", 90),
        "CANCELLED": ("Đã hủy", "neutral", 0),
    }
    return mapping.get(status, ("Đang chờ", "neutral", 50))


async def build_customer_dashboard(
    current_user: User,
    session: AsyncSession,
    *,
    tunnel_hub: Any | None = None,
) -> DashboardResponse:
    """Aggregate 5-step pipeline KPIs and single-source daily_quota snapshot under FORCE RLS."""
    quota_dict = await quota_guard.get_user_quota_snapshot(session, current_user)
    daily_quota = QuotaSnapshot.model_validate(quota_dict)
    today = vn_today()

    async with with_tenant_tx(session, current_user.id):
        acc_row = (
            await session.execute(
                text(
                    """
                    SELECT
                        COUNT(*) AS total,
                        COUNT(*) FILTER (WHERE cookie_status = 'LIVE') AS live_cnt,
                        COUNT(*) FILTER (WHERE cookie_status IN ('EXPIRED', 'DEAD', 'INVALID')) AS expired_cnt
                    FROM shopee_accounts
                    WHERE user_id = :uid AND archived_at IS NULL
                    """
                ),
                {"uid": current_user.id},
            )
        ).mappings().one()

        channels_total = int(
            (
                await session.execute(
                    select(func.count(TiktokChannel.id)).where(
                        TiktokChannel.user_id == current_user.id,
                        TiktokChannel.archived_at.is_(None),
                    )
                )
            ).scalar_one()
            or 0
        )

        vid_row = (
            await session.execute(
                text(
                    """
                    SELECT
                        COUNT(*) AS total,
                        COUNT(*) FILTER (WHERE is_ec_video OR has_shop_product) AS ec_cnt,
                        COUNT(*) FILTER (WHERE local_status IN ('DOWNLOADED', 'MIXED')) AS dl_cnt,
                        COUNT(*) FILTER (WHERE mix_status = 'MIXED' OR local_status = 'MIXED') AS mixed_cnt
                    FROM tiktok_videos
                    WHERE user_id = :uid
                    """
                ),
                {"uid": current_user.id},
            )
        ).mappings().one()

        products_total = int(
            (
                await session.execute(
                    select(func.count(TiktokProduct.id)).where(TiktokProduct.user_id == current_user.id)
                )
            ).scalar_one()
            or 0
        )

        matches_confirmed = int(
            (
                await session.execute(
                    select(func.count(func.distinct(ProductMatch.tiktok_product_id))).where(
                        ProductMatch.user_id == current_user.id,
                        ProductMatch.status == "CONFIRMED",
                    )
                )
            ).scalar_one()
            or 0
        )

        matches_pending = int(
            (
                await session.execute(
                    text(
                        """
                        SELECT COUNT(*)
                        FROM tiktok_products tp
                        WHERE tp.user_id = :uid
                          AND tp.auto_match_status <> 'REJECTED'
                          AND NOT EXISTS (
                              SELECT 1 FROM product_matches pm
                              WHERE pm.user_id = tp.user_id
                                AND pm.tiktok_product_id = tp.id
                                AND pm.status = 'CONFIRMED'
                          )
                        """
                    ),
                    {"uid": current_user.id},
                )
            ).scalar_one()
            or 0
        )

        presets_count = int(
            (
                await session.execute(
                    select(func.count(MixPreset.id)).where(MixPreset.user_id == current_user.id)
                )
            ).scalar_one()
            or 0
        )

        campaigns_active = int(
            (
                await session.execute(
                    select(func.count(PublishCampaign.id)).where(
                        PublishCampaign.user_id == current_user.id,
                        PublishCampaign.enabled.is_(True),
                    )
                )
            ).scalar_one()
            or 0
        )

        jobs_row = (
            await session.execute(
                text(
                    """
                    SELECT
                        COUNT(*) FILTER (WHERE status = 'PUBLISHED') AS live_pub,
                        COUNT(*) FILTER (WHERE status = 'DRYRUN_OK') AS dryrun_cnt,
                        COUNT(*) FILTER (
                            WHERE status IN ('QUEUED', 'SCHEDULED', 'PREPARING_MIX', 'READY', 'RETRY_WAIT')
                        ) AS pending_cnt,
                        COUNT(*) FILTER (WHERE status IN ('FAILED', 'OUTCOME_UNKNOWN')) AS failed_cnt
                    FROM publish_jobs
                    WHERE user_id = :uid
                    """
                ),
                {"uid": current_user.id},
            )
        ).mappings().one()

        setting_dq = (
            await session.execute(
                select(UserSetting.value_json).where(
                    UserSetting.user_id == current_user.id,
                    UserSetting.key == "publish.default_daily_quota",
                )
            )
        ).scalar_one_or_none()
        default_dq = int(setting_dq) if isinstance(setting_dq, int) and setting_dq > 0 else 50

        acc_digest_rows = (
            await session.execute(
                text(
                    """
                    SELECT
                        a.id, a.name, a.spc_u, a.nickname, a.username, a.avatar_url, a.cookie_status,
                        COALESCE((
                            SELECT u.publish_count
                            FROM usage_daily_accounts u
                            WHERE u.user_id = a.user_id
                              AND u.account_id = a.id
                              AND u.usage_date = :today
                        ), 0) AS published_today,
                        (
                            SELECT COUNT(*)
                            FROM publish_jobs j
                            WHERE j.user_id = a.user_id
                              AND j.account_id = a.id
                              AND j.status IN ('QUEUED', 'SCHEDULED', 'PREPARING_MIX', 'READY', 'RETRY_WAIT')
                        ) AS scheduled_pending,
                        LEAST(
                            COALESCE(NULLIF(a.daily_quota, 0), :default_dq),
                            :plan_cap
                        ) AS effective_quota
                    FROM shopee_accounts a
                    WHERE a.user_id = :uid AND a.archived_at IS NULL
                    ORDER BY a.created_at DESC
                    LIMIT 8
                    """
                ),
                {
                    "uid": current_user.id,
                    "today": today,
                    "default_dq": default_dq,
                    "plan_cap": daily_quota.daily_publish_per_account,
                },
            )
        ).mappings().all()

        ch_digest_rows = (
            await session.execute(
                text(
                    """
                    SELECT
                        c.id, c.handle, COALESCE(NULLIF(c.display_name, ''), c.nickname, '') AS display_name,
                        c.avatar_url,
                        (SELECT COUNT(*) FROM tiktok_videos v WHERE v.user_id = c.user_id AND v.channel_id = c.id) AS video_count,
                        (SELECT COUNT(*) FROM tiktok_videos v WHERE v.user_id = c.user_id AND v.channel_id = c.id AND (v.is_ec_video OR v.has_shop_product)) AS ec_video_count,
                        (SELECT COUNT(*) FROM tiktok_videos v WHERE v.user_id = c.user_id AND v.channel_id = c.id AND v.local_status IN ('DOWNLOADED', 'MIXED')) AS downloaded_count,
                        (
                            SELECT COUNT(DISTINCT tvp.product_id)
                            FROM tiktok_video_products tvp
                            JOIN tiktok_videos v ON v.user_id = tvp.user_id AND v.video_id = tvp.video_id
                            WHERE v.user_id = c.user_id AND v.channel_id = c.id
                        ) AS product_count
                    FROM tiktok_channels c
                    WHERE c.user_id = :uid AND c.archived_at IS NULL
                    ORDER BY c.created_at DESC
                    LIMIT 6
                    """
                ),
                {"uid": current_user.id},
            )
        ).mappings().all()

        card_rows = (
            await session.execute(
                text(
                    """
                    SELECT
                        j.id, COALESCE(j.tiktok_video_id, '') AS video_id, j.published_post_id AS post_id,
                        COALESCE(v.cover_url, '') AS thumbnail_url,
                        COALESCE(a.name, '') AS account_name,
                        COALESCE(c.handle, '') AS channel_handle,
                        j.caption, j.status, j.target_date, j.scheduled_at, j.executed_at
                    FROM publish_jobs j
                    LEFT JOIN shopee_accounts a ON a.id = j.account_id AND a.user_id = j.user_id
                    LEFT JOIN tiktok_videos v ON v.user_id = j.user_id AND v.video_id = j.tiktok_video_id
                    LEFT JOIN tiktok_channels c ON c.id = v.channel_id AND c.user_id = v.user_id
                    WHERE j.user_id = :uid
                    ORDER BY
                        CASE j.status
                            WHEN 'RUNNING' THEN 0
                            WHEN 'SCHEDULED' THEN 1
                            WHEN 'READY' THEN 2
                            WHEN 'FAILED' THEN 3
                            ELSE 4
                        END,
                        COALESCE(j.scheduled_at, j.created_at) DESC
                    LIMIT 8
                    """
                ),
                {"uid": current_user.id},
            )
        ).mappings().all()

        recent_event_models = (
            await session.execute(
                select(ActivityEvent)
                .where(ActivityEvent.user_id == current_user.id)
                .order_by(ActivityEvent.created_at.desc(), ActivityEvent.id.desc())
                .limit(10)
            )
        ).scalars().all()

        db_online_devices = int(
            (
                await session.execute(
                    select(func.count(DesktopDevice.id)).where(
                        DesktopDevice.user_id == current_user.id,
                        DesktopDevice.is_online.is_(True),
                    )
                )
            ).scalar_one()
            or 0
        )

    ram_devices = get_online_desktop_devices_from_hub(tunnel_hub, str(current_user.id))
    desktop_online_count = len(ram_devices) if tunnel_hub is not None else db_online_devices

    accounts_total = int(acc_row["total"])
    accounts_live = int(acc_row["live_cnt"])
    accounts_expired = int(acc_row["expired_cnt"])
    videos_total = int(vid_row["total"])
    ec_videos_total = int(vid_row["ec_cnt"])
    videos_downloaded = int(vid_row["dl_cnt"])
    mixed_videos = int(vid_row["mixed_cnt"])
    live_published = int(jobs_row["live_pub"])
    dryrun_ok_count = int(jobs_row["dryrun_cnt"])
    scheduled_pending = int(jobs_row["pending_cnt"])
    failed_jobs = int(jobs_row["failed_cnt"])

    pipeline_steps = [
        PipelineStepSummary(
            step=1, key="accounts", label="Tài khoản Shopee",
            total=accounts_total, ready=accounts_live, completed=accounts_live > 0,
        ),
        PipelineStepSummary(
            step=2, key="channels", label="Kênh & Video TikTok",
            total=videos_total, ready=videos_downloaded, completed=videos_downloaded > 0,
        ),
        PipelineStepSummary(
            step=3, key="matching", label="Ghép sản phẩm Shopee",
            total=products_total, ready=matches_confirmed, completed=matches_confirmed > 0,
        ),
        PipelineStepSummary(
            step=4, key="studio", label="Video Mix Studio",
            total=videos_downloaded, ready=mixed_videos, completed=mixed_videos > 0,
        ),
        PipelineStepSummary(
            step=5, key="publishing", label="Đăng & Lịch Shopee",
            total=scheduled_pending + live_published, ready=live_published, completed=live_published > 0,
        ),
    ]

    progress_cards: list[DashboardProgressCard] = []
    for r in card_rows:
        stage_label, tone_str, pct = _job_stage_meta(str(r["status"]))
        tone_typed: Any = tone_str
        progress_cards.append(
            DashboardProgressCard(
                job_id=r["id"],
                video_id=str(r["video_id"] or ""),
                post_id=str(r["post_id"] or ""),
                thumbnail_url=str(r["thumbnail_url"] or ""),
                account_name=str(r["account_name"] or ""),
                channel_handle=str(r["channel_handle"] or ""),
                caption=str(r["caption"] or ""),
                stage_label=stage_label,
                progress_pct=pct,
                tone=tone_typed,
                status=str(r["status"]),
                target_date=r["target_date"],
                scheduled_at=r["scheduled_at"],
                executed_at=r["executed_at"],
            )
        )

    return DashboardResponse(
        accounts_total=accounts_total,
        accounts_live=accounts_live,
        accounts_expired=accounts_expired,
        channels_total=channels_total,
        videos_total=videos_total,
        ec_videos_total=ec_videos_total,
        videos_downloaded=videos_downloaded,
        products_total=products_total,
        matches_confirmed=matches_confirmed,
        matches_pending=matches_pending,
        mixed_videos=mixed_videos,
        presets_count=presets_count,
        campaigns_active=campaigns_active,
        published_today=daily_quota.publish_total_used,
        live_published=live_published,
        dryrun_ok_count=dryrun_ok_count,
        scheduled_pending=scheduled_pending,
        failed_jobs=failed_jobs,
        desktop_online_count=desktop_online_count,
        daily_quota=daily_quota,
        pipeline_steps=pipeline_steps,
        accounts_digest=[
            DashboardAccountDigest(
                id=r["id"],
                name=str(r["name"]),
                spc_u=str(r["spc_u"] or ""),
                nickname=str(r["nickname"] or ""),
                username=str(r["username"] or ""),
                avatar_url=str(r["avatar_url"] or ""),
                cookie_status=str(r["cookie_status"] or "UNKNOWN"),
                published_today=int(r["published_today"]),
                daily_quota=int(r["effective_quota"]),
                scheduled_pending=int(r["scheduled_pending"]),
            )
            for r in acc_digest_rows
        ],
        channels_digest=[
            DashboardChannelDigest(
                id=r["id"],
                handle=str(r["handle"]),
                display_name=str(r["display_name"] or ""),
                avatar_url=str(r["avatar_url"] or ""),
                video_count=int(r["video_count"]),
                ec_video_count=int(r["ec_video_count"]),
                downloaded_count=int(r["downloaded_count"]),
                product_count=int(r["product_count"]),
            )
            for r in ch_digest_rows
        ],
        video_progress_cards=progress_cards,
        recent_events=[ActivityEventItem.model_validate(ev) for ev in recent_event_models],
    )
