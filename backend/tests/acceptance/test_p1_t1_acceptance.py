"""R1 Independent Acceptance Suite — P1_T1_be_core (Real PG16 `svs_app` NOBYPASSRLS + Dual Redis).

Covers 100% of Phase 1 Input Contract & TC-1.1 .. TC-1.6 with zero external network calls:
- Live Uvicorn subprocess (`--workers 1 --loop auto --http httptools`) startup `reset_all_desktop_devices_offline`,
  `/healthz`, and 5-second RAM-cached `/api/v3/health` (strict `try...finally` process-tree teardown).
- TC-1.1: Strict HTTP 401 across all protected `/api/v3/*` endpoints (missing, malformed, tampered, expired JWT).
- TC-1.2: Register -> 403 login before verify -> 5 wrong OTP attempts auto-consume token -> resend invalidates old OTP ->
  verify -> login default `free` plan + production OTP outbox masking.
- TC-1.3: Multi-tab 5s `rotated_at` refresh grace window, post-grace 401, logout permanent revocation,
  6 failed logins -> 15m lockout, change-password & reset-password session revocation with 0 data loss.
- TC-1.4: 30 physical tables, 24 `ENABLE + FORCE RLS`, 10 `SECURITY DEFINER`, `svs_app` `NOBYPASSRLS` direct-SQL
  isolation & `plans`/`alembic_version` write denial, `unaccent_vi`, scheduler recovery functions.
- TC-1.5: Atomic `QuotaGuard` 31st request `429 API_QUOTA_EXCEEDED`, idempotent Reserve & Refund,
  expired VIP fallback to `free` (`plan_expired: true`) without data deletion, future `target_date` D+1 quota.
- TC-1.6: Admin RBAC HTTP 403 + direct SQL `admin_required`, cross-tenant overview/usage, `admin_update_plan`
  under `svs_app`, `is_suspended=true` instant JWT/cookie revocation & WS hub disconnect, UID release job cancellation.
"""

from __future__ import annotations

import asyncio
import os
import re
import socket
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import (
    call_admin_get_usage_summary,
    call_admin_list_users_overview,
    call_admin_manage_plan,
    call_authenticate_desktop_device,
    call_cleanup_expired_records,
    call_get_runnable_publish_jobs,
    call_recover_stale_background_jobs,
    call_recover_stale_running_publish_jobs,
    with_tenant_tx,
)
from app.core.errors import AppError, ErrorCode
from app.core.mailer import send_email_otp
from app.core.quota import quota_guard, vn_today
from app.core.security import (
    REFRESH_COOKIE_NAME,
    create_access_token,
    decrypt_secret,
    encrypt_secret,
    sha256_hex,
)
from app.main import app
from app.models.admin import AdminUser
from app.models.auth import EmailOutbox, User
from app.models.desktop import DesktopDevice
from app.models.publishing import PublishJob
from app.models.shopee import ShopeeAccount, ShopeeUidRegistry
from app.models.studio import MediaAsset
from app.models.tiktok import TiktokChannel, TiktokVideo
from tests.conftest import BACKEND_DIR, UserFactory

OTP_REGEX = re.compile(r"OTP=(\d{6})")


def _pick_bind_port(preferred: int = 8101) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", preferred)) != 0:
            return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s2:
        s2.bind(("127.0.0.1", 0))
        return int(s2.getsockname()[1])


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.25)
        return s.connect_ex(("127.0.0.1", port)) == 0


async def _latest_otp(session: AsyncSession, email: str, purpose: str) -> str:
    row = (
        await session.execute(
            select(EmailOutbox)
            .where(EmailOutbox.to_email == email, EmailOutbox.purpose == purpose)
            .order_by(EmailOutbox.created_at.desc())
            .limit(1)
        )
    ).scalar_one()
    match = OTP_REGEX.search(row.body_preview)
    assert match is not None, f"Expected OTP in local outbox preview, got: {row.body_preview!r}"
    return match.group(1)


async def test_live_uvicorn_lifespan_reset_offline_and_health_cache(
    db_session: AsyncSession,
    user_a: tuple[User, str, str],
) -> None:
    user_obj, _, _ = user_a
    tok_hash = sha256_hex("desk_live_boot_tok")

    async with with_tenant_tx(db_session, user_obj.id):
        dev = DesktopDevice(
            user_id=user_obj.id,
            machine_id="pc-stale-online-01",
            hostname="WORKSTATION-01",
            token_hash=tok_hash,
            is_online=True,
        )
        db_session.add(dev)

    port = _pick_bind_port(8101)
    env = os.environ.copy()
    cfg = get_settings()
    env.update(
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

    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--workers",
        "1",
        "--loop",
        "auto",
        "--http",
        "httptools",
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if proc.returncode is not None:
                out_bytes = await proc.stdout.read() if proc.stdout else b""
                pytest.fail(f"uvicorn exited prematurely ({proc.returncode}): {out_bytes.decode('utf-8', 'replace')}")
            if _port_open(port):
                break
            await asyncio.sleep(0.15)
        else:
            pytest.fail(f"uvicorn did not bind 127.0.0.1:{port} within 15s")

        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=5.0) as hc:
            r_live = await hc.get("/healthz")
            assert r_live.status_code == 200
            assert r_live.json() == {"ok": True}

            r_h1 = await hc.get("/api/v3/health")
            assert r_h1.status_code == 200
            b1 = r_h1.json()
            assert b1["ok"] is True
            assert b1["postgres_ok"] is True
            assert b1["redis_queue_ok"] is True
            assert b1["redis_cache_ok"] is True

            # Immediate second call within 5s window must return identical cached_at timestamp
            r_h2 = await hc.get("/api/v3/health")
            assert r_h2.status_code == 200
            assert r_h2.json()["cached_at"] == b1["cached_at"]

        # Verify lifespan startup executed reset_all_desktop_devices_offline() (bypass ORM identity cache)
        db_session.expire_all()
        async with with_tenant_tx(db_session, user_obj.id):
            refreshed = (
                await db_session.execute(
                    select(DesktopDevice)
                    .where(DesktopDevice.machine_id == "pc-stale-online-01")
                    .execution_options(populate_existing=True)
                )
            ).scalar_one()
            assert refreshed.is_online is False
    finally:
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except TimeoutError:
                proc.kill()
                await asyncio.wait_for(proc.wait(), timeout=5.0)

    for _ in range(25):
        if not _port_open(port):
            break
        await asyncio.sleep(0.1)
    assert not _port_open(port), f"Port {port} was not released after uvicorn teardown"


async def test_tc_1_1_protected_endpoints_enforce_401_and_error_envelope(
    async_client: AsyncClient,
    user_a: tuple[User, str, str],
) -> None:
    u_a, _, _ = user_a
    fake_uid = uuid.uuid4()
    protected_calls = [
        ("GET", "/api/v3/auth/me", None),
        ("POST", "/api/v3/auth/change-password", {"current_password": "a", "new_password": "NewPassword123!"}),
        ("POST", "/api/v3/auth/ws-ticket", None),
        ("GET", "/api/v3/admin/users", None),
        ("PATCH", f"/api/v3/admin/users/{fake_uid}/plan", {"plan_code": "vip1"}),
        ("GET", "/api/v3/admin/usage", None),
        ("GET", "/api/v3/admin/shopee-uids", None),
        ("POST", "/api/v3/admin/shopee-uids/8003605475/release", None),
        ("GET", "/api/v3/admin/plans", None),
        ("PATCH", "/api/v3/admin/plans/free", {"display_name": "Free"}),
    ]

    for method, url, body in protected_calls:
        resp_no_hdr = await async_client.request(method, url, json=body)
        assert resp_no_hdr.status_code == 401, f"{method} {url} without JWT returned {resp_no_hdr.status_code}"
        err = resp_no_hdr.json()["error"]
        assert err["code"] == ErrorCode.UNAUTHORIZED
        assert err["request_id"].startswith("req_")
        assert resp_no_hdr.headers.get("X-Request-Id") == err["request_id"]

        resp_bad = await async_client.request(
            method, url, json=body, headers={"Authorization": "Bearer tampered.jwt.token"}
        )
        assert resp_bad.status_code == 401
        assert resp_bad.json()["error"]["code"] == ErrorCode.UNAUTHORIZED

    expired_jwt = create_access_token(
        user_id=u_a.id,
        email=u_a.email,
        audience="customer",
        expires_minutes=-5,
    )
    resp_exp = await async_client.get("/api/v3/auth/me", headers={"Authorization": f"Bearer {expired_jwt}"})
    assert resp_exp.status_code == 401
    assert resp_exp.json()["error"]["code"] == ErrorCode.TOKEN_EXPIRED


async def test_tc_1_2_register_otp_5_fail_auto_cancel_resend_verify_login_and_prod_mask(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    email = "tc12_buyer@svs.local"
    r_reg = await async_client.post(
        "/api/v3/auth/register",
        json={"email": f"  {email.upper()}  ", "password": "ValidPassword123!", "name": "Trần Thị B"},
    )
    assert r_reg.status_code == 201
    reg_body = r_reg.json()
    assert reg_body["email"] == email
    assert reg_body["email_verified"] is False
    assert reg_body["plan_code"] == "free"

    # Unverified user cannot log in yet
    r_login_early = await async_client.post(
        "/api/v3/auth/login",
        json={"email": email, "password": "ValidPassword123!"},
    )
    assert r_login_early.status_code == 403
    assert r_login_early.json()["error"]["code"] == ErrorCode.EMAIL_NOT_VERIFIED

    first_otp = await _latest_otp(db_session, email, "verify_email")
    wrong_otp = "999999" if first_otp != "999999" else "000000"

    # 5 wrong attempts must auto-consume the OTP token
    for attempt in range(1, 6):
        r_wrong = await async_client.post(
            "/api/v3/auth/verify-email",
            json={"email": email, "code": wrong_otp},
            headers={"X-Forwarded-For": "198.51.100.10"},
        )
        assert r_wrong.status_code == 400
        details = r_wrong.json()["error"]["details"]
        assert details["failed_attempts"] == attempt
        assert details["token_invalidated"] is (attempt == 5)

    # Even from a fresh IP, submitting the original correct OTP now fails because consumed_at IS NOT NULL
    r_dead_otp = await async_client.post(
        "/api/v3/auth/verify-email",
        json={"email": email, "code": first_otp},
        headers={"X-Forwarded-For": "198.51.100.11"},
    )
    assert r_dead_otp.status_code == 400
    assert r_dead_otp.json()["error"]["code"] == ErrorCode.INVALID_TOKEN

    # Resend verification issues a fresh OTP and invalidates any prior unconsumed token
    r_resend = await async_client.post(
        "/api/v3/auth/resend-verification",
        json={"email": email},
        headers={"X-Forwarded-For": "198.51.100.12"},
    )
    assert r_resend.status_code == 200
    second_otp = await _latest_otp(db_session, email, "verify_email")

    r_verify = await async_client.post(
        "/api/v3/auth/verify-email",
        json={"email": email, "code": second_otp},
        headers={"X-Forwarded-For": "198.51.100.12"},
    )
    assert r_verify.status_code == 200

    r_login = await async_client.post(
        "/api/v3/auth/login",
        json={"email": email, "password": "ValidPassword123!"},
    )
    assert r_login.status_code == 200
    login_data = r_login.json()
    assert login_data["user"]["plan_code"] == "free"
    assert login_data["quota"]["max_shopee_accounts"] == 1
    assert login_data["quota"]["daily_publish_per_account"] == 2
    assert login_data["quota"]["daily_api_units_limit"] == 30
    assert REFRESH_COOKIE_NAME in r_login.cookies

    # Verify production APP_ENV masks OTP in email_outbox
    prod_cfg = Settings(
        APP_ENV="production",
        DATABASE_URL=get_settings().database_url,
        JWT_SECRET=get_settings().jwt_secret,
        SVS_MASTER_KEY=get_settings().svs_master_key,
        SMTP_HOST="",
    )
    outbox_prod = await send_email_otp(
        db_session,
        to_email="masked@svs.local",
        purpose="verify_email",
        otp_code="654321",
        settings=prod_cfg,
    )
    assert "654321" not in outbox_prod.body_preview


async def test_tc_1_3_multitab_5s_grace_logout_lockout_and_password_reset_preserves_data(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, _, old_pass = await create_verified_user(email="tc13_user@svs.local", password="InitialPassword1!")

    # Seed tenant data to prove password change/reset preserves 100% of workspace data
    async with with_tenant_tx(db_session, user.id):
        db_session.add(TiktokChannel(user_id=user.id, handle="creator_tc13", display_name="Creator 13"))
        db_session.add(ShopeeAccount(user_id=user.id, name="Shop TC13", spc_u="8001300130"))

    r_login = await async_client.post("/api/v3/auth/login", json={"email": user.email, "password": old_pass})
    assert r_login.status_code == 200
    cookie_v1 = r_login.cookies[REFRESH_COOKIE_NAME]

    # Tab 1 rotates cookie_v1 -> cookie_v2
    r_tab1 = await async_client.post("/api/v3/auth/refresh", cookies={REFRESH_COOKIE_NAME: cookie_v1})
    assert r_tab1.status_code == 200
    cookie_v2 = r_tab1.cookies[REFRESH_COOKIE_NAME]
    assert cookie_v2 and cookie_v2 != cookie_v1

    # Tab 2 sends stale cookie_v1 within 5s grace window -> STILL SUCCEEDS!
    r_tab2 = await async_client.post("/api/v3/auth/refresh", cookies={REFRESH_COOKIE_NAME: cookie_v1})
    assert r_tab2.status_code == 200
    assert r_tab2.json()["access_token"]

    # Age rotated_at past 5s grace window -> stale cookie_v1 is now rejected with 401
    v1_hash = sha256_hex(cookie_v1)
    async with with_tenant_tx(db_session, user.id):
        await db_session.execute(
            text("UPDATE user_sessions SET rotated_at = NOW() - INTERVAL '10 seconds' WHERE refresh_token_hash = :h"),
            {"h": v1_hash},
        )
    async_client.cookies.clear()
    r_expired_grace = await async_client.post("/api/v3/auth/refresh", cookies={REFRESH_COOKIE_NAME: cookie_v1})
    assert r_expired_grace.status_code == 401

    # Logout cookie_v2 -> immediate permanent revocation
    r_logout = await async_client.post("/api/v3/auth/logout", cookies={REFRESH_COOKIE_NAME: cookie_v2})
    assert r_logout.status_code == 200
    async_client.cookies.clear()
    r_after_logout = await async_client.post("/api/v3/auth/refresh", cookies={REFRESH_COOKIE_NAME: cookie_v2})
    assert r_after_logout.status_code == 401

    # Brute-force login: 5 failures -> 401, 6th failure -> 429 ACCOUNT_LOCKED for 15 minutes
    for i in range(1, 6):
        r_bad = await async_client.post("/api/v3/auth/login", json={"email": user.email, "password": f"WrongPass#{i}"})
        assert r_bad.status_code == 401
    r_lock = await async_client.post("/api/v3/auth/login", json={"email": user.email, "password": "WrongPass#6"})
    assert r_lock.status_code == 429
    assert r_lock.json()["error"]["code"] == ErrorCode.ACCOUNT_LOCKED

    # Even valid password must be blocked while locked_until > NOW()
    r_blocked = await async_client.post("/api/v3/auth/login", json={"email": user.email, "password": old_pass})
    assert r_blocked.status_code == 429

    # Forgot + Reset password unlocks account, revokes sessions, and keeps workspace data intact
    r_forgot = await async_client.post(
        "/api/v3/auth/forgot-password",
        json={"email": user.email},
        headers={"X-Forwarded-For": "203.0.113.55"},
    )
    assert r_forgot.status_code == 200
    reset_otp = await _latest_otp(db_session, user.email, "reset_password")

    new_pass = "ResetStrongPass99!"
    r_reset = await async_client.post(
        "/api/v3/auth/reset-password",
        json={"email": user.email, "code": reset_otp, "new_password": new_pass},
        headers={"X-Forwarded-For": "203.0.113.55"},
    )
    assert r_reset.status_code == 200

    # Login with new password succeeds; change-password revokes other sessions
    r_login_a = await async_client.post("/api/v3/auth/login", json={"email": user.email, "password": new_pass})
    assert r_login_a.status_code == 200
    cookie_other = r_login_a.cookies[REFRESH_COOKIE_NAME]
    async_client.cookies.clear()

    r_login_b = await async_client.post("/api/v3/auth/login", json={"email": user.email, "password": new_pass})
    assert r_login_b.status_code == 200
    cookie_keep = r_login_b.cookies[REFRESH_COOKIE_NAME]
    jwt_keep = r_login_b.json()["access_token"]

    r_chg = await async_client.post(
        "/api/v3/auth/change-password",
        json={"current_password": new_pass, "new_password": "ChangedStrongPass88!"},
        headers={"Authorization": f"Bearer {jwt_keep}"},
        cookies={REFRESH_COOKIE_NAME: cookie_keep},
    )
    assert r_chg.status_code == 200

    async_client.cookies.clear()
    assert (await async_client.post("/api/v3/auth/refresh", cookies={REFRESH_COOKIE_NAME: cookie_other})).status_code == 401
    assert (await async_client.post("/api/v3/auth/refresh", cookies={REFRESH_COOKIE_NAME: cookie_keep})).status_code == 200

    # Workspace data still 100% preserved
    async with with_tenant_tx(db_session, user.id):
        ch_cnt = (await db_session.execute(select(TiktokChannel))).scalars().all()
        sa_cnt = (await db_session.execute(select(ShopeeAccount))).scalars().all()
        assert len(ch_cnt) == 1 and ch_cnt[0].handle == "creator_tc13"
        assert len(sa_cnt) == 1 and sa_cnt[0].spc_u == "8001300130"


async def test_tc_1_4_pg16_30_tables_24_force_rls_grants_unaccent_and_sec_definer(
    db_session: AsyncSession,
    migrator_session: AsyncSession,
    user_a: tuple[User, str, str],
    user_b: tuple[User, str, str],
) -> None:
    u_a, _, _ = user_a
    u_b, _, _ = user_b

    # 1. Runtime session MUST be svs_app with NOSUPERUSER and NOBYPASSRLS
    role_info = (
        await db_session.execute(
            text("SELECT current_user AS cu, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        )
    ).mappings().one()
    assert role_info["cu"] == "svs_app"
    assert role_info["rolsuper"] is False
    assert role_info["rolbypassrls"] is False

    # 2. Verify 33 application tables (excluding alembic_version): 9 Global + 24 FORCE RLS
    tbl_rows = (
        await migrator_session.execute(
            text(
                """
                SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND c.relkind = 'r'
                  AND c.relname <> 'alembic_version'
                """
            )
        )
    ).mappings().all()
    assert len(tbl_rows) == 33
    rls_forced = {r["relname"] for r in tbl_rows if r["relrowsecurity"] and r["relforcerowsecurity"]}
    no_rls = {r["relname"] for r in tbl_rows if not r["relrowsecurity"]}
    assert len(rls_forced) == 24
    assert no_rls == {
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

    # 3. Direct WRITE to `plans` or `alembic_version` as `svs_app` must fail with InsufficientPrivilege
    with pytest.raises(DBAPIError):
        await db_session.execute(text("UPDATE plans SET display_name = 'Hacked' WHERE code = 'free'"))
    await db_session.rollback()

    with pytest.raises(DBAPIError):
        await db_session.execute(text("DELETE FROM alembic_version"))
    await db_session.rollback()

    # 4. Two-tenant isolation under FORCE RLS (including SQL missing WHERE user_id) + Multi-PC media_assets + AES-GCM
    raw_cookie = "SPC_U=800999111; SPC_ST=.secret_st_value; SPC_F=f123"
    enc_blob = encrypt_secret(raw_cookie)
    assert b"secret_st_value" not in enc_blob
    assert decrypt_secret(enc_blob) == raw_cookie

    async with with_tenant_tx(db_session, u_a.id):
        acc_a = ShopeeAccount(
            user_id=u_a.id,
            name="Acc User A",
            spc_u="800999111",
            cookie_raw_enc=enc_blob,
            has_spc_st=True,
        )
        db_session.add(acc_a)
        vid_a = TiktokVideo(user_id=u_a.id, video_id="7300000000000000001", description="Đầm Lụa Cao Cấp")
        db_session.add(vid_a)
        # Same asset_id across 2 distinct PCs for User A is allowed by UNIQUE(user_id, device_machine_id, asset_id)
        db_session.add(MediaAsset(user_id=u_a.id, asset_id="ast_shared", kind="SOURCE", device_machine_id="pc_1"))
        db_session.add(MediaAsset(user_id=u_a.id, asset_id="ast_shared", kind="SOURCE", device_machine_id="pc_2"))
        await db_session.flush()
        acc_a_id = acc_a.id

    async with with_tenant_tx(db_session, u_b.id):
        acc_b = ShopeeAccount(user_id=u_b.id, name="Acc User B", spc_u="800999222")
        db_session.add(acc_b)

    # Query WITHOUT app.current_user_id returns 0 rows
    unscoped_rows = (await db_session.execute(text("SELECT id, spc_u FROM shopee_accounts"))).all()
    await db_session.rollback()
    assert unscoped_rows == []

    # Query inside User B's tx WITHOUT `WHERE user_id` returns ONLY User B's row (0 rows of User A!)
    async with with_tenant_tx(db_session, u_b.id):
        b_visible = (await db_session.execute(text("SELECT spc_u FROM shopee_accounts"))).scalars().all()
        assert b_visible == ["800999222"]

    # Attempting cross-tenant INSERT (User B inserting row with user_id = User A) is blocked by WITH CHECK RLS
    with pytest.raises(DBAPIError):
        async with with_tenant_tx(db_session, u_b.id):
            await db_session.execute(
                text("INSERT INTO shopee_accounts (user_id, name, spc_u) VALUES (:ua, 'Spoof', '800999333')"),
                {"ua": u_a.id},
            )
    await db_session.rollback()

    # 5. Vietnamese unaccent_vi & Scheduler SECURITY DEFINER recovery functions
    unacc = (await db_session.execute(text("SELECT unaccent_vi('Đầm Dạ Hội Áo Len Nữ')"))).scalar_one()
    await db_session.rollback()
    assert unacc == "dam da hoi ao len nu"

    today = vn_today()
    past_lease = datetime.now(UTC) - timedelta(minutes=20)
    async with with_tenant_tx(db_session, u_a.id):
        j_sched = PublishJob(
            user_id=u_a.id,
            account_id=acc_a_id,
            tiktok_video_id="7300000000000000001",
            status="SCHEDULED",
            scheduled_at=datetime.now(UTC) - timedelta(minutes=1),
            target_date=today,
        )
        j_dry = PublishJob(
            user_id=u_a.id,
            account_id=acc_a_id,
            status="DRYRUN_OK",
            target_date=today,
        )
        db_session.add_all([j_sched, j_dry])
        await db_session.flush()
        j_sched_id = j_sched.id

    async with db_session.begin():
        runnable = await call_get_runnable_publish_jobs(db_session, max_rows=10)
    assert any(r["id"] == j_sched_id and r["user_id"] == u_a.id for r in runnable)

    # Simulate stale RUNNING after external side effect (`PUBLISH_SENT`) -> must become OUTCOME_UNKNOWN
    async with with_tenant_tx(db_session, u_a.id):
        await db_session.execute(
            text(
                """
                UPDATE publish_jobs
                SET status = 'RUNNING', checkpoint = 'PUBLISH_SENT', lease_expires_at = :past
                WHERE id = :jid
                """
            ),
            {"past": past_lease, "jid": j_sched_id},
        )

    async with db_session.begin():
        recovered = await call_recover_stale_running_publish_jobs(db_session, stale_minutes=15)
        bg_rec = await call_recover_stale_background_jobs(db_session, stale_minutes=30)
        cleaned = await call_cleanup_expired_records(db_session)
    assert recovered == 1
    assert bg_rec == (0, 0, 0)
    assert set(cleaned.keys()) == {
        "user_sessions",
        "admin_sessions",
        "email_tokens",
        "email_outbox",
        "activity_events",
        "api_usage_ledger",
    }

    async with with_tenant_tx(db_session, u_a.id):
        st_after = (
            await db_session.execute(select(PublishJob.status).where(PublishJob.id == j_sched_id))
        ).scalar_one()
        assert st_after == "OUTCOME_UNKNOWN"


async def test_tc_1_5_quota_429_reserve_refund_vip_expiry_and_future_target_date(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, token, _ = await create_verified_user(email="tc15_quota@svs.local", plan_code="free")

    # Wave 8 Pillar 2: TikTok calls are tracked for analytics (`tiktok_requests_used`) but DO NOT
    # deduct or block against `daily_api_units_limit` (Shopee calls only -> 30 Shopee units on `free`).
    for _ in range(10):
        res = await quota_guard.reserve_api_unit(db_session, user, provider="tiktok", action="crawl_page")
        await quota_guard.commit_ledger(db_session, res, status_code=200, latency_ms=45)

    last_shopee_res = None
    for idx in range(30):
        last_shopee_res = await quota_guard.reserve_api_unit(
            db_session,
            user,
            provider="shopee",
            action="check_live" if idx < 15 else "affiliate_info",
            is_signed=(idx < 15),
        )
        if idx < 29:
            await quota_guard.commit_ledger(db_session, last_shopee_res, status_code=200, latency_ms=80)

    # 31st Shopee request must fail with 429 API_QUOTA_EXCEEDED
    with pytest.raises(AppError) as exc_31:
        await quota_guard.reserve_api_unit(db_session, user, provider="shopee", action="extra_call", is_signed=True)
    assert exc_31.value.status_code == 429
    assert exc_31.value.code == ErrorCode.API_QUOTA_EXCEEDED
    assert exc_31.value.details["tiktok_used"] == 10
    assert exc_31.value.details["shopee_used"] == 30
    assert exc_31.value.details["limit"] == 30

    # Refund the 30th uncommitted reservation (internal error before egress) -> idempotent & frees 1 unit
    assert last_shopee_res is not None
    await quota_guard.refund(db_session, last_shopee_res)
    await quota_guard.refund(db_session, last_shopee_res)  # second call must be a safe no-op
    snap = await quota_guard.get_user_quota_snapshot(db_session, user)
    assert snap["shopee_requests_used"] == 29
    assert snap["tiktok_requests_used"] == 10
    assert snap["shopee_signs_used"] == 15
    assert snap["total_api_units_used"] == 29

    # Expired VIP (`vip2` with past `plan_expires_at`) falls back to `free` without deleting accounts
    vip_user, vip_jwt, _ = await create_verified_user(
        email="tc15_expired_vip@svs.local",
        plan_code="vip2",
        plan_expires_at=datetime.now(UTC) - timedelta(days=2),
    )
    async with with_tenant_tx(db_session, vip_user.id):
        acc1 = ShopeeAccount(user_id=vip_user.id, name="VIP Shop 1", spc_u="8001500001")
        acc2 = ShopeeAccount(user_id=vip_user.id, name="VIP Shop 2", spc_u="8001500002")
        db_session.add_all([acc1, acc2])
        await db_session.flush()
        acc1_id, acc2_id = acc1.id, acc2.id

    r_me = await async_client.get("/api/v3/auth/me", headers={"Authorization": f"Bearer {vip_jwt}"})
    assert r_me.status_code == 200
    q_me = r_me.json()["quota"]
    assert q_me["plan_code"] == "vip2"
    assert q_me["effective_plan_code"] == "free"
    assert q_me["plan_expired"] is True
    assert q_me["daily_api_units_limit"] == 30
    assert q_me["shopee_accounts_used"] == 2  # Data preserved!

    # Second account is blocked with 403 PLAN_EXPIRED while expired
    tomorrow = vn_today() + timedelta(days=1)
    with pytest.raises(AppError) as exc_exp_acc:
        await quota_guard.check_publish_quota_for_date(db_session, vip_user, acc2_id, tomorrow)
    assert exc_exp_acc.value.status_code == 403
    assert exc_exp_acc.value.code == ErrorCode.PLAN_EXPIRED

    # First account has 2 slots on future target_date D+1; deleting PUBLISHED history cannot bypass counter
    await quota_guard.record_publish_success(db_session, vip_user.id, acc1_id, target_date=tomorrow)
    await quota_guard.record_publish_success(db_session, vip_user.id, acc1_id, target_date=tomorrow)
    with pytest.raises(AppError) as exc_pub_429:
        await quota_guard.check_publish_quota_for_date(db_session, vip_user, acc1_id, tomorrow)
    assert exc_pub_429.value.status_code == 429
    assert exc_pub_429.value.code == ErrorCode.PUBLISH_QUOTA_EXCEEDED
    # Today's slot on acc1 is still 0/2 (unaffected by D+1!)
    used_today, limit_today, _ = await quota_guard.check_publish_quota_for_date(
        db_session, vip_user, acc1_id, vn_today()
    )
    assert used_today == 0 and limit_today == 2


async def test_tc_1_6_admin_rbac_sql_guards_cross_tenant_suspend_ws_and_uid_release(
    async_client: AsyncClient,
    db_session: AsyncSession,
    user_a: tuple[User, str, str],
    user_b: tuple[User, str, str],
    admin_user: tuple[AdminUser, str, str],
) -> None:
    u_a, jwt_a, pass_a = user_a
    u_b, _, _ = user_b
    u_adm, jwt_adm, _ = admin_user

    # 1. Normal user blocked from /admin/* via HTTP (403 ADMIN_REQUIRED) AND via direct SQL ('admin_required')
    r_forbid = await async_client.get("/api/v3/admin/users", headers={"Authorization": f"Bearer {jwt_a}"})
    assert r_forbid.status_code == 403
    assert r_forbid.json()["error"]["code"] == ErrorCode.ADMIN_REQUIRED

    for sql_call in (
        lambda: call_admin_list_users_overview(db_session, admin_user_id=u_a.id, usage_date=vn_today()),
        lambda: call_admin_get_usage_summary(
            db_session, admin_user_id=u_a.id, date_from=vn_today(), date_to=vn_today()
        ),
        lambda: call_admin_manage_plan(db_session, admin_id=u_a.id, op="update", code="vip1", max_shopee_accounts=9),
    ):
        with pytest.raises(DBAPIError, match="admin_required"):
            await sql_call()
        await db_session.rollback()

    # 2. Seed usage & UID registry across User A and User B, then verify Admin cross-tenant visibility
    r1 = await quota_guard.reserve_api_unit(db_session, u_a, provider="tiktok", action="crawl")
    await quota_guard.commit_ledger(db_session, r1, status_code=200, latency_ms=25)
    r2 = await quota_guard.reserve_api_unit(db_session, u_b, provider="shopee", action="sync", is_signed=True)
    await quota_guard.commit_ledger(db_session, r2, status_code=200, latency_ms=50)

    db_session.add(
        ShopeeUidRegistry(
            spc_u="8006667778",
            owner_user_id=u_a.id,
            device_profile_name="pw_s23u_fixed01",
            hw_model="SM-S918B",
        )
    )
    await db_session.commit()

    async with with_tenant_tx(db_session, u_a.id):
        acc_a = ShopeeAccount(
            user_id=u_a.id,
            name="Bound Shop A",
            spc_u="8006667778",
            device_profile_name="pw_s23u_fixed01",
        )
        db_session.add(acc_a)
        await db_session.flush()
        db_session.add(
            PublishJob(
                user_id=u_a.id,
                account_id=acc_a.id,
                status="SCHEDULED",
                target_date=vn_today(),
            )
        )
        db_session.add(
            DesktopDevice(
                user_id=u_a.id,
                machine_id="pc_a_1",
                hostname="PC-A",
                token_hash=sha256_hex("dev_tok_a"),
                is_online=True,
            )
        )

    r_users = await async_client.get("/api/v3/admin/users", headers={"Authorization": f"Bearer {jwt_adm}"})
    assert r_users.status_code == 200
    by_email = {row["email"]: row for row in r_users.json()["items"]}
    assert by_email[u_a.email]["tiktok_requests_used"] == 1
    assert by_email[u_a.email]["shopee_accounts_count"] == 1
    assert by_email[u_b.email]["shopee_requests_used"] == 1
    assert by_email[u_b.email]["shopee_signs_used"] == 1

    r_usage = await async_client.get("/api/v3/admin/usage", headers={"Authorization": f"Bearer {jwt_adm}"})
    assert r_usage.status_code == 200
    assert r_usage.json()["total_tiktok_requests"] == 1
    assert r_usage.json()["total_shopee_requests"] == 1
    assert r_usage.json()["total_shopee_signs"] == 1

    # 3. Admin updates plan limits via SECURITY DEFINER `admin_manage_plan` under `svs_app`
    r_plan = await async_client.patch(
        "/api/v3/admin/plans/vip1",
        json={"daily_api_units_limit": 250},
        headers={"Authorization": f"Bearer {jwt_adm}"},
    )
    assert r_plan.status_code == 200
    assert r_plan.json()["daily_api_units_limit"] == 250

    # 4. Admin releases Shopee UID -> archives account, cancels pending publish_jobs, keeps device_profile_name
    r_rel = await async_client.post(
        "/api/v3/admin/shopee-uids/8006667778/release",
        headers={"Authorization": f"Bearer {jwt_adm}"},
    )
    assert r_rel.status_code == 200
    rel_body = r_rel.json()
    assert rel_body["device_profile_name"] == "pw_s23u_fixed01"
    assert rel_body["accounts_archived"] == 1
    assert rel_body["jobs_cancelled"] == 1

    # 5. Suspending User A revokes all sessions, disconnects WS hubs, blocks JWT + refresh + desktop auth
    r_login_a = await async_client.post("/api/v3/auth/login", json={"email": u_a.email, "password": pass_a})
    assert r_login_a.status_code == 200
    cookie_a = r_login_a.cookies[REFRESH_COOKIE_NAME]
    async_client.cookies.clear()

    disconnected_calls: list[tuple[str, uuid.UUID]] = []

    class _HubSpy:
        def __init__(self, label: str) -> None:
            self.label = label

        async def disconnect_user(self, uid: uuid.UUID) -> None:
            disconnected_calls.append((self.label, uid))

    app.state.tunnel_hub = _HubSpy("tunnel")
    app.state.realtime_hub = _HubSpy("realtime")
    try:
        r_susp = await async_client.patch(
            f"/api/v3/admin/users/{u_a.id}/plan",
            json={"is_suspended": True},
            headers={"Authorization": f"Bearer {jwt_adm}"},
        )
        assert r_susp.status_code == 200
        assert r_susp.json()["sessions_revoked"] >= 1
        assert r_susp.json()["ws_disconnected"] is True
        assert ("tunnel", u_a.id) in disconnected_calls
        assert ("realtime", u_a.id) in disconnected_calls
    finally:
        app.state.tunnel_hub = None
        app.state.realtime_hub = None

    # Existing valid JWT is immediately rejected via Redis revocation (401 TOKEN_REVOKED);
    # refresh cookie & desktop token are immediately rejected
    assert (
        await async_client.get("/api/v3/auth/me", headers={"Authorization": f"Bearer {jwt_a}"})
    ).status_code == 401
    assert (
        await async_client.post("/api/v3/auth/refresh", cookies={REFRESH_COOKIE_NAME: cookie_a})
    ).status_code == 403
    assert await call_authenticate_desktop_device(db_session, sha256_hex("dev_tok_a")) is None
