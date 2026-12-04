"""Isolated Admin Authentication, Refresh Rotation, Password Change, and Admin Accounts service."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.constants import ADMIN_ROLE_SUPER, AUDIENCE_ADMIN, AUDIT_TARGET_ADMIN
from app.core.errors import AppError, ErrorCode
from app.core.redis_client import check_rate_limit
from app.core.security import (
    create_access_token,
    decode_access_token,
    generate_opaque_token,
    hash_password_async,
    normalize_email,
    sha256_hex,
    verify_password_async,
)
from app.core.security_guard import revoke_all_admin_tokens, revoke_jti
from app.models.admin import AdminSession, AdminUser
from app.schemas.admin import (
    AdminCreateRequest,
    AdminListResponse,
    AdminProfile,
    AdminTokenResponse,
    AdminUpdateRequest,
)
from app.services.admin.admin_audit_service import record_admin_audit


async def _enforce_rl(key: str, limit: int, window_sec: int, message: str, settings: Settings) -> None:
    res = await check_rate_limit(key=key, limit=limit, window_seconds=window_sec, settings=settings)
    if not res.allowed:
        raise AppError(
            status_code=429,
            code=ErrorCode.RATE_LIMIT_EXCEEDED,
            message=message,
            details={"retry_after_sec": res.retry_after_sec, "limit": res.limit},
        )


async def admin_login(
    session: AsyncSession,
    *,
    email: str,
    password: str,
    ip: str,
    user_agent: str,
) -> tuple[AdminTokenResponse, str]:
    settings = get_settings()
    norm_email = normalize_email(email)
    await _enforce_rl(
        f"admin_login:ip:{ip}",
        limit=20,
        window_sec=900,
        message="Quá nhiều lần đăng nhập quản trị thất bại. Vui lòng thử lại sau.",
        settings=settings,
    )

    now = datetime.now(UTC)
    admin = (await session.execute(select(AdminUser).where(AdminUser.email == norm_email))).scalar_one_or_none()
    if admin is None:
        raise AppError(
            status_code=401,
            code=ErrorCode.INVALID_CREDENTIALS,
            message="Email hoặc mật khẩu quản trị không đúng.",
        )
    if not admin.is_active:
        raise AppError(
            status_code=403,
            code=ErrorCode.ADMIN_REQUIRED,
            message="Tài khoản quản trị đã bị vô hiệu hóa.",
        )
    if admin.locked_until is not None and admin.locked_until > now:
        raise AppError(
            status_code=429,
            code=ErrorCode.ACCOUNT_LOCKED,
            message="Tài khoản quản trị đang bị tạm khóa do nhập sai mật khẩu quá 5 lần.",
            details={"locked_until": admin.locked_until.isoformat()},
        )

    admin_id = admin.id
    pw_hash = admin.password_hash
    await session.rollback()

    pw_ok = await verify_password_async(pw_hash, password)
    locked_admin = (
        await session.execute(
            select(AdminUser)
            .where(AdminUser.id == admin_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if locked_admin is None or not locked_admin.is_active:
        raise AppError(
            status_code=403,
            code=ErrorCode.ADMIN_REQUIRED,
            message="Tài khoản quản trị không hợp lệ.",
        )

    now = datetime.now(UTC)
    if locked_admin.locked_until is not None and locked_admin.locked_until > now:
        await session.commit()
        raise AppError(
            status_code=429,
            code=ErrorCode.ACCOUNT_LOCKED,
            message="Tài khoản quản trị đang bị tạm khóa do nhập sai mật khẩu quá 5 lần.",
            details={"locked_until": locked_admin.locked_until.isoformat()},
        )
    if locked_admin.locked_until is not None and locked_admin.locked_until <= now:
        locked_admin.failed_login_count = 0
        locked_admin.locked_until = None

    if not pw_ok:
        locked_admin.failed_login_count += 1
        locked_admin.updated_at = now
        if locked_admin.failed_login_count > settings.login_max_failed_attempts:
            locked_admin.locked_until = now + timedelta(minutes=settings.login_lockout_minutes)
            await session.commit()
            raise AppError(
                status_code=429,
                code=ErrorCode.ACCOUNT_LOCKED,
                message="Tài khoản quản trị bị tạm khóa 15 phút do nhập sai mật khẩu quá 5 lần.",
                details={
                    "failed_login_count": locked_admin.failed_login_count,
                    "locked_until": locked_admin.locked_until.isoformat(),
                },
            )
        await session.commit()
        raise AppError(
            status_code=401,
            code=ErrorCode.INVALID_CREDENTIALS,
            message="Email hoặc mật khẩu quản trị không đúng.",
        )

    locked_admin.failed_login_count = 0
    locked_admin.locked_until = None
    locked_admin.last_login_at = now
    locked_admin.updated_at = now

    raw_refresh = generate_opaque_token(32)
    sess_row = AdminSession(
        admin_id=locked_admin.id,
        refresh_token_hash=sha256_hex(raw_refresh),
        user_agent=user_agent[:300],
        ip_address=ip[:64],
        expires_at=now + timedelta(days=settings.refresh_token_expire_days),
        rotated_at=None,
        revoked_at=None,
    )
    session.add(sess_row)
    await session.commit()
    await session.refresh(locked_admin)

    access_token = create_access_token(
        user_id=locked_admin.id,
        email=locked_admin.email,
        audience=AUDIENCE_ADMIN,
        role=locked_admin.role,
        settings=settings,
    )
    return (
        AdminTokenResponse(
            access_token=access_token,
            expires_in=settings.access_token_expire_minutes * 60,
            admin=AdminProfile.model_validate(locked_admin),
        ),
        raw_refresh,
    )


async def admin_refresh_session(
    session: AsyncSession,
    *,
    raw_refresh_cookie: str | None,
    ip: str,
    user_agent: str,
) -> tuple[AdminTokenResponse, str | None]:
    settings = get_settings()
    await _enforce_rl(
        f"admin_refresh:ip:{ip}",
        limit=60,
        window_sec=60,
        message="Quá nhiều yêu cầu làm mới phiên quản trị.",
        settings=settings,
    )
    if not raw_refresh_cookie:
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Phiên quản trị đã hết hạn. Vui lòng đăng nhập lại.",
        )

    token_hash = sha256_hex(raw_refresh_cookie)
    now = datetime.now(UTC)

    sess = (
        await session.execute(
            select(AdminSession).where(AdminSession.refresh_token_hash == token_hash).with_for_update()
        )
    ).scalar_one_or_none()
    if sess is None or sess.expires_at <= now:
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Phiên quản trị đã hết hạn. Vui lòng đăng nhập lại.",
        )

    admin = await session.get(AdminUser, sess.admin_id)
    if admin is None or not admin.is_active:
        raise AppError(
            status_code=403,
            code=ErrorCode.ADMIN_REQUIRED,
            message="Tài khoản quản trị đã bị vô hiệu hóa.",
        )

    if sess.revoked_at is not None and sess.rotated_at is None:
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Phiên quản trị đã bị thu hồi.",
        )

    new_raw_refresh: str | None = None
    reuse_detected = False
    if sess.rotated_at is not None:
        elapsed = (now - sess.rotated_at).total_seconds()
        if elapsed <= settings.refresh_grace_window_seconds:
            new_raw_refresh = None
        else:
            reuse_detected = True
            await session.execute(
                update(AdminSession)
                .where(AdminSession.admin_id == admin.id)
                .values(revoked_at=now, rotated_at=None)
            )
            record_admin_audit(
                session,
                admin_id=admin.id,
                action="admin.refresh_reuse_detected",
                target_type=AUDIT_TARGET_ADMIN,
                target_id=str(admin.id),
                reason="Refresh token reuse detected outside grace window",
                ip_address=ip,
            )
    else:
        sess.rotated_at = now
        new_raw_refresh = generate_opaque_token(32)
        session.add(
            AdminSession(
                admin_id=admin.id,
                refresh_token_hash=sha256_hex(new_raw_refresh),
                user_agent=(user_agent or sess.user_agent)[:300],
                ip_address=ip[:64],
                expires_at=now + timedelta(days=settings.refresh_token_expire_days),
                rotated_at=None,
                revoked_at=None,
            )
        )

    await session.commit()

    if reuse_detected:
        await revoke_all_admin_tokens(admin.id, settings=settings)
        raise AppError(
            status_code=401,
            code=ErrorCode.UNAUTHORIZED,
            message="Phát hiện tái sử dụng phiên quản trị bất thường. Vui lòng đăng nhập lại.",
            details={"reason": "refresh_token_reuse"},
        )

    access_token = create_access_token(
        user_id=admin.id,
        email=admin.email,
        audience=AUDIENCE_ADMIN,
        role=admin.role,
        settings=settings,
    )
    return (
        AdminTokenResponse(
            access_token=access_token,
            expires_in=settings.access_token_expire_minutes * 60,
            admin=AdminProfile.model_validate(admin),
        ),
        new_raw_refresh,
    )


async def admin_logout(
    session: AsyncSession,
    *,
    authorization: str | None,
    raw_refresh_cookie: str | None,
) -> None:
    settings = get_settings()
    if authorization and authorization.startswith("Bearer "):
        raw_tok = authorization[7:].strip()
        if raw_tok:
            try:
                tok_payload = decode_access_token(raw_tok, expected_audience=AUDIENCE_ADMIN, settings=settings)
                await revoke_jti(
                    str(tok_payload.get("jti") or ""),
                    exp=int(tok_payload["exp"]) if tok_payload.get("exp") else None,
                    settings=settings,
                )
            except AppError:
                pass

    if raw_refresh_cookie:
        now = datetime.now(UTC)
        token_hash = sha256_hex(raw_refresh_cookie)
        await session.execute(
            update(AdminSession)
            .where(AdminSession.refresh_token_hash == token_hash)
            .values(revoked_at=now, rotated_at=None)
        )
        await session.commit()


async def admin_change_password(
    session: AsyncSession,
    *,
    admin: AdminUser,
    current_password: str,
    new_password: str,
    ip: str,
) -> None:
    pw_ok = await verify_password_async(admin.password_hash, current_password)
    if not pw_ok:
        raise AppError(
            status_code=401,
            code=ErrorCode.INVALID_CREDENTIALS,
            message="Mật khẩu hiện tại không đúng.",
        )

    now = datetime.now(UTC)
    db_admin = await session.get(AdminUser, admin.id)
    if db_admin is None or not db_admin.is_active:
        raise AppError(status_code=403, code=ErrorCode.ADMIN_REQUIRED, message="Tài khoản quản trị không hợp lệ.")

    db_admin.password_hash = await hash_password_async(new_password)
    db_admin.updated_at = now
    await session.execute(
        update(AdminSession)
        .where(AdminSession.admin_id == db_admin.id, AdminSession.revoked_at.is_(None))
        .values(revoked_at=now, rotated_at=None)
    )
    record_admin_audit(
        session,
        admin_id=db_admin.id,
        action="admin.change_password",
        target_type=AUDIT_TARGET_ADMIN,
        target_id=str(db_admin.id),
        ip_address=ip,
    )
    await session.commit()
    await revoke_all_admin_tokens(db_admin.id)


async def list_admin_accounts(session: AsyncSession) -> AdminListResponse:
    rows = list((await session.execute(select(AdminUser).order_by(AdminUser.created_at.asc()))).scalars().all())
    return AdminListResponse(items=[AdminProfile.model_validate(a) for a in rows], total=len(rows))


async def create_admin_account_via_api(
    session: AsyncSession,
    *,
    actor: AdminUser,
    payload: AdminCreateRequest,
    ip: str,
) -> AdminProfile:
    norm_email = normalize_email(str(payload.email))
    existing = (await session.execute(select(AdminUser).where(AdminUser.email == norm_email))).scalar_one_or_none()
    if existing is not None:
        raise AppError(
            status_code=409,
            code=ErrorCode.CONFLICT,
            message=f"Tài khoản quản trị '{norm_email}' đã tồn tại.",
        )

    new_admin = AdminUser(
        email=norm_email,
        password_hash=await hash_password_async(payload.password),
        full_name=payload.full_name.strip() or ("Super Admin" if payload.role == ADMIN_ROLE_SUPER else "Operator"),
        role=payload.role,
        is_active=True,
    )
    session.add(new_admin)
    await session.flush()

    record_admin_audit(
        session,
        admin_id=actor.id,
        action="admin.create",
        target_type=AUDIT_TARGET_ADMIN,
        target_id=str(new_admin.id),
        after_json={"email": new_admin.email, "role": new_admin.role, "is_active": new_admin.is_active},
        ip_address=ip,
    )
    await session.commit()
    await session.refresh(new_admin)
    return AdminProfile.model_validate(new_admin)


async def update_admin_account_via_api(
    session: AsyncSession,
    *,
    actor: AdminUser,
    target_admin_id: uuid.UUID,
    payload: AdminUpdateRequest,
    ip: str,
) -> AdminProfile:
    target = await session.get(AdminUser, target_admin_id)
    if target is None:
        raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy tài khoản quản trị.")

    if target.id == actor.id and payload.is_active is False:
        raise AppError(
            status_code=400,
            code=ErrorCode.BAD_REQUEST,
            message="Không thể tự vô hiệu hóa chính tài khoản Super Admin đang đăng nhập.",
        )

    before = {"full_name": target.full_name, "role": target.role, "is_active": target.is_active}
    now = datetime.now(UTC)

    if payload.full_name is not None:
        target.full_name = payload.full_name.strip()
    if payload.role is not None:
        if target.role == ADMIN_ROLE_SUPER and payload.role != ADMIN_ROLE_SUPER:
            active_supers = int(
                (
                    await session.execute(
                        select(func.count(AdminUser.id)).where(
                            AdminUser.role == ADMIN_ROLE_SUPER,
                            AdminUser.is_active.is_(True),
                        )
                    )
                ).scalar_one()
                or 0
            )
            if active_supers <= 1:
                raise AppError(
                    status_code=400,
                    code=ErrorCode.BAD_REQUEST,
                    message="Phải duy trì ít nhất 1 Super Admin đang hoạt động.",
                )
        target.role = payload.role

    deactivated = False
    if payload.is_active is not None:
        if not payload.is_active and target.role == ADMIN_ROLE_SUPER and target.is_active:
            active_supers = int(
                (
                    await session.execute(
                        select(func.count(AdminUser.id)).where(
                            AdminUser.role == ADMIN_ROLE_SUPER,
                            AdminUser.is_active.is_(True),
                        )
                    )
                ).scalar_one()
                or 0
            )
            if active_supers <= 1:
                raise AppError(
                    status_code=400,
                    code=ErrorCode.BAD_REQUEST,
                    message="Không thể vô hiệu hóa Super Admin duy nhất còn lại.",
                )
        target.is_active = payload.is_active
        deactivated = not payload.is_active

    target.updated_at = now
    if deactivated:
        await session.execute(
            update(AdminSession)
            .where(AdminSession.admin_id == target.id, AdminSession.revoked_at.is_(None))
            .values(revoked_at=now, rotated_at=None)
        )

    after = {"full_name": target.full_name, "role": target.role, "is_active": target.is_active}
    record_admin_audit(
        session,
        admin_id=actor.id,
        action="admin.update",
        target_type=AUDIT_TARGET_ADMIN,
        target_id=str(target.id),
        before_json=before,
        after_json=after,
        reason=payload.reason,
        ip_address=ip,
    )
    await session.commit()
    await session.refresh(target)

    if deactivated:
        await revoke_all_admin_tokens(target.id)
    return AdminProfile.model_validate(target)
