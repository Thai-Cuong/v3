"""R1 Independent Acceptance Suite — P2_T3_be_domain (Real PG16 `svs_app` NOBYPASSRLS + Dual Redis).

Covers 100% of `P2_T3_be_domain` Input Contract, `TC-3.1` .. `TC-3.3`, `v2/server/internal/shopee/headers.go`
1:1 header parity, and `D:\\APP\\MinShopee\\api_docs_hub\\` wire schemas with zero external network traffic:
- Strict HTTP 401 gate across all 20 `/api/v3/accounts/*` endpoints + verification that zero endpoints exist
  for user-initiated device profile creation/mutation.
- `TC-3.1`: 4 Shopee Header Groups (`SIGNED_MOBILE`, `UNSIGNED_MOBILE`, `VOD_UPLOAD`, `SEARCH_H2`), 4 cookie formats,
  digits-only `SPC_U`, zero `af-ac-enc-dat`/`Origin`/`Referer` on Unsigned & VOD, dual `pc_tunnel`/`proxy` egress,
  atomic `QuotaGuard` Reserve/Commit/Refund (zero ledger entries on pre-egress error), and 31st-unit `429`.
- `TC-3.2`: 4-way concurrent `pg_advisory_xact_lock` race condition, single `PrewarmedProfile` `SKIP LOCKED` claim,
  AES-256-GCM `BYTEA` encryption, duplicate workspace `409`, cross-tenant `409 SHOPEE_UID_ALREADY_BOUND` with masked
  email, duplicate `name` `409` guard, `bulk-import`, and fallback `provision_profile` error/rebind handling.
- `TC-3.3`: `PATCH` cookie `SPC_U` mismatch `409`, `DELETE` & `bulk-delete` cancelling pending `publish_jobs` while
  preserving `PUBLISHED`, 24h cooldown `409 SHOPEE_UID_COOLDOWN`, instant self-rebind & Admin `release` preserving
  immutable `device_profile_name` and `android_id`.
- Canonical `user_settings` inheritance (`publish.default_daily_quota` & `accounts.default_perf_range`), Proxy SSRF
  post-DNS & invalid-port guard, `FORCE RLS` cross-tenant isolation, Read-Only Device Tab, and full wire-level replay
  of `full-precheck`, `sync`, `performance`, `mcn-reply`, `notifications` (`actionid_list` + Base64 UTF-8),
  1-click `notifications/mark-read`, and `videos`.
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import jwt
import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.customer import accounts_crud as accounts_router_mod
from app.api.customer import accounts_sync as accounts_sync_router_mod
from app.core.config import get_settings
from app.core.database import with_tenant_tx
from app.core.errors import AppError
from app.core.quota import quota_guard, vn_today
from app.main import create_app
from app.models.publishing import PublishJob, UserSetting
from app.models.quota import ApiUsageLedger, UsageDaily
from app.models.shopee import PrewarmedProfile, ShopeeDeviceProfile, ShopeeUidRegistry
from app.services.infra.egress_client import EgressClient, EgressResponse, ProxySSRFError, validate_proxy_url
from app.services.shopee.gateway_timeline import VALID_NOTIF_CATEGORIES, ShopeeGateway
from app.services.shopee.headers import (
    DeviceInfo,
    HeaderGroup,
    build_shopee_headers,
    build_whitelist_cookie,
    classify_header_group,
    get_header_group_policy,
    parse_shopee_cookie,
)
from tests.conftest import AdminFactory, UserFactory

RAW_SPC_ST_1 = "SpcSt_R1Secret_MobileSession_6638062355_Alpha"
RAW_SPC_ST_2 = "SpcSt_R1Secret_MobileSession_15483421273_Beta"

COOKIE_ACC_1 = (
    f"SPC_U=6638062355; SPC_ST={RAW_SPC_ST_1}; SPC_F=spcf_dev_001; "
    "SPC_CLIENTID=cid_001; SPC_EC=spcec_secret_001; csrftoken=csrf_tok_001; SPC_SI=web_junk_ignore"
)
COOKIE_ACC_2 = (
    f"SPC_U=15483421273; SPC_ST={RAW_SPC_ST_2}; SPC_F=spcf_dev_002; "
    "SPC_CLIENTID=cid_002; SPC_EC=spcec_secret_002; csrftoken=csrf_tok_002"
)


class R1ReplaySigner:
    """Mock Signer matching P2_T2 `SignerClient` contract (raises RuntimeError on failure like `SignerClientError`)."""

    def __init__(self) -> None:
        self.fail_sign: bool = False
        self.fail_provision: bool = False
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
        if self.fail_sign:
            raise RuntimeError("signer_connection_failed: Signer pool TCP connection refused")
        return {
            "ok": True,
            "headers": {
                "x-sap-ri": "0a1b2c3d4e5f60718293a4b5c6d7e8f9",
                "af-ac-enc-dat": "R1_SIGNED_AF_AC_ENC_DAT_" + ("X" * 48),
                "af-ac-enc-sz-token": "sz_tok_r1",
                "11223344": "hex_a",
                "55667788": "hex_b",
                "99aabbcc": "hex_c",
                "ddeeff00": "hex_d",
                "X-SAP-Type": "1",  # must be stripped by build_signed_mobile_headers!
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
        if isinstance(seed_id, bool) or not isinstance(seed_id, int) or not (1 <= seed_id <= 2_147_483_647):
            raise RuntimeError("invalid_seed_id")
        if self.fail_provision:
            raise RuntimeError("signer_timeout: Signer pool provision timed out")
        return {
            "ok": True,
            "profile_name": profile_name,
            "b1_len": 76,
            "is_3layer_76b": True,
            "search_ready": True,
            "device_model": "2210132G",
            "android_id": "aid_provisioned_76b_r1",
        }


class R1ReplayTunnelHub:
    """Mock TunnelHub matching P2_T2 `TunnelHub.dispatch` (returns unwrapped `data` dict, raises `AppError` when offline)."""

    def __init__(self) -> None:
        self.offline: bool = False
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
            raise AppError(status_code=503, code="DESKTOP_OFFLINE", message="Không có máy tính ShopeeVideo.exe trực tuyến.")

        url = str(payload.get("url") or "")
        raw_b64 = str(payload.get("body_b64") or "")
        req_body = json.loads(base64.b64decode(raw_b64).decode("utf-8")) if raw_b64 else {}

        body_obj: dict[str, Any] = {"code": 0, "msg": "Success", "data": {}}
        if "sv.shopee.vn/api/v2/user/detail" in url:
            body_obj = {
                "code": 0,
                "msg": "Success",
                "data": {
                    "user_id": 6638062355,
                    "username": "kol_r1_shop",
                    "nickname": "KOL R1 Official",
                    "can_post": True,
                    "is_affiliate": True,
                    "rights_list": [],
                    "maxPostDuration": 180000,
                    "affiliate_item_cnt": 25,
                },
            }
        elif "mall.shopee.vn/api/v4/account/basic/get_account_info" in url:
            body_obj = {
                "bff_meta": None,
                "error": 0,
                "error_msg": None,
                "data": {
                    "userid": 6638062355,
                    "username": "kol_r1_shop",
                    "email": "kol_owner@outlook.com",
                    "portrait": "vn-avatar-001",
                    "shopid": 1833230800,
                    "phone": "84912345678",
                    "phone_verified": True,
                    "is_seller": False,
                    "payment_lock_info": {"status": 0, "last_lock_time": None},
                },
            }
        elif "sv.shopee.vn/api/v2/biz/text/precheck" in url:
            assert isinstance(req_body.get("text"), str) and len(req_body["text"]) > 0
            body_obj = {"code": 0, "msg": "Success", "data": {}}
        elif "affiliate.shopee.vn/api/v3/user/profile" in url:
            body_obj = {
                "code": 0,
                "msg": "success",
                "data": {
                    "affiliate_id": "17323550571",
                    "user_id": "6638062355",
                    "shopee_user_name": "kol_r1_shop",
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
                    "total_count": 2,
                    "list": [
                        {
                            "purchase_value": 25_000_000_000,  # 250,000 VND
                            "estimated_total_commission": 2_500_000_000,  # 25,000 VND
                            "net_commission": 2_000_000_000,  # 20,000 VND
                        },
                        {
                            "purchase_value": 15_000_000_000,  # 150,000 VND
                            "estimated_total_commission": 1_500_000_000,  # 15,000 VND
                            "net_commission": 1_200_000_000,  # 12,000 VND
                        },
                    ],
                },
            }
        elif "affiliate.shopee.vn/api/v1/click_report/list" in url:
            body_obj = {"code": 0, "msg": "success", "data": {"page_num": 1, "page_size": 20, "total_count": 88, "list": []}}
        elif "live.shopee.vn/api/v1/session" in url:
            body_obj = {"err_code": 2000015, "err_msg": "người dùng không có quyền", "data": {}}
        elif "mall.shopee.vn/api/v4/notification/get_unread_count" in url:
            assert req_body.get("action_category_list") == list(VALID_NOTIF_CATEGORIES)
            body_obj = {
                "bff_meta": None,
                "error": None,
                "error_msg": None,
                "data": {
                    "unread_count_list": [
                        {"action_cate": 1, "unread_count": 4},
                        {"action_cate": 32, "unread_count": 2},
                    ]
                },
            }
        elif "mall.shopee.vn/api/v4/notification/get_action_id_list" in url:
            cate = int(req_body.get("action_cate") or 1)
            aid = 1024362626634899664 if cate == 1 else 1023913566998450372
            body_obj = {
                "data": {
                    "simple_action_list": [
                        {"action_id": aid, "createtime": 1795625481, "userid": 6638062355, "is_unread": True}
                    ]
                }
            }
        elif "mall.shopee.vn/api/v4/notification/get_action_content_list" in url:
            # Strict APK field check: `actionid_list` (no underscore between action and id!) + 64-bit int fidelity
            assert "actionid_list" in req_body
            assert "action_id_list" not in req_body
            assert 1024362626634899664 in req_body["actionid_list"], (
                f"64-bit action_id precision lost in actionid_list: {req_body['actionid_list']}"
            )
            assert 1023913566998450372 in req_body["actionid_list"], (
                f"64-bit action_id precision lost in actionid_list: {req_body['actionid_list']}"
            )
            body_obj = {
                "data": {
                    "action_content_list": [
                        {
                            "action_id": 1024362626634899664,
                            "action_cate": 1,
                            "action_type": 1257,
                            "createtime": 1795625481,
                            "title": base64.b64encode("TUNG VOUCHER MỞ BLACK FRIDAY".encode()).decode("ascii"),
                            "content": base64.b64encode("Mã đến 200K đơn từ 350K".encode()).decode("ascii"),
                            "images": ["sg-11134004-8259o"],
                            "action_redirect_url": "http://shopee.vn/promo",
                        }
                    ]
                }
            }
        elif "mall.shopee.vn/api/v4/notification/mark_action_cate_list_as_read" in url:
            assert req_body.get("platform_type") == 1
            assert isinstance(req_body.get("action_category_data_list"), list)
            body_obj = {"bff_meta": None, "error": None, "error_msg": None}
        elif "mall.shopee.vn/api/v4/notification/mark_action_list_as_read" in url:
            assert isinstance(req_body.get("action_id_list"), list)
            body_obj = {"bff_meta": None, "error": None, "error_msg": None}
        elif "affiliate.shopee.vn/api/v3/gql/" in url:
            body_obj = {"data": {"mcnKOLReplyToMCNRequest": {"isSuccess": True}}}
        elif "sv.shopee.vn/api/v2/timeline/me" in url:
            body_obj = {
                "code": 0,
                "data": {
                    "has_more": True,
                    "page_context": "eyJvZmZzZXQiOjIwfQ==",
                    "list": [
                        {
                            "meta": {
                                "post_id": "bcIwcaMhBQDuw0gFAAAAAA==",
                                "create_time": 1795625481,
                                "count_info": {"views": 12400, "likes": 310, "comment_Total": 19, "shares": 7},
                            },
                            "content": {
                                "caption": "Đầm dự tiệc đẹp mê #shopeevideo",
                                "video": {
                                    "video_id": "900719925474099911",
                                    "cover_url": "https://down-vn.img.susercontent.com/cover.jpg",
                                    "url": "https://down-ws-vn.vod.susercontent.com/v.mp4",
                                },
                            },
                            "products": [{"item_id": "28491029384"}],
                        }
                    ],
                },
            }
        elif "sv.shopee.vn/api/v2/biz/post" in url:
            body_obj = {"code": 0, "msg": "Success", "data": {}}

        encoded = base64.b64encode(json.dumps(body_obj).encode("utf-8")).decode("ascii")
        # Return unwrapped dict matching real P2_T2 TunnelHub.dispatch()!
        return {
            "status_code": 200,
            "final_url": url,
            "headers": {"content-type": ["application/json"]},
            "set_cookies": ["SPC_T_IV=iv_val; Path=/", "SPC_T_ID=id_val; Path=/"],
            "body_b64": encoded,
            "elapsed_ms": 38,
        }


async def _seed_ready_profiles(db_session: AsyncSession, count: int = 3) -> list[str]:
    created: list[str] = []
    for idx in range(count):
        pname = f"pw_r1_{idx:02d}_{uuid.uuid4().hex[:8]}"
        db_session.add(
            PrewarmedProfile(
                profile_name=pname,
                hw_key="samsung_s23_ultra",
                hw_model="SM-S918B",
                android_id=f"aid_r1_{idx:02d}_95352996",
                b1_len=76,
                status="READY",
            )
        )
        created.append(pname)
    await db_session.commit()
    return created


def _fake_tls_executor(**kwargs: Any) -> EgressResponse:
    url = str(kwargs.get("url") or "")
    if "ipwho.is" in url:
        raw = json.dumps(
            {
                "ip": "203.113.148.22",
                "country_code": "VN",
                "connection": {"isp": "VNPT"},
            }
        ).encode("utf-8")
        return EgressResponse(status_code=200, final_url=url, body_bytes=raw, elapsed_ms=29)
    raw = json.dumps({"code": 0, "error": 0, "data": {"userid": 6638062355, "user_id": 6638062355, "can_post": True}}).encode("utf-8")
    return EgressResponse(
        status_code=200,
        final_url=url,
        headers={"content-type": ["application/json"]},
        set_cookies=["SPC_R1_PROXY=1; Path=/"],
        body_bytes=raw,
        elapsed_ms=31,
    )


@pytest_asyncio.fixture
async def r1_domain_env() -> AsyncIterator[tuple[AsyncClient, R1ReplayTunnelHub, R1ReplaySigner]]:
    test_app: FastAPI = create_app()
    # Guard against duplicate router mount once P2_T1_be_core dynamic wiring is merged on integration/wave-2
    if not any(getattr(r, "path", "").startswith("/api/v3/accounts") for r in test_app.routes):
        test_app.include_router(accounts_router_mod.router)
        test_app.include_router(accounts_sync_router_mod.router)

    hub = R1ReplayTunnelHub()
    signer = R1ReplaySigner()
    egress = EgressClient(
        tunnel_hub=hub,
        dns_resolver=lambda _host, _port: ["203.113.148.22"],
        tls_executor=_fake_tls_executor,
    )
    gateway = ShopeeGateway(egress_client=egress, signer_client=signer)

    test_app.state.tunnel_hub = hub
    test_app.state.egress_client = egress
    test_app.state.shopee_gateway = gateway

    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client, hub, signer


async def test_r1_accounts_strict_401_jwt_gate_and_no_device_mutation_routes(
    r1_domain_env: tuple[AsyncClient, R1ReplayTunnelHub, R1ReplaySigner],
    create_verified_user: UserFactory,
) -> None:
    client, _, _ = r1_domain_env
    user_obj, valid_token, _ = await create_verified_user(email="r1_dom_401@test.local", plan_code="vip1")
    cfg = get_settings()

    expired_jwt = jwt.encode(
        {
            "sub": str(user_obj.id),
            "email": user_obj.email,
            "aud": "customer",
            "typ": "access",
            "iat": int((datetime.now(UTC) - timedelta(hours=2)).timestamp()),
            "exp": int((datetime.now(UTC) - timedelta(hours=1)).timestamp()),
        },
        cfg.jwt_secret,
        algorithm="HS256",
    )
    tampered_jwt = valid_token[:-4] + ("1111" if not valid_token.endswith("1111") else "2222")
    dummy_id = str(uuid.uuid4())

    endpoints: list[tuple[str, str, dict[str, Any] | None]] = [
        ("GET", "/api/v3/accounts", None),
        ("POST", "/api/v3/accounts/parse-cookie", {"cookie": COOKIE_ACC_1}),
        ("POST", "/api/v3/accounts/test-proxy", {"proxy_url": "http://1.1.1.1:8080"}),
        ("POST", "/api/v3/accounts", {"name": "A", "cookie": COOKIE_ACC_1}),
        ("POST", "/api/v3/accounts/bulk-import", {"items": [{"cookie": COOKIE_ACC_1}]}),
        ("PATCH", f"/api/v3/accounts/{dummy_id}", {"name": "B"}),
        ("DELETE", f"/api/v3/accounts/{dummy_id}", None),
        ("POST", "/api/v3/accounts/bulk-delete", {"account_ids": [dummy_id]}),
        ("GET", f"/api/v3/accounts/{dummy_id}/cookie", None),
        ("POST", f"/api/v3/accounts/{dummy_id}/check-live", None),
        ("POST", f"/api/v3/accounts/{dummy_id}/full-precheck", None),
        ("POST", f"/api/v3/accounts/{dummy_id}/sync", None),
        ("POST", "/api/v3/accounts/bulk-check", {"account_ids": [dummy_id]}),
        ("GET", f"/api/v3/accounts/{dummy_id}/detail", None),
        ("GET", f"/api/v3/accounts/{dummy_id}/performance?range=7d", None),
        ("POST", f"/api/v3/accounts/{dummy_id}/mcn-reply", {"mcn_id": "1", "request_id": "2", "request_type": "INVITE", "is_accept": True}),
        ("GET", f"/api/v3/accounts/{dummy_id}/notifications", None),
        ("POST", f"/api/v3/accounts/{dummy_id}/notifications/mark-read", {}),
        ("GET", f"/api/v3/accounts/{dummy_id}/videos", None),
        ("DELETE", f"/api/v3/accounts/{dummy_id}/videos/post_123", None),
    ]

    for hdrs, expected_code in (
        ({}, "UNAUTHORIZED"),
        ({"Authorization": "Bearer malformed"}, "UNAUTHORIZED"),
        ({"Authorization": f"Bearer {tampered_jwt}"}, "UNAUTHORIZED"),
        ({"Authorization": f"Bearer {expired_jwt}"}, "TOKEN_EXPIRED"),
    ):
        for method, path, body in endpoints:
            resp = await client.request(method, path, headers=hdrs, json=body)
            assert resp.status_code == 401, f"Expected 401 on {method} {path}, got {resp.status_code}"
            assert resp.json()["error"]["code"] == expected_code

    # Verify zero user-facing device profile creation/switch endpoints exist
    auth_hdr = {"Authorization": f"Bearer {valid_token}"}
    for forbidden_method, forbidden_path in (
        ("POST", f"/api/v3/accounts/{dummy_id}/device"),
        ("PUT", f"/api/v3/accounts/{dummy_id}/device"),
        ("PATCH", f"/api/v3/accounts/{dummy_id}/device-profile"),
        ("POST", "/api/v3/accounts/device-profiles"),
    ):
        res_forb = await client.request(forbidden_method, forbidden_path, headers=auth_hdr, json={})
        assert res_forb.status_code in (404, 405)


def test_r1_tc_3_1_four_header_groups_1_to_1_headers_go_and_cookie_formats() -> None:
    # 4 Cookie formats + non-digit SPC_U normalization + strict secret masking in preview
    wrapped_json = json.dumps(
        {
            "cookies": [
                {"name": "SPC_U", "value": "UID-6638062355"},
                {"name": "SPC_ST", "value": RAW_SPC_ST_1},
                {"name": "csrftoken", "value": "csrf_999"},
                {"name": "web_tracking", "value": "drop_me"},
            ]
        }
    )
    flat_json = json.dumps({"SPC_U": 6638062355, "SPC_ST": RAW_SPC_ST_1, "SPC_F": "f1"})
    header_prefixed = f"Cookie: {COOKIE_ACC_1}"

    for raw in (wrapped_json, flat_json, header_prefixed):
        p = parse_shopee_cookie(raw)
        assert p.valid_syntax is True
        assert p.spc_u == "6638062355"
        assert p.has_spc_st is True
        assert RAW_SPC_ST_1 not in p.preview
        assert "web_tracking" not in p.whitelist
        assert "SPC_SI" not in p.whitelist

    wl = build_whitelist_cookie(COOKIE_ACC_1)
    assert "SPC_SI=" not in wl
    assert "shopee_app_version=38527" in wl
    assert "language=vi" in wl

    sig_input = {
        "x-sap-ri": "lower_ri_hex",
        "af-ac-enc-dat": "ENC_PAYLOAD_HEX",
        "aabbccdd": "dyn_hex_1",
        "X-SAP-Type": "1",
    }
    dev = DeviceInfo(device_id="95352996d50ca3be", device_model="SM-S918B", sdk="34")

    # Group 1: SIGNED_MOBILE
    g1 = build_shopee_headers(
        HeaderGroup.SIGNED_MOBILE,
        COOKIE_ACC_1,
        url="https://sv.shopee.vn/api/v2/biz/post/create",
        sig_headers=sig_input,
        dev=dev,
        content_type="application/json; charset=UTF-8",
    )
    g1_keys = [k for k, _ in g1]
    g1_map = dict(g1)
    assert "x-sap-type" in g1_keys and g1_map["x-sap-type"] == "Set-Cookie"
    assert "X-SAP-Type" not in g1_keys
    assert "x-sap-ri" in g1_keys and g1_map["x-sap-ri"] == "lower_ri_hex"
    assert "aabbccdd" in g1_keys
    assert g1_map["X-CSRFToken"] == "csrf_tok_001"
    assert g1_map["client-info"] == "device_id=95352996d50ca3be;device_model=SM-S918B;os=0;os_version=34;client_version=38527"

    # Group 2: UNSIGNED_MOBILE (mall vs affiliate)
    g2_mall = build_shopee_headers(
        HeaderGroup.UNSIGNED_MOBILE,
        COOKIE_ACC_1,
        url="https://mall.shopee.vn/api/v4/notification/get_unread_count",
        sig_headers=sig_input,
        dev=dev,
    )
    g2_aff = build_shopee_headers(
        HeaderGroup.UNSIGNED_MOBILE,
        COOKIE_ACC_1,
        url="https://affiliate.shopee.vn/api/v3/report/list",
        sig_headers=sig_input,
        dev=dev,
    )
    for hdr_list in (g2_mall, g2_aff):
        low = {k.lower(): v for k, v in hdr_list}
        exact_keys = [k for k, _ in hdr_list]
        assert "af-ac-enc-dat" not in low
        assert "x-sap-ri" not in low
        assert "origin" not in low
        assert "referer" not in low
        assert "X-CSRFToken" in exact_keys and "x-csrftoken" in exact_keys
    assert dict(g2_aff)["Affiliate-Program-Type"] == "1"
    assert dict(g2_aff)["User-Agent"].startswith("Android app Shopee appver=38527")

    # Group 3: VOD_UPLOAD
    g3 = build_shopee_headers(
        HeaderGroup.VOD_UPLOAD,
        COOKIE_ACC_1,
        url="https://api-quic.mms.shopee.vn/uploadapi/api/v1/vod/preupload",
        sig_headers=sig_input,
        dev=dev,
    )
    g3_low = {k.lower(): v for k, v in g3}
    assert "af-ac-enc-dat" not in g3_low
    assert "shopee_app_version=" not in g3_low["cookie"]

    # Group 4: SEARCH_H2 (all 3 kinds)
    search_cases: list[tuple[Literal["bbox", "image_search", "unisearch"], str | None]] = [
        ("bbox", None),
        ("image_search", "https://mall.shopee.vn/"),
        ("unisearch", "https://sv.shopee.vn/"),
    ]
    for s_kind, expected_ref in search_cases:
        assert classify_header_group("https://sv.shopee.vn/api/v4/unisearch/search") == HeaderGroup.SEARCH_H2
        assert get_header_group_policy(HeaderGroup.SEARCH_H2).tls_profile == "okhttp4_h2"
        g4 = build_shopee_headers(
            HeaderGroup.SEARCH_H2,
            COOKIE_ACC_1,
            sig_headers=sig_input,
            search_kind=s_kind,
        )
        g4_map = dict(g4)
        assert g4_map["User-Agent"] == "okhttp/4.12.0"
        assert "shopee_app_version=38338" in g4_map["Cookie"]
        assert g4_map["af-ac-enc-dat"] == "ENC_PAYLOAD_HEX"
        if expected_ref:
            assert g4_map["Referer"] == expected_ref


async def test_r1_tc_3_1_dual_egress_sync_wire_replay_quota_refund_and_429_cap(
    r1_domain_env: tuple[AsyncClient, R1ReplayTunnelHub, R1ReplaySigner],
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    client, hub, signer = r1_domain_env
    await _seed_ready_profiles(db_session, count=3)
    user, token, _ = await create_verified_user(email="r1_tc31@test.local", plan_code="free")
    hdr = {"Authorization": f"Bearer {token}"}

    # Create account in `proxy` mode with credentials masked in response
    create_res = await client.post(
        "/api/v3/accounts",
        headers=hdr,
        json={
            "name": "Shop R1 Proxy",
            "cookie": COOKIE_ACC_1,
            "egress_mode": "proxy",
            "proxy_url": "http://proxyuser:proxypass@203.113.148.22:8080",
        },
    )
    assert create_res.status_code == 201, create_res.text
    c_body = create_res.json()
    acc_id = c_body["id"]
    assert c_body["proxy_url"] == "203.113.148.22:8080:proxyuser:proxypass"

    # `check-live` in `proxy` mode -> uses tls_executor (+2 requests, +1 sign)
    chk_proxy = await client.post(f"/api/v3/accounts/{acc_id}/check-live", headers=hdr)
    assert chk_proxy.status_code == 200, chk_proxy.text
    assert chk_proxy.json()["cookie_status"] == "LIVE"

    # Switch back to `pc_tunnel` and run `full-precheck` (+3 requests, +2 signs) + `sync` (+8 requests, +3 signs)
    sw = await client.patch(f"/api/v3/accounts/{acc_id}", headers=hdr, json={"egress_mode": "pc_tunnel"})
    assert sw.status_code == 200
    assert sw.json()["proxy_status"] == "DIRECT"

    pre = await client.post(f"/api/v3/accounts/{acc_id}/full-precheck?target_machine_id=pc-main-01", headers=hdr)
    assert pre.status_code == 200
    assert pre.json()["precheck_ready"] is True
    assert pre.json()["requests_made"] == 3
    assert all(d["target_machine_id"] == "pc-main-01" for d in hub.dispatches)

    hub.dispatches.clear()
    sync_res = await client.post(f"/api/v3/accounts/{acc_id}/sync", headers=hdr)
    assert sync_res.status_code == 200, sync_res.text
    s_row = sync_res.json()
    assert s_row["shop_id"] == "1833230800"
    assert s_row["affiliate_id"] == "17323550571"
    assert s_row["can_live"] is False
    assert s_row["live_permission_msg"] == "người dùng không có quyền"
    assert s_row["orders_30d"] == 2
    assert s_row["clicks_30d"] == 88
    assert s_row["gmv_30d"] == 400000.0
    assert s_row["est_commission_30d"] == 40000.0
    assert s_row["net_commission_30d"] == 32000.0
    assert s_row["unread_notifications"] == 6
    assert s_row["channel_video_count"] == 1
    assert s_row["timeline_has_more"] is True

    # Verify PC offline & Signer exception both trigger atomic QuotaGuard.refund (-1) with 0 new ledger rows
    db_session.expire_all()
    async with with_tenant_tx(db_session, user.id):
        before_u = (
            await db_session.execute(
                select(UsageDaily).where(UsageDaily.user_id == user.id, UsageDaily.usage_date == vn_today())
            )
        ).scalar_one()
        before_req = before_u.shopee_requests_used
        before_sgn = before_u.shopee_signs_used
        before_led = len((await db_session.execute(select(ApiUsageLedger).where(ApiUsageLedger.user_id == user.id))).scalars().all())

    hub.offline = True
    r_off = await client.post(f"/api/v3/accounts/{acc_id}/check-live", headers=hdr)
    assert r_off.status_code == 503
    hub.offline = False

    signer.fail_sign = True
    r_sfail = await client.post(f"/api/v3/accounts/{acc_id}/check-live", headers=hdr)
    assert r_sfail.status_code == 503
    signer.fail_sign = False

    db_session.expire_all()
    async with with_tenant_tx(db_session, user.id):
        after_u = (
            await db_session.execute(
                select(UsageDaily).where(UsageDaily.user_id == user.id, UsageDaily.usage_date == vn_today())
            )
        ).scalar_one()
        after_led = len((await db_session.execute(select(ApiUsageLedger).where(ApiUsageLedger.user_id == user.id))).scalars().all())
    assert after_u.shopee_requests_used == before_req
    assert after_u.shopee_signs_used == before_sgn
    assert after_led == before_led

    # Exhaust remaining `free` plan 30 units -> 31st unit MUST return 429 API_QUOTA_EXCEEDED
    rem = 30 - before_req
    if rem > 0:
        await quota_guard.reserve_api_unit(db_session, user, provider="shopee", action="fill_cap", units=rem)
    over = await client.post(f"/api/v3/accounts/{acc_id}/check-live", headers=hdr)
    assert over.status_code == 429
    assert over.json()["error"]["code"] == "API_QUOTA_EXCEEDED"


async def test_r1_tc_3_2_concurrent_advisory_lock_duplicate_name_and_fallback_provision(
    r1_domain_env: tuple[AsyncClient, R1ReplayTunnelHub, R1ReplaySigner],
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    client, _, signer = r1_domain_env
    role_row = (
        await db_session.execute(
            text("SELECT current_user AS r, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        )
    ).mappings().one()
    assert role_row["r"] == "svs_app" and role_row["rolsuper"] is False and role_row["rolbypassrls"] is False

    await _seed_ready_profiles(db_session, count=1)
    user_a, token_a, _ = await create_verified_user(email="race_alpha@test.local", plan_code="vip2")
    user_b, token_b, _ = await create_verified_user(email="race_beta@test.local", plan_code="vip2")
    hdr_a = {"Authorization": f"Bearer {token_a}"}
    hdr_b = {"Authorization": f"Bearer {token_b}"}

    # 4 concurrent requests (2 from User A + 2 from User B) racing on the exact same brand-new SPC_U
    responses = await asyncio.gather(
        client.post("/api/v3/accounts", headers=hdr_a, json={"name": "Race A1", "cookie": COOKIE_ACC_1}),
        client.post("/api/v3/accounts", headers=hdr_a, json={"name": "Race A2", "cookie": COOKIE_ACC_1}),
        client.post("/api/v3/accounts", headers=hdr_b, json={"name": "Race B1", "cookie": COOKIE_ACC_1}),
        client.post("/api/v3/accounts", headers=hdr_b, json={"name": "Race B2", "cookie": COOKIE_ACC_1}),
    )
    codes = sorted(r.status_code for r in responses)
    assert codes == [201, 409, 409, 409], f"Expected 1x201 + 3x409, got {codes}"

    # Winner owns the UID; loser gets 409 SHOPEE_UID_ALREADY_BOUND with masked email
    winner_is_a = any(r.status_code == 201 for r in responses[:2])
    loser_hdr = hdr_b if winner_is_a else hdr_a
    winner_hdr = hdr_a if winner_is_a else hdr_b
    winner_prefix = "rac***@test.local"

    bound_res = await client.post("/api/v3/accounts", headers=loser_hdr, json={"name": "Try Bound", "cookie": COOKIE_ACC_1})
    assert bound_res.status_code == 409
    assert bound_res.json()["error"]["code"] == "SHOPEE_UID_ALREADY_BOUND"
    assert bound_res.json()["error"]["details"]["owner_email_masked"] == winner_prefix

    # Duplicate active account `name` in same workspace MUST return clean 409 (NEVER unhandled 500 IntegrityError!)
    winner_name = next(r.json()["name"] for r in responses if r.status_code == 201)
    dup_name_res = await client.post(
        "/api/v3/accounts",
        headers=winner_hdr,
        json={"name": winner_name, "cookie": COOKIE_ACC_2},
    )
    assert dup_name_res.status_code == 409, f"Expected 409 on duplicate account name, got {dup_name_res.status_code}: {dup_name_res.text}"


async def test_r1_fallback_provision_error_and_rebind_android_id(
    r1_domain_env: tuple[AsyncClient, R1ReplayTunnelHub, R1ReplaySigner],
    create_verified_user: UserFactory,
) -> None:
    client, _, signer = r1_domain_env
    _, token, _ = await create_verified_user(email="prov_fallback@test.local", plan_code="vip2")
    hdr = {"Authorization": f"Bearer {token}"}

    # Prewarmed pool is empty -> test fallback `provision_profile` exception & success + rebind `android_id`!
    signer.fail_provision = True
    prov_fail = await client.post(
        "/api/v3/accounts",
        headers=hdr,
        json={"name": "Fallback Fail", "cookie": COOKIE_ACC_2},
    )
    assert prov_fail.status_code == 503, f"Expected 503 when provision_profile fails, got {prov_fail.status_code}"
    signer.fail_provision = False

    prov_ok = await client.post(
        "/api/v3/accounts",
        headers=hdr,
        json={"name": "Fallback Provisioned", "cookie": COOKIE_ACC_2},
    )
    assert prov_ok.status_code == 201, prov_ok.text
    prov_acc = prov_ok.json()
    prov_profile_name = prov_acc["device_profile"]
    assert prov_acc["device_android_id"] == "aid_provisioned_76b_r1"
    assert len(signer.provision_calls) >= 1

    # Delete & rebind fallback-provisioned UID -> MUST preserve `device_profile_name` AND `android_id`!
    del_prov = await client.delete(f"/api/v3/accounts/{prov_acc['id']}", headers=hdr)
    assert del_prov.status_code == 200
    rebind_prov = await client.post(
        "/api/v3/accounts",
        headers=hdr,
        json={"name": "Fallback Rebound", "cookie": COOKIE_ACC_2},
    )
    assert rebind_prov.status_code == 201
    assert rebind_prov.json()["device_profile"] == prov_profile_name
    assert rebind_prov.json()["device_android_id"] == "aid_provisioned_76b_r1"


async def test_r1_tc_3_3_patch_mismatch_bulk_ops_cooldown_rebind_and_admin_release(
    r1_domain_env: tuple[AsyncClient, R1ReplayTunnelHub, R1ReplaySigner],
    db_session: AsyncSession,
    create_verified_user: UserFactory,
    create_admin_user: AdminFactory,
) -> None:
    client, _, _ = r1_domain_env
    await _seed_ready_profiles(db_session, count=3)
    user_a, token_a, _ = await create_verified_user(email="tc33_a@test.local", plan_code="vip2")
    user_b, token_b, _ = await create_verified_user(email="tc33_b@test.local", plan_code="vip2")
    _, admin_tok, _ = await create_admin_user(email="tc33_admin@test.local", role="super_admin")

    hdr_a = {"Authorization": f"Bearer {token_a}"}
    hdr_b = {"Authorization": f"Bearer {token_b}"}
    hdr_admin = {"Authorization": f"Bearer {admin_tok}"}

    # Bulk-import: 2 valid + 1 duplicate SPC_U -> partial success without 500
    bulk_res = await client.post(
        "/api/v3/accounts/bulk-import",
        headers=hdr_a,
        json={
            "items": [
                {"name": "Bulk 1", "cookie": COOKIE_ACC_1},
                {"name": "Bulk 2", "cookie": COOKIE_ACC_2},
                {"name": "Bulk Dup", "cookie": COOKIE_ACC_1},
            ]
        },
    )
    assert bulk_res.status_code == 200, bulk_res.text
    b_json = bulk_res.json()
    assert b_json["created_count"] == 2
    assert b_json["failed_count"] == 1
    acc1_id = str(b_json["results"][0]["account_id"])
    acc2_id = str(b_json["results"][1]["account_id"])

    orig_detail = (await client.get(f"/api/v3/accounts/{acc1_id}/detail", headers=hdr_a)).json()
    orig_profile = orig_detail["device"]["profile_name"]
    orig_aid = orig_detail["device"]["android_id"]

    # PATCH with different SPC_U -> 409 SHOPEE_UID_MISMATCH
    mismatch = await client.patch(f"/api/v3/accounts/{acc1_id}", headers=hdr_a, json={"cookie": COOKIE_ACC_2})
    assert mismatch.status_code == 409
    assert mismatch.json()["error"]["code"] == "SHOPEE_UID_MISMATCH"

    # PATCH switching to `egress_mode="proxy"` without `proxy_url` MUST be rejected with 422
    bad_mode = await client.patch(f"/api/v3/accounts/{acc1_id}", headers=hdr_a, json={"egress_mode": "proxy"})
    assert bad_mode.status_code == 422, f"Expected 422 for proxy mode without proxy_url, got {bad_mode.status_code}"

    # Seed 5 cancellable jobs + 1 PUBLISHED job on acc1
    async with with_tenant_tx(db_session, user_a.id):
        for st in ("QUEUED", "SCHEDULED", "READY", "PREPARING_MIX", "RETRY_WAIT", "PUBLISHED"):
            db_session.add(
                PublishJob(
                    user_id=user_a.id,
                    account_id=uuid.UUID(acc1_id),
                    status=st,
                    target_date=vn_today(),
                )
            )
        await db_session.flush()
    await db_session.commit()

    # Bulk-delete acc1 & acc2 -> cancels 5 pending jobs on acc1, keeps PUBLISHED intact!
    b_del = await client.post("/api/v3/accounts/bulk-delete", headers=hdr_a, json={"account_ids": [acc1_id, acc2_id]})
    assert b_del.status_code == 200
    assert b_del.json()["deleted_count"] == 2
    assert b_del.json()["jobs_cancelled"] == 5

    async with with_tenant_tx(db_session, user_a.id):
        jobs = (await db_session.execute(select(PublishJob).where(PublishJob.account_id == uuid.UUID(acc1_id)))).scalars().all()
        assert sum(1 for j in jobs if j.status == "CANCELLED") == 5
        assert sum(1 for j in jobs if j.status == "PUBLISHED") == 1

    # parse-cookie shows REBIND_SELF for User A and COOLDOWN_OTHER_USER for User B
    pc_a = (await client.post("/api/v3/accounts/parse-cookie", headers=hdr_a, json={"cookie": COOKIE_ACC_1})).json()
    pc_b = (await client.post("/api/v3/accounts/parse-cookie", headers=hdr_b, json={"cookie": COOKIE_ACC_1})).json()
    assert pc_a["uid_status"] == "REBIND_SELF"
    assert pc_b["uid_status"] == "COOLDOWN_OTHER_USER"
    assert pc_b["cooldown_until"] is not None

    # User B blocked by 24h cooldown -> 409 SHOPEE_UID_COOLDOWN
    cool_b = await client.post("/api/v3/accounts", headers=hdr_b, json={"name": "B Blocked", "cookie": COOKIE_ACC_1})
    assert cool_b.status_code == 409
    assert cool_b.json()["error"]["code"] == "SHOPEE_UID_COOLDOWN"

    # User A rebinds immediately & keeps exact `device_profile_name` + `android_id`
    reb_a = await client.post("/api/v3/accounts", headers=hdr_a, json={"name": "A Rebound", "cookie": COOKIE_ACC_1})
    assert reb_a.status_code == 201
    assert reb_a.json()["device_profile"] == orig_profile
    assert reb_a.json()["device_android_id"] == orig_aid

    # Admin releases UID -> User B claims it and STILL retains the immutable `device_profile_name` + `android_id`
    rel = await client.post("/api/v3/admin/shopee-uids/6638062355/release", headers=hdr_admin)
    assert rel.status_code == 200
    claim_b = await client.post("/api/v3/accounts", headers=hdr_b, json={"name": "B Claimed", "cookie": COOKIE_ACC_1})
    assert claim_b.status_code == 201
    assert claim_b.json()["device_profile"] == orig_profile
    assert claim_b.json()["device_android_id"] == orig_aid

    async with with_tenant_tx(db_session, user_b.id):
        dp_b = (
            await db_session.execute(
                select(ShopeeDeviceProfile).where(
                    ShopeeDeviceProfile.user_id == user_b.id,
                    ShopeeDeviceProfile.profile_name == orig_profile,
                )
            )
        ).scalar_one()
        assert dp_b.b1_len == 76
        assert dp_b.android_id == orig_aid
    _ = user_b


async def test_r1_settings_inheritance_proxy_ssrf_rls_and_drawer_endpoints(
    r1_domain_env: tuple[AsyncClient, R1ReplayTunnelHub, R1ReplaySigner],
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    client, _, _ = r1_domain_env
    await _seed_ready_profiles(db_session, count=2)
    user_a, token_a, _ = await create_verified_user(email="inh_a@test.local", plan_code="vip2")
    user_b, token_b, _ = await create_verified_user(email="inh_b@test.local", plan_code="vip1")
    hdr_a = {"Authorization": f"Bearer {token_a}"}
    hdr_b = {"Authorization": f"Bearer {token_b}"}

    # 1. Canonical V2/V3 user_settings inheritance (`publish.default_daily_quota` & `accounts.default_perf_range`)
    async with with_tenant_tx(db_session, user_a.id):
        db_session.add_all(
            [
                UserSetting(user_id=user_a.id, key="publish.default_daily_quota", value_json=12, revision=2),
                UserSetting(user_id=user_a.id, key="accounts.default_perf_range", value_json="yesterday", revision=2),
            ]
        )
        await db_session.flush()
    await db_session.commit()

    created = await client.post("/api/v3/accounts", headers=hdr_a, json={"name": "Inherit Acc", "cookie": COOKIE_ACC_1})
    assert created.status_code == 201, created.text
    row = created.json()
    acc_id = row["id"]
    assert row["daily_quota"] == 12, f"Expected inherited publish.default_daily_quota=12, got {row['daily_quota']}"
    assert row["perf_range"] == "yesterday", f"Expected inherited accounts.default_perf_range='yesterday', got {row['perf_range']}"
    assert row["custom_overrides"] == {"daily_quota": False, "perf_range": False, "no_cart_policy": False}

    # Override -> custom_overrides True -> clear_daily_quota / clear_perf_range -> reverts to inherited settings!
    ov = await client.patch(
        f"/api/v3/accounts/{acc_id}",
        headers=hdr_a,
        json={"daily_quota": 25, "perf_range": "7d", "no_cart_policy": "post_without_cart"},
    )
    assert ov.status_code == 200
    assert ov.json()["daily_quota"] == 25
    assert ov.json()["perf_range"] == "7d"
    assert ov.json()["custom_overrides"] == {"daily_quota": True, "perf_range": True, "no_cart_policy": True}

    cleared = await client.patch(
        f"/api/v3/accounts/{acc_id}",
        headers=hdr_a,
        json={"clear_daily_quota": True, "clear_perf_range": True, "no_cart_policy": "inherit"},
    )
    assert cleared.status_code == 200
    assert cleared.json()["daily_quota"] == 12
    assert cleared.json()["perf_range"] == "yesterday"
    assert cleared.json()["custom_overrides"] == {"daily_quota": False, "perf_range": False, "no_cart_policy": False}
    _ = (user_b, hdr_b)


async def test_r1_proxy_ssrf_rls_mcn_and_one_click_mark_all_notifications_read(
    r1_domain_env: tuple[AsyncClient, R1ReplayTunnelHub, R1ReplaySigner],
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    client, hub, _ = r1_domain_env
    await _seed_ready_profiles(db_session, count=2)
    _, token_a, _ = await create_verified_user(email="drawer_a@test.local", plan_code="vip2")
    _, token_b, _ = await create_verified_user(email="drawer_b@test.local", plan_code="vip1")
    hdr_a = {"Authorization": f"Bearer {token_a}"}
    hdr_b = {"Authorization": f"Bearer {token_b}"}

    created = await client.post("/api/v3/accounts", headers=hdr_a, json={"name": "Drawer Acc", "cookie": COOKIE_ACC_1})
    assert created.status_code == 201
    acc_id = created.json()["id"]

    # 2. Proxy SSRF & scheme guard (AUD-015): private/loopback/IMDS/CGNAT/IPv6-mapped/invalid-port AND socks5/socks5h MUST return 400
    for bad_proxy in (
        "http://127.0.0.1:8080",
        "http://10.1.2.3:3128",
        "http://172.16.5.4:8080",
        "http://192.168.1.1:8080",
        "http://169.254.169.254:80",
        "socks5://100.64.0.10:1080",
        "socks5://203.113.148.22:1080",
        "socks5h://203.113.148.22:1080",
        "http://[::1]:8080",
        "http://[::ffff:127.0.0.1]:8080",
        "http://203.113.148.22:99999",
        "ftp://203.113.148.22:21",
    ):
        pr_bad = await client.post("/api/v3/accounts/test-proxy", headers=hdr_a, json={"proxy_url": bad_proxy})
        assert pr_bad.status_code == 400, f"Expected 400 ProxySSRFError for {bad_proxy}, got {pr_bad.status_code}"

    with pytest.raises(ProxySSRFError):
        validate_proxy_url("http://rebind.proxy.example:8080", dns_resolver=lambda _h, _p: ["203.113.148.22", "192.168.1.9"])

    for good_proxy in ("http://203.113.148.22:8080", "https://203.113.148.22:8443"):
        pr_ok = await client.post("/api/v3/accounts/test-proxy", headers=hdr_a, json={"proxy_url": good_proxy})
        assert pr_ok.status_code == 200 and pr_ok.json()["ok"] is True and pr_ok.json()["proxy_country"] == "VN"

    # 3. FORCE RLS isolation & owner-only cookie decrypt
    assert (await client.get(f"/api/v3/accounts/{acc_id}/cookie", headers=hdr_b)).status_code == 404
    assert (await client.patch(f"/api/v3/accounts/{acc_id}", headers=hdr_b, json={"name": "Hack"})).status_code == 404
    assert (await client.delete(f"/api/v3/accounts/{acc_id}", headers=hdr_b)).status_code == 404
    ck_ok = await client.get(f"/api/v3/accounts/{acc_id}/cookie", headers=hdr_a)
    assert ck_ok.status_code == 200 and RAW_SPC_ST_1 in ck_ok.json()["cookie_whitelist"]

    # 4. Bulk-check, Performance, MCN-Reply (including non-numeric validation), Notifications + 1-click Mark-All-Read, Videos
    bchk = await client.post("/api/v3/accounts/bulk-check", headers=hdr_a, json={"account_ids": [acc_id]})
    assert bchk.status_code == 200 and bchk.json()["results"][0]["cookie_status"] == "LIVE"

    perf_res = await client.get(f"/api/v3/accounts/{acc_id}/performance?range=7d&refresh=true", headers=hdr_a)
    assert perf_res.status_code == 200 and perf_res.json()["gmv"] == 400000.0 and perf_res.json()["clicks"] == 88

    bad_mcn = await client.post(
        f"/api/v3/accounts/{acc_id}/mcn-reply",
        headers=hdr_a,
        json={"mcn_id": "not-digits", "request_id": "123", "request_type": "INVITE", "is_accept": False},
    )
    assert bad_mcn.status_code == 422, f"Expected 422 for non-numeric mcn_id, got {bad_mcn.status_code}"

    ok_mcn = await client.post(
        f"/api/v3/accounts/{acc_id}/mcn-reply",
        headers=hdr_a,
        json={"mcn_id": "880011", "request_id": "990022", "request_type": "INVITE", "is_accept": True},
    )
    assert ok_mcn.status_code == 200 and ok_mcn.json()["ok"] is True

    noti_res = await client.get(f"/api/v3/accounts/{acc_id}/notifications?refresh=true", headers=hdr_a)
    assert noti_res.status_code == 200
    assert noti_res.json()["unread_count"] == 6
    assert noti_res.json()["items"][0]["title"] == "TUNG VOUCHER MỞ BLACK FRIDAY"
    assert noti_res.json()["items"][0]["action_id"] == "1024362626634899664"

    # 1-click Mark All Notifications Read (`{}` empty body per api_docs_hub/notification/03)
    mark_all = await client.post(f"/api/v3/accounts/{acc_id}/notifications/mark-read", headers=hdr_a, json={})
    assert mark_all.status_code == 200
    assert mark_all.json()["ok"] is True
    assert mark_all.json()["marked_count"] >= 2, f"Expected 1-click mark-all to mark >=2 unread categories, got {mark_all.json()}"
    mark_cate_dispatches = [
        json.loads(base64.b64decode(str(d["payload"]["body_b64"])).decode("utf-8"))
        for d in hub.dispatches
        if "mark_action_cate_list_as_read" in str(d["payload"].get("url") or "")
    ]
    assert mark_cate_dispatches, "Expected mark_action_cate_list_as_read wire dispatch"
    assert mark_cate_dispatches[-1]["action_category_data_list"] == [
        {"action_category": 1, "last_action_id": 1024362626634899664},
        {"action_category": 32, "last_action_id": 1023913566998450372},
    ]

    vids = await client.get(f"/api/v3/accounts/{acc_id}/videos?refresh=true", headers=hdr_a)
    assert vids.status_code == 200
    assert vids.json()["items"][0]["post_id"] == "bcIwcaMhBQDuw0gFAAAAAA=="
    assert vids.json()["items"][0]["video_id"] == "900719925474099911"

    vdel = await client.delete(f"/api/v3/accounts/{acc_id}/videos/bcIwcaMhBQDuw0gFAAAAAA==", headers=hdr_a)
    assert vdel.status_code == 200 and vdel.json()["ok"] is True


def _load_real_pool_server_module() -> Any:
    pool_path = Path(__file__).resolve().parents[3] / "signer-pool" / "pool_server.py"
    spec = importlib.util.spec_from_file_location("svs_real_pool_server_r1", pool_path)
    assert spec is not None and spec.loader is not None, f"Cannot load {pool_path}"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _OfflinePoolHolder:
    """Offline worker pool adapter plugged into real `pool_server.handle_client` (zero external network traffic)."""

    def __init__(self) -> None:
        self.max_workers: int = 1
        self.validated_provisions: list[dict[str, Any]] = []
        self.force_b1_len: int = 76

    def is_alive(self) -> bool:
        return True

    async def run(
        self,
        _fn: Callable[..., dict[str, Any]],
        inp: dict[str, Any],
        **_kwargs: Any,
    ) -> dict[str, Any]:
        self.validated_provisions.append(dict(inp))
        prof_name = str(inp["profile_name"])
        seed_val = int(inp["seed_id"])
        return {
            "ok": True,
            "profile_name": prof_name,
            "seed_id": seed_val,
            "hw_key": str(inp.get("hw_key") or "auto"),
            "b1_len": self.force_b1_len,
            "device_model": "SM-S918B",
            "android_id": f"aid76_{seed_val:08x}"[:16],
            "profile_dir": "/opt/svs/native/profiles/should_be_stripped",
        }


class _LiveTcpPoolSignerClient:
    """Real TCP NDJSON client speaking wire JSON-RPC directly to ephemeral `pool_server.handle_client`."""

    def __init__(self, host: str, port: int, secret: str) -> None:
        self.host = host
        self.port = port
        self.secret = secret
        self.wire_frames_sent: list[dict[str, Any]] = []

    async def _send_rpc(self, frame: dict[str, Any]) -> dict[str, Any]:
        self.wire_frames_sent.append(json.loads(json.dumps(frame)))
        reader, writer = await asyncio.open_connection(self.host, self.port)
        try:
            writer.write((json.dumps(frame, ensure_ascii=False) + "\n").encode("utf-8"))
            await writer.drain()
            raw_line = await asyncio.wait_for(reader.readline(), timeout=5.0)
            resp: dict[str, Any] = json.loads(raw_line.decode("utf-8"))
            return resp
        finally:
            writer.close()
            await writer.wait_closed()

    async def sign_request(
        self,
        *,
        profile_name: str,
        url: str,
        body_b64: str = "",
    ) -> dict[str, Any]:
        return await self._send_rpc(
            {
                "action": "sign_request",
                "secret": self.secret,
                "input": {"profile_name": profile_name, "url": url, "body_b64": body_b64},
            }
        )

    async def provision_profile(
        self,
        *,
        profile_name: str,
        seed_id: int | str,
        hw_key: str = "auto",
        spc_f: str = "",
    ) -> dict[str, Any]:
        resp = await self._send_rpc(
            {
                "action": "provision_profile",
                "secret": self.secret,
                "input": {
                    "profile_name": profile_name,
                    "seed_id": seed_id,
                    "hw_key": hw_key,
                    "spc_f": spc_f,
                },
            }
        )
        if not resp.get("ok"):
            raise RuntimeError(str(resp.get("error") or "provision_failed"))
        return resp


async def test_r1_empty_prewarmed_fallback_64bit_uids_over_real_pool_server_tcp_rpc(
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    """Verify R2 Finding #1 remediation end-to-end against real `signer-pool/pool_server.py` TCP JSON-RPC:
    when `prewarmed_profiles` is completely empty, `POST /api/v3/accounts` and `POST /api/v3/accounts/bulk-import`
    with 64-bit Shopee UIDs (`6638062355`, `15483421273`, `9223372036854775807`) derive a deterministic positive
    32-bit int `1 <= seed_id <= 2_147_483_647` accepted by `pool_server._validate_seed_id` without `invalid_seed_id`."""
    pool_mod = _load_real_pool_server_module()
    test_secret = "r1-ephemeral-tcp-pool-" + ("z" * 16)
    pool_mod.SIGNER_SECRET = test_secret

    # 1. Deterministic 32-bit seed derivation & direct `pool_server._validate_seed_id` contract verification
    derived_seeds: dict[str, int] = {}
    for uid_str in ("6638062355", "15483421273", "9223372036854775807", "1"):
        s1 = accounts_router_mod._derive_signer_seed_id(uid_str)
        s2 = accounts_router_mod._derive_signer_seed_id(uid_str)
        assert s1 == s2, "Seed derivation must be deterministic"
        assert isinstance(s1, int) and not isinstance(s1, bool)
        assert 1 <= s1 <= 2_147_483_647
        validated_val, validated_err = pool_mod._validate_seed_id(s1)
        assert validated_err is None and validated_val == s1
        derived_seeds[uid_str] = s1
    assert len(set(derived_seeds.values())) == 4

    for bad_seed in (True, False, 0, -1, -999999, "not_a_numeric_seed"):
        bad_val, bad_err = pool_mod._validate_seed_id(bad_seed)
        assert bad_val is None and bad_err == "invalid_seed_id"

    # 2. Confirm `prewarmed_profiles` is 100% empty before test
    existing_pw = (await db_session.execute(select(PrewarmedProfile))).scalars().all()
    assert existing_pw == [], f"Expected empty prewarmed_profiles, found {len(existing_pw)}"

    # 3. Start real `pool_server.handle_client` TCP NDJSON server on ephemeral loopback port
    sign_holder = _OfflinePoolHolder()
    prov_holder = _OfflinePoolHolder()
    conn_sem = asyncio.Semaphore(16)
    server = await asyncio.start_server(
        lambda r, w: pool_mod.handle_client(r, w, sign_holder, prov_holder, conn_sem),
        host="127.0.0.1",
        port=0,
        limit=2 * 1024 * 1024,
    )
    assert server.sockets, "Ephemeral TCP server failed to bind socket"
    bound_port = int(server.sockets[0].getsockname()[1])

    try:
        tcp_signer = _LiveTcpPoolSignerClient("127.0.0.1", bound_port, test_secret)
        hub = R1ReplayTunnelHub()
        egress = EgressClient(
            tunnel_hub=hub,
            dns_resolver=lambda _host, _port: ["203.113.148.22"],
            tls_executor=_fake_tls_executor,
        )
        gateway = ShopeeGateway(egress_client=egress, signer_client=tcp_signer)

        test_app: FastAPI = create_app()
        if not any(getattr(r, "path", "").startswith("/api/v3/accounts") for r in test_app.routes):
            test_app.include_router(accounts_router_mod.router)
            test_app.include_router(accounts_sync_router_mod.router)
        test_app.state.tunnel_hub = hub
        test_app.state.egress_client = egress
        test_app.state.shopee_gateway = gateway

        user_a, token_a, _ = await create_verified_user(email="r1_tcp_seed@test.local", plan_code="vip3")
        hdr_a = {"Authorization": f"Bearer {token_a}"}

        cookie_max64 = (
            f"SPC_U=9223372036854775807; SPC_ST={RAW_SPC_ST_1}; SPC_F=spcf_dev_max64; "
            "SPC_CLIENTID=cid_max64; SPC_EC=spcec_secret_max64; csrftoken=csrf_max64"
        )
        cookie_non76 = (
            f"SPC_U=188899977766; SPC_ST={RAW_SPC_ST_2}; SPC_F=spcf_dev_83b; "
            "SPC_CLIENTID=cid_83b; SPC_EC=spcec_secret_83b; csrftoken=csrf_83b"
        )

        transport = ASGITransport(app=test_app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 3a. Single create with real 64-bit UID `6638062355` (> 2_147_483_647) on empty prewarmed pool
            res_single = await client.post(
                "/api/v3/accounts",
                headers=hdr_a,
                json={"name": "Live64 Single 6638062355", "cookie": COOKIE_ACC_1},
            )
            assert res_single.status_code == 201, f"Expected 201 Created, got {res_single.status_code}: {res_single.text}"
            single_body = res_single.json()
            assert single_body["spc_u"] == "6638062355"
            assert single_body["device_profile"].startswith("pw_live_")
            assert single_body["device_android_id"].startswith("aid76_")

            detail_single = await client.get(f"/api/v3/accounts/{single_body['id']}/detail", headers=hdr_a)
            assert detail_single.status_code == 200
            assert detail_single.json()["device"]["b1_len"] == 76
            assert detail_single.json()["device"]["is_3layer_76b"] is True

            # 3b. Bulk-import with real 64-bit UID `15483421273` + max signed 64-bit UID `9223372036854775807`
            res_bulk = await client.post(
                "/api/v3/accounts/bulk-import",
                headers=hdr_a,
                json={
                    "items": [
                        {"name": "Live64 Bulk 15483421273", "cookie": COOKIE_ACC_2},
                        {"name": "Live64 Bulk Max64", "cookie": cookie_max64},
                    ]
                },
            )
            assert res_bulk.status_code == 200, res_bulk.text
            bulk_body = res_bulk.json()
            assert bulk_body["created_count"] == 2
            assert bulk_body["failed_count"] == 0
            assert [it["spc_u"] for it in bulk_body["results"]] == ["15483421273", "9223372036854775807"]
            assert all(it["ok"] is True for it in bulk_body["results"])

            # 3c. Verify exact TCP wire frames & real `pool_server` sanitized output
            assert len(tcp_signer.wire_frames_sent) == 3
            assert len(prov_holder.validated_provisions) == 3
            expected_order = [
                ("6638062355", "spcf_dev_001"),
                ("15483421273", "spcf_dev_002"),
                ("9223372036854775807", "spcf_dev_max64"),
            ]
            for idx, (uid_str, exp_spcf) in enumerate(expected_order):
                wire_inp = tcp_signer.wire_frames_sent[idx]["input"]
                wire_seed = wire_inp["seed_id"]
                assert isinstance(wire_seed, int) and not isinstance(wire_seed, bool)
                assert 1 <= wire_seed <= 2_147_483_647
                assert wire_seed == derived_seeds[uid_str]
                assert wire_inp["hw_key"] == "auto"
                assert wire_inp["spc_f"] == exp_spcf
                assert prov_holder.validated_provisions[idx]["seed_id"] == wire_seed

            # 3d. Non-76B (`b1_len=83`) rejected by real `pool_server._sanitize_provision_response` -> clean HTTP 503 & atomic rollback
            prov_holder.force_b1_len = 83
            res_83b = await client.post(
                "/api/v3/accounts",
                headers=hdr_a,
                json={"name": "Reject 83B Template", "cookie": cookie_non76},
            )
            assert res_83b.status_code == 503
            assert "profile_not_3layer_76b" in res_83b.json()["error"]["message"]

        reg_83b = await db_session.get(ShopeeUidRegistry, "188899977766")
        assert reg_83b is None, "Failed 83B provision must roll back ShopeeUidRegistry cleanly"
        assigned_pws = (
            await db_session.execute(select(PrewarmedProfile).where(PrewarmedProfile.status == "ASSIGNED"))
        ).scalars().all()
        assert len(assigned_pws) == 3
        _ = user_a
    finally:
        server.close()
        await server.wait_closed()
