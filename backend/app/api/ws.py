"""WebSocket endpoints for Browser Realtime (`/ws/web`) and Desktop Companion Tunnel (`/ws/desktop`)."""

from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import suppress
from datetime import UTC, datetime

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from sqlalchemy import update

from app.core.config import get_settings
from app.core.database import (
    call_authenticate_desktop_device,
    get_session_factory,
    with_tenant_tx,
)
from app.core.redis_client import clear_desktop_online, get_redis_queue
from app.core.security import sha256_hex
from app.models.auth import User
from app.models.desktop import DesktopDevice
from app.schemas.desktop import sanitize_loopback_preview_addr
from app.services.infra.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.infra.tunnel_hub import TunnelHub, get_tunnel_hub
from app.services.settings.desktop_sync import (
    push_concurrency_to_desktops,
    push_gc_policy_to_desktops,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ws"])


def _resolve_tunnel_hub(websocket: WebSocket) -> TunnelHub:
    hub = getattr(websocket.app.state, "tunnel_hub", None)
    if isinstance(hub, TunnelHub):
        return hub
    return get_tunnel_hub()


def _resolve_realtime_hub(websocket: WebSocket) -> RealtimeHub:
    hub = getattr(websocket.app.state, "realtime_hub", None)
    if isinstance(hub, RealtimeHub):
        return hub
    return get_realtime_hub()


def _extract_bearer_token(header_val: str | None) -> str:
    if not header_val:
        return ""
    parts = header_val.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return ""
    return parts[1].strip()


async def _deny_ws_handshake(
    websocket: WebSocket,
    *,
    status_code: int,
    code: str,
    message: str,
    close_code: int,
) -> None:
    extensions = websocket.scope.get("extensions") or {}
    if isinstance(extensions, dict) and "websocket.http.response" in extensions:
        await websocket.send_denial_response(
            JSONResponse(
                status_code=status_code,
                content={"error": {"code": code, "message": message}},
            )
        )
        return
    await websocket.close(code=close_code, reason=message)


@router.websocket("/ws/web")
async def ws_web_endpoint(websocket: WebSocket) -> None:
    ticket = (websocket.query_params.get("ticket") or "").strip()
    if not ticket:
        await websocket.close(code=4001, reason="Missing ticket")
        return

    settings = get_settings()
    redis_q = get_redis_queue(settings)
    key = settings.prefixed_key(f"ws_ticket:{ticket}")
    raw_uid = await redis_q.getdel(key)
    if not raw_uid:
        await websocket.close(code=4001, reason="Invalid or expired ticket")
        return

    try:
        user_id = uuid.UUID(str(raw_uid))
    except ValueError:
        await websocket.close(code=4001, reason="Invalid ticket payload")
        return

    factory = get_session_factory(settings)
    async with factory() as session:
        user = await session.get(User, user_id)
    if user is None or user.is_suspended:
        await websocket.close(code=4003, reason="Account suspended")
        return

    realtime_hub = _resolve_realtime_hub(websocket)
    await websocket.accept()
    realtime_hub.connect(user_id, websocket)

    try:
        while True:
            text_data = await websocket.receive_text()
            if text_data.strip().lower() == "ping":
                await websocket.send_json({"type": "pong", "event": "pong"})
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.debug("WebSocket /ws/web closed with exception for user=%s", user_id)
    finally:
        realtime_hub.disconnect(user_id, websocket)


async def _background_sync_assets(
    tunnel_hub: TunnelHub,
    realtime_hub: RealtimeHub,
    *,
    user_id: uuid.UUID,
    machine_id: str,
) -> None:
    factory = get_session_factory()
    # Push persisted concurrency limits & DiskGC retention policy right after /ws/desktop handshake
    try:
        async with factory() as session:
            await push_concurrency_to_desktops(
                session,
                user_id,
                tunnel_hub,
                target_machine_id=machine_id,
            )
            await push_gc_policy_to_desktops(
                session,
                user_id,
                tunnel_hub,
                target_machine_id=machine_id,
                only_if_configured=True,
            )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug(
            "desktop policy sync failed for user=%s machine=%s: %s",
            user_id,
            machine_id,
            exc,
        )

    try:
        await tunnel_hub.sync_assets_on_connect(
            user_id=user_id,
            machine_id=machine_id,
            session_factory=factory,
            realtime_hub=realtime_hub,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning(
            "sync_assets_on_connect failed for user=%s machine=%s: %s",
            user_id,
            machine_id,
            exc,
        )


@router.websocket("/ws/desktop")
async def ws_desktop_endpoint(websocket: WebSocket) -> None:
    device_token = _extract_bearer_token(websocket.headers.get("authorization"))
    if not device_token:
        await _deny_ws_handshake(
            websocket,
            status_code=401,
            code="UNAUTHORIZED",
            message="Missing device token",
            close_code=4001,
        )
        return

    preview_token = (websocket.headers.get("x-preview-token") or "").strip()[:256]
    preview_addr = sanitize_loopback_preview_addr(websocket.headers.get("x-preview-addr") or "")
    app_version = (websocket.headers.get("x-app-version") or "").strip()[:64]

    token_hash = sha256_hex(device_token)
    factory = get_session_factory()
    async with factory() as session, session.begin():
        auth_info = await call_authenticate_desktop_device(session, token_hash)

    if auth_info is None:
        await _deny_ws_handshake(
            websocket,
            status_code=401,
            code="UNAUTHORIZED",
            message="Invalid device token or suspended account",
            close_code=4001,
        )
        return

    user_id: uuid.UUID = auth_info["user_id"]
    machine_id: str = auth_info["machine_id"]
    hostname: str = auth_info["hostname"]

    tunnel_hub = _resolve_tunnel_hub(websocket)
    realtime_hub = _resolve_realtime_hub(websocket)

    await websocket.accept()

    now = datetime.now(UTC)
    update_values: dict[str, object] = {
        "is_online": True,
        "last_seen_at": now,
    }
    if preview_addr:
        update_values["preview_addr"] = preview_addr
    if app_version:
        update_values["app_version"] = app_version

    async with factory() as session, with_tenant_tx(session, user_id):
        await session.execute(
            update(DesktopDevice)
            .where(
                DesktopDevice.user_id == user_id,
                DesktopDevice.machine_id == machine_id,
            )
            .values(**update_values)
        )

    await tunnel_hub.register(
        user_id=user_id,
        machine_id=machine_id,
        hostname=hostname,
        websocket=websocket,
        preview_token=preview_token,
        preview_addr=preview_addr,
    )

    status_payload: dict[str, object] = {
        "machine_id": machine_id,
        "hostname": hostname,
        "online": True,
        "preview_addr": preview_addr,
    }
    if app_version:
        status_payload["app_version"] = app_version
    await realtime_hub.emit(user_id, "desktop.status", status_payload)

    sync_task = asyncio.create_task(
        _background_sync_assets(tunnel_hub, realtime_hub, user_id=user_id, machine_id=machine_id)
    )

    try:
        while True:
            frame = await websocket.receive_json()
            if not isinstance(frame, dict):
                continue
            if frame.get("type") == "ping":
                await tunnel_hub.refresh_presence(user_id, machine_id)
                await websocket.send_json({"type": "pong"})
                continue
            if "id" in frame:
                tunnel_hub.handle_message(user_id, machine_id, frame)
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.debug("WebSocket /ws/desktop closed for user=%s machine=%s", user_id, machine_id)
    finally:
        if not sync_task.done():
            sync_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await sync_task

        tunnel_hub.unregister(user_id, machine_id, websocket=websocket)
        if not tunnel_hub.is_online(user_id, machine_id):
            with suppress(Exception):
                await clear_desktop_online(user_id, machine_id)
            try:
                async with factory() as session, with_tenant_tx(session, user_id):
                    await session.execute(
                        update(DesktopDevice)
                        .where(
                            DesktopDevice.user_id == user_id,
                            DesktopDevice.machine_id == machine_id,
                        )
                        .values(is_online=False, last_seen_at=datetime.now(UTC))
                    )
            except Exception as exc:
                logger.warning("Failed to mark desktop offline in DB: %s", exc)

            await realtime_hub.emit(
                user_id,
                "desktop.status",
                {
                    "machine_id": machine_id,
                    "hostname": hostname,
                    "online": False,
                },
            )
