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
from app.models.publishing import UserSetting
from app.models.studio import MediaAsset, MixPreset, RenderJob
from app.models.tiktok import TiktokVideo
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
    StudioVideoItem,
    StudioVideoListResponse,
    TestPresetRequest,
    UpdateMixPresetRequest,
)
from app.services.egress_client import TunnelHubProtocol
from app.services.media_gc import (
    is_missing_local_asset_error,
    prune_superseded_renders,
    trigger_missing_asset_sync,
)
from app.services.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.tunnel_hub import get_tunnel_hub

router = APIRouter(prefix="/api/v3/studio", tags=["studio"])

# Standard Android-Clean FFmpeg presets matching Go `media.MixOptions` & api_docs_hub/signature/05
DEFAULT_ANDROID_CLEAN_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "name": "Android Clean Standard",
        "description": "Chuẩn FFmpeg giống MediaCodec Android (xóa metadata AI/Lavf + xóa NALU SEI x264, biến đổi nhẹ hình & tiếng).",
        "is_default": True,
        "params": {
            "android_clean": True,
            "encoder": "libx264",
            "preset": "veryfast",
            "fps": 30,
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
        "name": "Android Clean Anti-Reup Strong",
        "description": "Biến đổi mạnh Perceptual Hash & Audio Fingerprint (lật ngang, cắt viền 4%, tăng tốc 1.04x, 25fps chuẩn Android).",
        "is_default": False,
        "params": {
            "android_clean": True,
            "encoder": "libx264",
            "preset": "veryfast",
            "fps": 25,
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
        "name": "Android Clean Fast MD5",
        "description": "Đổi MD5 nhanh bằng free box sạch + xóa metadata (không re-encode).",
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

    await realtime.emit(
        user.id,
        "mix.progress",
        {
            "render_job_id": str(rjob.id),
            "video_id": str(video.video_id),
            "device_machine_id": target_machine_id,
            "status": "RUNNING",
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
                "options": to_go_mix_options(params),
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
        await realtime.emit(
            user.id,
            "mix.progress",
            {
                "render_job_id": str(rjob.id),
                "video_id": str(video.video_id),
                "device_machine_id": target_machine_id,
                "status": "FAILED",
                "error": err_msg,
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

    await realtime.emit(
        user.id,
        "mix.progress",
        {
            "render_job_id": str(rjob.id),
            "video_id": str(video.video_id),
            "device_machine_id": target_machine_id,
            "status": "COMPLETED",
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
            base_stmt = base_stmt.where(
                func.lower(TiktokVideo.description).like(q) | func.lower(TiktokVideo.video_id).like(q)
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
    await session.commit()

    items = [
        StudioVideoItem(
            id=str(v.id),
            video_id=str(v.video_id),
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
        await session.delete(p)
        await session.flush()
    await session.commit()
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

    results: list[RenderJobResultItem] = []
    if len(body.video_ids) <= 1 or max_conc <= 1:
        for vid_id in body.video_ids:
            res = await _run_mix_for_video(
                session,
                user,
                video_id=vid_id.strip(),
                preset_id=preset_id_val,
                preset_name=preset_name_val,
                params=preset_params,
                tunnel=tunnel,
                realtime=realtime,
            )
            results.append(res)
    else:
        sem = asyncio.Semaphore(max_conc)
        factory = get_session_factory()

        async def _worker(vid_id: str) -> RenderJobResultItem:
            async with sem, factory() as worker_session:
                return await _run_mix_for_video(
                    worker_session,
                    user,
                    video_id=vid_id.strip(),
                    preset_id=preset_id_val,
                    preset_name=preset_name_val,
                    params=preset_params,
                    tunnel=tunnel,
                    realtime=realtime,
                )

        results = list(await asyncio.gather(*(_worker(v) for v in body.video_ids)))

    completed = sum(1 for r in results if r.status == "COMPLETED")
    failed = len(results) - completed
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

    return await _run_mix_for_video(
        session,
        user,
        video_id=body.video_id.strip(),
        preset_id=preset_uuid,
        preset_name=preset_name,
        params=params,
        tunnel=tunnel,
        realtime=realtime,
    )
