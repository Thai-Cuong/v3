"""Authentication & session endpoints (11 endpoints per docs/06 Section 3.2)."""

from __future__ import annotations

import hmac
import inspect
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Cookie, Depends, Header, Request, Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import (
    call_lookup_user_session_by_hash,
    get_db_session,
    with_tenant_tx,
)
from app.core.errors import AppError, ErrorCode
from app.core.mailer import send_email_otp
from app.core.quota import extract_plan_duration_days, quota_guard
from app.core.redis_client import enforce_rate_limit, get_redis_queue
from app.core.security import (
    REFRESH_COOKIE_NAME,
    clear_refresh_cookie,
    create_access_token,
    decode_access_token,
    generate_opaque_token,
    generate_otp_code,
    hash_password_async,
    normalize_email,
    set_refresh_cookie,
    sha256_hex,
    verify_password_async,
)
from app.core.security_guard import (
    is_token_revoked,
    resolve_client_ip,
    revoke_all_user_tokens,
    revoke_jti,
)
from app.models.auth import EmailToken, Plan, User, UserSession
from app.models.publishing import ActivityEvent
from app.schemas.auth import (
    AuthTokenResponse,
    ChangePasswordRequest,
    ForgotPasswordRequest,
    LoginRequest,
    MeResponse,
    MessageResponse,
    QuotaSnapshot,
    RegisterRequest,
    RegisterResponse,
    ResendVerificationRequest,
    ResetPasswordRequest,
    UserProfile,
    VerifyEmailRequest,
    WsTicketResponse,
)
from app.services.activity_log import emit_event_logged, log_activity
from app.services.realtime_hub import get_realtime_hub
from app.services.tunnel_hub import get_tunnel_hub

router = APIRouter(prefix="/api/v3/auth", tags=["auth"])


def _client_ip(request: Request, settings: Settings | None = None) -> str:
    """Resolve client IP via shared hardened security_guard helper (validates XFF hops with _parse_ip)."""
    return resolve_client_ip(request, settings=settings)


def _otp_token_hash(token_id: uuid.UUID, otp_code: str) -> str:
    return sha256_hex(f"{token_id}:{otp_code.strip()}")


async def _issue_email_otp(
    session: AsyncSession,
    *,
    user: User,
    purpose: str,
    settings: Settings,
) -> tuple[EmailToken, str]:
    now = datetime.now(UTC)
    await session.execute(
        update(EmailToken)
        .where(
            EmailToken.user_id == user.id,
            EmailToken.purpose == purpose,
            EmailToken.consumed_at.is_(None),
        )
        .values(consumed_at=now)
    )
    otp_code = generate_otp_code()
    token_id = uuid.uuid4()
    token = EmailToken(
        id=token_id,
        user_id=user.id,
        purpose=purpose,
        token_hash=_otp_token_hash(token_id, otp_code),
        failed_attempts=0,
        expires_at=now + timedelta(minutes=settings.email_token_expire_minutes),
        consumed_at=None,
    )
    session.add(token)
    await session.flush()
    await send_email_otp(
        session,
        to_email=user.email,
        purpose=purpose,
        otp_code=otp_code,
        user_name=user.name,
        settings=settings,
    )
    return token, otp_code


async def _clear_otp_verify_rate_limit(purpose: str, email: str, ip: str, settings: Settings) -> None:
    redis_q = get_redis_queue(settings)
    key_prefix = "verify_email" if purpose == "verify_email" else "reset_password"
    await redis_q.delete(settings.prefixed_key(f"rl:{key_prefix}:{email}:{ip}"))


async def _disconnect_user_ws(
    request: Request,
    user_id: uuid.UUID,
    *,
    include_desktop: bool = True,
    code: int = 4003,
    reason: str = "Account suspended",
) -> None:
    seen: set[int] = set()
    candidates: list[object] = []
    if include_desktop:
        candidates.extend([getattr(request.app.state, "tunnel_hub", None), get_tunnel_hub()])
    candidates.extend([getattr(request.app.state, "realtime_hub", None), get_realtime_hub()])
    for hub in candidates:
        if hub is None or id(hub) in seen:
            continue
        seen.add(id(hub))
        fn = getattr(hub, "disconnect_user", None)
        if callable(fn):
            sig = inspect.signature(fn)
            if "code" in sig.parameters and "reason" in sig.parameters:
                res = fn(user_id, code=code, reason=reason)
            else:
                res = fn(user_id)
            if inspect.isawaitable(res):
                await res


async def get_current_user(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_db_session),
) -> User:
    if not authorization or not authorization.startswith("Bearer "):
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.",
        )
    raw_token = authorization[7:].strip()
    if not raw_token:
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.",
        )

    payload = decode_access_token(raw_token)
    if await is_token_revoked(payload):
        raise AppError(
            status_code=401,
            code=ErrorCode.TOKEN_REVOKED,
            message="Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.",
        )
    try:
        user_id = uuid.UUID(str(payload["sub"]))
    except (KeyError, ValueError) as exc:
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.",
        ) from exc

    was_in_tx = session.in_transaction()
    user = await session.get(User, user_id)
    if not was_in_tx and session.in_transaction():
        # Close the read-only auth transaction cleanly so downstream handlers do not
        # inherit an implicit open transaction (`expire_on_commit=False` keeps `user` loaded).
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


async def require_admin(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != "admin":
        raise AppError(
            status_code=403,
            code=ErrorCode.ADMIN_REQUIRED,
            message="Bạn không có quyền thực hiện thao tác này.",
        )
    return current_user


@router.post("/register", response_model=RegisterResponse, status_code=201)
async def register(
    payload: RegisterRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> RegisterResponse:
    settings = get_settings()
    ip = _client_ip(request)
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
        extract_plan_duration_days(getattr(free_plan, "extra_limits_json", None))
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
        role="user",
        email_verified=False,
        plan_code="free",
        plan_expires_at=default_expires_at,
    )
    session.add(user)
    await session.flush()
    await _issue_email_otp(session, user=user, purpose="verify_email", settings=settings)
    await session.commit()

    return RegisterResponse(
        user_id=user.id,
        email=user.email,
        email_verified=user.email_verified,
        plan_code=user.plan_code,
        message="Đăng ký thành công. Mã xác nhận đã được gửi đến email của bạn.",
    )


@router.post("/verify-email", response_model=MessageResponse)
async def verify_email(
    payload: VerifyEmailRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> MessageResponse:
    settings = get_settings()
    email = normalize_email(str(payload.email))
    ip = _client_ip(request)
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

    now = datetime.now(UTC)
    token = (
        await session.execute(
            select(EmailToken)
            .where(
                EmailToken.user_id == user.id,
                EmailToken.purpose == "verify_email",
                EmailToken.consumed_at.is_(None),
                EmailToken.expires_at > now,
            )
            .order_by(EmailToken.created_at.desc())
            .limit(1)
            .with_for_update()
        )
    ).scalar_one_or_none()

    if token is None:
        raise AppError(
            status_code=400,
            code=ErrorCode.INVALID_TOKEN,
            message="Mã xác nhận không đúng hoặc đã hết hạn. Vui lòng yêu cầu mã mới.",
        )

    expected_hash = _otp_token_hash(token.id, payload.code)
    if not hmac.compare_digest(token.token_hash, expected_hash):
        token.failed_attempts += 1
        invalidated = False
        if token.failed_attempts >= settings.otp_max_failed_attempts:
            token.consumed_at = now
            invalidated = True
        await session.commit()
        if invalidated:
            await log_activity(
                user.id,
                area="auth",
                level="WARNING",
                action_status="OTP_LOCKED",
                message="Nhập sai mã xác nhận email quá 5 lần — mã OTP đã bị hủy.",
                response_code=400,
            )
        raise AppError(
            status_code=400,
            code=ErrorCode.INVALID_TOKEN,
            message=(
                "Bạn đã nhập sai mã quá 5 lần. Vui lòng yêu cầu mã mới."
                if invalidated
                else "Mã xác nhận không đúng."
            ),
            details={
                "failed_attempts": token.failed_attempts,
                "token_invalidated": invalidated,
            },
        )

    token.consumed_at = now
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


@router.post("/resend-verification", response_model=MessageResponse)
async def resend_verification(
    payload: ResendVerificationRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> MessageResponse:
    settings = get_settings()
    email = normalize_email(str(payload.email))
    ip = _client_ip(request)

    await enforce_rate_limit(
        key=f"resend_verify:ip:{ip}",
        limit=10,
        window_seconds=3600,
        message="Bạn đã gửi quá nhiều yêu cầu trong 1 giờ. Vui lòng thử lại sau.",
        settings=settings,
    )

    user = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is None:
        raise AppError(
            status_code=404,
            code=ErrorCode.NOT_FOUND,
            message="Email này chưa được đăng ký trong hệ thống.",
        )
    if user.is_suspended:
        raise AppError(
            status_code=403,
            code=ErrorCode.ACCOUNT_SUSPENDED,
            message="Tài khoản đang bị tạm khóa. Vui lòng liên hệ quản trị viên.",
        )
    if user.email_verified:
        return MessageResponse(ok=True, message="Email đã được xác nhận trước đó. Bạn có thể đăng nhập ngay.")

    await enforce_rate_limit(
        key=f"resend_verify:email:{email}",
        limit=1,
        window_seconds=60,
        message="Vui lòng đợi 60 giây trước khi gửi lại mã xác nhận.",
        settings=settings,
    )

    await _issue_email_otp(session, user=user, purpose="verify_email", settings=settings)
    await session.commit()
    await _clear_otp_verify_rate_limit("verify_email", email, ip, settings)

    return MessageResponse(
        ok=True,
        message="Đã gửi mã xác nhận mới đến email của bạn.",
    )


@router.post("/login", response_model=AuthTokenResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db_session),
) -> AuthTokenResponse:
    settings = get_settings()
    email = normalize_email(str(payload.email))
    ip = _client_ip(request)
    await enforce_rate_limit(
        key=f"login:ip:{ip}",
        limit=30,
        window_seconds=60,
        message="Quá nhiều lần đăng nhập từ địa chỉ IP này. Vui lòng thử lại sau 1 phút.",
        settings=settings,
    )
    now = datetime.now(UTC)

    user = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is None:
        raise AppError(
            status_code=401,
            code=ErrorCode.INVALID_CREDENTIALS,
            message="Email hoặc mật khẩu không đúng.",
        )

    if user.is_suspended:
        raise AppError(
            status_code=403,
            code=ErrorCode.ACCOUNT_SUSPENDED,
            message="Tài khoản đang bị tạm khóa. Vui lòng liên hệ quản trị viên.",
        )

    if user.locked_until is not None and user.locked_until > now:
        raise AppError(
            status_code=429,
            code=ErrorCode.ACCOUNT_LOCKED,
            message="Tài khoản bị tạm khóa 15 phút do nhập sai mật khẩu quá 5 lần.",
            details={"locked_until": user.locked_until.isoformat()},
        )

    user_id = user.id
    pw_hash = user.password_hash
    # Release read transaction & clear identity map BEFORE slow Argon2id verification so FOR UPDATE reads fresh DB state
    await session.rollback()

    pw_ok = await verify_password_async(pw_hash, payload.password)
    # Lock user row with FOR UPDATE + populate_existing so concurrent bursts cannot bypass lockout via stale cache
    locked_user = (
        await session.execute(
            select(User)
            .where(User.id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if locked_user is None:
        raise AppError(
            status_code=401,
            code=ErrorCode.INVALID_CREDENTIALS,
            message="Email hoặc mật khẩu không đúng.",
        )
    now = datetime.now(UTC)
    if locked_user.locked_until is not None and locked_user.locked_until > now:
        await session.commit()
        raise AppError(
            status_code=429,
            code=ErrorCode.ACCOUNT_LOCKED,
            message="Tài khoản bị tạm khóa 15 phút do nhập sai mật khẩu quá 5 lần.",
            details={"locked_until": locked_user.locked_until.isoformat()},
        )
    if locked_user.locked_until is not None and locked_user.locked_until <= now:
        locked_user.failed_login_count = 0
        locked_user.locked_until = None

    if not pw_ok:
        locked_user.failed_login_count += 1
        locked_user.updated_at = now
        if locked_user.failed_login_count > settings.login_max_failed_attempts:
            locked_user.locked_until = now + timedelta(minutes=settings.login_lockout_minutes)
            await session.commit()
            await log_activity(
                locked_user.id,
                area="auth",
                level="WARNING",
                action_status="ACCOUNT_LOCKED",
                message=f"Tài khoản bị tạm khóa 15 phút do nhập sai mật khẩu quá 5 lần (IP: {ip}).",
                response_code=429,
            )
            raise AppError(
                status_code=429,
                code=ErrorCode.ACCOUNT_LOCKED,
                message="Tài khoản bị tạm khóa 15 phút do nhập sai mật khẩu quá 5 lần.",
                details={
                    "failed_login_count": locked_user.failed_login_count,
                    "locked_until": locked_user.locked_until.isoformat(),
                },
            )
        await session.commit()
        raise AppError(
            status_code=401,
            code=ErrorCode.INVALID_CREDENTIALS,
            message="Email hoặc mật khẩu không đúng.",
            details={"failed_login_count": locked_user.failed_login_count},
        )

    if not locked_user.email_verified:
        await session.commit()
        raise AppError(
            status_code=403,
            code=ErrorCode.EMAIL_NOT_VERIFIED,
            message="Tài khoản chưa xác nhận email. Vui lòng nhập mã xác nhận để kích hoạt.",
        )

    locked_user.failed_login_count = 0
    locked_user.locked_until = None
    locked_user.updated_at = now
    user = locked_user
    await session.commit()

    raw_refresh = generate_opaque_token(32)
    refresh_hash = sha256_hex(raw_refresh)
    user_agent = request.headers.get("User-Agent", "")[:300]

    async with with_tenant_tx(session, user.id):
        sess_row = UserSession(
            user_id=user.id,
            refresh_token_hash=refresh_hash,
            user_agent=user_agent,
            ip_address=ip,
            expires_at=now + timedelta(days=settings.refresh_token_expire_days),
            rotated_at=None,
            revoked_at=None,
        )
        session.add(sess_row)
        await session.flush()

    if session.in_transaction():
        await session.commit()

    await log_activity(
        user.id,
        area="auth",
        level="INFO",
        action_status="LOGIN",
        message=f"Đăng nhập thành công từ IP {ip}.",
        emit_ws=False,
    )

    access_token = create_access_token(
        user_id=user.id,
        email=user.email,
        role=user.role,
        settings=settings,
    )
    set_refresh_cookie(response, raw_refresh, settings)
    quota_dict = await quota_guard.get_user_quota_snapshot(session, user)

    return AuthTokenResponse(
        access_token=access_token,
        expires_in=settings.access_token_expire_minutes * 60,
        user=UserProfile.model_validate(user),
        quota=QuotaSnapshot.model_validate(quota_dict),
    )


@router.post("/refresh", response_model=AuthTokenResponse)
async def refresh_session(
    request: Request,
    response: Response,
    svs_refresh: str | None = Cookie(default=None, alias=REFRESH_COOKIE_NAME),
    session: AsyncSession = Depends(get_db_session),
) -> AuthTokenResponse:
    settings = get_settings()
    ip = _client_ip(request)
    await enforce_rate_limit(
        key=f"refresh:ip:{ip}",
        limit=60,
        window_seconds=60,
        message="Quá nhiều yêu cầu làm mới phiên. Vui lòng thử lại sau.",
        settings=settings,
    )
    if not svs_refresh:
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.",
        )

    token_hash = sha256_hex(svs_refresh)
    lookup = await call_lookup_user_session_by_hash(session, token_hash)
    if lookup is None:
        clear_refresh_cookie(response, settings)
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.",
        )

    session_id, user_id = lookup
    user = await session.get(User, user_id)
    if user is None:
        clear_refresh_cookie(response, settings)
        raise AppError(status_code=401, code=ErrorCode.UNAUTHORIZED, message="Tài khoản không tồn tại.")
    if user.is_suspended:
        clear_refresh_cookie(response, settings)
        raise AppError(
            status_code=403,
            code=ErrorCode.ACCOUNT_SUSPENDED,
            message="Tài khoản đang bị tạm khóa. Vui lòng liên hệ quản trị viên.",
        )
    if not user.email_verified:
        clear_refresh_cookie(response, settings)
        raise AppError(
            status_code=403,
            code=ErrorCode.EMAIL_NOT_VERIFIED,
            message="Tài khoản chưa xác nhận email. Vui lòng nhập mã xác nhận để kích hoạt.",
        )

    now = datetime.now(UTC)
    new_raw_refresh: str | None = None
    reuse_detected = False

    async with with_tenant_tx(session, user.id):
        sess = (
            await session.execute(
                select(UserSession)
                .where(UserSession.id == session_id, UserSession.user_id == user.id)
                .with_for_update()
            )
        ).scalar_one_or_none()

        if sess is None or sess.expires_at <= now:
            clear_refresh_cookie(response, settings)
            raise AppError(
                status_code=401,
                code=ErrorCode.UNAUTHORIZED,
                message="Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.",
            )

        # Logged-out / revoked session is permanently blocked
        if sess.revoked_at is not None and sess.rotated_at is None:
            clear_refresh_cookie(response, settings)
            raise AppError(
                status_code=401,
                code=ErrorCode.UNAUTHORIZED,
                message="Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.",
            )

        if sess.rotated_at is not None:
            elapsed = (now - sess.rotated_at).total_seconds()
            if elapsed <= settings.refresh_grace_window_seconds:
                # Multi-tab 5s grace window: return fresh access_token without issuing duplicate cookie
                new_raw_refresh = None
            else:
                # Wave 8 Pillar 3: Refresh Token Reuse Detection outside grace window ->
                # revoke ALL sessions of this user and log a WARNING ActivityEvent.
                reuse_detected = True
                await session.execute(
                    update(UserSession)
                    .where(UserSession.user_id == user.id)
                    .values(revoked_at=now, rotated_at=None)
                )
                session.add(
                    ActivityEvent(
                        user_id=user.id,
                        level="WARNING",
                        area="auth",
                        action_status="REFRESH_TOKEN_REUSE",
                        message=(
                            "Phát hiện sử dụng lại refresh token đã xoay vòng ngoài cửa sổ an toàn. "
                            "Hệ thống đã tự động thu hồi toàn bộ phiên đăng nhập để bảo vệ tài khoản."
                        ),
                        response_code=401,
                    )
                )
                await session.flush()
        else:
            sess.rotated_at = now
            new_raw_refresh = generate_opaque_token(32)
            next_sess = UserSession(
                user_id=user.id,
                refresh_token_hash=sha256_hex(new_raw_refresh),
                user_agent=request.headers.get("User-Agent", sess.user_agent)[:300],
                ip_address=_client_ip(request),
                expires_at=now + timedelta(days=settings.refresh_token_expire_days),
                rotated_at=None,
                revoked_at=None,
            )
            session.add(next_sess)
            await session.flush()

    if session.in_transaction():
        await session.commit()

    if reuse_detected:
        await emit_event_logged(
            user.id,
            area="auth",
            level="WARNING",
            action_status="REFRESH_TOKEN_REUSE",
            realtime=getattr(request.app.state, "realtime_hub", None),
        )
        await revoke_all_user_tokens(user.id, settings=settings)
        await _disconnect_user_ws(request, user.id)
        clear_refresh_cookie(response, settings)
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.",
            details={"reason": "refresh_token_reuse"},
        )

    if new_raw_refresh is not None:
        set_refresh_cookie(response, new_raw_refresh, settings)

    access_token = create_access_token(
        user_id=user.id,
        email=user.email,
        role=user.role,
        settings=settings,
    )
    quota_dict = await quota_guard.get_user_quota_snapshot(session, user)

    return AuthTokenResponse(
        access_token=access_token,
        expires_in=settings.access_token_expire_minutes * 60,
        user=UserProfile.model_validate(user),
        quota=QuotaSnapshot.model_validate(quota_dict),
    )


@router.post("/logout", response_model=MessageResponse)
async def logout(
    response: Response,
    authorization: str | None = Header(default=None),
    svs_refresh: str | None = Cookie(default=None, alias=REFRESH_COOKIE_NAME),
    session: AsyncSession = Depends(get_db_session),
) -> MessageResponse:
    settings = get_settings()
    if authorization and authorization.startswith("Bearer "):
        raw_token = authorization[7:].strip()
        if raw_token:
            try:
                tok_payload = decode_access_token(raw_token, settings=settings)
                await revoke_jti(
                    str(tok_payload.get("jti") or ""),
                    tok_payload.get("exp"),
                    settings=settings,
                )
            except AppError:
                pass

    if svs_refresh:
        token_hash = sha256_hex(svs_refresh)
        lookup = await call_lookup_user_session_by_hash(session, token_hash)
        if lookup is not None:
            session_id, user_id = lookup
            now = datetime.now(UTC)
            async with with_tenant_tx(session, user_id):
                await session.execute(
                    update(UserSession)
                    .where(UserSession.id == session_id, UserSession.user_id == user_id)
                    .values(revoked_at=now, rotated_at=None)
                )
            if session.in_transaction():
                await session.commit()

    clear_refresh_cookie(response, settings)
    return MessageResponse(ok=True, message="Đăng xuất thành công.")


@router.get("/me", response_model=MeResponse)
async def get_me(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MeResponse:
    quota_dict = await quota_guard.get_user_quota_snapshot(session, current_user)
    return MeResponse(
        user=UserProfile.model_validate(current_user),
        quota=QuotaSnapshot.model_validate(quota_dict),
    )


@router.post("/change-password", response_model=MessageResponse)
async def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    authorization: str | None = Header(default=None),
    svs_refresh: str | None = Cookie(default=None, alias=REFRESH_COOKIE_NAME),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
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
                tok_payload = decode_access_token(raw_token, settings=settings)
                await revoke_jti(
                    str(tok_payload.get("jti") or ""),
                    tok_payload.get("exp"),
                    settings=settings,
                )
            except AppError:
                pass
    await revoke_all_user_tokens(current_user.id, settings=settings)
    await _disconnect_user_ws(
        request,
        current_user.id,
        include_desktop=False,
        code=4001,
        reason="Password changed",
    )
    await log_activity(
        current_user.id,
        area="auth",
        level="SUCCESS",
        action_status="PASSWORD_CHANGED",
        message="Đã đổi mật khẩu thành công và tự động đăng xuất các thiết bị khác.",
        realtime=getattr(request.app.state, "realtime_hub", None),
    )

    return MessageResponse(
        ok=True,
        message="Đổi mật khẩu thành công. Các thiết bị khác đã tự động đăng xuất.",
    )


@router.post("/forgot-password", response_model=MessageResponse)
async def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> MessageResponse:
    settings = get_settings()
    email = normalize_email(str(payload.email))
    ip = _client_ip(request)
    await enforce_rate_limit(
        key=f"forgot_pass:ip:{ip}",
        limit=10,
        window_seconds=3600,
        message="Bạn đã gửi quá nhiều yêu cầu trong 1 giờ. Vui lòng thử lại sau.",
        settings=settings,
    )

    user = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is None:
        raise AppError(
            status_code=404,
            code=ErrorCode.NOT_FOUND,
            message="Email này chưa được đăng ký trong hệ thống.",
        )
    if user.is_suspended:
        raise AppError(
            status_code=403,
            code=ErrorCode.ACCOUNT_SUSPENDED,
            message="Tài khoản đang bị tạm khóa. Vui lòng liên hệ quản trị viên.",
        )

    await enforce_rate_limit(
        key=f"forgot_pass:email:{email}",
        limit=1,
        window_seconds=60,
        message="Vui lòng đợi 60 giây trước khi gửi lại mã xác nhận.",
        settings=settings,
    )

    await _issue_email_otp(session, user=user, purpose="reset_password", settings=settings)
    await session.commit()
    await _clear_otp_verify_rate_limit("reset_password", email, ip, settings)

    return MessageResponse(
        ok=True,
        message="Mã xác nhận đã được gửi đến email của bạn.",
    )


@router.post("/reset-password", response_model=MessageResponse)
async def reset_password(
    payload: ResetPasswordRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db_session),
) -> MessageResponse:
    settings = get_settings()
    email = normalize_email(str(payload.email))
    ip = _client_ip(request)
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

    now = datetime.now(UTC)
    token = (
        await session.execute(
            select(EmailToken)
            .where(
                EmailToken.user_id == user.id,
                EmailToken.purpose == "reset_password",
                EmailToken.consumed_at.is_(None),
                EmailToken.expires_at > now,
            )
            .order_by(EmailToken.created_at.desc())
            .limit(1)
            .with_for_update()
        )
    ).scalar_one_or_none()

    if token is None:
        raise AppError(
            status_code=400,
            code=ErrorCode.INVALID_TOKEN,
            message="Mã xác nhận không đúng hoặc đã hết hạn. Vui lòng yêu cầu mã mới.",
        )

    expected_hash = _otp_token_hash(token.id, payload.code)
    if not hmac.compare_digest(token.token_hash, expected_hash):
        token.failed_attempts += 1
        invalidated = False
        if token.failed_attempts >= settings.otp_max_failed_attempts:
            token.consumed_at = now
            invalidated = True
        await session.commit()
        if invalidated:
            await log_activity(
                user.id,
                area="auth",
                level="WARNING",
                action_status="OTP_LOCKED",
                message="Nhập sai mã đặt lại mật khẩu quá 5 lần — mã OTP đã bị hủy.",
                response_code=400,
            )
        raise AppError(
            status_code=400,
            code=ErrorCode.INVALID_TOKEN,
            message=(
                "Bạn đã nhập sai mã quá 5 lần. Vui lòng yêu cầu mã mới."
                if invalidated
                else "Mã xác nhận không đúng."
            ),
            details={
                "failed_attempts": token.failed_attempts,
                "token_invalidated": invalidated,
            },
        )

    token.consumed_at = now
    user.password_hash = await hash_password_async(payload.new_password)
    user.failed_login_count = 0
    user.locked_until = None
    user.updated_at = now
    await session.commit()

    # Revoke 100% of old sessions across all devices while preserving all user data
    async with with_tenant_tx(session, user.id):
        await session.execute(
            update(UserSession)
            .where(UserSession.user_id == user.id)
            .values(revoked_at=now, rotated_at=None)
        )

    if session.in_transaction():
        await session.commit()

    await revoke_all_user_tokens(user.id, settings=settings)
    await _disconnect_user_ws(
        request,
        user.id,
        include_desktop=False,
        code=4001,
        reason="Password reset",
    )
    clear_refresh_cookie(response, settings)
    await log_activity(
        user.id,
        area="auth",
        level="SUCCESS",
        action_status="PASSWORD_RESET",
        message="Đã đặt lại mật khẩu qua mã xác nhận email và thu hồi toàn bộ phiên cũ.",
        realtime=getattr(request.app.state, "realtime_hub", None),
    )
    return MessageResponse(
        ok=True,
        message="Đặt lại mật khẩu thành công. Vui lòng đăng nhập bằng mật khẩu mới.",
    )


@router.post("/ws-ticket", response_model=WsTicketResponse)
async def issue_ws_ticket(
    current_user: User = Depends(get_current_user),
) -> WsTicketResponse:
    settings = get_settings()
    ticket = generate_opaque_token(24)
    redis_q = get_redis_queue(settings)
    key = settings.prefixed_key(f"ws_ticket:{ticket}")
    await redis_q.set(key, str(current_user.id), ex=settings.ws_ticket_ttl_seconds)
    return WsTicketResponse(ticket=ticket, expires_in=settings.ws_ticket_ttl_seconds)
