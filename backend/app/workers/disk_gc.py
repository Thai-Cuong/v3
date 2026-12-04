"""ARQ Desktop DiskGC periodic sweep (every 6 hours) dispatching `cleanup_storage` with protected asset IDs."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Any

from arq.cron import CronJob, cron

from app.core.database import call_get_users_for_disk_gc, get_session_factory
from app.core.redis_client import get_redis_queue, list_online_desktop_machines_redis
from app.services.infra.tunnel_proxy_client import TunnelProxyClient

logger = logging.getLogger(__name__)

EVERY_6_HOURS: set[int] = {0, 6, 12, 18}


async def run_desktop_disk_gc_tick(ctx: dict[str, Any]) -> dict[str, Any]:
    """Dispatch `cleanup_storage` (with `retention_days` & `protected_asset_ids`) to every online Desktop PC."""
    factory = ctx.get("session_factory") or get_session_factory()
    redis_client = ctx.get("redis_queue") or get_redis_queue()
    proxy: TunnelProxyClient = ctx.get("tunnel_proxy_client") or TunnelProxyClient()

    async with factory() as session, session.begin():
        rows = await call_get_users_for_disk_gc(session)

    summary: dict[str, Any] = {
        "users_checked": len(rows),
        "machines_dispatched": 0,
        "errors": [],
    }

    for row in rows:
        user_id: uuid.UUID = row["user_id"]
        retention_days = int(row["retention_days"])
        protected_asset_ids = [str(aid) for aid in (row["protected_asset_ids"] or []) if str(aid).strip()]
        try:
            online_machines = await list_online_desktop_machines_redis(
                user_id,
                redis_client=redis_client,
            )
        except Exception as exc:
            logger.debug("DiskGC online machine lookup failed for user=%s: %s", user_id, exc)
            continue

        for machine_id in online_machines:
            try:
                await proxy.dispatch_tunnel_rpc(
                    user_id=user_id,
                    action="cleanup_storage",
                    payload={
                        "retention_days": retention_days,
                        "protected_asset_ids": protected_asset_ids,
                    },
                    target_machine_id=machine_id,
                    timeout_sec=20.0,
                )
                summary["machines_dispatched"] += 1
            except Exception as exc:
                logger.debug(
                    "DiskGC cleanup_storage failed for user=%s machine=%s: %s",
                    user_id,
                    machine_id,
                    exc,
                )
                summary["errors"].append(
                    {"user_id": str(user_id), "machine_id": machine_id, "error": str(exc)}
                )

    return summary


DISK_GC_FUNCTIONS: list[Callable[..., Any]] = [
    run_desktop_disk_gc_tick,
]

DISK_GC_CRON_JOBS: list[CronJob] = [
    cron(run_desktop_disk_gc_tick, hour=EVERY_6_HOURS, minute=10, unique=True),
]
