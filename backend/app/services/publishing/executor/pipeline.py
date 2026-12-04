"""5-Stage PublishExecutor Pipeline orchestrating AssetResolver -> DesktopRouter -> MediaUploader -> ShopeePublisher -> RetryPolicy."""

from __future__ import annotations

import asyncio
import uuid
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import get_session_factory, with_tenant_tx
from app.core.errors import AppError
from app.core.logging import bind_log_context
from app.core.quota import QuotaGuard, quota_guard
from app.models.publishing import PublishJob
from app.services.infra.egress_client import EgressClient
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.tunnel_hub import TunnelHub, TunnelOfflineError, TunnelRpcError, get_tunnel_hub
from app.services.infra.tunnel_proxy_client import TunnelProxyClient
from app.services.publishing.executor.asset_resolver import (
    load_publish_job_context,
    validate_publish_preconditions,
)
from app.services.publishing.executor.desktop_router import (
    WorkerTunnelAdapter,
    dispatch_desktop_rpc,
    resolve_desktop_route,
)
from app.services.publishing.executor.media_uploader import execute_media_upload_stage
from app.services.publishing.executor.retry_policy import (
    CLAIMABLE_PUBLISH_STATUSES,
    DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
    DEFAULT_VOD_SETTLE_DELAY_SECONDS,
    LEASE_DURATION_SECONDS,
    PublishExecutionResult,
    classify_rpc_or_app_exception,
    emit_publish_progress,
    lease_heartbeat_loop,
    mark_terminal,
    record_transition,
)
from app.services.publishing.executor.shopee_precheck import run_shopee_prechecks_stage
from app.services.publishing.executor.shopee_publisher import execute_post_create_stage
from app.services.shopee.gateway_timeline import ShopeeGateway
from app.services.studio.media_gc import TunnelHubProtocol


class PublishExecutor:
    """Orchestrates the 8-API Shopee Video publishing flow across 5 clean stages."""

    def __init__(
        self,
        *,
        gateway: ShopeeGateway | None = None,
        quota_service: QuotaGuard | None = None,
        tunnel_hub: TunnelHub | None = None,
        realtime_hub: RealtimeHub | None = None,
        tunnel_proxy_client: TunnelProxyClient | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        execution_mode: Literal["api", "worker"] = "api",
        vod_settle_delay_sec: float = DEFAULT_VOD_SETTLE_DELAY_SECONDS,
        heartbeat_interval_sec: float = DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
        enable_shop_vouchers: bool = False,
    ) -> None:
        self._execution_mode: Literal["api", "worker"] = execution_mode
        self._tunnel_hub = tunnel_hub
        self._realtime_hub = realtime_hub
        self._tunnel_proxy_client = tunnel_proxy_client or TunnelProxyClient()
        egress_tunnel: TunnelHubProtocol | None = (
            WorkerTunnelAdapter(self._tunnel_proxy_client)
            if execution_mode == "worker"
            else tunnel_hub
        )
        self._gateway = gateway or ShopeeGateway(
            egress_client=EgressClient(tunnel_hub=egress_tunnel),
            quota_service=quota_service or quota_guard,
        )
        self._quota = quota_service or quota_guard
        self._session_factory = session_factory
        self._vod_settle_delay_sec = max(0.0, float(vod_settle_delay_sec))
        self._heartbeat_interval_sec = max(0.05, float(heartbeat_interval_sec))
        self._enable_shop_vouchers = bool(enable_shop_vouchers)

    def _get_session_factory(self) -> async_sessionmaker[AsyncSession]:
        return self._session_factory or get_session_factory()

    def _get_gc_tunnel(self) -> TunnelHubProtocol:
        if self._execution_mode == "worker":
            return WorkerTunnelAdapter(self._tunnel_proxy_client)
        return self._tunnel_hub or get_tunnel_hub()

    async def _dispatch_desktop(
        self,
        *,
        user_id: uuid.UUID,
        action: str,
        payload: dict[str, Any],
        target_machine_id: str | None = None,
        timeout_sec: float | None = None,
        message_id: str | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        return await dispatch_desktop_rpc(
            execution_mode=self._execution_mode,
            tunnel_proxy_client=self._tunnel_proxy_client,
            tunnel_hub=self._tunnel_hub,
            user_id=user_id,
            action=action,
            payload=payload,
            target_machine_id=target_machine_id,
            timeout_sec=timeout_sec,
            message_id=message_id,
            job_id=job_id,
        )

    async def _emit_progress(
        self,
        *,
        user_id: uuid.UUID,
        job_id: uuid.UUID,
        stage: str,
        status: str,
        progress: int,
        message: str = "",
        extra: dict[str, Any] | None = None,
    ) -> None:
        await emit_publish_progress(
            execution_mode=self._execution_mode,
            realtime_hub=self._realtime_hub,
            tunnel_proxy_client=self._tunnel_proxy_client,
            user_id=user_id,
            job_id=job_id,
            stage=stage,
            status=status,
            progress=progress,
            message=message,
            extra=extra,
        )

    async def _mark_terminal(
        self,
        session: AsyncSession,
        *,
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
        await mark_terminal(
            session,
            execution_mode=self._execution_mode,
            realtime_hub=self._realtime_hub,
            tunnel_proxy_client=self._tunnel_proxy_client,
            session_factory=self._get_session_factory(),
            user_id=user_id,
            job_id=job_id,
            from_status=from_status,
            to_status=to_status,
            checkpoint=checkpoint,
            error_code=error_code,
            error_message=error_message,
            response_code=response_code,
            next_retry_at=next_retry_at,
            note=note,
            account_name=account_name,
            video_id=video_id,
            increment_attempt=increment_attempt,
        )

    async def execute_job(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        job_id: uuid.UUID,
        dry_run: bool = False,
        require_cart: bool = False,
    ) -> PublishExecutionResult:
        """Execute a single publish job through Stages 1-5 with end-to-end `job_id` log context."""
        with bind_log_context(job_id=str(job_id)):
            return await self._execute_job_inner(
                session,
                user_id=user_id,
                job_id=job_id,
                dry_run=dry_run,
                require_cart=require_cart,
            )

    async def _execute_job_inner(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        job_id: uuid.UUID,
        dry_run: bool,
        require_cart: bool,
    ) -> PublishExecutionResult:
        steps_completed: list[str] = []

        # Stage 1: Load job context & validate preconditions
        ctx = await load_publish_job_context(session, user_id=user_id, job_id=job_id, dry_run=dry_run)
        precheck = await validate_publish_preconditions(
            session,
            ctx,
            quota_service=self._quota,
            dry_run=dry_run,
            require_cart=require_cart,
            steps_completed=steps_completed,
        )
        if not precheck.ok:
            await self._mark_terminal(
                session,
                user_id=user_id,
                job_id=job_id,
                from_status=ctx.prev_status,
                to_status="FAILED",
                checkpoint="CLAIMED",
                error_code=precheck.error_code,
                error_message=precheck.error_message,
                account_name=ctx.account.name,
                video_id=ctx.job_video_id,
            )
            return PublishExecutionResult(
                ok=False,
                dry_run=dry_run,
                job_id=job_id,
                status="FAILED",
                checkpoint="CLAIMED",
                error_code=precheck.error_code,
                error_message=precheck.error_message,
                steps_completed=steps_completed,
            )

        # Stage 2: Resolve Multi-PC Desktop Route (`target_machine_id` + Redis presence in worker mode)
        route = await resolve_desktop_route(
            user_id=user_id,
            resolved_asset_id=ctx.resolved_asset_id,
            media_assets=ctx.media_assets,
            preferred_machine_id=ctx.job_target_machine_id,
            has_tiktok_video=bool(ctx.job_video_id),
            dry_run=dry_run,
            execution_mode=self._execution_mode,
            tunnel_hub=self._tunnel_hub,
        )
        if not route.ok or route.media_asset is None:
            can_retry_offline = (
                route.retryable_offline
                and not dry_run
                and (ctx.job_attempt_count + 1) < 3
            )
            target_status = "RETRY_WAIT" if can_retry_offline else "FAILED"
            retry_at = datetime.now(UTC) + timedelta(minutes=2) if can_retry_offline else None
            await self._mark_terminal(
                session,
                user_id=user_id,
                job_id=job_id,
                from_status=ctx.prev_status,
                to_status=target_status,
                checkpoint="CLAIMED",
                error_code=route.error_code,
                error_message=route.error_message,
                next_retry_at=retry_at,
                account_name=ctx.account.name,
                video_id=ctx.job_video_id,
                increment_attempt=can_retry_offline,
            )
            return PublishExecutionResult(
                ok=False,
                dry_run=dry_run,
                job_id=job_id,
                status=target_status,
                checkpoint="CLAIMED",
                error_code=route.error_code,
                error_message=route.error_message,
                steps_completed=steps_completed,
            )

        media_asset = route.media_asset
        target_machine_id = route.target_machine_id
        steps_completed.append("local_asset_check")

        assert precheck.dev_info is not None
        dev_info = precheck.dev_info
        wire_products = precheck.wire_products or []
        clean_caption = precheck.clean_caption
        cookie_str = precheck.cookie_str
        proxy_url = precheck.proxy_url
        egress_mode = precheck.egress_mode

        # Claim Lease (`CLAIMED`) & Start 60s Lease Heartbeat
        lease_token = uuid.uuid4()
        heartbeat_task: asyncio.Task[None] | None = None
        current_checkpoint = "CLAIMED"

        if not dry_run:
            async with with_tenant_tx(session, user_id):
                claim_now = datetime.now(UTC)
                claim_stmt = (
                    update(PublishJob)
                    .where(
                        PublishJob.id == job_id,
                        PublishJob.user_id == user_id,
                        PublishJob.status.in_(CLAIMABLE_PUBLISH_STATUSES),
                    )
                    .values(
                        status="RUNNING",
                        checkpoint="CLAIMED",
                        attempt_count=PublishJob.attempt_count + 1,
                        lease_token=lease_token,
                        lease_expires_at=claim_now + timedelta(seconds=LEASE_DURATION_SECONDS),
                        local_asset_id=ctx.resolved_asset_id,
                        caption=clean_caption,
                        target_date=ctx.today_vn,
                        error_code="",
                        error_message="",
                        updated_at=claim_now,
                    )
                    .returning(PublishJob.id)
                )
                claimed_id = (await session.execute(claim_stmt)).scalar_one_or_none()
                if claimed_id is None:
                    return PublishExecutionResult(
                        ok=False,
                        dry_run=False,
                        job_id=job_id,
                        status="RUNNING",
                        checkpoint="CLAIMED",
                        error_code="ALREADY_CLAIMED",
                        error_message="Bài đăng đã được worker khác nhận thực thi (CAS skip).",
                        steps_completed=steps_completed,
                    )
                claim_note = f"Claimed lease {lease_token} on machine {target_machine_id}"
                if route.fallback_note:
                    claim_note = f"{claim_note} | {route.fallback_note}"
                await record_transition(
                    session,
                    user_id=user_id,
                    job_id=job_id,
                    from_status=ctx.prev_status,
                    to_status="RUNNING",
                    checkpoint="CLAIMED",
                    note=claim_note,
                )
            steps_completed.append("claimed")
            await self._emit_progress(
                user_id=user_id,
                job_id=job_id,
                stage="claimed",
                status="RUNNING",
                progress=5,
                message="Đã nhận phiên thực thi và cấp lease.",
            )
            heartbeat_task = asyncio.create_task(
                lease_heartbeat_loop(
                    session_factory=self._get_session_factory(),
                    heartbeat_interval_sec=self._heartbeat_interval_sec,
                    user_id=user_id,
                    job_id=job_id,
                    lease_token=lease_token,
                )
            )

        try:
            # Stage 4a: APIs 01-03 prechecks + optional vouchers + dry-run stop point
            precheck_stage = await run_shopee_prechecks_stage(
                session,
                gateway=self._gateway,
                emit_progress=self._emit_progress,
                mark_terminal=self._mark_terminal,
                execution_mode=self._execution_mode,
                realtime_hub=self._realtime_hub,
                tunnel_proxy_client=self._tunnel_proxy_client,
                enable_shop_vouchers=self._enable_shop_vouchers,
                user=ctx.user,
                account=ctx.account,
                job_id=job_id,
                prev_status=ctx.prev_status,
                job_video_id=ctx.job_video_id,
                resolved_asset_id=ctx.resolved_asset_id,
                media_asset=media_asset,
                target_machine_id=target_machine_id,
                cookie_str=cookie_str,
                proxy_url=proxy_url,
                egress_mode=egress_mode,
                dev_info=dev_info,
                clean_caption=clean_caption,
                wire_products=wire_products,
                dry_run=dry_run,
                fallback_note=route.fallback_note,
                steps_completed=steps_completed,
            )
            if precheck_stage.early_result is not None:
                return precheck_stage.early_result
            current_checkpoint = "PRECHECKED"

            # Stage 3: APIs 04-07 VOD preupload, CDN upload_cdn RPC, reportupload, cover + settle
            uploaded = await execute_media_upload_stage(
                session,
                gateway=self._gateway,
                dispatch_desktop=self._dispatch_desktop,
                emit_progress=self._emit_progress,
                user=ctx.user,
                account=ctx.account,
                job_id=job_id,
                job_attempt_count=ctx.job_attempt_count,
                resolved_asset_id=ctx.resolved_asset_id,
                media_asset=media_asset,
                target_machine_id=target_machine_id,
                cookie_str=cookie_str,
                proxy_url=proxy_url,
                egress_mode=egress_mode,
                dev_info=dev_info,
                vod_settle_delay_sec=self._vod_settle_delay_sec,
                steps_completed=steps_completed,
            )
            current_checkpoint = uploaded.checkpoint
            if not uploaded.ok:
                await self._mark_terminal(
                    session,
                    user_id=user_id,
                    job_id=job_id,
                    from_status="RUNNING",
                    to_status="FAILED",
                    checkpoint=current_checkpoint,
                    error_code=uploaded.error_code,
                    error_message=uploaded.error_message,
                    response_code=uploaded.response_code,
                    account_name=ctx.account.name,
                    video_id=ctx.job_video_id,
                )
                return PublishExecutionResult(
                    ok=False,
                    dry_run=False,
                    job_id=job_id,
                    status="FAILED",
                    checkpoint=current_checkpoint,
                    error_code=uploaded.error_code,
                    error_message=uploaded.error_message,
                    steps_completed=steps_completed,
                )

            # Stage 4b: API 08 biz/post/create with PUBLISH_SENT commit-before-send
            current_checkpoint = "PUBLISH_SENT"
            return await execute_post_create_stage(
                session,
                gateway=self._gateway,
                quota_service=self._quota,
                gc_tunnel=self._get_gc_tunnel(),
                emit_progress=self._emit_progress,
                mark_terminal=self._mark_terminal,
                execution_mode=self._execution_mode,
                realtime_hub=self._realtime_hub,
                tunnel_proxy_client=self._tunnel_proxy_client,
                user=ctx.user,
                account=ctx.account,
                job_id=job_id,
                job_video_id=ctx.job_video_id,
                resolved_asset_id=ctx.resolved_asset_id,
                target_machine_id=target_machine_id,
                cookie_str=cookie_str,
                proxy_url=proxy_url,
                egress_mode=egress_mode,
                dev_info=dev_info,
                clean_caption=clean_caption,
                wire_products=wire_products,
                vouchers_list=precheck_stage.vouchers_list,
                extra_context=precheck_stage.extra_context,
                uploaded=uploaded,
                quota_day=ctx.quota_day,
                steps_completed=steps_completed,
            )

        except (TunnelOfflineError, TunnelRpcError, AppError) as exc:
            target_status, err_code, err_msg, retry_at = await classify_rpc_or_app_exception(
                exc,
                execution_mode=self._execution_mode,
                tunnel_hub=self._tunnel_hub,
                realtime_hub=self._realtime_hub,
                session_factory=self._get_session_factory(),
                user_id=user_id,
                target_machine_id=target_machine_id,
                current_checkpoint=current_checkpoint,
                dry_run=dry_run,
                job_attempt_count=ctx.job_attempt_count,
            )
            await self._mark_terminal(
                session,
                user_id=user_id,
                job_id=job_id,
                from_status=ctx.prev_status if dry_run else "RUNNING",
                to_status=target_status,
                checkpoint=current_checkpoint,
                error_code=err_code,
                error_message=err_msg,
                next_retry_at=retry_at,
                account_name=ctx.account.name,
                video_id=ctx.job_video_id,
            )
            await self._emit_progress(
                user_id=user_id,
                job_id=job_id,
                stage=target_status.lower(),
                status=target_status,
                progress=100,
                message=err_msg,
            )
            return PublishExecutionResult(
                ok=False,
                dry_run=dry_run,
                job_id=job_id,
                status=target_status,
                checkpoint=current_checkpoint,
                error_code=err_code,
                error_message=err_msg,
                steps_completed=steps_completed,
            )
        except Exception as exc:
            target_status = "OUTCOME_UNKNOWN" if current_checkpoint == "PUBLISH_SENT" else "FAILED"
            err_msg = f"Lỗi thực thi xuất bản video: {exc}"
            await self._mark_terminal(
                session,
                user_id=user_id,
                job_id=job_id,
                from_status=ctx.prev_status if dry_run else "RUNNING",
                to_status=target_status,
                checkpoint=current_checkpoint,
                error_code="EXECUTOR_EXCEPTION",
                error_message=err_msg,
                account_name=ctx.account.name,
                video_id=ctx.job_video_id,
            )
            await self._emit_progress(
                user_id=user_id,
                job_id=job_id,
                stage=target_status.lower(),
                status=target_status,
                progress=100,
                message=err_msg,
            )
            return PublishExecutionResult(
                ok=False,
                dry_run=dry_run,
                job_id=job_id,
                status=target_status,
                checkpoint=current_checkpoint,
                error_code="EXECUTOR_EXCEPTION",
                error_message=err_msg,
                steps_completed=steps_completed,
            )
        finally:
            if heartbeat_task is not None:
                heartbeat_task.cancel()
                with suppress(asyncio.CancelledError):
                    await heartbeat_task
