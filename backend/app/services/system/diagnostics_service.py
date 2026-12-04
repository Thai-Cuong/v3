"""System diagnostics, Desktop storage cleanup, and SSRF-guarded webhook test service."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import ping_postgres, with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.redis_client import ping_redis_cache, ping_redis_queue
from app.core.ssrf import SSRFBlockedError, async_validate_public_url, safe_http_request
from app.models.auth import User
from app.models.desktop import DesktopDevice
from app.models.publishing import ActivityEvent, UserSetting
from app.schemas.system import (
    CleanupStorageResponse,
    HardwareDiagnostics,
    HardwareRecommendationSchema,
    StorageDiagnostics,
    SystemDiagnosticsResponse,
    TestWebhookRequest,
    TestWebhookResponse,
)
from app.services.infra.activity_log import log_activity
from app.services.infra.task_tracker import track_task
from app.services.settings.desktop_sync import (
    dispatch_tunnel_action,
    get_online_desktop_devices_from_hub,
)
from app.services.studio.media_gc import get_protected_asset_ids, trigger_missing_asset_sync


async def _ping_signer_tcp(host: str, port: int, timeout_sec: float = 1.5) -> bool:
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout_sec)
        _ = reader
        writer.close()
        await writer.wait_closed()
        return True
    except Exception:
        return False


async def build_system_diagnostics(
    current_user: User,
    session: AsyncSession,
    *,
    refresh: bool = False,
    tunnel_hub: Any | None = None,
) -> SystemDiagnosticsResponse:
    settings = get_settings()
    pg_ok, rq_ok, rc_ok, signer_ok = await asyncio.gather(
        ping_postgres(),
        ping_redis_queue(),
        ping_redis_cache(),
        _ping_signer_tcp(settings.signer_pool_host, settings.signer_pool_port),
    )

    async with with_tenant_tx(session, current_user.id):
        events_count = int(
            (
                await session.execute(
                    select(func.count(ActivityEvent.id)).where(ActivityEvent.user_id == current_user.id)
                )
            ).scalar_one()
            or 0
        )
        db_online_count = int(
            (
                await session.execute(
                    select(func.count(DesktopDevice.id)).where(
                        DesktopDevice.user_id == current_user.id,
                        DesktopDevice.is_online.is_(True),
                    )
                )
            ).scalar_one()
            or 0
        )

    ram_devices = get_online_desktop_devices_from_hub(tunnel_hub, str(current_user.id))
    desktop_online_count = len(ram_devices) if tunnel_hub is not None else db_online_count
    desktop_online = desktop_online_count > 0

    ffmpeg_ok = False
    ffprobe_ok = False
    ffmpeg_path = ""
    media_bytes = 0
    renders_bytes = 0
    total_bytes = 0
    orphan_parts_count = 0
    data_dir = ""
    hardware_diag: HardwareDiagnostics | None = None

    if tunnel_hub is not None and desktop_online:
        gather_results: tuple[Any, Any] = await asyncio.gather(
            dispatch_tunnel_action(
                tunnel_hub,
                user_id=str(current_user.id),
                action="disk_stats",
                payload={},
                timeout_sec=5.0,
            ),
            dispatch_tunnel_action(
                tunnel_hub,
                user_id=str(current_user.id),
                action="hardware_profile",
                payload={"refresh": bool(refresh)},
                timeout_sec=8.0,
            ),
            return_exceptions=True,
        )
        disk_res, hw_res = gather_results
        if isinstance(disk_res, dict):
            data = disk_res.get("data", disk_res)
            if isinstance(data, dict) and disk_res.get("ok", True):
                ffmpeg_ok = bool(data.get("ffmpeg_ok", False))
                ffprobe_ok = bool(data.get("ffprobe_ok", False))
                ffmpeg_path = str(data.get("ffmpeg_path", "") or "")
                media_bytes = int(data.get("media_bytes", 0) or 0)
                renders_bytes = int(data.get("renders_bytes", 0) or 0)
                total_bytes = int(data.get("total_bytes", 0) or 0)
                orphan_parts_count = int(data.get("orphan_parts_count", 0) or 0)
                raw_data_dir = str(data.get("data_dir", "") or "").strip()
                if not raw_data_dir:
                    raw_bin = str(data.get("ffmpeg_bin_dir", "") or "").strip().rstrip("/\\")
                    if raw_bin:
                        sep = "\\" if "\\" in raw_bin else "/"
                        if sep in raw_bin:
                            raw_data_dir = raw_bin.rsplit(sep, 1)[0]
                data_dir = raw_data_dir
        if isinstance(hw_res, dict):
            hw_data = hw_res.get("data", hw_res)
            if isinstance(hw_data, dict) and hw_res.get("ok", True) and hw_data.get("cpu_cores"):
                rec_candidate = hw_data.get("recommended")
                rec_raw: dict[str, Any] = rec_candidate if isinstance(rec_candidate, dict) else {}
                hardware_diag = HardwareDiagnostics(
                    os=str(hw_data.get("os") or ""),
                    arch=str(hw_data.get("arch") or ""),
                    cpu_model=str(hw_data.get("cpu_model") or ""),
                    cpu_cores=int(hw_data.get("cpu_cores") or 0),
                    ram_gb=float(hw_data.get("ram_gb") or 0.0),
                    gpu_name=str(hw_data.get("gpu_name") or ""),
                    gpu_vendor=str(hw_data.get("gpu_vendor") or "unknown"),
                    gpus=[str(g) for g in (hw_data.get("gpus") or []) if str(g).strip()],
                    ffmpeg_ok=bool(hw_data.get("ffmpeg_ok", ffmpeg_ok)),
                    available_encoders=[str(e) for e in (hw_data.get("available_encoders") or []) if str(e).strip()],
                    recommended=HardwareRecommendationSchema(
                        hw_accel=str(rec_raw.get("hw_accel") or "cpu"),
                        preset=str(rec_raw.get("preset") or "veryfast"),
                        threads=int(rec_raw.get("threads") or 0),
                        mix_concurrency=int(rec_raw.get("mix_concurrency") or 2),
                        download_concurrency=int(rec_raw.get("download_concurrency") or 3),
                        reason=str(rec_raw.get("reason") or ""),
                    ),
                )

    return SystemDiagnosticsResponse(
        ok=bool(pg_ok and rq_ok and rc_ok),
        version=settings.app_version,
        postgres_ok=bool(pg_ok),
        redis_queue_ok=bool(rq_ok),
        redis_cache_ok=bool(rc_ok),
        signer_ok=bool(signer_ok),
        desktop_online=desktop_online,
        desktop_online_count=desktop_online_count,
        ffmpeg_ok=ffmpeg_ok,
        ffmpeg_path=ffmpeg_path,
        ffprobe_ok=ffprobe_ok,
        storage=StorageDiagnostics(
            data_dir=data_dir,
            media_bytes=media_bytes,
            renders_bytes=renders_bytes,
            total_bytes=total_bytes,
            orphan_parts_count=orphan_parts_count,
            events_count=events_count,
        ),
        hardware=hardware_diag,
        checked_at=datetime.now(UTC),
    )


async def run_cleanup_storage(
    current_user: User,
    session: AsyncSession,
    *,
    retention_days: int | None = None,
    target_machine_id: str | None = None,
    tunnel_hub: Any | None = None,
    realtime_hub: Any | None = None,
) -> CleanupStorageResponse:
    resolved_days = retention_days
    if resolved_days is None:
        async with with_tenant_tx(session, current_user.id):
            saved_days = (
                await session.execute(
                    select(UserSetting.value_json).where(
                        UserSetting.user_id == current_user.id,
                        UserSetting.key == "storage.retention_days",
                    )
                )
            ).scalar_one_or_none()
        if isinstance(saved_days, int) and not isinstance(saved_days, bool) and 0 <= saved_days <= 365:
            resolved_days = saved_days
        else:
            resolved_days = 14

    online_devices = get_online_desktop_devices_from_hub(tunnel_hub, str(current_user.id))
    if tunnel_hub is None or not online_devices:
        await log_activity(
            current_user.id,
            area="system",
            level="WARNING",
            action_status="CLEANUP_FAILED",
            message="Không thể dọn bộ nhớ tạm vì App máy tính ShopeeVideo.exe đang tắt.",
            realtime=realtime_hub,
        )
        return CleanupStorageResponse(
            ok=False,
            desktop_online=False,
            status="desktop_offline",
            message="App máy tính chưa kết nối. Hãy mở ShopeeVideo.exe để dọn bộ nhớ.",
            retention_days=resolved_days,
        )

    protected_ids = sorted(await get_protected_asset_ids(session, current_user.id))
    effective_machine_id = (target_machine_id or "").strip()
    if not effective_machine_id:
        ordered_devices = sorted(
            (d for d in online_devices if isinstance(d, dict) and d.get("machine_id")),
            key=lambda d: str(d.get("connected_at") or ""),
        )
        if ordered_devices:
            effective_machine_id = str(ordered_devices[0]["machine_id"]).strip()

    cleanup_task_id = f"cleanup_{effective_machine_id or 'pc'}"
    async with track_task(
        current_user.id,
        task_id=cleanup_task_id,
        kind="system",
        label="Dọn bộ nhớ trên máy tính",
        detail=f"Đang xóa file tạm và bản Mix cũ hơn {resolved_days} ngày...",
        initial_progress=35,
        timeout_sec=120,
        realtime=realtime_hub,
    ) as task_handle:
        try:
            rpc_res = await dispatch_tunnel_action(
                tunnel_hub,
                user_id=str(current_user.id),
                action="cleanup_storage",
                payload={
                    "retention_days": resolved_days,
                    "clean_parts": True,
                    "protected_asset_ids": protected_ids,
                },
                target_machine_id=effective_machine_id or target_machine_id,
                timeout_sec=20.0,
            )
        except Exception as exc:
            err_detail = f"Dọn bộ nhớ trên PC thất bại: {exc}"
            await task_handle.fail(err_detail)
            await log_activity(
                current_user.id,
                area="system",
                level="ERROR",
                action_status="CLEANUP_FAILED",
                message=err_detail,
                realtime=realtime_hub,
            )
            return CleanupStorageResponse(
                ok=False,
                desktop_online=True,
                status="cleanup_failed",
                message=f"Không thể hoàn tất lệnh dọn bộ nhớ trên PC: {exc}",
                retention_days=resolved_days,
            )

        if rpc_res.get("ok") is False:
            err_msg = str(rpc_res.get("error") or "Dọn bộ nhớ trên PC thất bại.")
            await task_handle.fail(err_msg)
            await log_activity(
                current_user.id,
                area="system",
                level="ERROR",
                action_status="CLEANUP_FAILED",
                message=err_msg,
                realtime=realtime_hub,
            )
            return CleanupStorageResponse(
                ok=False,
                desktop_online=True,
                status="cleanup_failed",
                message=err_msg,
                retention_days=resolved_days,
            )

        raw_data = rpc_res.get("data")
        data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else rpc_res
        parts_removed = int(data.get("parts_removed", 0) or 0)
        renders_removed = int(data.get("renders_removed", 0) or 0)
        freed_bytes = int(data.get("freed_bytes", 0) or 0)
        raw_removed_ids = data.get("removed_asset_ids")
        removed_asset_ids = [str(aid) for aid in raw_removed_ids] if isinstance(raw_removed_ids, list) else []
        freed_mb = freed_bytes / (1024 * 1024)

        summary_msg = (
            f"Đã dọn {parts_removed} file tạm và {renders_removed} bản Mix cũ "
            f"trên ShopeeVideo.exe (giải phóng {freed_mb:.1f} MB)."
        )
        await task_handle.complete(summary_msg)
        await log_activity(
            current_user.id,
            area="system",
            level="SUCCESS",
            action_status="CLEANED",
            message=summary_msg,
            realtime=realtime_hub,
        )

    if (renders_removed > 0 or len(removed_asset_ids) > 0) and effective_machine_id:
        await trigger_missing_asset_sync(
            tunnel_hub,
            user_id=current_user.id,
            machine_id=effective_machine_id,
            realtime_hub=realtime_hub,
        )

    return CleanupStorageResponse(
        ok=True,
        desktop_online=True,
        status="cleaned",
        message=f"Đã dọn bộ nhớ tạm thành công (giải phóng {freed_mb:.1f} MB).",
        retention_days=resolved_days,
        parts_removed=parts_removed,
        renders_removed=renders_removed,
        freed_bytes=freed_bytes,
    )


async def run_test_webhook(
    current_user: User,
    session: AsyncSession,
    *,
    payload: TestWebhookRequest | None = None,
    realtime_hub: Any | None = None,
) -> TestWebhookResponse:
    raw_url = (payload.webhook_url or "").strip() if payload is not None else ""
    if not raw_url:
        async with with_tenant_tx(session, current_user.id):
            saved = (
                await session.execute(
                    select(UserSetting.value_json).where(
                        UserSetting.user_id == current_user.id,
                        UserSetting.key == "alerts.webhook_url",
                    )
                )
            ).scalar_one_or_none()
        if isinstance(saved, str):
            raw_url = saved.strip()

    if not raw_url:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message="Bạn chưa nhập Link Webhook báo lỗi để kiểm tra.",
        )

    try:
        validated_url = await async_validate_public_url(raw_url, require_https=True)
    except SSRFBlockedError as exc:
        await log_activity(
            current_user.id,
            area="system",
            level="WARNING",
            action_status="WEBHOOK_FAILED",
            message="Kiểm tra Webhook bị chặn: chỉ chấp nhận đường dẫn HTTPS công khai.",
            response_code=422,
            realtime=realtime_hub,
        )
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message="Link Webhook báo lỗi không hợp lệ (chỉ chấp nhận đường dẫn HTTPS công khai).",
            details={"reason": exc.reason},
        ) from exc

    msg = "[Shopee Video Studio] Kiểm tra kết nối Webhook thành công!"
    body_payload: dict[str, Any] = {
        "content": msg,
        "text": msg,
        "title": "Kiểm tra Webhook",
        "message": msg,
        "level": "INFO",
        "source": "ShopeeVideoStudio",
    }

    try:
        resp = await safe_http_request(
            "POST",
            validated_url,
            require_https=True,
            max_redirects=3,
            timeout_sec=10.0,
            json_body=body_payload,
        )
    except SSRFBlockedError as exc:
        await log_activity(
            current_user.id,
            area="system",
            level="WARNING",
            action_status="WEBHOOK_FAILED",
            message="Kiểm tra Webhook bị chặn ở bước chuyển hướng không hợp lệ.",
            response_code=422,
            realtime=realtime_hub,
        )
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message="Link chuyển hướng Webhook không hợp lệ (chỉ chấp nhận đường dẫn công khai).",
            details={"reason": exc.reason},
        ) from exc
    except Exception as exc:
        await log_activity(
            current_user.id,
            area="system",
            level="ERROR",
            action_status="WEBHOOK_FAILED",
            message=f"Không thể kết nối tới Link Webhook: {exc}",
            response_code=502,
            realtime=realtime_hub,
        )
        raise AppError(
            status_code=502,
            code=ErrorCode.BAD_REQUEST,
            message=f"Không thể kết nối tới Link Webhook: {exc}",
        ) from exc

    if resp.status_code >= 300:
        await log_activity(
            current_user.id,
            area="system",
            level="ERROR",
            action_status="WEBHOOK_FAILED",
            message=f"Gửi thử Webhook thất bại (HTTP {resp.status_code}).",
            response_code=resp.status_code,
            realtime=realtime_hub,
        )
        return TestWebhookResponse(
            ok=False,
            status_code=resp.status_code,
            detail=f"Webhook phản hồi lỗi (HTTP {resp.status_code})",
            target_url=validated_url,
        )

    await log_activity(
        current_user.id,
        area="system",
        level="SUCCESS",
        action_status="WEBHOOK_OK",
        message=f"Kiểm tra kết nối Webhook thành công (HTTP {resp.status_code}).",
        response_code=resp.status_code,
        realtime=realtime_hub,
    )
    return TestWebhookResponse(
        ok=True,
        status_code=resp.status_code,
        detail=f"HTTP {resp.status_code}",
        target_url=validated_url,
    )
