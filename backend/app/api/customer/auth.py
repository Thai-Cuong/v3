"""Thin customer authentication HTTP router (`/api/v3/auth/*`)."""

from __future__ import annotations

from fastapi import APIRouter, Cookie, Depends, Header, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session
from app.core.deps import get_current_customer
from app.core.security import REFRESH_COOKIE_NAME
from app.models.auth import User
from app.schemas.auth import (
    AuthTokenResponse,
    ChangePasswordRequest,
    ForgotPasswordRequest,
    LoginRequest,
    MeResponse,
    MessageResponse,
    RegisterRequest,
    RegisterResponse,
    ResendVerificationRequest,
    ResetPasswordRequest,
    VerifyEmailRequest,
    WsTicketResponse,
)
from app.services.auth.customer_auth_service import (
    client_ip as _client_ip,
)
from app.services.auth.customer_auth_service import (
    get_customer_me,
    issue_customer_ws_ticket,
    login_customer,
    logout_customer,
    refresh_customer_session,
)
from app.services.auth.password_service import (
    change_customer_password,
    forgot_customer_password,
    register_customer,
    resend_customer_verification,
    reset_customer_password,
    verify_customer_email,
)

router = APIRouter(prefix="/api/v3/auth", tags=["auth"])

__all__ = ["_client_ip", "get_current_user", "router"]


async def get_current_user(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_db_session),
) -> User:
    """Thin backward-compatible alias delegating strictly to SSOT `core.deps.get_current_customer`."""
    creds: HTTPAuthorizationCredentials | None = None
    if authorization and authorization.startswith("Bearer "):
        token = authorization[7:].strip()
        if token:
            creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
    return await get_current_customer(credentials=creds, session=session)


@router.post("/register", response_model=RegisterResponse, status_code=201)
async def register(
    payload: RegisterRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> RegisterResponse:
    return await register_customer(payload, request, session)


@router.post("/verify-email", response_model=MessageResponse)
async def verify_email(
    payload: VerifyEmailRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> MessageResponse:
    return await verify_customer_email(payload, request, session)


@router.post("/resend-verification", response_model=MessageResponse)
async def resend_verification(
    payload: ResendVerificationRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> MessageResponse:
    return await resend_customer_verification(payload, request, session)


@router.post("/login", response_model=AuthTokenResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db_session),
) -> AuthTokenResponse:
    return await login_customer(payload, request, response, session)


@router.post("/refresh", response_model=AuthTokenResponse)
async def refresh_session(
    request: Request,
    response: Response,
    svs_refresh: str | None = Cookie(default=None, alias=REFRESH_COOKIE_NAME),
    session: AsyncSession = Depends(get_db_session),
) -> AuthTokenResponse:
    return await refresh_customer_session(request, response, svs_refresh, session)


@router.post("/logout", response_model=MessageResponse)
async def logout(
    response: Response,
    authorization: str | None = Header(default=None),
    svs_refresh: str | None = Cookie(default=None, alias=REFRESH_COOKIE_NAME),
    session: AsyncSession = Depends(get_db_session),
) -> MessageResponse:
    return await logout_customer(response, authorization, svs_refresh, session)


@router.get("/me", response_model=MeResponse)
async def get_me(
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> MeResponse:
    return await get_customer_me(current_user, session)


@router.post("/change-password", response_model=MessageResponse)
async def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    authorization: str | None = Header(default=None),
    svs_refresh: str | None = Cookie(default=None, alias=REFRESH_COOKIE_NAME),
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> MessageResponse:
    return await change_customer_password(payload, request, authorization, svs_refresh, current_user, session)


@router.post("/forgot-password", response_model=MessageResponse)
async def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> MessageResponse:
    return await forgot_customer_password(payload, request, session)


@router.post("/reset-password", response_model=MessageResponse)
async def reset_password(
    payload: ResetPasswordRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db_session),
) -> MessageResponse:
    return await reset_customer_password(payload, request, response, session)


@router.post("/ws-ticket", response_model=WsTicketResponse)
async def issue_ws_ticket(
    current_user: User = Depends(get_current_customer),
) -> WsTicketResponse:
    return await issue_customer_ws_ticket(current_user)
