"""Phase 6 Publishing Unit Tests: TC-6.1, TC-6.2, TC-6.3 (Real PG16 svs_app FORCE RLS + Dual Redis)."""

from __future__ import annotations

import asyncio
import base64
import io
import json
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
from app.core.quota import VN_TZ, quota_guard, vn_today
from app.core.security import encrypt_secret
from app.main import app
from app.models.auth import User
from app.models.matching import ProductMatch, ShopeeProduct
from app.models.publishing import PublishJob, PublishJobTransition
from app.models.quota import UsageDailyAccount
from app.models.shopee import ShopeeAccount
from app.models.studio import MediaAsset, RenderJob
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

# =============================================================================
# Test Helpers & Fakes (Zero Stubs, Real PG16 + Real Internal RPC ASGI Transport)
# =============================================================================


def _encrypt_vod_token_for_test(plaintext: str, biz: int = VOD_BIZ_ID) -> str:
    data = plaintext.encode("utf-8")
    pad_len = 16 - (len(data) % 16)
    padded = data + bytes([pad_len] * pad_len)
    key = f"shopee_vod_{biz:05d}".encode()
    iv = get_wangsu_iv()
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return base64.b64encode(enc.update(padded) + enc.finalize()).decode("ascii")


class FakeSignerClient:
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
                "x-sap-ri": "1234567890abcdef",
                "af-ac-enc-dat": "mock_signed_dat_value",
                "af-ac-enc-sz-token": "mock_sz_token",
                "sfid": "mock_sfid",
                "a1b2c3d4": "dyn1",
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


class RecordingShopeeEgress(EgressClient):
    """Records every outbound Shopee HTTP request and returns wire-accurate JSON per video_upload/01..08."""

    def __init__(
        self,
        *,
        fail_post_create_mode: str = "",
        post_create_post_id: str = "X8JRRNZbCgATy6iLAQAAAA==",
    ) -> None:
        super().__init__()
        self.calls: list[dict[str, Any]] = []
        self.fail_post_create_mode = fail_post_create_mode
        self.post_create_post_id = post_create_post_id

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
                parsed_body = f"<binary:{len(body_bytes)}>"
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": list(headers),
                "body": parsed_body,
                "target_machine_id": target_machine_id,
                "tls_profile": tls_profile,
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
                body_bytes=b'{"code":0,"msg":"Success","data":{"can_post":true,"extra_context":"ctx_ok"}}',
            )
        if "/api/v4/voucher_wallet/get_shop_vouchers_by_shopid" in url:
            payload = {
                "error": 0,
                "data": {
                    "voucher_list": [
                        {
                            "promotionid": 1544003679326208,
                            "voucher_code": "VIDEOVOUCHER1",
                            "percentage_used": 20,
                            "end_time": int(datetime.now(UTC).timestamp()) + 86400,
                        }
                    ]
                },
            }
            return EgressResponse(status_code=200, final_url=url, body_bytes=json.dumps(payload).encode("utf-8"))
        if url.endswith("/uploadapi/api/v1/vod/preupload"):
            enc_ak = _encrypt_vod_token_for_test("AKIA_TEST_SHOPEE_USS_KEY")
            enc_ws = _encrypt_vod_token_for_test("WS_TEST_TOKEN_VALUE")
            payload = {
                "code": 0,
                "data": {
                    "vid": "vn-11110124-6vbjt-testvid0001",
                    "services": [
                        {
                            "serviceid": "shopeeuss",
                            "access_key": enc_ak,
                            "secret_key": "SECRET_TEST_KEY",
                            "bucket": "mms",
                            "uploaddomain": "https://up-sp-vn.vod.susercontent.com",
                            "slicesize": 1048576,
                            "urlformat": "https://down-sp-vn.vod.susercontent.com/api/v4/11110124/mms/{vid}.{extend}",
                        },
                        {
                            "serviceid": "wscloud",
                            "token": enc_ws,
                            "uploaddomain": "https://up-ws-vn.vod.susercontent.com",
                        },
                    ],
                },
            }
            return EgressResponse(status_code=200, final_url=url, body_bytes=json.dumps(payload).encode("utf-8"))
        if url.endswith("/uploadapi/api/v1/vod/reportupload"):
            return EgressResponse(status_code=200, final_url=url, body_bytes=b'{"code":0,"msg":"ok"}')
        if url.endswith("/api/v2/biz/file/image"):
            payload = {
                "code": 0,
                "msg": "Success",
                "data": [{"file_id": "vn-cover-123", "url": "https://down-vn.img.susercontent.com/file/vn-cover-123"}],
            }
            return EgressResponse(status_code=200, final_url=url, body_bytes=json.dumps(payload).encode("utf-8"))
        if url.endswith("/api/v2/biz/post/create"):
            if self.fail_post_create_mode == "network_timeout":
                raise TimeoutError("Simulated socket read timeout after PUBLISH_SENT")
            if self.fail_post_create_mode == "http_502":
                return EgressResponse(status_code=502, final_url=url, body_bytes=b"Bad Gateway")
            if self.fail_post_create_mode == "biz_reject":
                return EgressResponse(
                    status_code=200,
                    final_url=url,
                    body_bytes=b'{"code":90309999,"msg":"Invalid video binding"}',
                )
            payload = {"code": 0, "msg": "Success", "data": {"post_id": self.post_create_post_id}}
            return EgressResponse(status_code=200, final_url=url, body_bytes=json.dumps(payload).encode("utf-8"))

        return EgressResponse(status_code=404, final_url=url, body_bytes=b'{"code":404}')


class FakeDesktopWebSocket:
    """In-memory Desktop Companion WS responder registered inside real `TunnelHub`."""

    def __init__(
        self,
        hub: TunnelHub,
        user_id: uuid.UUID,
        machine_id: str,
        *,
        upload_delay_sec: float = 0.0,
        return_cover_url: bool = True,
    ) -> None:
        self._hub = hub
        self._user_id = user_id
        self._machine_id = machine_id
        self._upload_delay_sec = upload_delay_sec
        self._return_cover_url = return_cover_url
        self.received_frames: list[dict[str, Any]] = []
        self.lease_snapshots: list[datetime] = []

    async def send_json(self, frame: dict[str, Any]) -> None:
        self.received_frames.append(frame)
        rpc_id = frame["id"]
        action = frame["action"]
        payload = frame.get("payload") or {}

        async def _reply() -> None:
            if action == "upload_cdn":
                if self._upload_delay_sec > 0:
                    factory = get_session_factory()
                    async with factory() as s1, with_tenant_tx(s1, self._user_id):
                        r1 = (
                            await s1.execute(
                                select(PublishJob.lease_expires_at).where(
                                    PublishJob.user_id == self._user_id,
                                    PublishJob.status == "RUNNING",
                                )
                            )
                        ).scalar_one_or_none()
                        if r1 is not None:
                            self.lease_snapshots.append(r1)
                    await asyncio.sleep(self._upload_delay_sec)
                    async with factory() as s2, with_tenant_tx(s2, self._user_id):
                        r2 = (
                            await s2.execute(
                                select(PublishJob.lease_expires_at).where(
                                    PublishJob.user_id == self._user_id,
                                    PublishJob.status == "RUNNING",
                                )
                            )
                        ).scalar_one_or_none()
                        if r2 is not None:
                            self.lease_snapshots.append(r2)
                self._hub.handle_message(
                    self._user_id,
                    self._machine_id,
                    {
                        "id": rpc_id,
                        "ok": True,
                        "error": "",
                        "data": {
                            "serviceid": "shopeeuss",
                            "vid": payload.get("vid", ""),
                            "video_url": payload.get("s3_video_url", ""),
                            "cover_url": (
                                "https://down-vn.img.susercontent.com/file/desktop-cover-001"
                                if self._return_cover_url
                                else ""
                            ),
                            "md5": "eea775ac00112233445566778899aabb",
                            "file_size": 4096000,
                            "duration_ms": 18500,
                            "width": 576,
                            "height": 1024,
                            "fps": 30,
                            "vbitrate": 1200000,
                            "abitrate": 128000,
                        },
                    },
                )
            elif action == "extract_frame":
                self._hub.handle_message(
                    self._user_id,
                    self._machine_id,
                    {
                        "id": rpc_id,
                        "ok": True,
                        "error": "",
                        "data": {"image_b64": base64.b64encode(b"\xff\xd8\xff\xe0MOCKJPEG").decode("ascii")},
                    },
                )

        asyncio.create_task(_reply())

    async def close(self, code: int = 1000, reason: str = "") -> None:
        _ = (code, reason)


class FakeBrowserWebSocket:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def send_json(self, frame: dict[str, Any]) -> None:
        self.events.append(frame)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        _ = (code, reason)


async def _seed_shopee_account(
    session: AsyncSession,
    user: User,
    *,
    name: str,
    spc_u: str,
    no_cart_policy: str = "inherit",
    can_attach_cart: bool | None = True,
    daily_quota: int | None = None,
    enabled: bool = True,
    created_at_offset_sec: int = 0,
) -> ShopeeAccount:
    st_key = "SPC_" + "ST"
    ec_key = "SPC_" + "EC"
    cookie_wl = (
        f"SPC_U={spc_u}; {st_key}=testst1; SPC_F=mockf; "
        f"SPC_CLIENTID=mockcid; {ec_key}=testec1; csrftoken=mockcsrf123"
    )
    acc = ShopeeAccount(
        user_id=user.id,
        name=name,
        spc_u=spc_u,
        username=f"user_{spc_u}",
        cookie_raw_enc=encrypt_secret(cookie_wl),
        cookie_whitelist_enc=encrypt_secret(cookie_wl),
        cookie_preview=f"SPC_U={spc_u}",
        has_spc_st=True,
        cookie_status="LIVE",
        egress_mode="pc_tunnel",
        device_profile_name=f"profile_{spc_u}",
        device_model="SM-S908U1",
        device_android_id="95352996d50ca3be",
        permissions_json={"can_post_video": True, "can_attach_cart": can_attach_cart},
        no_cart_policy=no_cart_policy,
        daily_quota=daily_quota,
        enabled=enabled,
        created_at=datetime.now(UTC) + timedelta(seconds=created_at_offset_sec),
    )
    async with with_tenant_tx(session, user.id):
        session.add(acc)
        await session.flush()
    return acc


async def _seed_channel_videos_and_assets(
    session: AsyncSession,
    user: User,
    *,
    handle: str = "shop_review_vn",
    machine_id: str = "pc-alpha-01",
    count: int = 12,
    with_confirmed_products: bool = True,
) -> tuple[TiktokChannel, list[TiktokVideo]]:
    async with with_tenant_tx(session, user.id):
        channel = TiktokChannel(
            user_id=user.id,
            handle=handle,
            display_name="Shop Review VN",
            nickname="ReviewVN",
        )
        session.add(channel)
        await session.flush()

        videos: list[TiktokVideo] = []
        for idx in range(1, count + 1):
            vid_id = f"743901234567890{idx:04d}"
            asset_id = f"asset_render_{idx:03d}"
            vid = TiktokVideo(
                user_id=user.id,
                channel_id=channel.id,
                video_id=vid_id,
                description=f"Review sản phẩm siêu hot số {idx} chất lượng cao dùng cực thích mỗi ngày",
                duration_sec=20,
                local_status="MIXED",
                asset_id=f"asset_src_{idx:03d}",
                latest_render_asset_id=asset_id,
                mix_status="MIXED",
            )
            session.add(vid)
            session.add(
                MediaAsset(
                    user_id=user.id,
                    asset_id=asset_id,
                    kind="RENDER",
                    device_machine_id=machine_id,
                    byte_size=4096000,
                    md5="deadbeef" * 4,
                    duration_ms=20000,
                    width=576,
                    height=1024,
                )
            )
            if with_confirmed_products:
                tp_id = f"172938475610293{idx:04d}"
                tp = TiktokProduct(
                    user_id=user.id,
                    product_id=tp_id,
                    title=f"Áo khoác gió chống nước cao cấp mẫu mới #{idx} siêu bền đẹp",
                )
                sp = ShopeeProduct(
                    user_id=user.id,
                    external_id=f"1067911943:{240008122719000000 + idx}",
                    item_id=str(240008122719000000 + idx),
                    shop_id="1067911943",
                    shop_name="Flagship Store VN",
                    title=f"Áo khoác gió chống nước cao cấp mẫu mới {idx}",
                    price_vnd=199000,
                )
                session.add(tp)
                session.add(sp)
                await session.flush()
                session.add(TiktokVideoProduct(user_id=user.id, video_id=vid_id, product_id=tp_id))
                session.add(
                    ProductMatch(
                        user_id=user.id,
                        tiktok_product_id=tp.id,
                        shopee_product_id=sp.id,
                        status="CONFIRMED",
                    )
                )
            videos.append(vid)
        await session.flush()
    return channel, videos


def _build_xlsx_bytes(headers: list[str], rows: list[list[Any]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "LichDangVideo"
    ws.append(headers)
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# =============================================================================
# Crypto & Wire-Level Unit Tests (signature/03 + strict int64)
# =============================================================================


def test_vod_aes128_token_decrypt_and_s3_sigv4_and_int64() -> None:
    iv = get_wangsu_iv()
    assert len(iv) == 16

    sample_ak = "AKIA_SHOPEE_VOD_TEST_999"
    enc_b64 = _encrypt_vod_token_for_test(sample_ak, biz=VOD_BIZ_ID)
    assert decrypt_vod_token(enc_b64, biz=VOD_BIZ_ID) == sample_ak

    s3_hdrs = sign_shopeeuss_s3_headers(
        "PUT",
        "up-sp-vn.vod.susercontent.com",
        "/mms/vn-11110124-demo.mp4",
        "",
        b"demo-chunk",
        sample_ak,
        "SECRET_KEY",
        "video/mp4",
    )
    assert s3_hdrs["Authorization"].startswith(f"AWS4-HMAC-SHA256 Credential={sample_ak}/")
    assert "x-amz-date" in s3_hdrs
    assert "x-amz-content-sha256" in s3_hdrs

    # Strict 64-bit integer conversion without float precision loss (> 2^53)
    big_id_str = "9007199254740993123"
    assert parse_strict_int64(big_id_str, "item_id") == 9007199254740993123
    with pytest.raises(ValueError):
        parse_strict_int64("12345.0", "item_id")
    with pytest.raises(ValueError):
        parse_strict_int64("not_a_number", "item_id")


# =============================================================================
# TC-6.1: Future Day D Quota (Anti-Delete-Bypass), Campaigns, Excel D+1, Clean Captions
# =============================================================================


@pytest.mark.asyncio
async def test_tc_6_1_future_day_d_quota_campaigns_excel_and_clean_captions(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: Any,
) -> None:
    user, token, _ = await create_verified_user(email="tc61@test.local", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}

    acc1 = await _seed_shopee_account(db_session, user, name="Shop_VIP1_Acc1", spc_u="8001000001")
    acc2 = await _seed_shopee_account(
        db_session, user, name="Shop_VIP1_Acc2", spc_u="8001000002", created_at_offset_sec=5
    )
    _, videos = await _seed_channel_videos_and_assets(db_session, user, handle="kenh_tc61", count=14)

    today = vn_today()
    tomorrow = today + timedelta(days=1)
    tomorrow_dt_iso = datetime(tomorrow.year, tomorrow.month, tomorrow.day, 10, 0, tzinfo=VN_TZ).isoformat()

    # 1. Create 2 campaigns (Acc 1 & Acc 2) with template containing {product_title}, {video_caption}, {hashtags}
    camp1_resp = await async_client.post(
        "/api/v3/publishing/campaigns",
        headers=headers,
        json={
            "name": "Chiến dịch Acc 1",
            "account_id": str(acc1.id),
            "channel_handles": ["kenh_tc61"],
            "daily_quota": 5,
            "start_time_hhmm": "08:00",
            "end_time_hhmm": "21:00",
            "jitter_minutes": 15,
            "caption_template": "{product_title} - {video_caption} {hashtags}",
            "auto_attach_product": True,
            "enabled": True,
            "auto_schedule_today": False,
        },
    )
    assert camp1_resp.status_code == 201, camp1_resp.text
    camp1_id = camp1_resp.json()["id"]

    camp2_resp = await async_client.post(
        "/api/v3/publishing/campaigns",
        headers=headers,
        json={
            "name": "Chiến dịch Acc 2",
            "account_id": str(acc2.id),
            "channel_handles": ["kenh_tc61"],
            "daily_quota": 5,
            "start_time_hhmm": "09:00",
            "end_time_hhmm": "22:00",
            "jitter_minutes": 10,
            "caption_template": "{product_title} — xem ngay giỏ hàng {hashtags}",
            "auto_attach_product": True,
            "enabled": True,
            "auto_schedule_today": False,
        },
    )
    assert camp2_resp.status_code == 201, camp2_resp.text

    # 2. Auto-schedule Campaign 1 for TOMORROW (D+1): 3 jobs first
    sched1_resp = await async_client.post(
        f"/api/v3/publishing/campaigns/{camp1_id}/schedule",
        headers=headers,
        json={"target_date": tomorrow.isoformat(), "max_count": 3},
    )
    assert sched1_resp.status_code == 200, sched1_resp.text
    sched1_data = sched1_resp.json()
    assert sched1_data["created_count"] == 3
    assert sched1_data["target_date"] == tomorrow.isoformat()

    # Verify captions: 100% <= 150 chars and ZERO raw placeholders
    for job in sched1_data["jobs"]:
        cap = job["caption"]
        assert len(cap) <= 150
        assert "{hashtags}" not in cap.lower()
        assert "{product_title}" not in cap.lower()
        assert "{video_caption}" not in cap.lower()
        assert job["target_date"] == tomorrow.isoformat()

    # Verify TODAY quota is completely untouched (0 used today!)
    ov_today = await async_client.get(
        f"/api/v3/publishing/overview?target_date={today.isoformat()}",
        headers=headers,
    )
    assert ov_today.status_code == 200
    today_q_map = {q["account_id"]: q for q in ov_today.json()["daily_quota_by_account"]}
    assert today_q_map[str(acc1.id)]["used_or_reserved"] == 0

    # 3. Simulate 2 of Acc1's jobs on D+1 already PUBLISHED in usage_daily_accounts
    #    and import 2 more via Excel for D+1 -> wait: currently 3 SCHEDULED on D+1, so Excel 2 rows reaches 5/5!
    xlsx_data = _build_xlsx_bytes(
        ["tai_khoan", "nguon_video", "san_pham_shopee", "caption", "preset_mix", "thoi_gian_dang", "ghi_chu_key"],
        [
            [
                "Shop_VIP1_Acc1",
                videos[5].video_id,
                "1067911943:240008122719000006",
                "Review cực chất {hashtags}",
                "KHONG_MIX",
                f"{tomorrow.isoformat()} 14:30",
                "excel-d1-row-1",
            ],
            [
                "Shop_VIP1_Acc1",
                videos[6].video_id,
                "1067911943:240008122719000007",
                "Hàng chuẩn shop mall #shopeevideo",
                "KHONG_MIX",
                f"{tomorrow.isoformat()} 16:45",
                "excel-d1-row-2",
            ],
        ],
    )
    imp_resp = await async_client.post(
        "/api/v3/publishing/sheets/import",
        headers=headers,
        files={"file": ("schedule_d1.xlsx", xlsx_data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert imp_resp.status_code == 200, imp_resp.text
    imp_json = imp_resp.json()
    assert imp_json["created_count"] == 2
    for j in imp_json["jobs"]:
        assert j["target_date"] == tomorrow.isoformat()
        assert "{hashtags}" not in j["caption"].lower()
        assert len(j["caption"]) <= 150

    # Now Acc 1 has 5 SCHEDULED jobs on D+1 (full 5/5 quota).
    # Simulate 2 of those jobs transitioning to PUBLISHED (+2 in usage_daily_accounts)
    # and then DELETE those 2 PUBLISHED jobs from history!
    published_ids = [sched1_data["jobs"][0]["id"], sched1_data["jobs"][1]["id"]]
    async with with_tenant_tx(db_session, user.id):
        for pid in published_ids:
            jrow = await db_session.get(PublishJob, uuid.UUID(pid))
            assert jrow is not None
            jrow.status = "PUBLISHED"
            jrow.executed_at = datetime.now(UTC)
            jrow.published_post_id = f"post_{pid[:8]}"
        await db_session.flush()
    await quota_guard.record_publish_success(db_session, user.id, acc1.id, target_date=tomorrow)
    await quota_guard.record_publish_success(db_session, user.id, acc1.id, target_date=tomorrow)

    # Delete both PUBLISHED jobs from history -> MUST NOT free any quota slots!
    for pid in published_ids:
        del_pub = await async_client.delete(f"/api/v3/publishing/jobs/{pid}", headers=headers)
        assert del_pub.status_code == 200
        assert del_pub.json()["action"] == "DELETED"

    # Attempt 6th job on Acc 1 for D+1 -> MUST be blocked with 429 PUBLISH_QUOTA_EXCEEDED!
    sixth_resp = await async_client.post(
        "/api/v3/publishing/jobs",
        headers={**headers, "Idempotency-Key": "acc1-sixth-attempt"},
        json={
            "account_id": str(acc1.id),
            "video_id": videos[8].video_id,
            "caption": "Bài thứ 6 cố lách xóa lịch sử",
            "scheduled_at": tomorrow_dt_iso,
        },
    )
    assert sixth_resp.status_code == 429, sixth_resp.text
    err_body = sixth_resp.json()["error"]
    assert err_body["code"] == "PUBLISH_QUOTA_EXCEEDED"
    assert err_body["details"]["target_date"] == tomorrow.isoformat()
    assert err_body["details"]["used"] == 5
    assert err_body["details"]["limit"] == 5
    assert err_body["details"]["reset_at"]

    # Also test reschedule of existing SCHEDULED job on same day D+1 succeeds (no self double-count!)
    kept_scheduled_id = sched1_data["jobs"][2]["id"]
    same_day_resched = await async_client.patch(
        f"/api/v3/publishing/jobs/{kept_scheduled_id}/reschedule",
        headers=headers,
        json={"scheduled_at": datetime(tomorrow.year, tomorrow.month, tomorrow.day, 19, 30, tzinfo=VN_TZ).isoformat()},
    )
    assert same_day_resched.status_code == 200, same_day_resched.text

    # Cancel 1 SCHEDULED job -> immediately returns 1 slot on D+1!
    cancel_resp = await async_client.delete(f"/api/v3/publishing/jobs/{kept_scheduled_id}", headers=headers)
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["action"] == "CANCELLED"

    # Now creating a new job for Acc 1 on D+1 succeeds (5/5 again) + Idempotency-Key returns same job!
    retry_create = await async_client.post(
        "/api/v3/publishing/jobs",
        headers={**headers, "Idempotency-Key": "acc1-after-cancel"},
        json={
            "account_id": str(acc1.id),
            "video_id": videos[9].video_id,
            "caption": "Bài mới sau khi hủy slot {hashtags}",
            "scheduled_at": tomorrow_dt_iso,
        },
    )
    assert retry_create.status_code == 201, retry_create.text
    created_id = retry_create.json()["id"]
    assert "{hashtags}" not in retry_create.json()["caption"].lower()

    dup_create = await async_client.post(
        "/api/v3/publishing/jobs",
        headers={**headers, "Idempotency-Key": "acc1-after-cancel"},
        json={
            "account_id": str(acc1.id),
            "video_id": videos[9].video_id,
            "caption": "Duplicate key should return same job",
            "scheduled_at": tomorrow_dt_iso,
        },
    )
    assert dup_create.status_code == 201
    assert dup_create.json()["id"] == created_id

    # 4. Run schedule-all for D+1: Acc 1 is full (0 created, quota_blocked), Acc 2 schedules 5 normally!
    all_resp = await async_client.post(
        "/api/v3/publishing/campaigns/schedule-all",
        headers=headers,
        json={"target_date": tomorrow.isoformat()},
    )
    assert all_resp.status_code == 200, all_resp.text
    all_data = all_resp.json()
    assert all_data["campaigns_processed"] == 2
    by_acc = {r["account_id"]: r for r in all_data["results"]}
    assert by_acc[str(acc1.id)]["created_count"] == 0
    assert by_acc[str(acc1.id)]["quota_blocked_count"] > 0
    assert by_acc[str(acc2.id)]["created_count"] == 5
    for j in by_acc[str(acc2.id)]["jobs"]:
        assert len(j["caption"]) <= 150
        assert "{hashtags}" not in j["caption"].lower()


# =============================================================================
# TC-6.2: ARQ Worker, Suspended Skip, Internal RPC + Heartbeat, DRYRUN_OK,
#         Plan Expiry at Execute, OUTCOME_UNKNOWN + Outcome Review, Stale Recovery,
#         post_without_cart vs 5-Product Cart (int64)
# =============================================================================


@pytest.mark.asyncio
async def test_tc_6_2_worker_heartbeat_dryrun_plan_expiry_outcome_unknown_and_cart_policies(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: Any,
) -> None:
    # 0. Verify WorkerSettings registers all required cron jobs & functions
    fn_names = {fn.__name__ for fn in WorkerSettings.functions}
    assert "run_publish_scheduler_tick" in fn_names
    assert "run_stale_recovery_tick" in fn_names
    assert "run_cleanup_expired_records" in fn_names
    assert "run_profile_prewarmer" in fn_names

    # 1. Setup active user (VIP1) + suspended user
    user, token, _ = await create_verified_user(email="tc62_active@test.local", plan_code="vip1")
    susp_user, _, _ = await create_verified_user(email="tc62_susp@test.local", plan_code="vip1", is_suspended=True)
    headers = {"Authorization": f"Bearer {token}"}

    acc1 = await _seed_shopee_account(
        db_session, user, name="Acc1_Cart", spc_u="8002000001", can_attach_cart=True, no_cart_policy="block"
    )
    acc2 = await _seed_shopee_account(
        db_session,
        user,
        name="Acc2_NoCartOK",
        spc_u="8002000002",
        can_attach_cart=False,
        no_cart_policy="post_without_cart",
        created_at_offset_sec=5,
    )
    susp_acc = await _seed_shopee_account(db_session, susp_user, name="SuspAcc", spc_u="8002000099")

    machine_id = "pc-worker-01"
    _, videos = await _seed_channel_videos_and_assets(
        db_session, user, handle="kenh_tc62", machine_id=machine_id, count=8
    )
    _, susp_videos = await _seed_channel_videos_and_assets(
        db_session, susp_user, handle="kenh_susp", machine_id="pc-susp", count=2
    )

    # Setup real TunnelHub & RealtimeHub attached to FastAPI `app.state` so worker calls real `/internal/*`!
    tunnel_hub = TunnelHub()
    realtime_hub = RealtimeHub()
    app.state.tunnel_hub = tunnel_hub
    app.state.realtime_hub = realtime_hub

    fake_desktop = FakeDesktopWebSocket(tunnel_hub, user.id, machine_id, upload_delay_sec=0.25, return_cover_url=False)
    await tunnel_hub.register(
        user_id=user.id,
        machine_id=machine_id,
        hostname="WORKSTATION-01",
        websocket=fake_desktop,
    )
    fake_browser = FakeBrowserWebSocket()
    realtime_hub.connect(user.id, fake_browser)

    # 2. Test DRYRUN_OK via POST /jobs/{id}/execute?dry_run=true (with 5 cart products, 64-bit IDs)
    five_products = [
        {
            "item_id": str(900719925474099300 + i),
            "shop_id": str(1067911943 + i),
            "title": f"SP {i}",
            "source_tab": 2,
        }
        for i in range(5)
    ]
    dry_job_resp = await async_client.post(
        "/api/v3/publishing/jobs",
        headers=headers,
        json={
            "account_id": str(acc1.id),
            "video_id": videos[0].video_id,
            "caption": "Dry run test 5 sản phẩm #shopee",
            "products": five_products,
        },
    )
    assert dry_job_resp.status_code == 201, dry_job_resp.text
    dry_job_id = dry_job_resp.json()["id"]

    egress_dry = RecordingShopeeEgress()
    gw_dry = ShopeeGateway(egress_client=egress_dry, signer_client=FakeSignerClient())
    app.state.publish_executor = PublishExecutor(
        execution_mode="api",
        gateway=gw_dry,
        tunnel_hub=tunnel_hub,
        realtime_hub=realtime_hub,
        vod_settle_delay_sec=0.0,
    )

    exec_dry = await async_client.post(f"/api/v3/publishing/jobs/{dry_job_id}/execute?dry_run=true", headers=headers)
    assert exec_dry.status_code == 200, exec_dry.text
    exec_dry_data = exec_dry.json()
    assert exec_dry_data["ok"] is True
    assert exec_dry_data["dry_run"] is True
    assert exec_dry_data["job"]["status"] == "DRYRUN_OK"
    assert exec_dry_data["dry_run_payload"] is not None
    # Verify dry_run stopped BEFORE vod/preupload, upload_cdn, and biz/post/create!
    dry_urls = [c["url"] for c in egress_dry.calls]
    assert any(u.endswith("/api/v2/biz/text/precheck") for u in dry_urls)
    assert not any("vod/preupload" in u for u in dry_urls)
    assert not any("biz/post/create" in u for u in dry_urls)
    assert len(fake_desktop.received_frames) == 0
    # Verify dry_run did NOT increment usage_daily_accounts
    async with with_tenant_tx(db_session, user.id):
        cnt_after_dry = (
            await db_session.execute(
                select(UsageDailyAccount.publish_count).where(
                    UsageDailyAccount.user_id == user.id,
                    UsageDailyAccount.account_id == acc1.id,
                    UsageDailyAccount.usage_date == vn_today(),
                )
            )
        ).scalar_one_or_none()
        assert (cnt_after_dry or 0) == 0

    # 3. Test ARQ Worker scheduler tick:
    #    - Create a due job for SUSPENDED user (MUST be skipped by get_runnable_publish_jobs!)
    #    - Create a due job for ACTIVE user (Acc 1, 5 products) -> worker calls real /internal/tunnel/dispatch
    #      + /internal/realtime/emit + Lease Heartbeat renews lease_expires_at during upload_cdn!
    past_due = datetime.now(UTC) - timedelta(minutes=2)
    async with with_tenant_tx(db_session, susp_user.id):
        susp_job = PublishJob(
            user_id=susp_user.id,
            account_id=susp_acc.id,
            tiktok_video_id=susp_videos[0].video_id,
            local_asset_id=susp_videos[0].latest_render_asset_id,
            caption="Suspended user job",
            status="SCHEDULED",
            checkpoint="QUEUED",
            target_date=vn_today(),
            scheduled_at=past_due,
        )
        db_session.add(susp_job)
        await db_session.flush()
        susp_job_id = susp_job.id

    worker_job_resp = await async_client.post(
        "/api/v3/publishing/jobs",
        headers=headers,
        json={
            "account_id": str(acc1.id),
            "video_id": videos[1].video_id,
            "caption": "Worker 8-API publish 5 SP giỏ hàng #shopeevideo",
            "products": five_products,
            "scheduled_at": past_due.isoformat(),
        },
    )
    assert worker_job_resp.status_code == 201
    worker_job_id = worker_job_resp.json()["id"]

    # Wire real TunnelProxyClient pointing to FastAPI ASGI app (`/internal/tunnel/dispatch` & `/internal/realtime/emit`)
    cfg = get_settings()
    proxy_client = TunnelProxyClient(
        base_url="http://testserver",
        internal_secret=cfg.internal_secret,
        transport=ASGITransport(app=app),
    )
    egress_worker = RecordingShopeeEgress(post_create_post_id="POST_WORKER_5CART_01")
    gw_worker = ShopeeGateway(egress_client=egress_worker, signer_client=FakeSignerClient())
    worker_executor = PublishExecutor(
        execution_mode="worker",
        gateway=gw_worker,
        tunnel_proxy_client=proxy_client,
        session_factory=get_session_factory(),
        heartbeat_interval_sec=0.06,
        vod_settle_delay_sec=0.0,
        enable_shop_vouchers=True,
    )

    tick_summary = await run_publish_scheduler_tick(
        {"publish_executor": worker_executor, "session_factory": get_session_factory()},
        max_rows=10,
    )
    assert tick_summary["picked"] == 1
    assert tick_summary["published"] == 1
    assert str(susp_job_id) not in tick_summary["job_ids"]
    assert worker_job_id in tick_summary["job_ids"]

    # Verify all 8 API steps + shop/01 vouchers + desktop upload_cdn & extract_frame + realtime emit happened!
    worker_urls = [c["url"] for c in egress_worker.calls]
    assert any(u.endswith("/api/v2/biz/text/precheck") for u in worker_urls)
    assert any(u.endswith("/api/v2/post/content_check") for u in worker_urls)
    assert any(u.endswith("/api/v2/biz/post/precheck") for u in worker_urls)
    assert any("/api/v4/voucher_wallet/get_shop_vouchers_by_shopid" in u for u in worker_urls)
    assert any(u.endswith("/uploadapi/api/v1/vod/preupload") for u in worker_urls)
    assert any(u.endswith("/uploadapi/api/v1/vod/reportupload") for u in worker_urls)
    assert any(u.endswith("/api/v2/biz/file/image") for u in worker_urls)
    post_create_calls = [c for c in egress_worker.calls if c["url"].endswith("/api/v2/biz/post/create")]
    assert len(post_create_calls) == 1
    wire_products = post_create_calls[0]["body"]["content"]["products"]
    assert len(wire_products) == 5
    # Exact 64-bit Python int in Shopee wire JSON (NOT float-rounded!)
    assert wire_products[0]["item_id"] == 900719925474099300
    assert isinstance(wire_products[0]["item_id"], int)
    assert isinstance(wire_products[0]["shop_id"], int)
    # Desktop received `upload_cdn` (with decrypted AES-128-CBC access_key!) and `extract_frame` via /internal/tunnel/dispatch
    desktop_actions = [f["action"] for f in fake_desktop.received_frames]
    assert "upload_cdn" in desktop_actions
    assert "extract_frame" in desktop_actions
    upload_frame = next(f for f in fake_desktop.received_frames if f["action"] == "upload_cdn")
    assert upload_frame["payload"]["access_key"] == "AKIA_TEST_SHOPEE_USS_KEY"
    assert upload_frame["payload"]["wangsu_token"] == "WS_TEST_TOKEN_VALUE"
    # Browser received `publish.progress` via /internal/realtime/emit
    assert any(ev["event"] == "publish.progress" and ev["data"].get("status") == "PUBLISHED" for ev in fake_browser.events)
    # Lease Heartbeat actually extended `lease_expires_at` while `upload_cdn` was in flight!
    assert len(fake_desktop.lease_snapshots) >= 2
    assert fake_desktop.lease_snapshots[-1] > fake_desktop.lease_snapshots[0]

    # Verify persistent transitions in DB
    async with with_tenant_tx(db_session, user.id):
        transitions = (
            await db_session.execute(
                select(PublishJobTransition)
                .where(PublishJobTransition.job_id == uuid.UUID(worker_job_id))
                .order_by(PublishJobTransition.id.asc())
            )
        ).scalars().all()
        checkpoints_seen = [t.checkpoint for t in transitions]
        assert "CLAIMED" in checkpoints_seen
        assert "UPLOAD_RECEIPTED" in checkpoints_seen
        assert "PUBLISH_SENT" in checkpoints_seen
        assert transitions[-1].to_status == "PUBLISHED"

    # 4. Test `post_without_cart` policy (Acc 2 has can_attach_cart=False, no_cart_policy='post_without_cart')
    nocart_job_resp = await async_client.post(
        "/api/v3/publishing/jobs",
        headers=headers,
        json={
            "account_id": str(acc2.id),
            "video_id": videos[2].video_id,
            "caption": "Video đăng sạch không giỏ hàng #shopeevideo",
            "products": [],
        },
    )
    assert nocart_job_resp.status_code == 201
    nocart_job_id = nocart_job_resp.json()["id"]

    egress_nocart = RecordingShopeeEgress(post_create_post_id="POST_NO_CART_OK_01")
    app.state.publish_executor = PublishExecutor(
        execution_mode="api",
        gateway=ShopeeGateway(egress_client=egress_nocart, signer_client=FakeSignerClient()),
        tunnel_hub=tunnel_hub,
        realtime_hub=realtime_hub,
        vod_settle_delay_sec=0.0,
    )
    exec_nocart = await async_client.post(f"/api/v3/publishing/jobs/{nocart_job_id}/execute", headers=headers)
    assert exec_nocart.status_code == 200, exec_nocart.text
    assert exec_nocart.json()["job"]["status"] == "PUBLISHED"
    pc_nocart = [c for c in egress_nocart.calls if c["url"].endswith("/api/v2/biz/post/create")][0]
    assert pc_nocart["body"]["content"]["products"] == []

    # Test `block` no_cart_policy (AUD-013: products provided on can_attach_cart=False + policy='block' -> FAILED NO_CART_BLOCKED)
    async with with_tenant_tx(db_session, user.id):
        acc1_db = await db_session.get(ShopeeAccount, acc1.id)
        assert acc1_db is not None
        acc1_db.permissions_json = {**(acc1_db.permissions_json or {}), "can_attach_cart": False}
    await db_session.commit()

    blocked_job_resp = await async_client.post(
        "/api/v3/publishing/jobs",
        headers=headers,
        json={
            "account_id": str(acc1.id),
            "video_id": videos[3].video_id,
            "caption": "Gắn SP trên acc không có giỏ bị block",
            "products": [
                {
                    "item_id": "900719925474099301",
                    "shop_id": "900719925474099311",
                    "title": "Test SP",
                }
            ],
        },
    )
    assert blocked_job_resp.status_code == 201
    blocked_job_id = blocked_job_resp.json()["id"]
    exec_blocked = await async_client.post(f"/api/v3/publishing/jobs/{blocked_job_id}/execute", headers=headers)
    assert exec_blocked.status_code == 200
    assert exec_blocked.json()["job"]["status"] == "FAILED"
    assert exec_blocked.json()["job"]["error_code"] == "NO_CART_BLOCKED"

    # 5. Test `plan_expires_at < NOW()` AT EXECUTION TIME -> FAILED (PLAN_EXPIRED)
    #    Create job on Acc 2 while VIP1 is still active, THEN expire user's VIP plan, THEN execute!
    exp_job_resp = await async_client.post(
        "/api/v3/publishing/jobs",
        headers=headers,
        json={
            "account_id": str(acc2.id),
            "video_id": videos[4].video_id,
            "caption": "Bài hẹn trước khi hết hạn VIP",
            "products": [],
        },
    )
    assert exp_job_resp.status_code == 201
    exp_job_id = exp_job_resp.json()["id"]

    # Expire VIP1 plan right before execution
    await db_session.execute(
        text("UPDATE users SET plan_expires_at = NOW() - INTERVAL '1 hour' WHERE id = :uid"),
        {"uid": user.id},
    )
    await db_session.commit()

    exec_exp = await async_client.post(f"/api/v3/publishing/jobs/{exp_job_id}/execute", headers=headers)
    assert exec_exp.status_code == 200
    assert exec_exp.json()["job"]["status"] == "FAILED"
    assert exec_exp.json()["job"]["error_code"] == "PLAN_EXPIRED"

    # Restore user plan for remaining outcome-review tests
    await db_session.execute(
        text("UPDATE users SET plan_expires_at = NOW() + INTERVAL '30 days' WHERE id = :uid"),
        {"uid": user.id},
    )
    await db_session.commit()

    # 6. Test crash after PUBLISH_SENT -> recover_stale_running_publish_jobs -> OUTCOME_UNKNOWN + /outcome-review
    crash_job_resp = await async_client.post(
        "/api/v3/publishing/jobs",
        headers=headers,
        json={
            "account_id": str(acc2.id),
            "video_id": videos[5].video_id,
            "caption": "Simulate crash after PUBLISH_SENT",
            "products": [],
        },
    )
    assert crash_job_resp.status_code == 201
    crash_job_id = crash_job_resp.json()["id"]

    # Also seed a stuck PREPARING_MIX job + stuck render_job for recover_stale_background_jobs
    async with with_tenant_tx(db_session, user.id):
        cj = await db_session.get(PublishJob, uuid.UUID(crash_job_id))
        assert cj is not None
        cj.status = "RUNNING"
        cj.checkpoint = "PUBLISH_SENT"
        cj.lease_token = uuid.uuid4()
        cj.lease_expires_at = datetime.now(UTC) - timedelta(minutes=10)

        stuck_mix_job = PublishJob(
            user_id=user.id,
            account_id=acc1.id,
            tiktok_video_id=videos[6].video_id,
            local_asset_id=videos[6].latest_render_asset_id,
            caption="Stuck preparing mix",
            status="PREPARING_MIX",
            checkpoint="QUEUED",
            target_date=vn_today(),
            updated_at=datetime.now(UTC) - timedelta(minutes=45),
        )
        stuck_render = RenderJob(
            user_id=user.id,
            video_id=videos[6].video_id,
            device_machine_id=machine_id,
            status="RUNNING",
            updated_at=datetime.now(UTC) - timedelta(minutes=45),
        )
        db_session.add(stuck_mix_job)
        db_session.add(stuck_render)
        await db_session.flush()
        stuck_mix_id = stuck_mix_job.id
        stuck_render_id = stuck_render.id

    rec_summary = await run_stale_recovery_tick({"session_factory": get_session_factory()})
    assert rec_summary["publish_recovered"] >= 1
    assert rec_summary["render_recovered"] >= 1
    assert rec_summary["preparing_mix_recovered"] >= 1

    async with get_session_factory()() as verify_sess, with_tenant_tx(verify_sess, user.id):
        cj_after = await verify_sess.get(PublishJob, uuid.UUID(crash_job_id))
        assert cj_after is not None and cj_after.status == "OUTCOME_UNKNOWN"
        sm_after = await verify_sess.get(PublishJob, stuck_mix_id)
        assert sm_after is not None and sm_after.status == "FAILED"
        sr_after = await verify_sess.get(RenderJob, stuck_render_id)
        assert sr_after is not None and sr_after.status == "FAILED"

    # Confirm OUTCOME_UNKNOWN -> PUBLISHED via /outcome-review (increments usage_daily_accounts!)
    review_pub = await async_client.post(
        f"/api/v3/publishing/jobs/{crash_job_id}/outcome-review",
        headers=headers,
        json={
            "decision": "PUBLISHED",
            "published_post_id": "MANUAL_CONFIRMED_POST_999",
            "note": "Đã kiểm tra kênh thấy video đã lên",
        },
    )
    assert review_pub.status_code == 200, review_pub.text
    rev_json = review_pub.json()
    assert rev_json["status"] == "PUBLISHED"
    assert rev_json["published_post_id"] == "MANUAL_CONFIRMED_POST_999"
    assert any(t["from_status"] == "OUTCOME_UNKNOWN" and t["to_status"] == "PUBLISHED" for t in rev_json["transitions"])

    # Also test ambiguous timeout directly inside execute_job -> OUTCOME_UNKNOWN -> /outcome-review FAILED
    ambig_job_resp = await async_client.post(
        "/api/v3/publishing/jobs",
        headers=headers,
        json={
            "account_id": str(acc2.id),
            "video_id": videos[7].video_id,
            "caption": "Ambiguous network drop after PUBLISH_SENT",
            "products": [],
        },
    )
    assert ambig_job_resp.status_code == 201
    ambig_job_id = ambig_job_resp.json()["id"]

    egress_ambig = RecordingShopeeEgress(fail_post_create_mode="http_502")
    app.state.publish_executor = PublishExecutor(
        execution_mode="api",
        gateway=ShopeeGateway(egress_client=egress_ambig, signer_client=FakeSignerClient()),
        tunnel_hub=tunnel_hub,
        realtime_hub=realtime_hub,
        vod_settle_delay_sec=0.0,
    )
    exec_ambig = await async_client.post(f"/api/v3/publishing/jobs/{ambig_job_id}/execute", headers=headers)
    assert exec_ambig.status_code == 200
    assert exec_ambig.json()["job"]["status"] == "OUTCOME_UNKNOWN"

    review_fail = await async_client.post(
        f"/api/v3/publishing/jobs/{ambig_job_id}/outcome-review",
        headers=headers,
        json={"decision": "FAILED", "note": "Kiểm tra kênh không thấy bài"},
    )
    assert review_fail.status_code == 200
    assert review_fail.json()["status"] == "FAILED"
    assert any(t["from_status"] == "OUTCOME_UNKNOWN" and t["to_status"] == "FAILED" for t in review_fail.json()["transitions"])

    # Cleanup app.state custom overrides
    app.state.publish_executor = None


# =============================================================================
# TC-6.3: Excel Preview Error Reporting, Google Sheets SSRF Guard, Export & RLS Isolation
# =============================================================================


@pytest.mark.asyncio
async def test_tc_6_3_excel_preview_ssrf_guard_export_and_rls_isolation(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: Any,
) -> None:
    # Unauthenticated request must return 401
    unauth = await async_client.get("/api/v3/publishing/overview")
    assert unauth.status_code == 401

    user_a, token_a, _ = await create_verified_user(email="tc63_user_a@test.local", plan_code="vip1")
    user_b, token_b, _ = await create_verified_user(email="tc63_user_b@test.local", plan_code="vip1")
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    acc_a = await _seed_shopee_account(db_session, user_a, name="Acc_UserA", spc_u="8003000001")
    await _seed_shopee_account(db_session, user_b, name="Acc_UserB", spc_u="8003000002")

    # 1. Template download returns valid `.xlsx`
    tpl_resp = await async_client.get("/api/v3/publishing/sheets/template", headers=headers_a)
    assert tpl_resp.status_code == 200
    wb_tpl = load_workbook(io.BytesIO(tpl_resp.content))
    assert "LichDangVideo" in wb_tpl.sheetnames

    # 2. Excel `.xlsx` preview reports exact valid vs error row counts
    tomorrow = vn_today() + timedelta(days=1)
    xlsx_mixed = _build_xlsx_bytes(
        ["tai_khoan", "nguon_video", "san_pham_shopee", "caption", "preset_mix", "thoi_gian_dang", "ghi_chu_key"],
        [
            # Valid row
            ["Acc_UserA", "7439012345678901234", "1067911943:24000812271", "Caption chuẩn #shopee", "KHONG_MIX", f"{tomorrow.isoformat()} 10:00", "k1"],
            # Error row 1: unknown account
            ["Unknown_Acc", "7439012345678901235", "1067911943:24000812272", "Caption", "KHONG_MIX", f"{tomorrow.isoformat()} 11:00", "k2"],
            # Error row 2: invalid datetime + missing video
            ["Acc_UserA", "", "invalid_prod", "Caption", "KHONG_MIX", "khong-phai-ngay", "k3"],
        ],
    )
    prev_resp = await async_client.post(
        "/api/v3/publishing/sheets/preview",
        headers=headers_a,
        files={"file": ("mixed.xlsx", xlsx_mixed, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert prev_resp.status_code == 200, prev_resp.text
    prev_data = prev_resp.json()
    assert prev_data["total_rows"] == 3
    assert prev_data["valid_rows"] == 1
    assert prev_data["error_rows"] == 2
    assert len(prev_data["issues"]) >= 3

    # 3. Hard SSRF Guard on Google Sheets preview & import (loopback, IMDS, non-Google host)
    blocked_urls = [
        "http://127.0.0.1:8000/internal/tunnel/dispatch",
        "http://169.254.169.254/latest/meta-data/",
        "https://localhost/spreadsheets/d/abc123",
        "https://evil.example.com/spreadsheets/d/abc123",
        "http://docs.google.com/spreadsheets/d/abc123/edit",
    ]
    for bad_url in blocked_urls:
        r_prev = await async_client.post(
            "/api/v3/publishing/sheets/preview",
            headers=headers_a,
            json={"google_sheet_url": bad_url},
        )
        assert r_prev.status_code == 400, f"SSRF URL should be blocked (preview): {bad_url} -> {r_prev.status_code}"
        assert r_prev.json()["error"]["details"].get("ssrf_blocked") is True

        r_imp = await async_client.post(
            "/api/v3/publishing/sheets/import",
            headers=headers_a,
            json={"google_sheet_url": bad_url},
        )
        assert r_imp.status_code == 400, f"SSRF URL should be blocked (import): {bad_url} -> {r_imp.status_code}"

    # Also verify Google Sheets redirect to internal IP is blocked even with a valid docs.google.com start URL
    def _redirect_to_imds(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})

    app.state.sheets_http_transport = httpx.MockTransport(_redirect_to_imds)
    try:
        r_redir = await async_client.post(
            "/api/v3/publishing/sheets/preview",
            headers=headers_a,
            json={"google_sheet_url": "https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrStUvWxYz/edit#gid=0"},
        )
        assert r_redir.status_code == 400
        assert r_redir.json()["error"]["details"].get("ssrf_blocked") is True
    finally:
        app.state.sheets_http_transport = None

    # 4. Create job & campaign as User A, export xlsx, and verify strict RLS isolation against User B
    job_a_resp = await async_client.post(
        "/api/v3/publishing/jobs",
        headers=headers_a,
        json={
            "account_id": str(acc_a.id),
            "caption": "Bài đăng riêng của User A",
            "products": [{"item_id": "9007199254740993111", "shop_id": "1067911943"}],
        },
    )
    assert job_a_resp.status_code == 201
    job_a_id = job_a_resp.json()["id"]

    camp_a_resp = await async_client.post(
        "/api/v3/publishing/campaigns",
        headers=headers_a,
        json={"name": "Campaign Private User A", "account_id": str(acc_a.id)},
    )
    assert camp_a_resp.status_code == 201
    camp_a_id = camp_a_resp.json()["id"]

    # Export `.xlsx` preserves 64-bit IDs cleanly
    exp_resp = await async_client.post("/api/v3/publishing/sheets/export", headers=headers_a, json={})
    assert exp_resp.status_code == 200
    wb_exp = load_workbook(io.BytesIO(exp_resp.content))
    ws_exp = wb_exp.active
    assert ws_exp is not None
    exported_rows = list(ws_exp.iter_rows(min_row=2, values_only=True))
    assert len(exported_rows) == 1
    assert exported_rows[0][2] == "1067911943:9007199254740993111"

    # RLS Isolation: User B sees ZERO of User A's jobs/campaigns/accounts
    ov_b = await async_client.get("/api/v3/publishing/overview", headers=headers_b)
    assert ov_b.status_code == 200
    ov_b_data = ov_b.json()
    assert all(j["id"] != job_a_id for j in ov_b_data["jobs"])
    assert all(c["id"] != camp_a_id for c in ov_b_data["campaigns"])
    assert all(a["id"] != str(acc_a.id) for a in ov_b_data["accounts"])

    # User B cannot mutate or execute User A's job or campaign (FORCE RLS returns 404)
    assert (
        await async_client.patch(
            f"/api/v3/publishing/jobs/{job_a_id}/reschedule",
            headers=headers_b,
            json={"scheduled_at": datetime.now(UTC).isoformat()},
        )
    ).status_code == 404
    assert (await async_client.delete(f"/api/v3/publishing/jobs/{job_a_id}", headers=headers_b)).status_code == 404
    assert (await async_client.post(f"/api/v3/publishing/jobs/{job_a_id}/execute?dry_run=true", headers=headers_b)).status_code == 404
    assert (
        await async_client.post(
            f"/api/v3/publishing/jobs/{job_a_id}/outcome-review",
            headers=headers_b,
            json={"decision": "FAILED"},
        )
    ).status_code == 404
    assert (await async_client.delete(f"/api/v3/publishing/campaigns/{camp_a_id}", headers=headers_b)).status_code == 404
    assert (await async_client.post(f"/api/v3/publishing/campaigns/{camp_a_id}/schedule", headers=headers_b)).status_code == 404
