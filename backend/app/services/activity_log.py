"""Centralized tenant ActivityEvent logging & realtime `event.logged` / `task.progress` helpers."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session_factory, with_tenant_tx
from app.models.publishing import ActivityEvent
from app.services.realtime_hub import RealtimeHub, get_realtime_hub

logger = logging.getLogger(__name__)

VALID_ACTIVITY_AREAS: frozenset[str] = frozenset(
    {"publish", "download", "mix", "matching", "tiktok", "account", "auth", "system"}
)
VALID_ACTIVITY_LEVELS: frozenset[str] = frozenset({"INFO", "SUCCESS", "WARNING", "ERROR"})

DEFAULT_BATCH_DETAIL_ERROR_CAP = 20

_worker_realtime_proxy: Any | None = None


def set_worker_realtime_proxy(proxy: Any | None) -> None:
    """Register the ARQ worker's `TunnelProxyClient` once at startup for automatic realtime routing."""
    global _worker_realtime_proxy
    _worker_realtime_proxy = proxy


def get_worker_realtime_proxy() -> Any | None:
    return _worker_realtime_proxy


def normalize_area(area: str | None) -> str:
    cleaned = (area or "").strip().lower()
    return cleaned if cleaned in VALID_ACTIVITY_AREAS else "system"


def normalize_level(level: str | None) -> str:
    cleaned = (level or "").strip().upper()
    return cleaned if cleaned in VALID_ACTIVITY_LEVELS else "INFO"


async def emit_realtime_safe(
    user_id: uuid.UUID,
    event: str,
    payload: dict[str, Any],
    *,
    realtime: RealtimeHub | None = None,
    tunnel_proxy_client: Any | None = None,
) -> None:
    """Emit a realtime event seamlessly from either API Gateway (`RealtimeHub`) or ARQ Worker (`TunnelProxyClient`)."""
    try:
        if realtime is not None:
            await realtime.emit(user_id, event, payload)
            return
        proxy = tunnel_proxy_client or _worker_realtime_proxy
        if proxy is not None:
            await proxy.emit_realtime_event(
                user_id=user_id,
                event=event,
                data=payload,
            )
            return
        await get_realtime_hub().emit(user_id, event, payload)
    except Exception as exc:
        logger.debug("%s emit ignored: %s", event, exc)


async def emit_event_logged(
    user_id: uuid.UUID,
    *,
    area: str,
    level: str,
    action_status: str,
    realtime: RealtimeHub | None = None,
    tunnel_proxy_client: Any | None = None,
) -> None:
    """Broadcast `event.logged` so LogsPage refreshes immediately."""
    payload = {
        "area": normalize_area(area),
        "level": normalize_level(level),
        "action_status": (action_status or "").strip()[:80],
        "updated_at": datetime.now(UTC).isoformat(),
    }
    await emit_realtime_safe(
        user_id,
        "event.logged",
        payload,
        realtime=realtime,
        tunnel_proxy_client=tunnel_proxy_client,
    )


async def emit_task_progress(
    user_id: uuid.UUID,
    *,
    task_id: str,
    kind: str,
    label: str,
    status: str,
    detail: str = "",
    progress: int | None = None,
    realtime: RealtimeHub | None = None,
    tunnel_proxy_client: Any | None = None,
) -> None:
    """Legacy wrapper delegating to `emit_realtime_safe` for `task.progress`."""
    payload: dict[str, Any] = {
        "task_id": task_id,
        "kind": kind,
        "label": label,
        "status": status,
        "message": detail,
        "updated_at": datetime.now(UTC).isoformat(),
    }
    if progress is not None:
        payload["progress"] = max(0, min(100, int(progress)))
    await emit_realtime_safe(
        user_id,
        "task.progress",
        payload,
        realtime=realtime,
        tunnel_proxy_client=tunnel_proxy_client,
    )


async def log_activity(
    user_id: uuid.UUID,
    *,
    area: str,
    action_status: str,
    message: str,
    level: str = "INFO",
    account_name: str = "",
    video_id: str = "",
    job_id: uuid.UUID | None = None,
    response_code: int | None = None,
    session: AsyncSession | None = None,
    isolated: bool = True,
    session_factory: Any | None = None,
    emit_ws: bool = True,
    realtime: RealtimeHub | None = None,
    tunnel_proxy_client: Any | None = None,
) -> None:
    """Persist an `ActivityEvent` safely under FORCE RLS and optionally emit `event.logged`.

    - `isolated=True` (default) or `session is None`: opens a dedicated short session with
      `with_tenant_tx(iso_session, user_id)` so the log survives main-tx rollback on error
      and works cleanly when an Admin logs into another user's tenant scope under FORCE RLS.
    - `isolated=False` with an active `session`: appends inside the caller's tenant transaction.
    - For bulk operations: log per-item failures with `emit_ws=False`, and set `emit_ws=True`
      only on the final batch summary log to avoid flooding realtime invalidations.
    """
    norm_area = normalize_area(area)
    norm_level = normalize_level(level)
    norm_status = (action_status or "").strip()[:80]
    norm_msg = (message or "").strip()[:500]
    norm_acc = (account_name or "").strip()[:160]
    norm_vid = (video_id or "").strip()[:120]

    ev = ActivityEvent(
        user_id=user_id,
        level=norm_level,
        area=norm_area,
        action_status=norm_status,
        message=norm_msg,
        account_name=norm_acc,
        video_id=norm_vid,
        job_id=job_id,
        response_code=response_code,
    )

    try:
        if not isolated and session is not None:
            session.add(ev)
        else:
            factory = session_factory or get_session_factory()
            async with factory() as iso_session:
                async with with_tenant_tx(iso_session, user_id):
                    iso_session.add(ev)
                    await iso_session.flush()
                if iso_session.in_transaction():
                    await iso_session.commit()
    except Exception as exc:
        logger.warning(
            "log_activity failed (user=%s area=%s status=%s): %s",
            user_id,
            norm_area,
            norm_status,
            exc,
        )
        return

    if emit_ws:
        await emit_event_logged(
            user_id,
            area=norm_area,
            level=norm_level,
            action_status=norm_status,
            realtime=realtime,
            tunnel_proxy_client=tunnel_proxy_client,
        )


async def log_activity_batch(
    user_id: uuid.UUID,
    *,
    area: str,
    summary_level: str,
    summary_action_status: str,
    summary_message: str,
    item_errors: list[dict[str, Any]] | None = None,
    max_detail_errors: int = DEFAULT_BATCH_DETAIL_ERROR_CAP,
    account_name: str = "",
    video_id: str = "",
    job_id: uuid.UUID | None = None,
    session_factory: Any | None = None,
    emit_ws: bool = True,
    realtime: RealtimeHub | None = None,
    tunnel_proxy_client: Any | None = None,
) -> None:
    """Persist up to `max_detail_errors` item failures + 1 batch summary in a SINGLE DB transaction & 1 WS event."""
    norm_area = normalize_area(area)
    norm_summary_level = normalize_level(summary_level)
    norm_summary_status = (summary_action_status or "").strip()[:80]
    errs = list(item_errors or [])
    cap = max(0, int(max_detail_errors))
    capped_errs = errs[:cap]
    omitted = max(0, len(errs) - len(capped_errs))

    final_summary_msg = (summary_message or "").strip()
    if omitted > 0:
        final_summary_msg = f"{final_summary_msg} (và {omitted} lỗi chi tiết khác đã được gộp gọn)"
    final_summary_msg = final_summary_msg[:500]

    rows: list[ActivityEvent] = []
    for err in capped_errs:
        raw_jid = err.get("job_id")
        parsed_jid: uuid.UUID | None = None
        if isinstance(raw_jid, uuid.UUID):
            parsed_jid = raw_jid
        elif isinstance(raw_jid, str) and raw_jid.strip():
            try:
                parsed_jid = uuid.UUID(raw_jid.strip())
            except ValueError:
                parsed_jid = None
        raw_code = err.get("response_code")
        parsed_code = int(raw_code) if isinstance(raw_code, int) and not isinstance(raw_code, bool) else None
        rows.append(
            ActivityEvent(
                user_id=user_id,
                level=normalize_level(str(err.get("level") or "ERROR")),
                area=norm_area,
                action_status=str(err.get("action_status") or "FAILED").strip()[:80],
                message=str(err.get("message") or "Thao tác thất bại.").strip()[:500],
                account_name=str(err.get("account_name") or account_name).strip()[:160],
                video_id=str(err.get("video_id") or "").strip()[:120],
                job_id=parsed_jid,
                response_code=parsed_code,
            )
        )

    rows.append(
        ActivityEvent(
            user_id=user_id,
            level=norm_summary_level,
            area=norm_area,
            action_status=norm_summary_status,
            message=final_summary_msg,
            account_name=(account_name or "").strip()[:160],
            video_id=(video_id or "").strip()[:120],
            job_id=job_id,
            response_code=None,
        )
    )

    try:
        factory = session_factory or get_session_factory()
        async with factory() as iso_session:
            async with with_tenant_tx(iso_session, user_id):
                iso_session.add_all(rows)
                await iso_session.flush()
            if iso_session.in_transaction():
                await iso_session.commit()
    except Exception as exc:
        logger.warning(
            "log_activity_batch failed (user=%s area=%s status=%s count=%d): %s",
            user_id,
            norm_area,
            norm_summary_status,
            len(rows),
            exc,
        )
        return

    if emit_ws:
        await emit_event_logged(
            user_id,
            area=norm_area,
            level=norm_summary_level,
            action_status=norm_summary_status,
            realtime=realtime,
            tunnel_proxy_client=tunnel_proxy_client,
        )
