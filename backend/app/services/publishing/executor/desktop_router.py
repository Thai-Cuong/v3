"""Stage 2 of PublishExecutor: Multi-PC Desktop routing (`target_machine_id`), Redis presence in worker mode, and RPC dispatch."""

from __future__ import annotations

import inspect
import logging
import uuid
from dataclasses import dataclass
from typing import Any, Literal

from app.core.errors import ErrorCode
from app.core.logging import get_correlation_id
from app.core.redis_client import is_desktop_online_redis
from app.models.studio import MediaAsset
from app.services.infra.tunnel_hub import TunnelHub, get_tunnel_hub
from app.services.infra.tunnel_proxy_client import TunnelProxyClient

logger = logging.getLogger(__name__)


class WorkerTunnelAdapter:
    """Adapter implementing `TunnelHubProtocol` via `/internal/tunnel/dispatch` for ARQ worker mode."""

    def __init__(self, proxy_client: TunnelProxyClient) -> None:
        self._proxy_client = proxy_client

    async def dispatch(
        self,
        *,
        user_id: uuid.UUID,
        action: str,
        payload: dict[str, Any],
        target_machine_id: str | None = None,
        timeout_sec: float = 30.0,
        correlation_id: str | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        return await self._proxy_client.dispatch_tunnel_rpc(
            user_id=user_id,
            action=action,
            payload=payload,
            target_machine_id=target_machine_id,
            timeout_sec=timeout_sec,
            correlation_id=correlation_id or get_correlation_id() or None,
            job_id=job_id,
        )


@dataclass
class DesktopRouteDecision:
    ok: bool
    media_asset: MediaAsset | None = None
    target_machine_id: str = ""
    fallback_note: str = ""
    error_code: str = ""
    error_message: str = ""
    retryable_offline: bool = False


async def is_machine_online(
    *,
    user_id: uuid.UUID,
    machine_id: str,
    execution_mode: Literal["api", "worker"],
    tunnel_hub: TunnelHub | None = None,
) -> bool:
    """Check Desktop presence: TunnelHub RAM in `api` mode, Redis `desktop:online:{uid}:{mid}` in `worker` mode."""
    clean_mid = (machine_id or "").strip()
    if not clean_mid:
        return False
    if execution_mode == "worker":
        try:
            if await is_desktop_online_redis(user_id, clean_mid):
                return True
        except Exception as exc:
            logger.debug("Redis desktop presence lookup failed for %s/%s: %s", user_id, clean_mid, exc)
        # Allow explicitly injected test double TunnelHub if provided
        if tunnel_hub is not None:
            is_online_fn = getattr(tunnel_hub, "is_online", None)
            if callable(is_online_fn):
                return bool(is_online_fn(user_id, clean_mid))
        return False

    hub = tunnel_hub or get_tunnel_hub()
    is_online_fn = getattr(hub, "is_online", None)
    if callable(is_online_fn):
        return bool(is_online_fn(user_id, clean_mid))
    return False


async def resolve_desktop_route(
    *,
    user_id: uuid.UUID,
    resolved_asset_id: str,
    media_assets: list[MediaAsset],
    preferred_machine_id: str,
    has_tiktok_video: bool,
    dry_run: bool,
    execution_mode: Literal["api", "worker"],
    tunnel_hub: TunnelHub | None = None,
) -> DesktopRouteDecision:
    """Select target PC for upload_cdn:
    - Local-upload-only job (`not has_tiktok_video`) with explicit `target_machine_id`: strict lock (RETRY_WAIT if offline).
    - Library/TikTok job (`has_tiktok_video`) with explicit `target_machine_id`: prefer it; fallback to another online PC holding the asset with audit note.
    - No explicit `target_machine_id`: pick first online PC holding asset (via Redis in worker mode or TunnelHub in api mode), else newest asset.
    """
    if not resolved_asset_id or not media_assets:
        return DesktopRouteDecision(
            ok=False,
            error_code=ErrorCode.ASSET_NOT_DOWNLOADED,
            error_message="Không tìm thấy tệp video cục bộ (media_assets) trên máy tính khách để đăng.",
        )

    clean_preferred = (preferred_machine_id or "").strip()
    if clean_preferred:
        preferred_asset = next((a for a in media_assets if a.device_machine_id == clean_preferred), None)
        preferred_online = await is_machine_online(
            user_id=user_id,
            machine_id=clean_preferred,
            execution_mode=execution_mode,
            tunnel_hub=tunnel_hub,
        )
        if preferred_online and preferred_asset is not None:
            return DesktopRouteDecision(
                ok=True,
                media_asset=preferred_asset,
                target_machine_id=clean_preferred,
            )

        if not has_tiktok_video:
            # Strict rule for local uploads: NEVER silently route to another PC
            if dry_run and preferred_asset is not None:
                return DesktopRouteDecision(
                    ok=True,
                    media_asset=preferred_asset,
                    target_machine_id=clean_preferred,
                )
            return DesktopRouteDecision(
                ok=False,
                target_machine_id=clean_preferred,
                error_code="DESKTOP_OFFLINE",
                error_message=(
                    f"Máy tính đích '{clean_preferred}' chứa tệp tải lên cục bộ đang ngoại tuyến (offline). "
                    "Vui lòng mở ứng dụng ShopeeVideo.exe trên máy đó để tiếp tục."
                ),
                retryable_offline=True,
            )

        # Library/TikTok video job: attempt fallback to another online PC holding the asset
        for candidate in media_assets:
            if candidate.device_machine_id == clean_preferred:
                continue
            if await is_machine_online(
                user_id=user_id,
                machine_id=candidate.device_machine_id,
                execution_mode=execution_mode,
                tunnel_hub=tunnel_hub,
            ):
                note = (
                    f"Preferred PC '{clean_preferred}' offline; "
                    f"fallback routed to online PC '{candidate.device_machine_id}' holding asset '{resolved_asset_id}'."
                )
                return DesktopRouteDecision(
                    ok=True,
                    media_asset=candidate,
                    target_machine_id=candidate.device_machine_id,
                    fallback_note=note,
                )

        if dry_run:
            chosen = preferred_asset or media_assets[0]
            return DesktopRouteDecision(ok=True, media_asset=chosen, target_machine_id=chosen.device_machine_id)

        return DesktopRouteDecision(
            ok=False,
            target_machine_id=clean_preferred,
            error_code="DESKTOP_OFFLINE",
            error_message=(
                f"Máy tính đích '{clean_preferred}' và các máy khác chứa video đang ngoại tuyến (offline)."
            ),
            retryable_offline=True,
        )

    # No explicit target_machine_id: pick first online PC holding asset (checks Redis in worker mode!)
    for candidate in media_assets:
        if await is_machine_online(
            user_id=user_id,
            machine_id=candidate.device_machine_id,
            execution_mode=execution_mode,
            tunnel_hub=tunnel_hub,
        ):
            return DesktopRouteDecision(
                ok=True,
                media_asset=candidate,
                target_machine_id=candidate.device_machine_id,
            )

    fallback = media_assets[0]
    return DesktopRouteDecision(
        ok=True,
        media_asset=fallback,
        target_machine_id=fallback.device_machine_id,
    )


async def dispatch_desktop_rpc(
    *,
    execution_mode: Literal["api", "worker"],
    tunnel_proxy_client: TunnelProxyClient,
    tunnel_hub: TunnelHub | None,
    user_id: uuid.UUID,
    action: str,
    payload: dict[str, Any],
    target_machine_id: str | None = None,
    timeout_sec: float | None = None,
    message_id: str | None = None,
    job_id: str | None = None,
) -> dict[str, Any]:
    """Dispatch Desktop RPC with `correlation_id` and `job_id` propagated across API/worker boundaries."""
    corr_id = get_correlation_id() or None
    if execution_mode == "worker":
        fn: Any = tunnel_proxy_client.dispatch_tunnel_rpc
        kwargs: dict[str, Any] = {
            "user_id": user_id,
            "action": action,
            "payload": payload,
            "target_machine_id": target_machine_id,
            "timeout_sec": timeout_sec,
            "message_id": message_id,
        }
        try:
            params = inspect.signature(fn).parameters
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            if has_varkw or "correlation_id" in params:
                kwargs["correlation_id"] = corr_id
            if has_varkw or "job_id" in params:
                kwargs["job_id"] = job_id
        except (TypeError, ValueError):
            pass
        return cast_dict(await fn(**kwargs))

    hub = tunnel_hub or get_tunnel_hub()
    dispatch_fn: Any = hub.dispatch
    hub_kwargs: dict[str, Any] = {
        "user_id": user_id,
        "action": action,
        "payload": payload,
        "target_machine_id": target_machine_id,
        "timeout_sec": timeout_sec,
        "message_id": message_id,
    }
    try:
        params = inspect.signature(dispatch_fn).parameters
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if has_varkw or "correlation_id" in params:
            hub_kwargs["correlation_id"] = corr_id
        if has_varkw or "job_id" in params:
            hub_kwargs["job_id"] = job_id
    except (TypeError, ValueError):
        pass
    return cast_dict(await dispatch_fn(**hub_kwargs))


def cast_dict(val: Any) -> dict[str, Any]:
    return dict(val) if isinstance(val, dict) else {}
