"""Thin router for Customer Events, Read-Only Tasks, and Log Pruning."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session
from app.core.deps import get_current_customer
from app.models.auth import User
from app.schemas.system import (
    ClearFinishedTasksResponse,
    EventsListResponse,
    EventsSummaryResponse,
    PruneLogsResponse,
    TasksListResponse,
)
from app.services.system.events_service import (
    clear_customer_finished_tasks,
    get_customer_events_summary,
    list_customer_events,
    list_customer_tasks,
    prune_customer_logs,
)

router = APIRouter(prefix="/api/v3", tags=["system"])


@router.get("/events", response_model=EventsListResponse)
async def list_events(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    level: str | None = Query(default=None, max_length=32),
    area: str | None = Query(default=None, max_length=64),
    search: str | None = Query(default=None, max_length=200),
    days: int | None = Query(default=None, ge=1, le=365),
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> EventsListResponse:
    return await list_customer_events(
        current_user,
        session,
        page=page,
        page_size=page_size,
        level=level,
        area=area,
        search=search,
        days=days,
    )


@router.get("/events/summary", response_model=EventsSummaryResponse)
async def get_events_summary(
    request: Request,
    days: int | None = Query(default=None, ge=1, le=365),
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> EventsSummaryResponse:
    return await get_customer_events_summary(
        current_user,
        session,
        days=days,
        auto_prepare_mgr=getattr(request.app.state, "auto_prepare_manager", None),
    )


@router.get("/tasks", response_model=TasksListResponse)
async def list_tasks_endpoint(
    request: Request,
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> TasksListResponse:
    return await list_customer_tasks(
        current_user,
        session,
        auto_prepare_mgr=getattr(request.app.state, "auto_prepare_manager", None),
    )


@router.delete("/tasks/finished", response_model=ClearFinishedTasksResponse)
async def clear_finished_tasks_endpoint(
    request: Request,
    current_user: User = Depends(get_current_customer),
) -> ClearFinishedTasksResponse:
    return await clear_customer_finished_tasks(
        current_user,
        realtime_hub=getattr(request.app.state, "realtime_hub", None),
    )


@router.post("/system/prune-logs", response_model=PruneLogsResponse)
async def prune_logs(
    request: Request,
    days: int = Query(default=30, ge=1, le=365),
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> PruneLogsResponse:
    return await prune_customer_logs(
        current_user,
        session,
        days=days,
        realtime_hub=getattr(request.app.state, "realtime_hub", None),
    )
