"""PublishJob mutation services: reschedule, delete/cancel, execute, and manual outcome-review."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.quota import (
    ACTIVE_PUBLISH_STATUSES,
    VN_TZ,
    next_vn_midnight_iso,
    quota_guard,
    vn_date_of,
)
from app.models.auth import User
from app.models.publishing import ActivityEvent, PublishJob, PublishJobTransition
from app.models.quota import UsageDailyAccount
from app.models.shopee import ShopeeAccount
from app.models.tiktok import TiktokVideo
from app.schemas.publishing import (
    DeletePublishJobResponse,
    ExecutePublishJobResponse,
    OutcomeReviewRequest,
    PublishJobResponse,
    ReschedulePublishJobRequest,
)
from app.services.infra.activity_log import emit_event_logged, emit_realtime_safe, log_activity
from app.services.infra.egress_client import TunnelHubProtocol
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.task_tracker import finish_task
from app.services.publishing.caption_builder import (
    _KNOWN_PLACEHOLDER_RE,
    DEFAULT_HASHTAGS,
    MAX_SHOPEE_CAPTION_LENGTH,
    build_publish_caption,
    truncate_caption_safe,
)
from app.services.publishing.executor import PublishExecutor
from app.services.publishing.slot_planner import (
    CANCELLABLE_STATUSES,
    RESCHEDULABLE_STATUSES,
    acquire_publish_quota_lock,
    compute_effective_account_limit,
    extract_setting_int,
    load_publish_settings,
    parse_publish_uuid,
    serialize_publish_job,
    tenant_commit_tx,
)
from app.services.studio.media_gc import prune_superseded_renders_for_completed_job


async def reschedule_customer_publish_job(
    session: AsyncSession,
    *,
    current_user: User,
    job_id: str,
    payload: ReschedulePublishJobRequest,
) -> PublishJobResponse:
    job_uuid = parse_publish_uuid(job_id, "job_id")
    if payload.scheduled_at is None and payload.caption is None:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message="Cần cung cấp thời gian đăng mới hoặc mô tả mới.",
        )

    effective_plan = await quota_guard.resolve_effective_plan(session, current_user)
    new_sched = payload.scheduled_at
    new_target_day: date | None = None
    if new_sched is not None:
        if new_sched.tzinfo is None:
            new_sched = new_sched.replace(tzinfo=VN_TZ)
        new_target_day = vn_date_of(new_sched)

    async with tenant_commit_tx(session, current_user.id):
        job = await session.get(PublishJob, job_uuid)
        if job is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy lệnh đăng bài.")
        if job.status not in RESCHEDULABLE_STATUSES:
            raise AppError(
                status_code=409,
                code=ErrorCode.CONFLICT,
                message=f"Không thể cập nhật bài đăng ở trạng thái '{job.status}'.",
            )

        account = await session.get(ShopeeAccount, job.account_id)
        if account is None or account.archived_at is not None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy tài khoản Shopee.")

        settings_map = await load_publish_settings(session, current_user.id)

        if new_sched is not None and new_target_day is not None:
            setting_daily_quota = extract_setting_int(settings_map, "publish.default_daily_quota")
            eff_limit = compute_effective_account_limit(effective_plan, account.daily_quota, setting_daily_quota)

            if effective_plan.hard_expired:
                raise AppError(
                    status_code=403,
                    code=ErrorCode.PLAN_EXPIRED,
                    message="Gói dịch vụ của bạn đã hết hạn sử dụng. Vui lòng liên hệ quản trị viên để gia hạn.",
                    details={"account_id": str(account.id), "plan_expired": True},
                )

            if effective_plan.plan_expired:
                first_acc_id = (
                    await session.execute(
                        select(ShopeeAccount.id)
                        .where(
                            ShopeeAccount.user_id == current_user.id,
                            ShopeeAccount.archived_at.is_(None),
                            ShopeeAccount.enabled.is_(True),
                        )
                        .order_by(ShopeeAccount.created_at.asc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if first_acc_id is not None and first_acc_id != account.id:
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

            await acquire_publish_quota_lock(session, account.id, new_target_day)
            published_count = int(
                (
                    await session.execute(
                        select(UsageDailyAccount.publish_count).where(
                            UsageDailyAccount.user_id == current_user.id,
                            UsageDailyAccount.account_id == account.id,
                            UsageDailyAccount.usage_date == new_target_day,
                        )
                    )
                ).scalar_one_or_none()
                or 0
            )
            other_pending_count = int(
                (
                    await session.execute(
                        select(func.count(PublishJob.id)).where(
                            PublishJob.user_id == current_user.id,
                            PublishJob.account_id == account.id,
                            PublishJob.target_date == new_target_day,
                            PublishJob.status.in_(ACTIVE_PUBLISH_STATUSES),
                            PublishJob.id != job.id,
                        )
                    )
                ).scalar_one()
                or 0
            )
            used_other = published_count + other_pending_count
            if used_other >= eff_limit:
                raise AppError(
                    status_code=429,
                    code=ErrorCode.PUBLISH_QUOTA_EXCEEDED,
                    message=f"Tài khoản Shopee đã đạt giới hạn đăng bài cho ngày {new_target_day.isoformat()}.",
                    details={
                        "account_id": str(account.id),
                        "target_date": new_target_day.isoformat(),
                        "used": used_other,
                        "limit": eff_limit,
                        "reset_at": next_vn_midnight_iso(new_target_day),
                        "plan_expired": effective_plan.plan_expired,
                    },
                )

        prev_status = job.status
        prev_day = job.target_date
        notes_parts: list[str] = []

        if new_sched is not None and new_target_day is not None:
            job.scheduled_at = new_sched
            job.target_date = new_target_day
            job.status = "SCHEDULED"
            job.next_retry_at = None
            job.error_code = ""
            job.error_message = ""
            notes_parts.append(f"Rescheduled from {prev_day.isoformat()} to {new_target_day.isoformat()}")

        if payload.caption is not None:
            raw_cap = payload.caption.strip()
            if _KNOWN_PLACEHOLDER_RE.search(raw_cap):
                first_prod_title = ""
                if isinstance(job.shopee_products_json, list) and job.shopee_products_json:
                    p0 = job.shopee_products_json[0]
                    if isinstance(p0, dict):
                        first_prod_title = str(p0.get("title") or p0.get("custom_name") or "")
                video_desc = ""
                if job.tiktok_video_id:
                    vid_row = (
                        await session.execute(
                            select(TiktokVideo.description).where(
                                TiktokVideo.user_id == current_user.id,
                                TiktokVideo.video_id == job.tiktok_video_id,
                            )
                        )
                    ).scalar_one_or_none()
                    video_desc = str(vid_row or "")
                default_hashtags = str(settings_map.get("publish.default_hashtags") or DEFAULT_HASHTAGS)
                job.caption = build_publish_caption(
                    raw_cap,
                    product_title=first_prod_title,
                    video_caption=video_desc,
                    hashtags=default_hashtags,
                    products=job.shopee_products_json if isinstance(job.shopee_products_json, list) else None,
                )
            else:
                job.caption = truncate_caption_safe(raw_cap, max_length=MAX_SHOPEE_CAPTION_LENGTH)
            notes_parts.append("Updated caption")

        job.updated_at = datetime.now(UTC)

        transition = PublishJobTransition(
            user_id=current_user.id,
            job_id=job.id,
            from_status=prev_status,
            to_status=job.status,
            checkpoint=job.checkpoint,
            note="; ".join(notes_parts),
        )
        session.add(transition)
        await session.flush()

        resp_resched = serialize_publish_job(job, account_name=account.name, transitions=[transition])

    await log_activity(
        current_user.id,
        area="publish",
        level="INFO",
        action_status="UPDATED",
        message=f"Đã cập nhật lịch đăng / mô tả cho bài #{str(job.id)[:8]} ({account.name}).",
        account_name=account.name,
        video_id=str(job.tiktok_video_id or ""),
        job_id=job.id,
    )
    return resp_resched


async def delete_or_cancel_customer_publish_job(
    session: AsyncSession,
    *,
    current_user: User,
    job_id: str,
    gc_tunnel: TunnelHubProtocol,
    realtime_hub: RealtimeHub | None = None,
) -> DeletePublishJobResponse:
    job_uuid = parse_publish_uuid(job_id, "job_id")
    job_video_id = ""
    job_asset_id = ""
    resp: DeletePublishJobResponse

    async with tenant_commit_tx(session, current_user.id):
        job = await session.get(PublishJob, job_uuid)
        if job is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy lệnh đăng bài.")
        if job.status == "RUNNING":
            raise AppError(
                status_code=409,
                code=ErrorCode.CONFLICT,
                message="Không thể xóa hoặc hủy bài đăng đang chạy (RUNNING).",
            )

        job_video_id = str(job.tiktok_video_id or "").strip()
        job_asset_id = str(job.local_asset_id or "").strip()

        if job.status in CANCELLABLE_STATUSES:
            prev_status = job.status
            job.status = "CANCELLED"
            job.updated_at = datetime.now(UTC)
            session.add(
                PublishJobTransition(
                    user_id=current_user.id,
                    job_id=job.id,
                    from_status=prev_status,
                    to_status="CANCELLED",
                    checkpoint=job.checkpoint,
                    note="Cancelled by user; target_date publish slot released",
                )
            )
            await session.flush()
            resp = DeletePublishJobResponse(
                ok=True,
                job_id=str(job.id),
                action="CANCELLED",
                status="CANCELLED",
            )
        else:
            await session.execute(
                delete(PublishJob).where(
                    PublishJob.user_id == current_user.id,
                    PublishJob.id == job.id,
                )
            )
            await session.flush()
            resp = DeletePublishJobResponse(
                ok=True,
                job_id=str(job_uuid),
                action="DELETED",
                status="DELETED",
            )

    if job_video_id:
        await prune_superseded_renders_for_completed_job(
            session,
            current_user.id,
            tiktok_video_id=job_video_id,
            job_local_asset_id=job_asset_id,
            tunnel=gc_tunnel,
        )
    if resp.action == "CANCELLED":
        await finish_task(
            current_user.id,
            task_id=f"publish_{job_uuid}",
            kind="publish",
            label=f"Đăng bài #{str(job_uuid)[:8]}",
            status="done",
            detail="Bài đăng đã hủy",
            realtime=realtime_hub,
        )
        await emit_realtime_safe(
            current_user.id,
            "publish.progress",
            {
                "job_id": str(job_uuid),
                "stage": "cancelled",
                "status": "CANCELLED",
                "progress": 100,
                "message": "Bài đăng đã hủy",
            },
            realtime=realtime_hub,
        )
    await log_activity(
        current_user.id,
        area="publish",
        level="INFO",
        action_status=resp.action,
        message=(
            f"Đã hủy bài đăng chờ #{str(job_uuid)[:8]}."
            if resp.action == "CANCELLED"
            else f"Đã xóa lịch sử bài đăng #{str(job_uuid)[:8]}."
        ),
        video_id=job_video_id,
        job_id=job_uuid,
        realtime=realtime_hub,
    )
    return resp


async def execute_customer_publish_job(
    session: AsyncSession,
    *,
    current_user: User,
    job_id: str,
    executor: PublishExecutor,
    dry_run: bool = False,
) -> ExecutePublishJobResponse:
    job_uuid = parse_publish_uuid(job_id, "job_id")
    exec_res = await executor.execute_job(
        session,
        user_id=current_user.id,
        job_id=job_uuid,
        dry_run=dry_run,
    )

    async with tenant_commit_tx(session, current_user.id):
        job = await session.get(PublishJob, job_uuid)
        if job is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy lệnh đăng bài.")
        acc = await session.get(ShopeeAccount, job.account_id)
        transitions = (
            await session.execute(
                select(PublishJobTransition)
                .where(
                    PublishJobTransition.user_id == current_user.id,
                    PublishJobTransition.job_id == job_uuid,
                )
                .order_by(PublishJobTransition.id.asc())
            )
        ).scalars().all()
        job_resp = serialize_publish_job(job, account_name=acc.name if acc else "", transitions=list(transitions))

    return ExecutePublishJobResponse(
        ok=exec_res.ok,
        dry_run=dry_run,
        job=job_resp,
        dry_run_payload=exec_res.dry_run_payload,
        steps_completed=exec_res.steps_completed,
    )


async def outcome_review_customer_publish_job(
    session: AsyncSession,
    *,
    current_user: User,
    job_id: str,
    payload: OutcomeReviewRequest,
    gc_tunnel: TunnelHubProtocol,
    realtime_hub: RealtimeHub | None = None,
) -> PublishJobResponse:
    job_uuid = parse_publish_uuid(job_id, "job_id")
    target_account_id: uuid.UUID | None = None
    target_day: date | None = None
    job_video_id = ""
    job_asset_id = ""

    async with tenant_commit_tx(session, current_user.id):
        job = await session.get(PublishJob, job_uuid)
        if job is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy lệnh đăng bài.")
        if job.status != "OUTCOME_UNKNOWN":
            raise AppError(
                status_code=409,
                code=ErrorCode.CONFLICT,
                message="Chỉ cho phép đối soát thủ công bài đăng ở trạng thái OUTCOME_UNKNOWN.",
            )
        job_video_id = str(job.tiktok_video_id or "").strip()
        job_asset_id = str(job.local_asset_id or "").strip()

        acc = await session.get(ShopeeAccount, job.account_id)
        now_utc = datetime.now(UTC)

        if payload.decision == "PUBLISHED":
            post_id = (payload.published_post_id or payload.post_id or "").strip()
            post_url = payload.published_post_url.strip() or (
                f"https://sv.shopee.vn/share-video/{post_id}" if post_id else ""
            )
            job.status = "PUBLISHED"
            job.published_post_id = post_id
            job.published_post_url = post_url
            job.executed_at = job.executed_at or now_utc
            job.error_code = ""
            job.error_message = ""
            job.updated_at = now_utc
            note = payload.note.strip() or f"Manual outcome review confirmed PUBLISHED (post_id={post_id})"
            target_account_id = job.account_id
            target_day = job.target_date
        else:
            job.status = "FAILED"
            job.error_code = "OUTCOME_REVIEW_FAILED"
            job.error_message = payload.note.strip() or "Xác nhận thủ công bài đăng chưa xuất bản (FAILED)."
            job.updated_at = now_utc
            note = job.error_message

        transition = PublishJobTransition(
            user_id=current_user.id,
            job_id=job.id,
            from_status="OUTCOME_UNKNOWN",
            to_status=job.status,
            checkpoint=job.checkpoint,
            note=note[:500],
        )
        session.add(transition)
        session.add(
            ActivityEvent(
                user_id=current_user.id,
                level="SUCCESS" if job.status == "PUBLISHED" else "WARNING",
                area="publish",
                action_status=job.status,
                message=note[:500],
                account_name=acc.name if acc else "",
                video_id=job.tiktok_video_id or "",
                job_id=job.id,
            )
        )
        await session.flush()

        all_transitions = (
            await session.execute(
                select(PublishJobTransition)
                .where(
                    PublishJobTransition.user_id == current_user.id,
                    PublishJobTransition.job_id == job.id,
                )
                .order_by(PublishJobTransition.id.asc())
            )
        ).scalars().all()
        resp = serialize_publish_job(job, account_name=acc.name if acc else "", transitions=list(all_transitions))

    if payload.decision == "PUBLISHED" and target_account_id is not None:
        await quota_guard.record_publish_success(
            session,
            current_user.id,
            target_account_id,
            target_date=target_day,
        )

    if job_video_id:
        await prune_superseded_renders_for_completed_job(
            session,
            current_user.id,
            tiktok_video_id=job_video_id,
            job_local_asset_id=job_asset_id,
            tunnel=gc_tunnel,
        )

    await emit_event_logged(
        current_user.id,
        area="publish",
        level="SUCCESS" if payload.decision == "PUBLISHED" else "WARNING",
        action_status=payload.decision,
        realtime=realtime_hub,
    )
    return resp
