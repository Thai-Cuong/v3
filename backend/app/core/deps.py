"""FastAPI authentication and authorization dependencies (strict Customer vs Admin isolation)."""

from __future__ import annotations

import uuid

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import ADMIN_ROLE_SUPER, AUDIENCE_ADMIN, AUDIENCE_CUSTOMER
from app.core.database import get_db_session
from app.core.errors import AppError, ErrorCode
from app.core.quota import EffectivePlan, quota_guard
from app.core.security import decode_access_token
from app.core.security_guard import is_token_revoked
from app.models.admin import AdminUser
from app.models.auth import User

_bearer_scheme = HTTPBearer(auto_error=False)


async def _require_bearer_payload(
    credentials: HTTPAuthorizationCredentials | None,
    *,
    expected_audience: str,
) -> dict[str, object]:
    if credentials is None or not credentials.credentials:
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Vui lòng đăng nhập để tiếp tục.",
        )
    payload = decode_access_token(credentials.credentials, expected_audience=expected_audience)
    if await is_token_revoked(payload):
        raise AppError(
            status_code=401,
            code=ErrorCode.TOKEN_REVOKED,
            message="Phiên đăng nhập đã bị thu hồi, vui lòng đăng nhập lại.",
        )
    return payload


async def get_current_customer(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    session: AsyncSession = Depends(get_db_session),
) -> User:
    payload = await _require_bearer_payload(credentials, expected_audience=AUDIENCE_CUSTOMER)
    try:
        user_id = uuid.UUID(str(payload["sub"]))
    except (KeyError, ValueError) as exc:
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Token xác thực không hợp lệ.",
        ) from exc

    was_in_tx = session.in_transaction()
    user = await session.get(User, user_id)
    if not was_in_tx and session.in_transaction():
        await session.commit()
    if user is None:
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Tài khoản không tồn tại.",
        )
    if user.is_suspended:
        raise AppError(
            status_code=403,
            code=ErrorCode.ACCOUNT_SUSPENDED,
            message="Tài khoản đang bị tạm khóa. Vui lòng liên hệ quản trị viên.",
        )
    if not user.email_verified:
        raise AppError(
            status_code=403,
            code=ErrorCode.EMAIL_NOT_VERIFIED,
            message="Tài khoản chưa xác nhận email. Vui lòng nhập mã xác nhận để kích hoạt.",
        )
    return user


async def get_current_admin(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    session: AsyncSession = Depends(get_db_session),
) -> AdminUser:
    payload = await _require_bearer_payload(credentials, expected_audience=AUDIENCE_ADMIN)
    try:
        admin_id = uuid.UUID(str(payload["sub"]))
    except (KeyError, ValueError) as exc:
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Token quản trị không hợp lệ.",
        ) from exc

    was_in_tx = session.in_transaction()
    admin = await session.get(AdminUser, admin_id)
    if not was_in_tx and session.in_transaction():
        await session.commit()
    if admin is None or not admin.is_active:
        raise AppError(
            status_code=403,
            code=ErrorCode.ADMIN_REQUIRED,
            message="Tài khoản quản trị không tồn tại hoặc đã bị vô hiệu hóa.",
        )
    return admin


async def require_super_admin(
    admin: AdminUser = Depends(get_current_admin),
) -> AdminUser:
    if admin.role != ADMIN_ROLE_SUPER:
        raise AppError(
            status_code=403,
            code=ErrorCode.ADMIN_REQUIRED,
            message="Thao tác này yêu cầu quyền Super Admin.",
        )
    return admin


async def require_active_plan(
    user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> EffectivePlan:
    effective = await quota_guard.resolve_effective_plan(session, user)
    if effective.hard_expired:
        raise AppError(
            status_code=403,
            code=ErrorCode.PLAN_EXPIRED,
            message="Gói dịch vụ của bạn đã hết hạn sử dụng. Vui lòng liên hệ quản trị viên để gia hạn.",
            details={"plan_code": effective.plan_code, "plan_expired": True},
        )
    return effective
