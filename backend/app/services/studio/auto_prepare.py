"""Auto-Prepare Pipeline Service (W7-4): Auto-Download MP4 + Default Mix with 0 api/router imports."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from datetime import UTC, datetime
from typing import Any

from app.core.database import get_session_factory, with_tenant_tx
from app.models.auth import User
from app.models.tiktok import TiktokVideo
from app.services.infra.activity_log import log_activity
from app.services.infra.egress_client import TunnelHubProtocol
from app.services.infra.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.infra.task_tracker import upsert_task
from app.services.infra.tunnel_hub import get_tunnel_hub
from app.services.studio.auto_prepare_queries import (
    get_online_devices_safe,
    load_auto_prepare_settings,
    select_eligible_confirmed_videos,
    select_eligible_crawled_videos,
)
from app.services.studio.auto_prepare_runner import run_prepare_single_video
from app.services.tiktok.crawler_service import TiktokCrawlerService, get_tiktok_crawler

__all__ = [
    "AutoPrepareManager",
    "get_auto_prepare_manager",
    "load_auto_prepare_settings",
]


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

        online_devices = get_online_devices_safe(eff_tunnel, user.id)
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
                run_prepare_single_video(
                    user=user,
                    video_id=vid_id,
                    target_machine_id=target_machine_id,
                    dl_sem=self._get_download_sem(user.id, dl_limit),
                    mix_sem=self._get_mix_sem(user.id, mix_limit),
                    session_factory=factory,
                    tunnel=eff_tunnel,
                    realtime=eff_realtime,
                    crawler=eff_crawler,
                    emit_progress=self._emit_progress,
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

            eligible, skip_reason = await select_eligible_crawled_videos(
                session,
                user.id,
                unique_vids,
                want_no_cart=want_no_cart,
                want_matched=want_matched,
            )
            if skip_reason:
                return {"scheduled": 0, "video_ids": [], "skipped_reason": skip_reason}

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
            candidate_videos, skip_reason = await select_eligible_confirmed_videos(session, user.id, unique_tp_uuids)
            if skip_reason:
                return {"scheduled": 0, "video_ids": [], "skipped_reason": skip_reason}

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

    async def wait_all(self, max_wait_sec: float = 15.0) -> None:
        tasks = [t for t in self._inflight.values() if not t.done()]
        if not tasks:
            return
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(max_wait_sec):
                await asyncio.gather(*tasks, return_exceptions=True)

    async def shutdown(self) -> None:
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
