"""Read-only unified task aggregator for `GET /api/v3/tasks` and `GET /api/v3/events/summary`."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.models.publishing import PublishJob
from app.models.studio import RenderJob
from app.models.tiktok import DownloadJob
from app.services.infra.task_tracker.store import (
    ACTIVE_PUBLISH_SCHEDULED_STATUSES,
    MAX_FINISHED_TASKS_PER_USER,
    list_tracked_tasks,
)


def _sort_task_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    order = {"running": 0, "queued": 1, "error": 2, "done": 3}
    items.sort(key=lambda t: (order.get(str(t["status"]), 9), -int(t["updated_ms"])))
    active = [t for t in items if t["status"] in ("queued", "running")]
    finished = [t for t in items if t["status"] in ("done", "error")][:MAX_FINISHED_TASKS_PER_USER]
    return [*active, *finished]


async def build_unified_tasks_for_user(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    auto_prepare_mgr: Any | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Strictly read-only unified task reader used by `GET /api/v3/tasks` and `GET /api/v3/events/summary`.

    Stale `download_jobs` / `render_jobs` / `publish_jobs` recovery is owned exclusively by
    ARQ cron `run_stale_recovery_tick` (`recover_stale_background_jobs`), never by HTTP GET.
    """
    now = datetime.now(UTC)

    async with with_tenant_tx(session, user_id):
        dl_rows = (
            await session.execute(
                select(DownloadJob.id, DownloadJob.video_id, DownloadJob.status, DownloadJob.updated_at)
                .where(
                    DownloadJob.user_id == user_id,
                    DownloadJob.status.in_(("QUEUED", "DOWNLOADING")),
                )
                .order_by(DownloadJob.updated_at.desc())
            )
        ).all()

        mix_rows = (
            await session.execute(
                select(RenderJob.id, RenderJob.video_id, RenderJob.status, RenderJob.updated_at)
                .where(
                    RenderJob.user_id == user_id,
                    RenderJob.status.in_(("QUEUED", "RUNNING")),
                )
                .order_by(RenderJob.updated_at.desc())
            )
        ).all()

        pub_running_rows = (
            await session.execute(
                select(
                    PublishJob.id,
                    PublishJob.tiktok_video_id,
                    PublishJob.status,
                    PublishJob.checkpoint,
                    PublishJob.updated_at,
                )
                .where(
                    PublishJob.user_id == user_id,
                    PublishJob.status == "RUNNING",
                )
                .order_by(PublishJob.updated_at.desc())
            )
        ).all()

        pub_queued_rows = (
            await session.execute(
                text(
                    """
                    SELECT id, COALESCE(tiktok_video_id, '') AS video_id, status, updated_at
                    FROM publish_jobs
                    WHERE user_id = :uid
                      AND (
                          status = 'RETRY_WAIT'
                          OR (
                              status = 'QUEUED'
                              AND (scheduled_at IS NULL OR scheduled_at <= :now_ts)
                          )
                      )
                    ORDER BY updated_at DESC
                    LIMIT 25
                    """
                ),
                {"uid": user_id, "now_ts": now},
            )
        ).mappings().all()

        publish_scheduled = int(
            (
                await session.execute(
                    select(func.count(PublishJob.id)).where(
                        PublishJob.user_id == user_id,
                        PublishJob.status.in_(ACTIVE_PUBLISH_SCHEDULED_STATUSES),
                    )
                )
            ).scalar_one()
            or 0
        )

    tracked = await list_tracked_tasks(user_id)
    by_id: dict[str, dict[str, Any]] = {item["id"]: item for item in tracked}

    active_pipeline_vids: set[str] = {
        tid[len("pipeline_") :]
        for tid, t in by_id.items()
        if tid.startswith("pipeline_") and t["status"] in ("queued", "running")
    }

    if auto_prepare_mgr is not None and callable(getattr(auto_prepare_mgr, "list_user_tasks", None)):
        for ap in auto_prepare_mgr.list_user_tasks(user_id):
            vid = str(ap.get("video_id") or "")
            if not vid:
                continue
            active_pipeline_vids.add(vid)
            tid = f"pipeline_{vid}"
            if tid in by_id:
                continue
            is_q = ap.get("stage") == "queued"
            upd_raw = ap.get("updated_at")
            try:
                upd_dt = datetime.fromisoformat(str(upd_raw)) if upd_raw else now
            except ValueError:
                upd_dt = now
            by_id[tid] = {
                "id": tid,
                "kind": "pipeline",
                "label": f"Tự tải & Mix #{vid[-6:]}",
                "detail": str(
                    ap.get("message")
                    or ("Đang chờ tới lượt tải & Mix..." if is_q else "Đang tự tải & Mix...")
                ),
                "status": "queued" if is_q else "running",
                "progress": int(ap.get("progress") or (0 if is_q else 35)),
                "updated_at": upd_dt.isoformat(),
                "updated_ms": int(upd_dt.timestamp() * 1000),
            }

    for _jid, vid, st_raw, upd_at in dl_rows[:25]:
        vid_str = str(vid or "")
        if vid_str in active_pipeline_vids:
            continue
        tid = f"download_{vid_str or _jid}"
        if tid in by_id:
            continue
        is_q = str(st_raw) == "QUEUED"
        dt_val = upd_at or now
        by_id[tid] = {
            "id": tid,
            "kind": "download",
            "label": f"Tải MP4 #{vid_str[-6:]}" if vid_str else "Tải video MP4",
            "detail": "Đang xếp hàng chờ luồng tải MP4..." if is_q else "Đang tải video MP4 về máy tính...",
            "status": "queued" if is_q else "running",
            "progress": 0 if is_q else 40,
            "updated_at": dt_val.isoformat(),
            "updated_ms": int(dt_val.timestamp() * 1000),
        }

    for _jid, vid, st_raw, upd_at in mix_rows[:25]:
        vid_str = str(vid or "")
        if vid_str in active_pipeline_vids:
            continue
        tid = f"mix_{vid_str or _jid}"
        if tid in by_id:
            continue
        is_q = str(st_raw) == "QUEUED"
        dt_val = upd_at or now
        by_id[tid] = {
            "id": tid,
            "kind": "mix",
            "label": f"Mix video #{vid_str[-6:]}" if vid_str else "Mix video",
            "detail": "Đang xếp hàng chờ luồng Mix..." if is_q else "Đang xử lý Mix trên máy tính...",
            "status": "queued" if is_q else "running",
            "progress": 0 if is_q else 55,
            "updated_at": dt_val.isoformat(),
            "updated_ms": int(dt_val.timestamp() * 1000),
        }

    for jid, _vid, _st_raw, ckpt, upd_at in pub_running_rows[:25]:
        jid_str = str(jid)
        tid = f"publish_{jid_str}"
        if tid in by_id:
            continue
        dt_val = upd_at or now
        by_id[tid] = {
            "id": tid,
            "kind": "publish",
            "label": f"Đăng bài #{jid_str[:8]}",
            "detail": f"Đang đăng lên Shopee ({ckpt or 'RUNNING'})...",
            "status": "running",
            "progress": 50,
            "updated_at": dt_val.isoformat(),
            "updated_ms": int(dt_val.timestamp() * 1000),
        }

    for pr in pub_queued_rows[:25]:
        jid_str = str(pr["id"])
        tid = f"publish_{jid_str}"
        if tid in by_id:
            continue
        st_str = str(pr["status"])
        dt_val = pr["updated_at"] or now
        by_id[tid] = {
            "id": tid,
            "kind": "publish",
            "label": f"Đăng bài #{jid_str[:8]}",
            "detail": (
                "Tạm lỗi — đang chờ thử lại tự động"
                if st_str == "RETRY_WAIT"
                else "Đã tới giờ đăng — đang chờ luồng xử lý..."
            ),
            "status": "queued",
            "progress": 0,
            "updated_at": dt_val.isoformat(),
            "updated_ms": int(dt_val.timestamp() * 1000),
        }

    all_tasks = _sort_task_items(list(by_id.values()))

    downloads_queued = sum(1 for r in dl_rows if str(r[2]) == "QUEUED")
    downloads_running = sum(1 for r in dl_rows if str(r[2]) == "DOWNLOADING")
    downloads_active = downloads_queued + downloads_running

    mix_queued = sum(1 for r in mix_rows if str(r[2]) == "QUEUED")
    mix_running = sum(1 for r in mix_rows if str(r[2]) == "RUNNING")
    mix_active = mix_queued + mix_running

    publish_running = len(pub_running_rows)
    publish_queued = len(pub_queued_rows)
    total_queued = sum(1 for t in all_tasks if t["status"] == "queued")

    counts = {
        "downloads_active": downloads_active,
        "downloads_queued": downloads_queued,
        "downloads_running": downloads_running,
        "mix_active": mix_active,
        "mix_queued": mix_queued,
        "mix_running": mix_running,
        "publish_running": publish_running,
        "publish_queued": publish_queued,
        "publish_scheduled": publish_scheduled,
        "total_running": downloads_active + mix_active + publish_running,
        "total_queued": max(total_queued, downloads_queued + mix_queued + publish_queued),
    }
    return all_tasks, counts
