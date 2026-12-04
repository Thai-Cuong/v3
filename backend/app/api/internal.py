"""Internal RPC endpoints (`worker` -> `api`) guarded by `X-Internal-Secret` with correlation propagation."""

from __future__ import annotations

import inspect
from typing import Any

from fastapi import APIRouter, Depends, Header, Request

from app.core.errors import AppError, ErrorCode
from app.core.logging import bind_log_context, get_correlation_id
from app.core.security import verify_internal_secret
from app.schemas.desktop import (
    InternalRealtimeEmitRequest,
    InternalRealtimeEmitResponse,
    InternalTunnelDispatchRequest,
    InternalTunnelDispatchResponse,
)
from app.services.infra.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.infra.tunnel_hub import TunnelHub, get_tunnel_hub
from app.services.infra.tunnel_proxy_client import get_action_timeouts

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

    header_req_id = (request.headers.get("X-Request-Id") or "").strip()
    eff_cid = (payload.correlation_id or header_req_id or get_correlation_id() or "").strip()
    eff_jid = (payload.job_id or "").strip()

    with bind_log_context(
        correlation_id=eff_cid or None,
        job_id=eff_jid or None,
        user_id=payload.user_id,
        machine_id=payload.target_machine_id or None,
    ):
        dispatch_fn: Any = tunnel_hub.dispatch
        dispatch_kwargs: dict[str, Any] = {
            "user_id": payload.user_id,
            "action": payload.action,
            "payload": payload.payload,
            "target_machine_id": payload.target_machine_id,
            "timeout_sec": effective_timeout,
            "message_id": payload.message_id,
        }
        try:
            params = inspect.signature(dispatch_fn).parameters
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            if has_varkw or "correlation_id" in params:
                dispatch_kwargs["correlation_id"] = eff_cid or None
            if has_varkw or "job_id" in params:
                dispatch_kwargs["job_id"] = eff_jid or None
        except (TypeError, ValueError):
            pass
        result = await dispatch_fn(**dispatch_kwargs)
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
