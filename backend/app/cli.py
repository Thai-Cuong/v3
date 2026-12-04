"""Admin management CLI (`python -m app.cli ...`) & idempotent startup bootstrap."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import sys
from datetime import UTC, datetime

from sqlalchemy import func, select, update

from app.core.config import Settings, get_settings
from app.core.constants import ADMIN_ROLE_OPERATOR, ADMIN_ROLE_SUPER, AUDIT_TARGET_ADMIN, VALID_ADMIN_ROLES
from app.core.database import close_db, get_session_factory, init_db
from app.core.redis_client import close_redis, init_redis
from app.core.security import hash_password, normalize_email
from app.core.security_guard import revoke_all_admin_tokens
from app.models.admin import AdminAuditLog, AdminSession, AdminUser

logger = logging.getLogger(__name__)


def _validate_admin_password(password: str) -> str:
    if len(password) < 8:
        raise ValueError("Mật khẩu quản trị phải có tối thiểu 8 ký tự.")
    return password


async def bootstrap_admin_if_configured(settings: Settings | None = None) -> AdminUser | None:
    """Idempotently create the initial `super_admin` from env vars if `admin_users` has 0 active admins."""
    cfg = settings or get_settings()
    email = normalize_email(cfg.bootstrap_admin_email or "")
    password = cfg.bootstrap_admin_password or ""
    if not email or not password:
        return None
    _validate_admin_password(password)

    factory = get_session_factory(cfg)
    async with factory() as session:
        active_count = int(
            (
                await session.execute(
                    select(func.count(AdminUser.id)).where(AdminUser.is_active.is_(True))
                )
            ).scalar_one()
            or 0
        )
        if active_count > 0:
            return None

        existing = (
            await session.execute(select(AdminUser).where(AdminUser.email == email))
        ).scalar_one_or_none()
        if existing is not None:
            if not existing.is_active:
                logger.warning(
                    "Bootstrap admin email '%s' exists but is INACTIVE while 0 active admins exist — run CLI to create or reactivate an admin.",
                    email,
                )
            return existing

        admin = AdminUser(
            email=email,
            password_hash=hash_password(password),
            full_name=(cfg.bootstrap_admin_name or "Super Admin").strip() or "Super Admin",
            role=ADMIN_ROLE_SUPER,
            is_active=True,
        )
        session.add(admin)
        await session.commit()
        await session.refresh(admin)
        logger.info("Bootstrapped initial super_admin account: %s", email)
        return admin


async def create_admin_account(
    *,
    email: str,
    password: str,
    role: str = ADMIN_ROLE_SUPER,
    full_name: str = "",
) -> AdminUser:
    norm_email = normalize_email(email)
    if not norm_email or "@" not in norm_email:
        raise ValueError("Email quản trị không hợp lệ.")
    _validate_admin_password(password)
    clean_role = role.strip().lower()
    if clean_role not in VALID_ADMIN_ROLES:
        raise ValueError(f"Vai trò phải thuộc {sorted(VALID_ADMIN_ROLES)}.")

    factory = get_session_factory()
    async with factory() as session:
        existing = (
            await session.execute(select(AdminUser).where(AdminUser.email == norm_email))
        ).scalar_one_or_none()
        if existing is not None:
            raise ValueError(f"Admin với email '{norm_email}' đã tồn tại.")
        admin = AdminUser(
            email=norm_email,
            password_hash=hash_password(password),
            full_name=full_name.strip() or ("Super Admin" if clean_role == ADMIN_ROLE_SUPER else "Operator"),
            role=clean_role,
            is_active=True,
        )
        session.add(admin)
        await session.flush()
        session.add(
            AdminAuditLog(
                admin_id=None,
                action="cli.admin.create",
                target_type=AUDIT_TARGET_ADMIN,
                target_id=str(admin.id),
                after_json={"email": admin.email, "role": admin.role, "is_active": admin.is_active},
                reason="Created via CLI",
                ip_address="cli",
            )
        )
        await session.commit()
        await session.refresh(admin)
        return admin


async def reset_admin_password(*, email: str, password: str) -> AdminUser:
    norm_email = normalize_email(email)
    _validate_admin_password(password)
    now = datetime.now(UTC)
    factory = get_session_factory()
    async with factory() as session:
        admin = (
            await session.execute(select(AdminUser).where(AdminUser.email == norm_email).with_for_update())
        ).scalar_one_or_none()
        if admin is None:
            raise ValueError(f"Không tìm thấy admin '{norm_email}'.")
        admin.password_hash = hash_password(password)
        admin.failed_login_count = 0
        admin.locked_until = None
        admin.updated_at = now
        await session.execute(
            update(AdminSession)
            .where(AdminSession.admin_id == admin.id, AdminSession.revoked_at.is_(None))
            .values(revoked_at=now, rotated_at=None)
        )
        session.add(
            AdminAuditLog(
                admin_id=None,
                action="cli.admin.reset_password",
                target_type=AUDIT_TARGET_ADMIN,
                target_id=str(admin.id),
                reason="Password reset via CLI",
                ip_address="cli",
            )
        )
        await session.commit()
        await session.refresh(admin)
    try:
        await revoke_all_admin_tokens(admin.id)
    except Exception:
        logger.warning("Could not revoke admin tokens in Redis during CLI password reset for %s", norm_email)
    return admin


async def disable_admin_account(*, email: str) -> AdminUser:
    norm_email = normalize_email(email)
    now = datetime.now(UTC)
    factory = get_session_factory()
    async with factory() as session:
        admin = (
            await session.execute(select(AdminUser).where(AdminUser.email == norm_email).with_for_update())
        ).scalar_one_or_none()
        if admin is None:
            raise ValueError(f"Không tìm thấy admin '{norm_email}'.")
        if admin.role == ADMIN_ROLE_SUPER and admin.is_active:
            active_supers = list(
                (
                    await session.execute(
                        select(AdminUser.id)
                        .where(AdminUser.role == ADMIN_ROLE_SUPER, AdminUser.is_active.is_(True))
                        .order_by(AdminUser.id)
                        .with_for_update()
                    )
                ).scalars().all()
            )
            if len(active_supers) <= 1:
                raise ValueError("Không thể vô hiệu hóa Super Admin duy nhất còn lại.")
        admin.is_active = False
        admin.updated_at = now
        await session.execute(
            update(AdminSession)
            .where(AdminSession.admin_id == admin.id, AdminSession.revoked_at.is_(None))
            .values(revoked_at=now, rotated_at=None)
        )
        session.add(
            AdminAuditLog(
                admin_id=None,
                action="cli.admin.disable",
                target_type=AUDIT_TARGET_ADMIN,
                target_id=str(admin.id),
                before_json={"is_active": True},
                after_json={"is_active": False},
                reason="Disabled via CLI",
                ip_address="cli",
            )
        )
        await session.commit()
        await session.refresh(admin)
    try:
        await revoke_all_admin_tokens(admin.id)
    except Exception:
        logger.warning("Could not revoke admin tokens in Redis during CLI disable for %s", norm_email)
    return admin


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="SVS V3 Admin Management CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_create = sub.add_parser("create-admin", help="Create a new AdminUser account")
    p_create.add_argument("--email", required=True)
    p_create.add_argument("--password", required=True)
    p_create.add_argument("--role", default=ADMIN_ROLE_SUPER, choices=[ADMIN_ROLE_SUPER, ADMIN_ROLE_OPERATOR])
    p_create.add_argument("--full-name", default="")

    p_reset = sub.add_parser("reset-admin-password", help="Reset an AdminUser password and revoke sessions")
    p_reset.add_argument("--email", required=True)
    p_reset.add_argument("--password", required=True)

    p_disable = sub.add_parser("disable-admin", help="Disable an AdminUser account (soft deactivate)")
    p_disable.add_argument("--email", required=True)
    return parser


async def _run_cli(args: argparse.Namespace) -> int:
    cfg = get_settings()
    init_db(cfg)
    with contextlib.suppress(Exception):
        init_redis(cfg)
    try:
        if args.command == "create-admin":
            admin = await create_admin_account(
                email=args.email,
                password=args.password,
                role=args.role,
                full_name=args.full_name,
            )
            print(f"Created admin {admin.email} (id={admin.id}, role={admin.role})")
        elif args.command == "reset-admin-password":
            admin = await reset_admin_password(email=args.email, password=args.password)
            print(f"Reset password for admin {admin.email} (id={admin.id})")
        elif args.command == "disable-admin":
            admin = await disable_admin_account(email=args.email)
            print(f"Disabled admin {admin.email} (id={admin.id})")
        return 0
    finally:
        await close_redis()
        await close_db()


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        return asyncio.run(_run_cli(args))
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
