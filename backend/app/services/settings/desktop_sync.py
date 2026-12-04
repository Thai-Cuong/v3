"""Desktop Companion policy & concurrency synchronization helpers (shared by WS & Settings)."""

from __future__ import annotations

import inspect
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.models.publishing import UserSetting


def _coerce_bounded_int(raw: Any, default: int, lo: int, hi: int) -> int:
    if raw is None or isinstance(raw, bool):
        return default
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, val))


def get_online_desktop_devices_from_hub(hub: Any, user_id: str | uuid.UUID) -> list[dict[str, Any]]:
    if hub is None:
        return []
    for method_name in ("get_online_devices", "online_devices", "list_online_devices"):
        fn = getattr(hub, method_name, None)
        if callable(fn):
            res = fn(str(user_id))
            if not res and isinstance(user_id, uuid.UUID):
                res = fn(user_id)
            if isinstance(res, list):
                return res
    return []


async def dispatch_tunnel_action(
    hub: Any,
    *,
    user_id: str,
    action: str,
    payload: dict[str, Any],
    target_machine_id: str | None = None,
    timeout_sec: float = 20.0,
) -> dict[str, Any]:
    dispatch_fn = getattr(hub, "dispatch", None)
    if not callable(dispatch_fn):
        raise RuntimeError("tunnel_hub does not expose callable dispatch()")
    call_result = dispatch_fn(
        user_id=user_id,
        action=action,
        payload=payload,
        target_machine_id=target_machine_id,
        timeout_sec=timeout_sec,
    )
    resolved = await call_result if inspect.isawaitable(call_result) else call_result
    return resolved if isinstance(resolved, dict) else {"ok": False, "error": "invalid_tunnel_response"}


async def load_user_concurrency_limits(
    session: AsyncSession,
    user_id: uuid.UUID,
) -> dict[str, int]:
    """Load clamped per-module concurrency limits from `user_settings`."""
    async with with_tenant_tx(session, user_id):
        rows = (
            await session.execute(
                select(UserSetting.key, UserSetting.value_json).where(
                    UserSetting.user_id == user_id,
                    UserSetting.key.in_(
                        (
                            "download.max_concurrency",
                            "mix.max_concurrency",
                            "matching.max_concurrency",
                            "publish.max_concurrency",
                            "tiktok.sync_max_concurrency",
                            "shopee.sync_max_concurrency",
                            "sync.max_concurrency",
                        )
                    ),
                )
            )
        ).all()
    kv = {str(k): v for k, v in rows}
    legacy_sync = _coerce_bounded_int(kv.get("sync.max_concurrency"), 2, 1, 4)
    tiktok_sync = _coerce_bounded_int(kv.get("tiktok.sync_max_concurrency"), legacy_sync, 1, 4)
    shopee_sync = _coerce_bounded_int(kv.get("shopee.sync_max_concurrency"), legacy_sync, 1, 4)
    return {
        "download": _coerce_bounded_int(kv.get("download.max_concurrency"), 3, 1, 8),
        "mix": _coerce_bounded_int(kv.get("mix.max_concurrency"), 2, 1, 6),
        "matching": _coerce_bounded_int(kv.get("matching.max_concurrency"), 2, 1, 4),
        "upload": _coerce_bounded_int(kv.get("publish.max_concurrency"), 2, 1, 4),
        "tiktok_sync": tiktok_sync,
        "shopee_sync": shopee_sync,
        "sync": shopee_sync,
    }


async def load_user_retention_days(session: AsyncSession, user_id: uuid.UUID) -> int:
    """Load clamped `storage.retention_days` (0..365, default 14) from `user_settings`."""
    async with with_tenant_tx(session, user_id):
        saved = (
            await session.execute(
                select(UserSetting.value_json).where(
                    UserSetting.user_id == user_id,
                    UserSetting.key == "storage.retention_days",
                )
            )
        ).scalar_one_or_none()
    return _coerce_bounded_int(saved, 14, 0, 365)


def _resolve_target_machines(
    tunnel_hub: Any,
    user_id: uuid.UUID,
    target_machine_id: str | None,
) -> list[str]:
    if target_machine_id:
        return [target_machine_id]
    devices = get_online_desktop_devices_from_hub(tunnel_hub, user_id)
    return [str(d["machine_id"]) for d in devices if isinstance(d, dict) and d.get("machine_id")]


async def push_concurrency_to_desktops(
    session: AsyncSession,
    user_id: uuid.UUID,
    tunnel_hub: Any,
    *,
    target_machine_id: str | None = None,
) -> int:
    """Best-effort push `set_concurrency` RPC (`download`, `mix`, `upload`) to online Desktop PCs."""
    if tunnel_hub is None:
        return 0
    limits = await load_user_concurrency_limits(session, user_id)
    rpc_payload = {
        "download": limits["download"],
        "mix": limits["mix"],
        "upload": limits["upload"],
    }
    pushed = 0
    for mid in _resolve_target_machines(tunnel_hub, user_id, target_machine_id):
        try:
            await dispatch_tunnel_action(
                tunnel_hub,
                user_id=str(user_id),
                action="set_concurrency",
                payload=rpc_payload,
                target_machine_id=mid,
                timeout_sec=10.0,
            )
            pushed += 1
        except Exception:
            continue
    return pushed


async def push_gc_policy_to_desktops(
    session: AsyncSession,
    user_id: uuid.UUID,
    tunnel_hub: Any,
    *,
    retention_days: int | None = None,
    target_machine_id: str | None = None,
    only_if_configured: bool = False,
) -> int:
    """Best-effort push RPC #15 `sync_gc_policy` (`{retention_days}`) on WS connect or settings change."""
    if tunnel_hub is None:
        return 0
    if retention_days is not None:
        days = max(0, min(365, int(retention_days)))
    else:
        async with with_tenant_tx(session, user_id):
            saved = (
                await session.execute(
                    select(UserSetting.value_json).where(
                        UserSetting.user_id == user_id,
                        UserSetting.key == "storage.retention_days",
                    )
                )
            ).scalar_one_or_none()
        if only_if_configured and saved is None:
            return 0
        days = _coerce_bounded_int(saved, 14, 0, 365)
    pushed = 0
    for mid in _resolve_target_machines(tunnel_hub, user_id, target_machine_id):
        try:
            await dispatch_tunnel_action(
                tunnel_hub,
                user_id=str(user_id),
                action="sync_gc_policy",
                payload={"retention_days": days},
                target_machine_id=mid,
                timeout_sec=10.0,
            )
            pushed += 1
        except Exception:
            continue
    return pushed
