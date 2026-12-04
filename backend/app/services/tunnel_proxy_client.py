"""Internal RPC client (`worker` -> `api`) with tiered timeouts per docs/02 Section 1."""

from __future__ import annotations

import os
import uuid
from typing import Any

import httpx

from app.core.config import Settings, get_settings
from app.core.errors import AppError, ErrorCode

FAST_ACTIONS: frozenset[str] = frozenset(
    {
        "probe",
        "check_assets",
        "extract_frame",
        "disk_stats",
        "cleanup_storage",
        "delete_asset",
        "set_concurrency",
        "check_ip",
        "hardware_profile",
    }
)
NETWORK_ACTIONS: frozenset[str] = frozenset({"http_proxy"})
HEAVY_MEDIA_ACTIONS: frozenset[str] = frozenset(
    {
        "download",
        "mix",
        "upload_cdn",
        "install_ffmpeg",
    }
)

# (cmd_timeout_sec, http_client_timeout_sec)
TIERED_ACTION_TIMEOUTS: dict[str, tuple[float, float]] = {
    **{action: (20.0, 35.0) for action in FAST_ACTIONS},
    **{action: (30.0, 45.0) for action in NETWORK_ACTIONS},
    **{action: (300.0, 315.0) for action in HEAVY_MEDIA_ACTIONS},
}
DEFAULT_ACTION_TIMEOUT: tuple[float, float] = (30.0, 45.0)


def get_action_timeouts(action: str) -> tuple[float, float]:
    """Return `(cmd_timeout_sec, http_timeout_sec)` for a Desktop Companion RPC action."""
    return TIERED_ACTION_TIMEOUTS.get(action.strip(), DEFAULT_ACTION_TIMEOUT)


class TunnelProxyClient:
    """Calls `api` internal endpoints (`/internal/tunnel/dispatch`, `/internal/realtime/emit`) from ARQ worker."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        internal_secret: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._explicit_base_url = base_url
        self._explicit_secret = internal_secret
        self._transport = transport
        self._settings = settings

    def _resolve_config(self) -> tuple[str, str]:
        cfg = self._settings or get_settings()
        base = (
            self._explicit_base_url
            or os.getenv("INTERNAL_API_BASE_URL", "").strip()
            or "http://127.0.0.1:8000"
        ).rstrip("/")
        secret = (
            self._explicit_secret
            if self._explicit_secret is not None
            else (os.getenv("INTERNAL_SECRET", "").strip() or cfg.internal_secret)
        )
        return base, secret

    async def dispatch_tunnel_rpc(
        self,
        *,
        user_id: str | uuid.UUID,
        action: str,
        payload: dict[str, Any],
        target_machine_id: str | None = None,
        timeout_sec: float | None = None,
        message_id: str | None = None,
    ) -> dict[str, Any]:
        base_url, secret = self._resolve_config()
        default_cmd_timeout, default_http_timeout = get_action_timeouts(action)
        effective_cmd_timeout = float(timeout_sec) if timeout_sec is not None else default_cmd_timeout
        effective_http_timeout = max(default_http_timeout, effective_cmd_timeout + 15.0)

        body: dict[str, Any] = {
            "user_id": str(user_id),
            "action": action,
            "payload": payload,
            "target_machine_id": target_machine_id,
            "timeout_sec": effective_cmd_timeout,
            "message_id": message_id,
        }
        headers = {"X-Internal-Secret": secret}
        timeout = httpx.Timeout(
            connect=5.0,
            read=effective_http_timeout,
            write=15.0,
            pool=5.0,
        )

        async with httpx.AsyncClient(
            base_url=base_url,
            transport=self._transport,
            timeout=timeout,
        ) as client:
            resp = await client.post("/internal/tunnel/dispatch", json=body, headers=headers)

        if resp.status_code >= 400:
            err_code = ErrorCode.INTERNAL_ERROR
            err_msg = f"Internal tunnel dispatch failed with HTTP {resp.status_code}"
            err_details: dict[str, Any] = {}
            try:
                parsed = resp.json()
                if isinstance(parsed, dict) and isinstance(parsed.get("error"), dict):
                    err_obj = parsed["error"]
                    err_code = str(err_obj.get("code") or err_code)
                    err_msg = str(err_obj.get("message") or err_msg)
                    if isinstance(err_obj.get("details"), dict):
                        err_details = err_obj["details"]
            except Exception:
                pass
            raise AppError(
                status_code=resp.status_code,
                code=err_code,
                message=err_msg,
                details=err_details,
            )

        data = resp.json()
        if isinstance(data, dict) and "data" in data and isinstance(data["data"], dict):
            return dict(data["data"])
        return dict(data) if isinstance(data, dict) else {}

    async def emit_realtime_event(
        self,
        *,
        user_id: str | uuid.UUID,
        event: str,
        data: dict[str, Any] | None = None,
    ) -> bool:
        base_url, secret = self._resolve_config()
        body = {
            "user_id": str(user_id),
            "event": event,
            "data": data if data is not None else {},
        }
        headers = {"X-Internal-Secret": secret}
        timeout = httpx.Timeout(connect=5.0, read=10.0, write=10.0, pool=5.0)
        try:
            async with httpx.AsyncClient(
                base_url=base_url,
                transport=self._transport,
                timeout=timeout,
            ) as client:
                resp = await client.post("/internal/realtime/emit", json=body, headers=headers)
            return resp.status_code == 200
        except Exception:
            return False


_tunnel_proxy_client: TunnelProxyClient | None = None


def get_tunnel_proxy_client() -> TunnelProxyClient:
    global _tunnel_proxy_client
    if _tunnel_proxy_client is None:
        _tunnel_proxy_client = TunnelProxyClient()
    return _tunnel_proxy_client
