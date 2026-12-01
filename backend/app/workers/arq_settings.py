"""ARQ worker configuration wired to `REDIS_QUEUE_URL` with dynamic optional job & cron discovery."""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable
from types import ModuleType
from typing import Any
from urllib.parse import urlparse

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

logger = logging.getLogger(__name__)

EVERY_5_MINUTES: set[int] = {0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55}


def _try_import_optional_worker_module(module_path: str) -> ModuleType | None:
    """Import an optional worker module, ignoring ONLY ModuleNotFoundError for that unmerged module itself."""
    try:
        return importlib.import_module(module_path)
    except ModuleNotFoundError as exc:
        missing = exc.name or ""
        if missing == module_path or module_path.startswith(f"{missing}."):
            logger.debug("Optional worker module %s not present yet; skipping.", module_path)
            return None
        raise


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


def build_worker_jobs() -> tuple[list[Callable[..., Any]], list[CronJob]]:
    """Build ARQ `functions` and `cron_jobs`, auto-registering optional Wave 2/3 worker modules when present."""
    functions: list[Callable[..., Any]] = [run_cleanup_expired_records]
    cron_jobs: list[CronJob] = [
        # 03:30 GMT+7 == 20:30 UTC
        cron(run_cleanup_expired_records, hour=20, minute=30),
    ]

    # Wave 2: Profile Pre-warmer (every 5 minutes)
    prewarmer_mod = _try_import_optional_worker_module("app.workers.profile_prewarmer")
    if prewarmer_mod is not None:
        prewarm_fn = getattr(prewarmer_mod, "run_profile_prewarmer", None)
        if callable(prewarm_fn):
            functions.append(prewarm_fn)
            cron_jobs.append(cron(prewarm_fn, minute=EVERY_5_MINUTES))
            logger.info("Registered ARQ job & 5-minute cron: app.workers.profile_prewarmer.run_profile_prewarmer")

    # Wave 3: Publishing Scheduler & Stale Recovery
    scheduler_mod = _try_import_optional_worker_module("app.workers.scheduler")
    if scheduler_mod is not None:
        extra_funcs = getattr(scheduler_mod, "SCHEDULER_FUNCTIONS", None)
        if isinstance(extra_funcs, (list, tuple)):
            for fn in extra_funcs:
                if callable(fn) and fn not in functions:
                    functions.append(fn)
        else:
            for attr_name in ("run_publish_scheduler", "run_stale_job_recovery", "execute_publish_job"):
                fn = getattr(scheduler_mod, attr_name, None)
                if callable(fn) and fn not in functions:
                    functions.append(fn)

        extra_crons = getattr(scheduler_mod, "SCHEDULER_CRON_JOBS", None)
        if isinstance(extra_crons, (list, tuple)):
            for cj in extra_crons:
                if isinstance(cj, CronJob):
                    cron_jobs.append(cj)
        else:
            sched_fn = getattr(scheduler_mod, "run_publish_scheduler", None)
            if callable(sched_fn):
                cron_jobs.append(cron(sched_fn, minute=set(range(60))))
            recov_fn = getattr(scheduler_mod, "run_stale_job_recovery", None)
            if callable(recov_fn):
                cron_jobs.append(cron(recov_fn, minute=EVERY_5_MINUTES))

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
