"""Desktop Companion pairing & Multi-PC device management endpoints (docs/06 Section 3.4)."""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db_session, with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import quota_guard
from app.core.redis_client import enforce_rate_limit, get_redis_queue
from app.core.security import generate_opaque_token, sha256_hex
from app.core.security_guard import resolve_client_ip
from app.models.auth import User
from app.models.desktop import DesktopDevice
from app.routers.auth import get_current_user
from app.schemas.desktop import (
    DesktopDeviceDeleteResponse,
    DesktopDeviceItem,
    DesktopDevicesListResponse,
    DesktopDownloadInfoResponse,
    PairCodeResponse,
    PairExchangeRequest,
    PairExchangeResponse,
)
from app.services.activity_log import log_activity
from app.services.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.tunnel_hub import TunnelHub, get_tunnel_hub

router = APIRouter(prefix="/api/v3/desktop", tags=["desktop"])

_PAIR_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_PAIR_CODE_LEN = 8
_PAIR_CODE_TTL_SEC = 300


def _generate_pair_code() -> str:
    return "".join(secrets.choice(_PAIR_CODE_ALPHABET) for _ in range(_PAIR_CODE_LEN))


def _resolve_tunnel_hub(request: Request) -> TunnelHub:
    hub = getattr(request.app.state, "tunnel_hub", None)
    if isinstance(hub, TunnelHub):
        return hub
    return get_tunnel_hub()


def _resolve_realtime_hub(request: Request) -> RealtimeHub:
    hub = getattr(request.app.state, "realtime_hub", None)
    if isinstance(hub, RealtimeHub):
        return hub
    return get_realtime_hub()


@router.get("/download-info", response_model=DesktopDownloadInfoResponse)
async def get_download_info() -> DesktopDownloadInfoResponse:
    settings = get_settings()
    return DesktopDownloadInfoResponse(
        version=settings.desktop_download_version,
        download_url=settings.desktop_download_url,
        platform="windows",
        arch="amd64",
        filename="ShopeeVideo.exe",
    )


@router.post("/pair-code", response_model=PairCodeResponse)
async def create_pair_code(
    current_user: User = Depends(get_current_user),
) -> PairCodeResponse:
    settings = get_settings()
    redis_q = get_redis_queue(settings)
    await enforce_rate_limit(
        key=f"desktop_pair:{current_user.id}",
        limit=15,
        window_seconds=60,
        message="Bạn tạo mã ghép nối quá nhanh, vui lòng thử lại sau 1 phút.",
        redis_client=redis_q,
        settings=settings,
    )

    code = _generate_pair_code()
    code_hash = sha256_hex(code)
    redis_key = settings.prefixed_key(f"desktop_pair:{code_hash}")
    await redis_q.set(redis_key, str(current_user.id), ex=_PAIR_CODE_TTL_SEC)

    return PairCodeResponse(
        pair_code=code,
        code=code,
        expires_in_sec=_PAIR_CODE_TTL_SEC,
        deep_link=f"shopeevideo://pair?code={code}",
    )


@router.post("/pair/exchange", response_model=PairExchangeResponse)
async def exchange_pair_code(
    payload: PairExchangeRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> PairExchangeResponse:
    settings = get_settings()
    redis_q = get_redis_queue(settings)
    ip = resolve_client_ip(request, settings)
    await enforce_rate_limit(
        key=f"desktop_pair_exchange:ip:{ip}",
        limit=30,
        window_seconds=60,
        message="Quá nhiều lần thử mã ghép nối từ địa chỉ IP này. Vui lòng thử lại sau 1 phút.",
        redis_client=redis_q,
        settings=settings,
    )

    normalized_code = payload.pair_code.strip().upper()
    code_hash = sha256_hex(normalized_code)
    redis_key = settings.prefixed_key(f"desktop_pair:{code_hash}")
    raw_user_id = await redis_q.getdel(redis_key)
    if not raw_user_id:
        raise AppError(
            status_code=400,
            code=ErrorCode.INVALID_TOKEN,
            message="Mã ghép nối không hợp lệ hoặc đã hết hạn.",
        )

    try:
        user_id = uuid.UUID(str(raw_user_id))
    except ValueError as exc:
        raise AppError(
            status_code=400,
            code=ErrorCode.INVALID_TOKEN,
            message="Mã ghép nối không hợp lệ.",
        ) from exc

    user = await session.get(User, user_id)
    if user is None or user.is_suspended:
        raise AppError(
            status_code=403,
            code=ErrorCode.ACCOUNT_SUSPENDED,
            message="Tài khoản đã bị tạm khóa hoặc không tồn tại.",
        )

    effective_plan = await quota_guard.resolve_effective_plan(session, user)

    machine_id = payload.machine_id.strip()
    hostname = payload.hostname.strip()
    os_label = payload.os_label.strip()
    app_version = payload.app_version.strip()
    preview_addr = payload.preview_addr.strip()

    device_token = generate_opaque_token(32)
    token_hash = sha256_hex(device_token)
    now = datetime.now(UTC)

    async with with_tenant_tx(session, user.id):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('plan_cap:desktop_device:' || :uid, 0))"),
            {"uid": str(user.id)},
        )
        existing = (
            await session.execute(
                select(DesktopDevice).where(
                    DesktopDevice.user_id == user.id,
                    DesktopDevice.machine_id == machine_id,
                )
            )
        ).scalar_one_or_none()

        if existing is None:
            if effective_plan.hard_expired:
                raise AppError(
                    status_code=403,
                    code=ErrorCode.PLAN_EXPIRED,
                    message="Gói dịch vụ của bạn đã hết hạn sử dụng. Vui lòng liên hệ quản trị viên để gia hạn.",
                    details={"plan_code": effective_plan.plan_code, "plan_expired": True},
                )
            current_count = int(
                (
                    await session.execute(
                        select(func.count(DesktopDevice.id)).where(DesktopDevice.user_id == user.id)
                    )
                ).scalar_one()
                or 0
            )
            if current_count >= effective_plan.max_desktop_devices:
                await log_activity(
                    user.id,
                    area="system",
                    level="WARNING",
                    action_status="WARNING",
                    message=(
                        f"Bị chặn ghép nối máy tính {hostname or machine_id}: "
                        f"đã đạt giới hạn {effective_plan.max_desktop_devices} máy tính."
                    ),
                    response_code=429,
                )
                raise AppError(
                    status_code=429,
                    code=ErrorCode.DEVICE_LIMIT_REACHED,
                    message=(
                        f"Gói {effective_plan.display_name} chỉ cho phép tối đa "
                        f"{effective_plan.max_desktop_devices} máy tính kết nối."
                    ),
                    details={
                        "used": current_count,
                        "limit": effective_plan.max_desktop_devices,
                        "plan_expired": effective_plan.plan_expired,
                    },
                )
            device = DesktopDevice(
                user_id=user.id,
                machine_id=machine_id,
                hostname=hostname or machine_id,
                os_label=os_label,
                app_version=app_version,
                token_hash=token_hash,
                preview_addr=preview_addr,
                is_online=False,
                last_seen_at=now,
            )
            session.add(device)
        else:
            existing.token_hash = token_hash
            if hostname:
                existing.hostname = hostname
            if os_label:
                existing.os_label = os_label
            if app_version:
                existing.app_version = app_version
            if preview_addr:
                existing.preview_addr = preview_addr
            existing.last_seen_at = now

    if session.in_transaction():
        await session.commit()

    await log_activity(
        user.id,
        area="system",
        level="SUCCESS",
        action_status="DEVICE_PAIRED",
        message=f"Đã ghép nối App máy tính ShopeeVideo.exe ({hostname or machine_id}).",
    )

    return PairExchangeResponse(
        device_token=device_token,
        machine_id=machine_id,
        user_id=str(user.id),
        hostname=hostname or machine_id,
    )


@router.get("/devices", response_model=DesktopDevicesListResponse)
async def list_desktop_devices(
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> DesktopDevicesListResponse:
    effective_plan = await quota_guard.resolve_effective_plan(session, current_user)
    tunnel_hub = _resolve_tunnel_hub(request)

    async with with_tenant_tx(session, current_user.id):
        rows = (
            await session.execute(
                select(DesktopDevice)
                .where(DesktopDevice.user_id == current_user.id)
                .order_by(DesktopDevice.created_at.asc())
            )
        ).scalars().all()

    items: list[DesktopDeviceItem] = []
    for dev in rows:
        is_online = tunnel_hub.is_online(current_user.id, dev.machine_id)
        live_addr, live_token = tunnel_hub.get_ephemeral_preview(current_user.id, dev.machine_id)
        live_connected_at = tunnel_hub.get_connected_at(current_user.id, dev.machine_id)
        items.append(
            DesktopDeviceItem(
                machine_id=dev.machine_id,
                hostname=dev.hostname,
                os_label=dev.os_label,
                app_version=dev.app_version,
                online=is_online,
                preview_addr=live_addr if is_online and live_addr else dev.preview_addr,
                preview_token=live_token if is_online else "",
                connected_at=live_connected_at if is_online and live_connected_at else dev.last_seen_at,
                last_seen_at=dev.last_seen_at,
                created_at=dev.created_at,
            )
        )

    return DesktopDevicesListResponse(
        items=items,
        max_desktop_devices=effective_plan.max_desktop_devices,
    )


@router.delete("/devices/{machine_id}", response_model=DesktopDeviceDeleteResponse)
async def delete_desktop_device(
    machine_id: str,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> DesktopDeviceDeleteResponse:
    tunnel_hub = _resolve_tunnel_hub(request)
    realtime_hub = _resolve_realtime_hub(request)

    # Delete and commit DB record BEFORE closing socket so auto-reconnect cannot re-authenticate a deleted row
    async with with_tenant_tx(session, current_user.id):
        res = await session.execute(
            delete(DesktopDevice)
            .where(
                DesktopDevice.user_id == current_user.id,
                DesktopDevice.machine_id == machine_id,
            )
            .returning(DesktopDevice.machine_id)
        )
        deleted_row = res.scalar_one_or_none()

    if session.in_transaction():
        await session.commit()

    if deleted_row is None:
        raise AppError(
            status_code=404,
            code=ErrorCode.NOT_FOUND,
            message="Không tìm thấy máy tính này trong tài khoản của bạn.",
        )

    await tunnel_hub.disconnect_machine(current_user.id, machine_id)

    await realtime_hub.emit(
        current_user.id,
        "desktop.status",
        {"machine_id": machine_id, "online": False, "removed": True},
    )
    await log_activity(
        current_user.id,
        area="system",
        level="INFO",
        action_status="DEVICE_REMOVED",
        message=f"Đã gỡ kết nối App máy tính ({machine_id}) khỏi tài khoản.",
        realtime=realtime_hub,
    )

    return DesktopDeviceDeleteResponse(ok=True, machine_id=machine_id)
