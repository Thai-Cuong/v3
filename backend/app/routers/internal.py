"""Internal RPC endpoints (`worker` -> `api`) guarded by `X-Internal-Secret` (docs/06 Section 3.11)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Request

from app.core.errors import AppError, ErrorCode
from app.core.security import verify_internal_secret
from app.schemas.desktop import (
    InternalRealtimeEmitRequest,
    InternalRealtimeEmitResponse,
    InternalTunnelDispatchRequest,
    InternalTunnelDispatchResponse,
)
from app.services.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.tunnel_hub import TunnelHub, get_tunnel_hub
from app.services.tunnel_proxy_client import get_action_timeouts

router = APIRouter(prefix="/internal", tags=["internal"])


def require_internal_secret(
    x_internal_secret: str | None = Header(default=None, alias="X-Internal-Secret"),
) -> None:
    if not verify_internal_secret(x_internal_secret):
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="X-Internal-Secret không hợp lệ hoặc bị thiếu.",
        )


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


@router.post("/tunnel/dispatch", response_model=InternalTunnelDispatchResponse)
async def internal_tunnel_dispatch(
    payload: InternalTunnelDispatchRequest,
    request: Request,
    _auth: None = Depends(require_internal_secret),
) -> InternalTunnelDispatchResponse:
    tunnel_hub = _resolve_tunnel_hub(request)
    default_cmd_timeout, _ = get_action_timeouts(payload.action)
    effective_timeout = payload.timeout_sec if payload.timeout_sec is not None else default_cmd_timeout

    result = await tunnel_hub.dispatch(
        user_id=payload.user_id,
        action=payload.action,
        payload=payload.payload,
        target_machine_id=payload.target_machine_id,
        timeout_sec=effective_timeout,
        message_id=payload.message_id,
    )
    return InternalTunnelDispatchResponse(ok=True, data=result)


@router.post("/realtime/emit", response_model=InternalRealtimeEmitResponse)
async def internal_realtime_emit(
    payload: InternalRealtimeEmitRequest,
    request: Request,
    _: None = Depends(require_internal_secret),
) -> InternalRealtimeEmitResponse:
    realtime_hub = _resolve_realtime_hub(request)
    delivered = await realtime_hub.emit(
        payload.user_id,
        payload.event,
        payload.data,
    )
    return InternalRealtimeEmitResponse(ok=True, delivered=delivered)
