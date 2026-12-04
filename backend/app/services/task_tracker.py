"""Unified Redis-backed TaskTracker (Single Source of Truth for Progress Dialog across API Gateway & ARQ Worker).

Key architectural guarantees:
- Stored in `redis_queue` (noeviction, port 6379) under `tasks:{user_id}` Hash with 24h sliding TTL,
  so heavy Shopee/TikTok caching on `redis_cache` (allkeys-lru) can NEVER evict live tasks.
- `async with track_task(...)` automatically transitions `queued/running -> done` on normal exit
  and `-> error` on ANY exception (AppError, RuntimeError, CancelledError), making stuck spinners impossible.
- Every item carries monotonic `updated_ms` (epoch ms) so stale HTTP responses never overwrite newer WS events.
- `clear_finished_tasks` executes an atomic Lua script inside Redis that ONLY deletes entries whose current
  status is `done` or `error` (cannot race with a retried task) and broadcasts `task.cleared` to all open tabs.
- Stale `queued`/`running` entries older than their `timeout_sec` auto-transition to `error` on read,
  preventing permanent stuck tasks even after an abrupt process crash.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import with_tenant_tx
from app.core.errors import AppError
from app.core.redis_client import get_redis_queue
from app.models.publishing import PublishJob
from app.models.studio import RenderJob
from app.models.tiktok import DownloadJob
from app.services.activity_log import emit_realtime_safe
from app.services.realtime_hub import RealtimeHub

logger = logging.getLogger(__name__)

TaskKind = Literal["pipeline", "download", "mix", "publish", "crawl", "matching", "account", "system"]
TaskStatus = Literal["queued", "running", "done", "error"]

VALID_TASK_KINDS: frozenset[str] = frozenset(
    {"pipeline", "download", "mix", "publish", "crawl", "matching", "account", "system"}
)
VALID_TASK_STATUSES: frozenset[str] = frozenset({"queued", "running", "done", "error"})

ACTIVE_PUBLISH_SCHEDULED_STATUSES: tuple[str, ...] = ("QUEUED", "SCHEDULED", "PREPARING_MIX", "READY")

MAX_FINISHED_TASKS_PER_USER = 50
TASK_HASH_TTL_SECONDS = 86_400  # 24h sliding retention
DEFAULT_TASK_TIMEOUT_SEC = 600  # 10 min safety cap before auto-marking stale

_CLEAR_FINISHED_LUA = """
local entries = redis.call('HGETALL', KEYS[1])
local deleted = 0
for i = 1, #entries, 2 do
    local field = entries[i]
    local val = entries[i + 1]
    if string.find(val, '"status":"done"', 1, true)
       or string.find(val, '"status":"error"', 1, true)
       or string.find(val, '"status": "done"', 1, true)
       or string.find(val, '"status": "error"', 1, true) then
        redis.call('HDEL', KEYS[1], field)
        deleted = deleted + 1
    end
end
return deleted
"""


def _tasks_redis_key(user_id: uuid.UUID | str) -> str:
    return get_settings().prefixed_key(f"tasks:{user_id}")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _normalize_kind(kind: str | None) -> TaskKind:
    cleaned = (kind or "").strip().lower()
    if cleaned in VALID_TASK_KINDS:
        return cleaned  # type: ignore[return-value]
    return "system"


def _normalize_status(status: str | None) -> TaskStatus:
    cleaned = (status or "").strip().lower()
    if cleaned in ("done", "completed", "success", "published", "dryrun_ok", "cancelled", "skipped_offline"):
        return "done"
    if cleaned in ("error", "failed", "outcome_unknown"):
        return "error"
    if cleaned in ("queued", "pending", "retry_wait"):
        return "queued"
    return "running"


def _parse_task_json(raw: str | bytes) -> dict[str, Any] | None:
    try:
        obj = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    except Exception:
        return None
    if not isinstance(obj, dict) or not obj.get("id"):
        return None
    st = str(obj.get("status") or "running")
    if st not in VALID_TASK_STATUSES:
        st = _normalize_status(st)
    kind = _normalize_kind(str(obj.get("kind") or "system"))
    now_iso = datetime.now(UTC).isoformat()
    upd_iso = str(obj.get("updated_at") or now_iso)
    raw_ms = obj.get("updated_ms")
    if isinstance(raw_ms, int) and raw_ms > 0:
        upd_ms = raw_ms
    else:
        try:
            upd_ms = int(datetime.fromisoformat(upd_iso).timestamp() * 1000)
        except ValueError:
            upd_ms = _now_ms()
    timeout_sec = obj.get("timeout_sec")
    eff_timeout = int(timeout_sec) if isinstance(timeout_sec, int) and timeout_sec > 0 else DEFAULT_TASK_TIMEOUT_SEC
    return {
        "id": str(obj["id"]),
        "kind": kind,
        "label": str(obj.get("label") or "Tác vụ nền")[:160],
        "detail": str(obj.get("detail") or "")[:500],
        "status": st,
        "progress": max(0, min(100, int(obj.get("progress") or 0))),
        "updated_at": upd_iso,
        "updated_ms": upd_ms,
        "timeout_sec": eff_timeout,
    }


async def _prune_finished_cap(redis_client: Any, key: str) -> None:
    """Keep ALL queued/running tasks uncapped and at most MAX_FINISHED_TASKS_PER_USER newest finished entries."""
    try:
        raw_map = await redis_client.hgetall(key)
        if not raw_map or len(raw_map) <= MAX_FINISHED_TASKS_PER_USER:
            return
        finished: list[tuple[int, str]] = []
        for field, raw_val in raw_map.items():
            parsed = _parse_task_json(raw_val)
            if parsed is None:
                continue
            if parsed["status"] in ("done", "error"):
                finished.append((int(parsed["updated_ms"]), str(field)))
        if len(finished) <= MAX_FINISHED_TASKS_PER_USER:
            return
        finished.sort(key=lambda pair: pair[0], reverse=True)
        to_drop = [field for _, field in finished[MAX_FINISHED_TASKS_PER_USER:]]
        if to_drop:
            await redis_client.hdel(key, *to_drop)
    except Exception as exc:
        logger.debug("TaskTracker prune ignored: %s", exc)


async def upsert_task(
    user_id: uuid.UUID,
    *,
    task_id: str,
    kind: str,
    label: str,
    status: str,
    detail: str = "",
    progress: int | None = None,
    timeout_sec: int = DEFAULT_TASK_TIMEOUT_SEC,
    emit: bool = True,
    realtime: RealtimeHub | None = None,
    tunnel_proxy_client: Any | None = None,
) -> dict[str, Any]:
    """Create or update a task in Redis (`redis_queue`, noeviction) and broadcast `task.updated`."""
    norm_kind = _normalize_kind(kind)
    norm_status = _normalize_status(status)
    if progress is None:
        eff_progress = 100 if norm_status in ("done", "error") else (0 if norm_status == "queued" else 35)
    else:
        eff_progress = max(0, min(100, int(progress)))
    now_dt = datetime.now(UTC)
    now_iso = now_dt.isoformat()
    now_ms = int(now_dt.timestamp() * 1000)

    record: dict[str, Any] = {
        "id": str(task_id).strip()[:160],
        "kind": norm_kind,
        "label": (label or "Tác vụ nền").strip()[:160],
        "detail": (detail or "").strip()[:500],
        "status": norm_status,
        "progress": eff_progress,
        "updated_at": now_iso,
        "updated_ms": now_ms,
        "timeout_sec": max(60, int(timeout_sec)),
    }

    key = _tasks_redis_key(user_id)
    try:
        rc: Any = get_redis_queue()
        encoded = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        await rc.hset(key, record["id"], encoded)
        await rc.expire(key, TASK_HASH_TTL_SECONDS)
        if norm_status in ("done", "error"):
            await _prune_finished_cap(rc, key)
    except Exception as exc:
        logger.debug("TaskTracker Redis upsert skipped (task=%s): %s", record["id"], exc)

    if emit:
        await emit_realtime_safe(
            user_id,
            "task.updated",
            {
                "id": record["id"],
                "kind": record["kind"],
                "label": record["label"],
                "detail": record["detail"],
                "status": record["status"],
                "progress": record["progress"],
                "updated_at": record["updated_at"],
                "updated_ms": record["updated_ms"],
            },
            realtime=realtime,
            tunnel_proxy_client=tunnel_proxy_client,
        )
    return record


async def enqueue_task(
    user_id: uuid.UUID,
    *,
    task_id: str,
    kind: str,
    label: str,
    detail: str = "Đang xếp hàng chờ xử lý...",
    timeout_sec: int = 900,
    emit: bool = True,
    realtime: RealtimeHub | None = None,
    tunnel_proxy_client: Any | None = None,
) -> dict[str, Any]:
    return await upsert_task(
        user_id,
        task_id=task_id,
        kind=kind,
        label=label,
        status="queued",
        detail=detail,
        progress=0,
        timeout_sec=timeout_sec,
        emit=emit,
        realtime=realtime,
        tunnel_proxy_client=tunnel_proxy_client,
    )


async def finish_task(
    user_id: uuid.UUID,
    *,
    task_id: str,
    kind: str,
    label: str,
    status: Literal["done", "error"] = "done",
    detail: str = "Đã hoàn tất",
    progress: int = 100,
    emit: bool = True,
    realtime: RealtimeHub | None = None,
    tunnel_proxy_client: Any | None = None,
) -> dict[str, Any]:
    return await upsert_task(
        user_id,
        task_id=task_id,
        kind=kind,
        label=label,
        status=status,
        detail=detail,
        progress=progress,
        emit=emit,
        realtime=realtime,
        tunnel_proxy_client=tunnel_proxy_client,
    )


async def clear_finished_tasks(
    user_id: uuid.UUID,
    *,
    emit: bool = True,
    realtime: RealtimeHub | None = None,
    tunnel_proxy_client: Any | None = None,
) -> int:
    """Atomically delete ONLY `done` and `error` tasks in Redis for this user and broadcast `task.cleared`."""
    key = _tasks_redis_key(user_id)
    deleted = 0
    try:
        rc = get_redis_queue()
        res = await rc.eval(_CLEAR_FINISHED_LUA, 1, key)  # type: ignore[misc]
        deleted = int(res or 0)
    except Exception as exc:
        logger.warning("TaskTracker clear_finished_tasks failed for user %s: %s", user_id, exc)

    if emit:
        await emit_realtime_safe(
            user_id,
            "task.cleared",
            {
                "cleared_count": deleted,
                "cleared_at_ms": _now_ms(),
            },
            realtime=realtime,
            tunnel_proxy_client=tunnel_proxy_client,
        )
    return deleted


async def list_tracked_tasks(user_id: uuid.UUID) -> list[dict[str, Any]]:
    """Return all tracked tasks for `user_id` from Redis, auto-failing stale timed-out running/queued tasks."""
    key = _tasks_redis_key(user_id)
    try:
        rc: Any = get_redis_queue()
        raw_map = await rc.hgetall(key)
    except Exception as exc:
        logger.debug("TaskTracker Redis read skipped for user %s: %s", user_id, exc)
        return []

    if not raw_map:
        return []

    now_dt = datetime.now(UTC)
    now_iso = now_dt.isoformat()
    now_ms = int(now_dt.timestamp() * 1000)
    items: list[dict[str, Any]] = []
    stale_updates: dict[str, str] = {}

    for _field, raw_val in raw_map.items():
        parsed = _parse_task_json(raw_val)
        if parsed is None:
            continue
        if parsed["status"] in ("queued", "running"):
            age_ms = now_ms - int(parsed["updated_ms"])
            if age_ms > int(parsed["timeout_sec"]) * 1000:
                parsed["status"] = "error"
                parsed["progress"] = 100
                parsed["detail"] = "Tác vụ quá thời gian chờ hoặc bị gián đoạn."
                parsed["updated_at"] = now_iso
                parsed["updated_ms"] = now_ms
                stale_updates[parsed["id"]] = json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
        items.append(parsed)

    if stale_updates:
        try:
            rc_upd: Any = get_redis_queue()
            await rc_upd.hset(key, mapping=stale_updates)
            await rc_upd.expire(key, TASK_HASH_TTL_SECONDS)
        except Exception as exc:
            logger.debug("TaskTracker stale update ignored: %s", exc)

    return items


class TrackedTaskHandle:
    """Mutable handle yielded by `async with track_task(...)`."""

    def __init__(
        self,
        *,
        user_id: uuid.UUID,
        task_id: str,
        kind: TaskKind,
        label: str,
        timeout_sec: int,
        enabled: bool,
        realtime: RealtimeHub | None,
        tunnel_proxy_client: Any | None,
    ) -> None:
        self.user_id = user_id
        self.task_id = task_id
        self.kind = kind
        self.label = label
        self.timeout_sec = timeout_sec
        self.enabled = enabled
        self._realtime = realtime
        self._tunnel_proxy_client = tunnel_proxy_client
        self.finalized = False
        self._last_detail = ""

    async def update(
        self,
        *,
        progress: int | None = None,
        detail: str | None = None,
        label: str | None = None,
        status: TaskStatus = "running",
    ) -> None:
        if not self.enabled:
            return
        if label is not None:
            self.label = label
        if detail is not None:
            self._last_detail = detail
        await upsert_task(
            self.user_id,
            task_id=self.task_id,
            kind=self.kind,
            label=self.label,
            status=status,
            detail=self._last_detail,
            progress=progress,
            timeout_sec=self.timeout_sec,
            realtime=self._realtime,
            tunnel_proxy_client=self._tunnel_proxy_client,
        )

    async def complete(self, detail: str = "Đã hoàn tất", *, progress: int = 100) -> None:
        self.finalized = True
        self._last_detail = detail
        if not self.enabled:
            return
        await finish_task(
            self.user_id,
            task_id=self.task_id,
            kind=self.kind,
            label=self.label,
            status="done",
            detail=detail,
            progress=progress,
            realtime=self._realtime,
            tunnel_proxy_client=self._tunnel_proxy_client,
        )

    async def fail(self, detail: str = "Gặp lỗi khi xử lý") -> None:
        self.finalized = True
        self._last_detail = detail
        if not self.enabled:
            return
        await finish_task(
            self.user_id,
            task_id=self.task_id,
            kind=self.kind,
            label=self.label,
            status="error",
            detail=detail,
            progress=100,
            realtime=self._realtime,
            tunnel_proxy_client=self._tunnel_proxy_client,
        )


@asynccontextmanager
async def track_task(
    user_id: uuid.UUID,
    *,
    task_id: str,
    kind: str,
    label: str,
    detail: str = "Đang xử lý...",
    initial_progress: int = 10,
    timeout_sec: int = DEFAULT_TASK_TIMEOUT_SEC,
    enabled: bool = True,
    realtime: RealtimeHub | None = None,
    tunnel_proxy_client: Any | None = None,
) -> AsyncIterator[TrackedTaskHandle]:
    """Context manager guaranteeing every tracked task reaches `done` or `error` — never a stuck spinner."""
    norm_kind = _normalize_kind(kind)
    handle = TrackedTaskHandle(
        user_id=user_id,
        task_id=task_id,
        kind=norm_kind,
        label=label,
        timeout_sec=timeout_sec,
        enabled=enabled,
        realtime=realtime,
        tunnel_proxy_client=tunnel_proxy_client,
    )
    if enabled:
        await handle.update(progress=initial_progress, detail=detail, status="running")
    try:
        yield handle
    except BaseException as exc:
        if not handle.finalized:
            err_msg = exc.message if isinstance(exc, AppError) else (str(exc) or type(exc).__name__)
            await handle.fail(f"Gặp lỗi: {err_msg[:300]}")
        raise
    else:
        if not handle.finalized:
            await handle.complete(handle._last_detail or "Đã hoàn tất")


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
    recover_stale_downloads: bool = True,
    stale_minutes: int = 30,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Single unified reader used by BOTH `GET /api/v3/tasks` and `GET /api/v3/events/summary`.

    1. Auto-recovers stale `DownloadJob` rows (>30m) under tenant RLS so orphaned downloads never stick.
    2. Reads DB active counts + due-now queued/running jobs (resilient if Redis restarts).
    3. Merges with Redis `TaskTracker` (all 3 tabs: `queued`, `running`, `done`/`error`), preferring Redis
       when an ID exists in both and deduplicating `download_<vid>`/`mix_<vid>` when `pipeline_<vid>` is active.
    """
    now = datetime.now(UTC)
    stale_cutoff = now - timedelta(minutes=max(1, stale_minutes))

    recovered_dl_count = 0
    async with with_tenant_tx(session, user_id):
        if recover_stale_downloads:
            upd_res = await session.execute(
                update(DownloadJob)
                .where(
                    DownloadJob.user_id == user_id,
                    DownloadJob.status.in_(("QUEUED", "DOWNLOADING")),
                    DownloadJob.updated_at < stale_cutoff,
                )
                .values(
                    status="FAILED",
                    error="DOWNLOAD_INTERRUPTED",
                    updated_at=now,
                )
            )
            recovered_dl_count = int(getattr(upd_res, "rowcount", 0) or 0)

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

    if recovered_dl_count > 0 and session.in_transaction():
        await session.commit()

    tracked = await list_tracked_tasks(user_id)
    by_id: dict[str, dict[str, Any]] = {}
    for item in tracked:
        by_id[item["id"]] = item

    active_pipeline_vids: set[str] = {
        tid[len("pipeline_") :]
        for tid, t in by_id.items()
        if tid.startswith("pipeline_") and t["status"] in ("queued", "running")
    }

    # Include in-memory AutoPrepare tasks if not already in Redis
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

    # DB fallback for active downloads/mixes/publish jobs (deduplicated by ID, resilient to Redis restart)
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
        # Preserve backward-compatible `total_running` contract for legacy tests
        "total_running": downloads_active + mix_active + publish_running,
        "total_queued": max(total_queued, downloads_queued + mix_queued + publish_queued),
    }
    return all_tasks, counts
