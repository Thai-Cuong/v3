"""Single-video execution runner for AutoPrepareManager (Download MP4 -> Default Mix)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import select

from app.core.database import with_tenant_tx
from app.models.auth import User
from app.models.studio import MixPreset
from app.models.tiktok import DownloadJob, TiktokChannel, TiktokVideo
from app.services.infra.activity_log import log_activity
from app.services.infra.egress_client import TunnelHubProtocol
from app.services.infra.realtime_hub import RealtimeHub
from app.services.studio.mix_service import run_mix_for_video
from app.services.studio.presets import ensure_default_presets
from app.services.tiktok.crawler_service import TiktokCrawlerService
from app.services.tiktok.download_service import execute_desktop_download

logger = logging.getLogger(__name__)

EmitProgressFn = Callable[..., Awaitable[None]]


async def run_prepare_single_video(
    *,
    user: User,
    video_id: str,
    target_machine_id: str | None,
    dl_sem: asyncio.Semaphore,
    mix_sem: asyncio.Semaphore,
    session_factory: Any,
    tunnel: TunnelHubProtocol,
    realtime: RealtimeHub,
    crawler: TiktokCrawlerService,
    emit_progress: EmitProgressFn,
) -> None:
    """Download MP4 (if REMOTE) then apply user's default MixPreset with SSOT FFmpeg settings."""
    try:
        async with session_factory() as session, with_tenant_tx(session, user.id):
            video = (
                await session.execute(
                    select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == video_id)
                )
            ).scalar_one_or_none()
            if video is None:
                return
            if video.local_status == "MIXED":
                await emit_progress(
                    realtime, user.id, video_id=video_id, stage="done", progress=100, message="Video đã được Mix sẵn sàng."
                )
                return
            ch_handle = ""
            if video.channel_id is not None:
                ch = await session.get(TiktokChannel, video.channel_id)
                if ch is not None:
                    ch_handle = ch.handle
            needs_download = video.local_status == "REMOTE" or not video.asset_id

        if needs_download:
            async with dl_sem:
                await emit_progress(
                    realtime, user.id, video_id=video_id, stage="downloading", progress=25, message="Đang tự động tải video về máy tính..."
                )
                async with session_factory() as session:
                    async with with_tenant_tx(session, user.id):
                        video = (
                            await session.execute(
                                select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == video_id)
                            )
                        ).scalar_one_or_none()
                        if video is None:
                            return
                        dl_job = DownloadJob(
                            user_id=user.id,
                            video_id=video.video_id,
                            device_machine_id=target_machine_id or "",
                            status="QUEUED",
                        )
                        session.add(dl_job)
                        await session.flush()
                        await session.refresh(dl_job)
                    await session.commit()

                    final_dl = await execute_desktop_download(
                        session,
                        user,
                        dl_job,
                        video,
                        channel_handle=ch_handle,
                        crawler=crawler,
                        tunnel=tunnel,
                        realtime=realtime,
                        target_machine_id=target_machine_id,
                        refresh_url=False,
                        suppress_progress=True,
                    )
                if final_dl.status != "COMPLETED":
                    err_msg = f"Tự động tải video thất bại: {final_dl.error or 'Không thể tải từ TikTok.'}"
                    await emit_progress(realtime, user.id, video_id=video_id, stage="error", progress=0, message=err_msg)
                    await log_activity(
                        user.id,
                        area="download",
                        level="ERROR",
                        action_status="DOWNLOAD_FAILED",
                        message=err_msg,
                        video_id=video_id,
                        job_id=dl_job.id,
                        session_factory=session_factory,
                        realtime=realtime,
                    )
                    return

        async with mix_sem:
            async with session_factory() as session:
                async with with_tenant_tx(session, user.id):
                    presets = await ensure_default_presets(session, user.id)
                    default_preset: MixPreset | None = next((p for p in presets if p.is_default), None)
                    if default_preset is None and presets:
                        default_preset = presets[0]
                    has_default_preset = default_preset is not None
                    preset_id = default_preset.id if default_preset is not None else None
                    preset_name = default_preset.name if default_preset is not None else "Mặc định"
                    preset_params = (
                        dict(default_preset.params_json)
                        if default_preset is not None and isinstance(default_preset.params_json, dict)
                        else {}
                    )
                await session.commit()

                if not has_default_preset:
                    await emit_progress(
                        realtime,
                        user.id,
                        video_id=video_id,
                        stage="done",
                        progress=100,
                        message="Đã tải xong video gốc (chưa cấu hình mẫu Mix mặc định).",
                    )
                    return

                await emit_progress(
                    realtime, user.id, video_id=video_id, stage="mixing", progress=65, message=f"Đang tự động Mix video ({preset_name})..."
                )
                mix_res = await run_mix_for_video(
                    session,
                    user,
                    video_id=video_id,
                    preset_id=preset_id,
                    preset_name=preset_name,
                    params=preset_params,
                    tunnel=tunnel,
                    realtime=realtime,
                    suppress_progress=True,
                )
            if mix_res.status != "COMPLETED":
                mix_err = f"Tự động Mix video thất bại: {mix_res.error or 'Lỗi xử lý video.'}"
                await emit_progress(realtime, user.id, video_id=video_id, stage="error", progress=0, message=mix_err)
                await log_activity(
                    user.id,
                    area="mix",
                    level="ERROR",
                    action_status="MIX_FAILED",
                    message=mix_err,
                    video_id=video_id,
                    session_factory=session_factory,
                    realtime=realtime,
                )
                return

        await emit_progress(
            realtime, user.id, video_id=video_id, stage="done", progress=100, message="Video đã tải và Mix hoàn tất, sẵn sàng lên lịch đăng."
        )
        await log_activity(
            user.id,
            area="mix",
            level="SUCCESS",
            action_status="MIXED",
            message=f"Tự động tải & Mix video hoàn tất ({preset_name}), sẵn sàng lên lịch đăng.",
            video_id=video_id,
            session_factory=session_factory,
            realtime=realtime,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("AutoPrepare failed for user=%s video=%s: %s", user.id, video_id, exc)
        err_msg = f"Tự động chuẩn bị video gặp lỗi: {str(exc)[:200]}"
        await emit_progress(realtime, user.id, video_id=video_id, stage="error", progress=0, message=err_msg)
        await log_activity(
            user.id,
            area="download",
            level="ERROR",
            action_status="FAILED",
            message=err_msg,
            video_id=video_id,
            session_factory=session_factory,
            realtime=realtime,
        )
