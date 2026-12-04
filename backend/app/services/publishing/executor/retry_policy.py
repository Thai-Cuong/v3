"""Stage 5 of PublishExecutor: State transitions, checkpoints, progress/webhook emission, heartbeat, and retry classification."""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import with_tenant_tx
from app.core.errors import AppError
from app.models.publishing import ActivityEvent, PublishJob, PublishJobTransition
from app.services.infra.activity_log import emit_event_logged
from app.services.infra.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.infra.task_tracker import upsert_task
from app.services.infra.tunnel_hub import TunnelHub, TunnelOfflineError, TunnelRpcError, get_tunnel_hub
from app.services.infra.tunnel_proxy_client import TunnelProxyClient
from app.services.infra.webhook_notifier import send_alert_webhook
from app.services.studio.media_gc import is_missing_local_asset_error, trigger_missing_asset_sync

logger = logging.getLogger(__name__)

LEASE_DURATION_SECONDS = 300
DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 60.0
DEFAULT_VOD_SETTLE_DELAY_SECONDS = 5.5
CLAIMABLE_PUBLISH_STATUSES: tuple[str, ...] = (
    "SCHEDULED",
    "READY",
    "RETRY_WAIT",
    "QUEUED",
    "PREPARING_MIX",
    "FAILED",
)


@dataclass
class PublishExecutionResult:
    ok: bool
    dry_run: bool
    job_id: uuid.UUID
    status: str
    checkpoint: str
    published_post_id: str = ""
    published_post_url: str = ""
    error_code: str = ""
    error_message: str = ""
    dry_run_payload: dict[str, Any] | None = None
    steps_completed: list[str] = field(default_factory=list)


async def record_transition(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    job_id: uuid.UUID,
    from_status: str,
    to_status: str,
    checkpoint: str,
    note: str = "",
) -> None:
    session.add(
        PublishJobTransition(
            user_id=user_id,
            job_id=job_id,
            from_status=from_status,
            to_status=to_status,
            checkpoint=checkpoint,
            note=note[:500],
        )
    )


async def log_publish_activity(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    level: str,
    action_status: str,
    message: str,
    account_name: str,
    video_id: str,
    job_id: uuid.UUID,
    response_code: int | None = None,
) -> None:
    session.add(
        ActivityEvent(
            user_id=user_id,
            level=level,
            area="publish",
            action_status=action_status,
            message=message[:500],
            account_name=account_name,
            video_id=video_id,
            job_id=job_id,
            response_code=response_code,
        )
    )


async def emit_publish_progress(
    *,
    execution_mode: Literal["api", "worker"],
    realtime_hub: RealtimeHub | None,
    tunnel_proxy_client: TunnelProxyClient,
    user_id: uuid.UUID,
    job_id: uuid.UUID,
    stage: str,
    status: str,
    progress: int,
    message: str = "",
    extra: dict[str, Any] | None = None,
) -> None:
    event_data: dict[str, Any] = {
        "job_id": str(job_id),
        "stage": stage,
        "status": status,
        "progress": progress,
        "message": message,
    }
    if extra:
        event_data.update(extra)
    detail_msg = message
    if not detail_msg:
        st_up = status.upper()
        if st_up == "RETRY_WAIT":
            detail_msg = "Tạm lỗi — đang chờ thử lại tự động"
        elif st_up == "OUTCOME_UNKNOWN":
            detail_msg = "Chưa xác nhận được kết quả đăng — vui lòng kiểm tra"
        elif st_up == "CANCELLED":
            detail_msg = "Bài đăng đã hủy"
        elif st_up in ("PUBLISHED", "DRYRUN_OK", "DONE"):
            detail_msg = "Đăng video hoàn tất"
        elif st_up in ("FAILED", "ERROR"):
            detail_msg = "Đăng bài gặp lỗi"
        else:
            detail_msg = f"Đang tải lên & đăng Shopee Video ({stage or status})..."
    await upsert_task(
        user_id,
        task_id=f"publish_{job_id}",
        kind="publish",
        label=f"Đăng bài #{str(job_id)[:8]}",
        status=status,
        detail=detail_msg,
        progress=progress,
        realtime=realtime_hub if execution_mode != "worker" else None,
        tunnel_proxy_client=tunnel_proxy_client if execution_mode == "worker" else None,
    )
    try:
        if execution_mode == "worker":
            await tunnel_proxy_client.emit_realtime_event(
                user_id=user_id,
                event="publish.progress",
                data=event_data,
            )
        else:
            hub = realtime_hub or get_realtime_hub()
            await hub.emit(user_id, "publish.progress", event_data)
    except Exception as exc:
        logger.debug("publish.progress emit ignored: %s", exc)


async def lease_heartbeat_loop(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    heartbeat_interval_sec: float,
    user_id: uuid.UUID,
    job_id: uuid.UUID,
    lease_token: uuid.UUID,
) -> None:
    """Background heartbeat renewing `lease_expires_at` every 60s while upload/publish is running."""
    while True:
        await asyncio.sleep(heartbeat_interval_sec)
        try:
            async with session_factory() as hb_session, with_tenant_tx(hb_session, user_id):
                await hb_session.execute(
                    text(
                        """
                        UPDATE publish_jobs
                        SET lease_expires_at = NOW() + make_interval(secs => :secs),
                            updated_at = NOW()
                        WHERE id = :job_id
                          AND user_id = :user_id
                          AND lease_token = :lease_token
                          AND status = 'RUNNING'
                        """
                    ),
                    {
                        "secs": LEASE_DURATION_SECONDS,
                        "job_id": job_id,
                        "user_id": user_id,
                        "lease_token": lease_token,
                    },
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Lease heartbeat error for job %s: %s", job_id, exc)


async def update_checkpoint(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    job_id: uuid.UUID,
    checkpoint: str,
    note: str = "",
) -> None:
    async with with_tenant_tx(session, user_id):
        job_row = await session.get(PublishJob, job_id)
        if job_row is not None:
            job_row.checkpoint = checkpoint
            job_row.updated_at = datetime.now(UTC)
        await record_transition(
            session,
            user_id=user_id,
            job_id=job_id,
            from_status="RUNNING",
            to_status="RUNNING",
            checkpoint=checkpoint,
            note=note,
        )


async def mark_terminal(
    session: AsyncSession,
    *,
    execution_mode: Literal["api", "worker"],
    realtime_hub: RealtimeHub | None,
    tunnel_proxy_client: TunnelProxyClient,
    session_factory: async_sessionmaker[AsyncSession],
    user_id: uuid.UUID,
    job_id: uuid.UUID,
    from_status: str,
    to_status: str,
    checkpoint: str,
    error_code: str = "",
    error_message: str = "",
    response_code: int | None = None,
    next_retry_at: datetime | None = None,
    note: str = "",
    account_name: str = "",
    video_id: str = "",
    increment_attempt: bool = False,
) -> None:
    """Commit terminal/retry state in DB first, then emit realtime progress, event_logged, and alert webhook."""
    level = "WARNING" if to_status in ("RETRY_WAIT", "OUTCOME_UNKNOWN") else "ERROR"
    terminal_msg = error_message or error_code or f"Publish transitioned to {to_status}"

    async with with_tenant_tx(session, user_id):
        job_row = await session.get(PublishJob, job_id)
        if job_row is not None:
            job_row.status = to_status
            job_row.checkpoint = checkpoint
            job_row.error_code = error_code
            job_row.error_message = error_message[:1000]
            if response_code is not None:
                job_row.response_code = response_code
            if increment_attempt:
                job_row.attempt_count = int(job_row.attempt_count or 0) + 1
            job_row.lease_token = None
            job_row.lease_expires_at = None
            job_row.next_retry_at = next_retry_at
            job_row.updated_at = datetime.now(UTC)
        await record_transition(
            session,
            user_id=user_id,
            job_id=job_id,
            from_status=from_status,
            to_status=to_status,
            checkpoint=checkpoint,
            note=note or error_message or error_code,
        )
        await log_publish_activity(
            session,
            user_id=user_id,
            level=level,
            action_status=to_status,
            message=terminal_msg,
            account_name=account_name,
            video_id=video_id,
            job_id=job_id,
            response_code=response_code,
        )

    await emit_publish_progress(
        execution_mode=execution_mode,
        realtime_hub=realtime_hub,
        tunnel_proxy_client=tunnel_proxy_client,
        user_id=user_id,
        job_id=job_id,
        stage=(checkpoint or to_status).lower(),
        status=to_status,
        progress=0 if to_status == "RETRY_WAIT" else 100,
        message=terminal_msg,
    )
    await emit_event_logged(
        user_id,
        area="publish",
        level=level,
        action_status=to_status,
        realtime=realtime_hub if execution_mode != "worker" else None,
        tunnel_proxy_client=tunnel_proxy_client if execution_mode == "worker" else None,
    )

    if to_status in ("FAILED", "OUTCOME_UNKNOWN"):
        await send_alert_webhook(
            user_id,
            event=f"publish.{to_status.lower()}",
            title=f"Xuất bản video {to_status} ({account_name or 'Shopee'})",
            message=error_message or error_code or f"Publish job transitioned to {to_status}",
            level="WARNING" if to_status == "OUTCOME_UNKNOWN" else "ERROR",
            details={
                "job_id": str(job_id),
                "status": to_status,
                "checkpoint": checkpoint,
                "error_code": error_code,
                "account_name": account_name,
                "video_id": video_id,
            },
            session_factory=session_factory,
        )


async def classify_rpc_or_app_exception(
    exc: TunnelOfflineError | TunnelRpcError | AppError,
    *,
    execution_mode: Literal["api", "worker"],
    tunnel_hub: TunnelHub | None,
    realtime_hub: RealtimeHub | None,
    session_factory: async_sessionmaker[AsyncSession],
    user_id: uuid.UUID,
    target_machine_id: str,
    current_checkpoint: str,
    dry_run: bool,
    job_attempt_count: int,
) -> tuple[str, str, str, datetime | None]:
    """Return `(target_status, err_code, err_msg, next_retry_at)` for Tunnel/App errors."""
    err_code = exc.code if isinstance(exc, AppError) else "DESKTOP_ERROR"
    err_msg = exc.message if isinstance(exc, AppError) else str(exc)
    missing_asset = is_missing_local_asset_error(err_msg)
    if missing_asset and current_checkpoint != "PUBLISH_SENT":
        err_code = "LOCAL_ASSET_MISSING"
        err_msg = (
            f"Tệp video cục bộ không còn tồn tại trên máy tính ({err_msg}). "
            "Hệ thống đã tự động đồng bộ lại trạng thái thư viện."
        )
        if execution_mode != "worker":
            await trigger_missing_asset_sync(
                tunnel_hub or get_tunnel_hub(),
                user_id=user_id,
                machine_id=target_machine_id,
                realtime_hub=realtime_hub,
                session_factory=session_factory,
            )
    if current_checkpoint == "PUBLISH_SENT":
        return "OUTCOME_UNKNOWN", err_code, err_msg, None
    if (
        not dry_run
        and not missing_asset
        and current_checkpoint == "CLAIMED"
        and (job_attempt_count + 1) < 3
        and err_code in ("DESKTOP_OFFLINE", "DESKTOP_RPC_TIMEOUT")
    ):
        return "RETRY_WAIT", err_code, err_msg, datetime.now(UTC) + timedelta(minutes=2)
    return "FAILED", err_code, err_msg, None
