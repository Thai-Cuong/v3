"""Admin Accounts Management Router (`/api/v3/admin/admins`) — strictly `super_admin` only."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session
from app.core.deps import require_super_admin
from app.core.security_guard import resolve_client_ip
from app.models.admin import AdminUser
from app.schemas.admin import (
    AdminCreateRequest,
    AdminListResponse,
    AdminProfile,
    AdminUpdateRequest,
)
from app.services.admin.admin_auth_service import (
    create_admin_account_via_api,
    list_admin_accounts,
    update_admin_account_via_api,
)

router = APIRouter(prefix="/api/v3/admin", tags=["admin-accounts"])


@router.get("/admins", response_model=AdminListResponse)
async def get_admins(
    _admin: AdminUser = Depends(require_super_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminListResponse:
    return await list_admin_accounts(session)


@router.post("/admins", response_model=AdminProfile, status_code=201)
async def create_admin(
    payload: AdminCreateRequest,
    request: Request,
    actor: AdminUser = Depends(require_super_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminProfile:
    return await create_admin_account_via_api(
        session,
        actor=actor,
        payload=payload,
        ip=resolve_client_ip(request),
    )


@router.patch("/admins/{admin_id}", response_model=AdminProfile)
async def update_admin(
    admin_id: uuid.UUID,
    payload: AdminUpdateRequest,
    request: Request,
    actor: AdminUser = Depends(require_super_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminProfile:
    return await update_admin_account_via_api(
        session,
        actor=actor,
        target_admin_id=admin_id,
        payload=payload,
        ip=resolve_client_ip(request),
    )
