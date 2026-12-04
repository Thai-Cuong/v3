"""Quick-run pipeline: Download MP4 -> Mix (with SSOT FFmpeg settings) -> PublishJob."""

from __future__ import annotations

import contextlib
import uuid
from datetime import UTC, datetime
from typing import Any, Literal, cast

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.logging import get_correlation_id
from app.core.quota import quota_guard, vn_date_of, vn_today
from app.models.auth import User
from app.models.matching import ProductMatch, ShopeeProduct
from app.models.publishing import PublishJob, PublishJobTransition, UserSetting
from app.models.shopee import ShopeeAccount
from app.models.studio import MediaAsset, MixPreset, RenderJob
from app.models.tiktok import DownloadJob, TiktokChannel, TiktokProduct, TiktokVideo, TiktokVideoProduct
from app.schemas.library import QuickRunRequest, QuickRunResponse
from app.services.infra.activity_log import log_activity
from app.services.infra.egress_client import TunnelHubProtocol
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.task_tracker import finish_task, upsert_task
from app.services.publishing.slot_planner import acquire_publish_quota_lock
from app.services.studio.media_gc import (
    is_missing_local_asset_error,
    prune_superseded_renders,
    trigger_missing_asset_sync,
)
from app.services.studio.mix_options import build_effective_mix_options
from app.services.tiktok.crawler_service import TiktokCrawlerService
from app.services.tiktok.download_service import execute_desktop_download, sanitize_asset_id


def _parse_uuid(raw: str, label: str = "id") -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message=f"Giá trị {label} không hợp lệ.",
            details={"field": label, "value": raw},
        ) from exc


async def run_customer_quick_pipeline(
    session: AsyncSession,
    user: User,
    body: QuickRunRequest,
    *,
    arq_pool: Any,
    crawler: TiktokCrawlerService,
    tunnel: TunnelHubProtocol,
    realtime: RealtimeHub,
) -> QuickRunResponse:
    """Quick-run pipeline: Download MP4 (if REMOTE) -> Mix (if preset_id) -> Create/Schedule PublishJob (if account_id)."""
    steps_completed: list[str] = []
    download_job_id: str | None = None
    render_job_id: str | None = None
    publish_job_id: str | None = None

    async with with_tenant_tx(session, user.id):
        video = (
            await session.execute(
                select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == body.video_id)
            )
        ).scalar_one_or_none()
        if video is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy video trong thư viện.")
        ch_handle = ""
        if video.channel_id is not None:
            ch = await session.get(TiktokChannel, video.channel_id)
            if ch is not None:
                ch_handle = ch.handle
    await session.commit()

    uid = user.id
    vid_str = str(video.video_id)
    await realtime.emit(
        uid,
        "pipeline.progress",
        {
            "video_id": vid_str,
            "step": "START",
            "stage": "downloading" if (video.local_status == "REMOTE" or not video.asset_id) else "mixing",
            "status": "RUNNING",
            "progress": 15,
            "message": "Đang bắt đầu chạy nhanh quy trình video...",
        },
    )
    current_area = "download"
    await upsert_task(
        uid,
        task_id=f"pipeline_{vid_str}",
        kind="pipeline",
        label=f"Chạy nhanh #{vid_str[-6:]}",
        status="running",
        detail="Đang bắt đầu chạy nhanh quy trình video...",
        progress=15,
        realtime=realtime,
    )
    try:
        # Step 1: Download if REMOTE
        if video.local_status == "REMOTE" or not video.asset_id:
            current_area = "download"
            async with with_tenant_tx(session, user.id):
                dl_job = DownloadJob(
                    user_id=user.id,
                    video_id=video.video_id,
                    device_machine_id=body.target_machine_id or "",
                    status="QUEUED",
                )
                session.add(dl_job)
                await session.flush()
                await session.refresh(dl_job)
            await session.commit()

            done_dl = await execute_desktop_download(
                session,
                user,
                dl_job,
                video,
                channel_handle=ch_handle,
                crawler=crawler,
                tunnel=tunnel,
                realtime=realtime,
                target_machine_id=body.target_machine_id,
                suppress_progress=True,
            )
            download_job_id = str(done_dl.id)
            if done_dl.status != "COMPLETED":
                raise AppError(
                    status_code=502,
                    code="DOWNLOAD_FAILED",
                    message=f"Tải video về PC thất bại: {done_dl.error}",
                    details={"download_job_id": download_job_id},
                )
            steps_completed.append("download")

        # Reload video
        async with with_tenant_tx(session, user.id):
            video = (
                await session.execute(
                    select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == body.video_id)
                )
            ).scalar_one()
        await session.commit()

        # Step 2: Mix if preset_id provided (SSOT merge of FFmpeg settings from Settings Tab 1)
        selected_preset_id: uuid.UUID | None = None
        resolved_target_machine_id = (body.target_machine_id or "").strip()
        if body.preset_id:
            current_area = "mix"
            pid = _parse_uuid(body.preset_id, "preset_id")
            async with with_tenant_tx(session, user.id):
                preset = (
                    await session.execute(
                        select(MixPreset).where(MixPreset.id == pid, MixPreset.user_id == user.id)
                    )
                ).scalar_one_or_none()
                if preset is None:
                    raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy preset mix.")
                selected_preset_id = preset.id
                source_asset = (
                    await session.execute(
                        select(MediaAsset)
                        .where(
                            MediaAsset.user_id == user.id,
                            MediaAsset.asset_id == video.asset_id,
                            MediaAsset.kind == "SOURCE",
                        )
                        .order_by(MediaAsset.created_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if source_asset is None:
                    raise AppError(
                        status_code=409,
                        code=ErrorCode.ASSET_NOT_DOWNLOADED,
                        message="Video chưa được tải về máy tính (không có SOURCE asset).",
                        details={"video_id": video.video_id},
                    )
                go_options = await build_effective_mix_options(session, user.id, preset.params_json)
                target_mid = source_asset.device_machine_id
                if not resolved_target_machine_id:
                    resolved_target_machine_id = target_mid
                rjob = RenderJob(
                    user_id=user.id,
                    video_id=video.video_id,
                    preset_id=preset.id,
                    device_machine_id=target_mid,
                    status="RUNNING",
                )
                session.add(rjob)
                await session.flush()
                await session.refresh(rjob)
            await session.commit()

            await realtime.emit(
                user.id,
                "pipeline.progress",
                {
                    "video_id": video.video_id,
                    "step": "MIX",
                    "stage": "mixing",
                    "status": "RUNNING",
                    "progress": 60,
                    "message": f"Đang Mix video bằng mẫu {preset.name}...",
                },
            )

            dst_asset_id = sanitize_asset_id(f"rnd_{rjob.id.hex[:16]}")
            try:
                rpc_res = await tunnel.dispatch(
                    user_id=user.id,
                    action="mix",
                    payload={
                        "src_asset_id": source_asset.asset_id,
                        "dst_asset_id": dst_asset_id,
                        "options": go_options,
                    },
                    target_machine_id=target_mid,
                    timeout_sec=300.0,
                )
            except Exception as exc:
                err_msg = str(exc)[:500]
                async with with_tenant_tx(session, user.id):
                    db_rjob = await session.get(RenderJob, rjob.id)
                    if db_rjob is not None:
                        db_rjob.status = "FAILED"
                        db_rjob.error = err_msg
                        db_rjob.updated_at = datetime.now(UTC)
                    db_vid = (
                        await session.execute(
                            select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == video.video_id)
                        )
                    ).scalar_one_or_none()
                    if db_vid is not None:
                        db_vid.mix_status = "FAILED"
                        db_vid.updated_at = datetime.now(UTC)
                    await session.flush()
                await session.commit()
                if is_missing_local_asset_error(err_msg):
                    await trigger_missing_asset_sync(
                        tunnel,
                        user_id=user.id,
                        machine_id=target_mid,
                        realtime_hub=realtime,
                    )
                    raise AppError(
                        status_code=409,
                        code="LOCAL_ASSET_MISSING",
                        message=f"Tệp nguồn cục bộ trên PC không còn tồn tại ({err_msg}). Đã đồng bộ lại trạng thái thư viện.",
                        details={"render_job_id": str(rjob.id)},
                    ) from exc
                raise AppError(
                    status_code=502,
                    code="MIX_FAILED",
                    message=f"Mix video trên PC thất bại: {err_msg}",
                    details={"render_job_id": str(rjob.id)},
                ) from exc

            raw_mix_data = rpc_res.get("data")
            data: dict[str, Any] = raw_mix_data if isinstance(raw_mix_data, dict) else rpc_res
            out_asset_id = str(data.get("asset_id") or data.get("output_asset_id") or dst_asset_id).strip()
            mix_byte_size = int(data.get("file_size") or data.get("byte_size") or 0)
            done_at = datetime.now(UTC)

            async with with_tenant_tx(session, user.id):
                await session.execute(
                    pg_insert(MediaAsset)
                    .values(
                        user_id=user.id,
                        asset_id=out_asset_id,
                        kind="RENDER",
                        device_machine_id=target_mid,
                        byte_size=mix_byte_size,
                        md5=str(data.get("md5") or ""),
                        sha256=str(data.get("sha256") or ""),
                        duration_ms=int(data.get("duration_ms") or 0),
                        width=int(data.get("width") or 0),
                        height=int(data.get("height") or 0),
                        created_at=done_at,
                    )
                    .on_conflict_do_update(
                        index_elements=["user_id", "device_machine_id", "asset_id"],
                        set_={"kind": "RENDER", "byte_size": mix_byte_size},
                    )
                )
                db_rjob = await session.get(RenderJob, rjob.id)
                if db_rjob is not None:
                    db_rjob.status = "COMPLETED"
                    db_rjob.output_asset_id = out_asset_id
                    db_rjob.byte_size = mix_byte_size
                    db_rjob.duration_ms = int(data.get("duration_ms") or 0)
                    db_rjob.updated_at = done_at
                db_vid = (
                    await session.execute(
                        select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == video.video_id)
                    )
                ).scalar_one()
                db_vid.local_status = "MIXED"
                db_vid.mix_status = "MIXED"
                db_vid.latest_render_id = rjob.id
                db_vid.latest_render_asset_id = out_asset_id
                db_vid.last_preset_name = preset.name
                db_vid.updated_at = done_at
                video = db_vid
                await session.flush()
            await session.commit()
            with contextlib.suppress(Exception):
                await prune_superseded_renders(
                    session,
                    user.id,
                    video_id=video.video_id,
                    keep_asset_id=out_asset_id,
                    tunnel=tunnel,
                )
            render_job_id = str(rjob.id)
            steps_completed.append("mix")

        # Step 3: Create / Schedule PublishJob if account_id provided
        if body.account_id:
            current_area = "publish"
            acc_id = _parse_uuid(body.account_id, "account_id")
            now_utc = datetime.now(UTC)
            sched_at = body.scheduled_at or now_utc
            target_date = vn_date_of(sched_at) if body.scheduled_at else vn_today()
            enqueue_immediate = body.scheduled_at is None

            if session.in_transaction():
                await session.commit()

            async with with_tenant_tx(session, user.id):
                acc = (
                    await session.execute(
                        select(ShopeeAccount).where(
                            ShopeeAccount.id == acc_id,
                            ShopeeAccount.user_id == user.id,
                            ShopeeAccount.archived_at.is_(None),
                        )
                    )
                ).scalar_one_or_none()
                if acc is None:
                    raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy tài khoản Shopee.")

                setting_quota_raw = (
                    await session.execute(
                        select(UserSetting.value_json).where(
                            UserSetting.user_id == user.id,
                            UserSetting.key == "publish.default_daily_quota",
                        )
                    )
                ).scalar_one_or_none()
                user_setting_quota = (
                    int(setting_quota_raw) if isinstance(setting_quota_raw, int) and setting_quota_raw > 0 else None
                )

                await acquire_publish_quota_lock(session, acc.id, target_date)
                _, _, target_date = await quota_guard.check_publish_quota_for_date(
                    session,
                    user,
                    acc.id,
                    sched_at,
                    account_daily_quota=acc.daily_quota,
                    user_setting_daily_quota=user_setting_quota,
                )

                matched_rows = (
                    await session.execute(
                        select(ShopeeProduct)
                        .join(ProductMatch, ProductMatch.shopee_product_id == ShopeeProduct.id)
                        .join(TiktokProduct, TiktokProduct.id == ProductMatch.tiktok_product_id)
                        .join(
                            TiktokVideoProduct,
                            (TiktokVideoProduct.user_id == TiktokProduct.user_id)
                            & (TiktokVideoProduct.product_id == TiktokProduct.product_id),
                        )
                        .where(
                            TiktokVideoProduct.user_id == user.id,
                            TiktokVideoProduct.video_id == video.video_id,
                            ProductMatch.status == "CONFIRMED",
                        )
                        .limit(5)
                    )
                ).scalars().all()
                products_json: list[dict[str, Any]] = [
                    {
                        "item_id": str(sp.item_id),
                        "shop_id": str(sp.shop_id),
                        "title": sp.title,
                        "price_vnd": int(sp.price_vnd),
                        "comm_rate": float(sp.comm_rate),
                    }
                    for sp in matched_rows
                ]

                pjob = PublishJob(
                    user_id=user.id,
                    idempotency_key=f"quickrun:{video.video_id}:{acc.id}:{uuid.uuid4().hex[:8]}",
                    account_id=acc.id,
                    tiktok_video_id=video.video_id,
                    local_asset_id=video.latest_render_asset_id or video.asset_id,
                    target_machine_id=resolved_target_machine_id or None,
                    preset_id=selected_preset_id,
                    caption=(body.caption.strip() or video.description[:150]),
                    shopee_products_json=products_json,
                    status="SCHEDULED",
                    checkpoint="QUEUED",
                    target_date=target_date,
                    scheduled_at=sched_at,
                )
                session.add(pjob)
                await session.flush()
                session.add(
                    PublishJobTransition(
                        user_id=user.id,
                        job_id=pjob.id,
                        from_status="",
                        to_status="SCHEDULED",
                        checkpoint="QUEUED",
                        note=f"Created via pipeline/quick-run (target_date={target_date.isoformat()})",
                    )
                )
                await session.flush()
                await session.refresh(pjob)
                publish_job_id = str(pjob.id)
            await session.commit()

            if enqueue_immediate and publish_job_id:
                enqueue_fn = getattr(arq_pool, "enqueue_job", None)
                if arq_pool is not None and callable(enqueue_fn):
                    with contextlib.suppress(Exception):
                        await enqueue_fn(
                            "execute_publish_job",
                            publish_job_id,
                            str(user.id),
                            correlation_id=get_correlation_id() or None,
                            _job_id=f"pub:{publish_job_id}:a0",
                        )
            steps_completed.append("publish")
    except BaseException as exc:
        err_msg = exc.message if isinstance(exc, AppError) else (str(exc) or type(exc).__name__)
        await finish_task(
            uid,
            task_id=f"pipeline_{vid_str}",
            kind="pipeline",
            label=f"Chạy nhanh #{vid_str[-6:]}",
            status="error",
            detail=f"Chạy nhanh gặp lỗi: {err_msg[:300]}",
            realtime=realtime,
        )
        await realtime.emit(
            uid,
            "pipeline.progress",
            {
                "video_id": vid_str,
                "step": "ERROR",
                "stage": "error",
                "status": "FAILED",
                "progress": 0,
                "error": err_msg[:300],
                "message": f"Chạy nhanh gặp lỗi: {err_msg[:300]}",
            },
        )
        await log_activity(
            uid,
            area=current_area,
            level="ERROR",
            action_status="FAILED",
            message=f"Chạy nhanh quy trình video gặp lỗi: {err_msg[:300]}",
            video_id=vid_str,
            realtime=realtime,
        )
        raise

    step_label = ", ".join(steps_completed) if steps_completed else "kiểm tra"
    await finish_task(
        uid,
        task_id=f"pipeline_{vid_str}",
        kind="pipeline",
        label=f"Chạy nhanh #{vid_str[-6:]}",
        status="done",
        detail=f"Chạy nhanh hoàn tất ({step_label}).",
        realtime=realtime,
    )
    await realtime.emit(
        uid,
        "pipeline.progress",
        {
            "video_id": vid_str,
            "step": "DONE",
            "stage": "done",
            "status": "COMPLETED",
            "progress": 100,
            "message": f"Chạy nhanh hoàn tất ({step_label}).",
            "steps_completed": steps_completed,
        },
    )
    await log_activity(
        uid,
        area=current_area,
        level="SUCCESS",
        action_status="COMPLETED",
        message=f"Chạy nhanh quy trình video hoàn tất ({step_label}).",
        video_id=vid_str,
        job_id=uuid.UUID(publish_job_id) if publish_job_id else None,
        realtime=realtime,
    )
    return QuickRunResponse(
        video_id=str(video.video_id),
        download_job_id=download_job_id,
        render_job_id=render_job_id,
        publish_job_id=publish_job_id,
        local_status=cast(
            Literal["REMOTE", "DOWNLOADED", "MIXED"],
            video.local_status if video.local_status in ("REMOTE", "DOWNLOADED", "MIXED") else "REMOTE",
        ),
        asset_id=video.asset_id,
        latest_render_asset_id=video.latest_render_asset_id,
        steps_completed=steps_completed,
    )
