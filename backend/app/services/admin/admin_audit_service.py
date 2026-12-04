"""Append-only Admin Audit Log service (INSERT + SELECT only via svs_app)."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.admin import AdminAuditLog, AdminUser
from app.schemas.admin import AdminAuditLogRow, AdminAuditLogsResponse


def record_admin_audit(
    session: AsyncSession,
    *,
    admin_id: uuid.UUID | None,
    action: str,
    target_type: str,
    target_id: str,
    before_json: dict[str, Any] | None = None,
    after_json: dict[str, Any] | None = None,
    reason: str = "",
    ip_address: str = "",
) -> AdminAuditLog:
    """Attach an immutable AdminAuditLog row to the current DB transaction (flushed on commit)."""
    entry = AdminAuditLog(
        admin_id=admin_id,
        action=action.strip(),
        target_type=target_type.strip(),
        target_id=str(target_id)[:128],
        before_json=before_json,
        after_json=after_json,
        reason=(reason or "").strip()[:500],
        ip_address=(ip_address or "").strip()[:64],
    )
    session.add(entry)
    return entry


async def list_admin_audit_logs(
    session: AsyncSession,
    *,
    target_type: str = "",
    target_id: str = "",
    action: str = "",
    admin_id: uuid.UUID | None = None,
    limit: int = 50,
    offset: int = 0,
) -> AdminAuditLogsResponse:
    base_stmt = select(AdminAuditLog, AdminUser.email.label("admin_email")).outerjoin(
        AdminUser, AdminUser.id == AdminAuditLog.admin_id
    )
    count_stmt = select(func.count(AdminAuditLog.id))

    if target_type.strip():
        cond = AdminAuditLog.target_type == target_type.strip()
        base_stmt = base_stmt.where(cond)
        count_stmt = count_stmt.where(cond)
    if target_id.strip():
        cond = AdminAuditLog.target_id == target_id.strip()
        base_stmt = base_stmt.where(cond)
        count_stmt = count_stmt.where(cond)
    if action.strip():
        cond = AdminAuditLog.action.ilike(f"%{action.strip()}%")
        base_stmt = base_stmt.where(cond)
        count_stmt = count_stmt.where(cond)
    if admin_id is not None:
        cond = AdminAuditLog.admin_id == admin_id
        base_stmt = base_stmt.where(cond)
        count_stmt = count_stmt.where(cond)

    total = int((await session.execute(count_stmt)).scalar_one() or 0)
    rows = (
        await session.execute(
            base_stmt.order_by(AdminAuditLog.created_at.desc(), AdminAuditLog.id.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()

    items = [
        AdminAuditLogRow(
            id=int(log.id),
            admin_id=log.admin_id,
            admin_email=admin_email,
            action=log.action,
            target_type=log.target_type,
            target_id=log.target_id,
            before_json=log.before_json,
            after_json=log.after_json,
            reason=log.reason,
            ip_address=log.ip_address,
            created_at=log.created_at,
        )
        for log, admin_email in rows
    ]
    return AdminAuditLogsResponse(items=items, total=total, limit=limit, offset=offset)
