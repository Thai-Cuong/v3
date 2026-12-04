"""SSOT MixService: single-video FFmpeg Mix dispatch over Desktop PC Tunnel with global FFmpeg settings merge."""

from __future__ import annotations

import contextlib
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.models.auth import User
from app.models.studio import MediaAsset, MixPreset, RenderJob
from app.models.tiktok import TiktokVideo
from app.schemas.studio import RenderJobResultItem, TestPresetRequest
from app.services.infra.activity_log import log_activity
from app.services.infra.egress_client import TunnelHubProtocol
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.task_tracker import finish_task, upsert_task
from app.services.studio.media_gc import (
    is_missing_local_asset_error,
    prune_superseded_renders,
    trigger_missing_asset_sync,
)
from app.services.studio.mix_options import build_effective_mix_options
from app.services.studio.presets import parse_studio_uuid


async def resolve_source_asset_machine(
    session: AsyncSession,
    user_id: uuid.UUID,
    video: TiktokVideo,
    tunnel: TunnelHubProtocol,
) -> tuple[MediaAsset, str]:
    """Verify video is downloaded (else 409 ASSET_NOT_DOWNLOADED) and pick target_machine_id holding the file."""
    if video.local_status == "REMOTE" or not video.asset_id:
        raise AppError(
            status_code=409,
            code=ErrorCode.ASSET_NOT_DOWNLOADED,
            message="Video chưa được tải về máy tính. Vui lòng tải video về máy trước khi Mix.",
            details={"video_id": str(video.video_id), "local_status": video.local_status},
        )

    assets = list(
        (
            await session.execute(
                select(MediaAsset)
                .where(
                    MediaAsset.user_id == user_id,
                    MediaAsset.asset_id == video.asset_id,
                    MediaAsset.kind == "SOURCE",
                )
                .order_by(MediaAsset.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    if not assets:
        raise AppError(
            status_code=409,
            code=ErrorCode.ASSET_NOT_DOWNLOADED,
            message="Không tìm thấy tệp video gốc trên máy tính. Vui lòng tải lại video.",
            details={"video_id": str(video.video_id), "asset_id": video.asset_id},
        )

    is_online_fn = getattr(tunnel, "is_online", None)
    if callable(is_online_fn):
        for asset in assets:
            if is_online_fn(user_id, asset.device_machine_id):
                return asset, asset.device_machine_id
    return assets[0], assets[0].device_machine_id


async def run_mix_for_video(
    session: AsyncSession,
    user: User,
    *,
    video_id: str,
    preset_id: uuid.UUID | None,
    preset_name: str,
    params: dict[str, Any],
    tunnel: TunnelHubProtocol,
    realtime: RealtimeHub,
    suppress_progress: bool = False,
    existing_render_job_id: uuid.UUID | None = None,
) -> RenderJobResultItem:
    """SSOT Mix execution merging user_settings FFmpeg params (hw_accel, crf, preset, threads, fps)."""
    async with with_tenant_tx(session, user.id):
        video = (
            await session.execute(
                select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == video_id)
            )
        ).scalar_one_or_none()
        if video is None:
            raise AppError(
                status_code=404,
                code=ErrorCode.NOT_FOUND,
                message=f"Không tìm thấy video {video_id}.",
                details={"video_id": video_id},
            )
        source_asset, target_machine_id = await resolve_source_asset_machine(session, user.id, video, tunnel)
        go_options = await build_effective_mix_options(session, user.id, params)
        rjob: RenderJob | None = None
        if existing_render_job_id is not None:
            rjob = await session.get(RenderJob, existing_render_job_id)
        if rjob is not None:
            rjob.device_machine_id = target_machine_id
            rjob.status = "RUNNING"
            rjob.error = ""
            rjob.updated_at = datetime.now(UTC)
        else:
            rjob = RenderJob(
                user_id=user.id,
                video_id=video.video_id,
                preset_id=preset_id,
                device_machine_id=target_machine_id,
                status="RUNNING",
            )
            session.add(rjob)
        await session.flush()
        await session.refresh(rjob)
    await session.commit()

    if not suppress_progress:
        mix_msg = f"Đang Mix video bằng mẫu {preset_name}..."
        await upsert_task(
            user.id,
            task_id=f"mix_{video.video_id}",
            kind="mix",
            label=f"Mix video #{str(video.video_id)[-6:]}",
            status="running",
            detail=mix_msg,
            progress=45,
            realtime=realtime,
        )
        await realtime.emit(
            user.id,
            "mix.progress",
            {
                "render_job_id": str(rjob.id),
                "video_id": str(video.video_id),
                "device_machine_id": target_machine_id,
                "status": "RUNNING",
                "progress": 45,
                "message": mix_msg,
            },
        )

    dst_asset_id = f"rnd_{rjob.id.hex[:16]}"
    try:
        rpc_res = await tunnel.dispatch(
            user_id=user.id,
            action="mix",
            payload={
                "src_asset_id": source_asset.asset_id,
                "dst_asset_id": dst_asset_id,
                "options": go_options,
            },
            target_machine_id=target_machine_id,
            timeout_sec=300.0,
        )
    except Exception as exc:
        err_msg = str(exc)[:500]
        now = datetime.now(UTC)
        async with with_tenant_tx(session, user.id):
            db_rjob = await session.get(RenderJob, rjob.id)
            if db_rjob is not None:
                db_rjob.status = "FAILED"
                db_rjob.error = err_msg
                db_rjob.updated_at = now
            db_vid = (
                await session.execute(
                    select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == video_id)
                )
            ).scalar_one_or_none()
            if db_vid is not None:
                db_vid.mix_status = "FAILED"
                db_vid.updated_at = now
            await session.flush()
        await session.commit()
        if is_missing_local_asset_error(err_msg):
            await trigger_missing_asset_sync(
                tunnel,
                user_id=user.id,
                machine_id=target_machine_id,
                realtime_hub=realtime,
            )
        if not suppress_progress:
            await finish_task(
                user.id,
                task_id=f"mix_{video.video_id}",
                kind="mix",
                label=f"Mix video #{str(video.video_id)[-6:]}",
                status="error",
                detail=err_msg,
                realtime=realtime,
            )
            await realtime.emit(
                user.id,
                "mix.progress",
                {
                    "render_job_id": str(rjob.id),
                    "video_id": str(video.video_id),
                    "device_machine_id": target_machine_id,
                    "status": "FAILED",
                    "progress": 100,
                    "error": err_msg,
                    "message": err_msg,
                },
            )
        return RenderJobResultItem(
            render_job_id=str(rjob.id),
            video_id=str(video.video_id),
            preset_id=str(preset_id) if preset_id else None,
            preset_name=preset_name,
            device_machine_id=target_machine_id,
            status="FAILED",
            error=err_msg,
        )

    raw_data = rpc_res.get("data")
    data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else rpc_res
    out_asset_id = str(data.get("asset_id") or data.get("output_asset_id") or dst_asset_id).strip()
    byte_size = int(data.get("file_size") or data.get("byte_size") or 0)
    duration_ms = int(data.get("duration_ms") or source_asset.duration_ms or 0)
    md5_val = str(data.get("md5") or "").strip()
    sha256_val = str(data.get("sha256") or "").strip()
    width = int(data.get("width") or source_asset.width or 0)
    height = int(data.get("height") or source_asset.height or 0)
    done_at = datetime.now(UTC)

    async with with_tenant_tx(session, user.id):
        await session.execute(
            pg_insert(MediaAsset)
            .values(
                user_id=user.id,
                asset_id=out_asset_id,
                kind="RENDER",
                device_machine_id=target_machine_id,
                byte_size=byte_size,
                md5=md5_val,
                sha256=sha256_val,
                duration_ms=duration_ms,
                width=width,
                height=height,
                created_at=done_at,
            )
            .on_conflict_do_update(
                index_elements=["user_id", "device_machine_id", "asset_id"],
                set_={
                    "kind": "RENDER",
                    "byte_size": byte_size,
                    "md5": md5_val,
                    "sha256": sha256_val,
                    "duration_ms": duration_ms,
                    "width": width,
                    "height": height,
                },
            )
        )
        db_rjob = await session.get(RenderJob, rjob.id)
        if db_rjob is not None:
            db_rjob.status = "COMPLETED"
            db_rjob.output_asset_id = out_asset_id
            db_rjob.byte_size = byte_size
            db_rjob.duration_ms = duration_ms
            db_rjob.error = ""
            db_rjob.updated_at = done_at

        db_vid = (
            await session.execute(
                select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == video_id)
            )
        ).scalar_one_or_none()
        if db_vid is not None:
            db_vid.local_status = "MIXED"
            db_vid.mix_status = "MIXED"
            db_vid.latest_render_id = rjob.id
            db_vid.latest_render_asset_id = out_asset_id
            db_vid.last_preset_name = preset_name
            db_vid.updated_at = done_at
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

    if not suppress_progress:
        done_mix_msg = f"Đã Mix xong video ({preset_name})."
        await finish_task(
            user.id,
            task_id=f"mix_{video.video_id}",
            kind="mix",
            label=f"Mix video #{str(video.video_id)[-6:]}",
            status="done",
            detail=done_mix_msg,
            realtime=realtime,
        )
        await realtime.emit(
            user.id,
            "mix.progress",
            {
                "render_job_id": str(rjob.id),
                "video_id": str(video.video_id),
                "device_machine_id": target_machine_id,
                "status": "COMPLETED",
                "progress": 100,
                "message": done_mix_msg,
                "output_asset_id": out_asset_id,
            },
        )
    return RenderJobResultItem(
        render_job_id=str(rjob.id),
        video_id=str(video.video_id),
        preset_id=str(preset_id) if preset_id else None,
        preset_name=preset_name,
        device_machine_id=target_machine_id,
        status="COMPLETED",
        output_asset_id=out_asset_id,
        byte_size=byte_size,
        duration_ms=duration_ms,
    )


async def test_customer_mix_preset(
    session: AsyncSession,
    user: User,
    body: TestPresetRequest,
    *,
    tunnel: TunnelHubProtocol,
    realtime: RealtimeHub,
) -> RenderJobResultItem:
    """Test a MixPreset or custom params on 1 downloaded video; HARD BLOCK 409 ASSET_NOT_DOWNLOADED if REMOTE."""
    preset_uuid: uuid.UUID | None = None
    preset_name = "Custom Test"
    params: dict[str, Any] = dict(body.params or {})

    if body.preset_id:
        pid = parse_studio_uuid(body.preset_id, "preset_id")
        async with with_tenant_tx(session, user.id):
            preset = (
                await session.execute(
                    select(MixPreset).where(MixPreset.id == pid, MixPreset.user_id == user.id)
                )
            ).scalar_one_or_none()
            if preset is None:
                raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy preset mix.")
            preset_uuid = preset.id
            preset_name = preset.name
            if not params and isinstance(preset.params_json, dict):
                params = dict(preset.params_json)
        await session.commit()

    res = await run_mix_for_video(
        session,
        user,
        video_id=body.video_id.strip(),
        preset_id=preset_uuid,
        preset_name=preset_name,
        params=params,
        tunnel=tunnel,
        realtime=realtime,
    )
    if res.status == "COMPLETED":
        await log_activity(
            user.id,
            area="mix",
            level="SUCCESS",
            action_status="MIXED",
            message=f"Mix thử video thành công ({preset_name}).",
            video_id=res.video_id,
            job_id=uuid.UUID(res.render_job_id),
            realtime=realtime,
        )
    else:
        await log_activity(
            user.id,
            area="mix",
            level="ERROR",
            action_status="MIX_FAILED",
            message=f"Mix thử video thất bại ({preset_name}): {res.error or 'Lỗi xử lý FFmpeg.'}",
            video_id=res.video_id,
            job_id=uuid.UUID(res.render_job_id),
            realtime=realtime,
        )
    return res
