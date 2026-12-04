"""0-Byte VPS Desktop MP4 download execution with 1-time cdn_expired auto-refresh retry."""

from __future__ import annotations

import inspect
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.models.auth import User
from app.models.studio import MediaAsset
from app.models.tiktok import DownloadJob, TiktokVideo
from app.schemas.library import DownloadJobItem
from app.services.infra.egress_client import TunnelHubProtocol
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.task_tracker import finish_task, upsert_task
from app.services.tiktok.crawler_service import TiktokCrawlerService
from app.services.tiktok.url_refresh_service import (
    RefreshPlayUrlOutcome,
    refresh_video_play_url,
    refresh_video_play_url_detailed,
)

__all__ = [
    "RefreshPlayUrlOutcome",
    "dispatch_download_rpc",
    "execute_desktop_download",
    "is_cdn_expired_error",
    "refresh_video_play_url",
    "refresh_video_play_url_detailed",
    "resolve_target_machine_id",
    "sanitize_asset_id",
    "serialize_download_job",
]

_ASSET_ID_SAFE_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def serialize_download_job(job: DownloadJob) -> DownloadJobItem:
    return DownloadJobItem(
        id=str(job.id),
        video_id=str(job.video_id),
        device_machine_id=job.device_machine_id,
        status=job.status,
        asset_id=job.asset_id,
        byte_size=int(job.byte_size),
        error=job.error,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


def sanitize_asset_id(raw: str) -> str:
    cleaned = _ASSET_ID_SAFE_RE.sub("_", raw.strip()).strip("_")
    return (cleaned or f"asset_{uuid.uuid4().hex[:12]}")[:64]


def resolve_target_machine_id(
    tunnel: TunnelHubProtocol,
    user_id: uuid.UUID,
    explicit_machine_id: str | None,
) -> str:
    if explicit_machine_id and explicit_machine_id.strip():
        return explicit_machine_id.strip()
    getter = getattr(tunnel, "get_online_devices", None)
    if callable(getter):
        devices = getter(user_id)
        if isinstance(devices, list) and devices:
            ordered = sorted(
                (d for d in devices if isinstance(d, dict) and d.get("machine_id")),
                key=lambda d: str(d.get("connected_at") or ""),
            )
            if ordered:
                return str(ordered[0]["machine_id"]).strip()
    return ""


def is_cdn_expired_error(err_msg: str) -> bool:
    """Detect expired TikTok CDN MP4 URL errors (~6h TTL) eligible for 1-time auto-refresh retry."""
    low = (err_msg or "").lower()
    return (
        "cdn_expired" in low
        or "http 403" in low
        or "http 410" in low
        or "http 401" in low
        or "http 404" in low
        or "unexpected content-type" in low
    )


async def dispatch_download_rpc(
    tunnel: TunnelHubProtocol,
    *,
    user_id: uuid.UUID,
    payload: dict[str, Any],
    target_machine_id: str | None,
    timeout_sec: float,
    message_id: str,
) -> dict[str, Any]:
    """Dispatch `download` RPC passing a fresh `message_id` when supported by the tunnel implementation."""
    dispatch_fn: Any = tunnel.dispatch
    supports_message_id = False
    try:
        sig = inspect.signature(dispatch_fn)
        supports_message_id = "message_id" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
    except (TypeError, ValueError):
        supports_message_id = False

    if supports_message_id:
        res = await dispatch_fn(
            user_id=user_id,
            action="download",
            payload=payload,
            target_machine_id=target_machine_id,
            timeout_sec=timeout_sec,
            message_id=message_id,
        )
    else:
        res = await tunnel.dispatch(
            user_id=user_id,
            action="download",
            payload=payload,
            target_machine_id=target_machine_id,
            timeout_sec=timeout_sec,
        )
    return dict(res) if isinstance(res, dict) else {}


async def _mark_download_failed(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    job: DownloadJob,
    video_id: str,
    err_msg: str,
    realtime: RealtimeHub,
    suppress_progress: bool,
) -> DownloadJob:
    async with with_tenant_tx(session, user_id):
        db_job = await session.get(DownloadJob, job.id)
        if db_job is not None:
            db_job.status = "FAILED"
            db_job.error = err_msg
            db_job.updated_at = datetime.now(UTC)
            await session.flush()
            job = db_job
    await session.commit()
    if not suppress_progress:
        await finish_task(
            user_id,
            task_id=f"download_{video_id}",
            kind="download",
            label=f"Tải MP4 #{str(video_id)[-6:]}",
            status="error",
            detail=err_msg,
            realtime=realtime,
        )
        await realtime.emit(
            user_id,
            "download.progress",
            {
                "job_id": str(job.id),
                "video_id": video_id,
                "status": "FAILED",
                "progress": 100,
                "error": err_msg,
                "message": err_msg,
            },
        )
    return job


async def execute_desktop_download(
    session: AsyncSession,
    user: User,
    job: DownloadJob,
    video: TiktokVideo,
    *,
    channel_handle: str,
    crawler: TiktokCrawlerService,
    tunnel: TunnelHubProtocol,
    realtime: RealtimeHub,
    target_machine_id: str | None = None,
    refresh_url: bool = False,
    suppress_progress: bool = False,
) -> DownloadJob:
    """Dispatch `download` RPC to ShopeeVideo.exe (0 bytes MP4 on VPS) with 1-time `cdn_expired` auto-refresh retry."""
    play_url = video.play_url.strip()
    effective_tt_chain = video.tt_chain_token.strip()
    resolved_machine_id = resolve_target_machine_id(tunnel, user.id, target_machine_id)

    if refresh_url or not play_url:
        play_url, _, refreshed_tt_chain, _, _, _ = await refresh_video_play_url(
            session,
            user,
            video,
            channel_handle=channel_handle,
            crawler=crawler,
            target_machine_id=resolved_machine_id or None,
            force_page_refetch=False,
        )
        if refreshed_tt_chain:
            effective_tt_chain = refreshed_tt_chain

    now = datetime.now(UTC)
    async with with_tenant_tx(session, user.id):
        db_job = await session.get(DownloadJob, job.id)
        if db_job is not None:
            db_job.status = "DOWNLOADING"
            if resolved_machine_id:
                db_job.device_machine_id = resolved_machine_id
            db_job.error = ""
            db_job.updated_at = now
            await session.flush()
    await session.commit()

    if not suppress_progress:
        vid_label = f"Tải MP4 #{str(video.video_id)[-6:]}"
        await upsert_task(
            user.id,
            task_id=f"download_{video.video_id}",
            kind="download",
            label=vid_label,
            status="running",
            detail="Đang tải video MP4 về máy tính...",
            progress=35,
            realtime=realtime,
        )
        await realtime.emit(
            user.id,
            "download.progress",
            {
                "job_id": str(job.id),
                "video_id": video.video_id,
                "status": "DOWNLOADING",
                "progress": 35,
                "message": "Đang tải video MP4 về máy tính...",
            },
        )

    asset_id = sanitize_asset_id(f"src_{video.video_id}")
    rpc_payload: dict[str, Any] = {
        "asset_id": asset_id,
        "cdn_url": play_url,
        "tt_chain_token": effective_tt_chain,
        "video_id": str(video.video_id),
        "url": play_url,
    }

    try:
        rpc_res = await dispatch_download_rpc(
            tunnel,
            user_id=user.id,
            payload=rpc_payload,
            target_machine_id=resolved_machine_id or None,
            timeout_sec=300.0,
            message_id=f"dl_{job.id.hex}_1",
        )
    except Exception as exc:
        first_err = str(exc)
        if not refresh_url and is_cdn_expired_error(first_err):
            if not suppress_progress:
                refresh_msg = "Link tải MP4 đã hết hạn (~6 giờ) — đang tự động đổi link mới và tải lại..."
                await upsert_task(
                    user.id,
                    task_id=f"download_{video.video_id}",
                    kind="download",
                    label=f"Tải MP4 #{str(video.video_id)[-6:]}",
                    status="running",
                    detail=refresh_msg,
                    progress=45,
                    realtime=realtime,
                )
                await realtime.emit(
                    user.id,
                    "download.progress",
                    {
                        "job_id": str(job.id),
                        "video_id": video.video_id,
                        "status": "DOWNLOADING",
                        "progress": 45,
                        "stage": "refreshing_url",
                        "message": refresh_msg,
                    },
                )
            try:
                new_play_url, _, new_tt_chain, _, _, _ = await refresh_video_play_url(
                    session,
                    user,
                    video,
                    channel_handle=channel_handle,
                    crawler=crawler,
                    target_machine_id=resolved_machine_id or None,
                    force_page_refetch=False,
                )
                if new_tt_chain:
                    effective_tt_chain = new_tt_chain
                retry_payload: dict[str, Any] = {
                    "asset_id": asset_id,
                    "cdn_url": new_play_url,
                    "tt_chain_token": effective_tt_chain,
                    "video_id": str(video.video_id),
                    "url": new_play_url,
                }
                rpc_res = await dispatch_download_rpc(
                    tunnel,
                    user_id=user.id,
                    payload=retry_payload,
                    target_machine_id=resolved_machine_id or None,
                    timeout_sec=300.0,
                    message_id=f"dl_{job.id.hex}_2",
                )
            except Exception as retry_exc:
                err_msg = (
                    f"Tự động đổi link tải MP4 thất bại sau 1 lần thử lại ({retry_exc}). "
                    "Video có thể đã bị chủ kênh xóa hoặc chuyển sang chế độ riêng tư."
                )[:500]
                return await _mark_download_failed(
                    session,
                    user_id=user.id,
                    job=job,
                    video_id=video.video_id,
                    err_msg=err_msg,
                    realtime=realtime,
                    suppress_progress=suppress_progress,
                )
        else:
            return await _mark_download_failed(
                session,
                user_id=user.id,
                job=job,
                video_id=video.video_id,
                err_msg=first_err[:500],
                realtime=realtime,
                suppress_progress=suppress_progress,
            )

    raw_data = rpc_res.get("data")
    data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else rpc_res
    out_asset_id = str(data.get("asset_id") or asset_id).strip()
    machine_id = str(
        data.get("machine_id")
        or data.get("device_machine_id")
        or resolved_machine_id
        or target_machine_id
        or ""
    ).strip()
    byte_size = int(data.get("file_size") or data.get("byte_size") or 0)
    md5_val = str(data.get("md5") or "").strip()
    sha256_val = str(data.get("sha256") or "").strip()
    duration_ms = int(data.get("duration_ms") or (video.duration_sec * 1000))
    width = int(data.get("width") or 0)
    height = int(data.get("height") or 0)

    done_at = datetime.now(UTC)
    async with with_tenant_tx(session, user.id):
        asset_stmt = (
            pg_insert(MediaAsset)
            .values(
                user_id=user.id,
                asset_id=out_asset_id,
                kind="SOURCE",
                device_machine_id=machine_id,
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
                    "kind": "SOURCE",
                    "byte_size": byte_size,
                    "md5": md5_val,
                    "sha256": sha256_val,
                    "duration_ms": duration_ms,
                    "width": width,
                    "height": height,
                },
            )
        )
        await session.execute(asset_stmt)

        db_vid = (
            await session.execute(
                select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == video.video_id)
            )
        ).scalar_one_or_none()
        if db_vid is not None:
            if db_vid.local_status == "REMOTE":
                db_vid.local_status = "DOWNLOADED"
            db_vid.asset_id = out_asset_id
            if db_vid.mix_status == "NOT_DOWNLOADED":
                db_vid.mix_status = "UNMIXED"
            db_vid.updated_at = done_at

        db_job = await session.get(DownloadJob, job.id)
        if db_job is not None:
            db_job.status = "COMPLETED"
            db_job.device_machine_id = machine_id
            db_job.asset_id = out_asset_id
            db_job.byte_size = byte_size
            db_job.error = ""
            db_job.updated_at = done_at
            await session.flush()
            job = db_job
    await session.commit()

    if not suppress_progress:
        await finish_task(
            user.id,
            task_id=f"download_{video.video_id}",
            kind="download",
            label=f"Tải MP4 #{str(video.video_id)[-6:]}",
            status="done",
            detail="Đã tải xong video MP4 về máy tính.",
            realtime=realtime,
        )
        await realtime.emit(
            user.id,
            "download.progress",
            {
                "job_id": str(job.id),
                "video_id": video.video_id,
                "status": "COMPLETED",
                "progress": 100,
                "message": "Đã tải xong video MP4 về máy tính.",
                "asset_id": out_asset_id,
                "device_machine_id": machine_id,
                "byte_size": byte_size,
            },
        )
    return job
