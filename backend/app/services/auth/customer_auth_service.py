"""Customer session authentication service (login, refresh rotation, logout, me, ws-ticket)."""

from __future__ import annotations

import inspect
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import Request, Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.constants import AUDIENCE_CUSTOMER
from app.core.database import call_lookup_user_session_by_hash, with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import quota_guard
from app.core.redis_client import enforce_rate_limit, get_redis_queue
from app.core.security import (
    REFRESH_COOKIE_NAME,
    clear_refresh_cookie,
    create_access_token,
    decode_access_token,
    generate_opaque_token,
    normalize_email,
    set_refresh_cookie,
    sha256_hex,
    verify_password_async,
)
from app.core.security_guard import resolve_client_ip, revoke_all_user_tokens, revoke_jti
from app.models.auth import User, UserSession
from app.models.publishing import ActivityEvent
from app.schemas.auth import (
    AuthTokenResponse,
    LoginRequest,
    MeResponse,
    MessageResponse,
    QuotaSnapshot,
    UserProfile,
    WsTicketResponse,
)
from app.services.infra.activity_log import emit_event_logged, log_activity
from app.services.infra.realtime_hub import get_realtime_hub
from app.services.infra.tunnel_hub import get_tunnel_hub

_CLEAR_CUSTOMER_COOKIE = [(REFRESH_COOKIE_NAME, "/api/v3/auth")]


def client_ip(request: Request, settings: Settings | None = None) -> str:
    """Resolve client IP via shared hardened security_guard helper."""
    return resolve_client_ip(request, settings=settings)


async def disconnect_user_ws(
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


async def login_customer(
    payload: LoginRequest,
    request: Request,
    response: Response,
    session: AsyncSession,
) -> AuthTokenResponse:
    settings = get_settings()
    email = normalize_email(str(payload.email))
    ip = client_ip(request)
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
    await session.rollback()

    pw_ok = await verify_password_async(pw_hash, payload.password)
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
        session.add(
            UserSession(
                user_id=user.id,
                refresh_token_hash=refresh_hash,
                user_agent=user_agent,
                ip_address=ip,
                expires_at=now + timedelta(days=settings.refresh_token_expire_days),
                rotated_at=None,
                revoked_at=None,
            )
        )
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
        audience=AUDIENCE_CUSTOMER,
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


async def refresh_customer_session(
    request: Request,
    response: Response,
    svs_refresh: str | None,
    session: AsyncSession,
) -> AuthTokenResponse:
    settings = get_settings()
    ip = client_ip(request)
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
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.",
            clear_cookies=_CLEAR_CUSTOMER_COOKIE,
        )

    session_id, user_id = lookup
    user = await session.get(User, user_id)
    if user is None:
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Tài khoản không tồn tại.",
            clear_cookies=_CLEAR_CUSTOMER_COOKIE,
        )
    if user.is_suspended:
        raise AppError(
            status_code=403,
            code=ErrorCode.ACCOUNT_SUSPENDED,
            message="Tài khoản đang bị tạm khóa. Vui lòng liên hệ quản trị viên.",
            clear_cookies=_CLEAR_CUSTOMER_COOKIE,
        )
    if not user.email_verified:
        raise AppError(
            status_code=403,
            code=ErrorCode.EMAIL_NOT_VERIFIED,
            message="Tài khoản chưa xác nhận email. Vui lòng nhập mã xác nhận để kích hoạt.",
            clear_cookies=_CLEAR_CUSTOMER_COOKIE,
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
            raise AppError(
                status_code=401,
                code=ErrorCode.UNAUTHORIZED,
                message="Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.",
                clear_cookies=_CLEAR_CUSTOMER_COOKIE,
            )
        if sess.revoked_at is not None and sess.rotated_at is None:
            raise AppError(
                status_code=401,
                code=ErrorCode.UNAUTHORIZED,
                message="Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.",
                clear_cookies=_CLEAR_CUSTOMER_COOKIE,
            )

        if sess.rotated_at is not None:
            elapsed = (now - sess.rotated_at).total_seconds()
            if elapsed <= settings.refresh_grace_window_seconds:
                new_raw_refresh = None
            else:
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
            session.add(
                UserSession(
                    user_id=user.id,
                    refresh_token_hash=sha256_hex(new_raw_refresh),
                    user_agent=request.headers.get("User-Agent", sess.user_agent)[:300],
                    ip_address=client_ip(request),
                    expires_at=now + timedelta(days=settings.refresh_token_expire_days),
                    rotated_at=None,
                    revoked_at=None,
                )
            )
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
        await disconnect_user_ws(request, user.id)
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.",
            details={"reason": "refresh_token_reuse"},
            clear_cookies=_CLEAR_CUSTOMER_COOKIE,
        )

    if new_raw_refresh is not None:
        set_refresh_cookie(response, new_raw_refresh, settings)

    access_token = create_access_token(
        user_id=user.id,
        email=user.email,
        audience=AUDIENCE_CUSTOMER,
        settings=settings,
    )
    quota_dict = await quota_guard.get_user_quota_snapshot(session, user)
    return AuthTokenResponse(
        access_token=access_token,
        expires_in=settings.access_token_expire_minutes * 60,
        user=UserProfile.model_validate(user),
        quota=QuotaSnapshot.model_validate(quota_dict),
    )


async def logout_customer(
    response: Response,
    authorization: str | None,
    svs_refresh: str | None,
    session: AsyncSession,
) -> MessageResponse:
    settings = get_settings()
    if authorization and authorization.startswith("Bearer "):
        raw_token = authorization[7:].strip()
        if raw_token:
            try:
                tok_payload = decode_access_token(raw_token, expected_audience=AUDIENCE_CUSTOMER, settings=settings)
                await revoke_jti(str(tok_payload.get("jti") or ""), tok_payload.get("exp"), settings=settings)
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


async def get_customer_me(current_user: User, session: AsyncSession) -> MeResponse:
    quota_dict = await quota_guard.get_user_quota_snapshot(session, current_user)
    return MeResponse(
        user=UserProfile.model_validate(current_user),
        quota=QuotaSnapshot.model_validate(quota_dict),
    )


async def issue_customer_ws_ticket(current_user: User) -> WsTicketResponse:
    settings = get_settings()
    ticket = generate_opaque_token(24)
    redis_q = get_redis_queue(settings)
    key = settings.prefixed_key(f"ws_ticket:{ticket}")
    await redis_q.set(key, str(current_user.id), ex=settings.ws_ticket_ttl_seconds)
    return WsTicketResponse(ticket=ticket, expires_in=settings.ws_ticket_ttl_seconds)
