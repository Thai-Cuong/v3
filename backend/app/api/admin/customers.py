"""Admin Customers Router (`/api/v3/admin/users/*`)."""

from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session
from app.core.deps import get_current_admin
from app.core.security_guard import resolve_client_ip
from app.models.admin import AdminUser
from app.schemas.admin import (
    AdminUpdateUserPlanRequest,
    AdminUpdateUserPlanResponse,
    AdminUsersListResponse,
    AdminUserWorkspaceResponse,
)
from app.services.admin.admin_users_service import (
    get_customer_workspace,
    list_users_overview,
    update_user_plan_and_status,
)

router = APIRouter(prefix="/api/v3/admin", tags=["admin-customers"])


@router.get("/users", response_model=AdminUsersListResponse)
async def list_users(
    search: str = Query(default="", max_length=120),
    usage_date: date | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminUser = Depends(get_current_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminUsersListResponse:
    return await list_users_overview(
        session,
        admin=admin,
        search=search,
        usage_date=usage_date,
        limit=limit,
        offset=offset,
    )


@router.patch("/users/{user_id}/plan", response_model=AdminUpdateUserPlanResponse)
async def update_user_plan(
    user_id: uuid.UUID,
    payload: AdminUpdateUserPlanRequest,
    request: Request,
    admin: AdminUser = Depends(get_current_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminUpdateUserPlanResponse:
    return await update_user_plan_and_status(
        session,
        request=request,
        admin=admin,
        user_id=user_id,
        payload=payload,
        ip=resolve_client_ip(request),
    )


@router.get("/users/{user_id}/workspace", response_model=AdminUserWorkspaceResponse)
async def get_user_workspace(
    user_id: uuid.UUID,
    admin: AdminUser = Depends(get_current_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminUserWorkspaceResponse:
    return await get_customer_workspace(session, admin=admin, user_id=user_id)
