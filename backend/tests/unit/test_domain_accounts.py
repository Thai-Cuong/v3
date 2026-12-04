"""Unit & integration tests for P2_T3_be_domain: TC-3.1, TC-3.2, TC-3.3, SSRF guard, RLS, and Accounts API."""

from __future__ import annotations

import asyncio
import base64
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.customer import accounts_crud as accounts_router_mod
from app.api.customer import accounts_sync as accounts_sync_router_mod
from app.core.database import with_tenant_tx
from app.core.quota import vn_today
from app.main import create_app
from app.models.publishing import PublishJob, UserSetting
from app.models.quota import ApiUsageLedger, UsageDaily
from app.models.shopee import PrewarmedProfile, ShopeeAccount, ShopeeUidRegistry
from app.services.infra.egress_client import (
    EgressClient,
    ProxySSRFError,
    ProxyTestResult,
    normalize_proxy_input,
    validate_proxy_url,
)
from app.services.shopee.gateway_timeline import ShopeeGateway
from app.services.shopee.headers import (
    DeviceInfo,
    HeaderGroup,
    build_shopee_headers,
    classify_header_group,
    get_header_group_policy,
    parse_shopee_cookie,
)
from tests.conftest import AdminFactory, UserFactory


def _make_cookie(pairs: dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in pairs.items())


SAMPLE_SPC_ST = "SecretTokenValue_ShopeeMobile_XYZ987654321"
SAMPLE_COOKIE_A = _make_cookie(
    {
        "SPC_U": "8003605475",
        "SPC_ST": SAMPLE_SPC_ST,
        "SPC_F": "abcdef123456",
        "SPC_CLIENTID": "cid_12345",
        "SPC_EC": "ec_token_999",
        "csrftoken": "csrf_abc123",
        "extra_web_key": "dropme",
    }
)
SAMPLE_COOKIE_B = _make_cookie(
    {
        "SPC_U": "9001122334",
        "SPC_ST": "AnotherSecretToken_ABC123456",
        "SPC_F": "ffeedd112233",
        "SPC_CLIENTID": "cid_67890",
        "SPC_EC": "ec_token_888",
        "csrftoken": "csrf_xyz789",
    }
)


class FakeSignerClient:
    def __init__(self, *, should_fail: bool = False, provision_raises: bool = False) -> None:
        self.should_fail = should_fail
        self.provision_raises = provision_raises
        self.sign_calls: list[dict[str, Any]] = []
        self.provision_calls: list[dict[str, Any]] = []

    async def sign_request(
        self,
        *,
        profile_name: str,
        url: str,
        body_b64: str = "",
    ) -> dict[str, Any]:
        self.sign_calls.append({"profile_name": profile_name, "url": url, "body_b64": body_b64})
        if self.should_fail:
            return {"ok": False, "error": "signer_worker_timeout"}
        return {
            "ok": True,
            "headers": {
                "x-sap-ri": "1a2b3c4d5e6f",
                "af-ac-enc-dat": "SIGNED_AF_AC_ENC_DAT_PAYLOAD",
                "a1b2c3d4": "dyn1",
                "e5f6a7b8": "dyn2",
                "01020304": "dyn3",
                "deadbeef": "dyn4",
            },
            "profile_name": profile_name,
            "device_id": "95352996d50ca3be",
            "device_model": "SM-S918B",
            "sdk": "34",
        }

    async def provision_profile(
        self,
        *,
        profile_name: str,
        seed_id: int | str,
        hw_key: str = "auto",
        spc_f: str = "",
    ) -> dict[str, Any]:
        self.provision_calls.append(
            {"profile_name": profile_name, "seed_id": seed_id, "hw_key": hw_key, "spc_f": spc_f}
        )
        # Mirror strict pool_server._validate_seed_id contract: positive 32-bit int in [1, 2_147_483_647]
        if isinstance(seed_id, bool) or not isinstance(seed_id, int) or not (1 <= seed_id <= 2_147_483_647):
            raise RuntimeError("invalid_seed_id")
        if self.provision_raises:
            raise RuntimeError("signer_tcp_connection_refused")
        return {
            "ok": True,
            "profile_name": profile_name,
            "b1_len": 76,
            "is_3layer_76b": True,
            "search_ready": True,
            "device_model": "SM-S918B",
            "android_id": "aid_fallback_001",
        }


class FakeTunnelHub:
    def __init__(self, *, offline: bool = False) -> None:
        self.offline = offline
        self.dispatches: list[dict[str, Any]] = []

    async def dispatch(
        self,
        *,
        user_id: uuid.UUID,
        action: str,
        payload: dict[str, Any],
        target_machine_id: str | None = None,
        timeout_sec: float = 30.0,
    ) -> dict[str, Any]:
        self.dispatches.append(
            {
                "user_id": user_id,
                "action": action,
                "payload": payload,
                "target_machine_id": target_machine_id,
                "timeout_sec": timeout_sec,
            }
        )
        if self.offline:
            raise RuntimeError("desktop_offline")

        if action == "check_ip":
            return {
                "ok": True,
                "ip": "113.161.42.99",
                "isp": "VNPT",
                "country": "Vietnam",
                "latency_ms": 42,
            }

        url = str(payload.get("url") or "")
        body_obj: dict[str, Any] = {"code": 0, "msg": "Success", "data": {}}

        if "sv.shopee.vn/api/v2/user/detail" in url:
            body_obj = {
                "code": 0,
                "msg": "Success",
                "data": {
                    "user_id": 8003605475,
                    "username": "shop_alpha",
                    "nickname": "Shop Alpha",
                    "can_post": True,
                    "is_affiliate": True,
                    "maxPostDuration": 180000,
                    "affiliate_item_cnt": 12,
                },
            }
        elif "mall.shopee.vn/api/v4/account/basic/get_account_info" in url:
            body_obj = {
                "error": 0,
                "error_msg": None,
                "data": {
                    "userid": 8003605475,
                    "username": "shop_alpha",
                    "shopid": 1833230800,
                    "email": "alpha@example.com",
                    "phone": "84901234567",
                    "payment_lock_info": {"status": 0},
                },
            }
        elif "sv.shopee.vn/api/v2/biz/text/precheck" in url:
            body_obj = {"code": 0, "msg": "Success", "data": {}}
        elif "affiliate.shopee.vn/api/v3/user/profile" in url:
            body_obj = {
                "code": 0,
                "msg": "success",
                "data": {
                    "affiliate_id": "17323550571",
                    "frozen_reason": "",
                    "payment_setting_status": 2,
                    "payment_setting_tax_status": 2,
                },
            }
        elif "affiliate.shopee.vn/api/v3/report/list" in url:
            body_obj = {
                "code": 0,
                "msg": "success",
                "data": {
                    "page_num": 1,
                    "page_size": 20,
                    "total_count": 3,
                    "list": [
                        {
                            "purchase_value": 50000000000,
                            "estimated_total_commission": 2500000000,
                            "net_commission": 2000000000,
                        }
                    ],
                },
            }
        elif "affiliate.shopee.vn/api/v1/click_report/list" in url:
            body_obj = {"code": 0, "msg": "success", "data": {"total_count": 42, "list": []}}
        elif "live.shopee.vn/api/v1/session" in url:
            body_obj = {"err_code": 0, "err_msg": "success", "data": {"session": {"session_id": 12345}}}
        elif "mall.shopee.vn/api/v4/notification/get_unread_count" in url:
            body_obj = {"error": None, "data": {"unread_count_list": [{"action_cate": 1, "unread_count": 3}]}}
        elif "mall.shopee.vn/api/v4/notification/get_action_id_list" in url:
            body_obj = {
                "data": {
                    "simple_action_list": [
                        {"action_id": 1024362626634899664, "createtime": 1795625481, "is_unread": True}
                    ]
                }
            }
        elif "mall.shopee.vn/api/v4/notification/get_action_content_list" in url:
            body_obj = {
                "data": {
                    "action_content_list": [
                        {
                            "action_id": 1024362626634899664,
                            "action_cate": 1,
                            "action_type": 1257,
                            "createtime": 1795625481,
                            "title": base64.b64encode("Thông báo mới".encode()).decode("ascii"),
                            "content": base64.b64encode("Nội dung chi tiết".encode()).decode("ascii"),
                            "images": [],
                            "action_redirect_url": "https://shopee.vn/noti",
                        }
                    ]
                }
            }
        elif "mall.shopee.vn/api/v4/notification/mark_action" in url:
            body_obj = {"error": None, "error_msg": None}
        elif "sv.shopee.vn/api/v2/timeline/me" in url:
            body_obj = {
                "code": 0,
                "data": {
                    "has_more": False,
                    "page_context": "",
                    "list": [
                        {
                            "meta": {
                                "post_id": "bcIwcaMhBQDuw0gFAAAAAA==",
                                "create_time": 1795625481,
                                "count_info": {"views": 8551, "likes": 120, "comment_Total": 5, "shares": 2},
                            },
                            "content": {
                                "caption": "Video review #shopee",
                                "video": {"video_id": "998877665544332211", "url": "https://cdn/v.mp4"},
                            },
                            "products": [{"item_id": "123456789012345"}],
                        }
                    ],
                },
            }
        elif "sv.shopee.vn/api/v2/biz/post" in url:
            body_obj = {"code": 0, "msg": "Success", "data": {}}
        elif "affiliate.shopee.vn/api/v3/gql/" in url:
            body_obj = {"data": {"mcnKOLReplyToMCNRequest": {"isSuccess": True}}}

        raw_bytes = json.dumps(body_obj).encode("utf-8")
        return {
            "ok": True,
            "data": {
                "status_code": 200,
                "final_url": url,
                "headers": {"content-type": ["application/json"]},
                "set_cookies": [],
                "body_b64": base64.b64encode(raw_bytes).decode("ascii"),
                "elapsed_ms": 45,
            },
        }


async def _seed_prewarmed_profiles(db_session: AsyncSession, count: int = 3) -> list[str]:
    names: list[str] = []
    for idx in range(count):
        pname = f"pw_s23u_{idx:03d}_{uuid.uuid4().hex[:6]}"
        db_session.add(
            PrewarmedProfile(
                profile_name=pname,
                hw_key="samsung_s23_ultra",
                hw_model="SM-S918B",
                android_id=f"aid_{idx:03d}_95352996",
                b1_len=76,
                status="READY",
            )
        )
        names.append(pname)
    await db_session.commit()
    return names


@pytest_asyncio.fixture
async def domain_app_and_mocks() -> AsyncIterator[tuple[FastAPI, FakeTunnelHub, FakeSignerClient]]:
    test_app = create_app()
    if not any(getattr(r, "path", "").startswith("/api/v3/accounts") for r in test_app.routes):
        test_app.include_router(accounts_router_mod.router)
        test_app.include_router(accounts_sync_router_mod.router)

    fake_hub = FakeTunnelHub()
    fake_signer = FakeSignerClient()
    egress = EgressClient(tunnel_hub=fake_hub)
    gateway = ShopeeGateway(egress_client=egress, signer_client=fake_signer)

    test_app.state.tunnel_hub = fake_hub
    test_app.state.egress_client = egress
    test_app.state.shopee_gateway = gateway
    yield test_app, fake_hub, fake_signer


@pytest_asyncio.fixture
async def domain_client(
    domain_app_and_mocks: tuple[FastAPI, FakeTunnelHub, FakeSignerClient],
) -> AsyncIterator[AsyncClient]:
    test_app, _, _ = domain_app_and_mocks
    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


# =============================================================================
# TC-3.1: 4 Header Groups, Cookie Parser, Quota Reserve/Commit/Refund
# =============================================================================


def test_tc31_four_header_groups_and_cookie_parser() -> None:
    parsed = parse_shopee_cookie(SAMPLE_COOKIE_A)
    assert parsed.valid_syntax is True
    assert parsed.spc_u == "8003605475"
    assert parsed.has_spc_st is True
    assert "extra_web_key" not in parsed.whitelist
    assert SAMPLE_SPC_ST not in parsed.preview

    # JSON array format support
    json_cookie = json.dumps([{"name": "SPC_U", "value": "8003605475"}, {"name": "SPC_ST", "value": SAMPLE_SPC_ST}])
    parsed_json = parse_shopee_cookie(json_cookie)
    assert parsed_json.spc_u == "8003605475"
    assert parsed_json.has_spc_st is True

    # Group 1: Signed Mobile
    assert classify_header_group("https://sv.shopee.vn/api/v2/user/detail") == HeaderGroup.SIGNED_MOBILE
    assert classify_header_group("https://live.shopee.vn/api/v1/session") == HeaderGroup.SIGNED_MOBILE
    p1 = get_header_group_policy(HeaderGroup.SIGNED_MOBILE)
    assert p1.requires_sign is True
    assert p1.tls_profile == "okhttp4_h1"

    sig = {"x-sap-ri": "1234", "af-ac-enc-dat": "ENC_DATA", "a1b2c3d4": "val1", "X-SAP-Type": "1"}
    h1 = build_shopee_headers(
        HeaderGroup.SIGNED_MOBILE,
        SAMPLE_COOKIE_A,
        url="https://sv.shopee.vn/api/v2/user/detail",
        sig_headers=sig,
        dev=DeviceInfo(device_id="dev01", device_model="SM-S918B", sdk="34"),
    )
    h1_keys = [k for k, _ in h1]
    h1_dict = dict(h1)
    assert "x-sap-type" in h1_keys
    assert "X-SAP-Type" not in h1_keys
    assert h1_dict["x-sap-type"] == "Set-Cookie"
    assert h1_dict["af-ac-enc-dat"] == "ENC_DATA"
    assert h1_dict["a1b2c3d4"] == "val1"
    assert "okhttp/3.12.4" in h1_dict["User-Agent"]
    assert "device_model=SM-S918B" in h1_dict["client-info"]

    # Group 2: Unsigned Mobile (mall.shopee.vn + affiliate.shopee.vn) — NEVER signed, NEVER Origin/Referer
    for url, expect_aff in [
        ("https://mall.shopee.vn/api/v4/account/basic/get_account_info", False),
        ("https://mall.shopee.vn/api/v4/notification/get_unread_count", False),
        ("https://affiliate.shopee.vn/api/v3/user/profile", True),
    ]:
        grp = classify_header_group(url)
        assert grp == HeaderGroup.UNSIGNED_MOBILE
        pol = get_header_group_policy(grp)
        assert pol.requires_sign is False
        assert pol.tls_profile == "okhttp4_h1"
        h2 = build_shopee_headers(grp, SAMPLE_COOKIE_A, url=url, sig_headers=sig)
        h2_lower = {k.lower(): v for k, v in h2}
        assert "af-ac-enc-dat" not in h2_lower
        assert "x-sap-ri" not in h2_lower
        assert "origin" not in h2_lower
        assert "referer" not in h2_lower
        assert h2_lower["x-sap-type"] == "Set-Cookie"
        if expect_aff:
            assert h2_lower["user-agent"].startswith("Android app Shopee appver=38527")
            assert h2_lower["affiliate-program-type"] == "1"

    # Group 3: VOD Upload — minimal, NEVER signed, NEVER Origin/Referer
    vod_url = "https://api-quic.mms.shopee.vn/uploadapi/api/v1/vod/preupload"
    assert classify_header_group(vod_url) == HeaderGroup.VOD_UPLOAD
    p3 = get_header_group_policy(HeaderGroup.VOD_UPLOAD)
    assert p3.requires_sign is False
    assert p3.tls_profile == "okhttp4_h1"
    h3 = build_shopee_headers(HeaderGroup.VOD_UPLOAD, SAMPLE_COOKIE_A, url=vod_url, sig_headers=sig)
    h3_lower = {k.lower(): v for k, v in h3}
    assert "af-ac-enc-dat" not in h3_lower
    assert "origin" not in h3_lower
    assert "referer" not in h3_lower
    assert "okhttp/3.12.4" in h3_lower["user-agent"]

    # Group 4: Search H2 — signed + okhttp4_h2 + okhttp/4.12.0 + appver=38338
    search_url = "https://mall.shopee.vn/api/v4/search/image_search"
    assert classify_header_group(search_url) == HeaderGroup.SEARCH_H2
    p4 = get_header_group_policy(HeaderGroup.SEARCH_H2)
    assert p4.requires_sign is True
    assert p4.tls_profile == "okhttp4_h2"
    h4 = build_shopee_headers(
        HeaderGroup.SEARCH_H2,
        SAMPLE_COOKIE_A,
        url=search_url,
        sig_headers=sig,
        search_kind="image_search",
    )
    h4_dict = dict(h4)
    assert h4_dict["User-Agent"] == "okhttp/4.12.0"
    assert h4_dict["X-API-SOURCE"] == "rn"
    assert "shopee_app_version=38338" in h4_dict["Cookie"]
    assert h4_dict["x-search-entrance"] == "camera"
    assert h4_dict["af-ac-enc-dat"] == "ENC_DATA"


@pytest.mark.asyncio
async def test_tc31_check_live_sync_quota_and_refund(
    domain_client: AsyncClient,
    domain_app_and_mocks: tuple[FastAPI, FakeTunnelHub, FakeSignerClient],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    _, fake_hub, fake_signer = domain_app_and_mocks
    await _seed_prewarmed_profiles(db_session, count=2)
    user, token, _ = await create_verified_user(email="tc31@test.local", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}

    # Create account
    r_create = await domain_client.post(
        "/api/v3/accounts",
        json={"name": "Shop Alpha", "cookie": SAMPLE_COOKIE_A},
        headers=headers,
    )
    assert r_create.status_code == 201, r_create.text
    acc_id = r_create.json()["id"]

    # 1. check-live: 1 Signed (user/detail) + 1 Unsigned (get_account_info)
    r_live = await domain_client.post(f"/api/v3/accounts/{acc_id}/check-live", headers=headers)
    assert r_live.status_code == 200, r_live.text
    assert r_live.json()["cookie_status"] == "LIVE"
    assert r_live.json()["account"]["shop_id"] == "1833230800"

    # Verify wire headers on fake_hub dispatches
    assert len(fake_hub.dispatches) == 2
    signed_hdrs = {k.lower(): v for k, v in fake_hub.dispatches[0]["payload"]["headers"]}
    unsigned_hdrs = {k.lower(): v for k, v in fake_hub.dispatches[1]["payload"]["headers"]}
    assert "af-ac-enc-dat" in signed_hdrs
    assert "af-ac-enc-dat" not in unsigned_hdrs
    assert "origin" not in unsigned_hdrs
    assert "referer" not in unsigned_hdrs

    async with with_tenant_tx(db_session, user.id):
        usage = (
            await db_session.execute(
                select(UsageDaily).where(UsageDaily.user_id == user.id, UsageDaily.usage_date == vn_today())
            )
        ).scalar_one()
        assert usage.shopee_requests_used == 2
        assert usage.shopee_signs_used == 1

    # 2. Internal error (PC offline) -> QuotaGuard.refund(-1) automatically!
    fake_hub.offline = True
    r_offline = await domain_client.post(f"/api/v3/accounts/{acc_id}/check-live", headers=headers)
    assert r_offline.status_code == 503
    fake_hub.offline = False

    # Internal error (Signer fail) -> QuotaGuard.refund(-1) automatically!
    fake_signer.should_fail = True
    r_sign_fail = await domain_client.post(f"/api/v3/accounts/{acc_id}/check-live", headers=headers)
    assert r_sign_fail.status_code == 503
    fake_signer.should_fail = False

    db_session.expire_all()
    async with with_tenant_tx(db_session, user.id):
        usage_after_fail = (
            await db_session.execute(
                select(UsageDaily).where(UsageDaily.user_id == user.id, UsageDaily.usage_date == vn_today())
            )
        ).scalar_one()
        # Still 2 requests and 1 sign — refunded both failed attempts cleanly!
        assert usage_after_fail.shopee_requests_used == 2
        assert usage_after_fail.shopee_signs_used == 1
        ledger_rows = (
            await db_session.execute(select(ApiUsageLedger).where(ApiUsageLedger.user_id == user.id))
        ).scalars().all()
        assert len(ledger_rows) == 2

    # 3. Full sync: 3 Signed + 5 Unsigned = +8 requests, +3 signs
    fake_hub.dispatches.clear()
    r_sync = await domain_client.post(f"/api/v3/accounts/{acc_id}/sync", headers=headers)
    assert r_sync.status_code == 200, r_sync.text
    sync_body = r_sync.json()
    assert sync_body["affiliate_id"] == "17323550571"
    assert sync_body["tax_status"] == "APPROVED"
    assert sync_body["orders_30d"] == 3
    assert sync_body["clicks_30d"] == 42
    assert sync_body["unread_notifications"] == 3
    assert sync_body["channel_video_count"] == 1

    for disp in fake_hub.dispatches:
        u = disp["payload"]["url"]
        hdrs = {k.lower(): v for k, v in disp["payload"]["headers"]}
        if "mall.shopee.vn" in u or "affiliate.shopee.vn" in u:
            assert "af-ac-enc-dat" not in hdrs
            assert "origin" not in hdrs
            assert "referer" not in hdrs

    db_session.expire_all()
    async with with_tenant_tx(db_session, user.id):
        usage_after_sync = (
            await db_session.execute(
                select(UsageDaily).where(UsageDaily.user_id == user.id, UsageDaily.usage_date == vn_today())
            )
        ).scalar_one()
        assert usage_after_sync.shopee_requests_used == 2 + len(fake_hub.dispatches)
        assert usage_after_sync.shopee_signs_used == 1 + 3


# =============================================================================
# TC-3.2: Race Condition pg_advisory_xact_lock, 409 Duplicate / Already Bound, AES-256-GCM
# =============================================================================


@pytest.mark.asyncio
async def test_tc32_advisory_lock_race_and_uid_binding(
    domain_client: AsyncClient,
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    await _seed_prewarmed_profiles(db_session, count=3)
    user_a, token_a, _ = await create_verified_user(email="owner_alpha@test.local", plan_code="vip1")
    user_b, token_b, _ = await create_verified_user(email="other_beta@test.local", plan_code="vip1")

    # Race condition: 2 concurrent requests adding the exact same brand-new SPC_U
    res1, res2 = await asyncio.gather(
        domain_client.post(
            "/api/v3/accounts",
            json={"name": "Race 1", "cookie": SAMPLE_COOKIE_A},
            headers={"Authorization": f"Bearer {token_a}"},
        ),
        domain_client.post(
            "/api/v3/accounts",
            json={"name": "Race 2", "cookie": SAMPLE_COOKIE_A},
            headers={"Authorization": f"Bearer {token_a}"},
        ),
    )
    statuses = sorted([res1.status_code, res2.status_code])
    assert statuses == [201, 409], f"Expected [201, 409], got {statuses}: {res1.text} | {res2.text}"

    # Verify exactly 1 prewarmed profile was claimed
    assigned_pws = (
        await db_session.execute(select(PrewarmedProfile).where(PrewarmedProfile.status == "ASSIGNED"))
    ).scalars().all()
    assert len(assigned_pws) == 1
    assert assigned_pws[0].assigned_spc_u == "8003605475"

    # Verify AES-256-GCM encryption in DB (no plain-text SPC_ST stored)
    async with with_tenant_tx(db_session, user_a.id):
        acc = (
            await db_session.execute(select(ShopeeAccount).where(ShopeeAccount.user_id == user_a.id))
        ).scalar_one()
        assert acc.cookie_raw_enc is not None
        assert SAMPLE_SPC_ST.encode("utf-8") not in acc.cookie_raw_enc
        assert acc.cookie_whitelist_enc is not None
        assert SAMPLE_SPC_ST.encode("utf-8") not in acc.cookie_whitelist_enc
        assert SAMPLE_SPC_ST not in acc.cookie_preview

    # Same user adds same SPC_U again -> 409 SHOPEE_UID_DUPLICATE_IN_WORKSPACE
    r_dup = await domain_client.post(
        "/api/v3/accounts",
        json={"name": "Dup", "cookie": SAMPLE_COOKIE_A},
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert r_dup.status_code == 409
    assert r_dup.json()["error"]["code"] == "SHOPEE_UID_DUPLICATE_IN_WORKSPACE"

    # User B adds User A's SPC_U -> 409 SHOPEE_UID_ALREADY_BOUND with masked email
    r_other = await domain_client.post(
        "/api/v3/accounts",
        json={"name": "Steal", "cookie": SAMPLE_COOKIE_A},
        headers={"Authorization": f"Bearer {token_b}"},
    )
    assert r_other.status_code == 409
    err_body = r_other.json()["error"]
    assert err_body["code"] == "SHOPEE_UID_ALREADY_BOUND"
    assert err_body["details"]["spc_u"] == "8003605475"
    assert err_body["details"]["owner_email_masked"] == "own***@test.local"


# =============================================================================
# TC-3.3: PATCH UID Mismatch 409, DELETE Cancel Jobs + 24h Cooldown, Self Rebind, Admin Release
# =============================================================================


@pytest.mark.asyncio
async def test_tc33_patch_mismatch_delete_cooldown_rebind_and_admin_release(
    domain_client: AsyncClient,
    create_verified_user: UserFactory,
    create_admin_user: AdminFactory,
    db_session: AsyncSession,
) -> None:
    await _seed_prewarmed_profiles(db_session, count=2)
    user_a, token_a, _ = await create_verified_user(email="usera@test.local", plan_code="vip1")
    user_b, token_b, _ = await create_verified_user(email="userb@test.local", plan_code="vip1")
    _, admin_token, _ = await create_admin_user(email="admin@test.local", role="super_admin")

    hdr_a = {"Authorization": f"Bearer {token_a}"}
    hdr_b = {"Authorization": f"Bearer {token_b}"}
    hdr_admin = {"Authorization": f"Bearer {admin_token}"}

    # Create account for User A
    r_create = await domain_client.post(
        "/api/v3/accounts",
        json={"name": "Acc A", "cookie": SAMPLE_COOKIE_A},
        headers=hdr_a,
    )
    assert r_create.status_code == 201
    acc_data = r_create.json()
    acc_id = acc_data["id"]
    original_profile = acc_data["device_profile"]
    assert original_profile != ""

    # 1. PATCH with different SPC_U -> 409 SHOPEE_UID_MISMATCH
    r_patch_bad = await domain_client.patch(
        f"/api/v3/accounts/{acc_id}",
        json={"cookie": SAMPLE_COOKIE_B},
        headers=hdr_a,
    )
    assert r_patch_bad.status_code == 409
    assert r_patch_bad.json()["error"]["code"] == "SHOPEE_UID_MISMATCH"

    # Seed pending publish_jobs for this account
    async with with_tenant_tx(db_session, user_a.id):
        for st in ("QUEUED", "SCHEDULED", "READY", "PREPARING_MIX"):
            db_session.add(
                PublishJob(
                    user_id=user_a.id,
                    account_id=uuid.UUID(acc_id),
                    status=st,
                    target_date=vn_today(),
                )
            )
        await db_session.flush()
    await db_session.commit()

    # 2. DELETE account -> archives, cancels all pending jobs to CANCELLED, sets 24h cooldown
    r_del = await domain_client.delete(f"/api/v3/accounts/{acc_id}", headers=hdr_a)
    assert r_del.status_code == 200
    assert r_del.json()["jobs_cancelled"] == 4

    async with with_tenant_tx(db_session, user_a.id):
        jobs = (
            await db_session.execute(select(PublishJob).where(PublishJob.account_id == uuid.UUID(acc_id)))
        ).scalars().all()
        assert len(jobs) == 4
        assert all(j.status == "CANCELLED" for j in jobs)

    # 3. User B tries to add within 24h cooldown -> 409 SHOPEE_UID_COOLDOWN
    r_b_cool = await domain_client.post(
        "/api/v3/accounts",
        json={"name": "Acc B Cooldown", "cookie": SAMPLE_COOKIE_A},
        headers=hdr_b,
    )
    assert r_b_cool.status_code == 409
    assert r_b_cool.json()["error"]["code"] == "SHOPEE_UID_COOLDOWN"
    assert "cooldown_until" in r_b_cool.json()["error"]["details"]

    # 4. User A re-adds within 24h -> allowed immediately AND reuses exact original device_profile_name!
    r_a_rebind = await domain_client.post(
        "/api/v3/accounts",
        json={"name": "Acc A Rebound", "cookie": SAMPLE_COOKIE_A},
        headers=hdr_a,
    )
    assert r_a_rebind.status_code == 201
    assert r_a_rebind.json()["device_profile"] == original_profile

    # 5. Admin releases UID -> User B can now claim it AND still keeps the exact original device_profile_name!
    r_release = await domain_client.post("/api/v3/admin/shopee-uids/8003605475/release", headers=hdr_admin)
    assert r_release.status_code == 200, r_release.text

    r_b_claim = await domain_client.post(
        "/api/v3/accounts",
        json={"name": "Acc B Claimed", "cookie": SAMPLE_COOKIE_A},
        headers=hdr_b,
    )
    assert r_b_claim.status_code == 201, r_b_claim.text
    assert r_b_claim.json()["device_profile"] == original_profile

    reg = await db_session.get(ShopeeUidRegistry, "8003605475")
    assert reg is not None
    assert reg.owner_user_id == user_b.id
    assert reg.device_profile_name == original_profile


# =============================================================================
# SSRF Proxy Guard, RLS Isolation, Cookie Decrypt, Plan Limit, Additional Endpoints
# =============================================================================


@pytest.mark.asyncio
async def test_proxy_ssrf_guard_blocks_private_and_imds(
    domain_client: AsyncClient,
    create_verified_user: UserFactory,
) -> None:
    _, token, _ = await create_verified_user(email="ssrf@test.local", plan_code="vip1")
    hdr = {"Authorization": f"Bearer {token}"}

    blocked_urls = [
        "http://127.0.0.1:8080",
        "http://192.168.1.1:3128",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.5:8080",
        "http://172.16.0.10:8080",
        "http://localhost:8000",
        "ftp://8.8.8.8:21",
    ]
    for bad_url in blocked_urls:
        r = await domain_client.post("/api/v3/accounts/test-proxy", json={"proxy_url": bad_url}, headers=hdr)
        assert r.status_code == 400, f"Expected 400 for {bad_url}, got {r.status_code}"

    # Post-DNS SSRF check: public-looking domain resolving to 127.0.0.1 must be blocked
    with pytest.raises(ProxySSRFError):
        validate_proxy_url("http://evil-rebind.example.com:8080", dns_resolver=lambda _h, _p: ["127.0.0.1"])

    # Valid public IP passes SSRF guard
    assert validate_proxy_url("http://1.1.1.1:8080") == "http://1.1.1.1:8080"


@pytest.mark.asyncio
async def test_rls_isolation_cookie_decrypt_and_plan_limit(
    domain_client: AsyncClient,
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    await _seed_prewarmed_profiles(db_session, count=3)
    user_a, token_a, _ = await create_verified_user(
        email="rls_a@test.local",
        plan_code="vip1",
        plan_expires_at=datetime.now(UTC) - timedelta(days=1),  # expired VIP -> falls back to free (max 1 acc)
    )
    _, token_b, _ = await create_verified_user(email="rls_b@test.local", plan_code="vip1")
    hdr_a = {"Authorization": f"Bearer {token_a}"}
    hdr_b = {"Authorization": f"Bearer {token_b}"}

    r_create = await domain_client.post(
        "/api/v3/accounts",
        json={"name": "RLS Acc A", "cookie": SAMPLE_COOKIE_A},
        headers=hdr_a,
    )
    assert r_create.status_code == 201
    acc_id = r_create.json()["id"]

    # Expired VIP user trying to add 2nd account -> 429 ACCOUNT_LIMIT_REACHED with plan_expired=True
    r_limit = await domain_client.post(
        "/api/v3/accounts",
        json={"name": "Second Acc", "cookie": SAMPLE_COOKIE_B},
        headers=hdr_a,
    )
    assert r_limit.status_code == 429
    assert r_limit.json()["error"]["code"] == "ACCOUNT_LIMIT_REACHED"
    assert r_limit.json()["error"]["details"]["plan_expired"] is True

    # Owner A can decrypt cookie and view read-only detail
    r_cookie_a = await domain_client.get(f"/api/v3/accounts/{acc_id}/cookie", headers=hdr_a)
    assert r_cookie_a.status_code == 200
    assert SAMPLE_SPC_ST in r_cookie_a.json()["cookie_whitelist"]

    r_detail_a = await domain_client.get(f"/api/v3/accounts/{acc_id}/detail", headers=hdr_a)
    assert r_detail_a.status_code == 200
    assert r_detail_a.json()["device"]["read_only"] is True
    assert r_detail_a.json()["device"]["b1_len"] == 76

    # User B cannot see User A's account in list, detail, or cookie (RLS isolation)
    r_list_b = await domain_client.get("/api/v3/accounts", headers=hdr_b)
    assert r_list_b.status_code == 200
    assert r_list_b.json()["items"] == []

    r_cookie_b = await domain_client.get(f"/api/v3/accounts/{acc_id}/cookie", headers=hdr_b)
    assert r_cookie_b.status_code == 404

    r_detail_b = await domain_client.get(f"/api/v3/accounts/{acc_id}/detail", headers=hdr_b)
    assert r_detail_b.status_code == 404

    # Exercise remaining endpoints: parse-cookie, full-precheck, notifications, mark-read, mcn-reply, videos, delete video
    r_parse = await domain_client.post("/api/v3/accounts/parse-cookie", json={"cookie": SAMPLE_COOKIE_A}, headers=hdr_a)
    assert r_parse.status_code == 200
    assert r_parse.json()["uid_status"] == "DUPLICATE_IN_WORKSPACE"

    r_pre = await domain_client.post(f"/api/v3/accounts/{acc_id}/full-precheck", headers=hdr_a)
    assert r_pre.status_code == 200
    assert r_pre.json()["precheck_ready"] is True

    r_noti = await domain_client.get(f"/api/v3/accounts/{acc_id}/notifications?refresh=true", headers=hdr_a)
    assert r_noti.status_code == 200
    assert r_noti.json()["items"][0]["title"] == "Thông báo mới"

    r_mark = await domain_client.post(
        f"/api/v3/accounts/{acc_id}/notifications/mark-read",
        json={"action_ids": ["1024362626634899664"]},
        headers=hdr_a,
    )
    assert r_mark.status_code == 200
    assert r_mark.json()["ok"] is True

    r_mcn = await domain_client.post(
        f"/api/v3/accounts/{acc_id}/mcn-reply",
        json={"mcn_id": "10001", "request_id": "90002", "request_type": "INVITE", "is_accept": True},
        headers=hdr_a,
    )
    assert r_mcn.status_code == 200
    assert r_mcn.json()["ok"] is True

    r_vids = await domain_client.get(f"/api/v3/accounts/{acc_id}/videos?refresh=true", headers=hdr_a)
    assert r_vids.status_code == 200
    assert r_vids.json()["items"][0]["video_id"] == "998877665544332211"

    r_vdel = await domain_client.delete(
        f"/api/v3/accounts/{acc_id}/videos/bcIwcaMhBQDuw0gFAAAAAA==",
        headers=hdr_a,
    )
    assert r_vdel.status_code == 200
    assert r_vdel.json()["ok"] is True
    _ = user_a


@pytest.mark.asyncio
async def test_r1_regression_settings_inheritance_dup_name_fallback_validation_and_mark_all(
    domain_client: AsyncClient,
    domain_app_and_mocks: tuple[FastAPI, FakeTunnelHub, FakeSignerClient],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    _, fake_hub, fake_signer = domain_app_and_mocks
    user, token, _ = await create_verified_user(email="r1reg@test.local", plan_code="vip2")
    hdr = {"Authorization": f"Bearer {token}"}

    # BUG-DOM-03 (part 1): empty prewarmed pool + signer exception -> 503 (never 500)
    fake_signer.provision_raises = True
    r_fail = await domain_client.post(
        "/api/v3/accounts",
        json={"name": "Fallback Fail", "cookie": SAMPLE_COOKIE_A},
        headers=hdr,
    )
    assert r_fail.status_code == 503
    fake_signer.provision_raises = False

    # BUG-DOM-03 (part 2): fallback provision saves PrewarmedProfile so android_id survives delete + rebind
    r_fb = await domain_client.post(
        "/api/v3/accounts",
        json={"name": "Shop One", "cookie": SAMPLE_COOKIE_A},
        headers=hdr,
    )
    assert r_fb.status_code == 201
    fb_acc = r_fb.json()
    assert fb_acc["device_android_id"] == "aid_fallback_001"
    # Default settings without UserSetting -> daily_quota=50 (min(50, plan_cap)), perf_range="7d"
    assert fb_acc["daily_quota"] == 50
    assert fb_acc["perf_range"] == "7d"

    r_del = await domain_client.delete(f"/api/v3/accounts/{fb_acc['id']}", headers=hdr)
    assert r_del.status_code == 200

    # Save canonical user_settings keys and verify inheritance on rebind
    async with with_tenant_tx(db_session, user.id):
        db_session.add(UserSetting(user_id=user.id, key="publish.default_daily_quota", value_json=12))
        db_session.add(UserSetting(user_id=user.id, key="accounts.default_perf_range", value_json="yesterday"))
        await db_session.flush()
    await db_session.commit()

    r_rebind = await domain_client.post(
        "/api/v3/accounts",
        json={"name": "Shop One", "cookie": SAMPLE_COOKIE_A},
        headers=hdr,
    )
    assert r_rebind.status_code == 201
    reb = r_rebind.json()
    assert reb["device_profile"] == fb_acc["device_profile"]
    assert reb["device_android_id"] == "aid_fallback_001"
    assert reb["daily_quota"] == 12
    assert reb["perf_range"] == "yesterday"
    acc1_id = reb["id"]

    # BUG-DOM-02: duplicate active account name -> 409 CONFLICT on POST, bulk-import, and PATCH
    r_dup_name = await domain_client.post(
        "/api/v3/accounts",
        json={"name": "Shop One", "cookie": SAMPLE_COOKIE_B},
        headers=hdr,
    )
    assert r_dup_name.status_code == 409
    assert r_dup_name.json()["error"]["code"] == "CONFLICT"

    r_bulk = await domain_client.post(
        "/api/v3/accounts/bulk-import",
        json={"items": [{"name": "Shop One", "cookie": SAMPLE_COOKIE_B}]},
        headers=hdr,
    )
    assert r_bulk.status_code == 200
    assert r_bulk.json()["failed_count"] == 1
    assert r_bulk.json()["results"][0]["error_code"] == "CONFLICT"

    r_acc2 = await domain_client.post(
        "/api/v3/accounts",
        json={"name": "Shop Two", "cookie": SAMPLE_COOKIE_B},
        headers=hdr,
    )
    assert r_acc2.status_code == 201
    acc2_id = r_acc2.json()["id"]

    r_patch_dup = await domain_client.patch(
        f"/api/v3/accounts/{acc2_id}",
        json={"name": "Shop One"},
        headers=hdr,
    )
    assert r_patch_dup.status_code == 409
    assert r_patch_dup.json()["error"]["code"] == "CONFLICT"

    # BUG-DOM-04: invalid proxy ports -> 400; PATCH egress_mode=proxy without proxy_url -> 422; bad mcn_id -> 422
    for bad_port_url in ("http://203.113.148.22:99999", "http://203.113.148.22:abc"):
        r_bp = await domain_client.post("/api/v3/accounts/test-proxy", json={"proxy_url": bad_port_url}, headers=hdr)
        assert r_bp.status_code == 400

    r_bad_proxy_patch = await domain_client.patch(
        f"/api/v3/accounts/{acc1_id}",
        json={"egress_mode": "proxy"},
        headers=hdr,
    )
    assert r_bad_proxy_patch.status_code == 422

    r_bad_mcn = await domain_client.post(
        f"/api/v3/accounts/{acc1_id}/mcn-reply",
        json={"mcn_id": "not-a-number", "request_id": "90002", "request_type": "INVITE", "is_accept": True},
        headers=hdr,
    )
    assert r_bad_mcn.status_code == 422

    # BUG-DOM-05 + BUG-DOM-06: 64-bit action_id exact precision + 1-click mark-all ({}) 3-step flow
    r_noti = await domain_client.get(f"/api/v3/accounts/{acc1_id}/notifications?refresh=true", headers=hdr)
    assert r_noti.status_code == 200
    assert r_noti.json()["unread_count"] == 3
    assert r_noti.json()["items"][0]["action_id"] == "1024362626634899664"
    assert r_noti.json()["items"][0]["is_unread"] is True

    fake_hub.dispatches.clear()
    r_mark_all = await domain_client.post(
        f"/api/v3/accounts/{acc1_id}/notifications/mark-read",
        json={},
        headers=hdr,
    )
    assert r_mark_all.status_code == 200
    assert r_mark_all.json()["ok"] is True
    assert r_mark_all.json()["marked_count"] == 1
    dispatched_urls = [d["payload"]["url"] for d in fake_hub.dispatches]
    assert any("get_unread_count" in u for u in dispatched_urls)
    assert any("get_action_id_list" in u for u in dispatched_urls)
    mark_dispatches = [d for d in fake_hub.dispatches if "mark_action_cate_list_as_read" in d["payload"]["url"]]
    assert len(mark_dispatches) == 1
    mark_body = json.loads(base64.b64decode(mark_dispatches[0]["payload"]["body_b64"]).decode("utf-8"))
    assert mark_body["action_category_data_list"] == [
        {"action_category": 1, "last_action_id": 1024362626634899664}
    ]

    r_noti_after = await domain_client.get(f"/api/v3/accounts/{acc1_id}/notifications", headers=hdr)
    assert r_noti_after.status_code == 200
    assert r_noti_after.json()["unread_count"] == 0
    assert r_noti_after.json()["items"][0]["is_unread"] is False

    # Malformed category_data -> 422
    r_bad_cat = await domain_client.post(
        f"/api/v3/accounts/{acc1_id}/notifications/mark-read",
        json={"category_data": [{"action_category": "bad"}]},
        headers=hdr,
    )
    assert r_bad_cat.status_code == 422


@pytest.mark.asyncio
async def test_r2_fallback_provision_passes_valid_32bit_int_seed_id_for_large_uids(
    domain_client: AsyncClient,
    domain_app_and_mocks: tuple[FastAPI, FakeTunnelHub, FakeSignerClient],
    create_verified_user: UserFactory,
) -> None:
    """Verify empty prewarmed_profiles fallback derives a 32-bit int seed_id in [1, 2_147_483_647]
    for real 64-bit Shopee UIDs (> 2_147_483_647) across POST /accounts and POST /accounts/bulk-import."""
    _, _, fake_signer = domain_app_and_mocks
    _, token, _ = await create_verified_user(email="r2seed@test.local", plan_code="vip3")
    hdr = {"Authorization": f"Bearer {token}"}

    cookie_large_1 = _make_cookie(
        {"SPC_U": "6638062355", "SPC_ST": SAMPLE_SPC_ST, "SPC_F": "f1", "csrftoken": "c1"}
    )
    cookie_large_2 = _make_cookie(
        {"SPC_U": "15483421273", "SPC_ST": SAMPLE_SPC_ST, "SPC_F": "f2", "csrftoken": "c2"}
    )

    fake_signer.provision_calls.clear()
    r1 = await domain_client.post(
        "/api/v3/accounts",
        json={"name": "Large UID 1", "cookie": cookie_large_1},
        headers=hdr,
    )
    assert r1.status_code == 201, r1.text

    r2 = await domain_client.post(
        "/api/v3/accounts/bulk-import",
        json={"items": [{"name": "Large UID 2", "cookie": cookie_large_2}]},
        headers=hdr,
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["created_count"] == 1
    assert r2.json()["failed_count"] == 0

    assert len(fake_signer.provision_calls) == 2
    for call in fake_signer.provision_calls:
        sid = call["seed_id"]
        assert isinstance(sid, int) and not isinstance(sid, bool)
        assert 1 <= sid <= 2_147_483_647


def test_normalize_proxy_input_formats_and_ssrf_guard() -> None:
    assert normalize_proxy_input("203.113.148.22:8080") == "http://203.113.148.22:8080"
    assert (
        normalize_proxy_input("203.113.148.22:8080:user1:pass:word")
        == "http://user1:pass%3Aword@203.113.148.22:8080"
    )
    assert (
        normalize_proxy_input("http://user1:pass1@203.113.148.22:8080")
        == "http://user1:pass1@203.113.148.22:8080"
    )
    assert validate_proxy_url("203.113.148.22:8080:u:p") == "http://u:p@203.113.148.22:8080"
    with pytest.raises(ProxySSRFError):
        validate_proxy_url("127.0.0.1:8080:u:p")


@pytest.mark.asyncio
async def test_account_check_ip_pc_tunnel_online_offline_and_proxy_format(
    domain_client: AsyncClient,
    domain_app_and_mocks: tuple[FastAPI, FakeTunnelHub, FakeSignerClient],
    create_verified_user: UserFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify check-ip uses Desktop RPC when online, never falls back when offline, and formats ip:port:user:pass."""
    _, fake_hub, _ = domain_app_and_mocks
    _, token, _ = await create_verified_user(email="checkip_ux@test.local", plan_code="vip1")
    hdr = {"Authorization": f"Bearer {token}"}

    # 1. No proxy (pc_tunnel) account -> group_name removed from schema
    r_pc = await domain_client.post(
        "/api/v3/accounts",
        json={"name": "PC Tunnel Acc", "cookie": SAMPLE_COOKIE_A, "egress_mode": "pc_tunnel"},
        headers=hdr,
    )
    assert r_pc.status_code == 201, r_pc.text
    pc_body = r_pc.json()
    assert "group_name" not in pc_body
    pc_id = pc_body["id"]

    # Online PC -> dispatches check_ip through Desktop tunnel
    fake_hub.offline = False
    fake_hub.dispatches.clear()
    r_ip_on = await domain_client.post(f"/api/v3/accounts/{pc_id}/check-ip", headers=hdr)
    assert r_ip_on.status_code == 200, r_ip_on.text
    ip_on = r_ip_on.json()
    assert ip_on["ok"] is True
    assert ip_on["ip"] == "113.161.42.99"
    assert ip_on["desktop_offline"] is False
    assert any(d["action"] == "check_ip" for d in fake_hub.dispatches)

    # Offline PC -> strictly refuses to check IP (no server/browser fallback)
    fake_hub.offline = True
    r_ip_off = await domain_client.post(f"/api/v3/accounts/{pc_id}/check-ip", headers=hdr)
    assert r_ip_off.status_code == 200, r_ip_off.text
    ip_off = r_ip_off.json()
    assert ip_off["ok"] is False
    assert ip_off["desktop_offline"] is True
    assert ip_off["ip"] == ""
    fake_hub.offline = False

    # 2. Proxy account entered as ip:port:user:pass -> stored normalized, displayed as ip:port:user:pass
    r_px = await domain_client.post(
        "/api/v3/accounts",
        json={
            "name": "Proxy Acc",
            "cookie": SAMPLE_COOKIE_B,
            "egress_mode": "proxy",
            "proxy_url": "203.113.148.55:8080:myuser:mypass",
        },
        headers=hdr,
    )
    assert r_px.status_code == 201, r_px.text
    px_body = r_px.json()
    assert px_body["proxy_url"] == "203.113.148.55:8080:myuser:mypass"

    async def _fake_test_proxy(self: EgressClient, proxy_url: str, *, timeout_sec: float = 10.0) -> ProxyTestResult:
        assert proxy_url == "http://myuser:mypass@203.113.148.55:8080"
        return ProxyTestResult(
            ok=True,
            proxy_status="OK",
            proxy_ip="203.113.148.55",
            proxy_isp="FPT",
            proxy_country="VN",
            proxy_latency_ms=88,
        )

    monkeypatch.setattr(EgressClient, "test_proxy", _fake_test_proxy)
    r_px_ip = await domain_client.post(f"/api/v3/accounts/{px_body['id']}/check-ip", headers=hdr)
    assert r_px_ip.status_code == 200, r_px_ip.text
    assert r_px_ip.json()["ok"] is True
    assert r_px_ip.json()["ip"] == "203.113.148.55"
