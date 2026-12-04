"""Customer registration, email verification, and password change/reset service."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import Request, Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.constants import AUDIENCE_CUSTOMER
from app.core.database import with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import extract_plan_duration_days
from app.core.redis_client import enforce_rate_limit
from app.core.security import (
    clear_refresh_cookie,
    decode_access_token,
    hash_password_async,
    normalize_email,
    sha256_hex,
    verify_password_async,
)
from app.core.security_guard import revoke_all_user_tokens, revoke_jti
from app.models.auth import Plan, User, UserSession
from app.schemas.auth import (
    ChangePasswordRequest,
    ForgotPasswordRequest,
    MessageResponse,
    RegisterRequest,
    RegisterResponse,
    ResendVerificationRequest,
    ResetPasswordRequest,
    VerifyEmailRequest,
)
from app.services.auth.customer_auth_service import client_ip, disconnect_user_ws
from app.services.auth.otp_service import (
    clear_otp_verify_rate_limit,
    issue_email_otp,
    verify_and_consume_otp,
)
from app.services.infra.activity_log import log_activity


async def register_customer(
    payload: RegisterRequest,
    request: Request,
    session: AsyncSession,
) -> RegisterResponse:
    settings = get_settings()
    ip = client_ip(request)
    await enforce_rate_limit(
        key=f"register:ip:{ip}",
        limit=5,
        window_seconds=3600,
        message="Bạn đã gửi quá nhiều yêu cầu trong 1 giờ. Vui lòng thử lại sau.",
        settings=settings,
    )

    email = normalize_email(str(payload.email))
    existing = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if existing is not None:
        raise AppError(
            status_code=409,
            code=ErrorCode.CONFLICT,
            message="Email này đã được đăng ký. Vui lòng đăng nhập hoặc dùng email khác.",
        )

    free_plan = await session.get(Plan, "free")
    default_days = (
        extract_plan_duration_days(
            getattr(free_plan, "fair_use_json", None),
            column_value=getattr(free_plan, "duration_days", None),
        )
        if free_plan is not None
        else None
    )
    now_reg = datetime.now(UTC)
    default_expires_at = (
        now_reg + timedelta(days=default_days)
        if default_days is not None and default_days > 0
        else None
    )

    user = User(
        email=email,
        password_hash=await hash_password_async(payload.password),
        name=payload.name.strip(),
        email_verified=False,
        plan_code="free",
        plan_expires_at=default_expires_at,
    )
    session.add(user)
    await session.flush()
    await issue_email_otp(session, user=user, purpose="verify_email", settings=settings)
    await session.commit()

    return RegisterResponse(
        user_id=user.id,
        email=user.email,
        email_verified=user.email_verified,
        plan_code=user.plan_code,
        message="Đăng ký thành công. Mã xác nhận đã được gửi đến email của bạn.",
    )


async def verify_customer_email(
    payload: VerifyEmailRequest,
    request: Request,
    session: AsyncSession,
) -> MessageResponse:
    settings = get_settings()
    email = normalize_email(str(payload.email))
    ip = client_ip(request)
    await enforce_rate_limit(
        key=f"verify_email:{email}:{ip}",
        limit=5,
        window_seconds=900,
        message="Bạn đã thử quá nhiều lần. Vui lòng yêu cầu mã mới hoặc thử lại sau 15 phút.",
        settings=settings,
    )

    user = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is None:
        raise AppError(
            status_code=400,
            code=ErrorCode.INVALID_TOKEN,
            message="Mã xác nhận không đúng hoặc đã hết hạn. Vui lòng yêu cầu mã mới.",
        )
    if user.email_verified:
        return MessageResponse(ok=True, message="Email đã được xác nhận trước đó. Bạn có thể đăng nhập ngay.")

    await verify_and_consume_otp(
        session,
        user=user,
        purpose="verify_email",
        code=payload.code,
        settings=settings,
        lock_message="Nhập sai mã xác nhận email quá 5 lần — mã OTP đã bị hủy.",
    )

    now = datetime.now(UTC)
    user.email_verified = True
    user.email_verified_at = now
    user.updated_at = now
    await session.commit()
    await log_activity(
        user.id,
        area="auth",
        level="SUCCESS",
        action_status="EMAIL_VERIFIED",
        message="Đã xác nhận địa chỉ email tài khoản thành công.",
    )
    return MessageResponse(ok=True, message="Xác nhận email thành công. Bạn có thể đăng nhập ngay.")


async def resend_customer_verification(
    payload: ResendVerificationRequest,
    request: Request,
    session: AsyncSession,
) -> MessageResponse:
    settings = get_settings()
    email = normalize_email(str(payload.email))
    ip = client_ip(request)

    await enforce_rate_limit(
        key=f"resend_verify:ip:{ip}",
        limit=10,
        window_seconds=3600,
        message="Bạn đã gửi quá nhiều yêu cầu trong 1 giờ. Vui lòng thử lại sau.",
        settings=settings,
    )
    await enforce_rate_limit(
        key=f"resend_verify:email:{email}",
        limit=1,
        window_seconds=60,
        message="Vui lòng đợi 60 giây trước khi gửi lại mã xác nhận.",
        settings=settings,
    )

    generic_msg = "Mã xác nhận đã được gửi nếu email hợp lệ và chưa xác nhận trong hệ thống."
    user = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is None or user.is_suspended or user.email_verified:
        return MessageResponse(ok=True, message=generic_msg)

    await issue_email_otp(session, user=user, purpose="verify_email", settings=settings)
    await session.commit()
    await clear_otp_verify_rate_limit("verify_email", email, ip, settings)
    return MessageResponse(ok=True, message=generic_msg)


async def change_customer_password(
    payload: ChangePasswordRequest,
    request: Request,
    authorization: str | None,
    svs_refresh: str | None,
    current_user: User,
    session: AsyncSession,
) -> MessageResponse:
    settings = get_settings()
    if not await verify_password_async(current_user.password_hash, payload.current_password):
        raise AppError(
            status_code=400,
            code=ErrorCode.INVALID_CREDENTIALS,
            message="Mật khẩu hiện tại không đúng.",
        )
    if payload.new_password == payload.current_password:
        raise AppError(
            status_code=400,
            code=ErrorCode.BAD_REQUEST,
            message="Mật khẩu mới phải khác mật khẩu hiện tại.",
        )

    now = datetime.now(UTC)
    current_user.password_hash = await hash_password_async(payload.new_password)
    current_user.updated_at = now
    await session.commit()

    current_hash = sha256_hex(svs_refresh) if svs_refresh else None
    async with with_tenant_tx(session, current_user.id):
        stmt = update(UserSession).where(
            UserSession.user_id == current_user.id,
            UserSession.revoked_at.is_(None),
        )
        if current_hash is not None:
            stmt = stmt.where(UserSession.refresh_token_hash != current_hash)
        await session.execute(stmt.values(revoked_at=now, rotated_at=None))
    if session.in_transaction():
        await session.commit()

    if authorization and authorization.startswith("Bearer "):
        raw_token = authorization[7:].strip()
        if raw_token:
            try:
                tok_payload = decode_access_token(raw_token, expected_audience=AUDIENCE_CUSTOMER, settings=settings)
                await revoke_jti(str(tok_payload.get("jti") or ""), tok_payload.get("exp"), settings=settings)
            except AppError:
                pass
    await revoke_all_user_tokens(current_user.id, settings=settings)
    await disconnect_user_ws(request, current_user.id, include_desktop=False, code=4001, reason="Password changed")
    await log_activity(
        current_user.id,
        area="auth",
        level="SUCCESS",
        action_status="PASSWORD_CHANGED",
        message="Đã đổi mật khẩu thành công và tự động đăng xuất các thiết bị khác.",
        realtime=getattr(request.app.state, "realtime_hub", None),
    )
    return MessageResponse(ok=True, message="Đổi mật khẩu thành công. Các thiết bị khác đã tự động đăng xuất.")


async def forgot_customer_password(
    payload: ForgotPasswordRequest,
    request: Request,
    session: AsyncSession,
) -> MessageResponse:
    settings = get_settings()
    email = normalize_email(str(payload.email))
    ip = client_ip(request)
    await enforce_rate_limit(
        key=f"forgot_pass:ip:{ip}",
        limit=10,
        window_seconds=3600,
        message="Bạn đã gửi quá nhiều yêu cầu trong 1 giờ. Vui lòng thử lại sau.",
        settings=settings,
    )
    await enforce_rate_limit(
        key=f"forgot_pass:email:{email}",
        limit=1,
        window_seconds=60,
        message="Vui lòng đợi 60 giây trước khi gửi lại mã xác nhận.",
        settings=settings,
    )

    generic_msg = "Mã xác nhận đã được gửi nếu email hợp lệ và tồn tại trong hệ thống."
    user = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is None or user.is_suspended:
        return MessageResponse(ok=True, message=generic_msg)

    await issue_email_otp(session, user=user, purpose="reset_password", settings=settings)
    await session.commit()
    await clear_otp_verify_rate_limit("reset_password", email, ip, settings)
    return MessageResponse(ok=True, message=generic_msg)


async def reset_customer_password(
    payload: ResetPasswordRequest,
    request: Request,
    response: Response,
    session: AsyncSession,
) -> MessageResponse:
    settings = get_settings()
    email = normalize_email(str(payload.email))
    ip = client_ip(request)
    await enforce_rate_limit(
        key=f"reset_password:{email}:{ip}",
        limit=5,
        window_seconds=900,
        message="Bạn đã thử quá nhiều lần. Vui lòng yêu cầu mã mới hoặc thử lại sau 15 phút.",
        settings=settings,
    )

    user = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is None:
        raise AppError(
            status_code=400,
            code=ErrorCode.INVALID_TOKEN,
            message="Mã xác nhận không đúng hoặc đã hết hạn. Vui lòng yêu cầu mã mới.",
        )

    await verify_and_consume_otp(
        session,
        user=user,
        purpose="reset_password",
        code=payload.code,
        settings=settings,
        lock_message="Nhập sai mã đặt lại mật khẩu quá 5 lần — mã OTP đã bị hủy.",
    )

    now = datetime.now(UTC)
    user.password_hash = await hash_password_async(payload.new_password)
    user.failed_login_count = 0
    user.locked_until = None
    user.updated_at = now
    await session.commit()

    async with with_tenant_tx(session, user.id):
        await session.execute(
            update(UserSession)
            .where(UserSession.user_id == user.id)
            .values(revoked_at=now, rotated_at=None)
        )
    if session.in_transaction():
        await session.commit()

    await revoke_all_user_tokens(user.id, settings=settings)
    await disconnect_user_ws(request, user.id, include_desktop=False, code=4001, reason="Password reset")
    clear_refresh_cookie(response, settings)
    await log_activity(
        user.id,
        area="auth",
        level="SUCCESS",
        action_status="PASSWORD_RESET",
        message="Đã đặt lại mật khẩu qua mã xác nhận email và thu hồi toàn bộ phiên cũ.",
        realtime=getattr(request.app.state, "realtime_hub", None),
    )
    return MessageResponse(ok=True, message="Đặt lại mật khẩu thành công. Vui lòng đăng nhập bằng mật khẩu mới.")
