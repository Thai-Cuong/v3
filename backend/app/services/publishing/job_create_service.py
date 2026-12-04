"""Single and batch PublishJob creation services with Multi-PC `target_machine_id` persistence & quota locks."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.quota import ACTIVE_PUBLISH_STATUSES, VN_TZ, quota_guard, vn_date_of
from app.models.auth import User
from app.models.desktop import DesktopDevice
from app.models.publishing import PublishCampaign, PublishJob, PublishJobTransition
from app.models.quota import UsageDailyAccount
from app.models.shopee import ShopeeAccount
from app.models.studio import MediaAsset
from app.models.tiktok import TiktokChannel, TiktokVideo
from app.schemas.publishing import (
    BatchCreatePublishJobsRequest,
    BatchCreatePublishJobsResponse,
    CreatePublishJobRequest,
    PublishJobResponse,
)
from app.services.infra.activity_log import log_activity
from app.services.publishing.caption_builder import (
    DEFAULT_CAPTION_TEMPLATE,
    DEFAULT_HASHTAGS,
    build_publish_caption,
)
from app.services.publishing.executor import MAX_CART_PRODUCTS
from app.services.publishing.slot_planner import (
    acquire_publish_quota_lock,
    compute_effective_account_limit,
    extract_setting_int,
    generate_spread_times,
    load_confirmed_products_for_videos,
    load_publish_settings,
    parse_publish_uuid,
    serialize_publish_job,
    tenant_commit_tx,
)


async def create_customer_publish_job(
    session: AsyncSession,
    *,
    current_user: User,
    payload: CreatePublishJobRequest,
    idempotency_key_hdr: str | None = None,
) -> PublishJobResponse:
    account_uuid = parse_publish_uuid(payload.account_id, "account_id")
    campaign_uuid = parse_publish_uuid(payload.campaign_id, "campaign_id") if payload.campaign_id else None
    idem_key = (idempotency_key_hdr or payload.idempotency_key or "").strip()[:128]

    async with tenant_commit_tx(session, current_user.id):
        if idem_key:
            existing = (
                await session.execute(
                    select(PublishJob).where(
                        PublishJob.user_id == current_user.id,
                        PublishJob.idempotency_key == idem_key,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                acc_existing = await session.get(ShopeeAccount, existing.account_id)
                return serialize_publish_job(existing, account_name=acc_existing.name if acc_existing else "")

        account = await session.get(ShopeeAccount, account_uuid)
        if account is None or account.archived_at is not None:
            raise AppError(
                status_code=404,
                code=ErrorCode.NOT_FOUND,
                message="Không tìm thấy tài khoản Shopee.",
            )

        if campaign_uuid is not None:
            camp = await session.get(PublishCampaign, campaign_uuid)
            if camp is None:
                raise AppError(
                    status_code=404,
                    code=ErrorCode.NOT_FOUND,
                    message="Không tìm thấy lịch tự động.",
                )

        explicit_local_asset_id = payload.local_asset_id.strip()
        resolved_asset_id = explicit_local_asset_id
        target_machine_id = (payload.target_machine_id or "").strip()
        video_desc = ""
        video_ch_handle = ""
        video_ch_name = ""
        if payload.video_id:
            video = (
                await session.execute(
                    select(TiktokVideo).where(
                        TiktokVideo.user_id == current_user.id,
                        TiktokVideo.video_id == payload.video_id,
                    )
                )
            ).scalar_one_or_none()
            if video is None:
                raise AppError(
                    status_code=404,
                    code=ErrorCode.NOT_FOUND,
                    message=f"Không tìm thấy video '{payload.video_id}' trong thư viện.",
                )
            video_desc = video.description
            if video.channel_id is not None:
                ch_row = (
                    await session.execute(
                        select(TiktokChannel.handle, TiktokChannel.display_name).where(
                            TiktokChannel.user_id == current_user.id,
                            TiktokChannel.id == video.channel_id,
                        )
                    )
                ).first()
                if ch_row is not None:
                    video_ch_handle = str(ch_row[0] or "")
                    video_ch_name = str(ch_row[1] or "")
            if not resolved_asset_id:
                resolved_asset_id = video.latest_render_asset_id or video.asset_id

        if target_machine_id:
            dev_exists = (
                await session.execute(
                    select(DesktopDevice.machine_id).where(
                        DesktopDevice.user_id == current_user.id,
                        DesktopDevice.machine_id == target_machine_id,
                    )
                )
            ).scalar_one_or_none()
            if dev_exists is None:
                raise AppError(
                    status_code=404,
                    code=ErrorCode.NOT_FOUND,
                    message="Không tìm thấy máy tính đích trong danh sách thiết bị đã ghép nối.",
                )
            if resolved_asset_id:
                if explicit_local_asset_id:
                    await session.execute(
                        pg_insert(MediaAsset)
                        .values(
                            user_id=current_user.id,
                            asset_id=resolved_asset_id,
                            kind="SOURCE",
                            device_machine_id=target_machine_id,
                        )
                        .on_conflict_do_update(
                            index_elements=[MediaAsset.user_id, MediaAsset.device_machine_id, MediaAsset.asset_id],
                            set_={"created_at": func.now()},
                        )
                    )
                else:
                    await session.execute(
                        update(MediaAsset)
                        .where(
                            MediaAsset.user_id == current_user.id,
                            MediaAsset.device_machine_id == target_machine_id,
                            MediaAsset.asset_id == resolved_asset_id,
                        )
                        .values(created_at=func.now())
                    )

        settings_map = await load_publish_settings(session, current_user.id)
        setting_daily_quota = extract_setting_int(settings_map, "publish.default_daily_quota")
        default_hashtags = str(settings_map.get("publish.default_hashtags") or DEFAULT_HASHTAGS)
        default_template = str(settings_map.get("publish.caption_template") or DEFAULT_CAPTION_TEMPLATE)

        sched_at = payload.scheduled_at or datetime.now(UTC)
        if sched_at.tzinfo is None:
            sched_at = sched_at.replace(tzinfo=VN_TZ)

        await acquire_publish_quota_lock(session, account.id, vn_date_of(sched_at))
        _, _, target_day = await quota_guard.check_publish_quota_for_date(
            session,
            current_user,
            account.id,
            sched_at,
            account_daily_quota=account.daily_quota,
            user_setting_daily_quota=setting_daily_quota,
        )

        products_json = [p.model_dump() for p in payload.products[:MAX_CART_PRODUCTS]]
        first_prod_title = products_json[0].get("title", "") if products_json else ""
        if payload.caption.strip():
            clean_caption = build_publish_caption(
                payload.caption,
                product_title=first_prod_title,
                video_caption=video_desc or payload.caption,
                hashtags=default_hashtags if "{" in payload.caption else "",
                products=products_json,
                channel_handle=video_ch_handle,
                channel_name=video_ch_name,
            )
        else:
            clean_caption = build_publish_caption(
                default_template,
                product_title=first_prod_title,
                video_caption=video_desc,
                hashtags=default_hashtags,
                products=products_json,
                channel_handle=video_ch_handle,
                channel_name=video_ch_name,
            )

        job = PublishJob(
            user_id=current_user.id,
            idempotency_key=idem_key,
            account_id=account.id,
            campaign_id=campaign_uuid,
            tiktok_video_id=payload.video_id,
            local_asset_id=resolved_asset_id,
            target_machine_id=target_machine_id or None,
            caption=clean_caption,
            shopee_products_json=products_json,
            status="SCHEDULED",
            checkpoint="QUEUED",
            target_date=target_day,
            scheduled_at=sched_at,
        )
        session.add(job)
        await session.flush()

        transition = PublishJobTransition(
            user_id=current_user.id,
            job_id=job.id,
            from_status="",
            to_status="SCHEDULED",
            checkpoint="QUEUED",
            note=f"Scheduled for target_date={target_day.isoformat()}",
        )
        session.add(transition)
        await session.flush()

        resp_job = serialize_publish_job(job, account_name=account.name, transitions=[transition])

    await log_activity(
        current_user.id,
        area="publish",
        level="INFO",
        action_status="SCHEDULED",
        message=f"Đã lên lịch đăng bài mới cho '{account.name}' ngày {target_day.isoformat()}.",
        account_name=account.name,
        video_id=str(payload.video_id or ""),
        job_id=job.id,
    )
    return resp_job


async def batch_create_customer_publish_jobs(
    session: AsyncSession,
    *,
    current_user: User,
    payload: BatchCreatePublishJobsRequest,
) -> BatchCreatePublishJobsResponse:
    """Create multiple scheduled PublishJobs in one request matching exact previewed slots & daily quota `D`."""
    account_uuid = parse_publish_uuid(payload.account_id, "account_id")
    campaign_uuid = parse_publish_uuid(payload.campaign_id, "campaign_id") if payload.campaign_id else None
    effective_plan = await quota_guard.resolve_effective_plan(session, current_user)

    unique_vid_ids: list[str] = []
    seen_v: set[str] = set()
    for raw_vid in payload.video_ids:
        clean = str(raw_vid).strip()
        if clean and clean not in seen_v:
            seen_v.add(clean)
            unique_vid_ids.append(clean)
    if not unique_vid_ids:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message="Cần chọn ít nhất 1 video hợp lệ để lên lịch đăng.",
        )

    async with tenant_commit_tx(session, current_user.id):
        account = await session.get(ShopeeAccount, account_uuid)
        if account is None or account.archived_at is not None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy tài khoản Shopee.")

        if campaign_uuid is not None:
            camp = await session.get(PublishCampaign, campaign_uuid)
            if camp is None:
                raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy lịch tự động.")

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
                    message="Gói VIP đã hết hạn. Chỉ tài khoản Shopee đầu tiên được phép tạo bài đăng.",
                    details={"account_id": str(account.id), "allowed_account_id": str(first_acc_id)},
                )

        target_machine_id = (payload.target_machine_id or "").strip()
        if target_machine_id:
            dev_exists = (
                await session.execute(
                    select(DesktopDevice.machine_id).where(
                        DesktopDevice.user_id == current_user.id,
                        DesktopDevice.machine_id == target_machine_id,
                    )
                )
            ).scalar_one_or_none()
            if dev_exists is None:
                raise AppError(
                    status_code=404,
                    code=ErrorCode.NOT_FOUND,
                    message="Không tìm thấy máy tính đích trong danh sách thiết bị đã ghép nối.",
                )

        settings_map = await load_publish_settings(session, current_user.id)
        setting_daily_quota = extract_setting_int(settings_map, "publish.default_daily_quota")
        eff_limit = compute_effective_account_limit(effective_plan, account.daily_quota, setting_daily_quota)
        default_hashtags = str(settings_map.get("publish.default_hashtags") or DEFAULT_HASHTAGS)
        caption_tpl = (
            payload.caption_template.strip()
            or str(settings_map.get("publish.caption_template") or DEFAULT_CAPTION_TEMPLATE)
        )

        resolved_slots: list[datetime] = []
        if payload.scheduled_slots:
            for dt in payload.scheduled_slots:
                resolved_slots.append(dt.replace(tzinfo=VN_TZ) if dt.tzinfo is None else dt)
        if len(resolved_slots) < len(unique_vid_ids):
            extra = generate_spread_times(
                payload.target_date,
                len(unique_vid_ids),
                start_hhmm=payload.start_time_hhmm,
                end_hhmm=payload.end_time_hhmm,
                jitter_minutes=payload.jitter_minutes,
            )
            if not resolved_slots:
                resolved_slots = extra
            else:
                resolved_slots.extend(extra[len(resolved_slots) :])

        vid_rows = (
            await session.execute(
                select(TiktokVideo).where(
                    TiktokVideo.user_id == current_user.id,
                    TiktokVideo.video_id.in_(unique_vid_ids),
                )
            )
        ).scalars().all()
        ch_ids = {v.channel_id for v in vid_rows if v.channel_id is not None}
        ch_info_map: dict[uuid.UUID, tuple[str, str]] = {}
        if ch_ids:
            ch_rows = (
                await session.execute(
                    select(TiktokChannel.id, TiktokChannel.handle, TiktokChannel.display_name).where(
                        TiktokChannel.user_id == current_user.id,
                        TiktokChannel.id.in_(ch_ids),
                    )
                )
            ).all()
            ch_info_map = {cid: (str(h or ""), str(dn or "")) for cid, h, dn in ch_rows}
        vid_by_id = {str(v.video_id): v for v in vid_rows}

        matched_map = (
            await load_confirmed_products_for_videos(session, current_user.id, list(vid_by_id.keys()))
            if payload.auto_attach_product
            else {}
        )

        remaining_by_day: dict[date, int] = {}

        async def _remaining_for_day(day: date) -> int:
            if day in remaining_by_day:
                return remaining_by_day[day]
            await acquire_publish_quota_lock(session, account.id, day)
            pub_cnt = int(
                (
                    await session.execute(
                        select(UsageDailyAccount.publish_count).where(
                            UsageDailyAccount.user_id == current_user.id,
                            UsageDailyAccount.account_id == account.id,
                            UsageDailyAccount.usage_date == day,
                        )
                    )
                ).scalar_one_or_none()
                or 0
            )
            pend_cnt = int(
                (
                    await session.execute(
                        select(func.count(PublishJob.id)).where(
                            PublishJob.user_id == current_user.id,
                            PublishJob.account_id == account.id,
                            PublishJob.target_date == day,
                            PublishJob.status.in_(ACTIVE_PUBLISH_STATUSES),
                        )
                    )
                ).scalar_one()
                or 0
            )
            rem = max(0, eff_limit - (pub_cnt + pend_cnt))
            remaining_by_day[day] = rem
            return rem

        created_jobs: list[PublishJobResponse] = []
        errors: list[str] = []
        skipped_count = 0

        for idx, vid_id in enumerate(unique_vid_ids):
            vid = vid_by_id.get(vid_id)
            if vid is None:
                skipped_count += 1
                errors.append(f"Không tìm thấy video {vid_id}.")
                continue

            asset_id = (vid.latest_render_asset_id or vid.asset_id or "").strip()
            if not asset_id or vid.local_status == "REMOTE":
                skipped_count += 1
                errors.append(f"Video {vid_id} chưa được tải/Mix về máy tính.")
                continue
            if target_machine_id:
                await session.execute(
                    update(MediaAsset)
                    .where(
                        MediaAsset.user_id == current_user.id,
                        MediaAsset.device_machine_id == target_machine_id,
                        MediaAsset.asset_id == asset_id,
                    )
                    .values(created_at=func.now())
                )

            slot_dt = resolved_slots[idx]
            slot_day = vn_date_of(slot_dt)
            rem = await _remaining_for_day(slot_day)
            if rem <= 0:
                skipped_count += 1
                errors.append(
                    f"Tài khoản '{account.name}' đã hết hạn mức đăng bài ngày {slot_day.isoformat()} (giới hạn {eff_limit})."
                )
                continue

            prods = matched_map.get(vid_id, [])[:MAX_CART_PRODUCTS]
            prods_dicts = [p.model_dump() for p in prods]
            first_title = prods[0].title if prods else ""
            ch_handle, ch_name = ch_info_map.get(vid.channel_id, ("", "")) if vid.channel_id else ("", "")
            caption = build_publish_caption(
                caption_tpl,
                product_title=first_title,
                video_caption=vid.description,
                hashtags=default_hashtags,
                products=prods_dicts,
                channel_handle=ch_handle,
                channel_name=ch_name,
            )

            job = PublishJob(
                user_id=current_user.id,
                idempotency_key="",
                account_id=account.id,
                campaign_id=campaign_uuid,
                tiktok_video_id=vid.video_id,
                local_asset_id=asset_id,
                target_machine_id=target_machine_id or None,
                caption=caption,
                shopee_products_json=[p.model_dump() for p in prods],
                status="SCHEDULED",
                checkpoint="QUEUED",
                target_date=slot_day,
                scheduled_at=slot_dt,
            )
            session.add(job)
            await session.flush()

            transition = PublishJobTransition(
                user_id=current_user.id,
                job_id=job.id,
                from_status="",
                to_status="SCHEDULED",
                checkpoint="QUEUED",
                note=f"Batch scheduled for {slot_day.isoformat()}",
            )
            session.add(transition)
            await session.flush()
            remaining_by_day[slot_day] = rem - 1
            created_jobs.append(serialize_publish_job(job, account_name=account.name, transitions=[transition]))

        batch_resp = BatchCreatePublishJobsResponse(
            created_count=len(created_jobs),
            skipped_count=skipped_count,
            jobs=created_jobs,
            errors=errors,
        )

    if created_jobs or errors:
        lvl = "SUCCESS" if not errors else ("ERROR" if not created_jobs else "WARNING")
        await log_activity(
            current_user.id,
            area="publish",
            level=lvl,
            action_status="SCHEDULED" if created_jobs else "FAILED",
            message=f"Lên lịch đăng hàng loạt cho '{account.name}': {len(created_jobs)} bài tạo mới, {skipped_count} bỏ qua, {len(errors)} lỗi.",
            account_name=account.name,
        )
    return batch_resp
