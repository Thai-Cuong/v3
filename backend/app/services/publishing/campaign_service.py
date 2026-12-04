"""Campaign CRUD, toggle, and manual schedule / schedule-all services."""

from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.quota import ACTIVE_PUBLISH_STATUSES, quota_guard, vn_today
from app.models.auth import User
from app.models.publishing import PublishCampaign, PublishJob
from app.models.shopee import ShopeeAccount
from app.schemas.publishing import (
    CreateCampaignRequest,
    DeleteCampaignResponse,
    PublishCampaignResponse,
    ScheduleAllCampaignsRequest,
    ScheduleAllCampaignsResponse,
    ScheduleCampaignRequest,
    ScheduleCampaignResponse,
    ToggleCampaignRequest,
    UpdateCampaignRequest,
)
from app.services.infra.activity_log import log_activity
from app.services.infra.task_tracker import track_task
from app.services.publishing.campaign_scheduler import schedule_single_campaign_tx
from app.services.publishing.caption_builder import DEFAULT_CAPTION_TEMPLATE
from app.services.publishing.slot_planner import (
    load_publish_settings,
    parse_publish_uuid,
    serialize_publish_campaign,
    tenant_commit_tx,
)


def _mark_campaign_scheduled_for_day(camp: PublishCampaign, target_day: date, created_count: int) -> None:
    """Prevent 15m cron from double-scheduling a campaign already scheduled via API on `target_day`."""
    if created_count <= 0:
        return
    if camp.last_scheduled_date is None or target_day > camp.last_scheduled_date:
        camp.last_scheduled_date = target_day
        camp.updated_at = datetime.now(UTC)


async def create_customer_campaign(
    session: AsyncSession,
    *,
    current_user: User,
    payload: CreateCampaignRequest,
) -> PublishCampaignResponse:
    account_uuid = parse_publish_uuid(payload.account_id, "account_id")
    handles = [h.strip().lstrip("@").lower() for h in payload.channel_handles if h.strip()]
    effective_plan = await quota_guard.resolve_effective_plan(session, current_user)

    async with tenant_commit_tx(session, current_user.id):
        account = await session.get(ShopeeAccount, account_uuid)
        if account is None or account.archived_at is not None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy tài khoản Shopee.")

        camp = PublishCampaign(
            user_id=current_user.id,
            name=payload.name.strip(),
            account_id=account.id,
            channel_handles_json=handles,
            daily_quota=payload.daily_quota,
            start_time_hhmm=payload.start_time_hhmm,
            end_time_hhmm=payload.end_time_hhmm,
            jitter_minutes=payload.jitter_minutes,
            caption_template=payload.caption_template.strip() or DEFAULT_CAPTION_TEMPLATE,
            auto_attach_product=payload.auto_attach_product,
            enabled=payload.enabled,
        )
        session.add(camp)
        await session.flush()

        last_sched_count = 0
        last_sched_notes: list[str] = []
        if camp.enabled and payload.auto_schedule_today:
            today_vn = vn_today()
            settings_map = await load_publish_settings(session, current_user.id)
            sched_res = await schedule_single_campaign_tx(
                session,
                user=current_user,
                effective_plan=effective_plan,
                campaign=camp,
                target_day=today_vn,
                max_count=None,
                settings_map=settings_map,
                raise_on_quota_full=False,
            )
            _mark_campaign_scheduled_for_day(camp, today_vn, sched_res.created_count)
            last_sched_count = sched_res.created_count
            last_sched_notes = list(sched_res.notes)

        camp_resp = serialize_publish_campaign(
            camp,
            account=account,
            scheduled_count=last_sched_count,
            last_scheduled_count=last_sched_count,
            last_schedule_notes=last_sched_notes,
        )

    await log_activity(
        current_user.id,
        area="publish",
        level="SUCCESS",
        action_status="CREATED",
        message=f"Đã tạo Lịch tự động '{camp.name}' cho '{account.name}' (lên lịch ngay {last_sched_count} bài).",
        account_name=account.name,
    )
    return camp_resp


async def update_customer_campaign(
    session: AsyncSession,
    *,
    current_user: User,
    campaign_id: str,
    payload: UpdateCampaignRequest,
) -> PublishCampaignResponse:
    camp_uuid = parse_publish_uuid(campaign_id, "campaign_id")
    effective_plan = await quota_guard.resolve_effective_plan(session, current_user)
    async with tenant_commit_tx(session, current_user.id):
        camp = await session.get(PublishCampaign, camp_uuid)
        if camp is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy lịch tự động.")

        if payload.account_id is not None:
            new_acc_uuid = parse_publish_uuid(payload.account_id, "account_id")
            acc = await session.get(ShopeeAccount, new_acc_uuid)
            if acc is None or acc.archived_at is not None:
                raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy tài khoản Shopee.")
            camp.account_id = acc.id
        else:
            acc = await session.get(ShopeeAccount, camp.account_id)

        if payload.name is not None:
            camp.name = payload.name.strip()
        if payload.channel_handles is not None:
            camp.channel_handles_json = [h.strip().lstrip("@").lower() for h in payload.channel_handles if h.strip()]
        if payload.daily_quota is not None:
            camp.daily_quota = payload.daily_quota
        if payload.start_time_hhmm is not None:
            camp.start_time_hhmm = payload.start_time_hhmm
        if payload.end_time_hhmm is not None:
            camp.end_time_hhmm = payload.end_time_hhmm
        if payload.jitter_minutes is not None:
            camp.jitter_minutes = payload.jitter_minutes
        if payload.caption_template is not None:
            camp.caption_template = payload.caption_template.strip() or DEFAULT_CAPTION_TEMPLATE
        if payload.auto_attach_product is not None:
            camp.auto_attach_product = payload.auto_attach_product
        if payload.enabled is not None:
            camp.enabled = payload.enabled
        camp.updated_at = datetime.now(UTC)
        await session.flush()

        last_sched_count = 0
        last_sched_notes: list[str] = []
        if camp.enabled and bool(payload.auto_schedule_today):
            today_vn = vn_today()
            settings_map = await load_publish_settings(session, current_user.id)
            sched_res = await schedule_single_campaign_tx(
                session,
                user=current_user,
                effective_plan=effective_plan,
                campaign=camp,
                target_day=today_vn,
                max_count=None,
                settings_map=settings_map,
                raise_on_quota_full=False,
            )
            _mark_campaign_scheduled_for_day(camp, today_vn, sched_res.created_count)
            last_sched_count = sched_res.created_count
            last_sched_notes = list(sched_res.notes)

        total_sched = int(
            (
                await session.execute(
                    select(func.count(PublishJob.id)).where(
                        PublishJob.user_id == current_user.id,
                        PublishJob.campaign_id == camp.id,
                        PublishJob.status.in_(ACTIVE_PUBLISH_STATUSES),
                    )
                )
            ).scalar_one()
            or 0
        )
        camp_upd_resp = serialize_publish_campaign(
            camp,
            account=acc,
            scheduled_count=total_sched,
            last_scheduled_count=last_sched_count,
            last_schedule_notes=last_sched_notes,
        )

    await log_activity(
        current_user.id,
        area="publish",
        level="INFO",
        action_status="UPDATED",
        message=f"Đã cập nhật Lịch tự động '{camp.name}'.",
        account_name=acc.name if acc else "",
    )
    return camp_upd_resp


async def delete_customer_campaign(
    session: AsyncSession,
    *,
    current_user: User,
    campaign_id: str,
) -> DeleteCampaignResponse:
    camp_uuid = parse_publish_uuid(campaign_id, "campaign_id")
    async with tenant_commit_tx(session, current_user.id):
        camp = await session.get(PublishCampaign, camp_uuid)
        if camp is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy lịch tự động.")
        camp_del_name = camp.name
        await session.execute(
            delete(PublishCampaign).where(
                PublishCampaign.user_id == current_user.id,
                PublishCampaign.id == camp_uuid,
            )
        )
        await session.flush()

    await log_activity(
        current_user.id,
        area="publish",
        level="INFO",
        action_status="DELETED",
        message=f"Đã xóa Lịch tự động '{camp_del_name}'.",
    )
    return DeleteCampaignResponse(ok=True, campaign_id=str(camp_uuid))


async def toggle_customer_campaign(
    session: AsyncSession,
    *,
    current_user: User,
    campaign_id: str,
    payload: ToggleCampaignRequest | None = None,
) -> PublishCampaignResponse:
    camp_uuid = parse_publish_uuid(campaign_id, "campaign_id")
    effective_plan = await quota_guard.resolve_effective_plan(session, current_user)
    async with tenant_commit_tx(session, current_user.id):
        camp = await session.get(PublishCampaign, camp_uuid)
        if camp is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy lịch tự động.")
        camp.enabled = (not camp.enabled) if (payload is None or payload.enabled is None) else payload.enabled
        camp.updated_at = datetime.now(UTC)
        acc = await session.get(ShopeeAccount, camp.account_id)
        await session.flush()

        last_sched_count = 0
        last_sched_notes: list[str] = []
        auto_sched = True if payload is None else payload.auto_schedule_today
        if camp.enabled and auto_sched:
            today_vn = vn_today()
            settings_map = await load_publish_settings(session, current_user.id)
            sched_res = await schedule_single_campaign_tx(
                session,
                user=current_user,
                effective_plan=effective_plan,
                campaign=camp,
                target_day=today_vn,
                max_count=None,
                settings_map=settings_map,
                raise_on_quota_full=False,
            )
            _mark_campaign_scheduled_for_day(camp, today_vn, sched_res.created_count)
            last_sched_count = sched_res.created_count
            last_sched_notes = list(sched_res.notes)

        total_sched = int(
            (
                await session.execute(
                    select(func.count(PublishJob.id)).where(
                        PublishJob.user_id == current_user.id,
                        PublishJob.campaign_id == camp.id,
                        PublishJob.status.in_(ACTIVE_PUBLISH_STATUSES),
                    )
                )
            ).scalar_one()
            or 0
        )
        camp_tog_resp = serialize_publish_campaign(
            camp,
            account=acc,
            scheduled_count=total_sched,
            last_scheduled_count=last_sched_count,
            last_schedule_notes=last_sched_notes,
        )

    await log_activity(
        current_user.id,
        area="publish",
        level="INFO",
        action_status="UPDATED",
        message=f"Đã {'bật' if camp.enabled else 'tắt'} Lịch tự động '{camp.name}' (lên lịch thêm {last_sched_count} bài).",
        account_name=acc.name if acc else "",
    )
    return camp_tog_resp


async def schedule_customer_campaign(
    session: AsyncSession,
    *,
    current_user: User,
    campaign_id: str,
    payload: ScheduleCampaignRequest | None = None,
) -> ScheduleCampaignResponse:
    camp_uuid = parse_publish_uuid(campaign_id, "campaign_id")
    effective_plan = await quota_guard.resolve_effective_plan(session, current_user)
    target_day = (payload.target_date if payload and payload.target_date else None) or vn_today()
    max_count = payload.max_count if payload else None

    async with tenant_commit_tx(session, current_user.id):
        camp = await session.get(PublishCampaign, camp_uuid)
        if camp is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy lịch tự động.")
        camp_title = camp.name
        settings_map = await load_publish_settings(session, current_user.id)
        sched_res = await schedule_single_campaign_tx(
            session,
            user=current_user,
            effective_plan=effective_plan,
            campaign=camp,
            target_day=target_day,
            max_count=max_count,
            settings_map=settings_map,
            raise_on_quota_full=True,
        )
        if max_count is None:
            _mark_campaign_scheduled_for_day(camp, target_day, sched_res.created_count)

    if sched_res.created_count > 0 or sched_res.quota_blocked_count > 0:
        await log_activity(
            current_user.id,
            area="publish",
            level="WARNING" if sched_res.quota_blocked_count > 0 else "SUCCESS",
            action_status="SCHEDULED",
            message=(
                f"Chạy Lịch tự động '{camp_title}' ngày {target_day.isoformat()}: "
                f"tạo {sched_res.created_count} bài, bỏ qua {sched_res.skipped_count}, chặn hạn mức {sched_res.quota_blocked_count}."
            ),
        )
    return sched_res


async def schedule_all_customer_campaigns(
    session: AsyncSession,
    *,
    current_user: User,
    payload: ScheduleAllCampaignsRequest | None = None,
) -> ScheduleAllCampaignsResponse:
    uid = current_user.id
    effective_plan = await quota_guard.resolve_effective_plan(session, current_user)
    target_day = (payload.target_date if payload and payload.target_date else None) or vn_today()
    sched_task_id = f"sched_all_{target_day.isoformat()}"
    results: list[ScheduleCampaignResponse] = []

    async with track_task(
        uid,
        task_id=sched_task_id,
        kind="publish",
        label=f"Chạy tất cả Lịch tự động ({target_day.isoformat()})",
        detail="Đang lên lịch bài đăng cho các chiến dịch đang bật...",
        initial_progress=35,
        timeout_sec=300,
    ) as sched_task:
        async with tenant_commit_tx(session, uid):
            settings_map = await load_publish_settings(session, uid)
            campaigns = (
                await session.execute(
                    select(PublishCampaign)
                    .where(
                        PublishCampaign.user_id == uid,
                        PublishCampaign.enabled.is_(True),
                    )
                    .order_by(PublishCampaign.created_at.asc())
                )
            ).scalars().all()

            for camp in campaigns:
                res = await schedule_single_campaign_tx(
                    session,
                    user=current_user,
                    effective_plan=effective_plan,
                    campaign=camp,
                    target_day=target_day,
                    max_count=None,
                    settings_map=settings_map,
                    raise_on_quota_full=False,
                )
                _mark_campaign_scheduled_for_day(camp, target_day, res.created_count)
                results.append(res)

        total_created = sum(r.created_count for r in results)
        total_blocked = sum(r.quota_blocked_count for r in results)
        summary_msg = (
            f"Chạy tất cả Lịch tự động ({len(results)} lịch, ngày {target_day.isoformat()}): "
            f"tạo mới {total_created} bài, chặn hạn mức {total_blocked}."
        )
        await sched_task.complete(summary_msg)
        if results:
            await log_activity(
                uid,
                area="publish",
                level="WARNING" if total_blocked > 0 else "SUCCESS",
                action_status="SCHEDULED",
                message=summary_msg,
            )

    return ScheduleAllCampaignsResponse(
        target_date=target_day.isoformat(),
        campaigns_processed=len(results),
        total_created=total_created,
        total_quota_blocked=total_blocked,
        results=results,
    )
