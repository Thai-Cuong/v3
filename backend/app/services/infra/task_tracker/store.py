"""Redis-backed TaskTracker store (noeviction `redis_queue`) & `track_task` context manager."""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, Literal

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.redis_client import get_redis_queue
from app.services.infra.activity_log import emit_realtime_safe
from app.services.infra.realtime_hub import RealtimeHub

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
