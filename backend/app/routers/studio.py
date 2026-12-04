"""Video Mix Studio API Router (/api/v3/studio/*) with 409 ASSET_NOT_DOWNLOADED guard & Multi-PC target routing."""

from __future__ import annotations

import asyncio
import contextlib
import math
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session, get_session_factory, with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.models.auth import User
from app.models.matching import ProductMatch, ShopeeProduct
from app.models.publishing import UserSetting
from app.models.studio import MediaAsset, MixPreset, RenderJob
from app.models.tiktok import TiktokChannel, TiktokProduct, TiktokVideo, TiktokVideoProduct
from app.routers.auth import get_current_user
from app.schemas.studio import (
    ApplyMixBulkRequest,
    ApplyMixBulkResponse,
    CreateMixPresetRequest,
    DeleteMixPresetResponse,
    MixPresetItem,
    MixPresetListResponse,
    RenderJobResultItem,
    StudioMixStatus,
    StudioProductMatchStatus,
    StudioVideoItem,
    StudioVideoListResponse,
    StudioVideoProductSummary,
    TestPresetRequest,
    UpdateMixPresetRequest,
)
from app.services.activity_log import log_activity, log_activity_batch
from app.services.egress_client import TunnelHubProtocol
from app.services.media_gc import (
    is_missing_local_asset_error,
    prune_superseded_renders,
    trigger_missing_asset_sync,
)
from app.services.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.task_tracker import enqueue_task, finish_task, upsert_task
from app.services.tunnel_hub import get_tunnel_hub

router = APIRouter(prefix="/api/v3/studio", tags=["studio"])

# Standard Android-Clean FFmpeg presets matching Go `media.MixOptions` & api_docs_hub/signature/05
DEFAULT_ANDROID_CLEAN_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "name": "Mix chuẩn (Khuyên dùng)",
        "description": "Xóa metadata gốc, chỉnh nhẹ hình ảnh và âm thanh chống trùng tự nhiên.",
        "is_default": True,
        "params": {
            "android_clean": True,
            "crop_zoom": 2.0,
            "speed": 1.02,
            "brightness": 0.02,
            "contrast": 1.03,
            "saturation": 1.04,
            "volume": 1.02,
            "flip_h": False,
        },
    },
    {
        "name": "Mix mạnh (Chống trùng cao)",
        "description": "Lật ngang, phóng to viền 4%, tăng tốc 1.04x và làm sạch metadata gốc.",
        "is_default": False,
        "params": {
            "android_clean": True,
            "crop_zoom": 4.0,
            "speed": 1.04,
            "brightness": 0.03,
            "contrast": 1.05,
            "saturation": 1.06,
            "volume": 1.05,
            "flip_h": True,
        },
    },
    {
        "name": "Mix nhanh (Đổi mã file)",
        "description": "Đổi mã file nhanh và xóa metadata gốc, không nén lại video.",
        "is_default": False,
        "params": {
            "android_clean": False,
            "speed": 1.0,
            "flip_h": False,
        },
    },
)

_GO_MIX_OPTION_KEYS: frozenset[str] = frozenset(
    {
        "android_clean",
        "flip_h",
        "mirror",
        "flip_v",
        "speed",
        "crop_zoom",
        "zoom",
        "start",
        "trim_start",
        "trim_end",
        "duration",
        "width",
        "height",
        "fps",
        "fit",
        "brightness",
        "contrast",
        "saturation",
        "sharpen",
        "audio_pitch",
        "volume",
        "mute",
        "text",
        "text_position",
        "font_size",
        "text_color",
        "crf",
        "preset",
        "encoder",
        "hw_accel",
        "threads",
    }
)


def _clamp_float(val: Any, lo: float, hi: float, default: float = 0.0) -> float:
    if isinstance(val, bool):
        return default
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    if math.isnan(num) or math.isinf(num):
        return default
    return max(lo, min(hi, num))


def to_go_mix_options(params: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize preset params (including legacy & Wave 7 aliases) to Go `media.MixOptions` JSON keys."""
    if not isinstance(params, dict):
        return {}
    out: dict[str, Any] = {}
    alias_map = {
        "reencode_android": "android_clean",
        "crop_pct": "crop_zoom",
        "video_codec": "encoder",
        "mute_audio": "mute",
        "start_trim": "trim_start",
        "end_trim": "trim_end",
    }
    for k, v in params.items():
        if v is None:
            continue
        target_key = alias_map.get(k, k)
        if target_key not in _GO_MIX_OPTION_KEYS:
            continue
        if target_key in ("trim_start", "trim_end"):
            out[target_key] = round(_clamp_float(v, 0.0, 30.0, 0.0), 3)
        elif target_key == "sharpen":
            # Go MixOptions.Sharpen is strictly float64 in [0.0, 1.5], never boolean
            if isinstance(v, bool):
                out[target_key] = 0.35 if v else 0.0
            else:
                out[target_key] = round(_clamp_float(v, 0.0, 1.5, 0.0), 3)
        elif target_key == "mute":
            if isinstance(v, bool):
                out[target_key] = v
            elif isinstance(v, str):
                out[target_key] = v.strip().lower() in ("1", "true", "yes", "on")
            else:
                out[target_key] = bool(v)
        else:
            out[target_key] = v
    return out


async def _load_ffmpeg_settings(session: AsyncSession, user_id: uuid.UUID) -> dict[str, Any]:
    rows = (
        await session.execute(
            select(UserSetting.key, UserSetting.value_json).where(
                UserSetting.user_id == user_id,
                UserSetting.key.in_(
                    (
                        "ffmpeg.hw_accel",
                        "ffmpeg.preset",
                        "ffmpeg.threads",
                        "studio.timeline_fps",
                        "ffmpeg.crf",
                    )
                ),
            )
        )
    ).all()
    kv = {str(k): v for k, v in rows}

    hw_accel = str(kv.get("ffmpeg.hw_accel") or "auto").strip().lower()
    if hw_accel not in ("auto", "nvenc", "qsv", "amf", "cpu"):
        hw_accel = "auto"

    preset = str(kv.get("ffmpeg.preset") or "veryfast").strip().lower()
    if preset not in ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"):
        preset = "veryfast"

    raw_threads = kv.get("ffmpeg.threads", 0)
    try:
        threads = 0 if isinstance(raw_threads, bool) else max(0, min(16, int(raw_threads or 0)))
    except (TypeError, ValueError):
        threads = 0

    raw_fps = kv.get("studio.timeline_fps", 30)
    try:
        fps = 30 if isinstance(raw_fps, bool) else max(12, min(60, int(raw_fps or 30)))
    except (TypeError, ValueError):
        fps = 30

    raw_crf = kv.get("ffmpeg.crf", 23)
    try:
        crf = 23 if isinstance(raw_crf, bool) else max(16, min(35, int(raw_crf or 23)))
    except (TypeError, ValueError):
        crf = 23

    return {
        "hw_accel": hw_accel,
        "preset": preset,
        "threads": threads,
        "fps": fps,
        "crf": crf,
        "encoder": "libx264",
    }


async def _load_mix_max_concurrency(session: AsyncSession, user_id: uuid.UUID) -> int:
    raw = (
        await session.execute(
            select(UserSetting.value_json).where(
                UserSetting.user_id == user_id,
                UserSetting.key == "mix.max_concurrency",
            )
        )
    ).scalar_one_or_none()
    if isinstance(raw, bool):
        return 2
    try:
        val = int(raw) if raw is not None else 2
    except (TypeError, ValueError):
        val = 2
    return max(1, min(6, val))


def get_tunnel_dep(request: Request) -> TunnelHubProtocol:
    custom = getattr(request.app.state, "tunnel_hub", None)
    if custom is not None and isinstance(custom, TunnelHubProtocol):
        return custom
    return get_tunnel_hub()


def get_realtime_dep(request: Request) -> RealtimeHub:
    custom = getattr(request.app.state, "realtime_hub", None)
    if isinstance(custom, RealtimeHub):
        return custom
    return get_realtime_hub()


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


def _compute_studio_mix_status(v: TiktokVideo) -> StudioMixStatus:
    if v.local_status == "REMOTE" or not v.asset_id:
        return "NOT_DOWNLOADED"
    if v.mix_status == "FAILED":
        return "FAILED"
    if v.local_status == "MIXED" or v.mix_status == "MIXED":
        return "MIXED"
    return "UNMIXED"


def _serialize_preset(p: MixPreset) -> MixPresetItem:
    return MixPresetItem(
        id=str(p.id),
        name=p.name,
        description=p.description,
        params=p.params_json if isinstance(p.params_json, dict) else {},
        is_default=bool(p.is_default),
        created_at=p.created_at,
        updated_at=p.updated_at,
    )


async def _ensure_default_presets(session: AsyncSession, user_id: uuid.UUID) -> list[MixPreset]:
    existing = list(
        (
            await session.execute(
                select(MixPreset)
                .where(MixPreset.user_id == user_id)
                .order_by(MixPreset.is_default.desc(), MixPreset.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    if existing:
        return existing

    now = datetime.now(UTC)
    created: list[MixPreset] = []
    for item in DEFAULT_ANDROID_CLEAN_PRESETS:
        p = MixPreset(
            user_id=user_id,
            name=item["name"],
            description=item["description"],
            params_json=item["params"],
            is_default=bool(item["is_default"]),
            created_at=now,
            updated_at=now,
        )
        session.add(p)
        created.append(p)
    await session.flush()
    return created


async def _resolve_source_asset_machine(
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

    # Prefer an online PC if multiple PCs have a copy
    is_online_fn = getattr(tunnel, "is_online", None)
    if callable(is_online_fn):
        for asset in assets:
            if is_online_fn(user_id, asset.device_machine_id):
                return asset, asset.device_machine_id
    return assets[0], assets[0].device_machine_id


async def _run_mix_for_video(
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
        source_asset, target_machine_id = await _resolve_source_asset_machine(session, user.id, video, tunnel)
        ffmpeg_defaults = await _load_ffmpeg_settings(session, user.id)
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
    go_options = to_go_mix_options(params)
    # Global FFmpeg performance & encoding settings from Settings Tab 1 ALWAYS take precedence
    # (Mix Presets only control creative/anti-dup edits, never hidden FFmpeg encoding params).
    go_options["encoder"] = "libx264"
    go_options["hw_accel"] = ffmpeg_defaults["hw_accel"]
    go_options["preset"] = ffmpeg_defaults["preset"]
    go_options["threads"] = ffmpeg_defaults["threads"]
    go_options["fps"] = ffmpeg_defaults["fps"]
    go_options["crf"] = ffmpeg_defaults["crf"]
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

    # M1: Best-effort prune superseded renders on online PCs (protects active PublishJobs, keeps render_jobs)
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


@router.get("/videos", response_model=StudioVideoListResponse)
async def list_studio_videos(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    mix_status: str = Query(default=""),
    search: str = Query(default=""),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> StudioVideoListResponse:
    """Server-paginated Studio videos cleanly separating NOT_DOWNLOADED / UNMIXED / MIXED / FAILED."""
    async with with_tenant_tx(session, user.id):
        base_stmt = select(TiktokVideo).where(TiktokVideo.user_id == user.id)
        if search.strip():
            q = f"%{search.strip().lower()}%"
            matching_ch_ids = select(TiktokChannel.id).where(
                TiktokChannel.user_id == user.id,
                func.lower(TiktokChannel.handle).like(q),
            )
            base_stmt = base_stmt.where(
                func.lower(TiktokVideo.description).like(q)
                | func.lower(TiktokVideo.video_id).like(q)
                | TiktokVideo.channel_id.in_(matching_ch_ids)
            )

        all_for_counts = list((await session.execute(base_stmt)).scalars().all())
        counts = {"NOT_DOWNLOADED": 0, "UNMIXED": 0, "MIXED": 0, "FAILED": 0}
        for v in all_for_counts:
            counts[_compute_studio_mix_status(v)] += 1

        ms = mix_status.strip().upper()
        stmt = base_stmt
        if ms == "NOT_DOWNLOADED":
            stmt = stmt.where((TiktokVideo.local_status == "REMOTE") | (TiktokVideo.asset_id == ""))
        elif ms == "UNMIXED":
            stmt = stmt.where(
                TiktokVideo.local_status == "DOWNLOADED",
                TiktokVideo.asset_id != "",
                TiktokVideo.mix_status != "FAILED",
            )
        elif ms == "MIXED":
            stmt = stmt.where(TiktokVideo.local_status == "MIXED")
        elif ms == "FAILED":
            stmt = stmt.where(TiktokVideo.mix_status == "FAILED")

        total = int((await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one() or 0)
        videos = list(
            (
                await session.execute(
                    stmt.order_by(TiktokVideo.updated_at.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            )
            .scalars()
            .all()
        )

        asset_ids = list(
            {
                aid
                for v in videos
                for aid in (v.asset_id, v.latest_render_asset_id)
                if aid
            }
        )
        machine_map: dict[str, str] = {}
        if asset_ids:
            a_rows = (
                await session.execute(
                    select(MediaAsset.asset_id, MediaAsset.device_machine_id).where(
                        MediaAsset.user_id == user.id,
                        MediaAsset.asset_id.in_(asset_ids),
                    )
                )
            ).all()
            for aid, mid in a_rows:
                machine_map.setdefault(aid, mid)

        ch_ids = {v.channel_id for v in videos if v.channel_id is not None}
        ch_map: dict[uuid.UUID, str] = {}
        if ch_ids:
            ch_rows = (
                await session.execute(
                    select(TiktokChannel.id, TiktokChannel.handle).where(
                        TiktokChannel.user_id == user.id,
                        TiktokChannel.id.in_(ch_ids),
                    )
                )
            ).all()
            ch_map = {cid: h for cid, h in ch_rows}

        vid_ids = [v.video_id for v in videos]
        first_prod_map: dict[str, StudioVideoProductSummary] = {}
        if vid_ids:
            link_rows = (
                await session.execute(
                    select(TiktokVideoProduct.video_id, TiktokProduct)
                    .join(
                        TiktokProduct,
                        (TiktokProduct.user_id == TiktokVideoProduct.user_id)
                        & (TiktokProduct.product_id == TiktokVideoProduct.product_id),
                    )
                    .where(
                        TiktokVideoProduct.user_id == user.id,
                        TiktokVideoProduct.video_id.in_(vid_ids),
                    )
                    .order_by(TiktokVideoProduct.created_at.asc())
                )
            ).all()
            first_tp_by_vid: dict[str, TiktokProduct] = {}
            for vid_key, tp in link_rows:
                first_tp_by_vid.setdefault(vid_key, tp)

            tp_uuids = list({tp.id for tp in first_tp_by_vid.values()})
            best_match_by_tp: dict[uuid.UUID, tuple[StudioProductMatchStatus, str]] = {}
            if tp_uuids:
                pm_rows = (
                    await session.execute(
                        select(
                            ProductMatch.tiktok_product_id,
                            ProductMatch.status,
                            ShopeeProduct.title,
                            ProductMatch.confidence,
                        )
                        .join(
                            ShopeeProduct,
                            (ShopeeProduct.user_id == ProductMatch.user_id)
                            & (ShopeeProduct.id == ProductMatch.shopee_product_id),
                        )
                        .where(
                            ProductMatch.user_id == user.id,
                            ProductMatch.tiktok_product_id.in_(tp_uuids),
                            ProductMatch.status.in_(("CONFIRMED", "REVIEW")),
                        )
                        .order_by(ProductMatch.confidence.desc())
                    )
                ).all()
                for tp_uid, pm_status, sp_title, _ in pm_rows:
                    cur = best_match_by_tp.get(tp_uid)
                    if pm_status == "CONFIRMED":
                        if cur is None or cur[0] != "CONFIRMED":
                            best_match_by_tp[tp_uid] = ("CONFIRMED", sp_title or "")
                    elif pm_status == "REVIEW" and cur is None:
                        best_match_by_tp[tp_uid] = ("REVIEW", "")

            for vid_key, tp in first_tp_by_vid.items():
                m_status, sp_title = best_match_by_tp.get(tp.id, ("UNMATCHED", ""))
                first_prod_map[vid_key] = StudioVideoProductSummary(
                    title=tp.title or "",
                    shopee_title=sp_title if m_status == "CONFIRMED" else "",
                    match_status=m_status,
                )
    await session.commit()

    items = [
        StudioVideoItem(
            id=str(v.id),
            video_id=str(v.video_id),
            channel_handle=ch_map.get(v.channel_id, "") if v.channel_id else "",
            description=v.description,
            cover_url=v.cover_url,
            duration_sec=int(v.duration_sec),
            local_status=v.local_status,
            mix_status=_compute_studio_mix_status(v),
            asset_id=v.asset_id,
            latest_render_id=str(v.latest_render_id) if v.latest_render_id else None,
            latest_render_asset_id=v.latest_render_asset_id,
            last_preset_name=v.last_preset_name,
            device_machine_id=machine_map.get(v.asset_id) or machine_map.get(v.latest_render_asset_id, ""),
            first_product=first_prod_map.get(v.video_id),
            updated_at=v.updated_at,
        )
        for v in videos
    ]
    total_pages = math.ceil(total / page_size) if total > 0 else 0
    return StudioVideoListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
        counts=counts,
    )


@router.get("/presets", response_model=MixPresetListResponse)
async def list_presets(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MixPresetListResponse:
    async with with_tenant_tx(session, user.id):
        presets = await _ensure_default_presets(session, user.id)
    await session.commit()
    items = [_serialize_preset(p) for p in presets]
    return MixPresetListResponse(items=items, total=len(items))


@router.post("/presets/reset-defaults", response_model=MixPresetListResponse)
async def reset_default_presets(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MixPresetListResponse:
    now = datetime.now(UTC)
    async with with_tenant_tx(session, user.id):
        for item in DEFAULT_ANDROID_CLEAN_PRESETS:
            stmt = (
                pg_insert(MixPreset)
                .values(
                    user_id=user.id,
                    name=item["name"],
                    description=item["description"],
                    params_json=item["params"],
                    is_default=bool(item["is_default"]),
                    created_at=now,
                    updated_at=now,
                )
                .on_conflict_do_update(
                    index_elements=["user_id", "name"],
                    set_={
                        "description": item["description"],
                        "params_json": item["params"],
                        "is_default": bool(item["is_default"]),
                        "updated_at": now,
                    },
                )
            )
            await session.execute(stmt)
        presets = list(
            (
                await session.execute(
                    select(MixPreset)
                    .where(MixPreset.user_id == user.id)
                    .order_by(MixPreset.is_default.desc(), MixPreset.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
    await session.commit()
    await log_activity(
        user.id,
        area="mix",
        level="INFO",
        action_status="UPDATED",
        message="Đã khôi phục bộ Mẫu Mix mặc định.",
    )
    items = [_serialize_preset(p) for p in presets]
    return MixPresetListResponse(items=items, total=len(items))


@router.post("/presets", response_model=MixPresetItem, status_code=201)
async def create_preset(
    body: CreateMixPresetRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MixPresetItem:
    clean_name = body.name.strip()
    async with with_tenant_tx(session, user.id):
        dup = (
            await session.execute(
                select(MixPreset).where(
                    MixPreset.user_id == user.id,
                    func.lower(MixPreset.name) == clean_name.lower(),
                )
            )
        ).scalar_one_or_none()
        if dup is not None:
            raise AppError(
                status_code=409,
                code=ErrorCode.CONFLICT,
                message=f"Preset '{clean_name}' đã tồn tại.",
            )
        if body.is_default:
            other_defaults = (
                await session.execute(
                    select(MixPreset).where(MixPreset.user_id == user.id, MixPreset.is_default.is_(True))
                )
            ).scalars().all()
            for other in other_defaults:
                other.is_default = False
        p = MixPreset(
            user_id=user.id,
            name=clean_name,
            description=body.description.strip(),
            params_json=body.params,
            is_default=body.is_default,
        )
        session.add(p)
        await session.flush()
        await session.refresh(p)
    await session.commit()
    await log_activity(
        user.id,
        area="mix",
        level="SUCCESS",
        action_status="CREATED",
        message=f"Đã tạo Mẫu Mix mới: {p.name}.",
    )
    return _serialize_preset(p)


@router.patch("/presets/{preset_id}", response_model=MixPresetItem)
async def update_preset(
    preset_id: str,
    body: UpdateMixPresetRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MixPresetItem:
    pid = _parse_uuid(preset_id, "preset_id")
    async with with_tenant_tx(session, user.id):
        p = (
            await session.execute(
                select(MixPreset).where(MixPreset.id == pid, MixPreset.user_id == user.id)
            )
        ).scalar_one_or_none()
        if p is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy preset mix.")
        if body.name is not None:
            clean_name = body.name.strip()
            dup = (
                await session.execute(
                    select(MixPreset).where(
                        MixPreset.user_id == user.id,
                        MixPreset.id != pid,
                        func.lower(MixPreset.name) == clean_name.lower(),
                    )
                )
            ).scalar_one_or_none()
            if dup is not None:
                raise AppError(
                    status_code=409,
                    code=ErrorCode.CONFLICT,
                    message=f"Preset '{clean_name}' đã tồn tại.",
                )
            p.name = clean_name
        if body.description is not None:
            p.description = body.description.strip()
        if body.params is not None:
            p.params_json = body.params
        if body.is_default is not None:
            if body.is_default:
                other_defaults = (
                    await session.execute(
                        select(MixPreset).where(
                            MixPreset.user_id == user.id,
                            MixPreset.id != pid,
                            MixPreset.is_default.is_(True),
                        )
                    )
                ).scalars().all()
                for other in other_defaults:
                    other.is_default = False
            p.is_default = body.is_default
        p.updated_at = datetime.now(UTC)
        await session.flush()
        await session.refresh(p)
    await session.commit()
    await log_activity(
        user.id,
        area="mix",
        level="INFO",
        action_status="UPDATED",
        message=f"Đã cập nhật Mẫu Mix: {p.name}.",
    )
    return _serialize_preset(p)


@router.delete("/presets/{preset_id}", response_model=DeleteMixPresetResponse)
async def delete_preset(
    preset_id: str,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> DeleteMixPresetResponse:
    pid = _parse_uuid(preset_id, "preset_id")
    async with with_tenant_tx(session, user.id):
        p = (
            await session.execute(
                select(MixPreset).where(MixPreset.id == pid, MixPreset.user_id == user.id)
            )
        ).scalar_one_or_none()
        if p is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy preset mix.")
        preset_del_name = p.name
        await session.delete(p)
        await session.flush()
    await session.commit()
    await log_activity(
        user.id,
        area="mix",
        level="INFO",
        action_status="DELETED",
        message=f"Đã xóa Mẫu Mix: {preset_del_name}.",
    )
    return DeleteMixPresetResponse(deleted=True, preset_id=str(pid))


@router.post("/mix/apply-bulk", response_model=ApplyMixBulkResponse)
async def apply_mix_bulk(
    body: ApplyMixBulkRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    tunnel: TunnelHubProtocol = Depends(get_tunnel_dep),
    realtime: RealtimeHub = Depends(get_realtime_dep),
) -> ApplyMixBulkResponse:
    """Apply MixPreset to 1..N downloaded videos; HARD BLOCK 409 ASSET_NOT_DOWNLOADED if any is REMOTE (TC-5.3)."""
    pid = _parse_uuid(body.preset_id, "preset_id")
    async with with_tenant_tx(session, user.id):
        preset = (
            await session.execute(
                select(MixPreset).where(MixPreset.id == pid, MixPreset.user_id == user.id)
            )
        ).scalar_one_or_none()
        if preset is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy preset mix.")
        max_conc = await _load_mix_max_concurrency(session, user.id)
        preset_id_val = preset.id
        preset_name_val = preset.name
        preset_params = dict(preset.params_json) if isinstance(preset.params_json, dict) else {}
    await session.commit()

    uid = user.id
    clean_vids = list(dict.fromkeys(v.strip() for v in body.video_ids if v.strip()))
    queued_rjob_map: dict[str, uuid.UUID] = {}
    if len(clean_vids) > 1:
        async with with_tenant_tx(session, uid):
            for vid_id in clean_vids:
                video = (
                    await session.execute(
                        select(TiktokVideo).where(TiktokVideo.user_id == uid, TiktokVideo.video_id == vid_id)
                    )
                ).scalar_one_or_none()
                if video is None:
                    raise AppError(
                        status_code=404,
                        code=ErrorCode.NOT_FOUND,
                        message=f"Không tìm thấy video {vid_id}.",
                        details={"video_id": vid_id},
                    )
                _, target_mid = await _resolve_source_asset_machine(session, uid, video, tunnel)
                qjob = RenderJob(
                    user_id=uid,
                    video_id=video.video_id,
                    preset_id=preset_id_val,
                    device_machine_id=target_mid,
                    status="QUEUED",
                )
                session.add(qjob)
                await session.flush()
                queued_rjob_map[vid_id] = qjob.id
        await session.commit()
        q_mix_msg = f"Đang xếp hàng chờ luồng Mix ({preset_name_val}, tối đa {max_conc} cùng lúc)..."
        for vid_id, qjid in queued_rjob_map.items():
            await enqueue_task(
                uid,
                task_id=f"mix_{vid_id}",
                kind="mix",
                label=f"Mix video #{vid_id[-6:]}",
                detail=q_mix_msg,
                realtime=realtime,
            )
            await realtime.emit(
                uid,
                "mix.progress",
                {
                    "render_job_id": str(qjid),
                    "video_id": vid_id,
                    "status": "QUEUED",
                    "progress": 0,
                    "message": q_mix_msg,
                },
            )

    results: list[RenderJobResultItem] = []
    finished_vids: set[str] = set()
    try:
        if len(clean_vids) <= 1 or max_conc <= 1:
            for vid_id in clean_vids:
                res = await _run_mix_for_video(
                    session,
                    user,
                    video_id=vid_id,
                    preset_id=preset_id_val,
                    preset_name=preset_name_val,
                    params=preset_params,
                    tunnel=tunnel,
                    realtime=realtime,
                    existing_render_job_id=queued_rjob_map.get(vid_id),
                )
                finished_vids.add(vid_id)
                results.append(res)
        else:
            sem = asyncio.Semaphore(max_conc)
            factory = get_session_factory()

            async def _worker(vid_id: str) -> RenderJobResultItem:
                async with sem, factory() as worker_session:
                    res_item = await _run_mix_for_video(
                        worker_session,
                        user,
                        video_id=vid_id,
                        preset_id=preset_id_val,
                        preset_name=preset_name_val,
                        params=preset_params,
                        tunnel=tunnel,
                        realtime=realtime,
                        existing_render_job_id=queued_rjob_map.get(vid_id),
                    )
                    finished_vids.add(vid_id)
                    return res_item

            results = list(await asyncio.gather(*(_worker(v) for v in clean_vids)))
    finally:
        # Clean up any pre-created QUEUED RenderJobs if the batch aborted early
        orphans = [(vid_id, qjid) for vid_id, qjid in queued_rjob_map.items() if vid_id not in finished_vids]
        if orphans:
            cleanup_factory = get_session_factory()
            now_abort = datetime.now(UTC)
            with contextlib.suppress(Exception):
                async with cleanup_factory() as cleanup_session:
                    async with with_tenant_tx(cleanup_session, uid):
                        for _ovid, ojid in orphans:
                            db_orj = await cleanup_session.get(RenderJob, ojid)
                            if db_orj is not None and db_orj.status in ("QUEUED", "RUNNING"):
                                db_orj.status = "FAILED"
                                db_orj.error = "MIX_ABORTED"
                                db_orj.updated_at = now_abort
                        await cleanup_session.flush()
                    if cleanup_session.in_transaction():
                        await cleanup_session.commit()
            for ovid, _ojid in orphans:
                await finish_task(
                    uid,
                    task_id=f"mix_{ovid}",
                    kind="mix",
                    label=f"Mix video #{ovid[-6:]}",
                    status="error",
                    detail="Mix video bị gián đoạn trước khi hoàn tất.",
                    realtime=realtime,
                )

    completed = sum(1 for r in results if r.status == "COMPLETED")
    failed = len(results) - completed
    is_batch = len(results) > 1
    if is_batch:
        lvl = "SUCCESS" if failed == 0 else ("ERROR" if completed == 0 else "WARNING")
        item_errs = [
            {
                "action_status": "MIX_FAILED",
                "message": f"Mix video thất bại ({preset_name_val}): {r.error or 'Lỗi xử lý FFmpeg.'}",
                "video_id": r.video_id,
                "job_id": r.render_job_id,
            }
            for r in results
            if r.status != "COMPLETED"
        ]
        await log_activity_batch(
            uid,
            area="mix",
            summary_level=lvl,
            summary_action_status="MIXED" if completed > 0 else "MIX_FAILED",
            summary_message=f"Mix hàng loạt {len(results)} video ({preset_name_val}): {completed} thành công, {failed} lỗi.",
            item_errors=item_errs,
            realtime=realtime,
        )
    elif completed == 1:
        await log_activity(
            uid,
            area="mix",
            level="SUCCESS",
            action_status="MIXED",
            message=f"Đã Mix xong video bằng mẫu {preset_name_val}.",
            video_id=results[0].video_id,
            job_id=uuid.UUID(results[0].render_job_id),
            realtime=realtime,
        )
    elif len(results) == 1:
        await log_activity(
            uid,
            area="mix",
            level="ERROR",
            action_status="MIX_FAILED",
            message=f"Mix video thất bại ({preset_name_val}): {results[0].error or 'Lỗi xử lý FFmpeg.'}",
            video_id=results[0].video_id,
            job_id=uuid.UUID(results[0].render_job_id),
            realtime=realtime,
        )
    return ApplyMixBulkResponse(completed=completed, failed=failed, results=results)


@router.post("/mix/test-preset", response_model=RenderJobResultItem)
async def test_mix_preset(
    body: TestPresetRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    tunnel: TunnelHubProtocol = Depends(get_tunnel_dep),
    realtime: RealtimeHub = Depends(get_realtime_dep),
) -> RenderJobResultItem:
    """Test a MixPreset or custom params on 1 downloaded video; HARD BLOCK 409 ASSET_NOT_DOWNLOADED if REMOTE."""
    preset_uuid: uuid.UUID | None = None
    preset_name = "Custom Test"
    params: dict[str, Any] = dict(body.params or {})

    if body.preset_id:
        pid = _parse_uuid(body.preset_id, "preset_id")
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

    res = await _run_mix_for_video(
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
