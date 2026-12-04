"""Video Library, 0-Byte VPS Desktop Downloads, and Quick-Run Pipeline Router (/api/v3/library, /downloads, /pipeline)."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import math
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, cast

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import case, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session, get_session_factory, with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import quota_guard, vn_date_of, vn_today
from app.models.auth import User
from app.models.matching import ProductMatch, ShopeeProduct
from app.models.publishing import PublishJob, PublishJobTransition, UserSetting
from app.models.shopee import ShopeeAccount
from app.models.studio import MediaAsset, MixPreset, RenderJob
from app.models.tiktok import DownloadJob, TiktokChannel, TiktokProduct, TiktokVideo, TiktokVideoProduct
from app.routers.auth import get_current_user
from app.routers.channels import load_user_fallback_cookie
from app.routers.studio import to_go_mix_options
from app.schemas.library import (
    CreateDownloadsRequest,
    CreateDownloadsResponse,
    DownloadJobItem,
    DownloadJobListResponse,
    LibraryVideoItem,
    LibraryVideoListResponse,
    LibraryVideoProductItem,
    LocalVideoStatus,
    QuickRunRequest,
    QuickRunResponse,
    RefreshVideoUrlRequest,
    RefreshVideoUrlResponse,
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
from app.services.tiktok_crawler import (
    MAX_PRODUCT_IMAGES,
    PLACEHOLDER_SHOP_ICON_SUBSTR,
    TiktokCrawlerService,
    _normalize_product_image_url,
    get_tiktok_crawler,
)
from app.services.tunnel_hub import get_tunnel_hub

router = APIRouter(prefix="/api/v3", tags=["library"])


def get_crawler_dep(request: Request) -> TiktokCrawlerService:
    custom = getattr(request.app.state, "tiktok_crawler", None)
    if isinstance(custom, TiktokCrawlerService):
        return custom
    return get_tiktok_crawler()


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


def _serialize_download_job(job: DownloadJob) -> DownloadJobItem:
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


_ASSET_ID_SAFE_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def _sanitize_asset_id(raw: str) -> str:
    cleaned = _ASSET_ID_SAFE_RE.sub("_", raw.strip()).strip("_")
    return (cleaned or f"asset_{uuid.uuid4().hex[:12]}")[:64]


def _resolve_target_machine_id(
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


def _is_cdn_expired_error(err_msg: str) -> bool:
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


async def _dispatch_download_rpc(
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


@dataclass
class _RefreshPlayUrlOutcome:
    play_url: str
    play_api_url: str
    tt_chain_token: str
    http_status: int
    cover_url: str
    products_refreshed: int
    refreshed_via: str


async def _upsert_refreshed_video_products(
    session: AsyncSession,
    user_id: uuid.UUID,
    video_id: str,
    products: list[Any],
) -> int:
    """Upsert products extracted from a single video page (M0 clean images, never overwriting with empty)."""
    if not products:
        return 0
    now = datetime.now(UTC)
    refreshed = 0
    async with with_tenant_tx(session, user_id):
        for prod in products:
            if not isinstance(prod, dict):
                continue
            pid = str(prod.get("product_id") or "").strip()
            if not pid:
                continue
            raw_images_val = prod.get("images")
            raw_images: list[Any] = raw_images_val if isinstance(raw_images_val, list) else []
            clean_images = [
                norm
                for norm in (_normalize_product_image_url(str(u)) for u in raw_images)
                if norm
            ][:MAX_PRODUCT_IMAGES]
            clean_cover = _normalize_product_image_url(str(prod.get("cover_url") or "")) or (
                clean_images[0] if clean_images else ""
            )
            prod_insert = pg_insert(TiktokProduct).values(
                user_id=user_id,
                product_id=pid,
                title=str(prod.get("title") or "").strip(),
                anchor_keyword=str(prod.get("anchor_keyword") or prod.get("title") or "").strip(),
                category_path=str(prod.get("category_path") or "").strip(),
                cover_url=clean_cover,
                images_json=clean_images,
                updated_at=now,
            )
            prod_stmt = prod_insert.on_conflict_do_update(
                index_elements=["user_id", "product_id"],
                set_={
                    "title": func.coalesce(func.nullif(prod_insert.excluded.title, ""), TiktokProduct.title),
                    "anchor_keyword": func.coalesce(
                        func.nullif(prod_insert.excluded.anchor_keyword, ""),
                        TiktokProduct.anchor_keyword,
                    ),
                    "category_path": func.coalesce(
                        func.nullif(prod_insert.excluded.category_path, ""),
                        TiktokProduct.category_path,
                    ),
                    "cover_url": func.coalesce(
                        func.nullif(prod_insert.excluded.cover_url, ""),
                        TiktokProduct.cover_url,
                    ),
                    "images_json": case(
                        (
                            func.jsonb_array_length(prod_insert.excluded.images_json) > 0,
                            prod_insert.excluded.images_json,
                        ),
                        else_=TiktokProduct.images_json,
                    ),
                    "updated_at": now,
                },
            )
            await session.execute(prod_stmt)
            await session.execute(
                pg_insert(TiktokVideoProduct)
                .values(user_id=user_id, video_id=video_id, product_id=pid)
                .on_conflict_do_nothing(index_elements=["user_id", "video_id", "product_id"])
            )
            refreshed += 1
    if session.in_transaction():
        await session.commit()
    return refreshed


async def _refresh_video_play_url_detailed(
    session: AsyncSession,
    user: User,
    video: TiktokVideo,
    *,
    channel_handle: str,
    crawler: TiktokCrawlerService,
    target_machine_id: str | None = None,
    force_page_refetch: bool = False,
) -> _RefreshPlayUrlOutcome:
    """2-tier single-video URL refresh (NEVER crawls whole channel).

    - Tier 1 (`not force_page_refetch` and `play_api_url` present): call `resolve_nowm_mp4_url` (`follow_redirects=False`).
      Succeeds immediately when TikTok returns a non-empty `302 Location`; otherwise auto-escalates to Tier 2.
    - Tier 2 (`force_page_refetch=True` OR `play_api_url` empty OR Tier 1 returned no `Location`):
      call `fetch_video_page_detail` for that single video ONLY, refresh `play_api_url`, `cover_url`,
      `tt_chain_token`, and clean M0 `tiktok_products`, then resolve MP4 URL via `resolve_nowm_mp4_url`.
    """
    play_api_url = (video.play_api_url or "").strip()
    tt_chain = (video.tt_chain_token or "").strip()
    cover_url = (video.cover_url or "").strip()
    cookie_header = f"tt_chain_token={tt_chain}" if tt_chain else ""
    products_refreshed = 0
    refreshed_via = "play_api"

    # Tier 1: Lightweight play_api_url -> 302 Location resolve (0 HTML page fetch)
    if not force_page_refetch and play_api_url:
        res_t1 = await crawler.resolve_nowm_mp4_url(
            session,
            user,
            play_api_url,
            cookie_str=cookie_header,
            target_machine_id=target_machine_id,
        )
        loc_t1 = str(res_t1.get("location") or "").strip()
        status_t1 = int(res_t1.get("http_status") or 0)
        if loc_t1 and status_t1 in (0, 301, 302, 303, 307, 308):
            async with with_tenant_tx(session, user.id):
                db_vid = (
                    await session.execute(
                        select(TiktokVideo).where(
                            TiktokVideo.user_id == user.id,
                            TiktokVideo.video_id == video.video_id,
                        )
                    )
                ).scalar_one_or_none()
                if db_vid is not None:
                    db_vid.play_url = loc_t1
                    db_vid.updated_at = datetime.now(UTC)
                    await session.flush()
            if session.in_transaction():
                await session.commit()
            return _RefreshPlayUrlOutcome(
                play_url=loc_t1,
                play_api_url=play_api_url,
                tt_chain_token=tt_chain,
                http_status=status_t1 or 302,
                cover_url=cover_url,
                products_refreshed=0,
                refreshed_via="play_api",
            )

    # Tier 2: Single-video page refetch (`/@{handle}/video/{video_id}`)
    if channel_handle:
        async with with_tenant_tx(session, user.id):
            fallback_cookie = await load_user_fallback_cookie(session, user.id)
        if session.in_transaction():
            await session.commit()

        detail = await crawler.fetch_video_page_detail(
            session,
            user,
            channel_handle,
            video.video_id,
            fallback_cookie=fallback_cookie,
            target_machine_id=target_machine_id,
        )
        if isinstance(detail, dict) and not detail.get("error"):
            refreshed_via = "video_page"
            new_play_api = str(detail.get("signed_play_url") or "").strip()
            if new_play_api:
                play_api_url = new_play_api
            new_cover = str(detail.get("cover_url") or "").strip()
            if new_cover:
                cover_url = new_cover
            raw_cookies = detail.get("cookies")
            cookies_dict: dict[str, Any] = raw_cookies if isinstance(raw_cookies, dict) else {}
            if cookies_dict.get("tt_chain_token"):
                tt_chain = str(cookies_dict["tt_chain_token"]).strip()
                cookie_header = "; ".join(f"{k}={v}" for k, v in cookies_dict.items() if k and v)
            raw_products = detail.get("products")
            if isinstance(raw_products, list) and raw_products:
                products_refreshed = await _upsert_refreshed_video_products(
                    session,
                    user.id,
                    video.video_id,
                    raw_products,
                )

    target_url = play_api_url or (video.play_url or "").strip()
    if not target_url:
        raise AppError(
            status_code=400,
            code=ErrorCode.BAD_REQUEST,
            message="Video chưa có đường dẫn play_api_url hoặc play_url để làm mới.",
            details={"video_id": video.video_id},
        )

    res = await crawler.resolve_nowm_mp4_url(
        session,
        user,
        target_url,
        cookie_str=cookie_header,
        target_machine_id=target_machine_id,
    )
    direct_url = str(res.get("location") or res.get("direct_mp4_cdn_url") or target_url).strip()
    http_status = int(res.get("http_status") or 302)

    async with with_tenant_tx(session, user.id):
        db_vid = (
            await session.execute(
                select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == video.video_id)
            )
        ).scalar_one_or_none()
        if db_vid is not None:
            db_vid.play_url = direct_url
            if play_api_url:
                db_vid.play_api_url = play_api_url
            if cover_url:
                db_vid.cover_url = cover_url
            if tt_chain:
                db_vid.tt_chain_token = tt_chain
            db_vid.updated_at = datetime.now(UTC)
            await session.flush()
    if session.in_transaction():
        await session.commit()

    return _RefreshPlayUrlOutcome(
        play_url=direct_url,
        play_api_url=play_api_url,
        tt_chain_token=tt_chain,
        http_status=http_status,
        cover_url=cover_url,
        products_refreshed=products_refreshed,
        refreshed_via=refreshed_via,
    )


async def _refresh_video_play_url(
    session: AsyncSession,
    user: User,
    video: TiktokVideo,
    *,
    channel_handle: str,
    crawler: TiktokCrawlerService,
    target_machine_id: str | None = None,
    force_page_refetch: bool = False,
) -> tuple[str, str, str, int, str, int]:
    """2-tier single-video URL refresh returning `(direct_url, play_api_url, tt_chain, http_status, cover_url, products_refreshed)`."""
    outcome = await _refresh_video_play_url_detailed(
        session,
        user,
        video,
        channel_handle=channel_handle,
        crawler=crawler,
        target_machine_id=target_machine_id,
        force_page_refetch=force_page_refetch,
    )
    return (
        outcome.play_url,
        outcome.play_api_url,
        outcome.tt_chain_token,
        outcome.http_status,
        outcome.cover_url,
        outcome.products_refreshed,
    )


async def _execute_desktop_download(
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
    resolved_machine_id = _resolve_target_machine_id(tunnel, user.id, target_machine_id)

    if refresh_url or not play_url:
        play_url, _, refreshed_tt_chain, _, _, _ = await _refresh_video_play_url(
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

    asset_id = _sanitize_asset_id(f"src_{video.video_id}")
    rpc_payload: dict[str, Any] = {
        "asset_id": asset_id,
        "cdn_url": play_url,
        "tt_chain_token": effective_tt_chain,
        "video_id": str(video.video_id),
        "url": play_url,
    }

    try:
        rpc_res = await _dispatch_download_rpc(
            tunnel,
            user_id=user.id,
            payload=rpc_payload,
            target_machine_id=resolved_machine_id or None,
            timeout_sec=300.0,
            message_id=f"dl_{job.id.hex}_1",
        )
    except Exception as exc:
        first_err = str(exc)
        if not refresh_url and _is_cdn_expired_error(first_err):
            # M3: Auto-refresh 2-tier (Tier 1 first, escalate Tier 2 if needed) and retry download ONCE with new message_id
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
                new_play_url, _, new_tt_chain, _, _, _ = await _refresh_video_play_url(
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
                rpc_res = await _dispatch_download_rpc(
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
                async with with_tenant_tx(session, user.id):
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
                        user.id,
                        task_id=f"download_{video.video_id}",
                        kind="download",
                        label=f"Tải MP4 #{str(video.video_id)[-6:]}",
                        status="error",
                        detail=err_msg,
                        realtime=realtime,
                    )
                    await realtime.emit(
                        user.id,
                        "download.progress",
                        {
                            "job_id": str(job.id),
                            "video_id": video.video_id,
                            "status": "FAILED",
                            "progress": 100,
                            "error": err_msg,
                            "message": err_msg,
                        },
                    )
                return job
        else:
            err_msg = first_err[:500]
            async with with_tenant_tx(session, user.id):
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
                    user.id,
                    task_id=f"download_{video.video_id}",
                    kind="download",
                    label=f"Tải MP4 #{str(video.video_id)[-6:]}",
                    status="error",
                    detail=err_msg,
                    realtime=realtime,
                )
                await realtime.emit(
                    user.id,
                    "download.progress",
                    {
                        "job_id": str(job.id),
                        "video_id": video.video_id,
                        "status": "FAILED",
                        "progress": 100,
                        "error": err_msg,
                        "message": err_msg,
                    },
                )
            return job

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


@router.get("/library/videos", response_model=LibraryVideoListResponse)
async def list_library_videos(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    channel: str = Query(default=""),
    downloaded: str = Query(default=""),
    mapping: str = Query(default=""),
    search: str = Query(default=""),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> LibraryVideoListResponse:
    """Server-paginated Video Library (no `> 100K` / `min_views` dropdown filter)."""
    async with with_tenant_tx(session, user.id):
        stmt = select(TiktokVideo).where(TiktokVideo.user_id == user.id)

        ch_filter = channel.strip()
        if ch_filter and ch_filter.lower() != "all":
            try:
                ch_uuid = uuid.UUID(ch_filter)
                stmt = stmt.where(TiktokVideo.channel_id == ch_uuid)
            except ValueError:
                clean_h = ch_filter.lstrip("@").lower()
                ch_sub = select(TiktokChannel.id).where(
                    TiktokChannel.user_id == user.id,
                    func.lower(TiktokChannel.handle) == clean_h,
                )
                stmt = stmt.where(TiktokVideo.channel_id.in_(ch_sub))

        dl_filter = downloaded.strip().lower()
        if dl_filter in ("downloaded", "yes", "true"):
            stmt = stmt.where(TiktokVideo.local_status.in_(("DOWNLOADED", "MIXED")))
        elif dl_filter in ("remote", "no", "false", "not_downloaded"):
            stmt = stmt.where(TiktokVideo.local_status == "REMOTE")
        elif dl_filter == "mixed":
            stmt = stmt.where(TiktokVideo.local_status == "MIXED")

        map_filter = mapping.strip().lower()
        if map_filter == "has_products":
            stmt = stmt.where(TiktokVideo.has_shop_product.is_(True))
        elif map_filter == "mapped":
            mapped_vids = (
                select(TiktokVideoProduct.video_id)
                .join(
                    TiktokProduct,
                    (TiktokProduct.user_id == TiktokVideoProduct.user_id)
                    & (TiktokProduct.product_id == TiktokVideoProduct.product_id),
                )
                .join(
                    ProductMatch,
                    (ProductMatch.user_id == TiktokProduct.user_id)
                    & (ProductMatch.tiktok_product_id == TiktokProduct.id)
                    & (ProductMatch.status == "CONFIRMED"),
                )
                .where(TiktokVideoProduct.user_id == user.id)
            )
            stmt = stmt.where(TiktokVideo.video_id.in_(mapped_vids))
        elif map_filter == "unmapped":
            mapped_vids = (
                select(TiktokVideoProduct.video_id)
                .join(
                    TiktokProduct,
                    (TiktokProduct.user_id == TiktokVideoProduct.user_id)
                    & (TiktokProduct.product_id == TiktokVideoProduct.product_id),
                )
                .join(
                    ProductMatch,
                    (ProductMatch.user_id == TiktokProduct.user_id)
                    & (ProductMatch.tiktok_product_id == TiktokProduct.id)
                    & (ProductMatch.status == "CONFIRMED"),
                )
                .where(TiktokVideoProduct.user_id == user.id)
            )
            stmt = stmt.where(TiktokVideo.has_shop_product.is_(True), ~TiktokVideo.video_id.in_(mapped_vids))
        elif map_filter == "no_products":
            stmt = stmt.where(TiktokVideo.has_shop_product.is_(False))

        if search.strip():
            q = f"%{search.strip().lower()}%"
            stmt = stmt.where(
                func.lower(TiktokVideo.description).like(q) | func.lower(TiktokVideo.video_id).like(q)
            )

        total = int((await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one() or 0)
        offset = (page - 1) * page_size
        videos = list(
            (
                await session.execute(
                    stmt.order_by(TiktokVideo.created_time.desc().nullslast(), TiktokVideo.updated_at.desc())
                    .offset(offset)
                    .limit(page_size)
                )
            )
            .scalars()
            .all()
        )

        # Fetch channel handles
        ch_ids = {v.channel_id for v in videos if v.channel_id is not None}
        ch_map: dict[uuid.UUID, str] = {}
        if ch_ids:
            ch_rows = (
                await session.execute(
                    select(TiktokChannel.id, TiktokChannel.handle).where(
                        TiktokChannel.user_id == user.id, TiktokChannel.id.in_(ch_ids)
                    )
                )
            ).all()
            ch_map = {cid: h for cid, h in ch_rows}

        # Fetch asset -> device_machine_id
        asset_ids = [v.asset_id for v in videos if v.asset_id]
        asset_machine_map: dict[str, str] = {}
        if asset_ids:
            asset_rows = (
                await session.execute(
                    select(MediaAsset.asset_id, MediaAsset.device_machine_id).where(
                        MediaAsset.user_id == user.id,
                        MediaAsset.asset_id.in_(asset_ids),
                    )
                )
            ).all()
            for aid, mid in asset_rows:
                asset_machine_map.setdefault(aid, mid)

        # Fetch linked products & confirmed match counts
        vid_ids = [v.video_id for v in videos]
        products_by_vid: dict[str, list[LibraryVideoProductItem]] = {}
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
                )
            ).all()

            tp_uuids = [tp.id for _, tp in link_rows]
            confirmed_counts: dict[uuid.UUID, int] = {}
            if tp_uuids:
                cm_rows = (
                    await session.execute(
                        select(ProductMatch.tiktok_product_id, func.count(ProductMatch.id))
                        .where(
                            ProductMatch.user_id == user.id,
                            ProductMatch.tiktok_product_id.in_(tp_uuids),
                            ProductMatch.status == "CONFIRMED",
                        )
                        .group_by(ProductMatch.tiktok_product_id)
                    )
                ).all()
                confirmed_counts = {tp_id: int(cnt) for tp_id, cnt in cm_rows}

            for vid_key, tp in link_rows:
                clean_prod_cover = (
                    ""
                    if PLACEHOLDER_SHOP_ICON_SUBSTR in (tp.cover_url or "").lower()
                    else (tp.cover_url or "")
                )
                products_by_vid.setdefault(vid_key, []).append(
                    LibraryVideoProductItem(
                        product_id=str(tp.product_id),
                        title=tp.title,
                        anchor_keyword=tp.anchor_keyword,
                        cover_url=clean_prod_cover,
                        confirmed_match_count=confirmed_counts.get(tp.id, 0),
                    )
                )

    await session.commit()
    items = [
        LibraryVideoItem(
            id=str(v.id),
            video_id=str(v.video_id),
            channel_id=str(v.channel_id) if v.channel_id else None,
            channel_handle=ch_map.get(v.channel_id, "") if v.channel_id else "",
            description=v.description,
            duration_sec=int(v.duration_sec),
            cover_url=v.cover_url,
            has_playable_url=bool((v.play_url or "").strip() or (v.play_api_url or "").strip()),
            views=int(v.views),
            likes=int(v.likes),
            comments=int(v.comments),
            shares=int(v.shares),
            has_shop_product=bool(v.has_shop_product),
            is_ec_video=bool(v.is_ec_video),
            local_status=cast(LocalVideoStatus, v.local_status if v.local_status in ("REMOTE", "DOWNLOADED", "MIXED") else "REMOTE"),
            mix_status=v.mix_status,
            asset_id=v.asset_id,
            latest_render_asset_id=v.latest_render_asset_id,
            device_machine_id=asset_machine_map.get(v.asset_id, ""),
            products=products_by_vid.get(v.video_id, []),
            created_time=v.created_time,
            updated_at=v.updated_at,
        )
        for v in videos
    ]
    total_pages = math.ceil(total / page_size) if total > 0 else 0
    return LibraryVideoListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


@router.post("/library/videos/{video_id}/refresh", response_model=RefreshVideoUrlResponse)
@router.post("/library/videos/{video_id}/refresh-url", response_model=RefreshVideoUrlResponse)
async def refresh_library_video_url(
    video_id: str,
    body: RefreshVideoUrlRequest | None = None,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
) -> RefreshVideoUrlResponse:
    req = body or RefreshVideoUrlRequest()
    async with with_tenant_tx(session, user.id):
        video = (
            await session.execute(
                select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == video_id)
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
    try:
        outcome = await _refresh_video_play_url_detailed(
            session,
            user,
            video,
            channel_handle=ch_handle,
            crawler=crawler,
            target_machine_id=req.target_machine_id,
            force_page_refetch=req.force_page_refetch,
        )
    except Exception as exc:
        await log_activity(
            uid,
            area="download",
            level="ERROR",
            action_status="DOWNLOAD_FAILED",
            message=f"Làm mới link tải video thất bại: {exc}",
            video_id=vid_str,
        )
        raise
    return RefreshVideoUrlResponse(
        video_id=str(video.video_id),
        has_playable_url=bool((outcome.play_url or "").strip()),
        http_status=outcome.http_status,
        followed_redirects=False,
        cover_url=outcome.cover_url,
        products_refreshed=outcome.products_refreshed,
        refreshed_via=outcome.refreshed_via,
    )


@router.get("/downloads", response_model=DownloadJobListResponse)
async def list_downloads(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    status: str = Query(default=""),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> DownloadJobListResponse:
    async with with_tenant_tx(session, user.id):
        stmt = select(DownloadJob).where(DownloadJob.user_id == user.id)
        if status.strip():
            stmt = stmt.where(DownloadJob.status == status.strip().upper())
        total = int((await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one() or 0)
        rows = list(
            (
                await session.execute(
                    stmt.order_by(DownloadJob.created_at.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            )
            .scalars()
            .all()
        )
    await session.commit()
    return DownloadJobListResponse(
        items=[_serialize_download_job(j) for j in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


async def _load_download_max_concurrency(session: AsyncSession, user_id: uuid.UUID) -> int:
    raw = (
        await session.execute(
            select(UserSetting.value_json).where(
                UserSetting.user_id == user_id,
                UserSetting.key == "download.max_concurrency",
            )
        )
    ).scalar_one_or_none()
    if raw is None or isinstance(raw, bool):
        return 3
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return 3
    return max(1, min(8, val))


@router.post("/downloads", response_model=CreateDownloadsResponse, status_code=201)
async def create_downloads(
    body: CreateDownloadsRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
    tunnel: TunnelHubProtocol = Depends(get_tunnel_dep),
    realtime: RealtimeHub = Depends(get_realtime_dep),
) -> CreateDownloadsResponse:
    vid_ids: list[str] = []
    if body.video_id:
        vid_ids.append(body.video_id.strip())
    for v in body.video_ids:
        clean = v.strip()
        if clean and clean not in vid_ids:
            vid_ids.append(clean)
    if not vid_ids:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message="Cần chọn ít nhất 1 video_id để tải về máy tính.",
        )

    async with with_tenant_tx(session, user.id):
        dl_conc = await _load_download_max_concurrency(session, user.id)
    await session.commit()

    # Pre-validate & pre-enqueue all DownloadJobs as QUEUED so the Progress Tray shows real waiting items
    prepared: list[tuple[uuid.UUID, str, str]] = []
    async with with_tenant_tx(session, user.id):
        for vid_id in vid_ids:
            video = (
                await session.execute(
                    select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == vid_id)
                )
            ).scalar_one_or_none()
            if video is None:
                raise AppError(
                    status_code=404,
                    code=ErrorCode.NOT_FOUND,
                    message=f"Không tìm thấy video {vid_id}.",
                    details={"video_id": vid_id},
                )
            ch_handle = ""
            if video.channel_id is not None:
                ch = await session.get(TiktokChannel, video.channel_id)
                if ch is not None:
                    ch_handle = ch.handle
            job = DownloadJob(
                user_id=user.id,
                video_id=video.video_id,
                device_machine_id=body.target_machine_id or "",
                status="QUEUED",
            )
            session.add(job)
            await session.flush()
            prepared.append((job.id, str(video.video_id), ch_handle))
    await session.commit()

    uid = user.id
    if len(prepared) > 1:
        q_msg = f"Đang xếp hàng chờ luồng tải (tối đa {dl_conc} cùng lúc)..."
        for job_id_val, vid_str, _ in prepared:
            await enqueue_task(
                uid,
                task_id=f"download_{vid_str}",
                kind="download",
                label=f"Tải MP4 #{vid_str[-6:]}",
                detail=q_msg,
                realtime=realtime,
            )
            await realtime.emit(
                uid,
                "download.progress",
                {
                    "job_id": str(job_id_val),
                    "video_id": vid_str,
                    "status": "QUEUED",
                    "progress": 0,
                    "message": q_msg,
                },
            )

    finished_jids: set[uuid.UUID] = set()

    async def _process_one(work_session: AsyncSession, job_id_val: uuid.UUID, vid_id: str, ch_handle: str) -> DownloadJobItem:
        async with with_tenant_tx(work_session, uid):
            job = await work_session.get(DownloadJob, job_id_val)
            video = (
                await work_session.execute(
                    select(TiktokVideo).where(TiktokVideo.user_id == uid, TiktokVideo.video_id == vid_id)
                )
            ).scalar_one_or_none()
            if job is None or video is None:
                raise AppError(
                    status_code=404,
                    code=ErrorCode.NOT_FOUND,
                    message=f"Không tìm thấy video {vid_id}.",
                    details={"video_id": vid_id},
                )
        await work_session.commit()

        final_job = await _execute_desktop_download(
            work_session,
            user,
            job,
            video,
            channel_handle=ch_handle,
            crawler=crawler,
            tunnel=tunnel,
            realtime=realtime,
            target_machine_id=body.target_machine_id,
            refresh_url=body.refresh_url,
        )
        finished_jids.add(job_id_val)
        return _serialize_download_job(final_job)

    try:
        if len(prepared) <= 1 or dl_conc <= 1:
            jobs_out = [await _process_one(session, jid, vid_id, ch_h) for jid, vid_id, ch_h in prepared]
        else:
            sem = asyncio.Semaphore(dl_conc)
            factory = get_session_factory()

            async def _worker(jid: uuid.UUID, vid_id: str, ch_h: str) -> DownloadJobItem:
                async with sem, factory() as worker_session:
                    return await _process_one(worker_session, jid, vid_id, ch_h)

            jobs_out = list(await asyncio.gather(*(_worker(jid, vid_id, ch_h) for jid, vid_id, ch_h in prepared)))
    finally:
        # Ensure no pre-created QUEUED DownloadJob is ever stranded in DB or TaskTracker on early abort
        orphans = [(jid, vid_str) for jid, vid_str, _ in prepared if jid not in finished_jids]
        if orphans:
            cleanup_factory = get_session_factory()
            now_abort = datetime.now(UTC)
            with contextlib.suppress(Exception):
                async with cleanup_factory() as cleanup_session:
                    async with with_tenant_tx(cleanup_session, uid):
                        for ojid, _ in orphans:
                            db_orphan = await cleanup_session.get(DownloadJob, ojid)
                            if db_orphan is not None and db_orphan.status in ("QUEUED", "DOWNLOADING"):
                                db_orphan.status = "FAILED"
                                db_orphan.error = "DOWNLOAD_ABORTED"
                                db_orphan.updated_at = now_abort
                        await cleanup_session.flush()
                    if cleanup_session.in_transaction():
                        await cleanup_session.commit()
            for _, ovid in orphans:
                await finish_task(
                    uid,
                    task_id=f"download_{ovid}",
                    kind="download",
                    label=f"Tải MP4 #{ovid[-6:]}",
                    status="error",
                    detail="Tải video MP4 bị gián đoạn trước khi hoàn tất.",
                    realtime=realtime,
                )

    completed = sum(1 for j in jobs_out if j.status == "COMPLETED")
    failed = len(jobs_out) - completed
    is_batch = len(jobs_out) > 1
    if is_batch:
        lvl = "SUCCESS" if failed == 0 else ("ERROR" if completed == 0 else "WARNING")
        item_errs = [
            {
                "action_status": "DOWNLOAD_FAILED",
                "message": f"Tải video MP4 thất bại: {item.error or 'Không xác định.'}",
                "video_id": item.video_id,
                "job_id": item.id,
            }
            for item in jobs_out
            if item.status != "COMPLETED"
        ]
        await log_activity_batch(
            uid,
            area="download",
            summary_level=lvl,
            summary_action_status="DOWNLOADED" if completed > 0 else "DOWNLOAD_FAILED",
            summary_message=f"Tải hàng loạt {len(jobs_out)} video MP4: {completed} thành công, {failed} lỗi.",
            item_errors=item_errs,
            realtime=realtime,
        )
    elif completed == 1:
        await log_activity(
            uid,
            area="download",
            level="SUCCESS",
            action_status="DOWNLOADED",
            message="Đã tải video MP4 về máy tính thành công.",
            video_id=jobs_out[0].video_id,
            job_id=uuid.UUID(jobs_out[0].id),
            realtime=realtime,
        )
    elif len(jobs_out) == 1:
        await log_activity(
            uid,
            area="download",
            level="ERROR",
            action_status="DOWNLOAD_FAILED",
            message=f"Tải video MP4 thất bại: {jobs_out[0].error or 'Không xác định.'}",
            video_id=jobs_out[0].video_id,
            job_id=uuid.UUID(jobs_out[0].id),
            realtime=realtime,
        )
    return CreateDownloadsResponse(jobs=jobs_out, completed=completed, failed=failed)


@router.post("/downloads/{download_id}/retry", response_model=DownloadJobItem)
async def retry_download(
    download_id: str,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
    tunnel: TunnelHubProtocol = Depends(get_tunnel_dep),
    realtime: RealtimeHub = Depends(get_realtime_dep),
) -> DownloadJobItem:
    did = _parse_uuid(download_id, "download_id")
    async with with_tenant_tx(session, user.id):
        job = (
            await session.execute(
                select(DownloadJob).where(DownloadJob.id == did, DownloadJob.user_id == user.id)
            )
        ).scalar_one_or_none()
        if job is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy tác vụ tải xuống.")
        video = (
            await session.execute(
                select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == job.video_id)
            )
        ).scalar_one_or_none()
        if video is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy video tương ứng.")
        ch_handle = ""
        if video.channel_id is not None:
            ch = await session.get(TiktokChannel, video.channel_id)
            if ch is not None:
                ch_handle = ch.handle
    await session.commit()

    final_job = await _execute_desktop_download(
        session,
        user,
        job,
        video,
        channel_handle=ch_handle,
        crawler=crawler,
        tunnel=tunnel,
        realtime=realtime,
        target_machine_id=job.device_machine_id or None,
        refresh_url=True,
    )
    if final_job.status == "COMPLETED":
        await log_activity(
            user.id,
            area="download",
            level="SUCCESS",
            action_status="DOWNLOADED",
            message="Tải lại video MP4 về máy tính thành công.",
            video_id=str(final_job.video_id),
            job_id=final_job.id,
            realtime=realtime,
        )
    else:
        await log_activity(
            user.id,
            area="download",
            level="ERROR",
            action_status="DOWNLOAD_FAILED",
            message=f"Tải lại video MP4 thất bại: {final_job.error or 'Không xác định.'}",
            video_id=str(final_job.video_id),
            job_id=final_job.id,
            realtime=realtime,
        )
    return _serialize_download_job(final_job)


@router.post("/pipeline/quick-run", response_model=QuickRunResponse)
async def pipeline_quick_run(
    body: QuickRunRequest,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
    tunnel: TunnelHubProtocol = Depends(get_tunnel_dep),
    realtime: RealtimeHub = Depends(get_realtime_dep),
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

            done_dl = await _execute_desktop_download(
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

        # Step 2: Mix if preset_id provided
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
                target_mid = source_asset.device_machine_id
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

            dst_asset_id = _sanitize_asset_id(f"rnd_{rjob.id.hex[:16]}")
            try:
                rpc_res = await tunnel.dispatch(
                    user_id=user.id,
                    action="mix",
                    payload={
                        "src_asset_id": source_asset.asset_id,
                        "dst_asset_id": dst_asset_id,
                        "options": to_go_mix_options(preset.params_json),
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

                await session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
                    {"lock_key": f"pub_quota:{acc.id}:{target_date.isoformat()}"},
                )
                _, _, target_date = await quota_guard.check_publish_quota_for_date(
                    session,
                    user,
                    acc.id,
                    sched_at,
                    account_daily_quota=acc.daily_quota,
                    user_setting_daily_quota=user_setting_quota,
                )

                # Gather confirmed matched Shopee products for this video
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
                arq_pool = getattr(request.app.state, "arq_pool", None)
                enqueue_fn = getattr(arq_pool, "enqueue_job", None)
                if arq_pool is not None and callable(enqueue_fn):
                    with contextlib.suppress(Exception):
                        await enqueue_fn(
                            "execute_publish_job",
                            publish_job_id,
                            str(user.id),
                            _job_id=f"pub:{publish_job_id}",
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
