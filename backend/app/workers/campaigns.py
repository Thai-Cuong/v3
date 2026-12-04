"""ARQ Daily Campaign Auto-Scheduler (every 15 minutes, VN time, idempotent via `last_scheduled_date` + Redis lock)."""

from __future__ import annotations

import logging
import secrets
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any

from arq.cron import CronJob, cron

from app.core.config import get_settings
from app.core.database import (
    call_get_due_publish_campaigns,
    get_session_factory,
    with_tenant_tx,
)
from app.core.logging import bind_log_context
from app.core.quota import quota_guard, vn_today
from app.core.redis_client import get_redis_queue
from app.models.auth import User
from app.models.publishing import PublishCampaign
from app.services.infra.activity_log import log_activity
from app.services.publishing.campaign_scheduler import schedule_single_campaign_tx
from app.services.publishing.slot_planner import load_publish_settings

logger = logging.getLogger(__name__)

EVERY_15_MINUTES: set[int] = {0, 15, 30, 45}
CAMPAIGN_LOCK_TTL_SEC = 120

_RELEASE_LOCK_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


def _campaign_lock_key(user_id: uuid.UUID, campaign_id: uuid.UUID, target_day: date) -> str:
    return get_settings().prefixed_key(f"lock:campaign_sched:{user_id}:{campaign_id}:{target_day.isoformat()}")


async def _release_lock(redis_client: Any, lock_key: str, lock_owner: str) -> None:
    try:
        if hasattr(redis_client, "eval"):
            await redis_client.eval(_RELEASE_LOCK_LUA, 1, lock_key, lock_owner)
        else:
            cur = await redis_client.get(lock_key)
            if isinstance(cur, bytes):
                cur = cur.decode("utf-8", errors="ignore")
            if cur == lock_owner:
                await redis_client.delete(lock_key)
    except Exception as exc:
        logger.warning("Failed to release campaign lock %s: %s", lock_key, exc)


async def run_daily_campaigns_tick(
    ctx: dict[str, Any],
    *,
    target_date: date | None = None,
) -> dict[str, Any]:
    """Schedule all enabled `publish_campaigns` that have not yet been scheduled for `target_date` (VN TZ)."""
    factory = ctx.get("session_factory") or get_session_factory()
    redis_client = ctx.get("redis_queue") or get_redis_queue()
    today = target_date or vn_today()

    async with factory() as session, session.begin():
        due_rows = await call_get_due_publish_campaigns(session, today)

    summary: dict[str, Any] = {
        "target_date": today.isoformat(),
        "due_found": len(due_rows),
        "processed": 0,
        "jobs_created": 0,
        "skipped_locked": 0,
        "skipped_suspended": 0,
        "skipped_expired": 0,
        "skipped_already_scheduled": 0,
        "errors": [],
    }

    for item in due_rows:
        user_id: uuid.UUID = item["user_id"]
        campaign_id: uuid.UUID = item["campaign_id"]
        lock_key = _campaign_lock_key(user_id, campaign_id, today)
        lock_owner = secrets.token_hex(16)

        acquired = await redis_client.set(lock_key, lock_owner, nx=True, ex=CAMPAIGN_LOCK_TTL_SEC)
        if not acquired:
            summary["skipped_locked"] += 1
            continue

        with bind_log_context(job_id=f"camp:{campaign_id}"):
            try:
                async with factory() as session:
                    user = await session.get(User, user_id)
                    if user is None or user.is_suspended:
                        summary["skipped_suspended"] += 1
                        continue
                    effective_plan = await quota_guard.resolve_effective_plan(session, user)
                    if effective_plan.hard_expired:
                        summary["skipped_expired"] += 1
                        continue
                    if session.in_transaction():
                        await session.commit()

                    created_count = 0
                    camp_name = ""
                    async with with_tenant_tx(session, user_id):
                        camp = await session.get(PublishCampaign, campaign_id)
                        if camp is None or not camp.enabled:
                            summary["skipped_already_scheduled"] += 1
                            continue
                        if camp.last_scheduled_date is not None and camp.last_scheduled_date >= today:
                            summary["skipped_already_scheduled"] += 1
                            continue

                        camp_name = camp.name
                        settings_map = await load_publish_settings(session, user_id)
                        sched_res = await schedule_single_campaign_tx(
                            session,
                            user=user,
                            effective_plan=effective_plan,
                            campaign=camp,
                            target_day=today,
                            max_count=None,
                            settings_map=settings_map,
                            raise_on_quota_full=False,
                        )
                        camp.last_scheduled_date = today
                        camp.updated_at = datetime.now(UTC)
                        await session.flush()
                        created_count = int(sched_res.created_count)

                summary["processed"] += 1
                summary["jobs_created"] += created_count
                if created_count > 0:
                    await log_activity(
                        user_id,
                        area="publish",
                        level="SUCCESS",
                        action_status="SCHEDULED",
                        message=(
                            f"Tự động lên lịch chiến dịch '{camp_name}' ngày {today.isoformat()}: "
                            f"tạo mới {created_count} bài đăng."
                        ),
                        session_factory=factory,
                        tunnel_proxy_client=ctx.get("tunnel_proxy_client"),
                    )
            except Exception as exc:
                logger.exception("Daily campaign tick failed for campaign=%s user=%s: %s", campaign_id, user_id, exc)
                summary["errors"].append({"campaign_id": str(campaign_id), "error": str(exc)})
            finally:
                await _release_lock(redis_client, lock_key, lock_owner)

    return summary


CAMPAIGN_FUNCTIONS: list[Callable[..., Any]] = [
    run_daily_campaigns_tick,
]

CAMPAIGN_CRON_JOBS: list[CronJob] = [
    cron(run_daily_campaigns_tick, minute=EVERY_15_MINUTES, unique=True),
]
