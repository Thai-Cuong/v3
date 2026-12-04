"""Unit tests for Auth flows, 401 guard (TC-1.1), OTP brute-force (TC-1.2), multi-tab refresh & lockout (TC-1.3), and health."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import with_tenant_tx
from app.core.mailer import send_email_otp
from app.core.redis_client import get_redis_queue
from app.core.security import REFRESH_COOKIE_NAME, sha256_hex
from app.models.auth import EmailOutbox, EmailToken, User, UserSession
from app.models.publishing import UserSetting
from app.models.shopee import ShopeeAccount
from app.routers.health import clear_health_cache


def _extract_otp_from_preview(preview: str) -> str:
    match = re.search(r"OTP=(\d{6})", preview)
    assert match is not None, f"OTP not found in outbox preview: {preview}"
    return match.group(1)


async def test_tc_1_1_unauthenticated_requests_return_401(async_client: AsyncClient) -> None:
    dummy_uid = str(uuid.uuid4())
    protected_calls: list[tuple[str, str, dict[str, object] | None]] = [
        ("GET", "/api/v3/auth/me", None),
        ("POST", "/api/v3/auth/change-password", {"current_password": "a", "new_password": "newpassword123"}),
        ("POST", "/api/v3/auth/ws-ticket", None),
        ("GET", "/api/v3/admin/users", None),
        ("PATCH", f"/api/v3/admin/users/{dummy_uid}/plan", {"plan_code": "vip1"}),
        ("GET", "/api/v3/admin/usage", None),
        ("GET", "/api/v3/admin/shopee-uids", None),
        ("POST", "/api/v3/admin/shopee-uids/8001234567/release", None),
        ("GET", "/api/v3/admin/plans", None),
        ("PATCH", "/api/v3/admin/plans/free", {"daily_api_units_limit": 40}),
    ]

    for method, path, body in protected_calls:
        resp = await async_client.request(method, path, json=body)
        assert resp.status_code == 401, f"Expected 401 for {method} {path}, got {resp.status_code}: {resp.text}"
        payload = resp.json()
        assert "error" in payload
        assert payload["error"]["code"] == "UNAUTHORIZED"
        assert payload["error"]["request_id"].startswith("req_")


async def test_tc_1_2_register_otp_bruteforce_resend_verify_and_login(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    email = "userA@test.local"
    password = "SecurePassword123!"

    # 1. Register
    reg_resp = await async_client.post(
        "/api/v3/auth/register",
        json={"email": email, "password": password, "name": "Nguyen Van A"},
    )
    assert reg_resp.status_code == 201, reg_resp.text
    reg_data = reg_resp.json()
    assert reg_data["email"] == "usera@test.local"
    assert reg_data["email_verified"] is False
    assert reg_data["plan_code"] == "free"

    # Login before verify must return 403 EMAIL_NOT_VERIFIED
    early_login = await async_client.post("/api/v3/auth/login", json={"email": email, "password": password})
    assert early_login.status_code == 403
    assert early_login.json()["error"]["code"] == "EMAIL_NOT_VERIFIED"

    # Read first OTP from email_outbox
    first_outbox = (
        await db_session.execute(
            select(EmailOutbox).where(EmailOutbox.to_email == "usera@test.local").order_by(EmailOutbox.created_at.desc())
        )
    ).scalars().first()
    assert first_outbox is not None
    first_otp = _extract_otp_from_preview(first_outbox.body_preview)
    wrong_otp = "000000" if first_otp != "000000" else "999999"

    # 2. Enter wrong OTP 5 times -> 5th failure must auto-invalidate token (consumed_at IS NOT NULL)
    for attempt in range(1, 6):
        bad_resp = await async_client.post(
            "/api/v3/auth/verify-email",
            json={"email": email, "code": wrong_otp},
        )
        assert bad_resp.status_code == 400
        err_details = bad_resp.json()["error"]["details"]
        assert err_details["failed_attempts"] == attempt
        assert err_details["token_invalidated"] is (attempt == 5)

    first_token = (
        await db_session.execute(
            select(EmailToken).where(EmailToken.purpose == "verify_email").order_by(EmailToken.created_at.desc())
        )
    ).scalars().first()
    assert first_token is not None
    assert first_token.failed_attempts == 5
    assert first_token.consumed_at is not None

    # 3. Resend verification -> creates new OTP, invalidates old, rate limits 2nd resend within 60s
    resend_resp = await async_client.post("/api/v3/auth/resend-verification", json={"email": email})
    assert resend_resp.status_code == 200

    resend_rl = await async_client.post("/api/v3/auth/resend-verification", json={"email": email})
    assert resend_rl.status_code == 429
    assert resend_rl.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"

    db_session.expire_all()
    second_outbox = (
        await db_session.execute(
            select(EmailOutbox).where(EmailOutbox.to_email == "usera@test.local").order_by(EmailOutbox.created_at.desc())
        )
    ).scalars().first()
    assert second_outbox is not None
    assert second_outbox.id != first_outbox.id
    second_otp = _extract_otp_from_preview(second_outbox.body_preview)

    # 4. Verify with new OTP -> 200 OK
    verify_resp = await async_client.post(
        "/api/v3/auth/verify-email",
        json={"email": email, "code": second_otp},
    )
    assert verify_resp.status_code == 200, verify_resp.text

    # 5. Login -> 200 OK, default free plan limits
    login_resp = await async_client.post("/api/v3/auth/login", json={"email": email, "password": password})
    assert login_resp.status_code == 200, login_resp.text
    login_data = login_resp.json()
    assert login_data["access_token"]
    assert login_data["user"]["email_verified"] is True
    assert login_data["quota"]["plan_code"] == "free"
    assert login_data["quota"]["max_shopee_accounts"] == 1
    assert login_data["quota"]["daily_publish_per_account"] == 2
    assert login_data["quota"]["daily_api_units_limit"] == 30
    assert REFRESH_COOKIE_NAME in login_resp.cookies


async def test_tc_1_3_multitab_refresh_logout_lockout_and_password_reset(
    async_client: AsyncClient,
    db_session: AsyncSession,
    user_a: tuple[User, str, str],
) -> None:
    u_a, _, password = user_a

    # Seed workspace data to verify password change/reset preserves 100% of user data
    async with with_tenant_tx(db_session, u_a.id):
        db_session.add(UserSetting(user_id=u_a.id, key="daily_quota", value_json=5))
        db_session.add(ShopeeAccount(user_id=u_a.id, name="Preserved Shop", spc_u="8007778889"))
        await db_session.flush()

    # 1. Login -> capture initial refresh cookie
    login_resp = await async_client.post(
        "/api/v3/auth/login",
        json={"email": u_a.email, "password": password},
    )
    assert login_resp.status_code == 200
    cookie_1 = login_resp.cookies.get(REFRESH_COOKIE_NAME)
    assert cookie_1 is not None

    # 2. Tab 1 refreshes with cookie_1 -> receives new cookie_2
    async_client.cookies.clear()
    async_client.cookies.set(REFRESH_COOKIE_NAME, cookie_1)
    tab1_resp = await async_client.post("/api/v3/auth/refresh")
    assert tab1_resp.status_code == 200
    cookie_2 = tab1_resp.cookies.get(REFRESH_COOKIE_NAME)
    assert cookie_2 is not None
    assert cookie_2 != cookie_1

    # 3. Tab 2 refreshes concurrently with OLD cookie_1 within 5s grace -> 200 OK, NO duplicate Set-Cookie
    async_client.cookies.clear()
    async_client.cookies.set(REFRESH_COOKIE_NAME, cookie_1)
    tab2_resp = await async_client.post("/api/v3/auth/refresh")
    assert tab2_resp.status_code == 200
    assert tab2_resp.json()["access_token"]
    assert REFRESH_COOKIE_NAME not in tab2_resp.cookies

    # 4. After 5s grace window expires, old cookie_1 is rejected with 401
    async with with_tenant_tx(db_session, u_a.id):
        await db_session.execute(
            update(UserSession)
            .where(UserSession.refresh_token_hash == sha256_hex(cookie_1))
            .values(rotated_at=datetime.now(UTC) - timedelta(seconds=10))
        )
    if db_session.in_transaction():
        await db_session.commit()

    async_client.cookies.clear()
    async_client.cookies.set(REFRESH_COOKIE_NAME, cookie_1)
    late_resp = await async_client.post("/api/v3/auth/refresh")
    assert late_resp.status_code == 401

    # 5. Logout with cookie_2 -> blocks cookie_2 immediately and permanently
    async_client.cookies.clear()
    async_client.cookies.set(REFRESH_COOKIE_NAME, cookie_2)
    logout_resp = await async_client.post("/api/v3/auth/logout")
    assert logout_resp.status_code == 200

    async_client.cookies.clear()
    async_client.cookies.set(REFRESH_COOKIE_NAME, cookie_2)
    after_logout = await async_client.post("/api/v3/auth/refresh")
    assert after_logout.status_code == 401

    # 6. Brute-force login: 6 consecutive wrong passwords lock account for 15 minutes
    for idx in range(1, 6):
        wrong_resp = await async_client.post(
            "/api/v3/auth/login",
            json={"email": u_a.email, "password": "WrongPassword!"},
        )
        assert wrong_resp.status_code == 401, f"Attempt {idx} expected 401"

    lock_resp = await async_client.post(
        "/api/v3/auth/login",
        json={"email": u_a.email, "password": "WrongPassword!"},
    )
    assert lock_resp.status_code == 429
    assert lock_resp.json()["error"]["code"] == "ACCOUNT_LOCKED"

    # Even correct password is rejected while locked
    locked_good = await async_client.post(
        "/api/v3/auth/login",
        json={"email": u_a.email, "password": password},
    )
    assert locked_good.status_code == 429
    assert locked_good.json()["error"]["code"] == "ACCOUNT_LOCKED"

    # Unlock by clearing locked_until to test change-password multi-session revocation
    await db_session.execute(
        update(User).where(User.id == u_a.id).values(locked_until=None, failed_login_count=0)
    )
    await db_session.commit()

    sess1 = await async_client.post("/api/v3/auth/login", json={"email": u_a.email, "password": password})
    assert sess1.status_code == 200
    tok1 = sess1.json()["access_token"]
    c_sess1 = sess1.cookies.get(REFRESH_COOKIE_NAME)
    assert c_sess1 is not None

    async_client.cookies.clear()
    sess2 = await async_client.post("/api/v3/auth/login", json={"email": u_a.email, "password": password})
    assert sess2.status_code == 200
    c_sess2 = sess2.cookies.get(REFRESH_COOKIE_NAME)
    assert c_sess2 is not None

    # 7. Change password from session 1 -> revokes session 2, keeps session 1 alive
    new_pw = "UpdatedPass456!"
    async_client.cookies.clear()
    async_client.cookies.set(REFRESH_COOKIE_NAME, c_sess1)
    chg_resp = await async_client.post(
        "/api/v3/auth/change-password",
        headers={"Authorization": f"Bearer {tok1}"},
        json={"current_password": password, "new_password": new_pw},
    )
    assert chg_resp.status_code == 200

    async_client.cookies.clear()
    async_client.cookies.set(REFRESH_COOKIE_NAME, c_sess2)
    revoked_sess2 = await async_client.post("/api/v3/auth/refresh")
    assert revoked_sess2.status_code == 401

    async_client.cookies.clear()
    async_client.cookies.set(REFRESH_COOKIE_NAME, c_sess1)
    kept_sess1 = await async_client.post("/api/v3/auth/refresh")
    assert kept_sess1.status_code == 200
    c_after_chg = kept_sess1.cookies.get(REFRESH_COOKIE_NAME)
    assert c_after_chg is not None

    # 8. Forgot password & resend-verification -> anti-enumeration: non-existent email returns HTTP 200 with 0 outbox rows
    outbox_before = (
        await db_session.execute(
            select(EmailOutbox).where(EmailOutbox.to_email == "nobody@test.local")
        )
    ).scalars().all()
    assert len(outbox_before) == 0

    forgot_missing = await async_client.post("/api/v3/auth/forgot-password", json={"email": "nobody@test.local"})
    assert forgot_missing.status_code == 200
    assert forgot_missing.json()["ok"] is True

    resend_missing = await async_client.post("/api/v3/auth/resend-verification", json={"email": "nobody@test.local"})
    assert resend_missing.status_code == 200
    assert resend_missing.json()["ok"] is True

    outbox_after = (
        await db_session.execute(
            select(EmailOutbox).where(EmailOutbox.to_email == "nobody@test.local")
        )
    ).scalars().all()
    assert len(outbox_after) == 0

    forgot_resp = await async_client.post("/api/v3/auth/forgot-password", json={"email": u_a.email})
    assert forgot_resp.status_code == 200
    assert "Mã xác nhận đã được gửi" in forgot_resp.json()["message"]

    reset_outbox = (
        await db_session.execute(
            select(EmailOutbox)
            .where(EmailOutbox.to_email == u_a.email, EmailOutbox.purpose == "reset_password")
            .order_by(EmailOutbox.created_at.desc())
        )
    ).scalars().first()
    assert reset_outbox is not None
    reset_otp = _extract_otp_from_preview(reset_outbox.body_preview)

    final_pw = "FinalResetPass789!"
    reset_resp = await async_client.post(
        "/api/v3/auth/reset-password",
        json={"email": u_a.email, "code": reset_otp, "new_password": final_pw},
    )
    assert reset_resp.status_code == 200

    # Session created before reset must now be revoked
    async_client.cookies.clear()
    async_client.cookies.set(REFRESH_COOKIE_NAME, c_after_chg)
    old_after_reset = await async_client.post("/api/v3/auth/refresh")
    assert old_after_reset.status_code == 401

    # Login with final password succeeds AND workspace data is 100% preserved
    final_login = await async_client.post("/api/v3/auth/login", json={"email": u_a.email, "password": final_pw})
    assert final_login.status_code == 200

    async with with_tenant_tx(db_session, u_a.id):
        preserved_acc = (await db_session.execute(select(ShopeeAccount))).scalar_one()
        assert preserved_acc.name == "Preserved Shop"
        preserved_setting = (await db_session.execute(select(UserSetting))).scalar_one()
        assert preserved_setting.value_json == 5


async def test_ws_ticket_health_cache_and_production_mailer_masking(
    async_client: AsyncClient,
    db_session: AsyncSession,
    user_a: tuple[User, str, str],
) -> None:
    u_a, token_a, _ = user_a

    # 1. ws-ticket stored in real redis_queue with TTL <= 30s
    ticket_resp = await async_client.post(
        "/api/v3/auth/ws-ticket",
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert ticket_resp.status_code == 200
    t_data = ticket_resp.json()
    assert t_data["expires_in"] == 30
    redis_q = get_redis_queue()
    stored_uid = await redis_q.get(get_settings().prefixed_key(f"ws_ticket:{t_data['ticket']}"))
    assert stored_uid == str(u_a.id)

    # 2. /healthz + 5s RAM-cached /api/v3/health
    live_resp = await async_client.get("/healthz")
    assert live_resp.status_code == 200
    assert live_resp.json() == {"ok": True}

    clear_health_cache()
    h1 = await async_client.get("/api/v3/health")
    assert h1.status_code == 200
    h1_data = h1.json()
    assert h1_data["ok"] is True
    assert h1_data["postgres_ok"] is True
    assert h1_data["redis_queue_ok"] is True
    assert h1_data["redis_cache_ok"] is True

    h2 = await async_client.get("/api/v3/health")
    assert h2.status_code == 200
    assert h2.json()["cached_at"] == h1_data["cached_at"]

    # 3. Production mailer masks plain OTP in email_outbox
    prod_settings = Settings(APP_ENV="production", SMTP_HOST="")
    outbox = await send_email_otp(
        db_session,
        to_email="prod@test.local",
        purpose="verify_email",
        otp_code="654321",
        settings=prod_settings,
    )
    await db_session.commit()
    assert "654321" not in outbox.body_preview
