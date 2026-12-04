"""Admin Usage Analytics & System Health Router (`/api/v3/admin/usage`, `/system/health`)."""

from __future__ import annotations

import uuid
from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session
from app.core.deps import get_current_admin
from app.models.admin import AdminUser
from app.schemas.admin import AdminSystemHealthResponse, AdminUsageSummaryResponse
from app.services.admin.admin_shopee_analytics_service import (
    get_system_health,
    get_usage_summary,
)

router = APIRouter(prefix="/api/v3/admin", tags=["admin-analytics"])


@router.get("/usage", response_model=AdminUsageSummaryResponse)
async def get_usage(
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    user_id: uuid.UUID | None = Query(default=None),
    admin: AdminUser = Depends(get_current_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminUsageSummaryResponse:
    return await get_usage_summary(
        session,
        admin=admin,
        date_from=date_from,
        date_to=date_to,
        user_id=user_id,
    )


@router.get("/system/health", response_model=AdminSystemHealthResponse)
async def system_health(
    _admin: AdminUser = Depends(get_current_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminSystemHealthResponse:
    return await get_system_health(session)
