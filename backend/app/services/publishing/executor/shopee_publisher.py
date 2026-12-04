"""Stage 4b of PublishExecutor: API 08 `biz/post/create` with strict `PUBLISH_SENT` & `OUTCOME_UNKNOWN` guard."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.quota import QuotaGuard
from app.models.auth import User
from app.models.publishing import PublishJob
from app.models.shopee import ShopeeAccount
from app.services.infra.activity_log import emit_event_logged
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.tunnel_proxy_client import TunnelProxyClient
from app.services.publishing.executor.media_uploader import UploadedMediaBundle
from app.services.publishing.executor.retry_policy import (
    PublishExecutionResult,
    log_publish_activity,
    record_transition,
    update_checkpoint,
)
from app.services.publishing.executor.vod_crypto import (
    POST_CREATE_URL,
    build_post_create_payload,
    parse_json_dict,
)
from app.services.shopee.gateway_timeline import ShopeeGateway
from app.services.shopee.headers import DeviceInfo, HeaderGroup
from app.services.studio.media_gc import TunnelHubProtocol, prune_superseded_renders_for_completed_job

EmitProgressFn = Callable[..., Awaitable[None]]
MarkTerminalFn = Callable[..., Awaitable[None]]


async def execute_post_create_stage(
    session: AsyncSession,
    *,
    gateway: ShopeeGateway,
    quota_service: QuotaGuard,
    gc_tunnel: TunnelHubProtocol,
    emit_progress: EmitProgressFn,
    mark_terminal: MarkTerminalFn,
    execution_mode: Literal["api", "worker"],
    realtime_hub: RealtimeHub | None,
    tunnel_proxy_client: TunnelProxyClient,
    user: User,
    account: ShopeeAccount,
    job_id: uuid.UUID,
    job_video_id: str,
    resolved_asset_id: str,
    target_machine_id: str,
    cookie_str: str,
    proxy_url: str,
    egress_mode: Literal["pc_tunnel", "proxy"],
    dev_info: DeviceInfo,
    clean_caption: str,
    wire_products: list[dict[str, Any]],
    vouchers_list: list[dict[str, Any]],
    extra_context: str,
    uploaded: UploadedMediaBundle,
    quota_day: date,
    steps_completed: list[str],
) -> PublishExecutionResult:
    """API 08 `biz/post/create` with strict `PUBLISH_SENT` commit-before-send & `OUTCOME_UNKNOWN` guard."""
    user_id = user.id
    post_payload = build_post_create_payload(
        video_url=uploaded.video_url,
        video_id=uploaded.vid,
        cover_url=uploaded.cover_url,
        caption=clean_caption,
        width=uploaded.mp4_width,
        height=uploaded.mp4_height,
        size=uploaded.mp4_size,
        duration_ms=uploaded.mp4_duration_ms,
        products=wire_products,
        vouchers=vouchers_list or None,
        extra_context=extra_context,
        user_id_spc_u=account.spc_u,
        device_model=dev_info.device_model,
        sdk=dev_info.sdk,
    )

    await update_checkpoint(
        session,
        user_id=user_id,
        job_id=job_id,
        checkpoint="PUBLISH_SENT",
        note="Committed PUBLISH_SENT immediately prior to POST /api/v2/biz/post/create",
    )

    try:
        resp_08 = await gateway.request(
            session,
            user,
            method="POST",
            url=POST_CREATE_URL,
            action="shopee.publish.post_create",
            cookie_str=cookie_str,
            egress_mode=egress_mode,
            proxy_url=proxy_url or None,
            account_id=account.id,
            device_profile_name=account.device_profile_name,
            device_info=dev_info,
            header_group=HeaderGroup.SIGNED_MOBILE,
            body_json=post_payload,
            target_machine_id=target_machine_id,
        )
    except Exception as exc:
        err_msg = f"Lỗi mạng/timeout sau PUBLISH_SENT (cần đối soát thủ công): {exc}"
        await mark_terminal(
            session,
            user_id=user_id,
            job_id=job_id,
            from_status="RUNNING",
            to_status="OUTCOME_UNKNOWN",
            checkpoint="PUBLISH_SENT",
            error_code="POST_CREATE_AMBIGUOUS",
            error_message=err_msg,
            account_name=account.name,
            video_id=job_video_id,
        )
        await emit_progress(
            user_id=user_id,
            job_id=job_id,
            stage="outcome_unknown",
            status="OUTCOME_UNKNOWN",
            progress=95,
            message=err_msg,
        )
        return PublishExecutionResult(
            ok=False,
            dry_run=False,
            job_id=job_id,
            status="OUTCOME_UNKNOWN",
            checkpoint="PUBLISH_SENT",
            error_code="POST_CREATE_AMBIGUOUS",
            error_message=err_msg,
            steps_completed=steps_completed,
        )

    if resp_08.status_code >= 500 or resp_08.status_code == 0:
        err_msg = f"Shopee trả về HTTP {resp_08.status_code} sau PUBLISH_SENT; không rõ bài đã tạo chưa."
        await mark_terminal(
            session,
            user_id=user_id,
            job_id=job_id,
            from_status="RUNNING",
            to_status="OUTCOME_UNKNOWN",
            checkpoint="PUBLISH_SENT",
            error_code="POST_CREATE_AMBIGUOUS",
            error_message=err_msg,
            response_code=resp_08.status_code,
            account_name=account.name,
            video_id=job_video_id,
        )
        await emit_progress(
            user_id=user_id,
            job_id=job_id,
            stage="outcome_unknown",
            status="OUTCOME_UNKNOWN",
            progress=95,
            message=err_msg,
        )
        return PublishExecutionResult(
            ok=False,
            dry_run=False,
            job_id=job_id,
            status="OUTCOME_UNKNOWN",
            checkpoint="PUBLISH_SENT",
            error_code="POST_CREATE_AMBIGUOUS",
            error_message=err_msg,
            steps_completed=steps_completed,
        )

    body_08 = parse_json_dict(resp_08)
    if not body_08 and resp_08.status_code == 200:
        err_msg = "Phản hồi biz/post/create không hợp lệ sau PUBLISH_SENT; cần đối soát thủ công."
        await mark_terminal(
            session,
            user_id=user_id,
            job_id=job_id,
            from_status="RUNNING",
            to_status="OUTCOME_UNKNOWN",
            checkpoint="PUBLISH_SENT",
            error_code="POST_CREATE_AMBIGUOUS",
            error_message=err_msg,
            response_code=resp_08.status_code,
            account_name=account.name,
            video_id=job_video_id,
        )
        return PublishExecutionResult(
            ok=False,
            dry_run=False,
            job_id=job_id,
            status="OUTCOME_UNKNOWN",
            checkpoint="PUBLISH_SENT",
            error_code="POST_CREATE_AMBIGUOUS",
            error_message=err_msg,
            steps_completed=steps_completed,
        )

    code_08 = int(body_08.get("code", -1)) if body_08 else -1
    if resp_08.status_code != 200 or code_08 != 0:
        err_msg = str(
            body_08.get("msg")
            or body_08.get("message")
            or f"biz/post/create bị từ chối (HTTP {resp_08.status_code}, code={code_08})"
        )
        err_code = f"SHOPEE_ERR_{code_08}" if code_08 != -1 else f"HTTP_{resp_08.status_code}"
        await mark_terminal(
            session,
            user_id=user_id,
            job_id=job_id,
            from_status="RUNNING",
            to_status="FAILED",
            checkpoint="PUBLISH_SENT",
            error_code=err_code,
            error_message=err_msg,
            response_code=code_08 if code_08 != -1 else resp_08.status_code,
            account_name=account.name,
            video_id=job_video_id,
        )
        await emit_progress(
            user_id=user_id,
            job_id=job_id,
            stage="failed",
            status="FAILED",
            progress=100,
            message=err_msg,
        )
        return PublishExecutionResult(
            ok=False,
            dry_run=False,
            job_id=job_id,
            status="FAILED",
            checkpoint="PUBLISH_SENT",
            error_code=err_code,
            error_message=err_msg,
            steps_completed=steps_completed,
        )

    raw_data_08 = body_08.get("data")
    data_08: dict[str, Any] = raw_data_08 if isinstance(raw_data_08, dict) else {}
    published_post_id = str(data_08.get("post_id") or "").strip()
    published_post_url = f"https://sv.shopee.vn/share-video/{published_post_id}" if published_post_id else ""

    now_utc = datetime.now(UTC)
    async with with_tenant_tx(session, user_id):
        job_row = await session.get(PublishJob, job_id)
        if job_row is not None:
            job_row.status = "PUBLISHED"
            job_row.checkpoint = "PUBLISH_SENT"
            job_row.executed_at = now_utc
            job_row.published_post_id = published_post_id
            job_row.published_post_url = published_post_url
            job_row.response_code = 0
            job_row.error_code = ""
            job_row.error_message = ""
            job_row.lease_token = None
            job_row.lease_expires_at = None
            job_row.updated_at = now_utc
        await record_transition(
            session,
            user_id=user_id,
            job_id=job_id,
            from_status="RUNNING",
            to_status="PUBLISHED",
            checkpoint="PUBLISH_SENT",
            note=f"Published successfully (post_id={published_post_id})",
        )
        await log_publish_activity(
            session,
            user_id=user_id,
            level="SUCCESS",
            action_status="PUBLISHED",
            message=f"Đăng video Shopee thành công (post_id={published_post_id}).",
            account_name=account.name,
            video_id=job_video_id,
            job_id=job_id,
            response_code=0,
        )

    await quota_service.record_publish_success(
        session,
        user_id,
        account.id,
        target_date=quota_day,
    )
    steps_completed.append("08_post_create")

    if job_video_id:
        await prune_superseded_renders_for_completed_job(
            session,
            user_id,
            tiktok_video_id=job_video_id,
            job_local_asset_id=resolved_asset_id,
            tunnel=gc_tunnel,
        )

    await emit_progress(
        user_id=user_id,
        job_id=job_id,
        stage="published",
        status="PUBLISHED",
        progress=100,
        message="Xuất bản video lên Shopee Video thành công!",
        extra={
            "published_post_id": published_post_id,
            "published_post_url": published_post_url,
        },
    )
    await emit_event_logged(
        user_id,
        area="publish",
        level="SUCCESS",
        action_status="PUBLISHED",
        realtime=realtime_hub if execution_mode != "worker" else None,
        tunnel_proxy_client=tunnel_proxy_client if execution_mode == "worker" else None,
    )
    return PublishExecutionResult(
        ok=True,
        dry_run=False,
        job_id=job_id,
        status="PUBLISHED",
        checkpoint="PUBLISH_SENT",
        published_post_id=published_post_id,
        published_post_url=published_post_url,
        steps_completed=steps_completed,
    )
