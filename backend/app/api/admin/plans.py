"""Admin Plans Router (`/api/v3/admin/plans/*`) — write operations strictly require `super_admin`."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session
from app.core.deps import get_current_admin, require_super_admin
from app.core.security_guard import resolve_client_ip
from app.models.admin import AdminUser
from app.schemas.admin import (
    AdminCreatePlanRequest,
    AdminDeletePlanResponse,
    AdminPlansListResponse,
    AdminUpdatePlanRequest,
    PlanResponse,
)
from app.services.admin.admin_plans_service import (
    create_plan,
    delete_plan,
    list_plans,
    update_plan,
)

router = APIRouter(prefix="/api/v3/admin", tags=["admin-plans"])


@router.get("/plans", response_model=AdminPlansListResponse)
async def get_plans(
    _admin: AdminUser = Depends(get_current_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminPlansListResponse:
    return await list_plans(session)


@router.post("/plans", response_model=PlanResponse, status_code=201)
async def create_plan_endpoint(
    payload: AdminCreatePlanRequest,
    request: Request,
    admin: AdminUser = Depends(require_super_admin),
    session: AsyncSession = Depends(get_db_session),
) -> PlanResponse:
    return await create_plan(session, admin=admin, payload=payload, ip=resolve_client_ip(request))


@router.patch("/plans/{code}", response_model=PlanResponse)
async def update_plan_endpoint(
    code: str,
    payload: AdminUpdatePlanRequest,
    request: Request,
    admin: AdminUser = Depends(require_super_admin),
    session: AsyncSession = Depends(get_db_session),
) -> PlanResponse:
    return await update_plan(
        session,
        admin=admin,
        code=code,
        payload=payload,
        ip=resolve_client_ip(request),
    )


@router.delete("/plans/{code}", response_model=AdminDeletePlanResponse)
async def delete_plan_endpoint(
    code: str,
    request: Request,
    reason: str = Query(default="", max_length=500),
    admin: AdminUser = Depends(require_super_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminDeletePlanResponse:
    return await delete_plan(
        session,
        admin=admin,
        code=code,
        reason=reason,
        ip=resolve_client_ip(request),
    )
