"""Unit tests for Admin Workspace usage enrichment, per-user Shopee account filtering, and 5-tab Account Detail API."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.quota import vn_today
from app.core.security import create_access_token, hash_password
from app.models.admin import AdminUser
from app.models.auth import User
from app.models.quota import UsageDaily
from app.models.shopee import ShopeeAccount, ShopeeAccountVideo

pytestmark = pytest.mark.asyncio


async def _seed_admin(async_client: AsyncClient, session: AsyncSession) -> tuple[AdminUser, dict[str, str]]:
    email = f"adm-ux-{uuid.uuid4().hex[:8]}@svs.local"
    raw_pw = "AdmUxPass@2026!"
    adm = AdminUser(
        email=email,
        password_hash=hash_password(raw_pw),
        full_name="UX Auditor Admin",
        role="super_admin",
        is_active=True,
    )
    session.add(adm)
    await session.commit()
    login_resp = await async_client.post(
        "/api/v3/admin/auth/login",
        json={"email": email, "password": raw_pw},
    )
    assert login_resp.status_code == 200, login_resp.text
    token = login_resp.json()["access_token"]
    return adm, {"Authorization": f"Bearer {token}"}


async def _seed_customer(session: AsyncSession, suffix: str) -> User:
    u = User(
        email=f"cust-{suffix}-{uuid.uuid4().hex[:6]}@svs.local",
        password_hash=hash_password("CustPass@2026!"),
        name=f"Customer {suffix}",
        plan_code="free",
        email_verified=True,
        is_suspended=False,
    )
    session.add(u)
    await session.flush()
    return u


async def test_admin_workspace_usage_user_filter_and_full_shopee_account_detail(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    _adm, adm_headers = await _seed_admin(async_client, db_session)
    user_a = await _seed_customer(db_session, "alpha")
    user_b = await _seed_customer(db_session, "beta")
    await db_session.commit()

    today = vn_today()
    async with with_tenant_tx(db_session, user_a.id):
        acc_a = ShopeeAccount(
            user_id=user_a.id,
            name="Shop Alpha Detail",
            spc_u="7711223344",
            username="alpha_vn",
            nickname="Alpha Shop",
            shop_id="100200300",
            affiliate_id="99887766",
            cookie_raw_enc=b"SECRET_RAW_COOKIE_DO_NOT_LEAK",
            cookie_whitelist_enc=b"SECRET_WL_COOKIE_DO_NOT_LEAK",
            cookie_keys_json=["SPC_U", "SPC_ST", "SPC_EC"],
            has_spc_st=True,
            cookie_status="LIVE",
            egress_mode="proxy",
            proxy_url_enc=b"http://secret-user:secret-pass@1.2.3.4:8080",
            proxy_meta_json={
                "proxy_status": "OK",
                "proxy_ip": "14.161.10.22",
                "proxy_isp": "VNPT",
                "proxy_country": "VN",
            },
            device_profile_name="pw_s22u_test001",
            device_model="SM-S908U1",
            device_android_id="deadbeef12345678",
            permissions_json={
                "can_post_video": True,
                "can_attach_cart": True,
                "can_live": True,
                "email_masked": "al***@svs.local",
                "phone_masked": "09***88",
            },
            finance_json={
                "payment_status": "APPROVED",
                "tax_status": "APPROVED",
                "tax_code_tin": "0123456789",
                "bank_account_name": "NGUYEN VAN A",
                "mcn_status": "linked",
                "mcn_name": "VN MCN Studio",
                "mcn_fee_rate": 10.0,
            },
            perf_30d_json={
                "orders_30d": 12,
                "clicks_30d": 240,
                "gmv_30d": 4_500_000.0,
                "est_commission_30d": 320_000.0,
                "net_commission_30d": 280_000.0,
                "channel_video_count": 1,
                "channel_total_views": 5400,
                "channel_total_likes": 210,
                "unread_notifications": 1,
            },
            notifications_json=[
                {
                    "action_id": "notif-1",
                    "title": "Duyệt hồ sơ thuế",
                    "content": "Hồ sơ thuế đã được phê duyệt.",
                    "createtime": 1764800000,
                    "is_unread": True,
                }
            ],
            notes="Shop chạy chiến dịch Tết",
        )
        db_session.add(acc_a)
        await db_session.flush()

        db_session.add(
            ShopeeAccountVideo(
                user_id=user_a.id,
                account_id=acc_a.id,
                post_id="post_alpha_001",
                video_id="vn-alpha-001",
                caption="Review nồi chiên không dầu Alpha",
                cover_url="https://cf.shopee.vn/file/cover-alpha.jpg",
                video_url="https://down-aka-vn.vod.susercontent.com/api/v4/demo/alpha.mp4",
                products_count=2,
                stats_json={"views": 5400, "likes": 210, "comments": 15, "shares": 8, "create_time": 1764800000},
                posted_at=datetime.now(UTC),
            )
        )
        db_session.add(
            UsageDaily(
                user_id=user_a.id,
                usage_date=today,
                tiktok_requests_used=7,
                shopee_requests_used=19,
                shopee_signs_used=5,
                publish_total_used=3,
            )
        )
        await db_session.flush()
    await db_session.commit()

    async with with_tenant_tx(db_session, user_b.id):
        db_session.add(
            ShopeeAccount(
                user_id=user_b.id,
                name="Shop Beta Isolated",
                spc_u="8899001122",
                cookie_status="EXPIRED",
            )
        )
        await db_session.flush()
    await db_session.commit()

    # 1. Workspace includes real `usage` metrics & effective limits
    ws_resp = await async_client.get(f"/api/v3/admin/users/{user_a.id}/workspace", headers=adm_headers)
    assert ws_resp.status_code == 200, ws_resp.text
    ws_data = ws_resp.json()
    assert ws_data["usage"] is not None
    assert ws_data["usage"]["tiktok_requests_used"] == 7
    assert ws_data["usage"]["shopee_requests_used"] == 19
    assert ws_data["usage"]["shopee_signs_used"] == 5
    assert ws_data["usage"]["publish_total_used"] == 3
    assert ws_data["usage"]["daily_api_units_limit"] > 0
    assert ws_data["usage"]["max_shopee_accounts"] > 0

    # 2. `/api/v3/admin/shopee-accounts?user_id=<user_a>` isolates strictly to user_a
    filtered_resp = await async_client.get(
        "/api/v3/admin/shopee-accounts",
        params={"user_id": str(user_a.id)},
        headers=adm_headers,
    )
    assert filtered_resp.status_code == 200, filtered_resp.text
    filtered = filtered_resp.json()
    assert filtered["total"] == 1
    assert [r["spc_u"] for r in filtered["items"]] == ["7711223344"]

    # 3. Full 5-tab detail endpoint returns complete non-sensitive data and ZERO secrets
    detail_resp = await async_client.get(
        f"/api/v3/admin/users/{user_a.id}/shopee-accounts/{acc_a.id}",
        headers=adm_headers,
    )
    assert detail_resp.status_code == 200, detail_resp.text
    raw_text = detail_resp.text
    assert "SECRET_RAW_COOKIE_DO_NOT_LEAK" not in raw_text
    assert "SECRET_WL_COOKIE_DO_NOT_LEAK" not in raw_text
    assert "secret-pass" not in raw_text

    detail = detail_resp.json()
    assert detail["owner"]["id"] == str(user_a.id)
    acc = detail["account"]
    assert acc["name"] == "Shop Alpha Detail"
    assert acc["tax_code_tin"] == "0123456789"
    assert acc["bank_account_name"] == "NGUYEN VAN A"
    assert acc["mcn_name"] == "VN MCN Studio"
    assert acc["proxy_ip"] == "14.161.10.22"
    assert acc["device_profile_name"] == "pw_s22u_test001"
    assert acc["cookie_keys"] == ["SPC_U", "SPC_ST", "SPC_EC"]
    assert len(acc["videos"]) == 1
    assert acc["videos"][0]["video_url"] == "https://down-aka-vn.vod.susercontent.com/api/v4/demo/alpha.mp4"
    assert len(acc["notifications"]) == 1
    assert acc["notifications"][0]["title"] == "Duyệt hồ sơ thuế"

    # 4. Negative checks: wrong account / cross-tenant account -> 404, customer JWT -> 403 ADMIN_REQUIRED
    not_found = await async_client.get(
        f"/api/v3/admin/users/{user_a.id}/shopee-accounts/{uuid.uuid4()}",
        headers=adm_headers,
    )
    assert not_found.status_code == 404
    assert not_found.json()["error"]["code"] == "NOT_FOUND"

    cross_tenant = await async_client.get(
        f"/api/v3/admin/users/{user_b.id}/shopee-accounts/{acc_a.id}",
        headers=adm_headers,
    )
    assert cross_tenant.status_code == 404
    assert cross_tenant.json()["error"]["code"] == "NOT_FOUND"

    cust_tok = create_access_token(user_id=user_a.id, email=user_a.email)
    forbid = await async_client.get(
        f"/api/v3/admin/users/{user_a.id}/shopee-accounts/{acc_a.id}",
        headers={"Authorization": f"Bearer {cust_tok}"},
    )
    assert forbid.status_code == 403
    assert forbid.json()["error"]["code"] == "ADMIN_REQUIRED"
