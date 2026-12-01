"""ARQ worker configuration wired to `REDIS_QUEUE_URL` (noeviction queue Redis)."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from arq.connections import RedisSettings
from arq.cron import cron

from app.core.config import Settings, get_settings
from app.core.database import (
    call_cleanup_expired_records,
    close_db,
    get_session_factory,
    init_db,
)
from app.core.redis_client import close_redis, init_redis


def parse_arq_redis_settings(redis_url: str | None = None, settings: Settings | None = None) -> RedisSettings:
    cfg = settings or get_settings()
    raw_url = redis_url or cfg.redis_queue_url
    parsed = urlparse(raw_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 6379
    database = int(parsed.path.lstrip("/") or "0")
    password = parsed.password or None
    ssl_enabled = parsed.scheme == "rediss"
    return RedisSettings(
        host=host,
        port=port,
        database=database,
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


async def on_worker_shutdown(ctx: dict[str, Any]) -> None:
    _ = ctx
    await close_redis()
    await close_db()


class WorkerSettings:
    redis_settings = parse_arq_redis_settings()
    on_startup = on_worker_startup
    on_shutdown = on_worker_shutdown
    functions = [run_cleanup_expired_records]
    cron_jobs = [
        # 03:30 GMT+7 == 20:30 UTC
        cron(run_cleanup_expired_records, hour=20, minute=30),
    ]
    max_jobs = 10
    job_timeout = 360
    keep_result = 300
    health_check_interval = 30
