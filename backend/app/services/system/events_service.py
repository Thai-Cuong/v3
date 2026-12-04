"""Activity events listing, summary, unified read-only tasks, and log pruning service."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.models.auth import User
from app.models.publishing import ActivityEvent
from app.schemas.system import (
    ActiveTasksSummary,
    ActivityEventItem,
    ClearFinishedTasksResponse,
    EventsListResponse,
    EventsSummaryResponse,
    LiveTaskItem,
    PruneLogsResponse,
    TaskProgressItem,
    TasksListResponse,
)
from app.services.infra.activity_log import log_activity
from app.services.infra.task_tracker import build_unified_tasks_for_user, clear_finished_tasks
from app.services.system.search_service import escape_like


async def list_customer_events(
    current_user: User,
    session: AsyncSession,
    *,
    page: int = 1,
    page_size: int = 50,
    level: str | None = None,
    area: str | None = None,
    search: str | None = None,
    days: int | None = None,
) -> EventsListResponse:
    conditions = ["user_id = :uid"]
    params: dict[str, Any] = {
        "uid": current_user.id,
        "limit": page_size,
        "offset": (page - 1) * page_size,
    }

    norm_level = (level or "").strip().upper()
    if norm_level and norm_level != "ALL":
        conditions.append("UPPER(level) = :level")
        params["level"] = norm_level

    norm_area = (area or "").strip().lower()
    if norm_area and norm_area != "all":
        conditions.append("LOWER(COALESCE(NULLIF(area, ''), 'system')) = :area")
        params["area"] = norm_area

    if days is not None:
        cutoff = datetime.now(UTC) - timedelta(days=days)
        conditions.append("created_at >= :cutoff")
        params["cutoff"] = cutoff

    norm_search = (search or "").strip()
    if norm_search:
        params["pat"] = f"%{escape_like(norm_search)}%"
        conditions.append(
            "(unaccent_vi(message) LIKE unaccent_vi(:pat) ESCAPE '\\' "
            "OR unaccent_vi(account_name) LIKE unaccent_vi(:pat) ESCAPE '\\' "
            "OR unaccent_vi(action_status) LIKE unaccent_vi(:pat) ESCAPE '\\' "
            "OR video_id ILIKE :pat ESCAPE '\\' "
            "OR CAST(job_id AS TEXT) ILIKE :pat ESCAPE '\\' "
            "OR CAST(response_code AS TEXT) ILIKE :pat ESCAPE '\\')"
        )

    where_sql = " AND ".join(conditions)

    async with with_tenant_tx(session, current_user.id):
        total = int(
            (await session.execute(text(f"SELECT COUNT(*) FROM activity_events WHERE {where_sql}"), params)).scalar_one()
            or 0
        )
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT id, level, area, action_status, message, account_name,
                           video_id, job_id, response_code, created_at
                    FROM activity_events
                    WHERE {where_sql}
                    ORDER BY created_at DESC, id DESC
                    LIMIT :limit OFFSET :offset
                    """
                ),
                params,
            )
        ).mappings().all()

    return EventsListResponse(
        items=[
            ActivityEventItem(
                id=int(r["id"]),
                level=str(r["level"]),
                area=str(r["area"] or "system"),
                action_status=str(r["action_status"]),
                message=str(r["message"]),
                account_name=str(r["account_name"] or ""),
                video_id=str(r["video_id"] or ""),
                job_id=r["job_id"],
                response_code=r["response_code"],
                created_at=r["created_at"],
            )
            for r in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


async def get_customer_events_summary(
    current_user: User,
    session: AsyncSession,
    *,
    days: int | None = None,
    auto_prepare_mgr: Any | None = None,
) -> EventsSummaryResponse:
    now = datetime.now(UTC)
    ev_params: dict[str, Any] = {"uid": current_user.id}
    date_clause = ""
    if days is not None:
        ev_params["cutoff"] = now - timedelta(days=days)
        date_clause = " AND created_at >= :cutoff"

    async with with_tenant_tx(session, current_user.id):
        level_rows = (
            await session.execute(
                text(
                    f"""
                    SELECT UPPER(level) AS lvl, COUNT(*) AS cnt
                    FROM activity_events
                    WHERE user_id = :uid{date_clause}
                    GROUP BY UPPER(level)
                    """
                ),
                ev_params,
            )
        ).mappings().all()

        area_rows = (
            await session.execute(
                text(
                    f"""
                    SELECT LOWER(COALESCE(NULLIF(area, ''), 'system')) AS ar, COUNT(*) AS cnt
                    FROM activity_events
                    WHERE user_id = :uid{date_clause}
                    GROUP BY LOWER(COALESCE(NULLIF(area, ''), 'system'))
                    """
                ),
                ev_params,
            )
        ).mappings().all()

    all_tasks, counts = await build_unified_tasks_for_user(
        session,
        current_user.id,
        auto_prepare_mgr=auto_prepare_mgr,
    )

    live_tasks: list[LiveTaskItem] = []
    for t in all_tasks:
        st_val = str(t["status"])
        if st_val not in ("queued", "running"):
            continue
        try:
            upd_dt = datetime.fromisoformat(str(t["updated_at"]))
        except ValueError:
            upd_dt = now
        live_tasks.append(
            LiveTaskItem(
                id=str(t["id"]),
                kind=t["kind"],
                label=str(t["label"]),
                detail=str(t["detail"]),
                status="queued" if st_val == "queued" else "running",
                progress=int(t["progress"]),
                updated_at=upd_dt,
            )
        )

    level_counts: dict[str, int] = {"ALL": 0, "INFO": 0, "SUCCESS": 0, "WARNING": 0, "ERROR": 0}
    total = 0
    for r in level_rows:
        lvl = str(r["lvl"])
        cnt = int(r["cnt"])
        level_counts[lvl] = cnt
        total += cnt
    level_counts["ALL"] = total

    area_counts: dict[str, int] = {
        "all": total,
        "publish": 0,
        "download": 0,
        "mix": 0,
        "matching": 0,
        "tiktok": 0,
        "account": 0,
        "auth": 0,
        "system": 0,
    }
    for r in area_rows:
        ar = str(r["ar"])
        area_counts[ar] = int(r["cnt"])

    extra_ap_running = sum(1 for t in live_tasks if t.kind == "pipeline" and t.status == "running")

    return EventsSummaryResponse(
        total=total,
        area_counts=area_counts,
        level_counts=level_counts,
        active_tasks=ActiveTasksSummary(
            downloads_active=counts["downloads_active"],
            downloads_queued=counts["downloads_queued"],
            downloads_running=counts["downloads_running"],
            mix_active=counts["mix_active"],
            mix_queued=counts["mix_queued"],
            mix_running=counts["mix_running"],
            publish_running=counts["publish_running"],
            publish_queued=counts["publish_queued"],
            publish_scheduled=counts["publish_scheduled"],
            total_running=counts["total_running"] + extra_ap_running,
            total_queued=counts["total_queued"],
            live_tasks=live_tasks[:40],
        ),
    )


async def list_customer_tasks(
    current_user: User,
    session: AsyncSession,
    *,
    auto_prepare_mgr: Any | None = None,
) -> TasksListResponse:
    """Strictly read-only unified endpoint for the 3-tab Progress Dialog (never mutates DB)."""
    now = datetime.now(UTC)
    all_tasks, _counts = await build_unified_tasks_for_user(
        session,
        current_user.id,
        auto_prepare_mgr=auto_prepare_mgr,
    )
    items: list[TaskProgressItem] = []
    for t in all_tasks:
        try:
            upd_dt = datetime.fromisoformat(str(t["updated_at"]))
        except ValueError:
            upd_dt = now
        items.append(
            TaskProgressItem(
                id=str(t["id"]),
                kind=t["kind"],
                label=str(t["label"]),
                detail=str(t["detail"]),
                status=t["status"],
                progress=int(t["progress"]),
                updated_at=upd_dt,
                updated_ms=int(t["updated_ms"]),
            )
        )
    return TasksListResponse(
        items=items,
        queued_count=sum(1 for i in items if i.status == "queued"),
        running_count=sum(1 for i in items if i.status == "running"),
        finished_count=sum(1 for i in items if i.status in ("done", "error")),
        error_count=sum(1 for i in items if i.status == "error"),
    )


async def clear_customer_finished_tasks(
    current_user: User,
    *,
    realtime_hub: Any | None = None,
) -> ClearFinishedTasksResponse:
    cleared = await clear_finished_tasks(current_user.id, realtime=realtime_hub)
    return ClearFinishedTasksResponse(ok=True, cleared_count=cleared)


async def prune_customer_logs(
    current_user: User,
    session: AsyncSession,
    *,
    days: int = 30,
    realtime_hub: Any | None = None,
) -> PruneLogsResponse:
    cutoff = datetime.now(UTC) - timedelta(days=days)
    async with with_tenant_tx(session, current_user.id):
        deleted_ids = (
            await session.execute(
                delete(ActivityEvent)
                .where(
                    ActivityEvent.user_id == current_user.id,
                    ActivityEvent.created_at < cutoff,
                )
                .returning(ActivityEvent.id)
            )
        ).all()
        deleted_count = len(deleted_ids)

    if session.in_transaction():
        await session.commit()

    if deleted_count > 0:
        await log_activity(
            current_user.id,
            area="system",
            level="INFO",
            action_status="PRUNED",
            message=f"Đã xóa {deleted_count} dòng nhật ký cũ hơn {days} ngày.",
            realtime=realtime_hub,
        )

    return PruneLogsResponse(ok=True, days=days, deleted_count=deleted_count)
