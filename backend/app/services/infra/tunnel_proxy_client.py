"""Persistent pooled internal RPC client (`worker` -> `api`) with tiered timeouts & correlation propagation."""

from __future__ import annotations

import os
import uuid
from typing import Any

import httpx

from app.core.config import Settings, get_settings
from app.core.errors import AppError, ErrorCode
from app.core.logging import get_correlation_id, get_log_context

FAST_ACTIONS: frozenset[str] = frozenset(
    {
        "probe",
        "check_assets",
        "extract_frame",
        "disk_stats",
        "cleanup_storage",
        "sync_gc_policy",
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
    """Calls `api` internal endpoints (`/internal/tunnel/dispatch`, `/internal/realtime/emit`) via pooled httpx."""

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
        self._client: httpx.AsyncClient | None = None
        self._client_base_url: str = ""
        self._closed: bool = False

    @property
    def is_closed(self) -> bool:
        if self._closed:
            return True
        return self._client is not None and self._client.is_closed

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

    def _get_client(self, base_url: str) -> httpx.AsyncClient:
        if (
            self._client is None
            or self._client.is_closed
            or self._client_base_url != base_url
        ):
            self._client = httpx.AsyncClient(
                base_url=base_url,
                transport=self._transport,
                limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
            )
            self._client_base_url = base_url
            self._closed = False
        return self._client

    async def aclose(self) -> None:
        """Close the persistent HTTP connection pool cleanly on worker shutdown."""
        self._closed = True
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    async def dispatch_tunnel_rpc(
        self,
        *,
        user_id: str | uuid.UUID,
        action: str,
        payload: dict[str, Any],
        target_machine_id: str | None = None,
        timeout_sec: float | None = None,
        message_id: str | None = None,
        correlation_id: str | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        base_url, secret = self._resolve_config()
        default_cmd_timeout, default_http_timeout = get_action_timeouts(action)
        effective_cmd_timeout = float(timeout_sec) if timeout_sec is not None else default_cmd_timeout
        effective_http_timeout = max(default_http_timeout, effective_cmd_timeout + 15.0)

        log_ctx = get_log_context()
        eff_cid = (correlation_id or get_correlation_id() or "").strip()[:64]
        eff_jid = (job_id or log_ctx.get("job_id") or "").strip()[:64]

        body: dict[str, Any] = {
            "user_id": str(user_id),
            "action": action,
            "payload": payload,
            "target_machine_id": target_machine_id,
            "timeout_sec": effective_cmd_timeout,
            "message_id": message_id,
        }
        if eff_cid:
            body["correlation_id"] = eff_cid
        if eff_jid:
            body["job_id"] = eff_jid

        headers = {"X-Internal-Secret": secret}
        if eff_cid:
            headers["X-Request-Id"] = eff_cid

        timeout = httpx.Timeout(
            connect=5.0,
            read=effective_http_timeout,
            write=15.0,
            pool=5.0,
        )
        client = self._get_client(base_url)
        resp = await client.post("/internal/tunnel/dispatch", json=body, headers=headers, timeout=timeout)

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
        correlation_id: str | None = None,
    ) -> bool:
        base_url, secret = self._resolve_config()
        body = {
            "user_id": str(user_id),
            "event": event,
            "data": data if data is not None else {},
        }
        headers = {"X-Internal-Secret": secret}
        eff_cid = (correlation_id or get_correlation_id() or "").strip()[:64]
        if eff_cid:
            headers["X-Request-Id"] = eff_cid
        timeout = httpx.Timeout(connect=5.0, read=10.0, write=10.0, pool=5.0)
        try:
            client = self._get_client(base_url)
            resp = await client.post("/internal/realtime/emit", json=body, headers=headers, timeout=timeout)
            return resp.status_code == 200
        except Exception:
            return False


_tunnel_proxy_client: TunnelProxyClient | None = None


def get_tunnel_proxy_client() -> TunnelProxyClient:
    global _tunnel_proxy_client
    if _tunnel_proxy_client is None:
        _tunnel_proxy_client = TunnelProxyClient()
    return _tunnel_proxy_client
