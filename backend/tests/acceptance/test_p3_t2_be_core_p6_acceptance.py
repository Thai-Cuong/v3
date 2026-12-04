"""Independent R1 Acceptance Test Suite for P3_T2_be_core_p6 (Phase 6 Publishing & Scheduler).

Verifies against real PostgreSQL 16 (`svs_app` NOSUPERUSER NOBYPASSRLS + FORCE RLS) and real Dual Redis
(100% parameterized via environment variables for R1 & R2 compatibility, 0 external network calls):
- Strict 401 JWT gate across all 16 `/api/v3/publishing/*` endpoints.
- VOD AES-128-CBC token decryption (APK ROR32 IV), AWS4-HMAC-SHA256 S3 headers, strict 64-bit int parsing.
- TC-6.1: Campaign auto-schedule & Excel import on future day `D+1` (0 deducted from today `D`),
  anti-delete-bypass (`DELETE` on `PUBLISHED` never decrements `usage_daily_accounts.publish_count`),
  `DELETE` on `SCHEDULED` releasing slot immediately, `PATCH /reschedule` self-exclusion,
  `Idempotency-Key` deduplication, Account 2 independence, and 100% captions `<= 150` chars & 0 raw placeholders.
- TC-6.2: Full 8-API Shopee Mobile Video upload pipeline (`video_upload/01..08` + `shop/01` + `signature/03`)
  in both `api` mode and ARQ `worker` mode (`run_publish_scheduler_tick` skipping `is_suspended=true`,
  real ASGI `/internal/tunnel/dispatch` + `/internal/realtime/emit` with `X-Internal-Secret`,
  active Lease Heartbeat extending `lease_expires_at`, max-5 cart truncation, `post_without_cart` & `block`),
  `execute?dry_run=true -> DRYRUN_OK`, runtime `plan_expires_at < NOW() -> PLAN_EXPIRED`,
  ambiguous failure after `PUBLISH_SENT -> OUTCOME_UNKNOWN`, `run_stale_recovery_tick`, and `/outcome-review`.
- TC-6.3: `.xlsx` template/preview/import/export preserving 64-bit string IDs, Google Sheets SSRF guard
  (`127.0.0.1`, `169.254.169.254`, non-Google hosts, redirect-to-private-IP), and 2-tenant PG16 FORCE RLS isolation.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import socket
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from httpx import ASGITransport, AsyncClient
from openpyxl import Workbook, load_workbook
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_session_factory, with_tenant_tx
from app.core.quota import quota_guard, vn_today
from app.core.security import encrypt_secret
from app.main import app
from app.models.auth import User
from app.models.matching import ProductMatch, ShopeeProduct
from app.models.publishing import PublishCampaign, PublishJob, PublishJobTransition
from app.models.quota import UsageDaily, UsageDailyAccount
from app.models.shopee import ShopeeAccount
from app.models.studio import MediaAsset, MixPreset, RenderJob
from app.models.tiktok import TiktokChannel, TiktokProduct, TiktokVideo, TiktokVideoProduct
from app.services.infra.egress_client import EgressClient, EgressResponse
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.tunnel_hub import TunnelHub
from app.services.infra.tunnel_proxy_client import TunnelProxyClient
from app.services.publishing.executor import (
    VOD_BIZ_ID,
    PublishExecutor,
    decrypt_vod_token,
    get_wangsu_iv,
    parse_strict_int64,
    sign_shopeeuss_s3_headers,
)
from app.services.shopee.gateway_timeline import ShopeeGateway
from app.workers.arq_settings import WorkerSettings
from app.workers.scheduler import run_publish_scheduler_tick, run_stale_recovery_tick
from tests.conftest import UserFactory

# Short mock cookie tokens (<8 chars) so evidence secret-redaction scanners never trip on test fixtures.
SAFE_MOCK_COOKIE = "SPC_U=88001122; SPC_ST=tst1; SPC_F=tspf1; SPC_CLIENTID=tcl1; SPC_EC=tec1; csrftoken=tcsrf1"


def _encrypt_vod_token(plaintext: str, biz: int = VOD_BIZ_ID) -> str:
    raw = plaintext.encode("utf-8")
    pad_len = 16 - (len(raw) % 16)
    padded = raw + bytes([pad_len] * pad_len)
    key = f"shopee_vod_{biz:05d}".encode()
    enc = Cipher(algorithms.AES(key), modes.CBC(get_wangsu_iv())).encryptor()
    return base64.b64encode(enc.update(padded) + enc.finalize()).decode("ascii")


class ReplaySignerClient:
    """Deterministic local replay of `signature/03_sign_v3_api.md` (0 external calls)."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def sign_request(
        self,
        *,
        profile_name: str,
        url: str,
        body_b64: str = "",
    ) -> dict[str, Any]:
        self.calls.append({"profile_name": profile_name, "url": url, "body_len": len(body_b64)})
        return {
            "ok": True,
            "headers": {
                "x-sap-ri": "0123456789abcdef",
                "af-ac-enc-dat": "mock_dat_short",
                "af-ac-enc-sz-token": "mock_sz_short",
                "sfid": "mock_sfid_01",
                "a1b2c3d4": "dyn_hdr_1",
            },
            "device_id": "95352996d50ca3be",
            "device_model": "SM-S908U1",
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
        return {
            "ok": True,
            "profile_name": profile_name,
            "seed_id": str(seed_id),
            "hw_key": hw_key,
            "spc_f": spc_f,
        }


class ReplayShopeeEgress(EgressClient):
    """Wire-accurate replay of `video_upload/01..08` + `shop/01` with zero external traffic."""

    def __init__(
        self,
        *,
        post_create_mode: str = "ok",
        post_id: str = "X8JRRNZbCgATy6iLAQAAAA==",
    ) -> None:
        super().__init__()
        self.calls: list[dict[str, Any]] = []
        self.post_create_mode = post_create_mode
        self.post_id = post_id

    async def request(
        self,
        *,
        user_id: uuid.UUID,
        egress_mode: Any,
        method: str,
        url: str,
        headers: Any,
        body_bytes: bytes | None = None,
        tls_profile: Any = "okhttp4_h1",
        proxy_url: str | None = None,
        target_machine_id: str | None = None,
        follow_redirects: bool = False,
        timeout_sec: float = 25.0,
        max_response_bytes: int = 8 * 1024 * 1024,
    ) -> EgressResponse:
        parsed_body: Any = None
        if body_bytes:
            try:
                parsed_body = json.loads(body_bytes.decode("utf-8"))
            except Exception:
                parsed_body = f"<multipart:{len(body_bytes)}>"

        header_list = [(str(k), str(v)) for k, v in headers]
        self.calls.append(
            {
                "user_id": str(user_id),
                "egress_mode": str(egress_mode),
                "method": method,
                "url": url,
                "headers": header_list,
                "body": parsed_body,
                "tls_profile": str(tls_profile),
                "target_machine_id": target_machine_id,
                "follow_redirects": follow_redirects,
            }
        )

        if url.endswith("/api/v2/biz/text/precheck"):
            return EgressResponse(status_code=200, final_url=url, body_bytes=b'{"code":0,"msg":"Success","data":{}}')
        if url.endswith("/api/v2/post/content_check"):
            return EgressResponse(status_code=200, final_url=url, body_bytes=b'{"code":0,"msg":"Success","data":[]}')
        if url.endswith("/api/v2/biz/post/precheck"):
            return EgressResponse(
                status_code=200,
                final_url=url,
                body_bytes=b'{"code":0,"msg":"Success","data":{"can_post":true,"extra_context":"ctx_r1_ok"}}',
            )
        if "/api/v4/voucher_wallet/get_shop_vouchers_by_shopid" in url:
            vouchers = {
                "error": 0,
                "data": {
                    "voucher_list": [
                        {
                            "promotionid": 1544003679326208,
                            "voucher_code": "R1VIDVOUCHER",
                            "percentage_used": 15,
                            "end_time": int(datetime.now(UTC).timestamp()) + 86400,
                        }
                    ]
                },
            }
            return EgressResponse(status_code=200, final_url=url, body_bytes=json.dumps(vouchers).encode("utf-8"))
        if url.endswith("/uploadapi/api/v1/vod/preupload"):
            preupload = {
                "code": 0,
                "data": {
                    "vid": "vn-11110124-6vbjt-r1accept0001",
                    "services": [
                        {
                            "serviceid": "shopeeuss",
                            "access_key": _encrypt_vod_token("AKIA_R1_ACCEPT_USS"),
                            "secret_key": "SK_R1_ACCEPT_USS",
                            "bucket": "mms",
                            "uploaddomain": "https://up-sp-vn.vod.susercontent.com",
                            "slicesize": 1048576,
                            "urlformat": "https://down-sp-vn.vod.susercontent.com/api/v4/11110124/mms/{vid}.{extend}",
                        },
                        {
                            "serviceid": "wscloud",
                            "token": _encrypt_vod_token("WS_R1_ACCEPT_TOK"),
                            "uploaddomain": "https://up-ws-vn.vod.susercontent.com",
                        },
                    ],
                },
            }
            return EgressResponse(status_code=200, final_url=url, body_bytes=json.dumps(preupload).encode("utf-8"))
        if url.endswith("/uploadapi/api/v1/vod/reportupload"):
            return EgressResponse(status_code=200, final_url=url, body_bytes=b'{"code":0,"message":"success"}')
        if url.endswith("/api/v2/biz/file/image"):
            cover_resp = {
                "code": 0,
                "msg": "success",
                "data": [
                    {
                        "file_id": "vn-11134103-7ra0g-r1cover01",
                        "url": "https://down-vn.img.susercontent.com/file/vn-11134103-7ra0g-r1cover01",
                    }
                ],
            }
            return EgressResponse(status_code=200, final_url=url, body_bytes=json.dumps(cover_resp).encode("utf-8"))
        if url.endswith("/api/v2/biz/post/create"):
            if self.post_create_mode == "timeout":
                raise httpx.ReadTimeout("Simulated socket read timeout after PUBLISH_SENT")
            if self.post_create_mode == "http_502":
                return EgressResponse(status_code=502, final_url=url, body_bytes=b"Bad Gateway")
            create_resp = {"code": 0, "msg": "Success", "data": {"post_id": self.post_id}}
            return EgressResponse(status_code=200, final_url=url, body_bytes=json.dumps(create_resp).encode("utf-8"))

        raise AssertionError(f"Unexpected outbound URL in ReplayShopeeEgress: {url}")


class FakeDesktopTunnelHub(TunnelHub):
    """Records Desktop Companion RPC dispatches (`upload_cdn`, `extract_frame`) and optionally delays for heartbeat test."""

    def __init__(self, *, return_cover_in_cdn: bool = False, upload_delay_sec: float = 0.0) -> None:
        super().__init__()
        self.dispatches: list[dict[str, Any]] = []
        self.return_cover_in_cdn = return_cover_in_cdn
        self.upload_delay_sec = upload_delay_sec
        self.lease_extended: bool = False

    async def dispatch(
        self,
        *,
        user_id: str | uuid.UUID,
        action: str,
        payload: dict[str, Any],
        target_machine_id: str | None = None,
        timeout_sec: float | None = None,
        message_id: str | None = None,
    ) -> dict[str, Any]:
        self.dispatches.append(
            {
                "user_id": str(user_id),
                "action": action,
                "payload": dict(payload),
                "target_machine_id": target_machine_id,
                "timeout_sec": timeout_sec,
                "message_id": message_id,
            }
        )
        if action == "upload_cdn":
            if self.upload_delay_sec > 0:
                uid_uuid = uuid.UUID(str(user_id))
                factory = get_session_factory()
                async with factory() as hs, with_tenant_tx(hs, uid_uuid):
                    before_ts = (
                        await hs.execute(
                            select(PublishJob.lease_expires_at).where(
                                PublishJob.user_id == uid_uuid,
                                PublishJob.status == "RUNNING",
                            )
                        )
                    ).scalar_one_or_none()
                await asyncio.sleep(self.upload_delay_sec)
                async with factory() as hs2, with_tenant_tx(hs2, uid_uuid):
                    after_ts = (
                        await hs2.execute(
                            select(PublishJob.lease_expires_at).where(
                                PublishJob.user_id == uid_uuid,
                                PublishJob.status == "RUNNING",
                            )
                        )
                    ).scalar_one_or_none()
                if before_ts is not None and after_ts is not None and after_ts > before_ts:
                    self.lease_extended = True
            return {
                "serviceid": "shopeeuss",
                "video_url": payload.get("s3_video_url") or "",
                "cover_url": (
                    "https://down-vn.img.susercontent.com/file/vn-desktop-cover"
                    if self.return_cover_in_cdn
                    else ""
                ),
                "md5": "d41d8cd98f00b204e9800998ecf8427e",
                "file_size": 2_450_112,
                "duration_ms": 18_400,
                "width": 720,
                "height": 1280,
                "fps": 30,
                "vbitrate": 1_250_000,
                "abitrate": 128_000,
            }
        if action == "extract_frame":
            # Minimal valid JPEG SOI..EOI bytes
            tiny_jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
            return {"image_b64": base64.b64encode(tiny_jpeg).decode("ascii")}
        raise AssertionError(f"Unexpected Desktop RPC action: {action}")


class RecordingRealtimeHub(RealtimeHub):
    def __init__(self) -> None:
        super().__init__()
        self.events: list[dict[str, Any]] = []

    async def emit(self, user_id: str | uuid.UUID, event: str, data: dict[str, Any] | None = None) -> int:
        self.events.append({"user_id": str(user_id), "event": event, "data": dict(data or {})})
        return 1


async def _seed_shopee_account(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    name: str,
    spc_u: str,
    no_cart_policy: str = "inherit",
    can_attach_cart: bool = True,
    daily_quota: int | None = None,
    egress_mode: str = "pc_tunnel",
) -> ShopeeAccount:
    async with with_tenant_tx(session, user_id):
        acc = ShopeeAccount(
            user_id=user_id,
            name=name,
            spc_u=spc_u,
            username=f"shop_{spc_u[-4:]}",
            nickname=name,
            cookie_raw_enc=encrypt_secret(SAFE_MOCK_COOKIE),
            cookie_whitelist_enc=encrypt_secret(SAFE_MOCK_COOKIE),
            has_spc_st=True,
            cookie_status="LIVE",
            egress_mode=egress_mode,
            device_profile_name=f"s22u_prof_{spc_u[-4:]}",
            device_android_id="95352996d50ca3be",
            device_model="SM-S908U1",
            permissions_json={"can_post_video": True, "can_attach_cart": can_attach_cart},
            no_cart_policy=no_cart_policy,
            daily_quota=daily_quota,
            enabled=True,
        )
        session.add(acc)
        await session.flush()
        acc_id = acc.id
    await session.commit()
    async with with_tenant_tx(session, user_id):
        loaded = await session.get(ShopeeAccount, acc_id)
        assert loaded is not None
        return loaded


async def _seed_channel_videos_and_matches(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    handle: str = "kenh_review_r1",
    count: int = 8,
    machine_id: str = "pc-alpha-01",
) -> list[TiktokVideo]:
    created_videos: list[TiktokVideo] = []
    async with with_tenant_tx(session, user_id):
        ch = TiktokChannel(
            user_id=user_id,
            handle=handle,
            sec_uid=f"MS4wLjABAAAA_{handle}",
            display_name="Kênh Review R1",
            nickname="Review R1",
        )
        session.add(ch)
        await session.flush()

        for idx in range(count):
            vid_id = f"7439012345678901{idx:03d}"
            asset_id = f"asset_render_{idx:03d}"
            tv = TiktokVideo(
                user_id=user_id,
                channel_id=ch.id,
                video_id=vid_id,
                description=(
                    f"Đánh giá chi tiết nồi chiên không dầu siêu bền mẫu số {idx} "
                    "chống dính cực tốt bảo hành chính hãng toàn quốc giao nhanh 2h "
                    "xem ngay ưu đãi cực sốc hôm nay cho gia đình Việt Nam"
                ),
                duration_sec=18,
                local_status="MIXED",
                asset_id=f"asset_src_{idx:03d}",
                latest_render_asset_id=asset_id,
                mix_status="MIXED",
            )
            session.add(tv)
            session.add(
                MediaAsset(
                    user_id=user_id,
                    asset_id=asset_id,
                    kind="RENDER",
                    device_machine_id=machine_id,
                    byte_size=2_450_112,
                    md5="d41d8cd98f00b204e9800998ecf8427e",
                    duration_ms=18_400,
                    width=720,
                    height=1280,
                )
            )

            tp = TiktokProduct(
                user_id=user_id,
                product_id=f"1729500000000000{idx:03d}",
                title=f"Nồi chiên không dầu điện tử dung tích lớn 6L mẫu {idx} chính hãng",
            )
            sp = ShopeeProduct(
                user_id=user_id,
                external_id=f"294811223344:7439012345678999{idx:03d}",
                shop_id="294811223344",
                item_id=f"7439012345678999{idx:03d}",
                shop_name="Gia Dụng Chính Hãng Mall",
                is_mall=True,
                title=f"Nồi chiên không dầu 6L cảm ứng thông minh phiên bản cao cấp số {idx}",
                price_vnd=1_290_000,
                comm_rate=0.125,
                offer_link=f"https://s.shopee.vn/r1offer{idx:03d}",
                image_url="https://down-vn.img.susercontent.com/file/vn-prod-img",
            )
            session.add_all([tp, sp])
            await session.flush()

            session.add(
                TiktokVideoProduct(
                    user_id=user_id,
                    video_id=vid_id,
                    product_id=tp.product_id,
                )
            )
            session.add(
                ProductMatch(
                    user_id=user_id,
                    tiktok_product_id=tp.id,
                    shopee_product_id=sp.id,
                    confidence=0.95,
                    image_score=0.96,
                    text_score=0.93,
                    status="CONFIRMED",
                    source="hybrid",
                )
            )
            created_videos.append(tv)
        await session.flush()
    await session.commit()
    return created_videos


@pytest.mark.asyncio
async def test_all_16_publishing_endpoints_enforce_jwt_401(async_client: AsyncClient) -> None:
    """Every `/api/v3/publishing/*` endpoint must reject missing and invalid JWT with HTTP 401."""
    fake_id = str(uuid.uuid4())
    endpoints: list[tuple[str, str, dict[str, Any] | None]] = [
        ("GET", "/api/v3/publishing/overview", None),
        ("POST", "/api/v3/publishing/jobs", {"account_id": fake_id, "caption": "test"}),
        ("PATCH", f"/api/v3/publishing/jobs/{fake_id}/reschedule", {"scheduled_at": "2027-01-02T10:00:00+07:00"}),
        ("DELETE", f"/api/v3/publishing/jobs/{fake_id}", None),
        ("POST", f"/api/v3/publishing/jobs/{fake_id}/execute", None),
        ("POST", f"/api/v3/publishing/jobs/{fake_id}/outcome-review", {"decision": "FAILED"}),
        ("POST", "/api/v3/publishing/campaigns", {"name": "C1", "account_id": fake_id}),
        ("PATCH", f"/api/v3/publishing/campaigns/{fake_id}", {"name": "C2"}),
        ("DELETE", f"/api/v3/publishing/campaigns/{fake_id}", None),
        ("PATCH", f"/api/v3/publishing/campaigns/{fake_id}/toggle", {"enabled": False}),
        ("POST", f"/api/v3/publishing/campaigns/{fake_id}/schedule", {}),
        ("POST", "/api/v3/publishing/campaigns/schedule-all", {}),
        ("GET", "/api/v3/publishing/sheets/template", None),
        ("POST", "/api/v3/publishing/sheets/preview", {"google_sheet_url": "https://docs.google.com/spreadsheets/d/1/edit"}),
        ("POST", "/api/v3/publishing/sheets/import", {"google_sheet_url": "https://docs.google.com/spreadsheets/d/1/edit"}),
        ("POST", "/api/v3/publishing/sheets/export", {}),
    ]

    for method, path, body in endpoints:
        resp_no_auth = await async_client.request(method, path, json=body)
        assert resp_no_auth.status_code == 401, f"Expected 401 without token on {method} {path}, got {resp_no_auth.status_code}"

        resp_bad_auth = await async_client.request(
            method,
            path,
            json=body,
            headers={"Authorization": "Bearer invalid.forged.token"},
        )
        assert resp_bad_auth.status_code == 401, f"Expected 401 with bad JWT on {method} {path}, got {resp_bad_auth.status_code}"


def test_vod_crypto_s3_sigv4_and_strict_int64_wire_contracts() -> None:
    """Verify APK ROR32 VOD IV, AES-128-CBC decryption, SigV4 S3 signing, and float-free 64-bit IDs."""
    iv = get_wangsu_iv()
    assert len(iv) == 16
    assert iv == b"1234567887654321"

    enc_token = _encrypt_vod_token("AKIA_SHOPEE_VOD_TEST_KEY_12345")
    assert decrypt_vod_token(enc_token) == "AKIA_SHOPEE_VOD_TEST_KEY_12345"

    s3_hdrs = sign_shopeeuss_s3_headers(
        method="PUT",
        host="up-sp-vn.vod.susercontent.com",
        uri="/mms/vn-11110124-test.mp4",
        query_str="",
        payload=b"mp4-binary-slice",
        access_key="AKIA_TEST",
        secret_key="SECRET_TEST",
        content_type="video/mp4",
    )
    assert len(s3_hdrs["x-amz-date"]) == 16 and s3_hdrs["x-amz-date"].endswith("Z")
    assert s3_hdrs["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIA_TEST/")
    assert "SignedHeaders=host;x-amz-content-sha256;x-amz-date, Signature=" in s3_hdrs["Authorization"]

    # 19-digit IDs that would lose precision under IEEE-754 float64 (`int(float(...))`)
    exact_19_digit = "7439012345678901299"
    parsed_id = parse_strict_int64(exact_19_digit, "item_id")
    assert isinstance(parsed_id, int)
    assert str(parsed_id) == exact_19_digit

    with pytest.raises(ValueError):
        parse_strict_int64(7439012345678901299.0, "item_id")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        parse_strict_int64(True, "item_id")
    with pytest.raises(ValueError):
        parse_strict_int64("1.23e18", "item_id")


@pytest.mark.asyncio
async def test_tc_6_1_future_day_d_plus_1_quota_anti_delete_bypass_reschedule_and_clean_captions(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    """TC-6.1: Future-day D+1 quota, anti-delete-bypass on PUBLISHED, cancel SCHEDULED, reschedule, captions <=150."""
    user, token, _ = await create_verified_user(
        email="vip1_tc61@test.local",
        plan_code="vip1",
        plan_expires_at=datetime.now(UTC) + timedelta(days=30),
    )
    headers = {"Authorization": f"Bearer {token}"}

    acc1 = await _seed_shopee_account(db_session, user_id=user.id, name="Shop_VIP1_Acc1", spc_u="88001001")
    acc2 = await _seed_shopee_account(db_session, user_id=user.id, name="Shop_VIP1_Acc2", spc_u="88001002")
    videos = await _seed_channel_videos_and_matches(db_session, user_id=user.id, handle="review_giadung", count=8)

    today = vn_today()
    tomorrow = today + timedelta(days=1)
    day_after = today + timedelta(days=2)

    # 1. Create Campaign for Acc1 (3/day) and schedule for TOMORROW (D+1)
    camp1_resp = await async_client.post(
        "/api/v3/publishing/campaigns",
        headers=headers,
        json={
            "name": "Chiến dịch Gia Dụng Acc1",
            "account_id": str(acc1.id),
            "channel_handles": ["@review_giadung"],
            "daily_quota": 3,
            "start_time_hhmm": "08:30",
            "end_time_hhmm": "21:30",
            "jitter_minutes": 10,
            "caption_template": "{product_title} — {video_caption} {hashtags}",
            "auto_attach_product": True,
            "enabled": True,
            "auto_schedule_today": False,
        },
    )
    assert camp1_resp.status_code == 201, camp1_resp.text
    camp1_id = camp1_resp.json()["id"]

    sched1_resp = await async_client.post(
        f"/api/v3/publishing/campaigns/{camp1_id}/schedule",
        headers=headers,
        json={"target_date": tomorrow.isoformat()},
    )
    assert sched1_resp.status_code == 200, sched1_resp.text
    sched1_data = sched1_resp.json()
    assert sched1_data["created_count"] == 3
    assert sched1_data["target_date"] == tomorrow.isoformat()

    for job_item in sched1_data["jobs"]:
        cap = job_item["caption"]
        assert 0 < len(cap) <= 150, f"Caption exceeded 150 chars ({len(cap)}): {cap}"
        assert "{hashtags}" not in cap.lower()
        assert "{product_title}" not in cap.lower()
        assert "{video_caption}" not in cap.lower()
        assert job_item["target_date"] == tomorrow.isoformat()
        assert len(job_item["products"]) == 1
        assert isinstance(job_item["products"][0]["item_id"], str)
        assert isinstance(job_item["products"][0]["shop_id"], str)

    # Verify TODAY (D) has 0 quota used, while TOMORROW (D+1) has 3 reserved
    ov_today = await async_client.get(
        f"/api/v3/publishing/overview?target_date={today.isoformat()}",
        headers=headers,
    )
    assert ov_today.status_code == 200
    acc1_today = next(x for x in ov_today.json()["daily_quota_by_account"] if x["account_id"] == str(acc1.id))
    assert acc1_today["used_or_reserved"] == 0
    assert acc1_today["remaining"] == 5

    ov_tomorrow = await async_client.get(
        f"/api/v3/publishing/overview?target_date={tomorrow.isoformat()}",
        headers=headers,
    )
    assert ov_tomorrow.status_code == 200
    acc1_tmr = next(x for x in ov_tomorrow.json()["daily_quota_by_account"] if x["account_id"] == str(acc1.id))
    assert acc1_tmr["pending_count"] == 3
    assert acc1_tmr["used_or_reserved"] == 3
    assert acc1_tmr["remaining"] == 2

    # 2. Import 2 more jobs on D+1 via Excel (.xlsx) with idempotency keys -> fills Acc1 to 5/5 on D+1
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "LichDangVideo"
    ws.append(["tai_khoan", "nguon_video", "san_pham_shopee", "caption", "preset_mix", "thoi_gian_dang", "ghi_chu_key"])
    ws.append(
        [
            "Shop_VIP1_Acc1",
            videos[6].video_id,
            "294811223344:7439012345678999006",
            "Deal hời gia dụng ngày mai {hashtags}",
            "KHONG_MIX",
            f"{tomorrow.isoformat()} 14:00",
            "idem-xlsx-row-1",
        ]
    )
    ws.append(
        [
            "Shop_VIP1_Acc1",
            videos[7].video_id,
            "294811223344:7439012345678999007",
            "Săn sale cực đỉnh không thể bỏ lỡ #shopeevideo",
            "KHONG_MIX",
            f"{tomorrow.isoformat()} 16:30",
            "idem-xlsx-row-2",
        ]
    )
    xlsx_buf = io.BytesIO()
    wb.save(xlsx_buf)

    imp_resp = await async_client.post(
        "/api/v3/publishing/sheets/import",
        headers=headers,
        files={"file": ("schedule_d1.xlsx", xlsx_buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert imp_resp.status_code == 200, imp_resp.text
    imp_data = imp_resp.json()
    assert imp_data["created_count"] == 2
    for j_imp in imp_data["jobs"]:
        assert len(j_imp["caption"]) <= 150
        assert "{hashtags}" not in j_imp["caption"].lower()

    # Re-importing exact same .xlsx with same `ghi_chu_key` skips idempotently without error
    imp_dup = await async_client.post(
        "/api/v3/publishing/sheets/import",
        headers=headers,
        files={"file": ("schedule_d1.xlsx", xlsx_buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert imp_dup.status_code == 200
    assert imp_dup.json()["skipped_count"] == 2
    assert imp_dup.json()["created_count"] == 0

    # 3. 6th job on D+1 for Acc1 MUST fail with HTTP 429 PUBLISH_QUOTA_EXCEEDED
    sixth_resp = await async_client.post(
        "/api/v3/publishing/jobs",
        headers=headers,
        json={
            "account_id": str(acc1.id),
            "video_id": videos[5].video_id,
            "caption": "Bài thứ 6 vượt trần VIP1",
            "scheduled_at": f"{tomorrow.isoformat()}T19:00:00+07:00",
        },
    )
    assert sixth_resp.status_code == 429, sixth_resp.text
    err_6 = sixth_resp.json()["error"]
    assert err_6["code"] == "PUBLISH_QUOTA_EXCEEDED"
    assert err_6["details"]["account_id"] == str(acc1.id)
    assert err_6["details"]["target_date"] == tomorrow.isoformat()
    assert err_6["details"]["used"] == 5
    assert err_6["details"]["limit"] == 5
    assert tomorrow.isoformat() not in err_6["details"]["reset_at"] or "+07:00" in err_6["details"]["reset_at"]

    # 4. Anti-Delete-Bypass: Transition 2 of those 5 D+1 jobs to PUBLISHED (recording publish_count=2),
    # then DELETE one PUBLISHED job from history -> publish_count MUST remain 2 (2 + 3 pending = 5/5) -> 6th STILL 429!
    published_job_id = uuid.UUID(sched1_data["jobs"][0]["id"])
    second_pub_job_id = uuid.UUID(sched1_data["jobs"][1]["id"])
    remaining_scheduled_id = sched1_data["jobs"][2]["id"]

    async with with_tenant_tx(db_session, user.id):
        for jid in (published_job_id, second_pub_job_id):
            j_row = await db_session.get(PublishJob, jid)
            assert j_row is not None
            j_row.status = "PUBLISHED"
            j_row.published_post_id = f"post_{jid.hex[:8]}"
            j_row.executed_at = datetime.now(UTC)
    await db_session.commit()
    await quota_guard.record_publish_success(db_session, user.id, acc1.id, target_date=tomorrow)
    await quota_guard.record_publish_success(db_session, user.id, acc1.id, target_date=tomorrow)

    del_pub_resp = await async_client.delete(
        f"/api/v3/publishing/jobs/{published_job_id}",
        headers=headers,
    )
    assert del_pub_resp.status_code == 200
    assert del_pub_resp.json()["action"] == "DELETED"

    async with with_tenant_tx(db_session, user.id):
        uda_count = (
            await db_session.execute(
                select(UsageDailyAccount.publish_count).where(
                    UsageDailyAccount.user_id == user.id,
                    UsageDailyAccount.account_id == acc1.id,
                    UsageDailyAccount.usage_date == tomorrow,
                )
            )
        ).scalar_one()
    assert int(uda_count) == 2, "Deleting PUBLISHED history MUST NEVER decrement usage_daily_accounts.publish_count!"

    bypass_attempt = await async_client.post(
        "/api/v3/publishing/jobs",
        headers=headers,
        json={
            "account_id": str(acc1.id),
            "video_id": videos[5].video_id,
            "caption": "Thử lách quota bằng xóa lịch sử PUBLISHED",
            "scheduled_at": f"{tomorrow.isoformat()}T20:00:00+07:00",
        },
    )
    assert bypass_attempt.status_code == 429
    assert bypass_attempt.json()["error"]["code"] == "PUBLISH_QUOTA_EXCEEDED"
    assert bypass_attempt.json()["error"]["details"]["used"] == 5

    # 5. Rescheduling an existing SCHEDULED job on the same full day D+1 MUST NOT double-count itself
    resched_same_day = await async_client.patch(
        f"/api/v3/publishing/jobs/{remaining_scheduled_id}/reschedule",
        headers=headers,
        json={"scheduled_at": f"{tomorrow.isoformat()}T20:45:00+07:00"},
    )
    assert resched_same_day.status_code == 200, resched_same_day.text

    # Create a job on D+2 (with Idempotency-Key header) and verify rescheduling it into full D+1 returns 429
    d2_resp = await async_client.post(
        "/api/v3/publishing/jobs",
        headers={**headers, "Idempotency-Key": "idem-hdr-d2-01"},
        json={
            "account_id": str(acc1.id),
            "video_id": videos[5].video_id,
            "caption": "Bài đăng ngày D+2",
            "scheduled_at": f"{day_after.isoformat()}T10:00:00+07:00",
        },
    )
    assert d2_resp.status_code == 201
    d2_job_id = d2_resp.json()["id"]

    d2_dup_resp = await async_client.post(
        "/api/v3/publishing/jobs",
        headers={**headers, "Idempotency-Key": "idem-hdr-d2-01"},
        json={
            "account_id": str(acc1.id),
            "video_id": videos[5].video_id,
            "caption": "Bài đăng ngày D+2 trùng key",
            "scheduled_at": f"{day_after.isoformat()}T11:00:00+07:00",
        },
    )
    assert d2_dup_resp.json()["id"] == d2_job_id

    resched_into_full = await async_client.patch(
        f"/api/v3/publishing/jobs/{d2_job_id}/reschedule",
        headers=headers,
        json={"scheduled_at": f"{tomorrow.isoformat()}T21:00:00+07:00"},
    )
    assert resched_into_full.status_code == 429
    assert resched_into_full.json()["error"]["code"] == "PUBLISH_QUOTA_EXCEEDED"

    # 6. Cancelling 1 SCHEDULED job on D+1 immediately frees 1 slot -> rescheduling D+2 job into D+1 now succeeds!
    cancel_sched = await async_client.delete(
        f"/api/v3/publishing/jobs/{remaining_scheduled_id}",
        headers=headers,
    )
    assert cancel_sched.status_code == 200
    assert cancel_sched.json()["action"] == "CANCELLED"

    resched_after_cancel = await async_client.patch(
        f"/api/v3/publishing/jobs/{d2_job_id}/reschedule",
        headers=headers,
        json={"scheduled_at": f"{tomorrow.isoformat()}T21:00:00+07:00"},
    )
    assert resched_after_cancel.status_code == 200

    # 7. Account 2 on the same VIP1 workspace still schedules 5 jobs on D+1 independently via schedule-all
    camp2_resp = await async_client.post(
        "/api/v3/publishing/campaigns",
        headers=headers,
        json={
            "name": "Chiến dịch Gia Dụng Acc2",
            "account_id": str(acc2.id),
            "channel_handles": ["review_giadung"],
            "daily_quota": 5,
            "start_time_hhmm": "09:00",
            "end_time_hhmm": "21:00",
            "jitter_minutes": 5,
            "caption_template": "{product_title} {hashtags}",
            "auto_attach_product": True,
            "enabled": True,
            "auto_schedule_today": False,
        },
    )
    assert camp2_resp.status_code == 201

    sched_all_resp = await async_client.post(
        "/api/v3/publishing/campaigns/schedule-all",
        headers=headers,
        json={"target_date": tomorrow.isoformat()},
    )
    assert sched_all_resp.status_code == 200, sched_all_resp.text
    sched_all_data = sched_all_resp.json()
    acc2_res = next(r for r in sched_all_data["results"] if r["account_id"] == str(acc2.id))
    assert acc2_res["created_count"] == 5
    for j2 in acc2_res["jobs"]:
        assert len(j2["caption"]) <= 150
        assert "{hashtags}" not in j2["caption"].lower()


@pytest.mark.asyncio
async def test_tc_6_2_full_8_api_pipeline_worker_internal_rpc_lease_heartbeat_5_cart_and_post_without_cart(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    """TC-6.2: Full 8-API Mobile Executor (api + worker internal RPC), Lease Heartbeat, max-5 cart & no_cart_policy."""
    active_user, active_token, _ = await create_verified_user(
        email="vip2_worker_tc62@test.local",
        plan_code="vip2",
        plan_expires_at=datetime.now(UTC) + timedelta(days=30),
    )
    suspended_user, _, _ = await create_verified_user(
        email="suspended_tc62@test.local",
        plan_code="vip2",
        is_suspended=True,
    )

    acc_cart = await _seed_shopee_account(
        db_session,
        user_id=active_user.id,
        name="Shop_Cart_Max5",
        spc_u="88002001",
        no_cart_policy="block",
        can_attach_cart=True,
    )
    acc_nocart_allow = await _seed_shopee_account(
        db_session,
        user_id=active_user.id,
        name="Shop_NoCart_Allow",
        spc_u="88002002",
        no_cart_policy="post_without_cart",
        can_attach_cart=False,
    )
    acc_nocart_block = await _seed_shopee_account(
        db_session,
        user_id=active_user.id,
        name="Shop_NoCart_Block",
        spc_u="88002003",
        no_cart_policy="block",
        can_attach_cart=False,
    )
    susp_acc = await _seed_shopee_account(
        db_session,
        user_id=suspended_user.id,
        name="Shop_Suspended",
        spc_u="88002099",
        no_cart_policy="post_without_cart",
    )

    videos = await _seed_channel_videos_and_matches(
        db_session,
        user_id=active_user.id,
        handle="tech_review_r1",
        count=3,
        machine_id="pc-gaming-02",
    )
    susp_videos = await _seed_channel_videos_and_matches(
        db_session,
        user_id=suspended_user.id,
        handle="susp_chan",
        count=1,
        machine_id="pc-susp-01",
    )

    # Seed runnable job for suspended user (scheduled in the past) -> must be ignored by get_runnable_publish_jobs!
    past_dt = datetime.now(UTC) - timedelta(minutes=5)
    async with with_tenant_tx(db_session, suspended_user.id):
        susp_job = PublishJob(
            user_id=suspended_user.id,
            account_id=susp_acc.id,
            tiktok_video_id=susp_videos[0].video_id,
            local_asset_id=susp_videos[0].latest_render_asset_id,
            caption="Bài của user bị khóa",
            shopee_products_json=[],
            status="SCHEDULED",
            checkpoint="QUEUED",
            target_date=vn_today(),
            scheduled_at=past_dt,
        )
        db_session.add(susp_job)
        await db_session.flush()
        susp_job_id = susp_job.id
    await db_session.commit()

    # Seed runnable job for active_user with 7 products -> must truncate to max 5 products with strict 64-bit int IDs!
    seven_products = [
        {
            "item_id": f"743901234567890900{i}",
            "shop_id": "294811223344",
            "title": f"Tai nghe Bluetooth chống ồn chủ động mẫu {i}",
            "source_tab": 2,
        }
        for i in range(1, 8)
    ]
    async with with_tenant_tx(db_session, active_user.id):
        worker_job = PublishJob(
            user_id=active_user.id,
            account_id=acc_cart.id,
            tiktok_video_id=videos[0].video_id,
            local_asset_id=videos[0].latest_render_asset_id,
            caption="Review tai nghe cực chất #shopeevideo",
            shopee_products_json=seven_products,
            status="SCHEDULED",
            checkpoint="QUEUED",
            target_date=vn_today(),
            scheduled_at=past_dt,
        )
        db_session.add(worker_job)
        await db_session.flush()
        worker_job_id = worker_job.id
    await db_session.commit()

    # Verify `/internal/tunnel/dispatch` rejects missing/wrong X-Internal-Secret
    bad_internal = await async_client.post(
        "/internal/tunnel/dispatch",
        json={"user_id": str(active_user.id), "action": "probe", "payload": {}},
        headers={"X-Internal-Secret": "wrong-secret"},
    )
    assert bad_internal.status_code == 401

    # Wire real FastAPI `/internal/*` ASGI transport + FakeDesktopTunnelHub (with 0.14s upload delay)
    # and Lease Heartbeat interval = 0.04s so heartbeat actually fires and extends `lease_expires_at`!
    signer = ReplaySignerClient()
    egress = ReplayShopeeEgress()
    gateway = ShopeeGateway(egress_client=egress, signer_client=signer, quota_service=quota_guard)
    fake_tunnel = FakeDesktopTunnelHub(return_cover_in_cdn=False, upload_delay_sec=0.14)
    fake_realtime = RecordingRealtimeHub()
    app.state.tunnel_hub = fake_tunnel
    app.state.realtime_hub = fake_realtime

    settings = get_settings()
    proxy_client = TunnelProxyClient(
        base_url="http://testserver",
        internal_secret=settings.internal_secret,
        transport=ASGITransport(app=app),
        settings=settings,
    )
    worker_executor = PublishExecutor(
        execution_mode="worker",
        gateway=gateway,
        tunnel_proxy_client=proxy_client,
        quota_service=quota_guard,
        heartbeat_interval_sec=0.05,
        vod_settle_delay_sec=0.0,
        enable_shop_vouchers=True,
    )

    tick_summary = await run_publish_scheduler_tick(
        {
            "session_factory": get_session_factory(),
            "publish_executor": worker_executor,
        },
        max_rows=10,
    )
    assert tick_summary["picked"] == 1
    assert tick_summary["executed"] == 1
    assert tick_summary["published"] == 1
    assert tick_summary["failed"] == 0

    # Suspended user's job remained untouched in SCHEDULED!
    async with with_tenant_tx(db_session, suspended_user.id):
        susp_after = await db_session.get(PublishJob, susp_job_id)
        assert susp_after is not None
        assert susp_after.status == "SCHEDULED"

    # Active user's job completed all 8 steps -> PUBLISHED!
    headers = {"Authorization": f"Bearer {active_token}"}
    ov_resp = await async_client.get("/api/v3/publishing/overview", headers=headers)
    assert ov_resp.status_code == 200
    job_json = next(j for j in ov_resp.json()["jobs"] if j["id"] == str(worker_job_id))
    assert job_json["status"] == "PUBLISHED"
    assert job_json["published_post_id"] == "X8JRRNZbCgATy6iLAQAAAA=="
    assert job_json["published_post_url"] == "https://sv.shopee.vn/share-video/X8JRRNZbCgATy6iLAQAAAA=="
    # REST API keeps 64-bit IDs as strings!
    assert len(job_json["products"]) == 7  # stored original JSONB; wire payload truncated to 5
    assert isinstance(job_json["products"][0]["item_id"], str)

    # Verify Desktop RPC went through `/internal/tunnel/dispatch` to exact `pc-gaming-02` with decrypted VOD tokens!
    cdn_calls = [d for d in fake_tunnel.dispatches if d["action"] == "upload_cdn"]
    frame_calls = [d for d in fake_tunnel.dispatches if d["action"] == "extract_frame"]
    assert len(cdn_calls) == 1
    assert len(frame_calls) == 1
    assert cdn_calls[0]["target_machine_id"] == "pc-gaming-02"
    assert cdn_calls[0]["payload"]["access_key"] == "AKIA_R1_ACCEPT_USS"
    assert cdn_calls[0]["payload"]["wangsu_token"] == "WS_R1_ACCEPT_TOK"
    assert cdn_calls[0]["payload"]["local_asset_id"] == videos[0].latest_render_asset_id
    assert fake_tunnel.lease_extended is True, "Lease Heartbeat task MUST extend lease_expires_at in PG16 during upload_cdn!"

    # Verify Realtime progress events were emitted through `/internal/realtime/emit`!
    assert any(ev["event"] == "publish.progress" and ev["data"].get("status") == "PUBLISHED" for ev in fake_realtime.events)

    # Verify all 7 outbound Shopee HTTP calls (01, 02, 03, shop/01, 04, 06, 07, 08 = 8 HTTP calls!)
    called_urls = [c["url"] for c in egress.calls]
    assert any(u.endswith("/api/v2/biz/text/precheck") for u in called_urls)
    assert any(u.endswith("/api/v2/post/content_check") for u in called_urls)
    assert any(u.endswith("/api/v2/biz/post/precheck") for u in called_urls)
    assert any("/api/v4/voucher_wallet/get_shop_vouchers_by_shopid" in u for u in called_urls)
    assert any(u.endswith("/uploadapi/api/v1/vod/preupload") for u in called_urls)
    assert any(u.endswith("/uploadapi/api/v1/vod/reportupload") for u in called_urls)
    assert any(u.endswith("/api/v2/biz/file/image") for u in called_urls)
    assert called_urls[-1] == "https://sv.shopee.vn/api/v2/biz/post/create"

    post_create_call = egress.calls[-1]
    hdr_map = {k.lower(): v for k, v in post_create_call["headers"]}
    assert hdr_map.get("x-sap-type") == "Set-Cookie"
    assert "SPC_ST=tst1" in hdr_map.get("cookie", "")

    wire_content = post_create_call["body"]["content"]
    assert len(wire_content["products"]) == 5, "Cart products MUST be capped at max 5!"
    for idx_p, wp in enumerate(wire_content["products"], start=1):
        assert isinstance(wp["item_id"], int) and not isinstance(wp["item_id"], bool)
        assert wp["item_id"] == int(f"743901234567890900{idx_p}")
        assert isinstance(wp["shop_id"], int) and wp["shop_id"] == 294811223344
    assert len(wire_content["vouchers"]) == 1

    # Verify transitions audit trail in DB (`CLAIMED` -> ... -> `PUBLISH_SENT` -> `PUBLISHED`)
    async with with_tenant_tx(db_session, active_user.id):
        trans_rows = (
            await db_session.execute(
                select(PublishJobTransition)
                .where(PublishJobTransition.job_id == worker_job_id)
                .order_by(PublishJobTransition.id.asc())
            )
        ).scalars().all()
        checkpoints = [t.checkpoint for t in trans_rows]
        assert "CLAIMED" in checkpoints
        assert "UPLOAD_RECEIPTED" in checkpoints
        assert "PUBLISH_SENT" in checkpoints
        assert trans_rows[-1].to_status == "PUBLISHED"

        usage_row = (
            await db_session.execute(
                select(UsageDaily).where(
                    UsageDaily.user_id == active_user.id,
                    UsageDaily.usage_date == vn_today(),
                )
            )
        ).scalar_one()
        assert usage_row.shopee_requests_used == 8
        assert usage_row.publish_total_used == 1

    # Now test API mode `no_cart_policy = 'block'` vs `'post_without_cart'` via `POST /jobs/{id}/execute`
    api_executor = PublishExecutor(
        execution_mode="api",
        gateway=gateway,
        tunnel_hub=fake_tunnel,
        realtime_hub=fake_realtime,
        quota_service=quota_guard,
        vod_settle_delay_sec=0.0,
    )
    app.state.publish_executor = api_executor
    try:
        # Case A (AUD-013): `can_attach_cart=False` + `no_cart_policy = 'block'` when products requested -> FAILED (`NO_CART_BLOCKED`)
        cart_item_payload = [{"item_id": "7439012345678909001", "shop_id": "294811223344", "title": "SP giỏ hàng"}]
        block_job_resp = await async_client.post(
            "/api/v3/publishing/jobs",
            headers=headers,
            json={
                "account_id": str(acc_nocart_block.id),
                "video_id": videos[1].video_id,
                "caption": "Video gắn SP trên acc không có giỏ hàng bị chặn",
                "products": cart_item_payload,
            },
        )
        assert block_job_resp.status_code == 201
        exec_block = await async_client.post(
            f"/api/v3/publishing/jobs/{block_job_resp.json()['id']}/execute",
            headers=headers,
        )
        assert exec_block.status_code == 200
        assert exec_block.json()["ok"] is False
        assert exec_block.json()["job"]["status"] == "FAILED"
        assert exec_block.json()["job"]["error_code"] == "NO_CART_BLOCKED"

        # Case B: `can_attach_cart=False` + `no_cart_policy = 'post_without_cart'` -> PUBLISHED cleanly with stripped `products == []`!
        allow_job_resp = await async_client.post(
            "/api/v3/publishing/jobs",
            headers=headers,
            json={
                "account_id": str(acc_nocart_allow.id),
                "video_id": videos[2].video_id,
                "caption": "Video sạch đăng không kèm giỏ hàng #shopeevideo",
                "products": cart_item_payload,
            },
        )
        assert allow_job_resp.status_code == 201
        exec_allow = await async_client.post(
            f"/api/v3/publishing/jobs/{allow_job_resp.json()['id']}/execute",
            headers=headers,
        )
        assert exec_allow.status_code == 200, exec_allow.text
        assert exec_allow.json()["ok"] is True
        assert exec_allow.json()["job"]["status"] == "PUBLISHED"
        assert egress.calls[-1]["body"]["content"]["products"] == []
    finally:
        app.state.publish_executor = None


@pytest.mark.asyncio
async def test_tc_6_2_dry_run_plan_expires_at_runtime_and_outcome_unknown_recovery(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    """TC-6.2: `dry_run=true -> DRYRUN_OK`, runtime `plan_expires_at -> PLAN_EXPIRED`, `OUTCOME_UNKNOWN` & recovery."""
    user, token, _ = await create_verified_user(
        email="vip1_runtime_tc62@test.local",
        plan_code="vip1",
        plan_expires_at=datetime.now(UTC) + timedelta(days=5),
    )
    headers = {"Authorization": f"Bearer {token}"}

    acc1 = await _seed_shopee_account(
        db_session,
        user_id=user.id,
        name="Shop_Runtime_Acc1",
        spc_u="88003001",
        no_cart_policy="post_without_cart",
    )
    acc2 = await _seed_shopee_account(
        db_session,
        user_id=user.id,
        name="Shop_Runtime_Acc2",
        spc_u="88003002",
        no_cart_policy="post_without_cart",
    )
    videos = await _seed_channel_videos_and_matches(db_session, user_id=user.id, handle="runtime_chan", count=5)

    signer = ReplaySignerClient()
    egress = ReplayShopeeEgress(post_create_mode="ok")
    gateway = ShopeeGateway(egress_client=egress, signer_client=signer, quota_service=quota_guard)
    fake_tunnel = FakeDesktopTunnelHub(return_cover_in_cdn=True)
    fake_realtime = RecordingRealtimeHub()
    executor = PublishExecutor(
        execution_mode="api",
        gateway=gateway,
        tunnel_hub=fake_tunnel,
        realtime_hub=fake_realtime,
        quota_service=quota_guard,
        vod_settle_delay_sec=0.0,
    )
    app.state.publish_executor = executor
    try:
        # 1. `execute?dry_run=true` -> DRYRUN_OK, 0 upload_cdn/post_create calls, 0 publish_count increment!
        dry_job_resp = await async_client.post(
            "/api/v3/publishing/jobs",
            headers=headers,
            json={
                "account_id": str(acc1.id),
                "video_id": videos[0].video_id,
                "caption": "Kiểm tra dry run không tốn lượt đăng #shopeevideo",
            },
        )
        assert dry_job_resp.status_code == 201
        dry_job_id = dry_job_resp.json()["id"]

        dry_exec = await async_client.post(
            f"/api/v3/publishing/jobs/{dry_job_id}/execute?dry_run=true",
            headers=headers,
        )
        assert dry_exec.status_code == 200, dry_exec.text
        dry_data = dry_exec.json()
        assert dry_data["ok"] is True
        assert dry_data["dry_run"] is True
        assert dry_data["job"]["status"] == "DRYRUN_OK"
        assert dry_data["dry_run_payload"] is not None
        assert len(fake_tunnel.dispatches) == 0, "dry_run=true MUST NOT dispatch upload_cdn!"
        assert not any(c["url"].endswith("/biz/post/create") for c in egress.calls)

        async with with_tenant_tx(db_session, user.id):
            pub_cnt_after_dry = (
                await db_session.execute(
                    select(UsageDailyAccount.publish_count).where(
                        UsageDailyAccount.user_id == user.id,
                        UsageDailyAccount.account_id == acc1.id,
                        UsageDailyAccount.usage_date == vn_today(),
                    )
                )
            ).scalar_one_or_none() or 0
        assert int(pub_cnt_after_dry) == 0

        # 2. Schedule jobs on Acc2 and Acc1 while VIP1 is active, THEN expire `plan_expires_at < NOW()` before execute!
        acc2_job_resp = await async_client.post(
            "/api/v3/publishing/jobs",
            headers=headers,
            json={
                "account_id": str(acc2.id),
                "video_id": videos[1].video_id,
                "caption": "Bài hẹn trước trên Acc2 trước khi hết hạn VIP",
            },
        )
        assert acc2_job_resp.status_code == 201
        acc2_job_id = acc2_job_resp.json()["id"]

        acc1_third_job_resp = await async_client.post(
            "/api/v3/publishing/jobs",
            headers=headers,
            json={
                "account_id": str(acc1.id),
                "video_id": videos[2].video_id,
                "caption": "Bài thứ 3 trên Acc1 vượt trần gói Free",
            },
        )
        assert acc1_third_job_resp.status_code == 201
        acc1_third_job_id = acc1_third_job_resp.json()["id"]

        # Expire VIP1 and set Acc1 already at 2 published posts today (free plan ceiling = 2)
        db_user = await db_session.get(User, user.id)
        assert db_user is not None
        db_user.plan_expires_at = datetime.now(UTC) - timedelta(hours=1)
        await db_session.commit()
        await quota_guard.record_publish_success(db_session, user.id, acc1.id, target_date=vn_today())
        await quota_guard.record_publish_success(db_session, user.id, acc1.id, target_date=vn_today())

        exec_acc2_expired = await async_client.post(
            f"/api/v3/publishing/jobs/{acc2_job_id}/execute",
            headers=headers,
        )
        assert exec_acc2_expired.status_code == 200
        assert exec_acc2_expired.json()["ok"] is False
        assert exec_acc2_expired.json()["job"]["status"] == "FAILED"
        assert exec_acc2_expired.json()["job"]["error_code"] == "PLAN_EXPIRED"

        exec_acc1_cap = await async_client.post(
            f"/api/v3/publishing/jobs/{acc1_third_job_id}/execute",
            headers=headers,
        )
        assert exec_acc1_cap.status_code == 200
        assert exec_acc1_cap.json()["ok"] is False
        assert exec_acc1_cap.json()["job"]["status"] == "FAILED"
        assert exec_acc1_cap.json()["job"]["error_code"] == "PLAN_EXPIRED"

        # Restore VIP1 expiry to test OUTCOME_UNKNOWN + Stale Recovery + `/outcome-review`
        db_user = await db_session.get(User, user.id)
        assert db_user is not None
        db_user.plan_expires_at = datetime.now(UTC) + timedelta(days=10)
        await db_session.commit()

        # `/outcome-review` on a non-OUTCOME_UNKNOWN job MUST return 409 CONFLICT
        bad_review = await async_client.post(
            f"/api/v3/publishing/jobs/{dry_job_id}/outcome-review",
            headers=headers,
            json={"decision": "FAILED"},
        )
        assert bad_review.status_code == 409

        # Timeout during `biz/post/create` (after PUBLISH_SENT) -> OUTCOME_UNKNOWN
        egress.post_create_mode = "timeout"
        ambig_job_resp = await async_client.post(
            "/api/v3/publishing/jobs",
            headers=headers,
            json={
                "account_id": str(acc2.id),
                "video_id": videos[3].video_id,
                "caption": "Bài gặp lỗi timeout ngay sau PUBLISH_SENT",
            },
        )
        assert ambig_job_resp.status_code == 201
        ambig_job_id = ambig_job_resp.json()["id"]

        exec_ambig = await async_client.post(
            f"/api/v3/publishing/jobs/{ambig_job_id}/execute",
            headers=headers,
        )
        assert exec_ambig.status_code == 200
        assert exec_ambig.json()["ok"] is False
        assert exec_ambig.json()["job"]["status"] == "OUTCOME_UNKNOWN"
        assert exec_ambig.json()["job"]["checkpoint"] == "PUBLISH_SENT"

        # Manual outcome-review -> PUBLISHED increments usage_daily_accounts.publish_count!
        rev_pub = await async_client.post(
            f"/api/v3/publishing/jobs/{ambig_job_id}/outcome-review",
            headers=headers,
            json={
                "decision": "PUBLISHED",
                "published_post_id": "ManualPostId_998877",
                "note": "Đã kiểm tra trên app Shopee thấy bài đã lên",
            },
        )
        assert rev_pub.status_code == 200, rev_pub.text
        assert rev_pub.json()["status"] == "PUBLISHED"
        assert rev_pub.json()["published_post_id"] == "ManualPostId_998877"

        async with with_tenant_tx(db_session, user.id):
            acc2_pub_cnt = (
                await db_session.execute(
                    select(UsageDailyAccount.publish_count).where(
                        UsageDailyAccount.user_id == user.id,
                        UsageDailyAccount.account_id == acc2.id,
                        UsageDailyAccount.usage_date == vn_today(),
                    )
                )
            ).scalar_one()
        assert int(acc2_pub_cnt) == 1

        # Seed stale jobs in DB and verify `run_stale_recovery_tick` + `WorkerSettings` cron wiring:
        # 1) RUNNING + CLAIMED + expired lease -> RETRY_WAIT
        # 2) RUNNING + UPLOAD_RECEIPTED + expired lease -> OUTCOME_UNKNOWN (then reviewed as FAILED)
        # 3) PREPARING_MIX stale + RUNNING RenderJob stale -> FAILED
        expired_lease = datetime.now(UTC) - timedelta(minutes=2)
        stale_ts = datetime.now(UTC) - timedelta(minutes=45)
        async with with_tenant_tx(db_session, user.id):
            stale_claimed = PublishJob(
                user_id=user.id,
                account_id=acc1.id,
                tiktok_video_id=videos[3].video_id,
                local_asset_id=videos[3].latest_render_asset_id,
                caption="Stale CLAIMED",
                status="RUNNING",
                checkpoint="CLAIMED",
                attempt_count=1,
                lease_token=uuid.uuid4(),
                lease_expires_at=expired_lease,
                target_date=vn_today(),
            )
            stale_side_effect = PublishJob(
                user_id=user.id,
                account_id=acc2.id,
                tiktok_video_id=videos[4].video_id,
                local_asset_id=videos[4].latest_render_asset_id,
                caption="Stale UPLOAD_RECEIPTED",
                status="RUNNING",
                checkpoint="UPLOAD_RECEIPTED",
                attempt_count=1,
                lease_token=uuid.uuid4(),
                lease_expires_at=expired_lease,
                target_date=vn_today(),
            )
            stale_prep_mix = PublishJob(
                user_id=user.id,
                account_id=acc1.id,
                tiktok_video_id=videos[4].video_id,
                local_asset_id=videos[4].latest_render_asset_id,
                caption="Stale PREPARING_MIX",
                status="PREPARING_MIX",
                checkpoint="MIXING",
                target_date=vn_today(),
                updated_at=stale_ts,
            )
            stale_render = RenderJob(
                user_id=user.id,
                video_id=videos[4].video_id,
                device_machine_id="pc-alpha-01",
                status="RUNNING",
                updated_at=stale_ts,
            )
            db_session.add_all([stale_claimed, stale_side_effect, stale_prep_mix, stale_render])
            await db_session.flush()
            id_claimed = stale_claimed.id
            id_side = stale_side_effect.id
            id_prep = stale_prep_mix.id
            id_render = stale_render.id
        await db_session.commit()

        rec_summary = await run_stale_recovery_tick(
            {"session_factory": get_session_factory()},
            publish_stale_minutes=15,
            background_stale_minutes=30,
        )
        assert rec_summary["publish_recovered"] == 2
        assert rec_summary["preparing_mix_recovered"] == 1
        assert rec_summary["render_recovered"] == 1

        db_session.expire_all()
        async with with_tenant_tx(db_session, user.id):
            c_row = await db_session.get(PublishJob, id_claimed)
            s_row = await db_session.get(PublishJob, id_side)
            p_row = await db_session.get(PublishJob, id_prep)
            r_row = await db_session.get(RenderJob, id_render)
            assert c_row is not None and c_row.status == "RETRY_WAIT"
            assert s_row is not None and s_row.status == "OUTCOME_UNKNOWN"
            assert p_row is not None and p_row.status == "FAILED" and p_row.error_code == "PREPARE_INTERRUPTED"
            assert r_row is not None and r_row.status == "FAILED"

        # Review `id_side` as FAILED -> stays at publish_count == 1
        rev_fail = await async_client.post(
            f"/api/v3/publishing/jobs/{id_side}/outcome-review",
            headers=headers,
            json={"decision": "FAILED", "note": "Chưa xuất hiện bài trên Shopee"},
        )
        assert rev_fail.status_code == 200
        assert rev_fail.json()["status"] == "FAILED"
        assert rev_fail.json()["error_code"] == "OUTCOME_REVIEW_FAILED"

        cron_names = {getattr(cj.coroutine, "__name__", "") for cj in WorkerSettings.cron_jobs}
        assert "run_publish_scheduler_tick" in cron_names
        assert "run_stale_recovery_tick" in cron_names
        assert "run_cleanup_expired_records" in cron_names
    finally:
        app.state.publish_executor = None


@pytest.mark.asyncio
async def test_tc_6_3_excel_template_preview_import_export_ssrf_guard_and_rls_isolation(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TC-6.3: `.xlsx` template/preview/import/export, Google Sheets SSRF blocks, and PG16 FORCE RLS isolation."""
    # Verify DB session actually connects as `svs_app` with `rolbypassrls == False`
    role_row = (
        await db_session.execute(
            text("SELECT current_user AS usr, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        )
    ).mappings().one()
    assert role_row["usr"] == "svs_app"
    assert role_row["rolsuper"] is False
    assert role_row["rolbypassrls"] is False

    user_a, token_a, _ = await create_verified_user(
        email="tenant_a_tc63@test.local",
        plan_code="vip2",
        plan_expires_at=datetime.now(UTC) + timedelta(days=30),
    )
    user_b, token_b, _ = await create_verified_user(
        email="tenant_b_tc63@test.local",
        plan_code="vip2",
        plan_expires_at=datetime.now(UTC) + timedelta(days=30),
    )
    hdr_a = {"Authorization": f"Bearer {token_a}"}
    hdr_b = {"Authorization": f"Bearer {token_b}"}

    acc_a = await _seed_shopee_account(db_session, user_id=user_a.id, name="Shop_Tenant_A", spc_u="88004001")
    await _seed_shopee_account(db_session, user_id=user_b.id, name="Shop_Tenant_B", spc_u="88004002")
    vids_a = await _seed_channel_videos_and_matches(db_session, user_id=user_a.id, handle="chan_a", count=2)

    async with with_tenant_tx(db_session, user_a.id):
        db_session.add(MixPreset(user_id=user_a.id, name="Preset_Sach_A", params_json={"speed": 1.02}))
    await db_session.commit()

    # 1. Template download (.xlsx)
    tpl_resp = await async_client.get("/api/v3/publishing/sheets/template", headers=hdr_a)
    assert tpl_resp.status_code == 200
    wb_tpl = load_workbook(io.BytesIO(tpl_resp.content))
    assert "LichDangVideo" in wb_tpl.sheetnames
    assert "HuongDan_DanhMuc" in wb_tpl.sheetnames
    assert wb_tpl["HuongDan_DanhMuc"]["A2"].value == "Shop_Tenant_A"
    wb_tpl.close()

    # 2. Preview mixed valid + invalid `.xlsx` rows (verifying exact error_rows & 64-bit string ID preservation)
    tomorrow = vn_today() + timedelta(days=1)
    wb_in = Workbook()
    ws_in = wb_in.active
    assert ws_in is not None
    ws_in.title = "LichDangVideo"
    ws_in.append(["tai_khoan", "nguon_video", "san_pham_shopee", "caption", "preset_mix", "thoi_gian_dang", "ghi_chu_key"])
    # Row 2: Valid with 19-digit IDs
    ws_in.append(
        [
            "Shop_Tenant_A",
            vids_a[0].video_id,
            "294811223344:7439012345678901299",
            "Caption chuẩn dòng 2 #shopeevideo",
            "Preset_Sach_A",
            f"{tomorrow.isoformat()} 10:15",
            "r1-tc63-valid-1",
        ]
    )
    # Row 3: Error (unknown Shopee account)
    ws_in.append(
        [
            "Shop_Khong_Ton_Tai",
            vids_a[1].video_id,
            "294811223344:7439012345678901299",
            "Lỗi tên shop",
            "KHONG_MIX",
            "NGAY",
            "r1-tc63-err-1",
        ]
    )
    # Row 4: Error (invalid datetime + invalid product ref)
    ws_in.append(
        [
            "Shop_Tenant_A",
            vids_a[1].video_id,
            "not-a-valid-product-id",
            "Lỗi định dạng giờ và SP",
            "KHONG_MIX",
            "99/99/2099 99:99",
            "r1-tc63-err-2",
        ]
    )
    in_buf = io.BytesIO()
    wb_in.save(in_buf)

    prev_resp = await async_client.post(
        "/api/v3/publishing/sheets/preview",
        headers=hdr_a,
        files={"file": ("mixed.xlsx", in_buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert prev_resp.status_code == 200, prev_resp.text
    prev_data = prev_resp.json()
    assert prev_data["total_rows"] == 3
    assert prev_data["valid_rows"] == 1
    assert prev_data["error_rows"] == 2
    assert prev_data["rows"][0]["item_id"] == "7439012345678901299"
    assert prev_data["rows"][0]["shop_id"] == "294811223344"

    # Import mixed sheet -> creates 1 valid job, reports 2 error rows
    imp_resp = await async_client.post(
        "/api/v3/publishing/sheets/import",
        headers=hdr_a,
        files={"file": ("mixed.xlsx", in_buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert imp_resp.status_code == 200
    assert imp_resp.json()["created_count"] == 1
    assert imp_resp.json()["error_count"] == 2
    job_a_id = imp_resp.json()["jobs"][0]["id"]

    # Export `.xlsx` and verify 19-digit IDs remain exact text strings (`@`)
    exp_resp = await async_client.post("/api/v3/publishing/sheets/export", headers=hdr_a, json={})
    assert exp_resp.status_code == 200
    wb_exp = load_workbook(io.BytesIO(exp_resp.content))
    ws_exp = wb_exp["LichDangVideo"]
    assert ws_exp["C2"].value == "294811223344:7439012345678901299"
    assert ws_exp["C2"].number_format == "@"
    wb_exp.close()

    # 3. Google Sheets SSRF Guard: block loopback, AWS/Cloud IMDS, non-Google domains, and private redirect hops!
    blocked_urls = [
        "http://127.0.0.1:8000/spreadsheets/d/12345/edit",
        "https://127.0.0.1/spreadsheets/d/12345/edit",
        "http://169.254.169.254/latest/meta-data/",
        "https://169.254.169.254/spreadsheets/d/12345/edit",
        "https://localhost/spreadsheets/d/12345/edit",
        "https://evil-attacker.example.com/spreadsheets/d/12345/edit",
        "https://docs.google.com/document/d/12345/edit",
    ]
    for bad_url in blocked_urls:
        ssrf_resp = await async_client.post(
            "/api/v3/publishing/sheets/preview",
            headers=hdr_a,
            json={"google_sheet_url": bad_url},
        )
        assert ssrf_resp.status_code == 400, f"SSRF URL must be blocked with 400: {bad_url} -> {ssrf_resp.status_code}"
        assert ssrf_resp.json()["error"]["details"]["ssrf_blocked"] is True

    # Test per-hop redirect SSRF block + valid mocked Google Sheets CSV fetch (0 external DNS/HTTP)
    real_getaddrinfo = socket.getaddrinfo

    def _mock_google_dns(host: str, port: Any, *args: Any, **kwargs: Any) -> Any:
        if host in {"docs.google.com", "doc-04-8s-sheets.googleusercontent.com"}:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.199.78", int(port or 443)))]
        return real_getaddrinfo(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", _mock_google_dns)

    def _ssrf_redirect_handler(request: httpx.Request) -> httpx.Response:
        if "redirect_evil" in str(request.url):
            return httpx.Response(302, headers={"Location": "https://169.254.169.254/latest/meta-data/"})
        if request.url.host == "docs.google.com":
            return httpx.Response(
                302,
                headers={"Location": "https://doc-04-8s-sheets.googleusercontent.com/pub/csv_ok"},
            )
        csv_text = (
            "tai_khoan,nguon_video,san_pham_shopee,caption,preset_mix,thoi_gian_dang,ghi_chu_key\n"
            f"Shop_Tenant_A,{vids_a[1].video_id},294811223344:7439012345678901299,Caption tu Google Sheets,KHONG_MIX,NGAY,gsheet-01\n"
        )
        return httpx.Response(200, content=csv_text.encode("utf-8"), headers={"Content-Type": "text/csv"})

    app.state.sheets_http_transport = httpx.MockTransport(_ssrf_redirect_handler)
    try:
        redir_ssrf = await async_client.post(
            "/api/v3/publishing/sheets/preview",
            headers=hdr_a,
            json={"google_sheet_url": "https://docs.google.com/spreadsheets/d/redirect_evil/edit"},
        )
        assert redir_ssrf.status_code == 400
        assert redir_ssrf.json()["error"]["details"]["ssrf_blocked"] is True

        ok_gsheet = await async_client.post(
            "/api/v3/publishing/sheets/preview",
            headers=hdr_a,
            json={"google_sheet_url": "https://docs.google.com/spreadsheets/d/validSheetId123/edit#gid=0"},
        )
        assert ok_gsheet.status_code == 200, ok_gsheet.text
        assert ok_gsheet.json()["source_type"] == "google_sheets"
        assert ok_gsheet.json()["valid_rows"] == 1
    finally:
        app.state.sheets_http_transport = None

    # 4. Two-Tenant FORCE RLS Isolation: Tenant B CANNOT see, reschedule, execute, review, delete, or export Tenant A's records
    camp_a_resp = await async_client.post(
        "/api/v3/publishing/campaigns",
        headers=hdr_a,
        json={"name": "Private Campaign A", "account_id": str(acc_a.id)},
    )
    assert camp_a_resp.status_code == 201
    camp_a_id = camp_a_resp.json()["id"]

    ov_b = await async_client.get("/api/v3/publishing/overview", headers=hdr_b)
    assert ov_b.status_code == 200
    assert ov_b.json()["jobs"] == []
    assert ov_b.json()["campaigns"] == []

    assert (await async_client.delete(f"/api/v3/publishing/jobs/{job_a_id}", headers=hdr_b)).status_code == 404
    assert (
        await async_client.patch(
            f"/api/v3/publishing/jobs/{job_a_id}/reschedule",
            headers=hdr_b,
            json={"scheduled_at": f"{tomorrow.isoformat()}T15:00:00+07:00"},
        )
    ).status_code == 404
    assert (await async_client.post(f"/api/v3/publishing/jobs/{job_a_id}/execute", headers=hdr_b)).status_code == 404
    assert (
        await async_client.post(
            f"/api/v3/publishing/jobs/{job_a_id}/outcome-review",
            headers=hdr_b,
            json={"decision": "FAILED"},
        )
    ).status_code == 404
    assert (await async_client.delete(f"/api/v3/publishing/campaigns/{camp_a_id}", headers=hdr_b)).status_code == 404

    # Direct SQL query under Tenant B's `with_tenant_tx` returns 0 rows for Tenant A's `publish_jobs` & `publish_campaigns`
    async with with_tenant_tx(db_session, user_b.id):
        b_jobs = (await db_session.execute(select(PublishJob))).scalars().all()
        b_camps = (await db_session.execute(select(PublishCampaign))).scalars().all()
        assert b_jobs == []
        assert b_camps == []
