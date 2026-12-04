"""Phase 1 Refactor Acceptance & Unit Tests (TC-R1.1 -> TC-R1.12).

Runs on real PostgreSQL 16 (`svs_migrator` + `svs_app` NOSUPERUSER NOBYPASSRLS)
and real Dual Redis (`redis-queue` + `redis-cache`).
"""

from __future__ import annotations

import ast
import asyncio
import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cli import (
    bootstrap_admin_if_configured,
    create_admin_account,
    disable_admin_account,
    reset_admin_password,
)
from app.core.config import Settings, clear_settings_cache, get_settings
from app.core.constants import ADMIN_REFRESH_COOKIE_NAME, REFRESH_COOKIE_NAME
from app.core.database import (
    call_admin_get_customer_workspace,
    call_admin_get_usage_summary,
    call_admin_list_global_shopee_accounts,
    call_admin_list_users_overview,
    call_admin_manage_plan,
    call_admin_record_customer_notice,
    call_admin_release_shopee_uid,
    call_admin_revoke_customer_sessions,
    with_tenant_tx,
)
from app.core.errors import ErrorCode
from app.core.quota import quota_guard, vn_today
from app.core.security import hash_password, verify_password
from app.models.admin import AdminAuditLog, AdminSession, AdminUser
from app.models.auth import EmailOutbox, User
from app.models.publishing import PublishJob, PublishJobTransition, UserSetting
from app.models.shopee import ShopeeAccount, ShopeeUidRegistry
from app.models.studio import MixPreset
from app.services.settings import settings_service
from tests.conftest import BACKEND_DIR, V3_ROOT, AdminFactory, get_test_migration_url


def _run_alembic(*args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["MIGRATION_DATABASE_URL"] = get_test_migration_url()
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


# =============================================================================
# TC-R1.1: 33 Tables (9 Global + 24 FORCE RLS), Clean Columns, No users.role
# =============================================================================


async def test_tc_r1_1_schema_33_tables_columns_constraints_and_no_outbox_retry(
    migrator_session: AsyncSession,
) -> None:
    rows = (
        await migrator_session.execute(
            text(
                """
                SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relname <> 'alembic_version'
                """
            )
        )
    ).mappings().all()
    assert len(rows) == 33
    rls_tables = {str(r["relname"]) for r in rows if r["relrowsecurity"] and r["relforcerowsecurity"]}
    global_tables = {str(r["relname"]) for r in rows if not r["relrowsecurity"]}
    assert len(rls_tables) == 24
    assert global_tables == {
        "plans",
        "users",
        "email_tokens",
        "email_outbox",
        "shopee_uid_registry",
        "prewarmed_profiles",
        "admin_users",
        "admin_sessions",
        "admin_audit_logs",
    }

    async def _cols(table_name: str) -> set[str]:
        res = await migrator_session.execute(
            text(
                """
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = :t
                """
            ),
            {"t": table_name},
        )
        return {str(c) for c in res.scalars().all()}

    users_cols = await _cols("users")
    assert "role" not in users_cols
    assert "suspended_reason" in users_cols

    users_constraints = set(
        (
            await migrator_session.execute(
                text(
                    """
                    SELECT conname FROM pg_constraint
                    WHERE conrelid = 'public.users'::regclass
                    """
                )
            )
        ).scalars().all()
    )
    assert "users_role_check" not in users_constraints
    assert "ck_users_role" not in users_constraints

    plans_cols = await _cols("plans")
    assert {"duration_days", "fair_use_json", "updated_at"}.issubset(plans_cols)
    assert "extra_limits_json" not in plans_cols

    outbox_cols = await _cols("email_outbox")
    assert not ({"retry_count", "next_retry_at", "body_enc"} & outbox_cols)

    pj_cols = await _cols("publish_jobs")
    assert {"target_machine_id", "preset_id"}.issubset(pj_cols)

    camp_cols = await _cols("publish_campaigns")
    assert "last_scheduled_date" in camp_cols

    mp_constraints = set(
        (
            await migrator_session.execute(
                text(
                    """
                    SELECT conname FROM pg_constraint
                    WHERE conrelid = 'public.mix_presets'::regclass AND contype = 'u'
                    """
                )
            )
        ).scalars().all()
    )
    assert "uq_mix_presets_user_id" in mp_constraints


# =============================================================================
# TC-R1.2: Least-Privilege GRANT Matrix for `svs_app`
# =============================================================================


async def test_tc_r1_2_svs_app_grant_matrix_append_only_audit_and_no_hard_delete(
    db_session: AsyncSession,
    admin_user: tuple[AdminUser, str, str],
    user_a: tuple[User, str, str],
) -> None:
    adm, _, _ = admin_user
    u_a, _, _ = user_a
    adm_id = adm.id
    u_a_id = u_a.id

    # INSERT + SELECT on admin_audit_logs succeeds
    log_row = AdminAuditLog(
        admin_id=adm_id,
        action="system.test",
        target_type="system",
        target_id="grant-check",
        reason="TC-R1.2",
        ip_address="127.0.0.1",
    )
    db_session.add(log_row)
    await db_session.commit()
    await db_session.refresh(log_row)
    log_id = log_row.id
    fetched = await db_session.get(AdminAuditLog, log_id)
    assert fetched is not None

    # UPDATE & DELETE on admin_audit_logs MUST be rejected
    with pytest.raises(DBAPIError):
        await db_session.execute(
            text("UPDATE admin_audit_logs SET reason = 'tampered' WHERE id = :id"),
            {"id": log_id},
        )
    await db_session.rollback()

    with pytest.raises(DBAPIError):
        await db_session.execute(text("DELETE FROM admin_audit_logs WHERE id = :id"), {"id": log_id})
    await db_session.rollback()

    # DELETE on admin_users & users MUST be rejected
    with pytest.raises(DBAPIError):
        await db_session.execute(text("DELETE FROM admin_users WHERE id = :id"), {"id": adm_id})
    await db_session.rollback()

    with pytest.raises(DBAPIError):
        await db_session.execute(text("DELETE FROM users WHERE id = :id"), {"id": u_a_id})
    await db_session.rollback()

    # Direct UPDATE on plans & DELETE on alembic_version MUST be rejected
    with pytest.raises(DBAPIError):
        await db_session.execute(text("UPDATE plans SET display_name = 'Hacked' WHERE code = 'free'"))
    await db_session.rollback()

    with pytest.raises(DBAPIError):
        await db_session.execute(text("DELETE FROM alembic_version"))
    await db_session.rollback()


# =============================================================================
# TC-R1.3: Non-Destructive Migration 004 -> 005 & Composite FK PG16
# =============================================================================


async def test_tc_r1_3_non_destructive_004_to_005_and_composite_fk_preset(
    db_session: AsyncSession,
    migrator_session: AsyncSession,
    user_a: tuple[User, str, str],
    user_b: tuple[User, str, str],
) -> None:
    # 1. Downgrade to 004, seed a users(role='admin') + 6 child tables, upgrade to 005 -> 0 rows lost!
    p_down = await asyncio.to_thread(_run_alembic, "downgrade", "004_drop_account_group_name")
    assert p_down.returncode == 0, p_down.stdout

    legacy_uid = uuid.uuid4()
    try:
        await migrator_session.execute(
            text(
                """
                INSERT INTO users (id, email, password_hash, name, role, email_verified, plan_code)
                VALUES (:uid, 'legacy_admin@test.local', :ph, 'Legacy Admin', 'admin', TRUE, 'vip3')
                """
            ),
            {"uid": legacy_uid, "ph": hash_password("LegacyPass123!")},
        )
        acc_id = uuid.uuid4()
        ch_id = uuid.uuid4()
        await migrator_session.execute(
            text("INSERT INTO shopee_accounts (id, user_id, name, spc_u) VALUES (:id, :uid, 'Legacy Shop', '8007770001')"),
            {"id": acc_id, "uid": legacy_uid},
        )
        await migrator_session.execute(
            text("INSERT INTO tiktok_channels (id, user_id, handle) VALUES (:id, :uid, 'legacy_ch')"),
            {"id": ch_id, "uid": legacy_uid},
        )
        await migrator_session.execute(
            text(
                """
                INSERT INTO tiktok_videos (user_id, channel_id, video_id, description)
                VALUES (:uid, :cid, '7490000000000000001', 'Legacy Video')
                """
            ),
            {"uid": legacy_uid, "cid": ch_id},
        )
        await migrator_session.execute(
            text(
                """
                INSERT INTO publish_jobs (user_id, account_id, status, target_date)
                VALUES (:uid, :aid, 'SCHEDULED', CURRENT_DATE)
                """
            ),
            {"uid": legacy_uid, "aid": acc_id},
        )
        await migrator_session.execute(
            text("INSERT INTO user_settings (user_id, key, value_json) VALUES (:uid, 'theme', '\"dark\"'::jsonb)"),
            {"uid": legacy_uid},
        )
        await migrator_session.execute(
            text(
                """
                INSERT INTO email_tokens (user_id, purpose, token_hash, expires_at)
                VALUES (:uid, 'verify_email', 'legacy_hash_004', NOW() + INTERVAL '15 minutes')
                """
            ),
            {"uid": legacy_uid},
        )
        await migrator_session.commit()
    finally:
        p_up = await asyncio.to_thread(_run_alembic, "upgrade", "head")
        assert p_up.returncode == 0, p_up.stdout

    for tbl in (
        "users",
        "shopee_accounts",
        "tiktok_channels",
        "tiktok_videos",
        "publish_jobs",
        "user_settings",
        "email_tokens",
    ):
        col = "id" if tbl == "users" else "user_id"
        cnt = int(
            (
                await migrator_session.execute(
                    text(f"SELECT COUNT(*) FROM {tbl} WHERE {col} = :uid"),
                    {"uid": legacy_uid},
                )
            ).scalar_one()
        )
        assert cnt == 1, f"Migration 004->005 lost row in {tbl}!"

    # 2. Composite FK on publish_jobs(user_id, preset_id) -> mix_presets(user_id, id) ON DELETE SET NULL (preset_id)
    u_a, _, _ = user_a
    u_b, _, _ = user_b

    async with with_tenant_tx(db_session, u_a.id):
        acc_a = ShopeeAccount(user_id=u_a.id, name="FK Shop A", spc_u="8007771111")
        preset_a = MixPreset(user_id=u_a.id, name="Preset A", params_json={"speed": 1.05})
        db_session.add_all([acc_a, preset_a])
        await db_session.flush()
        acc_a_id, preset_a_id = acc_a.id, preset_a.id

    async with with_tenant_tx(db_session, u_b.id):
        preset_b = MixPreset(user_id=u_b.id, name="Preset B", params_json={"speed": 1.1})
        db_session.add(preset_b)
        await db_session.flush()
        preset_b_id = preset_b.id

    # Cross-tenant preset reference MUST be rejected by PG composite FK!
    with pytest.raises(IntegrityError):
        async with with_tenant_tx(db_session, u_a.id):
            db_session.add(
                PublishJob(
                    user_id=u_a.id,
                    account_id=acc_a_id,
                    preset_id=preset_b_id,
                    status="QUEUED",
                    target_date=vn_today(),
                )
            )
            await db_session.flush()

    # Same-tenant preset succeeds; deleting MixPreset sets ONLY preset_id = NULL and preserves user_id!
    async with with_tenant_tx(db_session, u_a.id):
        job_a = PublishJob(
            user_id=u_a.id,
            account_id=acc_a_id,
            preset_id=preset_a_id,
            status="QUEUED",
            target_date=vn_today(),
        )
        db_session.add(job_a)
        await db_session.flush()
        job_a_id = job_a.id

    async with with_tenant_tx(db_session, u_a.id):
        pa = await db_session.get(MixPreset, preset_a_id)
        assert pa is not None
        await db_session.delete(pa)
        await db_session.flush()

    db_session.expire_all()
    async with with_tenant_tx(db_session, u_a.id):
        job_after = await db_session.get(PublishJob, job_a_id)
        assert job_after is not None
        assert job_after.user_id == u_a.id
        assert job_after.preset_id is None


# =============================================================================
# TC-R1.4: Full Migration Roundtrip 001 -> Head + Free Plan duration_days Backfill
# =============================================================================


async def test_tc_r1_4_alembic_downgrade_001_upgrade_head_backfills_duration_days(
    migrator_session: AsyncSession,
) -> None:
    p_down = await asyncio.to_thread(_run_alembic, "downgrade", "001_initial_v3_schema")
    assert p_down.returncode == 0, p_down.stdout

    p_up = await asyncio.to_thread(_run_alembic, "upgrade", "head")
    assert p_up.returncode == 0, p_up.stdout

    ver = (await migrator_session.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
    assert ver == "006_admin_workspace_enrichment"

    free_row = (
        await migrator_session.execute(
            text("SELECT duration_days, fair_use_json FROM plans WHERE code = 'free'")
        )
    ).mappings().one()
    assert free_row["duration_days"] == 30
    assert "duration_days" not in (free_row["fair_use_json"] or {})


# =============================================================================
# TC-R1.5: Bootstrap Admin Idempotency, CLI Commands & START_V3_LOCAL.bat Hygiene
# =============================================================================


async def test_tc_r1_5_bootstrap_admin_cli_and_bat_password_hygiene(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    cfg = get_settings()
    boot_cfg = Settings(
        APP_ENV="local",
        DATABASE_URL=cfg.database_url,
        REDIS_QUEUE_URL=cfg.redis_queue_url,
        REDIS_CACHE_URL=cfg.redis_cache_url,
        REDIS_KEY_PREFIX=cfg.redis_key_prefix,
        JWT_SECRET=cfg.jwt_secret,
        SVS_MASTER_KEY=cfg.svs_master_key,
        INTERNAL_SECRET=cfg.internal_secret,
        SIGNER_POOL_SECRET=cfg.signer_pool_secret,
        SVS_BOOTSTRAP_ADMIN_EMAIL="boot@test.local",
        SVS_BOOTSTRAP_ADMIN_PASSWORD="BootPassword123!",
        SVS_BOOTSTRAP_ADMIN_NAME="Root Bootstrap",
    )

    first = await bootstrap_admin_if_configured(boot_cfg)
    assert first is not None
    assert first.email == "boot@test.local"
    assert first.role == "super_admin"

    # Second run is strictly idempotent (no duplicate created)
    second = await bootstrap_admin_if_configured(boot_cfg)
    assert second is None

    # Disabling the sole active super_admin via CLI must raise ValueError
    with pytest.raises(ValueError, match="Super Admin duy nhất"):
        await disable_admin_account(email="boot@test.local")

    # Real CLI subprocess (`python -m app.cli create-admin / reset-admin-password / disable-admin`)
    cli_env = os.environ.copy()
    cli_env.update(
        {
            "APP_ENV": "local",
            "DATABASE_URL": cfg.database_url,
            "REDIS_QUEUE_URL": cfg.redis_queue_url,
            "REDIS_CACHE_URL": cfg.redis_cache_url,
            "REDIS_KEY_PREFIX": cfg.redis_key_prefix,
            "JWT_SECRET": cfg.jwt_secret,
            "SVS_MASTER_KEY": cfg.svs_master_key,
            "INTERNAL_SECRET": cfg.internal_secret,
            "SIGNER_POOL_SECRET": cfg.signer_pool_secret,
        }
    )

    def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "app.cli", *args],
            cwd=str(BACKEND_DIR),
            env=cli_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    p_create = await asyncio.to_thread(
        _run_cli,
        "create-admin",
        "--email",
        "cli_op@test.local",
        "--password",
        "CliPassword123!",
        "--role",
        "operator",
        "--full-name",
        "CLI Operator",
    )
    assert p_create.returncode == 0, p_create.stdout

    # Login with initial CLI password succeeds
    lg_ok1 = await async_client.post(
        "/api/v3/admin/auth/login",
        json={"email": "cli_op@test.local", "password": "CliPassword123!"},
    )
    assert lg_ok1.status_code == 200

    p_reset = await asyncio.to_thread(
        _run_cli,
        "reset-admin-password",
        "--email",
        "cli_op@test.local",
        "--password",
        "NewCliPassword456!",
    )
    assert p_reset.returncode == 0, p_reset.stdout

    # Old password fails (401), new password succeeds (200)
    assert (
        await async_client.post(
            "/api/v3/admin/auth/login",
            json={"email": "cli_op@test.local", "password": "CliPassword123!"},
        )
    ).status_code == 401
    assert (
        await async_client.post(
            "/api/v3/admin/auth/login",
            json={"email": "cli_op@test.local", "password": "NewCliPassword456!"},
        )
    ).status_code == 200

    p_disable = await asyncio.to_thread(_run_cli, "disable-admin", "--email", "cli_op@test.local")
    assert p_disable.returncode == 0, p_disable.stdout

    # Disabled admin rejected with 403 ADMIN_REQUIRED
    lg_dis = await async_client.post(
        "/api/v3/admin/auth/login",
        json={"email": "cli_op@test.local", "password": "NewCliPassword456!"},
    )
    assert lg_dis.status_code == 403
    assert lg_dis.json()["error"]["code"] == ErrorCode.ADMIN_REQUIRED

    # Verify CLI actions were recorded in admin_audit_logs
    cli_audits = (
        await db_session.execute(select(AdminAuditLog.action).where(AdminAuditLog.ip_address == "cli"))
    ).scalars().all()
    assert {"cli.admin.create", "cli.admin.reset_password", "cli.admin.disable"}.issubset(set(cli_audits))

    # Also test helper functions directly remain clean
    helper_op = await create_admin_account(
        email="helper_op@test.local",
        password="HelperPassword123!",
        role="operator",
        full_name="Helper Op",
    )
    updated_helper = await reset_admin_password(email=helper_op.email, password="HelperPassword456!")
    assert verify_password(updated_helper.password_hash, "HelperPassword456!") is True
    assert (await disable_admin_account(email=helper_op.email)).is_active is False

    # START_V3_LOCAL.bat must clear SVS_BOOTSTRAP_ADMIN_PASSWORD in sub-shell & keep CRLF
    bat_bytes = (V3_ROOT / "START_V3_LOCAL.bat").read_bytes()
    assert b"\r\n" in bat_bytes
    assert b"\n" not in bat_bytes.replace(b"\r\n", b"")
    assert 'set "SVS_BOOTSTRAP_ADMIN_PASSWORD="' in bat_bytes.decode("utf-8", errors="replace")


# =============================================================================
# TC-R1.6: Cross-Audience JWT Isolation (403) & Missing/Bogus `aud` (401)
# =============================================================================


async def test_tc_r1_6_jwt_audience_strict_isolation(
    async_client: AsyncClient,
    user_a: tuple[User, str, str],
    admin_user: tuple[AdminUser, str, str],
) -> None:
    u_a, customer_jwt, _ = user_a
    adm, admin_jwt, _ = admin_user
    cfg = get_settings()

    # Customer JWT -> Admin endpoints = 403
    r_c2a = await async_client.get("/api/v3/admin/users", headers={"Authorization": f"Bearer {customer_jwt}"})
    assert r_c2a.status_code == 403
    assert r_c2a.json()["error"]["code"] == ErrorCode.ADMIN_REQUIRED

    # Admin JWT -> Customer endpoints = 403 (including accounts & ws-ticket)
    for method, path in (
        ("GET", "/api/v3/auth/me"),
        ("GET", "/api/v3/dashboard"),
        ("GET", "/api/v3/settings"),
        ("GET", "/api/v3/accounts"),
        ("POST", "/api/v3/auth/ws-ticket"),
    ):
        r_a2c = await async_client.request(method, path, headers={"Authorization": f"Bearer {admin_jwt}"})
        assert r_a2c.status_code == 403, f"Expected 403 for Admin JWT on {method} {path}, got {r_a2c.status_code}"
        assert r_a2c.json()["error"]["code"] == ErrorCode.FORBIDDEN

    # Legacy JWT with VALID `typ="access"` but missing/bogus `aud` -> MUST hit `aud` check and return 401 UNAUTHORIZED
    now = datetime.now(UTC)
    no_aud_tok = jwt.encode(
        {
            "sub": str(u_a.id),
            "email": u_a.email,
            "typ": "access",
            "jti": uuid.uuid4().hex,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=15)).timestamp()),
        },
        cfg.jwt_secret,
        algorithm="HS256",
    )
    bogus_aud_tok = jwt.encode(
        {
            "sub": str(adm.id),
            "email": adm.email,
            "aud": "mobile_partner",
            "typ": "access",
            "jti": uuid.uuid4().hex,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=15)).timestamp()),
        },
        cfg.jwt_secret,
        algorithm="HS256",
    )
    for tok in (no_aud_tok, bogus_aud_tok):
        rc = await async_client.get("/api/v3/auth/me", headers={"Authorization": f"Bearer {tok}"})
        assert rc.status_code == 401
        assert rc.json()["error"]["code"] == ErrorCode.UNAUTHORIZED
        ra = await async_client.get("/api/v3/admin/auth/me", headers={"Authorization": f"Bearer {tok}"})
        assert ra.status_code == 401
        assert ra.json()["error"]["code"] == ErrorCode.UNAUTHORIZED


# =============================================================================
# TC-R1.7: Dual Cookies (`svs_refresh` & `svs_admin_refresh`) Parallel Sessions
# =============================================================================


async def test_tc_r1_7_dual_cookies_parallel_sessions_and_independent_logout(
    async_client: AsyncClient,
    user_a: tuple[User, str, str],
    admin_user: tuple[AdminUser, str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    u_a, _, pass_u = user_a
    adm, _, pass_a = admin_user

    r_cu = await async_client.post("/api/v3/auth/login", json={"email": u_a.email, "password": pass_u})
    assert r_cu.status_code == 200
    c_customer = r_cu.cookies.get(REFRESH_COOKIE_NAME)
    assert c_customer
    set_cookie_cu = " ".join(r_cu.headers.get_list("set-cookie"))
    assert "Path=/api/v3/auth" in set_cookie_cu

    r_ad = await async_client.post("/api/v3/admin/auth/login", json={"email": adm.email, "password": pass_a})
    assert r_ad.status_code == 200
    c_admin = r_ad.cookies.get(ADMIN_REFRESH_COOKIE_NAME)
    assert c_admin
    set_cookie_ad = " ".join(r_ad.headers.get_list("set-cookie"))
    assert "Path=/api/v3/admin/auth" in set_cookie_ad

    # Parallel refresh works independently
    async_client.cookies.clear()
    ref_cu = await async_client.post("/api/v3/auth/refresh", cookies={REFRESH_COOKIE_NAME: c_customer})
    assert ref_cu.status_code == 200
    c_customer_2 = ref_cu.cookies.get(REFRESH_COOKIE_NAME) or c_customer

    async_client.cookies.clear()
    ref_ad = await async_client.post("/api/v3/admin/auth/refresh", cookies={ADMIN_REFRESH_COOKIE_NAME: c_admin})
    assert ref_ad.status_code == 200
    c_admin_2 = ref_ad.cookies.get(ADMIN_REFRESH_COOKIE_NAME) or c_admin

    # Logout Admin does NOT affect Customer session, and failed refresh actually emits Set-Cookie deletion header
    async_client.cookies.clear()
    lo_ad = await async_client.post("/api/v3/admin/auth/logout", cookies={ADMIN_REFRESH_COOKIE_NAME: c_admin_2})
    assert lo_ad.status_code == 200

    async_client.cookies.clear()
    ref_ad_dead = await async_client.post("/api/v3/admin/auth/refresh", cookies={ADMIN_REFRESH_COOKIE_NAME: c_admin_2})
    assert ref_ad_dead.status_code == 401
    dead_set_cookie = " ".join(ref_ad_dead.headers.get_list("set-cookie"))
    assert f"{ADMIN_REFRESH_COOKIE_NAME}=" in dead_set_cookie
    assert "Max-Age=0" in dead_set_cookie

    ref_cu_still_ok = await async_client.post("/api/v3/auth/refresh", cookies={REFRESH_COOKIE_NAME: c_customer_2})
    assert ref_cu_still_ok.status_code == 200
    c_customer_3 = ref_cu_still_ok.cookies.get(REFRESH_COOKIE_NAME) or c_customer_2

    # Logout Customer -> subsequent Customer /refresh returns 401 AND clears svs_refresh (Max-Age=0)
    async_client.cookies.clear()
    lo_cu = await async_client.post("/api/v3/auth/logout", cookies={REFRESH_COOKIE_NAME: c_customer_3})
    assert lo_cu.status_code == 200
    async_client.cookies.clear()
    ref_cu_dead = await async_client.post("/api/v3/auth/refresh", cookies={REFRESH_COOKIE_NAME: c_customer_3})
    assert ref_cu_dead.status_code == 401
    cu_dead_cookie = " ".join(ref_cu_dead.headers.get_list("set-cookie"))
    assert f"{REFRESH_COOKIE_NAME}=" in cu_dead_cookie
    assert "Max-Age=0" in cu_dead_cookie

    # HTTP 429 rate-limited refresh MUST NOT emit Max-Age=0 cookie deletion on either Customer or Admin
    from app.core.errors import AppError

    async def _always_429(*args: Any, **kwargs: Any) -> None:
        raise AppError(status_code=429, code=ErrorCode.RATE_LIMIT_EXCEEDED, message="Rate limited")

    monkeypatch.setattr("app.services.auth.customer_auth_service.enforce_rate_limit", _always_429)
    monkeypatch.setattr("app.services.admin.admin_auth_service._enforce_rl", _always_429)

    r_cu_429 = await async_client.post("/api/v3/auth/refresh", cookies={REFRESH_COOKIE_NAME: c_customer_3})
    assert r_cu_429.status_code == 429
    assert "Max-Age=0" not in " ".join(r_cu_429.headers.get_list("set-cookie"))

    r_ad_429 = await async_client.post("/api/v3/admin/auth/refresh", cookies={ADMIN_REFRESH_COOKIE_NAME: c_admin_2})
    assert r_ad_429.status_code == 429
    assert "Max-Age=0" not in " ".join(r_ad_429.headers.get_list("set-cookie"))


# =============================================================================
# TC-R1.8: `super_admin` vs `operator` RBAC + `/admin/admins` + `/admin/system/health`
# =============================================================================


async def test_tc_r1_8_super_admin_vs_operator_rbac_and_system_health(
    async_client: AsyncClient,
    db_session: AsyncSession,
    user_a: tuple[User, str, str],
    admin_user: tuple[AdminUser, str, str],
    operator_user: tuple[AdminUser, str, str],
) -> None:
    u_a, _, _ = user_a
    _, super_tok, _ = admin_user
    op, op_tok, _ = operator_user
    hdr_super = {"Authorization": f"Bearer {super_tok}"}
    hdr_op = {"Authorization": f"Bearer {op_tok}"}

    # Operator CAN read users, customer workspace, plans, system health, update customer plan & release UID
    assert (await async_client.get("/api/v3/admin/users", headers=hdr_op)).status_code == 200
    assert (await async_client.get(f"/api/v3/admin/users/{u_a.id}/workspace", headers=hdr_op)).status_code == 200
    assert (await async_client.get("/api/v3/admin/plans", headers=hdr_op)).status_code == 200
    health_res = await async_client.get("/api/v3/admin/system/health", headers=hdr_op)
    assert health_res.status_code == 200
    h_json = health_res.json()
    assert h_json["postgres_ok"] is True
    assert h_json["redis_queue_ok"] is True
    assert h_json["redis_cache_ok"] is True

    db_session.add(
        ShopeeUidRegistry(
            spc_u="8001818181",
            owner_user_id=u_a.id,
            device_profile_name="prof_op_rel",
            hw_model="SM-S918B",
        )
    )
    await db_session.commit()
    assert (await async_client.post("/api/v3/admin/shopee-uids/8001818181/release", headers=hdr_op)).status_code == 200

    assert (
        await async_client.patch(
            f"/api/v3/admin/users/{u_a.id}/plan",
            headers=hdr_op,
            json={"plan_code": "vip1"},
        )
    ).status_code == 200

    # Operator CANNOT mutate plans or manage admin accounts (HTTP 403 + direct SQL super_admin_required)
    assert (
        await async_client.post(
            "/api/v3/admin/plans",
            headers=hdr_op,
            json={
                "code": "op_blocked",
                "display_name": "Blocked",
                "max_shopee_accounts": 5,
                "daily_publish_per_account": 10,
                "daily_api_units_limit": 500,
                "max_tiktok_channels": 10,
                "max_desktop_devices": 2,
            },
        )
    ).status_code == 403
    assert (
        await async_client.patch("/api/v3/admin/plans/vip1", headers=hdr_op, json={"daily_api_units_limit": 500})
    ).status_code == 403
    assert (await async_client.delete("/api/v3/admin/plans/vip1", headers=hdr_op)).status_code == 403
    assert (await async_client.get("/api/v3/admin/admins", headers=hdr_op)).status_code == 403
    assert (
        await async_client.post(
            "/api/v3/admin/admins",
            headers=hdr_op,
            json={"email": "blocked_adm@test.local", "password": "Password123!", "role": "operator"},
        )
    ).status_code == 403
    assert (
        await async_client.patch(f"/api/v3/admin/admins/{op.id}", headers=hdr_op, json={"role": "super_admin"})
    ).status_code == 403

    with pytest.raises(DBAPIError, match="super_admin_required"):
        await call_admin_manage_plan(db_session, admin_id=op.id, op="update", code="vip1", daily_api_units_limit=555)
    await db_session.rollback()

    # Super Admin CAN manage admin accounts and CANNOT demote/disable the sole active super_admin
    super_admin_obj, _, _ = admin_user
    assert (
        await async_client.patch(
            f"/api/v3/admin/admins/{super_admin_obj.id}",
            headers=hdr_super,
            json={"role": "operator"},
        )
    ).status_code == 400
    assert (
        await async_client.patch(
            f"/api/v3/admin/admins/{super_admin_obj.id}",
            headers=hdr_super,
            json={"is_active": False},
        )
    ).status_code == 400

    created_adm = await async_client.post(
        "/api/v3/admin/admins",
        headers=hdr_super,
        json={"email": "new_op@test.local", "password": "NewOpPassword123!", "full_name": "New Op", "role": "operator"},
    )
    assert created_adm.status_code == 201, created_adm.text
    list_adm = await async_client.get("/api/v3/admin/admins", headers=hdr_super)
    assert list_adm.status_code == 200
    assert any(a["email"] == "new_op@test.local" for a in list_adm.json()["items"])


# =============================================================================
# TC-R1.9: Auto Audit Logs on All Sensitive Admin Mutations
# =============================================================================


async def test_tc_r1_9_admin_audit_logs_recorded_for_all_mutations(
    async_client: AsyncClient,
    db_session: AsyncSession,
    user_a: tuple[User, str, str],
    admin_user: tuple[AdminUser, str, str],
) -> None:
    u_a, _, _ = user_a
    _, super_tok, _ = admin_user
    hdr = {"Authorization": f"Bearer {super_tok}"}

    # Seed UID for release
    db_session.add(
        ShopeeUidRegistry(
            spc_u="8009998877",
            owner_user_id=u_a.id,
            device_profile_name="prof_audit_01",
            hw_model="SM-S918B",
        )
    )
    await db_session.commit()

    # 1. Customer plan/suspend mutation + unsuspend clears suspended_reason even if stale reason sent
    assert (
        await async_client.patch(
            f"/api/v3/admin/users/{u_a.id}/plan",
            headers=hdr,
            json={"plan_code": "vip2", "is_suspended": True, "suspended_reason": "Audit test", "reason": "Test lock"},
        )
    ).status_code == 200
    unsusp = await async_client.patch(
        f"/api/v3/admin/users/{u_a.id}/plan",
        headers=hdr,
        json={"is_suspended": False, "suspended_reason": "stale_should_be_cleared", "reason": "Unlock"},
    )
    assert unsusp.status_code == 200
    assert unsusp.json()["user"]["suspended_reason"] == ""

    # 2. Plan create, update & delete mutations
    assert (
        await async_client.post(
            "/api/v3/admin/plans",
            headers=hdr,
            json={
                "code": "audit_pro",
                "display_name": "Audit Pro",
                "max_shopee_accounts": 4,
                "daily_publish_per_account": 15,
                "daily_api_units_limit": 400,
                "max_tiktok_channels": 15,
                "max_desktop_devices": 2,
                "reason": "Launch audit plan",
            },
        )
    ).status_code == 201
    assert (
        await async_client.patch(
            "/api/v3/admin/plans/audit_pro",
            headers=hdr,
            json={"daily_api_units_limit": 555, "reason": "Bump quota"},
        )
    ).status_code == 200
    assert (
        await async_client.delete("/api/v3/admin/plans/audit_pro?reason=Retire+plan", headers=hdr)
    ).status_code == 200

    # 3. UID release mutation
    assert (
        await async_client.post("/api/v3/admin/shopee-uids/8009998877/release?reason=Move+shop", headers=hdr)
    ).status_code == 200

    # 4. Admin account creation & update
    created_op = await async_client.post(
        "/api/v3/admin/admins",
        headers=hdr,
        json={"email": "audit_op@test.local", "password": "AuditOpPass123!", "role": "operator"},
    )
    assert created_op.status_code == 201
    op_id = created_op.json()["id"]
    assert (
        await async_client.patch(
            f"/api/v3/admin/admins/{op_id}",
            headers=hdr,
            json={"full_name": "Updated Op", "reason": "Rename"},
        )
    ).status_code == 200

    logs_res = await async_client.get("/api/v3/admin/audit-logs?limit=50", headers=hdr)
    assert logs_res.status_code == 200
    items = logs_res.json()["items"]
    by_action = {it["action"]: it for it in items}
    for required_action in ("user.suspend", "user.update_plan", "plan.create", "plan.update", "plan.delete", "shopee_uid.release", "admin.create", "admin.update"):
        assert required_action in by_action, f"Missing audit log for {required_action}"
        row = by_action[required_action]
        assert row["admin_id"] == str(admin_user[0].id)
        assert row["target_id"]
        assert row["ip_address"]
    assert by_action["plan.update"]["before_json"]["daily_api_units_limit"] == 400
    assert by_action["plan.update"]["after_json"]["daily_api_units_limit"] == 555
    assert by_action["plan.update"]["reason"] == "Bump quota"
    assert by_action["plan.delete"]["reason"] == "Retire plan"
    assert by_action["shopee_uid.release"]["reason"] == "Move shop"


# =============================================================================
# TC-R1.10: All 8 Admin SECURITY DEFINER Functions + AST Zero `with_tenant_tx`
# =============================================================================


async def test_tc_r1_10_all_8_admin_sec_definer_and_zero_with_tenant_tx_ast(
    db_session: AsyncSession,
    user_a: tuple[User, str, str],
    admin_user: tuple[AdminUser, str, str],
    create_admin_user: AdminFactory,
) -> None:
    u_a, _, _ = user_a
    adm, _, _ = admin_user
    inactive_adm, _, _ = await create_admin_user(
        email="inactive_sql_adm@test.local", role="super_admin", is_active=False
    )
    bogus_id = uuid.uuid4()

    # Every Admin SQL SECURITY DEFINER function MUST reject customer, bogus, AND inactive admin UUIDs with `admin_required`
    for bad_actor in (u_a.id, bogus_id, inactive_adm.id):
        for fn_call in (
            lambda aid=bad_actor: call_admin_list_users_overview(db_session, admin_id=aid, usage_date=vn_today()),
            lambda aid=bad_actor: call_admin_get_customer_workspace(
                db_session, admin_id=aid, customer_id=u_a.id, usage_date=vn_today()
            ),
            lambda aid=bad_actor: call_admin_list_global_shopee_accounts(db_session, admin_id=aid),
            lambda aid=bad_actor: call_admin_get_usage_summary(
                db_session, admin_id=aid, date_from=vn_today(), date_to=vn_today()
            ),
            lambda aid=bad_actor: call_admin_manage_plan(
                db_session, admin_id=aid, op="update", code="vip1", daily_api_units_limit=222
            ),
            lambda aid=bad_actor: call_admin_revoke_customer_sessions(db_session, admin_id=aid, customer_id=u_a.id),
            lambda aid=bad_actor: call_admin_release_shopee_uid(db_session, admin_id=aid, spc_u="8001112222"),
            lambda aid=bad_actor: call_admin_record_customer_notice(
                db_session,
                admin_id=aid,
                customer_id=u_a.id,
                area="system",
                action_status="ADMIN_UPDATED",
                message="blocked",
            ),
        ):
            with pytest.raises(DBAPIError, match="admin_required"):
                await fn_call()
            await db_session.rollback()

    # Verify admin_release_shopee_uid atomically cancels 2 active PublishJobs (incl. READY with lease cleared + transitions!)
    async with with_tenant_tx(db_session, u_a.id):
        acc = ShopeeAccount(
            user_id=u_a.id,
            name="Release Target",
            spc_u="8005556677",
            device_profile_name="prof_rel_77",
        )
        db_session.add(acc)
        await db_session.flush()
        db_session.add_all(
            [
                PublishJob(
                    user_id=u_a.id,
                    account_id=acc.id,
                    status="READY",
                    lease_token=uuid.uuid4(),
                    lease_expires_at=datetime.now(UTC) + timedelta(minutes=2),
                    target_date=vn_today(),
                ),
                PublishJob(user_id=u_a.id, account_id=acc.id, status="QUEUED", target_date=vn_today()),
                PublishJob(user_id=u_a.id, account_id=acc.id, status="PUBLISHED", target_date=vn_today()),
            ]
        )
        await db_session.flush()

    db_session.add(
        ShopeeUidRegistry(
            spc_u="8005556677",
            owner_user_id=u_a.id,
            device_profile_name="prof_rel_77",
            hw_model="SM-S918B",
        )
    )
    await db_session.commit()

    # Valid-admin success paths for workspace, global shopee accounts, notice & revoke
    ws_data = await call_admin_get_customer_workspace(db_session, admin_id=adm.id, customer_id=u_a.id, usage_date=vn_today())
    assert ws_data is not None and ws_data["user"]["email"] == u_a.email
    global_rows = await call_admin_list_global_shopee_accounts(db_session, admin_id=adm.id, limit=1, offset=0)
    assert len(global_rows) == 1 and int(global_rows[0]["total_count"]) == 1
    await db_session.commit()

    async with db_session.begin():
        ev_id = await call_admin_record_customer_notice(
            db_session,
            admin_id=adm.id,
            customer_id=u_a.id,
            area="system",
            action_status="ADMIN_UPDATED",
            message="Notice OK",
        )
        assert ev_id > 0
        rev_cnt = await call_admin_revoke_customer_sessions(db_session, admin_id=adm.id, customer_id=u_a.id)
        assert rev_cnt == 0
        rel = await call_admin_release_shopee_uid(db_session, admin_id=adm.id, spc_u="8005556677")
    assert rel is not None
    assert rel["accounts_archived"] == 1
    assert rel["jobs_cancelled"] == 2

    async with with_tenant_tx(db_session, u_a.id):
        jobs = (await db_session.execute(select(PublishJob))).scalars().all()
        cancelled = [j for j in jobs if j.status == "CANCELLED"]
        published = [j for j in jobs if j.status == "PUBLISHED"]
        assert len(cancelled) == 2
        assert all(j.error_code == "ADMIN_UID_RELEASED" for j in cancelled)
        assert all(j.lease_token is None and j.lease_expires_at is None for j in cancelled)
        assert len(published) == 1
        transitions = (
            await db_session.execute(
                select(PublishJobTransition).where(PublishJobTransition.to_status == "CANCELLED")
            )
        ).scalars().all()
        assert len(transitions) == 2

    # AST Boundary check: ZERO `with_tenant_tx` imports or calls in backend/app/api/admin/ and backend/app/services/admin/
    violations: list[str] = []
    for folder in (BACKEND_DIR / "app" / "api" / "admin", BACKEND_DIR / "app" / "services" / "admin"):
        for py_file in sorted(folder.rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if (isinstance(node, ast.Name) and node.id == "with_tenant_tx") or (
                    isinstance(node, ast.ImportFrom) and any(a.name == "with_tenant_tx" for a in node.names)
                ):
                    violations.append(f"{py_file.name}:L{node.lineno}")
    assert violations == [], f"Found forbidden with_tenant_tx in admin layer: {violations}"


# =============================================================================
# TC-R1.11: Admin Refresh Anti-Replay Exempt & Instant Admin Token Revocation
# =============================================================================


async def test_tc_r1_11_admin_refresh_anti_replay_exempt_and_instant_revocation(
    async_client: AsyncClient,
    db_session: AsyncSession,
    admin_user: tuple[AdminUser, str, str],
    operator_user: tuple[AdminUser, str, str],
    create_admin_user: AdminFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, super_tok, _ = admin_user
    op, _, op_pass = operator_user

    # 1. ANTI_REPLAY_STRICT=true must exempt /api/v3/admin/auth/refresh -> returns 200 with valid cookie!
    lg0 = await async_client.post("/api/v3/admin/auth/login", json={"email": op.email, "password": op_pass})
    assert lg0.status_code == 200
    c_v1 = lg0.cookies.get(ADMIN_REFRESH_COOKIE_NAME)
    assert c_v1

    monkeypatch.setenv("ANTI_REPLAY_STRICT", "true")
    clear_settings_cache()
    try:
        async_client.cookies.clear()
        r_ref_ok = await async_client.post(
            "/api/v3/admin/auth/refresh",
            cookies={ADMIN_REFRESH_COOKIE_NAME: c_v1},
        )
        assert r_ref_ok.status_code == 200
        assert r_ref_ok.json()["access_token"]

        # 5s multi-tab grace window: re-sending c_v1 immediately still returns 200
        async_client.cookies.clear()
        r_grace = await async_client.post(
            "/api/v3/admin/auth/refresh",
            cookies={ADMIN_REFRESH_COOKIE_NAME: c_v1},
        )
        assert r_grace.status_code == 200
    finally:
        monkeypatch.setenv("ANTI_REPLAY_STRICT", "false")
        clear_settings_cache()

    # Backdate rotated_at outside 5s grace -> re-sending c_v1 triggers reuse containment (401 + audit log + revoke all)
    await db_session.execute(
        text("UPDATE admin_sessions SET rotated_at = NOW() - INTERVAL '30 seconds' WHERE admin_id = :aid AND rotated_at IS NOT NULL"),
        {"aid": op.id},
    )
    await db_session.commit()
    async_client.cookies.clear()
    r_reuse = await async_client.post("/api/v3/admin/auth/refresh", cookies={ADMIN_REFRESH_COOKIE_NAME: c_v1})
    assert r_reuse.status_code == 401
    assert r_reuse.json()["error"]["details"].get("reason") == "refresh_token_reuse"
    reuse_logs = (
        await db_session.execute(
            select(AdminAuditLog).where(
                AdminAuditLog.admin_id == op.id,
                AdminAuditLog.action == "admin.refresh_reuse_detected",
            )
        )
    ).scalars().all()
    assert len(reuse_logs) >= 1
    active_op_sessions = (
        await db_session.execute(
            select(AdminSession).where(AdminSession.admin_id == op.id, AdminSession.revoked_at.is_(None))
        )
    ).scalars().all()
    assert len(active_op_sessions) == 0

    # Admin login lockout: 6th wrong password returns 429 ACCOUNT_LOCKED
    lock_adm, _, _ = await create_admin_user(email="lock_adm@test.local", role="operator")
    for i in range(1, 6):
        r_w = await async_client.post(
            "/api/v3/admin/auth/login",
            json={"email": lock_adm.email, "password": f"WrongAdm#{i}"},
        )
        assert r_w.status_code == 401
    r_lock = await async_client.post(
        "/api/v3/admin/auth/login",
        json={"email": lock_adm.email, "password": "WrongAdm#6"},
    )
    assert r_lock.status_code == 429
    assert r_lock.json()["error"]["code"] == ErrorCode.ACCOUNT_LOCKED

    # 2. Admin password change immediately revokes old access token
    await asyncio.sleep(0.02)
    lg1 = await async_client.post("/api/v3/admin/auth/login", json={"email": op.email, "password": op_pass})
    assert lg1.status_code == 200
    tok1 = lg1.json()["access_token"]
    assert (await async_client.get("/api/v3/admin/auth/me", headers={"Authorization": f"Bearer {tok1}"})).status_code == 200

    new_pass = "OpChangedPass456!"
    cp = await async_client.post(
        "/api/v3/admin/auth/change-password",
        headers={"Authorization": f"Bearer {tok1}"},
        json={"current_password": op_pass, "new_password": new_pass},
    )
    assert cp.status_code == 200
    me_after_cp = await async_client.get("/api/v3/admin/auth/me", headers={"Authorization": f"Bearer {tok1}"})
    assert me_after_cp.status_code == 401
    assert me_after_cp.json()["error"]["code"] == ErrorCode.TOKEN_REVOKED

    # 3. Super Admin disabling operator immediately revokes fresh operator access token
    await asyncio.sleep(0.02)
    lg2 = await async_client.post("/api/v3/admin/auth/login", json={"email": op.email, "password": new_pass})
    assert lg2.status_code == 200
    tok2 = lg2.json()["access_token"]
    assert (await async_client.get("/api/v3/admin/auth/me", headers={"Authorization": f"Bearer {tok2}"})).status_code == 200

    dis = await async_client.patch(
        f"/api/v3/admin/admins/{op.id}",
        headers={"Authorization": f"Bearer {super_tok}"},
        json={"is_active": False, "reason": "Offboarding"},
    )
    assert dis.status_code == 200
    me_after_dis = await async_client.get("/api/v3/admin/auth/me", headers={"Authorization": f"Bearer {tok2}"})
    assert me_after_dis.status_code == 401
    assert me_after_dis.json()["error"]["code"] == ErrorCode.TOKEN_REVOKED


# =============================================================================
# TC-R1.12: Hotfixes — channels.py no user.role, Anti-Enumeration 200, 429 Lockout, SettingsService
# =============================================================================


async def test_tc_r1_12_channels_cooldown_zero_anti_enum_lockout_429_and_settings_service(
    async_client: AsyncClient,
    db_session: AsyncSession,
    user_a: tuple[User, str, str],
    user_b: tuple[User, str, str],
    admin_user: tuple[AdminUser, str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    u_a, tok_a, _ = user_a
    u_b, _, _ = user_b
    _, super_tok, _ = admin_user
    hdr_a = {"Authorization": f"Bearer {tok_a}"}
    hdr_adm = {"Authorization": f"Bearer {super_tok}"}

    # 1. Custom limit `tiktok_crawl_cooldown_sec: 0` accepted via Admin API, resolved by QuotaGuard,
    #    AND real POST /api/v3/channels/{id}/crawl executes twice back-to-back without cooldown or user.role crash!
    r_zero = await async_client.patch(
        f"/api/v3/admin/users/{u_a.id}/plan",
        headers=hdr_adm,
        json={"custom_limits": {"tiktok_crawl_cooldown_sec": 0}},
    )
    assert r_zero.status_code == 200, r_zero.text
    assert r_zero.json()["user"]["custom_limits_json"]["tiktok_crawl_cooldown_sec"] == 0
    db_session.expire_all()
    u_a_fresh = await db_session.get(User, u_a.id)
    assert u_a_fresh is not None
    eff_a = await quota_guard.resolve_effective_plan(db_session, u_a_fresh)
    assert eff_a.tiktok_crawl_cooldown_sec == 0

    from app.models.tiktok import TiktokChannel
    from app.services.tiktok.crawler_service import CrawlChannelSummary, get_tiktok_crawler

    async with with_tenant_tx(db_session, u_a.id):
        ch_r112 = TiktokChannel(user_id=u_a.id, handle="r112_zero_cd", display_name="Zero CD")
        db_session.add(ch_r112)
        await db_session.flush()
        ch_id = ch_r112.id
    await db_session.commit()

    async def _fake_crawl(*args: Any, **kwargs: Any) -> CrawlChannelSummary:
        return CrawlChannelSummary(
            channel_id=str(ch_id),
            handle="r112_zero_cd",
            sec_uid="sec_r112",
            requests_made=1,
            total_fetched=1,
            new_videos=1,
            updated_videos=0,
            products_found=1,
            crawl_status="COMPLETED",
            crawl_error="",
            crawled_video_ids=[],
        )

    monkeypatch.setattr(get_tiktok_crawler(), "crawl_channel", _fake_crawl)
    c1 = await async_client.post(f"/api/v3/channels/{ch_id}/crawl", headers=hdr_a, json={})
    assert c1.status_code == 200, c1.text
    c2 = await async_client.post(f"/api/v3/channels/{ch_id}/crawl", headers=hdr_a, json={})
    assert c2.status_code == 200, c2.text

    # 2. Strict anti-enumeration: missing email, suspended email, and valid email return IDENTICAL 200 + message!
    await async_client.patch(f"/api/v3/admin/users/{u_b.id}/plan", headers=hdr_adm, json={"is_suspended": True})
    r_fp_ghost = await async_client.post("/api/v3/auth/forgot-password", json={"email": "ghost_r112@test.local"})
    r_fp_susp = await async_client.post("/api/v3/auth/forgot-password", json={"email": u_b.email})
    r_fp_valid = await async_client.post("/api/v3/auth/forgot-password", json={"email": u_a.email})
    assert r_fp_ghost.status_code == 200
    assert r_fp_susp.status_code == 200
    assert r_fp_valid.status_code == 200
    assert r_fp_ghost.json()["message"] == r_fp_susp.json()["message"] == r_fp_valid.json()["message"]

    r_rs_ghost = await async_client.post("/api/v3/auth/resend-verification", json={"email": "ghost_r112@test.local"})
    r_rs_susp = await async_client.post("/api/v3/auth/resend-verification", json={"email": u_b.email})
    assert r_rs_ghost.status_code == 200 and r_rs_susp.status_code == 200
    assert r_rs_ghost.json()["message"] == r_rs_susp.json()["message"]

    no_send_outbox = (
        await db_session.execute(
            select(EmailOutbox).where(EmailOutbox.to_email.in_(["ghost_r112@test.local", u_b.email]))
        )
    ).scalars().all()
    assert len(no_send_outbox) == 0

    # 3. 6th wrong password returns HTTP 429 ACCOUNT_LOCKED (NOT 423)
    for i in range(1, 6):
        assert (
            await async_client.post("/api/v3/auth/login", json={"email": u_a.email, "password": f"BadPass#{i}"})
        ).status_code == 401
    r_6 = await async_client.post("/api/v3/auth/login", json={"email": u_a.email, "password": "BadPass#6"})
    assert r_6.status_code == 429
    assert r_6.json()["error"]["code"] == ErrorCode.ACCOUNT_LOCKED

    # 4. SSOT SettingsService <-> PUT/GET /api/v3/channels/fallback-cookie roundtrip + hidden key isolation
    put_ck = await async_client.put(
        "/api/v3/channels/fallback-cookie",
        headers=hdr_a,
        json={"cookie": "sessionid=ssot_secret_9988; tt_csrf_token=abc"},
    )
    assert put_ck.status_code == 200, put_ck.text
    assert put_ck.json()["has_cookie"] is True

    # Reading via SettingsService returns exact same plaintext!
    decrypted = await settings_service.get_fallback_cookie(db_session, u_a.id)
    assert decrypted == "sessionid=ssot_secret_9988; tt_csrf_token=abc"

    # Reading via GET /channels/fallback-cookie works seamlessly
    get_ck = await async_client.get("/api/v3/channels/fallback-cookie", headers=hdr_a)
    assert get_ck.status_code == 200
    assert get_ck.json()["has_cookie"] is True

    # Visible settings hide `tiktok.fallback_cookie_enc` and save cleanly without false 409
    get_res = await async_client.get("/api/v3/settings", headers=hdr_a)
    assert get_res.status_code == 200
    g_body = get_res.json()
    assert "tiktok.fallback_cookie_enc" not in g_body["values"]

    patch_res = await async_client.patch(
        "/api/v3/settings",
        headers=hdr_a,
        json={"base_revision": g_body["revision"], "changes": {"tiktok.default_video_count": 45}},
    )
    assert patch_res.status_code == 200, patch_res.text
    p_body = patch_res.json()
    assert p_body["values"]["tiktok.default_video_count"] == 45
    assert "tiktok.fallback_cookie_enc" not in p_body["values"]
    assert p_body["revision"] == g_body["revision"] + 1
    _ = UserSetting
