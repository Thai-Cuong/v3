"""Unit tests for DB 30-table schema, 24 FORCE RLS isolation (TC-1.4), 10 SECURITY DEFINER functions, crypto & OpenAPI."""

from __future__ import annotations

import json
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import (
    call_authenticate_desktop_device,
    call_cleanup_expired_records,
    call_get_runnable_publish_jobs,
    call_recover_stale_background_jobs,
    call_recover_stale_running_publish_jobs,
    call_reset_all_desktop_devices_offline,
    with_tenant_tx,
)
from app.core.quota import vn_today
from app.core.security import (
    decrypt_secret,
    encrypt_secret,
    hash_password,
    mask_email,
    sha256_hex,
    verify_internal_secret,
    verify_password,
)
from app.models.auth import User
from app.models.desktop import DesktopDevice
from app.models.publishing import ActivityEvent, PublishJob, UserSetting
from app.models.shopee import ShopeeAccount
from app.models.studio import MediaAsset, RenderJob
from app.models.tiktok import TiktokChannel, TiktokVideo

V3_ROOT = Path(__file__).resolve().parents[3]

EXPECTED_GLOBAL_TABLES = {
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

EXPECTED_TENANT_TABLES = {
    "user_sessions",
    "usage_daily",
    "usage_daily_accounts",
    "api_usage_ledger",
    "desktop_devices",
    "shopee_device_profiles",
    "shopee_accounts",
    "shopee_account_videos",
    "tiktok_channels",
    "tiktok_videos",
    "tiktok_products",
    "tiktok_video_products",
    "shopee_products",
    "product_matches",
    "match_audit",
    "download_jobs",
    "media_assets",
    "mix_presets",
    "render_jobs",
    "publish_campaigns",
    "publish_jobs",
    "publish_job_transitions",
    "user_settings",
    "activity_events",
}

EXPECTED_SEC_DEFINER_FUNCTIONS = {
    "lookup_user_session_by_hash",
    "authenticate_desktop_device",
    "get_runnable_publish_jobs",
    "recover_stale_running_publish_jobs",
    "recover_stale_background_jobs",
    "cleanup_expired_records",
    "reset_all_desktop_devices_offline",
    "get_due_publish_campaigns",
    "get_users_for_disk_gc",
    "admin_list_users_overview",
    "admin_get_customer_workspace",
    "admin_list_global_shopee_accounts",
    "admin_get_usage_summary",
    "admin_manage_plan",
    "admin_revoke_customer_sessions",
    "admin_release_shopee_uid",
    "admin_record_customer_notice",
}


async def test_schema_33_tables_24_force_rls_17_sec_definer_and_unaccent(
    db_session: AsyncSession,
    migrator_session: AsyncSession,
) -> None:
    # 1. Exactly 33 physical domain tables (+ alembic_version)
    tbl_rows = (
        await migrator_session.execute(
            text(
                """
                SELECT tablename, rowsecurity
                FROM pg_tables
                WHERE schemaname = 'public' AND tablename <> 'alembic_version'
                """
            )
        )
    ).mappings().all()
    found_tables = {str(r["tablename"]) for r in tbl_rows}
    assert found_tables == (EXPECTED_GLOBAL_TABLES | EXPECTED_TENANT_TABLES)
    assert len(found_tables) == 33

    # 2. All 24 tenant tables have BOTH relrowsecurity=true AND relforcerowsecurity=true
    rls_rows = (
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
    force_rls_tables = {
        str(r["relname"])
        for r in rls_rows
        if r["relrowsecurity"] and r["relforcerowsecurity"]
    }
    assert force_rls_tables == EXPECTED_TENANT_TABLES
    assert len(force_rls_tables) == 24

    # 3. All 17 SECURITY DEFINER functions exist
    fn_rows = (
        await migrator_session.execute(
            text(
                """
                SELECT p.proname
                FROM pg_proc p
                JOIN pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname = 'public' AND p.prosecdef = TRUE
                """
            )
        )
    ).scalars().all()
    assert set(fn_rows) == EXPECTED_SEC_DEFINER_FUNCTIONS
    assert len(fn_rows) == 17

    # 4. unaccent_vi immutable function
    res = await db_session.execute(text("SELECT unaccent_vi('Đầm Áo Len Mùa Đông 2026')"))
    assert res.scalar() == "dam ao len mua dong 2026"

    # 5. Seeded 4 plans
    plan_codes = set(
        (await db_session.execute(text("SELECT code FROM plans"))).scalars().all()
    )
    assert plan_codes == {"free", "vip1", "vip2", "vip3"}

    # 6. svs_app role MUST NOT be able to UPDATE plans directly (SELECT ONLY)
    with pytest.raises((ProgrammingError, DBAPIError)):
        await db_session.execute(text("UPDATE plans SET daily_api_units_limit = 99999 WHERE code = 'free'"))
    await db_session.rollback()

    # 7. Verify svs_app is NOSUPERUSER NOBYPASSRLS
    role_row = (
        await db_session.execute(
            text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        )
    ).mappings().one()
    assert role_row["rolsuper"] is False
    assert role_row["rolbypassrls"] is False


async def test_tc_1_4_force_rls_isolation_two_users_and_reset_offline(
    db_session: AsyncSession,
    user_a: tuple[User, str, str],
    user_b: tuple[User, str, str],
) -> None:
    u_a, _, _ = user_a
    u_b, _, _ = user_b

    # User A inserts tenant rows under with_tenant_tx(u_a.id)
    async with with_tenant_tx(db_session, u_a.id):
        db_session.add(UserSetting(user_id=u_a.id, key="theme", value_json={"mode": "light"}))
        db_session.add(
            ShopeeAccount(
                user_id=u_a.id,
                name="Shop A",
                spc_u="8001000001",
                cookie_raw_enc=encrypt_secret("sample-cookie-a"),
                cookie_whitelist_enc=encrypt_secret("sample-wl-a"),
            )
        )
        db_session.add(
            DesktopDevice(
                user_id=u_a.id,
                machine_id="pc-a-1",
                hostname="DESKTOP-A",
                token_hash=sha256_hex("device-token-a"),
                is_online=True,
            )
        )
        await db_session.flush()

    # User B inserts tenant rows under with_tenant_tx(u_b.id)
    async with with_tenant_tx(db_session, u_b.id):
        db_session.add(UserSetting(user_id=u_b.id, key="theme", value_json={"mode": "dark"}))
        db_session.add(
            ShopeeAccount(
                user_id=u_b.id,
                name="Shop B",
                spc_u="8002000002",
                cookie_raw_enc=encrypt_secret("sample-cookie-b"),
                cookie_whitelist_enc=encrypt_secret("sample-wl-b"),
            )
        )
        db_session.add(
            DesktopDevice(
                user_id=u_b.id,
                machine_id="pc-b-1",
                hostname="DESKTOP-B",
                token_hash=sha256_hex("device-token-b"),
                is_online=True,
            )
        )
        await db_session.flush()

    # Raw SQL SELECT WITHOUT WHERE user_id under no tenant context -> 0 rows
    no_ctx_rows = (await db_session.execute(text("SELECT id, user_id FROM shopee_accounts"))).all()
    assert len(no_ctx_rows) == 0
    await db_session.rollback()

    # Raw SQL SELECT WITHOUT WHERE user_id under User A context -> ONLY User A's 1 row, 0 rows of User B
    async with with_tenant_tx(db_session, u_a.id):
        rows_a = (await db_session.execute(text("SELECT user_id, name FROM shopee_accounts"))).mappings().all()
        assert len(rows_a) == 1
        assert rows_a[0]["user_id"] == u_a.id
        assert rows_a[0]["name"] == "Shop A"

        settings_a = (await db_session.execute(text("SELECT user_id, value_json FROM user_settings"))).mappings().all()
        assert len(settings_a) == 1
        assert settings_a[0]["user_id"] == u_a.id

    # Raw SQL SELECT WITHOUT WHERE user_id under User B context -> ONLY User B's 1 row, 0 rows of User A
    async with with_tenant_tx(db_session, u_b.id):
        rows_b = (await db_session.execute(text("SELECT user_id, name FROM shopee_accounts"))).mappings().all()
        assert len(rows_b) == 1
        assert rows_b[0]["user_id"] == u_b.id
        assert rows_b[0]["name"] == "Shop B"

    # Cross-tenant INSERT attempt while scoped to User A must be blocked by FORCE RLS WITH CHECK
    with pytest.raises(DBAPIError):
        async with with_tenant_tx(db_session, u_a.id):
            db_session.add(UserSetting(user_id=u_b.id, key="hijack", value_json={"bad": True}))
            await db_session.flush()

    # authenticate_desktop_device SECURITY DEFINER works pre-auth
    auth_dev = await call_authenticate_desktop_device(db_session, sha256_hex("device-token-a"))
    assert auth_dev is not None
    assert auth_dev["user_id"] == u_a.id
    assert auth_dev["machine_id"] == "pc-a-1"
    await db_session.commit()

    # reset_all_desktop_devices_offline() clears online flag across BOTH tenants
    async with db_session.begin():
        reset_count = await call_reset_all_desktop_devices_offline(db_session)
    assert reset_count == 2

    async with with_tenant_tx(db_session, u_a.id):
        dev_a = (await db_session.execute(select(DesktopDevice))).scalar_one()
        assert dev_a.is_online is False
    async with with_tenant_tx(db_session, u_b.id):
        dev_b = (await db_session.execute(select(DesktopDevice))).scalar_one()
        assert dev_b.is_online is False


async def test_core_constraints_and_scheduler_sec_definer_functions(
    db_session: AsyncSession,
    user_a: tuple[User, str, str],
) -> None:
    u_a, _, _ = user_a
    now = datetime.now(UTC)

    async with with_tenant_tx(db_session, u_a.id):
        acc = ShopeeAccount(user_id=u_a.id, name="Main Shop", spc_u="8009990001")
        ch = TiktokChannel(user_id=u_a.id, handle="demo_channel")
        db_session.add_all([acc, ch])
        await db_session.flush()

        vid = TiktokVideo(
            user_id=u_a.id,
            channel_id=ch.id,
            video_id="7412345678901234567",
            local_status="DOWNLOADED",
            mix_status="RUNNING",
        )
        db_session.add(vid)
        await db_session.flush()

        # Multi-PC media_assets: same asset_id allowed on 2 different PCs, blocked on same PC
        db_session.add(MediaAsset(user_id=u_a.id, asset_id="asset_01", kind="SOURCE", device_machine_id="pc-1"))
        db_session.add(MediaAsset(user_id=u_a.id, asset_id="asset_01", kind="SOURCE", device_machine_id="pc-2"))
        await db_session.flush()

        # Scheduled job ready to run
        job_sched = PublishJob(
            user_id=u_a.id,
            account_id=acc.id,
            tiktok_video_id=vid.video_id,
            status="SCHEDULED",
            target_date=vn_today(),
            scheduled_at=now - timedelta(minutes=2),
        )
        # Stale RUNNING job with PUBLISH_SENT checkpoint -> must become OUTCOME_UNKNOWN
        job_sent = PublishJob(
            user_id=u_a.id,
            account_id=acc.id,
            tiktok_video_id=vid.video_id,
            status="RUNNING",
            checkpoint="PUBLISH_SENT",
            lease_token=uuid.uuid4(),
            lease_expires_at=now - timedelta(minutes=5),
            target_date=vn_today(),
        )
        # Stale PREPARING_MIX job + stale RenderJob
        job_prep = PublishJob(
            user_id=u_a.id,
            account_id=acc.id,
            tiktok_video_id=vid.video_id,
            status="PREPARING_MIX",
            target_date=vn_today(),
            updated_at=now - timedelta(minutes=45),
        )
        render_stale = RenderJob(
            user_id=u_a.id,
            video_id=vid.video_id,
            device_machine_id="pc-1",
            status="RUNNING",
            updated_at=now - timedelta(minutes=45),
        )
        old_event = ActivityEvent(
            user_id=u_a.id,
            level="INFO",
            area="test",
            message="old",
            created_at=now - timedelta(days=95),
        )
        db_session.add_all([job_sched, job_sent, job_prep, render_stale, old_event])
        await db_session.flush()
        job_sent_id = job_sent.id
        job_sched_id = job_sched.id
        job_prep_id = job_prep.id

    # Duplicate active spc_u in same workspace must raise IntegrityError (partial unique index)
    with pytest.raises(IntegrityError):
        async with with_tenant_tx(db_session, u_a.id):
            db_session.add(ShopeeAccount(user_id=u_a.id, name="Dup Shop", spc_u="8009990001"))
            await db_session.flush()

    # While job_sent is RUNNING on acc, get_runnable_publish_jobs skips acc (no double running per account)
    async with db_session.begin():
        runnable_blocked = await call_get_runnable_publish_jobs(db_session, max_rows=10)
    assert runnable_blocked == []

    # recover_stale_running_publish_jobs transitions PUBLISH_SENT -> OUTCOME_UNKNOWN
    async with db_session.begin():
        recovered_pub = await call_recover_stale_running_publish_jobs(db_session, stale_minutes=15)
    assert recovered_pub == 1

    async with with_tenant_tx(db_session, u_a.id):
        refreshed_sent = await db_session.get(PublishJob, job_sent_id)
        assert refreshed_sent is not None
        assert refreshed_sent.status == "OUTCOME_UNKNOWN"

    # Now get_runnable_publish_jobs picks up job_sched and atomically moves it to READY
    async with db_session.begin():
        runnable = await call_get_runnable_publish_jobs(db_session, max_rows=10)
    assert len(runnable) == 1
    assert runnable[0]["id"] == job_sched_id

    # recover_stale_background_jobs recovers render_stale + job_prep (+ download_jobs)
    async with db_session.begin():
        render_rec, mix_rec, dl_rec = await call_recover_stale_background_jobs(db_session, stale_minutes=30)
    assert render_rec == 1
    assert mix_rec == 1
    assert dl_rec == 0

    async with with_tenant_tx(db_session, u_a.id):
        refreshed_prep = await db_session.get(PublishJob, job_prep_id)
        assert refreshed_prep is not None
        assert refreshed_prep.status == "FAILED"
        assert refreshed_prep.error_code == "PREPARE_INTERRUPTED"
        refreshed_vid = (await db_session.execute(select(TiktokVideo))).scalar_one()
        assert refreshed_vid.mix_status == "FAILED"

    # cleanup_expired_records deletes 95-day-old activity_events
    async with db_session.begin():
        cleaned = await call_cleanup_expired_records(db_session)
    assert cleaned["activity_events"] == 1


def test_security_crypto_helpers_and_offline_openapi_export(tmp_path: Path) -> None:
    # Argon2id
    pw_hash = hash_password("MySecretPass99!")
    assert pw_hash.startswith("$argon2id$")
    assert verify_password(pw_hash, "MySecretPass99!") is True
    assert verify_password(pw_hash, "WrongPass99!") is False

    # AES-256-GCM round-trip + tamper detection
    key_hex = "cd" * 32
    encrypted = encrypt_secret("confidential-payload-v3", master_key=key_hex)
    assert b"confidential-payload-v3" not in encrypted
    assert decrypt_secret(encrypted, master_key=key_hex) == "confidential-payload-v3"
    tampered = bytearray(encrypted)
    tampered[-1] ^= 0xFF
    with pytest.raises(InvalidTag):
        decrypt_secret(bytes(tampered), master_key=key_hex)

    # mask_email & verify_internal_secret
    assert mask_email("nguyen.van.a@gmail.com") == "ngu***@gmail.com"
    assert mask_email("ab@test.vn") == "a***@test.vn"
    assert verify_internal_secret("same-secret", "same-secret") is True
    assert verify_internal_secret("wrong-secret", "same-secret") is False

    # Offline OpenAPI export must succeed without DB/Redis connection
    out_file = tmp_path / "openapi.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(V3_ROOT / "infra" / "scripts" / "export_openapi.py"),
            "--repo-root",
            str(V3_ROOT),
            "--out",
            str(out_file),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.returncode == 0, proc.stdout
    schema = json.loads(out_file.read_text(encoding="utf-8"))
    paths = schema["paths"]
    assert "/healthz" in paths
    assert "/api/v3/health" in paths
    assert "/api/v3/auth/login" in paths
    assert "/api/v3/admin/users" in paths
    assert "/api/v3/admin/plans/{code}" in paths
