"""Thin router for Customer Dashboard & Command Search."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session
from app.core.deps import get_current_customer
from app.models.auth import User
from app.schemas.system import CommandSearchResponse, DashboardResponse
from app.services.system.dashboard_service import build_customer_dashboard
from app.services.system.search_service import run_command_search

router = APIRouter(prefix="/api/v3", tags=["system"])


@router.get("/dashboard", response_model=DashboardResponse)
async def get_dashboard(
    request: Request,
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> DashboardResponse:
    return await build_customer_dashboard(
        current_user,
        session,
        tunnel_hub=getattr(request.app.state, "tunnel_hub", None),
    )


@router.get("/command-search", response_model=CommandSearchResponse)
async def command_search(
    q: str = Query(default="", max_length=120),
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> CommandSearchResponse:
    return await run_command_search(q, current_user, session)
