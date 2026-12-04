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
from app.core.quota import vn_today
from app.core.security import hash_password, verify_password
from app.models.admin import AdminAuditLog, AdminUser
from app.models.auth import EmailOutbox, User
from app.models.publishing import PublishJob, UserSetting
from app.models.shopee import ShopeeAccount, ShopeeUidRegistry
from app.models.studio import MixPreset
from app.services.settings import settings_service
from tests.conftest import BACKEND_DIR, V3_ROOT, get_test_migration_url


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
    assert ver == "005_admin_separation_schema"

    free_row = (
        await migrator_session.execute(
            text("SELECT duration_days, fair_use_json FROM plans WHERE code = 'free'")
        )
    ).mappings().one()
    assert free_row["duration_days"] == 30
    assert "default_duration_days" not in (free_row["fair_use_json"] or {})


# =============================================================================
# TC-R1.5: Bootstrap Admin Idempotency, CLI Commands & START_V3_LOCAL.bat Hygiene
# =============================================================================


async def test_tc_r1_5_bootstrap_admin_cli_and_bat_password_hygiene(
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

    # CLI helper functions: create-admin, reset-admin-password, disable-admin
    op_admin = await create_admin_account(
        email="cli_op@test.local",
        password="CliPassword123!",
        role="operator",
        full_name="CLI Operator",
    )
    assert op_admin.role == "operator" and op_admin.is_active is True

    updated = await reset_admin_password(email="cli_op@test.local", password="NewCliPassword456!")
    assert verify_password(updated.password_hash, "NewCliPassword456!") is True

    disabled = await disable_admin_account(email="cli_op@test.local")
    assert disabled.is_active is False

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

    # Admin JWT -> Customer endpoints = 403
    for path in ("/api/v3/auth/me", "/api/v3/dashboard", "/api/v3/settings"):
        r_a2c = await async_client.get(path, headers={"Authorization": f"Bearer {admin_jwt}"})
        assert r_a2c.status_code == 403, f"Expected 403 for Admin JWT on {path}, got {r_a2c.status_code}"

    # Legacy JWT missing `aud` -> 401 on BOTH customer and admin routes
    now = datetime.now(UTC)
    no_aud_tok = jwt.encode(
        {
            "sub": str(u_a.id),
            "email": u_a.email,
            "type": "access",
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
            "type": "access",
            "jti": uuid.uuid4().hex,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=15)).timestamp()),
        },
        cfg.jwt_secret,
        algorithm="HS256",
    )
    for tok in (no_aud_tok, bogus_aud_tok):
        assert (await async_client.get("/api/v3/auth/me", headers={"Authorization": f"Bearer {tok}"})).status_code == 401
        assert (await async_client.get("/api/v3/admin/auth/me", headers={"Authorization": f"Bearer {tok}"})).status_code == 401


# =============================================================================
# TC-R1.7: Dual Cookies (`svs_refresh` & `svs_admin_refresh`) Parallel Sessions
# =============================================================================


async def test_tc_r1_7_dual_cookies_parallel_sessions_and_independent_logout(
    async_client: AsyncClient,
    user_a: tuple[User, str, str],
    admin_user: tuple[AdminUser, str, str],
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

    # Logout Admin does NOT affect Customer session
    async_client.cookies.clear()
    lo_ad = await async_client.post("/api/v3/admin/auth/logout", cookies={ADMIN_REFRESH_COOKIE_NAME: c_admin_2})
    assert lo_ad.status_code == 200

    async_client.cookies.clear()
    assert (
        await async_client.post("/api/v3/admin/auth/refresh", cookies={ADMIN_REFRESH_COOKIE_NAME: c_admin_2})
    ).status_code == 401
    assert (
        await async_client.post("/api/v3/auth/refresh", cookies={REFRESH_COOKIE_NAME: c_customer_2})
    ).status_code == 200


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

    # Operator CAN read users, plans, system health & update customer plan
    assert (await async_client.get("/api/v3/admin/users", headers=hdr_op)).status_code == 200
    assert (await async_client.get("/api/v3/admin/plans", headers=hdr_op)).status_code == 200
    health_res = await async_client.get("/api/v3/admin/system/health", headers=hdr_op)
    assert health_res.status_code == 200
    h_json = health_res.json()
    assert h_json["postgres_ok"] is True
    assert h_json["redis_queue_ok"] is True
    assert h_json["redis_cache_ok"] is True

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

    with pytest.raises(DBAPIError, match="super_admin_required"):
        await call_admin_manage_plan(db_session, admin_id=op.id, op="update", code="vip1", daily_api_units_limit=555)
    await db_session.rollback()

    # Super Admin CAN manage admin accounts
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

    # 1. Customer plan/suspend mutation
    assert (
        await async_client.patch(
            f"/api/v3/admin/users/{u_a.id}/plan",
            headers=hdr,
            json={"plan_code": "vip2", "is_suspended": True, "suspended_reason": "Audit test"},
        )
    ).status_code == 200

    # 2. Plan mutation
    assert (
        await async_client.patch(
            "/api/v3/admin/plans/vip1",
            headers=hdr,
            json={"daily_api_units_limit": 333},
        )
    ).status_code == 200

    # 3. UID release mutation
    assert (await async_client.post("/api/v3/admin/shopee-uids/8009998877/release", headers=hdr)).status_code == 200

    # 4. Admin account creation
    assert (
        await async_client.post(
            "/api/v3/admin/admins",
            headers=hdr,
            json={"email": "audit_op@test.local", "password": "AuditOpPass123!", "role": "operator"},
        )
    ).status_code == 201

    logs_res = await async_client.get("/api/v3/admin/audit-logs?limit=50", headers=hdr)
    assert logs_res.status_code == 200
    items = logs_res.json()["items"]
    target_types = {it["target_type"] for it in items}
    assert {"user", "plan", "shopee_uid", "admin"}.issubset(target_types)


# =============================================================================
# TC-R1.10: All 8 Admin SECURITY DEFINER Functions + AST Zero `with_tenant_tx`
# =============================================================================


async def test_tc_r1_10_all_8_admin_sec_definer_and_zero_with_tenant_tx_ast(
    db_session: AsyncSession,
    user_a: tuple[User, str, str],
    admin_user: tuple[AdminUser, str, str],
) -> None:
    u_a, _, _ = user_a
    adm, _, _ = admin_user
    bogus_id = uuid.uuid4()

    # Every Admin SQL SECURITY DEFINER function MUST reject bogus/customer UUID with `admin_required`
    for fn_call in (
        lambda: call_admin_list_users_overview(db_session, admin_id=u_a.id, usage_date=vn_today()),
        lambda: call_admin_get_customer_workspace(
            db_session, admin_id=bogus_id, customer_id=u_a.id, usage_date=vn_today()
        ),
        lambda: call_admin_list_global_shopee_accounts(db_session, admin_id=bogus_id),
        lambda: call_admin_get_usage_summary(db_session, admin_id=u_a.id, date_from=vn_today(), date_to=vn_today()),
        lambda: call_admin_manage_plan(db_session, admin_id=u_a.id, op="update", code="vip1", daily_api_units_limit=222),
        lambda: call_admin_revoke_customer_sessions(db_session, admin_id=bogus_id, customer_id=u_a.id),
        lambda: call_admin_release_shopee_uid(db_session, admin_id=bogus_id, spc_u="8001112222"),
        lambda: call_admin_record_customer_notice(
            db_session,
            admin_id=bogus_id,
            customer_id=u_a.id,
            area="system",
            action_status="ADMIN_UPDATED",
            message="blocked",
        ),
    ):
        with pytest.raises(DBAPIError, match="admin_required"):
            await fn_call()
        await db_session.rollback()

    # Verify admin_release_shopee_uid atomically cancels 2 active PublishJobs with ADMIN_UID_RELEASED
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
                PublishJob(user_id=u_a.id, account_id=acc.id, status="SCHEDULED", target_date=vn_today()),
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

    async with db_session.begin():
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
        assert len(published) == 1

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
    admin_user: tuple[AdminUser, str, str],
    operator_user: tuple[AdminUser, str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, super_tok, _ = admin_user
    op, _, op_pass = operator_user

    # 1. ANTI_REPLAY_STRICT=true must exempt /api/v3/admin/auth/refresh
    monkeypatch.setenv("ANTI_REPLAY_STRICT", "true")
    clear_settings_cache()
    try:
        r_ref = await async_client.post("/api/v3/admin/auth/refresh")
        assert r_ref.status_code == 401
        assert r_ref.json()["error"]["code"] != ErrorCode.REQUEST_TIMESTAMP_EXPIRED
    finally:
        monkeypatch.setenv("ANTI_REPLAY_STRICT", "false")
        clear_settings_cache()

    # 2. Admin password change immediately revokes old access token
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
    admin_user: tuple[AdminUser, str, str],
) -> None:
    u_a, tok_a, _ = user_a
    _, super_tok, _ = admin_user

    # 1. Verify channels.py has ZERO `user.role` references via AST/source check
    channels_src = (BACKEND_DIR / "app" / "routers" / "channels.py").read_text(encoding="utf-8")
    assert "user.role" not in channels_src

    # Custom limit `tiktok_crawl_cooldown_sec: 0` accepted via Admin API
    r_zero = await async_client.patch(
        f"/api/v3/admin/users/{u_a.id}/plan",
        headers={"Authorization": f"Bearer {super_tok}"},
        json={"custom_limits": {"tiktok_crawl_cooldown_sec": 0}},
    )
    assert r_zero.status_code == 200, r_zero.text
    assert r_zero.json()["user"]["custom_limits_json"]["tiktok_crawl_cooldown_sec"] == 0

    # 2. Forgot-password & resend-verification for missing email -> 200 + 0 outbox rows
    r_fp = await async_client.post("/api/v3/auth/forgot-password", json={"email": "ghost_r112@test.local"})
    r_rs = await async_client.post("/api/v3/auth/resend-verification", json={"email": "ghost_r112@test.local"})
    assert r_fp.status_code == 200 and r_rs.status_code == 200
    ghost_outbox = (
        await db_session.execute(select(EmailOutbox).where(EmailOutbox.to_email == "ghost_r112@test.local"))
    ).scalars().all()
    assert len(ghost_outbox) == 0

    # 3. 6th wrong password returns HTTP 429 ACCOUNT_LOCKED (NOT 423)
    for i in range(1, 6):
        assert (
            await async_client.post("/api/v3/auth/login", json={"email": u_a.email, "password": f"BadPass#{i}"})
        ).status_code == 401
    r_6 = await async_client.post("/api/v3/auth/login", json={"email": u_a.email, "password": "BadPass#6"})
    assert r_6.status_code == 429
    assert r_6.json()["error"]["code"] == ErrorCode.ACCOUNT_LOCKED

    # 4. SettingsService hides internal `tiktok.fallback_cookie_enc` and saves cleanly without 409
    async with with_tenant_tx(db_session, u_a.id):
        db_session.add(
            UserSetting(
                user_id=u_a.id,
                key="tiktok.fallback_cookie_enc",
                value_json={"v": "encrypted_blob_secret"},
                revision=5,
            )
        )
        await db_session.flush()

    rev_svc, vals_svc = await settings_service.load_visible_settings(
        db_session, u_a.id, defaults={"tiktok.default_video_count": 30}
    )
    assert "tiktok.fallback_cookie_enc" not in vals_svc
    assert rev_svc == 1  # hidden key's revision=5 MUST NOT bump visible revision!

    hdr_a = {"Authorization": f"Bearer {tok_a}"}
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
