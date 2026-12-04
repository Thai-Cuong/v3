"""Thin Desktop Companion pairing & Multi-PC device management router (`/api/v3/desktop/*`)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db_session
from app.core.deps import get_current_customer
from app.core.security_guard import resolve_client_ip
from app.models.auth import User
from app.schemas.desktop import (
    DesktopDeviceDeleteResponse,
    DesktopDevicesListResponse,
    DesktopDownloadInfoResponse,
    PairCodeResponse,
    PairExchangeRequest,
    PairExchangeResponse,
)
from app.services.infra.desktop_device_service import (
    create_desktop_pair_code,
    delete_user_desktop_device,
    exchange_desktop_pair_code,
    get_desktop_download_info,
    list_user_desktop_devices,
)
from app.services.infra.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.infra.tunnel_hub import TunnelHub, get_tunnel_hub

router = APIRouter(prefix="/api/v3/desktop", tags=["desktop"])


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
    return get_desktop_download_info()


@router.post("/pair-code", response_model=PairCodeResponse)
async def create_pair_code(
    current_user: User = Depends(get_current_customer),
) -> PairCodeResponse:
    return await create_desktop_pair_code(current_user)


@router.post("/pair/exchange", response_model=PairExchangeResponse)
async def exchange_pair_code(
    payload: PairExchangeRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> PairExchangeResponse:
    ip = resolve_client_ip(request, get_settings())
    return await exchange_desktop_pair_code(payload, client_ip=ip, session=session)


@router.get("/devices", response_model=DesktopDevicesListResponse)
async def list_desktop_devices(
    request: Request,
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> DesktopDevicesListResponse:
    return await list_user_desktop_devices(current_user, session, _resolve_tunnel_hub(request))


@router.delete("/devices/{machine_id}", response_model=DesktopDeviceDeleteResponse)
async def delete_desktop_device(
    machine_id: str,
    request: Request,
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> DesktopDeviceDeleteResponse:
    return await delete_user_desktop_device(
        machine_id,
        current_user,
        session,
        _resolve_tunnel_hub(request),
        _resolve_realtime_hub(request),
    )
