"""ARQ worker configuration wired to `REDIS_QUEUE_URL` with explicit fail-fast imports & pooled client lifecycle."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any
from urllib.parse import unquote, urlparse

from arq.connections import RedisSettings
from arq.cron import CronJob, cron

from app.core.config import Settings, get_settings
from app.core.database import (
    call_cleanup_expired_records,
    close_db,
    get_session_factory,
    init_db,
)
from app.core.redis_client import close_redis, init_redis
from app.services.infra.activity_log import set_worker_realtime_proxy
from app.services.infra.signer_client import close_signer_client
from app.services.infra.tunnel_proxy_client import TunnelProxyClient
from app.workers.campaigns import (
    CAMPAIGN_CRON_JOBS,
    CAMPAIGN_FUNCTIONS,
    run_daily_campaigns_tick,
)
from app.workers.disk_gc import (
    DISK_GC_CRON_JOBS,
    DISK_GC_FUNCTIONS,
    run_desktop_disk_gc_tick,
)
from app.workers.profile_prewarmer import run_profile_prewarmer
from app.workers.scheduler import (
    SCHEDULER_CRON_JOBS,
    SCHEDULER_FUNCTIONS,
    execute_publish_job,
    run_publish_scheduler_tick,
    run_stale_recovery_tick,
)

logger = logging.getLogger(__name__)

EVERY_5_MINUTES: set[int] = {0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55}


def parse_arq_redis_settings(redis_url: str | None = None, settings: Settings | None = None) -> RedisSettings:
    cfg = settings or get_settings()
    raw_url = redis_url or cfg.redis_queue_url
    parsed = urlparse(raw_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 6379
    database = int(parsed.path.lstrip("/") or "0")
    username = unquote(parsed.username) if parsed.username is not None else None
    password = unquote(parsed.password) if parsed.password is not None else None
    ssl_enabled = parsed.scheme == "rediss"
    return RedisSettings(
        host=host,
        port=port,
        database=database,
        username=username,
        password=password,
        ssl=ssl_enabled,
    )


async def run_cleanup_expired_records(ctx: dict[str, Any]) -> dict[str, int]:
    _ = ctx
    factory = get_session_factory()
    async with factory() as session, session.begin():
        return await call_cleanup_expired_records(session)


async def on_worker_startup(ctx: dict[str, Any]) -> None:
    cfg = get_settings()
    init_db(cfg)
    init_redis(cfg)
    ctx["settings"] = cfg
    proxy = TunnelProxyClient(settings=cfg)
    ctx["tunnel_proxy_client"] = proxy
    set_worker_realtime_proxy(proxy)
    try:
        recovery = await run_stale_recovery_tick(ctx)
        logger.info("Worker startup stale recovery complete: %s", recovery)
    except Exception as exc:
        logger.warning("Worker startup stale recovery skipped: %s", exc)


async def on_worker_shutdown(ctx: dict[str, Any]) -> None:
    set_worker_realtime_proxy(None)
    proxy = ctx.get("tunnel_proxy_client")
    if proxy is not None and hasattr(proxy, "aclose"):
        await proxy.aclose()
    await close_signer_client()
    await close_redis()
    await close_db()


def build_worker_jobs() -> tuple[list[Callable[..., Any]], list[CronJob]]:
    """Build ARQ `functions` and `cron_jobs` explicitly (fail-fast, zero dynamic optional imports)."""
    functions: list[Callable[..., Any]] = [
        run_cleanup_expired_records,
        *SCHEDULER_FUNCTIONS,
        *CAMPAIGN_FUNCTIONS,
        *DISK_GC_FUNCTIONS,
        run_profile_prewarmer,
    ]
    cron_jobs: list[CronJob] = [
        # 03:30 GMT+7 == 20:30 UTC
        cron(run_cleanup_expired_records, hour=20, minute=30),
        *SCHEDULER_CRON_JOBS,
        *CAMPAIGN_CRON_JOBS,
        *DISK_GC_CRON_JOBS,
        cron(run_profile_prewarmer, minute=EVERY_5_MINUTES, timeout=330, unique=True),
    ]
    return functions, cron_jobs


_WORKER_FUNCTIONS, _WORKER_CRON_JOBS = build_worker_jobs()


class WorkerSettings:
    redis_settings = parse_arq_redis_settings()
    on_startup = on_worker_startup
    on_shutdown = on_worker_shutdown
    functions = _WORKER_FUNCTIONS
    cron_jobs = _WORKER_CRON_JOBS
    max_jobs = 10
    job_timeout = 360
    keep_result = 300
    health_check_interval = 30


__all__ = [
    "WorkerSettings",
    "build_worker_jobs",
    "execute_publish_job",
    "on_worker_shutdown",
    "on_worker_startup",
    "parse_arq_redis_settings",
    "run_cleanup_expired_records",
    "run_daily_campaigns_tick",
    "run_desktop_disk_gc_tick",
    "run_profile_prewarmer",
    "run_publish_scheduler_tick",
    "run_stale_recovery_tick",
]
