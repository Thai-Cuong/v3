"""ARQ Publishing Scheduler & Stale Job Recovery worker tasks (Phase 6).

Calls PostgreSQL `SECURITY DEFINER` functions:
- `call_get_runnable_publish_jobs(session)` (skips suspended users, anti-starvation multi-tenant `FOR UPDATE SKIP LOCKED`)
- `call_recover_stale_running_publish_jobs(session)` (`CLAIMED` -> `RETRY_WAIT`; `UPLOAD_RECEIPTED`/`PUBLISH_SENT` -> `OUTCOME_UNKNOWN`)
- `call_recover_stale_background_jobs(session)` (`render_jobs` & `PREPARING_MIX` -> `FAILED`)

All worker executions run `PublishExecutor(..., execution_mode="worker")`, dispatching Desktop RPC via
`/internal/tunnel/dispatch` and realtime progress events via `/internal/realtime/emit`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Callable
from typing import Any

from arq.cron import CronJob, cron
from sqlalchemy import func, select

from app.core.database import (
    call_get_runnable_publish_jobs,
    call_recover_stale_background_jobs,
    call_recover_stale_running_publish_jobs,
    get_session_factory,
    with_tenant_tx,
)
from app.models.publishing import PublishJob, UserSetting
from app.services.activity_log import log_activity
from app.services.publish_executor import PublishExecutor
from app.services.task_tracker import enqueue_task, finish_task

logger = logging.getLogger(__name__)

EVERY_MINUTE: set[int] = set(range(60))
EVERY_5_MINUTES: set[int] = {0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55}

INFLIGHT_CHECKPOINTS: tuple[str, ...] = (
    "CLAIMED",
    "PRECHECKED",
    "UPLOAD_DISPATCHED",
    "UPLOAD_RECEIPTED",
    "PUBLISH_SENT",
)

# Per-account strict serial lock (anti-ban: max 1 active publish job per Shopee account at any time)
_ACCOUNT_PUBLISH_LOCKS: dict[uuid.UUID, asyncio.Lock] = {}


def get_account_publish_lock(account_id: uuid.UUID) -> asyncio.Lock:
    lock = _ACCOUNT_PUBLISH_LOCKS.get(account_id)
    if lock is None:
        lock = asyncio.Lock()
        _ACCOUNT_PUBLISH_LOCKS[account_id] = lock
    return lock


async def _load_user_publish_max_concurrency(factory: Any, user_id: uuid.UUID) -> int:
    async with factory() as session, with_tenant_tx(session, user_id):
        raw = (
            await session.execute(
                select(UserSetting.value_json).where(
                    UserSetting.user_id == user_id,
                    UserSetting.key == "publish.max_concurrency",
                )
            )
        ).scalar_one_or_none()
    if raw is None or isinstance(raw, bool):
        return 2
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return 2
    return max(1, min(4, val))


async def _inspect_job_account_and_running(
    factory: Any,
    user_id: uuid.UUID,
    job_id: uuid.UUID,
) -> tuple[uuid.UUID | None, bool, int]:
    """Return `(account_id, account_busy, user_running_count)` under tenant RLS."""
    async with factory() as session, with_tenant_tx(session, user_id):
        job = await session.get(PublishJob, job_id)
        if job is None:
            return None, False, 0
        acc_id = job.account_id
        other_running = int(
            (
                await session.execute(
                    select(func.count(PublishJob.id)).where(
                        PublishJob.user_id == user_id,
                        PublishJob.account_id == acc_id,
                        PublishJob.id != job_id,
                        PublishJob.status == "RUNNING",
                    )
                )
            ).scalar_one()
            or 0
        )
        user_running = int(
            (
                await session.execute(
                    select(func.count(PublishJob.id)).where(
                        PublishJob.user_id == user_id,
                        PublishJob.status == "RUNNING",
                    )
                )
            ).scalar_one()
            or 0
        )
        return acc_id, other_running > 0, user_running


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
        "deferred_account_busy": 0,
        "deferred_user_concurrency": 0,
        "executed": 0,
        "published": 0,
        "failed": 0,
        "retry_wait": 0,
        "outcome_unknown": 0,
        "errors": [],
        "job_ids": [],
    }

    # Resolve account_id and per-user publish.max_concurrency for strict per-account serial + cross-account parallel
    user_limits: dict[uuid.UUID, int] = {}
    enriched: list[tuple[uuid.UUID, uuid.UUID, uuid.UUID | None, bool, int]] = []
    for item in runnable:
        job_id = item["id"]
        user_id = item["user_id"]
        if user_id not in user_limits:
            user_limits[user_id] = await _load_user_publish_max_concurrency(factory, user_id)
        acc_id, acc_busy, user_running = await _inspect_job_account_and_running(factory, user_id, job_id)
        enriched.append((job_id, user_id, acc_id, acc_busy, user_running))

    redis_pool = ctx.get("redis")
    enqueue_fn = getattr(redis_pool, "enqueue_job", None)
    if redis_pool is not None and callable(enqueue_fn):
        enqueued_accounts: set[uuid.UUID] = set()
        enqueued_per_user: dict[uuid.UUID, int] = {}
        for job_id, user_id, acc_id, acc_busy, user_running in enriched:
            if acc_id is not None and (acc_busy or acc_id in enqueued_accounts):
                summary["deferred_account_busy"] += 1
                continue
            limit = user_limits.get(user_id, 2)
            cur_user_active = user_running + enqueued_per_user.get(user_id, 0)
            if cur_user_active >= limit:
                summary["deferred_user_concurrency"] += 1
                continue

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
                    if acc_id is not None:
                        enqueued_accounts.add(acc_id)
                    enqueued_per_user[user_id] = enqueued_per_user.get(user_id, 0) + 1
                    with contextlib.suppress(Exception):
                        proxy_cli = _resolve_worker_executor(ctx)._tunnel_proxy_client
                        await enqueue_task(
                            user_id,
                            task_id=f"publish_{job_id}",
                            kind="publish",
                            label=f"Đăng bài #{str(job_id)[:8]}",
                            detail="Đã tới giờ đăng — đang chờ luồng xử lý...",
                            tunnel_proxy_client=proxy_cli,
                        )
                        await proxy_cli.emit_realtime_event(
                            user_id=user_id,
                            event="publish.progress",
                            data={
                                "job_id": str(job_id),
                                "stage": "queued",
                                "status": "QUEUED",
                                "progress": 0,
                                "message": "Đã tới giờ đăng — đang chờ luồng xử lý...",
                            },
                        )
                else:
                    summary["deduped"] += 1
            except Exception as exc:
                logger.exception("Scheduler tick failed enqueuing job %s: %s", job_id, exc)
                summary["errors"].append({"job_id": str(job_id), "error": str(exc)})
                proxy_cli = _resolve_worker_executor(ctx)._tunnel_proxy_client
                await finish_task(
                    user_id,
                    task_id=f"publish_{job_id}",
                    kind="publish",
                    label=f"Đăng bài #{str(job_id)[:8]}",
                    status="error",
                    detail=f"Không thể đưa bài đăng vào hàng đợi: {exc}",
                    tunnel_proxy_client=proxy_cli,
                )
                await log_activity(
                    user_id,
                    area="publish",
                    level="ERROR",
                    action_status="FAILED",
                    message=f"Không thể đưa bài đăng #{str(job_id)[:8]} vào hàng đợi: {exc}",
                    job_id=job_id,
                    session_factory=factory,
                    tunnel_proxy_client=proxy_cli,
                )
        return summary

    # Direct execution mode (unit tests / local worker without ARQ pool):
    # - Per-user asyncio.Semaphore(publish.max_concurrency) allows up to N DIFFERENT accounts in parallel.
    # - Per-account asyncio.Lock guarantees strictly <= 1 active job per Shopee account at any time!
    executor = _resolve_worker_executor(ctx)
    user_sems: dict[uuid.UUID, asyncio.Semaphore] = {
        uid: asyncio.Semaphore(limit) for uid, limit in user_limits.items()
    }

    async def _run_one(
        job_id: uuid.UUID,
        user_id: uuid.UUID,
        acc_id: uuid.UUID | None,
        acc_busy: bool,
    ) -> None:
        if acc_busy:
            summary["deferred_account_busy"] += 1
            return
        sem = user_sems[user_id]
        summary["job_ids"].append(str(job_id))
        acc_lock = get_account_publish_lock(acc_id) if acc_id is not None else None
        try:
            if acc_lock is not None:
                async with acc_lock, sem, factory() as job_session:
                    res = await executor.execute_job(
                        job_session,
                        user_id=user_id,
                        job_id=job_id,
                        dry_run=False,
                    )
            else:
                async with sem, factory() as job_session:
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
            proxy_cli = executor._tunnel_proxy_client
            await finish_task(
                user_id,
                task_id=f"publish_{job_id}",
                kind="publish",
                label=f"Đăng bài #{str(job_id)[:8]}",
                status="error",
                detail=f"Lỗi bất ngờ khi chạy bài đăng: {exc}",
                tunnel_proxy_client=proxy_cli,
            )
            await log_activity(
                user_id,
                area="publish",
                level="ERROR",
                action_status="FAILED",
                message=f"Lỗi bất ngờ khi chạy bài đăng #{str(job_id)[:8]}: {exc}",
                job_id=job_id,
                session_factory=factory,
                tunnel_proxy_client=proxy_cli,
            )

    await asyncio.gather(
        *(_run_one(jid, uid, aid, busy) for jid, uid, aid, busy, _ in enriched)
    )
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
        render_recovered, preparing_mix_recovered, download_recovered = await call_recover_stale_background_jobs(
            session,
            stale_minutes=background_stale_minutes,
        )
    return {
        "publish_recovered": int(publish_recovered),
        "render_recovered": int(render_recovered),
        "preparing_mix_recovered": int(preparing_mix_recovered),
        "download_recovered": int(download_recovered),
    }


async def execute_publish_job(
    ctx: dict[str, Any],
    job_id: str,
    user_id: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Execute a specific publish job on-demand inside the ARQ worker process with strict per-account serial lock."""
    factory = _resolve_session_factory(ctx)
    executor = _resolve_worker_executor(ctx)
    uid = uuid.UUID(str(user_id))
    jid = uuid.UUID(str(job_id))
    try:
        acc_id, _, _ = await _inspect_job_account_and_running(factory, uid, jid)
        if acc_id is not None:
            async with get_account_publish_lock(acc_id), factory() as session:
                res = await executor.execute_job(
                    session,
                    user_id=uid,
                    job_id=jid,
                    dry_run=dry_run,
                )
        else:
            async with factory() as session:
                res = await executor.execute_job(
                    session,
                    user_id=uid,
                    job_id=jid,
                    dry_run=dry_run,
                )
    except Exception as exc:
        logger.exception("Worker execute_publish_job failed unexpectedly for job %s: %s", job_id, exc)
        proxy_cli = executor._tunnel_proxy_client
        await finish_task(
            uid,
            task_id=f"publish_{jid}",
            kind="publish",
            label=f"Đăng bài #{str(jid)[:8]}",
            status="error",
            detail=f"Lỗi bất ngờ khi thực thi bài đăng: {exc}",
            tunnel_proxy_client=proxy_cli,
        )
        await log_activity(
            uid,
            area="publish",
            level="ERROR",
            action_status="FAILED",
            message=f"Lỗi bất ngờ khi thực thi bài đăng #{str(jid)[:8]}: {exc}",
            job_id=jid,
            session_factory=factory,
            tunnel_proxy_client=proxy_cli,
        )
        raise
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
