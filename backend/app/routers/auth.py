"""Authentication & session endpoints (11 endpoints per docs/06 Section 3.2)."""

from __future__ import annotations

import hmac
import ipaddress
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
from app.core.quota import quota_guard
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
from app.models.auth import EmailToken, User, UserSession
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

router = APIRouter(prefix="/api/v3/auth", tags=["auth"])


def _parse_ip(raw: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    cleaned = raw.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    if "%" in cleaned:
        cleaned = cleaned.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


def _is_trusted_proxy(ip_str: str, trusted_raw: str) -> bool:
    addr = _parse_ip(ip_str)
    if addr is None:
        return False
    for entry in trusted_raw.split(","):
        token = entry.strip()
        if not token:
            continue
        try:
            if "/" in token:
                net = ipaddress.ip_network(token, strict=False)
                if addr.version == net.version and addr in net:
                    return True
            else:
                trusted_addr = _parse_ip(token)
                if trusted_addr is not None and addr == trusted_addr:
                    return True
        except ValueError:
            continue
    return False


def _client_ip(request: Request, settings: Settings | None = None) -> str:
    """Resolve client IP safely: trust XFF only when direct peer is a configured trusted proxy,
    selecting the right-most untrusted hop to defeat client-spoofed `X-Forwarded-For[0]`.
    """
    peer_ip = (request.client.host if request.client and request.client.host else "").strip()
    if not peer_ip:
        return "127.0.0.1"

    cfg = settings or get_settings()
    trusted_raw = cfg.trusted_proxy_ips
    if not _is_trusted_proxy(peer_ip, trusted_raw):
        return peer_ip[:64]

    forwarded = request.headers.get("X-Forwarded-For", "").strip()
    if forwarded:
        hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
        for hop in reversed(hops):
            if not _is_trusted_proxy(hop, trusted_raw):
                return hop[:64]
        if hops:
            return hops[0][:64]

    real_ip = request.headers.get("X-Real-IP", "").strip()
    if real_ip and _parse_ip(real_ip) is not None:
        return real_ip[:64]

    return peer_ip[:64]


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


async def get_current_user(
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_db_session),
) -> User:
    if not authorization or not authorization.startswith("Bearer "):
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Thiếu token xác thực (Authorization Bearer).",
        )
    raw_token = authorization[7:].strip()
    if not raw_token:
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Token xác thực không hợp lệ.",
        )

    payload = decode_access_token(raw_token)
    try:
        user_id = uuid.UUID(str(payload["sub"]))
    except (KeyError, ValueError) as exc:
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Token xác thực chứa định danh không hợp lệ.",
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
            message="Tài khoản đã bị tạm khóa bởi quản trị viên.",
        )
    if not user.email_verified:
        raise AppError(
            status_code=403,
            code=ErrorCode.EMAIL_NOT_VERIFIED,
            message="Vui lòng xác nhận địa chỉ email trước khi sử dụng.",
        )
    return user


async def require_admin(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != "admin":
        raise AppError(
            status_code=403,
            code=ErrorCode.ADMIN_REQUIRED,
            message="Bạn không có quyền quản trị viên để thực hiện thao tác này.",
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
        message="Bạn đã đăng ký quá số lần cho phép trong 1 giờ. Vui lòng thử lại sau.",
        settings=settings,
    )

    email = normalize_email(str(payload.email))
    existing = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if existing is not None:
        raise AppError(
            status_code=409,
            code=ErrorCode.CONFLICT,
            message="Địa chỉ email này đã được đăng ký.",
        )

    user = User(
        email=email,
        password_hash=await hash_password_async(payload.password),
        name=payload.name.strip(),
        role="user",
        email_verified=False,
        plan_code="free",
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
        message="Đăng ký thành công. Vui lòng kiểm tra email để nhập mã xác nhận OTP 6 số.",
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
        message="Bạn đã thử xác nhận email quá nhiều lần. Vui lòng yêu cầu mã mới hoặc thử lại sau 15 phút.",
        settings=settings,
    )

    user = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is None:
        raise AppError(status_code=400, code=ErrorCode.INVALID_TOKEN, message="Mã xác nhận không hợp lệ hoặc đã hết hạn.")

    if user.email_verified:
        return MessageResponse(ok=True, message="Email đã được xác nhận trước đó.")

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
            message="Mã xác nhận không hợp lệ, đã hết hạn hoặc đã bị hủy.",
        )

    expected_hash = _otp_token_hash(token.id, payload.code)
    if not hmac.compare_digest(token.token_hash, expected_hash):
        token.failed_attempts += 1
        invalidated = False
        if token.failed_attempts >= settings.otp_max_failed_attempts:
            token.consumed_at = now
            invalidated = True
        await session.commit()
        raise AppError(
            status_code=400,
            code=ErrorCode.INVALID_TOKEN,
            message=(
                "Nhập sai mã OTP quá 5 lần. Mã đã bị hủy, vui lòng yêu cầu gửi lại mã mới."
                if invalidated
                else "Mã xác nhận OTP không đúng."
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
    return MessageResponse(ok=True, message="Xác nhận địa chỉ email thành công.")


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
        key=f"resend_verify:email:{email}",
        limit=1,
        window_seconds=60,
        message="Vui lòng đợi 60 giây trước khi yêu cầu gửi lại mã xác nhận.",
        settings=settings,
    )

    user = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is not None and not user.email_verified and not user.is_suspended:
        await _issue_email_otp(session, user=user, purpose="verify_email", settings=settings)
        await session.commit()
        await _clear_otp_verify_rate_limit("verify_email", email, ip, settings)

    return MessageResponse(
        ok=True,
        message="Nếu tài khoản hợp lệ và chưa xác nhận email, mã xác nhận mới đã được gửi.",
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
            message="Tài khoản đã bị tạm khóa bởi quản trị viên.",
        )

    if user.locked_until is not None and user.locked_until > now:
        raise AppError(
            status_code=429,
            code=ErrorCode.ACCOUNT_LOCKED,
            message="Tài khoản đang bị tạm khóa 15 phút do nhập sai mật khẩu quá nhiều lần.",
            details={"locked_until": user.locked_until.isoformat()},
        )

    if user.locked_until is not None and user.locked_until <= now:
        user.failed_login_count = 0
        user.locked_until = None

    if not await verify_password_async(user.password_hash, payload.password):
        user.failed_login_count += 1
        user.updated_at = now
        if user.failed_login_count > settings.login_max_failed_attempts:
            user.locked_until = now + timedelta(minutes=settings.login_lockout_minutes)
            await session.commit()
            raise AppError(
                status_code=429,
                code=ErrorCode.ACCOUNT_LOCKED,
                message="Bạn đã nhập sai mật khẩu quá 5 lần. Tài khoản bị khóa tạm trong 15 phút.",
                details={
                    "failed_login_count": user.failed_login_count,
                    "locked_until": user.locked_until.isoformat(),
                },
            )
        await session.commit()
        raise AppError(
            status_code=401,
            code=ErrorCode.INVALID_CREDENTIALS,
            message="Email hoặc mật khẩu không đúng.",
            details={"failed_login_count": user.failed_login_count},
        )

    if not user.email_verified:
        raise AppError(
            status_code=403,
            code=ErrorCode.EMAIL_NOT_VERIFIED,
            message="Vui lòng xác nhận địa chỉ email trước khi đăng nhập.",
        )

    user.failed_login_count = 0
    user.locked_until = None
    user.updated_at = now
    await session.commit()

    raw_refresh = generate_opaque_token(32)
    refresh_hash = sha256_hex(raw_refresh)
    user_agent = request.headers.get("User-Agent", "")[:300]
    ip = _client_ip(request)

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
    if not svs_refresh:
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Thiếu cookie làm mới phiên đăng nhập.",
        )

    token_hash = sha256_hex(svs_refresh)
    lookup = await call_lookup_user_session_by_hash(session, token_hash)
    if lookup is None:
        clear_refresh_cookie(response, settings)
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Phiên làm mới không tồn tại hoặc đã hết hạn.",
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
            message="Tài khoản đã bị tạm khóa bởi quản trị viên.",
        )
    if not user.email_verified:
        clear_refresh_cookie(response, settings)
        raise AppError(
            status_code=403,
            code=ErrorCode.EMAIL_NOT_VERIFIED,
            message="Tài khoản chưa xác nhận email.",
        )

    now = datetime.now(UTC)
    new_raw_refresh: str | None = None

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
                message="Phiên đăng nhập đã hết hạn.",
            )

        # Logged-out / revoked session is permanently blocked
        if sess.revoked_at is not None and sess.rotated_at is None:
            clear_refresh_cookie(response, settings)
            raise AppError(
                status_code=401,
                code=ErrorCode.UNAUTHORIZED,
                message="Phiên đăng nhập đã bị thu hồi.",
            )

        if sess.rotated_at is not None:
            elapsed = (now - sess.rotated_at).total_seconds()
            if elapsed <= settings.refresh_grace_window_seconds:
                # Multi-tab 5s grace window: return fresh access_token without issuing duplicate cookie
                new_raw_refresh = None
            else:
                clear_refresh_cookie(response, settings)
                raise AppError(
                    status_code=401,
                    code=ErrorCode.UNAUTHORIZED,
                    message="Refresh token đã được xoay vòng trước đó.",
                )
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
    svs_refresh: str | None = Cookie(default=None, alias=REFRESH_COOKIE_NAME),
    session: AsyncSession = Depends(get_db_session),
) -> MessageResponse:
    settings = get_settings()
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
    svs_refresh: str | None = Cookie(default=None, alias=REFRESH_COOKIE_NAME),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MessageResponse:
    if not await verify_password_async(current_user.password_hash, payload.current_password):
        raise AppError(
            status_code=400,
            code=ErrorCode.INVALID_CREDENTIALS,
            message="Mật khẩu hiện tại không chính xác.",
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

    return MessageResponse(
        ok=True,
        message="Đổi mật khẩu thành công. Các phiên đăng nhập khác đã được thu hồi.",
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
        key=f"forgot_pass:email:{email}",
        limit=1,
        window_seconds=60,
        message="Vui lòng đợi 60 giây trước khi gửi lại yêu cầu đặt lại mật khẩu.",
        settings=settings,
    )
    await enforce_rate_limit(
        key=f"forgot_pass:ip:{ip}",
        limit=10,
        window_seconds=3600,
        message="Quá nhiều yêu cầu đặt lại mật khẩu từ địa chỉ IP này trong 1 giờ.",
        settings=settings,
    )

    user = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is not None and not user.is_suspended:
        await _issue_email_otp(session, user=user, purpose="reset_password", settings=settings)
        await session.commit()
        await _clear_otp_verify_rate_limit("reset_password", email, ip, settings)

    return MessageResponse(
        ok=True,
        message="Nếu email tồn tại trong hệ thống, mã đặt lại mật khẩu đã được gửi.",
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
        message="Bạn đã thử đặt lại mật khẩu quá nhiều lần. Vui lòng yêu cầu mã mới hoặc thử lại sau 15 phút.",
        settings=settings,
    )

    user = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is None:
        raise AppError(
            status_code=400,
            code=ErrorCode.INVALID_TOKEN,
            message="Mã đặt lại mật khẩu không hợp lệ hoặc đã hết hạn.",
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
            message="Mã đặt lại mật khẩu không hợp lệ, đã hết hạn hoặc đã bị hủy.",
        )

    expected_hash = _otp_token_hash(token.id, payload.code)
    if not hmac.compare_digest(token.token_hash, expected_hash):
        token.failed_attempts += 1
        invalidated = False
        if token.failed_attempts >= settings.otp_max_failed_attempts:
            token.consumed_at = now
            invalidated = True
        await session.commit()
        raise AppError(
            status_code=400,
            code=ErrorCode.INVALID_TOKEN,
            message=(
                "Nhập sai mã đặt lại mật khẩu quá 5 lần. Mã đã bị hủy, vui lòng yêu cầu mã mới."
                if invalidated
                else "Mã đặt lại mật khẩu không đúng."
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

    # Revoke 100% of old sessions across all devices while preserving all workspace data
    async with with_tenant_tx(session, user.id):
        await session.execute(
            update(UserSession)
            .where(UserSession.user_id == user.id)
            .values(revoked_at=now, rotated_at=None)
        )

    if session.in_transaction():
        await session.commit()

    clear_refresh_cookie(response, settings)
    return MessageResponse(
        ok=True,
        message="Đặt lại mật khẩu thành công. Toàn bộ phiên cũ đã được thu hồi và dữ liệu được giữ nguyên.",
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
