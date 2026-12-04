"""ARQ Publishing Scheduler & Stale Job Recovery worker tasks (Phase 6 + Phase 2 fixes).

Calls PostgreSQL `SECURITY DEFINER` functions:
- `call_get_runnable_publish_jobs(session)` (returns `id, user_id, attempt_count`, skips suspended users)
- `call_recover_stale_running_publish_jobs(session)` (`CLAIMED` -> `RETRY_WAIT`; `UPLOAD_RECEIPTED`/`PUBLISH_SENT` -> `OUTCOME_UNKNOWN`)
- `call_recover_stale_background_jobs(session)` (`render_jobs`, `PREPARING_MIX`, and `download_jobs` -> `FAILED`)

All worker executions reuse pooled `ctx["tunnel_proxy_client"]`, enqueue with dynamic
`_job_id = f"pub:{job_id}:a{attempt_count}"`, and release `lease_token`/`lease_expires_at`
immediately whenever a picked job is deferred (`deferred_account_busy` or `deferred_user_concurrency`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Callable
from typing import Any

from arq.cron import CronJob, cron
from sqlalchemy import func, select, update

from app.core.database import (
    call_get_runnable_publish_jobs,
    call_recover_stale_background_jobs,
    call_recover_stale_running_publish_jobs,
    get_session_factory,
    with_tenant_tx,
)
from app.core.logging import bind_log_context, get_correlation_id
from app.models.publishing import PublishJob, UserSetting
from app.services.infra.activity_log import log_activity
from app.services.infra.task_tracker import enqueue_task, finish_task
from app.services.publishing.executor import PublishExecutor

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


async def _release_deferred_lease(factory: Any, user_id: uuid.UUID, job_id: uuid.UUID) -> None:
    """Release the 120s pick lease immediately when a job is deferred so the next tick can pick it."""
    async with factory() as session, with_tenant_tx(session, user_id):
        await session.execute(
            update(PublishJob)
            .where(
                PublishJob.id == job_id,
                PublishJob.user_id == user_id,
                PublishJob.status != "RUNNING",
            )
            .values(lease_token=None, lease_expires_at=None)
        )


def _resolve_session_factory(ctx: dict[str, Any]) -> Any:
    return ctx.get("session_factory") or get_session_factory()


def _resolve_worker_executor(ctx: dict[str, Any]) -> PublishExecutor:
    existing = ctx.get("publish_executor")
    if isinstance(existing, PublishExecutor):
        return existing
    return PublishExecutor(
        execution_mode="worker",
        session_factory=_resolve_session_factory(ctx),
        tunnel_proxy_client=ctx.get("tunnel_proxy_client"),
    )


async def run_publish_scheduler_tick(
    ctx: dict[str, Any],
    *,
    max_rows: int = 10,
) -> dict[str, Any]:
    """Claim due publish jobs across active tenants via `get_runnable_publish_jobs` and fan-out onto ARQ.

    When an ARQ Redis pool is available in `ctx["redis"]`, each picked job is enqueued
    independently via `enqueue_job("execute_publish_job", ..., _job_id=f"pub:{job_id}:a{attempt_count}")`
    so retries on `attempt_count + 1` are never blocked by ARQ's `keep_result` deduplication window.
    Deferred jobs immediately clear `lease_token` / `lease_expires_at`.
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

    user_limits: dict[uuid.UUID, int] = {}
    enriched: list[tuple[uuid.UUID, uuid.UUID, int, uuid.UUID | None, bool, int]] = []
    for item in runnable:
        job_id = item["id"]
        user_id = item["user_id"]
        attempt_count = int(item.get("attempt_count") or 0)
        if user_id not in user_limits:
            user_limits[user_id] = await _load_user_publish_max_concurrency(factory, user_id)
        acc_id, acc_busy, user_running = await _inspect_job_account_and_running(factory, user_id, job_id)
        enriched.append((job_id, user_id, attempt_count, acc_id, acc_busy, user_running))

    redis_pool = ctx.get("redis")
    enqueue_fn = getattr(redis_pool, "enqueue_job", None)
    if redis_pool is not None and callable(enqueue_fn):
        enqueued_accounts: set[uuid.UUID] = set()
        enqueued_per_user: dict[uuid.UUID, int] = {}
        for job_id, user_id, attempt_count, acc_id, acc_busy, user_running in enriched:
            if acc_id is not None and (acc_busy or acc_id in enqueued_accounts):
                await _release_deferred_lease(factory, user_id, job_id)
                summary["deferred_account_busy"] += 1
                continue
            limit = user_limits.get(user_id, 2)
            cur_user_active = user_running + enqueued_per_user.get(user_id, 0)
            if cur_user_active >= limit:
                await _release_deferred_lease(factory, user_id, job_id)
                summary["deferred_user_concurrency"] += 1
                continue

            summary["job_ids"].append(str(job_id))
            arq_job_id = f"pub:{job_id}:a{attempt_count}"
            try:
                enqueued = await enqueue_fn(
                    "execute_publish_job",
                    str(job_id),
                    str(user_id),
                    _job_id=arq_job_id,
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
                await _release_deferred_lease(factory, user_id, job_id)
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

    # Direct execution mode (unit tests / local worker without ARQ pool)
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
            await _release_deferred_lease(factory, user_id, job_id)
            summary["deferred_account_busy"] += 1
            return
        sem = user_sems[user_id]
        summary["job_ids"].append(str(job_id))
        acc_lock = get_account_publish_lock(acc_id) if acc_id is not None else None
        try:
            with bind_log_context(job_id=str(job_id)):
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
        *(_run_one(jid, uid, aid, busy) for jid, uid, _, aid, busy, _ in enriched)
    )
    return summary


async def run_stale_recovery_tick(
    ctx: dict[str, Any],
    *,
    publish_stale_minutes: int = 15,
    background_stale_minutes: int = 30,
) -> dict[str, int]:
    """Recover expired `RUNNING` publish leases and stuck `render_jobs` / `PREPARING_MIX` / `download_jobs`."""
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
    correlation_id: str | None = None,
) -> dict[str, Any]:
    """Execute a specific publish job inside the ARQ worker process with strict per-account serial lock."""
    factory = _resolve_session_factory(ctx)
    executor = _resolve_worker_executor(ctx)
    uid = uuid.UUID(str(user_id))
    jid = uuid.UUID(str(job_id))
    eff_cid = (correlation_id or get_correlation_id() or uuid.uuid4().hex[:16]).strip()[:64]

    with bind_log_context(correlation_id=eff_cid, job_id=str(jid)):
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
