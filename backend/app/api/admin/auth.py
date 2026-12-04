"""Admin Auth Router (`/api/v3/admin/auth/*`) — cookie `svs_admin_refresh` + JWT `aud='admin'`."""

from __future__ import annotations

from fastapi import APIRouter, Cookie, Depends, Header, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.constants import ADMIN_REFRESH_COOKIE_NAME
from app.core.database import get_db_session
from app.core.deps import get_current_admin
from app.core.errors import AppError
from app.core.security import clear_admin_refresh_cookie, set_admin_refresh_cookie
from app.core.security_guard import resolve_client_ip
from app.models.admin import AdminUser
from app.schemas.admin import (
    AdminChangePasswordRequest,
    AdminLoginRequest,
    AdminMeResponse,
    AdminProfile,
    AdminTokenResponse,
)
from app.schemas.auth import MessageResponse
from app.services.admin.admin_auth_service import (
    admin_change_password,
    admin_login,
    admin_logout,
    admin_refresh_session,
)

router = APIRouter(prefix="/api/v3/admin/auth", tags=["admin-auth"])


@router.post("/login", response_model=AdminTokenResponse)
async def login(
    payload: AdminLoginRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db_session),
) -> AdminTokenResponse:
    settings = get_settings()
    token_res, raw_refresh = await admin_login(
        session,
        email=str(payload.email),
        password=payload.password,
        ip=resolve_client_ip(request, settings),
        user_agent=request.headers.get("User-Agent", ""),
    )
    set_admin_refresh_cookie(response, raw_refresh, settings)
    return token_res


@router.post("/refresh", response_model=AdminTokenResponse)
async def refresh(
    request: Request,
    response: Response,
    svs_admin_refresh: str | None = Cookie(default=None, alias=ADMIN_REFRESH_COOKIE_NAME),
    session: AsyncSession = Depends(get_db_session),
) -> AdminTokenResponse:
    settings = get_settings()
    try:
        token_res, new_raw_refresh = await admin_refresh_session(
            session,
            raw_refresh_cookie=svs_admin_refresh,
            ip=resolve_client_ip(request, settings),
            user_agent=request.headers.get("User-Agent", ""),
        )
    except AppError as exc:
        if exc.status_code in (401, 403):
            exc.clear_cookies.append((ADMIN_REFRESH_COOKIE_NAME, "/api/v3/admin/auth"))
        raise
    if new_raw_refresh is not None:
        set_admin_refresh_cookie(response, new_raw_refresh, settings)
    return token_res


@router.post("/logout", response_model=MessageResponse)
async def logout(
    response: Response,
    authorization: str | None = Header(default=None),
    svs_admin_refresh: str | None = Cookie(default=None, alias=ADMIN_REFRESH_COOKIE_NAME),
    session: AsyncSession = Depends(get_db_session),
) -> MessageResponse:
    settings = get_settings()
    await admin_logout(session, authorization=authorization, raw_refresh_cookie=svs_admin_refresh)
    clear_admin_refresh_cookie(response, settings)
    return MessageResponse(ok=True, message="Đã đăng xuất khỏi cổng quản trị.")


@router.get("/me", response_model=AdminMeResponse)
async def me(admin: AdminUser = Depends(get_current_admin)) -> AdminMeResponse:
    return AdminMeResponse(admin=AdminProfile.model_validate(admin))


@router.post("/change-password", response_model=MessageResponse)
async def change_password(
    payload: AdminChangePasswordRequest,
    request: Request,
    response: Response,
    admin: AdminUser = Depends(get_current_admin),
    session: AsyncSession = Depends(get_db_session),
) -> MessageResponse:
    settings = get_settings()
    await admin_change_password(
        session,
        admin=admin,
        current_password=payload.current_password,
        new_password=payload.new_password,
        ip=resolve_client_ip(request, settings),
    )
    clear_admin_refresh_cookie(response, settings)
    return MessageResponse(ok=True, message="Đổi mật khẩu quản trị thành công. Vui lòng đăng nhập lại.")
