"""ARQ Publishing Scheduler & Stale Job Recovery worker tasks (Phase 6).

Calls PostgreSQL `SECURITY DEFINER` functions:
- `call_get_runnable_publish_jobs(session)` (skips suspended users, anti-starvation multi-tenant `FOR UPDATE SKIP LOCKED`)
- `call_recover_stale_running_publish_jobs(session)` (`CLAIMED` -> `RETRY_WAIT`; `UPLOAD_RECEIPTED`/`PUBLISH_SENT` -> `OUTCOME_UNKNOWN`)
- `call_recover_stale_background_jobs(session)` (`render_jobs` & `PREPARING_MIX` -> `FAILED`)

All worker executions run `PublishExecutor(..., execution_mode="worker")`, dispatching Desktop RPC via
`/internal/tunnel/dispatch` and realtime progress events via `/internal/realtime/emit`.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Any

from arq.cron import CronJob, cron

from app.core.database import (
    call_get_runnable_publish_jobs,
    call_recover_stale_background_jobs,
    call_recover_stale_running_publish_jobs,
    get_session_factory,
)
from app.services.publish_executor import PublishExecutor

logger = logging.getLogger(__name__)

EVERY_MINUTE: set[int] = set(range(60))
EVERY_5_MINUTES: set[int] = {0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55}


def _resolve_session_factory(ctx: dict[str, Any]) -> Any:
    return ctx.get("session_factory") or get_session_factory()


def _resolve_worker_executor(ctx: dict[str, Any]) -> PublishExecutor:
    existing = ctx.get("publish_executor")
    if isinstance(existing, PublishExecutor):
        return existing
    return PublishExecutor(
        execution_mode="worker",
        session_factory=_resolve_session_factory(ctx),
    )


async def run_publish_scheduler_tick(
    ctx: dict[str, Any],
    *,
    max_rows: int = 10,
) -> dict[str, Any]:
    """Claim due publish jobs across active tenants via `get_runnable_publish_jobs` and fan-out onto ARQ.

    When an ARQ Redis pool is available in `ctx["redis"]`, each picked job is enqueued
    independently via `enqueue_job("execute_publish_job", ..., _job_id=f"pub:{job_id}")`
    so long uploads/publishes run concurrently without blocking the 1-minute cron tick or
    tripping `job_timeout`. Falls back to direct execution only when `ctx["redis"]` is
    absent (e.g. unit tests without an ARQ pool).
    """
    factory = _resolve_session_factory(ctx)

    async with factory() as session, session.begin():
        runnable = await call_get_runnable_publish_jobs(session, max_rows=max_rows)

    summary: dict[str, Any] = {
        "picked": len(runnable),
        "enqueued": 0,
        "deduped": 0,
        "executed": 0,
        "published": 0,
        "failed": 0,
        "retry_wait": 0,
        "outcome_unknown": 0,
        "errors": [],
        "job_ids": [],
    }

    redis_pool = ctx.get("redis")
    enqueue_fn = getattr(redis_pool, "enqueue_job", None)
    if redis_pool is not None and callable(enqueue_fn):
        for item in runnable:
            job_id = item["id"]
            user_id = item["user_id"]
            summary["job_ids"].append(str(job_id))
            try:
                enqueued = await enqueue_fn(
                    "execute_publish_job",
                    str(job_id),
                    str(user_id),
                    _job_id=f"pub:{job_id}",
                )
                if enqueued is not None:
                    summary["enqueued"] += 1
                else:
                    summary["deduped"] += 1
            except Exception as exc:
                logger.exception("Scheduler tick failed enqueuing job %s: %s", job_id, exc)
                summary["errors"].append({"job_id": str(job_id), "error": str(exc)})
        return summary

    # Fallback when ctx["redis"] is absent (unit tests / direct local invocation)
    executor = _resolve_worker_executor(ctx)
    for item in runnable:
        job_id = item["id"]
        user_id = item["user_id"]
        summary["job_ids"].append(str(job_id))
        try:
            async with factory() as job_session:
                res = await executor.execute_job(
                    job_session,
                    user_id=user_id,
                    job_id=job_id,
                    dry_run=False,
                )
            summary["executed"] += 1
            if res.status == "PUBLISHED":
                summary["published"] += 1
            elif res.status == "OUTCOME_UNKNOWN":
                summary["outcome_unknown"] += 1
            elif res.status == "RETRY_WAIT":
                summary["retry_wait"] += 1
            elif res.status == "FAILED":
                summary["failed"] += 1
        except Exception as exc:
            logger.exception("Scheduler tick failed executing job %s: %s", job_id, exc)
            summary["errors"].append({"job_id": str(job_id), "error": str(exc)})

    return summary


async def run_stale_recovery_tick(
    ctx: dict[str, Any],
    *,
    publish_stale_minutes: int = 15,
    background_stale_minutes: int = 30,
) -> dict[str, int]:
    """Recover expired `RUNNING` publish leases and stuck `render_jobs` / `PREPARING_MIX` rows."""
    factory = _resolve_session_factory(ctx)
    async with factory() as session, session.begin():
        publish_recovered = await call_recover_stale_running_publish_jobs(
            session,
            stale_minutes=publish_stale_minutes,
        )
        render_recovered, preparing_mix_recovered = await call_recover_stale_background_jobs(
            session,
            stale_minutes=background_stale_minutes,
        )
    return {
        "publish_recovered": int(publish_recovered),
        "render_recovered": int(render_recovered),
        "preparing_mix_recovered": int(preparing_mix_recovered),
    }


async def execute_publish_job(
    ctx: dict[str, Any],
    job_id: str,
    user_id: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Execute a specific publish job on-demand inside the ARQ worker process."""
    factory = _resolve_session_factory(ctx)
    executor = _resolve_worker_executor(ctx)
    async with factory() as session:
        res = await executor.execute_job(
            session,
            user_id=uuid.UUID(str(user_id)),
            job_id=uuid.UUID(str(job_id)),
            dry_run=dry_run,
        )
    return {
        "ok": res.ok,
        "job_id": str(res.job_id),
        "status": res.status,
        "checkpoint": res.checkpoint,
        "published_post_id": res.published_post_id,
        "error_code": res.error_code,
        "error_message": res.error_message,
    }


SCHEDULER_FUNCTIONS: list[Callable[..., Any]] = [
    run_publish_scheduler_tick,
    run_stale_recovery_tick,
    execute_publish_job,
]

SCHEDULER_CRON_JOBS: list[CronJob] = [
    cron(run_publish_scheduler_tick, minute=EVERY_MINUTE),
    cron(run_stale_recovery_tick, minute=EVERY_5_MINUTES),
]
