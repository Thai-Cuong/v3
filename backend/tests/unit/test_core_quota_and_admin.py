"""Unit tests for QuotaGuard (TC-1.5) and Admin RBAC + 3 SECURITY DEFINER + Suspend + UID Release (TC-1.6)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import (
    call_admin_get_usage_summary,
    call_admin_list_users_overview,
    call_admin_manage_plan,
    with_tenant_tx,
)
from app.core.errors import AppError, ErrorCode
from app.core.quota import quota_guard, vn_today
from app.core.security import REFRESH_COOKIE_NAME, create_access_token
from app.main import app
from app.models.admin import AdminUser
from app.models.auth import User
from app.models.publishing import PublishJob
from app.models.quota import ApiUsageLedger, UsageDaily
from app.models.shopee import ShopeeAccount, ShopeeUidRegistry
from tests.conftest import UserFactory


class _RecordingHub:
    def __init__(self) -> None:
        self.disconnected: list[uuid.UUID] = []

    async def disconnect_user(self, user_id: uuid.UUID) -> None:
        self.disconnected.append(user_id)


async def test_tc_1_5_quota_429_reserve_refund_plan_expiry_and_future_target_date(
    async_client: AsyncClient,
    db_session: AsyncSession,
    user_a: tuple[User, str, str],
    create_verified_user: UserFactory,
) -> None:
    u_a, token_a, _ = user_a

    # 1. Wave 8 Pillar 2: TikTok calls are tracked (`tiktok_requests_used`) but DO NOT consume `daily_api_units_limit`.
    # Consume 10 TikTok + 30 Shopee (12 signed + 18 unsigned) on free plan (limit = 30 Shopee units)
    for idx in range(10):
        res = await quota_guard.reserve_api_unit(
            db_session,
            u_a,
            provider="tiktok",
            action="tiktok.crawl",
        )
        await quota_guard.commit_ledger(db_session, res, status_code=200, latency_ms=100 + idx)

    for idx in range(30):
        res = await quota_guard.reserve_api_unit(
            db_session,
            u_a,
            provider="shopee",
            action="shopee.sync" if idx < 12 else "shopee.unsigned_info",
            is_signed=(idx < 12),
        )
        await quota_guard.commit_ledger(db_session, res, status_code=200, latency_ms=80)

    # 31st Shopee request must fail with 429 API_QUOTA_EXCEEDED
    with pytest.raises(AppError) as exc_info:
        await quota_guard.reserve_api_unit(db_session, u_a, provider="shopee", action="shopee.over_limit")
    assert exc_info.value.status_code == 429
    assert exc_info.value.code == ErrorCode.API_QUOTA_EXCEEDED
    assert exc_info.value.details["tiktok_used"] == 10
    assert exc_info.value.details["shopee_used"] == 30
    assert exc_info.value.details["limit"] == 30

    # Verify UsageDaily & ApiUsageLedger counts (shopee_signs_used=12 does NOT double count)
    async with with_tenant_tx(db_session, u_a.id):
        daily = (await db_session.execute(select(UsageDaily))).scalar_one()
        assert daily.tiktok_requests_used == 10
        assert daily.shopee_requests_used == 30
        assert daily.shopee_signs_used == 12
        ledger_count = (await db_session.execute(select(func.count(ApiUsageLedger.id)))).scalar_one()
        assert ledger_count == 40

    # 2. Reserve & Refund on internal failure before egress leaves counters unchanged and 0 ledger rows
    u_ref, _, _ = await create_verified_user(email="refund@test.local", plan_code="free")
    reserved = await quota_guard.reserve_api_unit(
        db_session,
        u_ref,
        provider="shopee",
        action="shopee.precheck",
        is_signed=True,
    )
    await quota_guard.refund(db_session, reserved)
    # Second refund call is idempotent
    await quota_guard.refund(db_session, reserved)

    async with with_tenant_tx(db_session, u_ref.id):
        ref_daily = (await db_session.execute(select(UsageDaily))).scalar_one()
        assert ref_daily.shopee_requests_used == 0
        assert ref_daily.shopee_signs_used == 0
        ref_ledger = (await db_session.execute(select(func.count(ApiUsageLedger.id)))).scalar_one()
        assert ref_ledger == 0

    # 3. Expired VIP2 falls back to free (plan_expired=True) WITHOUT deleting existing data
    u_exp, tok_exp, _ = await create_verified_user(
        email="expired_vip@test.local",
        plan_code="vip2",
        plan_expires_at=datetime.now(UTC) - timedelta(hours=2),
    )
    async with with_tenant_tx(db_session, u_exp.id):
        acc1 = ShopeeAccount(
            user_id=u_exp.id,
            name="Old VIP Acc 1",
            spc_u="8005551111",
            created_at=datetime.now(UTC) - timedelta(days=2),
        )
        acc2 = ShopeeAccount(
            user_id=u_exp.id,
            name="Old VIP Acc 2",
            spc_u="8005552222",
            created_at=datetime.now(UTC) - timedelta(days=1),
        )
        db_session.add_all([acc1, acc2])
        await db_session.flush()
        acc1_id, acc2_id = acc1.id, acc2.id

    me_resp = await async_client.get("/api/v3/auth/me", headers={"Authorization": f"Bearer {tok_exp}"})
    assert me_resp.status_code == 200
    q = me_resp.json()["quota"]
    assert q["plan_code"] == "vip2"
    assert q["effective_plan_code"] == "free"
    assert q["plan_expired"] is True
    assert q["daily_api_units_limit"] == 30
    assert q["daily_publish_per_account"] == 2
    assert q["shopee_accounts_used"] == 2  # Data preserved!

    # Second account blocked with 403 PLAN_EXPIRED; first account still allowed up to 2/day
    used_acc1, lim_acc1, _ = await quota_guard.check_publish_quota_for_date(db_session, u_exp, acc1_id, vn_today())
    assert (used_acc1, lim_acc1) == (0, 2)
    with pytest.raises(AppError) as exp_err:
        await quota_guard.check_publish_quota_for_date(db_session, u_exp, acc2_id, vn_today())
    assert exp_err.value.status_code == 403
    assert exp_err.value.code == ErrorCode.PLAN_EXPIRED

    # 4. Future date D+1 publish quota check does NOT deduct today and resists history deletion
    tomorrow = vn_today() + timedelta(days=1)
    async with with_tenant_tx(db_session, u_a.id):
        shop_a = ShopeeAccount(user_id=u_a.id, name="Sched Shop", spc_u="8006661111")
        db_session.add(shop_a)
        await db_session.flush()
        shop_a_id = shop_a.id
        db_session.add_all(
            [
                PublishJob(user_id=u_a.id, account_id=shop_a_id, status="SCHEDULED", target_date=tomorrow),
                PublishJob(user_id=u_a.id, account_id=shop_a_id, status="SCHEDULED", target_date=tomorrow),
            ]
        )
        await db_session.flush()

    # Tomorrow is full (2/2 on free), but today still has 0/2
    with pytest.raises(AppError) as pub_err:
        await quota_guard.check_publish_quota_for_date(db_session, u_a, shop_a_id, tomorrow)
    assert pub_err.value.status_code == 429
    assert pub_err.value.code == ErrorCode.PUBLISH_QUOTA_EXCEEDED
    assert pub_err.value.details["target_date"] == tomorrow.isoformat()

    today_used, today_lim, _ = await quota_guard.check_publish_quota_for_date(db_session, u_a, shop_a_id, vn_today())
    assert (today_used, today_lim) == (0, 2)

    # Recording actual publish success in usage_daily_accounts counts even with 0 publish_jobs rows
    await quota_guard.record_publish_success(db_session, u_a.id, shop_a_id, vn_today())
    await quota_guard.record_publish_success(db_session, u_a.id, shop_a_id, vn_today())
    with pytest.raises(AppError) as pub_today_err:
        await quota_guard.check_publish_quota_for_date(db_session, u_a, shop_a_id, vn_today())
    assert pub_today_err.value.status_code == 429
    assert pub_today_err.value.code == ErrorCode.PUBLISH_QUOTA_EXCEEDED


async def test_tc_1_6_admin_rbac_sec_definer_suspend_and_uid_release(
    async_client: AsyncClient,
    db_session: AsyncSession,
    user_a: tuple[User, str, str],
    user_b: tuple[User, str, str],
    admin_user: tuple[AdminUser, str, str],
) -> None:
    u_a, token_a, pass_a = user_a
    u_b, _, _ = user_b
    _, token_admin, _ = admin_user

    # 1. Regular user blocked 403 ADMIN_REQUIRED on all /api/v3/admin/* endpoints
    for method, path, body in [
        ("GET", "/api/v3/admin/users", None),
        ("GET", f"/api/v3/admin/users/{u_b.id}/workspace", None),
        ("PATCH", f"/api/v3/admin/users/{u_b.id}/plan", {"plan_code": "vip2"}),
        ("GET", "/api/v3/admin/shopee-accounts", None),
        ("GET", "/api/v3/admin/usage", None),
        ("GET", "/api/v3/admin/shopee-uids", None),
        ("POST", "/api/v3/admin/shopee-uids/8003605475/release", None),
        ("GET", "/api/v3/admin/plans", None),
        ("PATCH", "/api/v3/admin/plans/vip1", {"daily_api_units_limit": 250}),
    ]:
        r = await async_client.request(
            method, path, headers={"Authorization": f"Bearer {token_a}"}, json=body
        )
        assert r.status_code == 403, f"Expected 403 for non-admin on {method} {path}, got {r.status_code}"
        assert r.json()["error"]["code"] == ErrorCode.ADMIN_REQUIRED

    # 2. Direct SQL call to all 3 Admin SECURITY DEFINER functions by non-admin raises `admin_required`
    with pytest.raises(DBAPIError, match="admin_required"):
        await call_admin_list_users_overview(db_session, admin_user_id=u_a.id, usage_date=vn_today())
    await db_session.rollback()

    with pytest.raises(DBAPIError, match="admin_required"):
        await call_admin_get_usage_summary(
            db_session, admin_user_id=u_a.id, date_from=vn_today(), date_to=vn_today()
        )
    await db_session.rollback()

    with pytest.raises(DBAPIError, match="admin_required"):
        await call_admin_manage_plan(db_session, admin_id=u_a.id, op="update", code="vip1", daily_api_units_limit=999)
    await db_session.rollback()

    # Seed cross-tenant accounts, usage, UID registry, and pending publish job
    async with with_tenant_tx(db_session, u_a.id):
        acc_a = ShopeeAccount(
            user_id=u_a.id,
            name="Acc A",
            spc_u="8003605475",
            device_profile_name="prof_8003605475",
        )
        db_session.add(acc_a)
        await db_session.flush()
        acc_a_id = acc_a.id
        db_session.add(
            PublishJob(
                user_id=u_a.id,
                account_id=acc_a_id,
                status="SCHEDULED",
                target_date=vn_today(),
            )
        )
        await db_session.flush()

    async with with_tenant_tx(db_session, u_b.id):
        db_session.add(ShopeeAccount(user_id=u_b.id, name="Acc B", spc_u="8003609999"))
        await db_session.flush()

    db_session.add(
        ShopeeUidRegistry(
            spc_u="8003605475",
            owner_user_id=u_a.id,
            last_owner_user_id=u_a.id,
            device_profile_name="prof_8003605475",
            hw_model="SM-S918B",
            cooldown_until=datetime.now(UTC) + timedelta(hours=24),
        )
    )
    await db_session.commit()

    r_tt = await quota_guard.reserve_api_unit(db_session, u_a, provider="tiktok", action="tiktok.crawl")
    await quota_guard.commit_ledger(db_session, r_tt, status_code=200, latency_ms=110)
    r_sp = await quota_guard.reserve_api_unit(
        db_session, u_b, provider="shopee", action="shopee.check_live", is_signed=True
    )
    await quota_guard.commit_ledger(db_session, r_sp, status_code=200, latency_ms=95)

    admin_headers = {"Authorization": f"Bearer {token_admin}"}

    # 3. Admin reads cross-tenant users overview & usage summary via SECURITY DEFINER under svs_app
    users_resp = await async_client.get("/api/v3/admin/users", headers=admin_headers)
    assert users_resp.status_code == 200
    users_by_email = {row["email"]: row for row in users_resp.json()["items"]}
    assert users_by_email["usera@test.local"]["shopee_accounts_count"] == 1
    assert users_by_email["usera@test.local"]["tiktok_requests_used"] == 1
    assert users_by_email["userb@test.local"]["shopee_accounts_count"] == 1
    assert users_by_email["userb@test.local"]["shopee_requests_used"] == 1
    assert users_by_email["userb@test.local"]["shopee_signs_used"] == 1

    usage_resp = await async_client.get("/api/v3/admin/usage", headers=admin_headers)
    assert usage_resp.status_code == 200
    usage_data = usage_resp.json()
    assert usage_data["total_tiktok_requests"] == 1
    assert usage_data["total_shopee_requests"] == 1
    assert usage_data["total_shopee_signs"] == 1

    # 4. Admin updates plan under svs_app via admin_update_plan SECURITY DEFINER
    plans_before = await async_client.get("/api/v3/admin/plans", headers=admin_headers)
    assert plans_before.status_code == 200
    assert len(plans_before.json()["items"]) == 4

    plan_patch = await async_client.patch(
        "/api/v3/admin/plans/vip1",
        headers=admin_headers,
        json={"daily_api_units_limit": 250, "price_vnd_monthly": 199000},
    )
    assert plan_patch.status_code == 200
    assert plan_patch.json()["daily_api_units_limit"] == 250
    assert plan_patch.json()["price_vnd_monthly"] == 199000

    # 5. Admin suspends user_a -> revokes sessions, disconnects WS hubs, blocks JWT immediately
    tunnel_hub = _RecordingHub()
    realtime_hub = _RecordingHub()
    app.state.tunnel_hub = tunnel_hub
    app.state.realtime_hub = realtime_hub

    login_a = await async_client.post("/api/v3/auth/login", json={"email": u_a.email, "password": pass_a})
    assert login_a.status_code == 200
    jwt_a = login_a.json()["access_token"]
    refresh_a = login_a.cookies.get(REFRESH_COOKIE_NAME)
    assert refresh_a is not None

    suspend_resp = await async_client.patch(
        f"/api/v3/admin/users/{u_a.id}/plan",
        headers=admin_headers,
        json={"is_suspended": True},
    )
    assert suspend_resp.status_code == 200
    s_data = suspend_resp.json()
    assert s_data["user"]["is_suspended"] is True
    assert s_data["sessions_revoked"] >= 1
    assert s_data["ws_disconnected"] is True
    assert u_a.id in tunnel_hub.disconnected
    assert u_a.id in realtime_hub.disconnected

    # Existing valid JWT is immediately rejected via Redis revocation (401 TOKEN_REVOKED);
    # refresh cookie is blocked with 403 ACCOUNT_SUSPENDED
    blocked_me = await async_client.get("/api/v3/auth/me", headers={"Authorization": f"Bearer {jwt_a}"})
    assert blocked_me.status_code == 401
    assert blocked_me.json()["error"]["code"] == ErrorCode.TOKEN_REVOKED

    async_client.cookies.clear()
    async_client.cookies.set(REFRESH_COOKIE_NAME, refresh_a)
    blocked_refresh = await async_client.post("/api/v3/auth/refresh")
    assert blocked_refresh.status_code == 403
    assert blocked_refresh.json()["error"]["code"] == ErrorCode.ACCOUNT_SUSPENDED

    # 6. Admin unsuspends and upgrades user_a to vip2 -> fresh token on /auth/me reflects 3 acc, 50/acc, 1000 units
    upgrade_resp = await async_client.patch(
        f"/api/v3/admin/users/{u_a.id}/plan",
        headers=admin_headers,
        json={"is_suspended": False, "plan_code": "vip2", "clear_plan_expiry": True},
    )
    assert upgrade_resp.status_code == 200
    assert upgrade_resp.json()["user"]["plan_code"] == "vip2"

    fresh_jwt_a = create_access_token(user_id=u_a.id, email=u_a.email, audience="customer")
    me_vip2 = await async_client.get("/api/v3/auth/me", headers={"Authorization": f"Bearer {fresh_jwt_a}"})
    assert me_vip2.status_code == 200
    q2 = me_vip2.json()["quota"]
    assert q2["effective_plan_code"] == "vip2"
    assert q2["max_shopee_accounts"] == 3
    assert q2["daily_publish_per_account"] == 50
    assert q2["daily_api_units_limit"] == 1000

    # 7. Admin workspace & global Shopee accounts overview (with_tenant_tx, zero secrets)
    ws_resp = await async_client.get(f"/api/v3/admin/users/{u_a.id}/workspace", headers=admin_headers)
    assert ws_resp.status_code == 200
    ws_data = ws_resp.json()
    assert ws_data["user"]["email"] == "usera@test.local"
    assert ws_data["summary"]["shopee_accounts_count"] == 1
    assert ws_data["shopee_accounts"][0]["spc_u"] == "8003605475"
    assert "cookie" not in ws_resp.text.lower().replace("cookie_status", "")

    global_accs = await async_client.get("/api/v3/admin/shopee-accounts?search=userb@test.local", headers=admin_headers)
    assert global_accs.status_code == 200
    assert global_accs.json()["total"] == 1
    assert global_accs.json()["items"][0]["spc_u"] == "8003609999"
    assert global_accs.json()["items"][0]["owner_email"] == "userb@test.local"

    # 8. Admin UID lookup & release archives account, cancels pending publish jobs, preserves device_profile_name
    uids_resp = await async_client.get("/api/v3/admin/shopee-uids?search=8003605475", headers=admin_headers)
    assert uids_resp.status_code == 200
    assert uids_resp.json()["total"] == 1
    assert uids_resp.json()["items"][0]["owner_email"] == "usera@test.local"

    rel_resp = await async_client.post("/api/v3/admin/shopee-uids/8003605475/release", headers=admin_headers)
    assert rel_resp.status_code == 200
    rel_data = rel_resp.json()
    assert rel_data["spc_u"] == "8003605475"
    assert rel_data["device_profile_name"] == "prof_8003605475"
    assert rel_data["accounts_archived"] == 1
    assert rel_data["jobs_cancelled"] == 1

    db_session.expire_all()
    async with with_tenant_tx(db_session, u_a.id):
        job_after = (await db_session.execute(select(PublishJob))).scalar_one()
        assert job_after.status == "CANCELLED"
        acc_after = await db_session.get(ShopeeAccount, acc_a_id)
        assert acc_after is not None
        assert acc_after.archived_at is not None


async def test_quota_snapshot_does_not_leak_autobegin_transaction(
    async_client: AsyncClient,
    db_session: AsyncSession,
    user_a: tuple[User, str, str],
) -> None:
    u_a, token_a, _ = user_a

    # Calling resolve_effective_plan & get_user_quota_snapshot on an idle session must not leak an open tx
    assert db_session.in_transaction() is False
    _ = await quota_guard.resolve_effective_plan(db_session, u_a)
    assert db_session.in_transaction() is False
    snap = await quota_guard.get_user_quota_snapshot(db_session, u_a)
    assert snap["shopee_accounts_used"] == 0
    assert db_session.in_transaction() is False

    # Subsequent with_tenant_tx writes must commit directly to PostgreSQL and be visible via HTTP /auth/me
    async with with_tenant_tx(db_session, u_a.id):
        db_session.add(ShopeeAccount(user_id=u_a.id, name="Visible Acc 1", spc_u="8008881001"))
        db_session.add(ShopeeAccount(user_id=u_a.id, name="Visible Acc 2", spc_u="8008881002"))
        await db_session.flush()
    assert db_session.in_transaction() is False

    me_resp = await async_client.get("/api/v3/auth/me", headers={"Authorization": f"Bearer {token_a}"})
    assert me_resp.status_code == 200
    assert me_resp.json()["quota"]["shopee_accounts_used"] == 2
