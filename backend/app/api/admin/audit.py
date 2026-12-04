"""Admin Audit Logs Router (`/api/v3/admin/audit-logs`)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session
from app.core.deps import get_current_admin
from app.models.admin import AdminUser
from app.schemas.admin import AdminAuditLogsResponse
from app.services.admin.admin_audit_service import list_admin_audit_logs

router = APIRouter(prefix="/api/v3/admin", tags=["admin-audit"])


@router.get("/audit-logs", response_model=AdminAuditLogsResponse)
async def get_audit_logs(
    target_type: str = Query(default="", max_length=32),
    target_id: str = Query(default="", max_length=128),
    action: str = Query(default="", max_length=64),
    admin_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _admin: AdminUser = Depends(get_current_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminAuditLogsResponse:
    return await list_admin_audit_logs(
        session,
        target_type=target_type,
        target_id=target_id,
        action=action,
        admin_id=admin_id,
        limit=limit,
        offset=offset,
    )
