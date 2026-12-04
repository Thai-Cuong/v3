"""Auto-Prepare Pipeline Service (W7-4): Auto-Download MP4 + Default Mix after Shopee product match confirmation.

Deduplicated per `(user_id, video_id)` background task manager with clean shutdown,
per-user download/mix concurrency semaphores, 2-tier `cdn_expired` retry reuse,
and `pipeline.progress` realtime events via `RealtimeHub`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session_factory, with_tenant_tx
from app.models.auth import User
from app.models.matching import ProductMatch
from app.models.publishing import UserSetting
from app.models.studio import MixPreset
from app.models.tiktok import DownloadJob, TiktokChannel, TiktokProduct, TiktokVideo, TiktokVideoProduct
from app.routers.library import _execute_desktop_download
from app.routers.studio import _ensure_default_presets, _run_mix_for_video
from app.services.activity_log import log_activity
from app.services.egress_client import TunnelHubProtocol
from app.services.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.task_tracker import upsert_task
from app.services.tiktok_crawler import TiktokCrawlerService, get_tiktok_crawler
from app.services.tunnel_hub import get_tunnel_hub

logger = logging.getLogger(__name__)


def _parse_bool_setting(raw: Any, default: bool) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    return bool(raw)


def _parse_int_setting(raw: Any, default: int, lo: int, hi: int) -> int:
    if raw is None or isinstance(raw, bool):
        return default
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, val))


async def load_auto_prepare_settings(
    session: AsyncSession,
    user_id: uuid.UUID,
) -> dict[str, Any]:
    """Load `pipeline.auto_prepare_*` and download/mix concurrency limits from `user_settings`."""
    rows = (
        await session.execute(
            select(UserSetting.key, UserSetting.value_json).where(
                UserSetting.user_id == user_id,
                UserSetting.key.in_(
                    (
                        "pipeline.auto_prepare_on_match",
                        "pipeline.auto_prepare_no_cart_videos",
                        "download.max_concurrency",
                        "mix.max_concurrency",
                    )
                ),
            )
        )
    ).all()
    kv = {str(k): v for k, v in rows}
    return {
        "auto_prepare_on_match": _parse_bool_setting(kv.get("pipeline.auto_prepare_on_match"), True),
        "auto_prepare_no_cart_videos": _parse_bool_setting(kv.get("pipeline.auto_prepare_no_cart_videos"), False),
        "download_max_concurrency": _parse_int_setting(kv.get("download.max_concurrency"), 3, 1, 8),
        "mix_max_concurrency": _parse_int_setting(kv.get("mix.max_concurrency"), 2, 1, 6),
    }


def _get_online_devices_safe(tunnel: Any, user_id: uuid.UUID) -> list[dict[str, Any]]:
    fn = getattr(tunnel, "get_online_devices", None)
    if not callable(fn):
        return []
    try:
        devices = fn(user_id)
        if not devices:
            devices = fn(str(user_id))
        return list(devices) if isinstance(devices, list) else []
    except Exception:
        return []


class AutoPrepareManager:
    """Manages deduplicated background auto-download & auto-mix tasks per `(user_id, video_id)`."""

    def __init__(self) -> None:
        self._inflight: dict[tuple[str, str], asyncio.Task[None]] = {}
        self._states: dict[tuple[str, str], dict[str, Any]] = {}
        self._download_sems: dict[tuple[str, int], asyncio.Semaphore] = {}
        self._mix_sems: dict[tuple[str, int], asyncio.Semaphore] = {}

    def _get_download_sem(self, user_id: uuid.UUID, limit: int) -> asyncio.Semaphore:
        key = (str(user_id), max(1, min(8, limit)))
        sem = self._download_sems.get(key)
        if sem is None:
            sem = asyncio.Semaphore(key[1])
            self._download_sems[key] = sem
        return sem

    def _get_mix_sem(self, user_id: uuid.UUID, limit: int) -> asyncio.Semaphore:
        key = (str(user_id), max(1, min(6, limit)))
        sem = self._mix_sems.get(key)
        if sem is None:
            sem = asyncio.Semaphore(key[1])
            self._mix_sems[key] = sem
        return sem

    async def _emit_progress(
        self,
        realtime: RealtimeHub,
        user_id: uuid.UUID,
        *,
        video_id: str,
        stage: str,
        progress: int,
        message: str,
    ) -> None:
        now_iso = datetime.now(UTC).isoformat()
        state_key = (str(user_id), str(video_id))
        if stage in ("queued", "downloading", "mixing"):
            self._states[state_key] = {
                "video_id": str(video_id),
                "stage": stage,
                "progress": int(progress),
                "message": message,
                "updated_at": now_iso,
            }
        else:
            self._states.pop(state_key, None)

        tracker_status = (
            "queued"
            if stage == "queued"
            else ("error" if stage == "error" else ("done" if stage in ("done", "skipped_offline") else "running"))
        )
        await upsert_task(
            user_id,
            task_id=f"pipeline_{video_id}",
            kind="pipeline",
            label=f"Tự tải & Mix #{str(video_id)[-6:]}",
            status=tracker_status,
            detail=message,
            progress=int(progress),
            realtime=realtime,
        )

        with contextlib.suppress(Exception):
            await realtime.emit(
                user_id,
                "pipeline.progress",
                {
                    "video_id": str(video_id),
                    "stage": stage,
                    "progress": int(progress),
                    "message": message,
                    "updated_at": now_iso,
                },
            )

    def inflight_keys(self) -> set[tuple[str, str]]:
        return set(self._inflight.keys())

    def list_user_tasks(self, user_id: uuid.UUID | str) -> list[dict[str, Any]]:
        uid = str(user_id)
        items: list[dict[str, Any]] = []
        for (k_uid, k_vid), st in list(self._states.items()):
            if k_uid != uid:
                continue
            task = self._inflight.get((k_uid, k_vid))
            if task is not None and task.done():
                self._states.pop((k_uid, k_vid), None)
                continue
            items.append(dict(st))
        return items

    async def _enqueue_candidate_videos(
        self,
        *,
        user: User,
        candidate_videos: list[TiktokVideo],
        dl_limit: int,
        mix_limit: int,
        factory: Any,
        eff_tunnel: TunnelHubProtocol,
        eff_realtime: RealtimeHub,
        eff_crawler: TiktokCrawlerService,
    ) -> dict[str, Any]:
        if not candidate_videos:
            return {"scheduled": 0, "video_ids": [], "skipped_reason": "already_mixed"}

        online_devices = _get_online_devices_safe(eff_tunnel, user.id)
        if not online_devices:
            for vid in candidate_videos:
                await self._emit_progress(
                    eff_realtime,
                    user.id,
                    video_id=str(vid.video_id),
                    stage="skipped_offline",
                    progress=0,
                    message="Mở ứng dụng máy tính để tự động tải và Mix video.",
                )
            await log_activity(
                user.id,
                area="download",
                level="WARNING",
                action_status="WARNING",
                message=f"Bỏ qua tự động tải & Mix cho {len(candidate_videos)} video vì App máy tính ShopeeVideo.exe đang tắt.",
                video_id=str(candidate_videos[0].video_id) if len(candidate_videos) == 1 else "",
                session_factory=factory,
                realtime=eff_realtime,
            )
            return {"scheduled": 0, "video_ids": [], "skipped_reason": "skipped_offline"}

        target_machine_id = str(online_devices[0].get("machine_id") or "") or None
        scheduled_ids: list[str] = []
        for vid in candidate_videos:
            vid_id = str(vid.video_id)
            dedup_key = (str(user.id), vid_id)
            existing_task = self._inflight.get(dedup_key)
            if existing_task is not None and not existing_task.done():
                continue

            await self._emit_progress(
                eff_realtime,
                user.id,
                video_id=vid_id,
                stage="queued",
                progress=5,
                message="Đã xếp hàng tự động tải và Mix video.",
            )

            task = asyncio.create_task(
                self._prepare_single_video(
                    user=user,
                    video_id=vid_id,
                    target_machine_id=target_machine_id,
                    dl_limit=dl_limit,
                    mix_limit=mix_limit,
                    session_factory=factory,
                    tunnel=eff_tunnel,
                    realtime=eff_realtime,
                    crawler=eff_crawler,
                ),
                name=f"auto_prepare:{user.id}:{vid_id}",
            )
            self._inflight[dedup_key] = task

            def _cleanup(_t: asyncio.Task[None], _k: tuple[str, str] = dedup_key) -> None:
                if self._inflight.get(_k) is _t:
                    self._inflight.pop(_k, None)
                self._states.pop(_k, None)

            task.add_done_callback(_cleanup)
            scheduled_ids.append(vid_id)

        return {"scheduled": len(scheduled_ids), "video_ids": scheduled_ids, "skipped_reason": ""}

    async def schedule_for_crawled_videos(
        self,
        *,
        user: User,
        video_ids: list[str],
        session_factory: Any | None = None,
        tunnel: TunnelHubProtocol | None = None,
        realtime: RealtimeHub | None = None,
        crawler: TiktokCrawlerService | None = None,
    ) -> dict[str, Any]:
        """Trigger background auto-download + auto-mix after a TikTok channel crawl for:
        1. Cartless videos when `pipeline.auto_prepare_no_cart_videos` is enabled.
        2. Videos linked to already-CONFIRMED TikTok products (cross-channel match memory)
           when `pipeline.auto_prepare_on_match` is enabled.
        """
        unique_vids = list(dict.fromkeys(str(v).strip() for v in video_ids if str(v).strip()))
        if not unique_vids:
            return {"scheduled": 0, "video_ids": [], "skipped_reason": "empty_videos"}

        factory = session_factory or get_session_factory()
        eff_tunnel: TunnelHubProtocol = tunnel or get_tunnel_hub()
        eff_realtime: RealtimeHub = realtime or get_realtime_hub()
        eff_crawler: TiktokCrawlerService = crawler or get_tiktok_crawler()

        async with factory() as session, with_tenant_tx(session, user.id):
            cfg = await load_auto_prepare_settings(session, user.id)
            want_no_cart = bool(cfg["auto_prepare_no_cart_videos"])
            want_matched = bool(cfg["auto_prepare_on_match"])
            if not want_no_cart and not want_matched:
                return {"scheduled": 0, "video_ids": [], "skipped_reason": "disabled"}

            unmixed_videos = list(
                (
                    await session.execute(
                        select(TiktokVideo).where(
                            TiktokVideo.user_id == user.id,
                            TiktokVideo.video_id.in_(unique_vids),
                            TiktokVideo.local_status != "MIXED",
                        )
                    )
                )
                .scalars()
                .all()
            )
            if not unmixed_videos:
                return {"scheduled": 0, "video_ids": [], "skipped_reason": "already_mixed"}

            unmixed_ids = [str(v.video_id) for v in unmixed_videos]
            link_rows = (
                await session.execute(
                    select(TiktokVideoProduct.video_id, TiktokVideoProduct.product_id).where(
                        TiktokVideoProduct.user_id == user.id,
                        TiktokVideoProduct.video_id.in_(unmixed_ids),
                    )
                )
            ).all()
            vid_to_pids: dict[str, set[str]] = {}
            all_pids: set[str] = set()
            for v_id, p_id in link_rows:
                vid_to_pids.setdefault(str(v_id), set()).add(str(p_id))
                all_pids.add(str(p_id))

            confirmed_ext_pids: set[str] = set()
            if want_matched and all_pids:
                confirmed_rows = (
                    await session.execute(
                        select(TiktokProduct.product_id)
                        .join(ProductMatch, ProductMatch.tiktok_product_id == TiktokProduct.id)
                        .where(
                            TiktokProduct.user_id == user.id,
                            TiktokProduct.product_id.in_(list(all_pids)),
                            ProductMatch.user_id == user.id,
                            ProductMatch.status == "CONFIRMED",
                        )
                        .distinct()
                    )
                ).scalars().all()
                confirmed_ext_pids = {str(p) for p in confirmed_rows}

            eligible: list[TiktokVideo] = []
            for vid in unmixed_videos:
                v_key = str(vid.video_id)
                pids = vid_to_pids.get(v_key, set())
                if not pids:
                    if want_no_cart:
                        eligible.append(vid)
                elif want_matched and (pids & confirmed_ext_pids):
                    eligible.append(vid)

        if not eligible:
            return {"scheduled": 0, "video_ids": [], "skipped_reason": "no_eligible_videos"}

        return await self._enqueue_candidate_videos(
            user=user,
            candidate_videos=eligible,
            dl_limit=int(cfg["download_max_concurrency"]),
            mix_limit=int(cfg["mix_max_concurrency"]),
            factory=factory,
            eff_tunnel=eff_tunnel,
            eff_realtime=eff_realtime,
            eff_crawler=eff_crawler,
        )

    async def schedule_for_confirmed_products(
        self,
        *,
        user: User,
        tiktok_product_uuids: list[uuid.UUID],
        session_factory: Any | None = None,
        tunnel: TunnelHubProtocol | None = None,
        realtime: RealtimeHub | None = None,
        crawler: TiktokCrawlerService | None = None,
    ) -> dict[str, Any]:
        """Trigger background auto-download + auto-mix for unmixed videos linked to confirmed products."""
        unique_tp_uuids = list(dict.fromkeys(tiktok_product_uuids))
        if not unique_tp_uuids:
            return {"scheduled": 0, "video_ids": [], "skipped_reason": "empty_products"}

        factory = session_factory or get_session_factory()
        eff_tunnel: TunnelHubProtocol = tunnel or get_tunnel_hub()
        eff_realtime: RealtimeHub = realtime or get_realtime_hub()
        eff_crawler: TiktokCrawlerService = crawler or get_tiktok_crawler()

        async with factory() as session, with_tenant_tx(session, user.id):
            cfg = await load_auto_prepare_settings(session, user.id)
            if not cfg["auto_prepare_on_match"]:
                return {"scheduled": 0, "video_ids": [], "skipped_reason": "disabled"}

            # Strictly verify confirmed matches exist for these products so unconfirmed videos are NEVER prepared
            confirmed_tp_ids = list(
                (
                    await session.execute(
                        select(ProductMatch.tiktok_product_id)
                        .where(
                            ProductMatch.user_id == user.id,
                            ProductMatch.tiktok_product_id.in_(unique_tp_uuids),
                            ProductMatch.status == "CONFIRMED",
                        )
                        .distinct()
                    )
                )
                .scalars()
                .all()
            )
            if not confirmed_tp_ids:
                return {"scheduled": 0, "video_ids": [], "skipped_reason": "unconfirmed"}

            ext_product_ids = list(
                (
                    await session.execute(
                        select(TiktokProduct.product_id).where(
                            TiktokProduct.user_id == user.id,
                            TiktokProduct.id.in_(confirmed_tp_ids),
                        )
                    )
                )
                .scalars()
                .all()
            )
            if not ext_product_ids:
                return {"scheduled": 0, "video_ids": [], "skipped_reason": "no_products"}

            linked_video_ids = list(
                (
                    await session.execute(
                        select(TiktokVideoProduct.video_id)
                        .where(
                            TiktokVideoProduct.user_id == user.id,
                            TiktokVideoProduct.product_id.in_(ext_product_ids),
                        )
                        .distinct()
                    )
                )
                .scalars()
                .all()
            )
            if not linked_video_ids:
                return {"scheduled": 0, "video_ids": [], "skipped_reason": "no_linked_videos"}

            candidate_videos = list(
                (
                    await session.execute(
                        select(TiktokVideo).where(
                            TiktokVideo.user_id == user.id,
                            TiktokVideo.video_id.in_(linked_video_ids),
                            TiktokVideo.local_status != "MIXED",
                        )
                    )
                )
                .scalars()
                .all()
            )

        return await self._enqueue_candidate_videos(
            user=user,
            candidate_videos=candidate_videos,
            dl_limit=int(cfg["download_max_concurrency"]),
            mix_limit=int(cfg["mix_max_concurrency"]),
            factory=factory,
            eff_tunnel=eff_tunnel,
            eff_realtime=eff_realtime,
            eff_crawler=eff_crawler,
        )

    async def _prepare_single_video(
        self,
        *,
        user: User,
        video_id: str,
        target_machine_id: str | None,
        dl_limit: int,
        mix_limit: int,
        session_factory: Any,
        tunnel: TunnelHubProtocol,
        realtime: RealtimeHub,
        crawler: TiktokCrawlerService,
    ) -> None:
        dl_sem = self._get_download_sem(user.id, dl_limit)
        mix_sem = self._get_mix_sem(user.id, mix_limit)

        try:
            async with session_factory() as session, with_tenant_tx(session, user.id):
                video = (
                    await session.execute(
                        select(TiktokVideo).where(
                            TiktokVideo.user_id == user.id,
                            TiktokVideo.video_id == video_id,
                        )
                    )
                ).scalar_one_or_none()
                if video is None:
                    return
                if video.local_status == "MIXED":
                    await self._emit_progress(
                        realtime,
                        user.id,
                        video_id=video_id,
                        stage="done",
                        progress=100,
                        message="Video đã được Mix sẵn sàng.",
                    )
                    return

                ch_handle = ""
                if video.channel_id is not None:
                    ch = await session.get(TiktokChannel, video.channel_id)
                    if ch is not None:
                        ch_handle = ch.handle
                needs_download = video.local_status == "REMOTE" or not video.asset_id

            # Step 1: Download MP4 on desktop PC (DO NOT hold DB session while waiting on dl_sem)
            if needs_download:
                async with dl_sem:
                    await self._emit_progress(
                        realtime,
                        user.id,
                        video_id=video_id,
                        stage="downloading",
                        progress=25,
                        message="Đang tự động tải video về máy tính...",
                    )
                    async with session_factory() as session:
                        async with with_tenant_tx(session, user.id):
                            video = (
                                await session.execute(
                                    select(TiktokVideo).where(
                                        TiktokVideo.user_id == user.id,
                                        TiktokVideo.video_id == video_id,
                                    )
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

                        final_dl = await _execute_desktop_download(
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
                        await self._emit_progress(
                            realtime,
                            user.id,
                            video_id=video_id,
                            stage="error",
                            progress=0,
                            message=err_msg,
                        )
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

            # Step 2: Mix video using user's default MixPreset (DO NOT hold DB session while waiting on mix_sem)
            async with mix_sem:
                async with session_factory() as session:
                    async with with_tenant_tx(session, user.id):
                        presets = await _ensure_default_presets(session, user.id)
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
                        await self._emit_progress(
                            realtime,
                            user.id,
                            video_id=video_id,
                            stage="done",
                            progress=100,
                            message="Đã tải xong video gốc (chưa cấu hình mẫu Mix mặc định).",
                        )
                        return

                    await self._emit_progress(
                        realtime,
                        user.id,
                        video_id=video_id,
                        stage="mixing",
                        progress=65,
                        message=f"Đang tự động Mix video ({preset_name})...",
                    )
                    mix_res = await _run_mix_for_video(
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
                    await self._emit_progress(
                        realtime,
                        user.id,
                        video_id=video_id,
                        stage="error",
                        progress=0,
                        message=mix_err,
                    )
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

            await self._emit_progress(
                realtime,
                user.id,
                video_id=video_id,
                stage="done",
                progress=100,
                message="Video đã tải và Mix hoàn tất, sẵn sàng lên lịch đăng.",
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
            await self._emit_progress(
                realtime,
                user.id,
                video_id=video_id,
                stage="error",
                progress=0,
                message=err_msg,
            )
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

    async def wait_all(self, max_wait_sec: float = 15.0) -> None:
        """Await all currently active auto-prepare tasks (used by tests & graceful drain)."""
        tasks = [t for t in self._inflight.values() if not t.done()]
        if not tasks:
            return
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(max_wait_sec):
                await asyncio.gather(*tasks, return_exceptions=True)

    async def shutdown(self) -> None:
        """Cancel and clean up all in-flight background auto-prepare tasks on app shutdown."""
        tasks = list(self._inflight.values())
        self._inflight.clear()
        self._states.clear()
        for t in tasks:
            if not t.done():
                t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


_auto_prepare_singleton: AutoPrepareManager | None = None


def get_auto_prepare_manager() -> AutoPrepareManager:
    global _auto_prepare_singleton
    if _auto_prepare_singleton is None:
        _auto_prepare_singleton = AutoPrepareManager()
    return _auto_prepare_singleton
