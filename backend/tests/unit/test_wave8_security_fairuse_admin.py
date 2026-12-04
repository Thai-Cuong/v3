"""Comprehensive Wave 8 Backend Verification Suite (`TC-W8.1` -> `TC-W8.9`).

Runs against real PostgreSQL 16 (`svs_migrator` + `svs_app` NOSUPERUSER NOBYPASSRLS, 2-tenant FORCE RLS)
and real Dual Redis (`redis-queue` + `redis-cache`), mocking only external network boundaries.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import os
import re
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
import uvicorn
import websockets
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import clear_settings_cache, get_settings
from app.core.database import with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import quota_guard, vn_today
from app.core.redis_client import get_redis_queue
from app.core.security import REFRESH_COOKIE_NAME, encrypt_secret
from app.core.security_guard import record_abuse_event
from app.main import app, create_app
from app.models.auth import EmailOutbox, User, UserSession
from app.models.matching import ShopeeProduct
from app.models.publishing import ActivityEvent
from app.models.quota import ApiUsageLedger, UsageDaily
from app.models.shopee import ShopeeAccount
from app.models.tiktok import TiktokChannel, TiktokProduct, TiktokVideo
from app.services.infra.egress_client import EgressClient
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.tunnel_hub import TunnelHub
from app.services.matching.search_engine import MatcherEngine
from app.services.shopee.gateway_timeline import ShopeeGateway
from app.services.tiktok.crawler_service import CrawlChannelSummary, TiktokCrawlerService
from tests.conftest import BACKEND_DIR, AdminFactory, UserFactory, get_test_migration_url

LONG_VID_A = "7456789012345678901"
LONG_PROD_A = "1729384756192837401"
LONG_SHOP_A = "1067911943987654301"
LONG_ITEM_A = "2400081227198765401"

SAMPLE_SHOPEE_COOKIE = "; ".join(
    f"{k}={v}"
    for k, v in {
        "SPC_U": "8003609988",
        "SPC_ST": "Wave8TestSecretToken_ABC123",
        "SPC_F": "w8spcf123456",
        "SPC_CLIENTID": "w8cid999",
        "SPC_EC": "w8ec999",
        "csrftoken": "w8csrf",
    }.items()
)


def _sample_png_bytes(width: int = 200, height: int = 200) -> bytes:
    img = Image.new("RGB", (width, height), color=(210, 70, 50))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _SpyHub:
    def __init__(self) -> None:
        self.disconnected: list[uuid.UUID] = []

    async def disconnect_user(self, user_id: uuid.UUID) -> None:
        self.disconnected.append(user_id)


class _FakeW8TunnelHub:
    def __init__(self) -> None:
        self.dispatches: list[dict[str, Any]] = []
        self.online_machines: set[tuple[str, str]] = set()

    def is_online(self, user_id: str | uuid.UUID, machine_id: str) -> bool:
        return (str(user_id), machine_id) in self.online_machines

    def get_online_devices(self, user_id: str | uuid.UUID) -> list[dict[str, Any]]:
        uid = str(user_id)
        return [
            {"machine_id": mid, "hostname": mid, "connected_at": "2026-12-03T00:00:00+00:00", "online": True}
            for (u, mid) in sorted(self.online_machines)
            if u == uid
        ]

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
            }
        )
        if action == "download":
            return {
                "asset_id": str(payload.get("asset_id") or ""),
                "file_size": 1_234_567,
                "md5": "d41d8cd98f00b204e9800998ecf8427e",
                "sha256": "a" * 64,
                "duration_sec": 12.5,
                "width": 1080,
                "height": 1920,
            }
        if action == "http_proxy":
            url = str(payload.get("url") or "")
            if "/api/v1/affiliate/item/list" in url:
                body = {
                    "code": 0,
                    "msg": "Success",
                    "data": {
                        "items": [
                            {
                                "item": {
                                    "item_id": int(LONG_ITEM_A),
                                    "shop_id": int(LONG_SHOP_A),
                                    "name": "Wave8 Owned Item",
                                    "price": 15000000000,
                                    "currency": "VND",
                                },
                                "affiliate": {"comm_rate": 12000},
                            }
                        ]
                    },
                }
                return {
                    "status_code": 200,
                    "final_url": url,
                    "headers": {"content-type": ["application/json"]},
                    "set_cookies": [],
                    "body_b64": base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                    "elapsed_ms": 25,
                }
        return {"status_code": 200, "final_url": "", "headers": {}, "set_cookies": [], "body_b64": "", "elapsed_ms": 10}


class _FakeSigner:
    async def sign_request(self, *, profile_name: str, url: str, body_b64: str = "") -> dict[str, Any]:
        return {
            "ok": True,
            "headers": {
                "x-sap-ri": "112233445566",
                "af-ac-enc-dat": "W8_SIGNED_DAT",
                "af-ac-enc-sz-token": "W8_SZ",
                "sfid": "W8_SFID",
                "a1a2a3a4": "v1",
                "b1b2b3b4": "v2",
                "c1c2c3c4": "v3",
                "d1d2d3d4": "v4",
            },
            "profile_name": profile_name,
            "device_id": "95352996d50ca3be",
            "device_model": "SM-S918B",
            "sdk": "34",
        }


class _FakeW8Crawler(TiktokCrawlerService):
    def __init__(self, egress: EgressClient) -> None:
        super().__init__(egress_client=egress)
        self.crawl_calls: list[str] = []

    async def crawl_channel(
        self, session: AsyncSession, user: User, channel: TiktokChannel, **_kwargs: Any
    ) -> CrawlChannelSummary:
        self.crawl_calls.append(str(channel.id))
        async with with_tenant_tx(session, user.id):
            db_ch = await session.get(TiktokChannel, channel.id)
            if db_ch is not None:
                db_ch.crawl_status = "COMPLETED"
                db_ch.last_crawled_at = datetime.now(UTC)
                await session.flush()
        await session.commit()
        return CrawlChannelSummary(
            channel_id=str(channel.id),
            handle=channel.handle,
            sec_uid="MS4wLjAB_w8_sec",
            crawl_status="COMPLETED",
            crawl_error="",
            requests_made=2,
            total_fetched=1,
            new_videos=1,
            updated_videos=0,
            products_found=0,
            cookies={"tt_chain_token": "tok_w8"},
        )

    async def fetch_video_page_detail(
        self, session: AsyncSession, user: User, handle: str, video_id: str, **_kwargs: Any
    ) -> dict[str, Any]:
        return {
            "found": True,
            "video_id": video_id,
            "sec_uid": "MS4wLjAB_w8_sec",
            "play_addr": f"https://v19-web-w8.tiktokcdn.com/nowm/{video_id}.mp4?token=secret_sig_w8",
            "play_api_url": f"https://www.tiktok.com/aweme/v1/play/?video_id={video_id}&sig=secret",
            "cover_url": "https://p16.tiktokcdn.com/cover_w8_fresh.jpg",
            "products": [],
            "cookies": {"tt_chain_token": "tok_w8"},
            "set_cookies": [],
        }

    async def resolve_nowm_mp4_url(
        self, session: AsyncSession, user: User, signed_play_url: str, **_kwargs: Any
    ) -> dict[str, Any]:
        return {
            "status_code": 302,
            "location": f"https://v19-web-w8.tiktokcdn.com/nowm/{LONG_VID_A}.mp4?token=secret_sig_w8",
            "play_api_url": signed_play_url,
            "followed_redirects": False,
        }


@pytest_asyncio.fixture
async def w8_bundle() -> AsyncIterator[
    tuple[FastAPI, AsyncClient, _FakeW8TunnelHub, _FakeW8Crawler, MatcherEngine]
]:
    test_app = create_app()
    tunnel = _FakeW8TunnelHub()
    signer = _FakeSigner()
    realtime = RealtimeHub()
    egress = EgressClient(tunnel_hub=tunnel)
    gateway = ShopeeGateway(egress_client=egress, signer_client=signer)
    crawler = _FakeW8Crawler(egress=egress)
    matcher = MatcherEngine(gateway=gateway)

    test_app.state.tunnel_hub = tunnel
    test_app.state.realtime_hub = realtime
    test_app.state.egress_client = egress
    test_app.state.shopee_gateway = gateway
    test_app.state.tiktok_crawler = crawler
    test_app.state.matcher_engine = matcher

    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield test_app, client, tunnel, crawler, matcher


async def _seed_shopee_acc(db_session: AsyncSession, user_id: uuid.UUID, spc_u: str = "8003609988") -> ShopeeAccount:
    async with with_tenant_tx(db_session, user_id):
        acc = ShopeeAccount(
            user_id=user_id,
            name=f"Shopee {spc_u}",
            spc_u=spc_u,
            cookie_whitelist_enc=encrypt_secret(SAMPLE_SHOPEE_COOKIE),
            has_spc_st=True,
            cookie_status="LIVE",
            egress_mode="pc_tunnel",
            device_profile_name=f"prof_{spc_u}",
            device_model="SM-S918B",
            device_android_id="95352996d50ca3be",
            enabled=True,
        )
        db_session.add(acc)
        await db_session.flush()
        await db_session.refresh(acc)
    await db_session.commit()
    return acc


# =============================================================================
# TC-W8.1: Hide play_url/play_api_url in Browser APIs + Desktop Download Still Uses PG URL
# =============================================================================


@pytest.mark.asyncio
async def test_tc_w8_1_library_hides_play_urls_and_download_rpc_dispatches_from_pg(
    w8_bundle: tuple[FastAPI, AsyncClient, _FakeW8TunnelHub, _FakeW8Crawler, MatcherEngine],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    _, client, tunnel, _, _ = w8_bundle
    user, token, _ = await create_verified_user(email="w8_tc1@test.local", plan_code="vip1")
    hdr = {"Authorization": f"Bearer {token}"}
    tunnel.online_machines.add((str(user.id), "pc-w8-1"))

    secret_mp4 = f"https://v16-web-origin.tiktokcdn.com/secret/{LONG_VID_A}.mp4?x=1"
    secret_play_api = f"https://www.tiktok.com/aweme/v1/play/?item_id={LONG_VID_A}&sig=raw"
    async with with_tenant_tx(db_session, user.id):
        ch = TiktokChannel(user_id=user.id, handle="w8shop")
        db_session.add(ch)
        await db_session.flush()
        vid = TiktokVideo(
            user_id=user.id,
            channel_id=ch.id,
            video_id=LONG_VID_A,
            description="Wave 8 Secret Play URL Test",
            cover_url="https://p16.tiktokcdn.com/cover_w8.jpg",
            play_url=secret_mp4,
            play_api_url=secret_play_api,
            local_status="REMOTE",
        )
        db_session.add(vid)
        await db_session.flush()
    await db_session.commit()

    # 1. GET /library/videos omits play_url & play_api_url, exposes has_playable_url=True
    lib_res = await client.get("/api/v3/library/videos", headers=hdr)
    assert lib_res.status_code == 200
    items = lib_res.json()["items"]
    assert len(items) == 1
    assert "play_url" not in items[0]
    assert "play_api_url" not in items[0]
    assert items[0]["has_playable_url"] is True
    assert secret_mp4 not in lib_res.text
    assert secret_play_api not in lib_res.text

    # 2. Both /refresh and /refresh-url omit play_url & play_api_url while updating PG
    for endpoint in (
        f"/api/v3/library/videos/{LONG_VID_A}/refresh",
        f"/api/v3/library/videos/{LONG_VID_A}/refresh-url",
    ):
        ref_res = await client.post(endpoint, headers=hdr, json={})
        assert ref_res.status_code == 200, ref_res.text
        body = ref_res.json()
        assert "play_url" not in body
        assert "play_api_url" not in body
        assert body["has_playable_url"] is True
        assert "v19-web-w8.tiktokcdn.com" not in ref_res.text

    # 3. POST /downloads still dispatches the refreshed MP4 URL from PostgreSQL to ShopeeVideo.exe
    dl_res = await client.post(
        "/api/v3/downloads",
        headers=hdr,
        json={"video_ids": [LONG_VID_A], "target_machine_id": "pc-w8-1"},
    )
    assert dl_res.status_code == 201, dl_res.text
    assert dl_res.json()["completed"] == 1
    dl_rpcs = [d for d in tunnel.dispatches if d["action"] == "download"]
    assert len(dl_rpcs) == 1
    assert dl_rpcs[0]["payload"]["cdn_url"].startswith(f"https://v19-web-w8.tiktokcdn.com/nowm/{LONG_VID_A}.mp4")


# =============================================================================
# TC-W8.2: Workflow-Bound Matching, Ownership RLS, PDP Images 0-Quota + 30/min RL
# =============================================================================


@pytest.mark.asyncio
async def test_tc_w8_2_workflow_bound_matching_pdp_zero_quota_rl_and_rls(
    w8_bundle: tuple[FastAPI, AsyncClient, _FakeW8TunnelHub, _FakeW8Crawler, MatcherEngine],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    _, client, _, _, matcher = w8_bundle
    user_a, tok_a, _ = await create_verified_user(email="w8_tc2_a@test.local", plan_code="vip2")
    user_b, tok_b, _ = await create_verified_user(email="w8_tc2_b@test.local", plan_code="vip2")
    hdr_a = {"Authorization": f"Bearer {tok_a}"}
    hdr_b = {"Authorization": f"Bearer {tok_b}"}

    acc_a = await _seed_shopee_acc(db_session, user_a.id, spc_u="8003609901")
    acc_b = await _seed_shopee_acc(db_session, user_b.id, spc_u="8003609902")

    async with with_tenant_tx(db_session, user_a.id):
        tp_a = TiktokProduct(
            user_id=user_a.id,
            product_id=LONG_PROD_A,
            title="Tenant A Product",
            cover_url="https://p16-oec-va.ibyteimg.com/w8_prod_a.jpg",
            images_json=["https://p16-oec-va.ibyteimg.com/w8_prod_a.jpg"],
        )
        db_session.add(tp_a)
        # Seed 32 owned ShopeeProducts for Tenant A so we can test 30 live PDP fetches/min -> 31st 429
        for idx in range(32):
            cur_item = str(int(LONG_ITEM_A) + idx)
            db_session.add(
                ShopeeProduct(
                    user_id=user_a.id,
                    external_id=f"{LONG_SHOP_A}_{cur_item}",
                    shop_id=LONG_SHOP_A,
                    item_id=cur_item,
                    title=f"Owned SP {idx}",
                    price_vnd=100000,
                    comm_rate=Decimal("0.1000"),
                    image_url="",
                    images_json=[],
                )
            )
        await db_session.flush()
    await db_session.commit()

    # 1. Raw image_url / image_b64 rejected at schema level (422 extra="forbid") on search & detect-boxes
    raw_b64 = base64.b64encode(_sample_png_bytes()).decode("ascii")
    for path in ("/api/v3/matching/search", "/api/v3/matching/detect-boxes"):
        r_url = await client.post(path, headers=hdr_a, json={"image_url": "https://evil.example/a.jpg"})
        assert r_url.status_code == 422, f"{path} accepted raw image_url: {r_url.text}"
        r_b64 = await client.post(path, headers=hdr_a, json={"image_b64": raw_b64})
        assert r_b64.status_code == 422, f"{path} accepted raw image_b64: {r_b64.text}"
        r_missing = await client.post(path, headers=hdr_a, json={})
        assert r_missing.status_code == 422, f"{path} accepted missing binding: {r_missing.text}"

    # 2. Cross-tenant FORCE RLS: Tenant B passing Tenant A's product_id gets 404
    r_cross_search = await client.post(
        "/api/v3/matching/search",
        headers=hdr_b,
        json={"tiktok_product_id": LONG_PROD_A, "mode": "image", "account_id": str(acc_b.id)},
    )
    assert r_cross_search.status_code == 404
    r_cross_boxes = await client.post(
        "/api/v3/matching/detect-boxes",
        headers=hdr_b,
        json={"tiktok_product_id": LONG_PROD_A, "account_id": str(acc_b.id)},
    )
    assert r_cross_boxes.status_code == 404

    # 3. GET /matching/shopee-item/{shop_id}/{item_id}/images requires ownership in user's shopee_products
    r_unowned = await client.get(f"/api/v3/matching/shopee-item/{LONG_SHOP_A}/999999999999999999/images", headers=hdr_a)
    assert r_unowned.status_code == 403
    r_cross_pdp = await client.get(f"/api/v3/matching/shopee-item/{LONG_SHOP_A}/{LONG_ITEM_A}/images", headers=hdr_b)
    assert r_cross_pdp.status_code == 403

    # 4. Owned live PDP fetch uses pure-Python MD5 -> 0 daily_api_units_limit deduction & 30 live/min RL
    live_calls = 0

    async def _fake_pdp_images(*_args: Any, item_id: str, **_kwargs: Any) -> list[str]:
        nonlocal live_calls
        live_calls += 1
        return [f"https://down-vn.img.susercontent.com/file/pdp_{item_id}_1.jpg"]

    matcher.fetch_shopee_pdp_images = _fake_pdp_images  # type: ignore[method-assign]

    for idx in range(30):
        item_str = str(int(LONG_ITEM_A) + idx)
        resp = await client.get(f"/api/v3/matching/shopee-item/{LONG_SHOP_A}/{item_str}/images", headers=hdr_a)
        assert resp.status_code == 200, f"Live PDP #{idx + 1} failed: {resp.text}"
        assert resp.json()["source"] == "pdp"
    assert live_calls == 30

    # 31st live PDP within 60s MUST be rate-limited (429 RATE_LIMIT_EXCEEDED)
    r_pdp_31 = await client.get(
        f"/api/v3/matching/shopee-item/{LONG_SHOP_A}/{int(LONG_ITEM_A) + 30}/images",
        headers=hdr_a,
    )
    assert r_pdp_31.status_code == 429
    assert r_pdp_31.json()["error"]["code"] == ErrorCode.RATE_LIMIT_EXCEEDED

    # Confirm 0 Shopee quota units were deducted by all 30 live PDP MD5 fetches!
    snap_a = await quota_guard.get_user_quota_snapshot(db_session, user_a)
    assert snap_a["shopee_requests_used"] == 0
    assert snap_a["total_api_units_used"] == 0

    # 5. POST /matching/refresh-commissions blocks unowned / cross-tenant items (403) and allows owned (200)
    r_comm_unowned = await client.post(
        "/api/v3/matching/refresh-commissions",
        headers=hdr_a,
        json={"account_id": str(acc_a.id), "items": [{"shop_id": LONG_SHOP_A, "item_id": "999999999999999999"}]},
    )
    assert r_comm_unowned.status_code == 403
    r_comm_cross = await client.post(
        "/api/v3/matching/refresh-commissions",
        headers=hdr_b,
        json={"account_id": str(acc_b.id), "items": [{"shop_id": LONG_SHOP_A, "item_id": LONG_ITEM_A}]},
    )
    assert r_comm_cross.status_code == 403
    r_comm_ok = await client.post(
        "/api/v3/matching/refresh-commissions",
        headers=hdr_a,
        json={"account_id": str(acc_a.id), "items": [{"shop_id": LONG_SHOP_A, "item_id": LONG_ITEM_A}]},
    )
    assert r_comm_ok.status_code == 200, r_comm_ok.text
    assert r_comm_ok.json()["updated_count"] == 1


# =============================================================================
# TC-W8.3: TikTok Exempt from daily_api_units_limit; Shopee Still Enforced
# =============================================================================


@pytest.mark.asyncio
async def test_tc_w8_3_tiktok_exempt_from_daily_api_units_limit_shopee_capped(
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    user, _, _ = await create_verified_user(email="w8_tc3@test.local", plan_code="free")

    # 35 TikTok requests (> free limit 30) all succeed and do NOT consume daily_api_units_limit
    for _ in range(35):
        res = await quota_guard.reserve_api_unit(db_session, user, provider="tiktok", action="tiktok.crawl")
        await quota_guard.commit_ledger(db_session, res, status_code=200, latency_ms=20)

    snap_mid = await quota_guard.get_user_quota_snapshot(db_session, user)
    assert snap_mid["tiktok_requests_used"] == 35
    assert snap_mid["shopee_requests_used"] == 0
    assert snap_mid["total_api_units_used"] == 0

    # 30 Shopee requests fill the exact free daily_api_units_limit=30
    for _ in range(30):
        res = await quota_guard.reserve_api_unit(
            db_session, user, provider="shopee", action="shopee.search", is_signed=True
        )
        await quota_guard.commit_ledger(db_session, res, status_code=200, latency_ms=50)

    # 31st Shopee request blocked with 429 API_QUOTA_EXCEEDED
    with pytest.raises(AppError) as exc_info:
        await quota_guard.reserve_api_unit(db_session, user, provider="shopee", action="shopee.search")
    assert exc_info.value.status_code == 429
    assert exc_info.value.code == ErrorCode.API_QUOTA_EXCEEDED

    # 36th TikTok request STILL succeeds even while Shopee quota is maxed out!
    tt_36 = await quota_guard.reserve_api_unit(db_session, user, provider="tiktok", action="tiktok.crawl")
    await quota_guard.commit_ledger(db_session, tt_36, status_code=200, latency_ms=20)
    snap_end = await quota_guard.get_user_quota_snapshot(db_session, user)
    assert snap_end["tiktok_requests_used"] == 36
    assert snap_end["shopee_requests_used"] == 30
    assert snap_end["total_api_units_used"] == 30


# =============================================================================
# TC-W8.4: TikTok Fair-Use 3 Redis Gates (Daily New Ch, Cooldown + Admin Exempt, Hourly)
# =============================================================================


@pytest.mark.asyncio
async def test_tc_w8_4_tiktok_fairuse_three_redis_gates_and_admin_exempt(
    w8_bundle: tuple[FastAPI, AsyncClient, _FakeW8TunnelHub, _FakeW8Crawler, MatcherEngine],
    create_verified_user: UserFactory,
    create_admin_user: AdminFactory,
    db_session: AsyncSession,
) -> None:
    _, client, _, _, _ = w8_bundle
    user, tok_u, _ = await create_verified_user(email="w8_tc4_u@test.local", plan_code="free")
    vip_exempt, tok_exempt, _ = await create_verified_user(email="w8_tc4_vip_exempt@test.local", plan_code="vip3")
    _, tok_adm, _ = await create_admin_user(email="w8_tc4_adm@test.local", role="super_admin")
    hdr_u = {"Authorization": f"Bearer {tok_u}"}
    hdr_exempt = {"Authorization": f"Bearer {tok_exempt}"}
    hdr_adm = {"Authorization": f"Bearer {tok_adm}"}

    # Gate 1: free plan has max_new_channels_per_day=3; deleting channels NEVER refunds daily creation slots!
    created_ids: list[str] = []
    for idx in range(3):
        r = await client.post("/api/v3/channels", headers=hdr_u, json={"handle": f"@w8fair_{idx}"})
        assert r.status_code == 201, r.text
        created_ids.append(r.json()["id"])

    # Hard-delete 2 channels (active count drops to 1 < max_tiktok_channels=3)
    for cid in created_ids[:2]:
        rd = await client.delete(f"/api/v3/channels/{cid}?hard=true", headers=hdr_u)
        assert rd.status_code == 200

    # 4th new channel today MUST fail with 429 CHANNEL_DAILY_CREATE_LIMIT
    r_4th = await client.post("/api/v3/channels", headers=hdr_u, json={"handle": "@w8fair_4th"})
    assert r_4th.status_code == 429
    assert r_4th.json()["error"]["code"] == ErrorCode.CHANNEL_DAILY_CREATE_LIMIT

    # Bulk-import also respects Gate 1 (returns 429 CHANNEL_DAILY_CREATE_LIMIT when daily cap exhausted)
    r_bulk = await client.post("/api/v3/channels/bulk-import", headers=hdr_u, json={"handles": ["@w8bulk_extra"]})
    assert r_bulk.status_code == 429
    assert r_bulk.json()["error"]["code"] == ErrorCode.CHANNEL_DAILY_CREATE_LIMIT

    # Gate 2: Cooldown per channel (180s on free); Admin grants cooldown=0 via custom_limits_json
    ch_id = created_ids[2]
    c1 = await client.post(f"/api/v3/channels/{ch_id}/crawl", headers=hdr_u, json={})
    assert c1.status_code == 200, c1.text
    c2 = await client.post(f"/api/v3/channels/{ch_id}/crawl", headers=hdr_u, json={})
    assert c2.status_code == 429
    assert c2.json()["error"]["code"] == ErrorCode.CRAWL_COOLDOWN
    assert c2.json()["error"]["details"]["retry_after_sec"] > 0

    r_exempt = await client.patch(
        f"/api/v3/admin/users/{vip_exempt.id}/plan",
        headers=hdr_adm,
        json={"custom_limits": {"tiktok_crawl_cooldown_sec": 0}},
    )
    assert r_exempt.status_code == 200, r_exempt.text
    exempt_ch = (await client.post("/api/v3/channels", headers=hdr_exempt, json={"handle": "@w8exempt_ch"})).json()["id"]
    assert (await client.post(f"/api/v3/channels/{exempt_ch}/crawl", headers=hdr_exempt, json={})).status_code == 200
    assert (await client.post(f"/api/v3/channels/{exempt_ch}/crawl", headers=hdr_exempt, json={})).status_code == 200

    # Gate 3: Hourly crawl limit (set custom_limits tiktok_crawls_per_hour=2 on fresh user)
    u_hr, tok_hr, _ = await create_verified_user(email="w8_tc4_hr@test.local", plan_code="vip1")
    hdr_hr = {"Authorization": f"Bearer {tok_hr}"}
    r_ov = await client.patch(
        f"/api/v3/admin/users/{u_hr.id}/plan",
        headers=hdr_adm,
        json={"custom_limits": {"tiktok_crawls_per_hour": 2}},
    )
    assert r_ov.status_code == 200
    ch_hr_ids = [
        (await client.post("/api/v3/channels", headers=hdr_hr, json={"handle": f"@w8hr_{i}"})).json()["id"]
        for i in range(3)
    ]
    assert (await client.post(f"/api/v3/channels/{ch_hr_ids[0]}/crawl", headers=hdr_hr, json={})).status_code == 200
    assert (await client.post(f"/api/v3/channels/{ch_hr_ids[1]}/crawl", headers=hdr_hr, json={})).status_code == 200
    c_hr_3 = await client.post(f"/api/v3/channels/{ch_hr_ids[2]}/crawl", headers=hdr_hr, json={})
    assert c_hr_3.status_code == 429
    assert c_hr_3.json()["error"]["code"] == ErrorCode.CRAWL_HOURLY_LIMIT


# =============================================================================
# TC-W8.5: SecurityGuardMiddleware (Anti-Replay, Timestamp Skew, Strict, Tiered RL)
# =============================================================================


@pytest.mark.asyncio
async def test_tc_w8_5_security_guard_anti_replay_timestamp_strict_and_tiered_rl(
    w8_bundle: tuple[FastAPI, AsyncClient, _FakeW8TunnelHub, _FakeW8Crawler, MatcherEngine],
    create_verified_user: UserFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, client, _, _, _ = w8_bundle
    _, tok_u, _ = await create_verified_user(email="w8_tc5@test.local", plan_code="vip2")
    base_hdr = {"Authorization": f"Bearer {tok_u}"}

    # 1. Duplicate X-Request-Id -> 409 REPLAY_DETECTED
    now_ts = str(int(time.time()))
    dup_req_id = f"req-w8-{uuid.uuid4().hex}"
    r1 = await client.post(
        "/api/v3/channels",
        headers={**base_hdr, "X-Request-Id": dup_req_id, "X-Request-Timestamp": now_ts},
        json={"handle": "@w8replay1"},
    )
    assert r1.status_code == 201
    r2 = await client.post(
        "/api/v3/channels",
        headers={**base_hdr, "X-Request-Id": dup_req_id, "X-Request-Timestamp": now_ts},
        json={"handle": "@w8replay2"},
    )
    assert r2.status_code == 409
    assert r2.json()["error"]["code"] == ErrorCode.REPLAY_DETECTED

    # 2. Skewed X-Request-Timestamp (> ±90s) -> 400 REQUEST_TIMESTAMP_EXPIRED
    r_old = await client.post(
        "/api/v3/channels",
        headers={**base_hdr, "X-Request-Id": f"req-old-{uuid.uuid4().hex}", "X-Request-Timestamp": str(int(time.time()) - 120)},
        json={"handle": "@w8old"},
    )
    assert r_old.status_code == 400
    assert r_old.json()["error"]["code"] == ErrorCode.REQUEST_TIMESTAMP_EXPIRED

    # 3. Retry with same Idempotency-Key + NEW X-Request-Id passes SecurityGuard cleanly
    idem = f"idem-w8-{uuid.uuid4().hex}"
    r_id1 = await client.put(
        "/api/v3/channels/fallback-cookie",
        headers={
            **base_hdr,
            "Idempotency-Key": idem,
            "X-Request-Id": f"req-id1-{uuid.uuid4().hex}",
            "X-Request-Timestamp": str(int(time.time())),
        },
        json={"cookie": "sessionid=abc"},
    )
    assert r_id1.status_code == 200
    r_id2 = await client.put(
        "/api/v3/channels/fallback-cookie",
        headers={
            **base_hdr,
            "Idempotency-Key": idem,
            "X-Request-Id": f"req-id2-{uuid.uuid4().hex}",
            "X-Request-Timestamp": str(int(time.time())),
        },
        json={"cookie": "sessionid=abc"},
    )
    assert r_id2.status_code == 200

    # 4. ANTI_REPLAY_STRICT=true rejects missing headers on normal writes, exempts /auth/refresh & /desktop/pair/exchange
    monkeypatch.setenv("ANTI_REPLAY_STRICT", "true")
    clear_settings_cache()
    try:
        r_missing = await client.post("/api/v3/channels", headers=base_hdr, json={"handle": "@w8strict"})
        assert r_missing.status_code == 400
        assert r_missing.json()["error"]["code"] == ErrorCode.REQUEST_TIMESTAMP_EXPIRED

        # Exempt routes must NOT return 400 REQUEST_TIMESTAMP_EXPIRED / missing X-Request-Id
        r_ref = await client.post("/api/v3/auth/refresh")
        assert r_ref.status_code == 401
        r_pair = await client.post("/api/v3/desktop/pair/exchange", json={"code": "INVALID", "machine_id": "pc-1", "hostname": "PC"})
        assert r_pair.status_code != 400 or r_pair.json()["error"]["code"] != ErrorCode.REQUEST_TIMESTAMP_EXPIRED
    finally:
        monkeypatch.setenv("ANTI_REPLAY_STRICT", "false")
        clear_settings_cache()

    # 5. Tiered per-user rate-limits: bulk_actions=15/min, shopee_heavy=30/min
    for idx in range(15):
        rb = await client.post("/api/v3/downloads", headers=base_hdr, json={"video_ids": []})
        assert rb.status_code != 429, f"bulk #{idx + 1} rate-limited too early"
    rb_16 = await client.post("/api/v3/downloads", headers=base_hdr, json={"video_ids": []})
    assert rb_16.status_code == 429
    assert rb_16.json()["error"]["code"] == ErrorCode.RATE_LIMIT_EXCEEDED
    assert rb_16.json()["error"]["details"]["tier"] == "bulk_actions"

    for idx in range(30):
        rs = await client.post("/api/v3/matching/search", headers=base_hdr, json={})
        assert rs.status_code != 429, f"shopee_heavy #{idx + 1} rate-limited too early"
    rs_31 = await client.post("/api/v3/matching/search", headers=base_hdr, json={})
    assert rs_31.status_code == 429
    assert rs_31.json()["error"]["code"] == ErrorCode.RATE_LIMIT_EXCEEDED
    assert rs_31.json()["error"]["details"]["tier"] == "shopee_heavy"


# =============================================================================
# TC-W8.6: Instant JWT Revocation (Logout, Change Password, Reset Password, Admin Suspend)
# =============================================================================


@pytest.mark.asyncio
async def test_tc_w8_6_instant_jti_revocation_on_logout_pw_change_reset_and_suspend(
    async_client: AsyncClient,
    create_verified_user: UserFactory,
    create_admin_user: AdminFactory,
    db_session: AsyncSession,
) -> None:
    user, _, pwd = await create_verified_user(email="w8_tc6@test.local", plan_code="vip1")
    _, admin_tok, _ = await create_admin_user(email="w8_tc6_adm@test.local", role="super_admin")

    # 1. Logout immediately revokes access token via Redis jti
    lg1 = await async_client.post("/api/v3/auth/login", json={"email": user.email, "password": pwd})
    assert lg1.status_code == 200
    tok1 = lg1.json()["access_token"]
    assert (await async_client.get("/api/v3/auth/me", headers={"Authorization": f"Bearer {tok1}"})).status_code == 200

    lo = await async_client.post("/api/v3/auth/logout", headers={"Authorization": f"Bearer {tok1}"})
    assert lo.status_code == 200
    me_after_lo = await async_client.get("/api/v3/auth/me", headers={"Authorization": f"Bearer {tok1}"})
    assert me_after_lo.status_code == 401
    assert me_after_lo.json()["error"]["code"] == ErrorCode.TOKEN_REVOKED

    # 2. Change password revokes all existing user tokens via user_tokens_revoked_before
    lg2 = await async_client.post("/api/v3/auth/login", json={"email": user.email, "password": pwd})
    tok2 = lg2.json()["access_token"]
    new_pwd = "NewStrongPass456!"
    cp = await async_client.post(
        "/api/v3/auth/change-password",
        headers={"Authorization": f"Bearer {tok2}"},
        json={"current_password": pwd, "new_password": new_pwd},
    )
    assert cp.status_code == 200, cp.text
    me_after_cp = await async_client.get("/api/v3/auth/me", headers={"Authorization": f"Bearer {tok2}"})
    assert me_after_cp.status_code == 401
    assert me_after_cp.json()["error"]["code"] == ErrorCode.TOKEN_REVOKED

    # 3. Forgot + Reset password revokes existing access token immediately
    await asyncio.sleep(0.02)
    lg3 = await async_client.post("/api/v3/auth/login", json={"email": user.email, "password": new_pwd})
    assert lg3.status_code == 200
    tok3 = lg3.json()["access_token"]
    assert (await async_client.get("/api/v3/auth/me", headers={"Authorization": f"Bearer {tok3}"})).status_code == 200

    fp = await async_client.post("/api/v3/auth/forgot-password", json={"email": user.email})
    assert fp.status_code == 200
    outbox = (
        await db_session.execute(
            select(EmailOutbox).where(EmailOutbox.to_email == user.email).order_by(EmailOutbox.created_at.desc())
        )
    ).scalars().first()
    assert outbox is not None
    otp_match = re.search(r"\b(\d{6})\b", outbox.body_preview)
    assert otp_match is not None
    reset_pwd = "ResetStrongPass789!"
    rp = await async_client.post(
        "/api/v3/auth/reset-password",
        json={"email": user.email, "code": otp_match.group(1), "new_password": reset_pwd},
    )
    assert rp.status_code == 200, rp.text
    me_after_rp = await async_client.get("/api/v3/auth/me", headers={"Authorization": f"Bearer {tok3}"})
    assert me_after_rp.status_code == 401
    assert me_after_rp.json()["error"]["code"] == ErrorCode.TOKEN_REVOKED

    # 4. Admin suspend revokes existing access token immediately
    await asyncio.sleep(0.02)
    lg4 = await async_client.post("/api/v3/auth/login", json={"email": user.email, "password": reset_pwd})
    assert lg4.status_code == 200
    tok4 = lg4.json()["access_token"]
    assert (await async_client.get("/api/v3/auth/me", headers={"Authorization": f"Bearer {tok4}"})).status_code == 200

    susp = await async_client.patch(
        f"/api/v3/admin/users/{user.id}/plan",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={"is_suspended": True},
    )
    assert susp.status_code == 200
    me_after_susp = await async_client.get("/api/v3/auth/me", headers={"Authorization": f"Bearer {tok4}"})
    assert me_after_susp.status_code == 401
    assert me_after_susp.json()["error"]["code"] == ErrorCode.TOKEN_REVOKED


# =============================================================================
# TC-W8.7: Refresh Token Reuse Outside Grace -> Revoke All Sessions + WS + WARNING Event
# =============================================================================


@pytest.mark.asyncio
async def test_tc_w8_7_refresh_token_reuse_revokes_all_sessions_ws_and_logs_warning(
    async_client: AsyncClient,
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    user, _, pwd = await create_verified_user(email="w8_tc7@test.local", plan_code="vip1")
    tunnel_spy = _SpyHub()
    rt_spy = _SpyHub()
    app.state.tunnel_hub = tunnel_spy
    app.state.realtime_hub = rt_spy
    try:
        # Open 2 sessions for the user
        lg1 = await async_client.post("/api/v3/auth/login", json={"email": user.email, "password": pwd})
        assert lg1.status_code == 200
        old_refresh_1 = lg1.cookies.get(REFRESH_COOKIE_NAME)
        assert old_refresh_1

        lg2 = await async_client.post("/api/v3/auth/login", json={"email": user.email, "password": pwd})
        assert lg2.status_code == 200
        tok2 = lg2.json()["access_token"]

        # Rotate session 1
        async_client.cookies.clear()
        async_client.cookies.set(REFRESH_COOKIE_NAME, old_refresh_1)
        rot = await async_client.post("/api/v3/auth/refresh")
        assert rot.status_code == 200

        # Backdate rotated_at strictly outside the 5s grace window
        async with with_tenant_tx(db_session, user.id):
            rows = (
                await db_session.execute(
                    select(UserSession).where(UserSession.user_id == user.id, UserSession.rotated_at.is_not(None))
                )
            ).scalars().all()
            assert len(rows) >= 1
            for s in rows:
                s.rotated_at = datetime.now(UTC) - timedelta(seconds=30)
            await db_session.flush()
        await db_session.commit()

        # Replay old_refresh_1 outside grace window -> triggers full compromise containment!
        async_client.cookies.clear()
        async_client.cookies.set(REFRESH_COOKIE_NAME, old_refresh_1)
        reuse = await async_client.post("/api/v3/auth/refresh")
        assert reuse.status_code == 401

        # All sessions of the user are revoked
        db_session.expire_all()
        async with with_tenant_tx(db_session, user.id):
            all_sess = (await db_session.execute(select(UserSession).where(UserSession.user_id == user.id))).scalars().all()
            assert len(all_sess) >= 2
            assert all(s.revoked_at is not None for s in all_sess)

            # ActivityEvent WARNING logged
            events = (
                await db_session.execute(
                    select(ActivityEvent).where(
                        ActivityEvent.user_id == user.id,
                        ActivityEvent.level == "WARNING",
                        ActivityEvent.action_status == "REFRESH_TOKEN_REUSE",
                    )
                )
            ).scalars().all()
            assert len(events) >= 1

        # Both WS hubs disconnected & existing access token from session 2 revoked immediately
        assert user.id in tunnel_spy.disconnected
        assert user.id in rt_spy.disconnected
        me2 = await async_client.get("/api/v3/auth/me", headers={"Authorization": f"Bearer {tok2}"})
        assert me2.status_code == 401
        assert me2.json()["error"]["code"] == ErrorCode.TOKEN_REVOKED
    finally:
        app.state.tunnel_hub = None
        app.state.realtime_hub = None


# =============================================================================
# TC-W8.8: Duplicate (user_id, machine_id) on /ws/desktop Closes Old Socket with 4009
# =============================================================================


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.mark.asyncio
async def test_tc_w8_8_ws_desktop_duplicate_machine_id_closes_old_with_4009(
    create_verified_user: UserFactory,
) -> None:
    user, token, _ = await create_verified_user(email="w8_tc8@test.local", plan_code="vip1")

    live_app = create_app()
    tunnel_hub = TunnelHub()
    realtime_hub = RealtimeHub()
    live_app.state.tunnel_hub = tunnel_hub
    live_app.state.realtime_hub = realtime_hub

    port = _find_free_port()
    config = uvicorn.Config(live_app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    srv_task = asyncio.create_task(server.serve())
    try:
        # Wait for uvicorn server startup
        for _ in range(50):
            if server.started:
                break
            await asyncio.sleep(0.05)
        assert server.started

        base_http = f"http://127.0.0.1:{port}"
        base_ws = f"ws://127.0.0.1:{port}"

        async with AsyncClient(base_url=base_http) as client:
            code_res = await client.post(
                "/api/v3/desktop/pair-code",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert code_res.status_code == 200, code_res.text
            pair_code = code_res.json()["code"]

            ex_res = await client.post(
                "/api/v3/desktop/pair/exchange",
                json={"code": pair_code, "machine_id": "pc-w8-dup", "hostname": "PC-W8-DUP"},
            )
            assert ex_res.status_code == 200, ex_res.text
            dev_tok = ex_res.json()["device_token"]

        ws_headers = {
            "Authorization": f"Bearer {dev_tok}",
            "X-Preview-Token": "prev_tok_w8",
            "X-Preview-Addr": "http://127.0.0.1:17890",
        }

        ws1 = await websockets.connect(f"{base_ws}/ws/desktop", additional_headers=ws_headers)
        try:
            # Wait briefly for ws1 registration
            for _ in range(30):
                if tunnel_hub.is_online(user.id, "pc-w8-dup"):
                    break
                await asyncio.sleep(0.05)
            assert tunnel_hub.is_online(user.id, "pc-w8-dup")

            # Connect second socket with exact same (user_id, machine_id) -> old ws1 must close with code 4009!
            async with websockets.connect(f"{base_ws}/ws/desktop", additional_headers=ws_headers) as ws2:
                closed_code: int | None = None
                try:
                    async for _ in ws1:
                        pass
                except websockets.exceptions.ConnectionClosed as cc:
                    closed_code = cc.rcvd.code if cc.rcvd is not None else cc.code
                if closed_code is None:
                    closed_code = ws1.close_code
                assert closed_code == 4009, f"Expected close code 4009 on replaced desktop WS, got {closed_code}"

                # Second socket remains healthy & online
                await ws2.send(json.dumps({"type": "ping"}))
                pong = json.loads(await asyncio.wait_for(ws2.recv(), timeout=3.0))
                assert pong.get("type") == "pong"
                assert tunnel_hub.is_online(user.id, "pc-w8-dup") is True
        finally:
            with contextlib.suppress(Exception):
                await ws1.close()
    finally:
        server.should_exit = True
        with contextlib.suppress(Exception):
            await asyncio.wait_for(srv_task, timeout=5.0)


# =============================================================================
# TC-W8.9: Migration 002 Roundtrip + Admin Plans CRUD + Custom Limits + Abuse Flags
# =============================================================================


@pytest.mark.asyncio
async def test_tc_w8_9_migration_002_admin_plans_custom_limits_and_abuse_flags(
    async_client: AsyncClient,
    create_verified_user: UserFactory,
    create_admin_user: AdminFactory,
    db_session: AsyncSession,
    migrator_session: AsyncSession,
) -> None:
    # 1. Verify Migration 002 downgrade -> upgrade roundtrip via sync psycopg driver (`svs_migrator`)
    mig_url = get_test_migration_url()
    assert "postgresql+psycopg://" in mig_url
    env = os.environ.copy()
    env["MIGRATION_DATABASE_URL"] = mig_url

    p_down = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "alembic", "downgrade", "001_initial_v3_schema"],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
    )
    assert p_down.returncode == 0, f"Alembic downgrade 001 failed:\n{p_down.stdout}"

    p_up = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
    )
    assert p_up.returncode == 0, f"Alembic upgrade head failed:\n{p_up.stdout}"

    # Verify schema invariants after roundtrip: 33 tables, 24 FORCE RLS, 17 SECURITY DEFINER, rev=005
    ver = (await migrator_session.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
    assert ver == "005_admin_separation_schema"
    counts = (
        await migrator_session.execute(
            text(
                """
                SELECT
                    (SELECT count(*) FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'alembic_version'),
                    (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                     WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relrowsecurity AND c.relforcerowsecurity),
                    (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                     WHERE n.nspname = 'public' AND p.prosecdef IS TRUE)
                """
            )
        )
    ).one()
    assert tuple(int(x) for x in counts) == (33, 24, 17)

    # 2. Admin creates new plan `agency` & updates Fair-Use parameters + duration_days
    _, admin_tok, _ = await create_admin_user(email="w8_tc9_adm@test.local", role="super_admin")
    u_a, _, _ = await create_verified_user(email="w8_tc9_a@test.local", plan_code="free")
    u_b, _, _ = await create_verified_user(email="w8_tc9_b@test.local", plan_code="free")
    hdr_adm = {"Authorization": f"Bearer {admin_tok}"}

    r_create_plan = await async_client.post(
        "/api/v3/admin/plans",
        headers=hdr_adm,
        json={
            "code": "agency",
            "display_name": "Agency Pro",
            "max_shopee_accounts": 25,
            "daily_publish_per_account": 80,
            "daily_api_units_limit": 8000,
            "max_tiktok_channels": 200,
            "max_desktop_devices": 10,
            "price_vnd_monthly": 2990000,
            "max_new_channels_per_day": 60,
            "tiktok_crawl_cooldown_sec": 45,
            "tiktok_crawls_per_hour": 120,
        },
    )
    assert r_create_plan.status_code == 201, r_create_plan.text
    assert r_create_plan.json()["code"] == "agency"
    assert r_create_plan.json()["max_new_channels_per_day"] == 60
    assert r_create_plan.json()["tiktok_crawl_cooldown_sec"] == 45

    r_patch_plan = await async_client.patch(
        "/api/v3/admin/plans/agency",
        headers=hdr_adm,
        json={"daily_api_units_limit": 9000, "tiktok_crawl_cooldown_sec": 30},
    )
    assert r_patch_plan.status_code == 200, r_patch_plan.text
    assert r_patch_plan.json()["daily_api_units_limit"] == 9000
    assert r_patch_plan.json()["tiktok_crawl_cooldown_sec"] == 30

    # 3. Assign both users to `agency`, then apply custom_limits ONLY to user A
    assert (
        await async_client.patch(f"/api/v3/admin/users/{u_b.id}/plan", headers=hdr_adm, json={"plan_code": "agency"})
    ).status_code == 200
    r_ov_a = await async_client.patch(
        f"/api/v3/admin/users/{u_a.id}/plan",
        headers=hdr_adm,
        json={
            "plan_code": "agency",
            "custom_limits": {"daily_api_units_limit": 77, "max_new_channels_per_day": 9},
        },
    )
    assert r_ov_a.status_code == 200, r_ov_a.text
    assert r_ov_a.json()["user"]["custom_limits_json"] == {
        "daily_api_units_limit": 77,
        "max_new_channels_per_day": 9,
    }

    db_session.expire_all()
    u_a_fresh = await db_session.get(User, u_a.id)
    u_b_fresh = await db_session.get(User, u_b.id)
    assert u_a_fresh is not None and u_b_fresh is not None

    eff_a = await quota_guard.resolve_effective_plan(db_session, u_a_fresh)
    eff_b = await quota_guard.resolve_effective_plan(db_session, u_b_fresh)
    assert eff_a.daily_api_units_limit == 77
    assert eff_a.max_new_channels_per_day == 9
    assert eff_a.tiktok_crawl_cooldown_sec == 30
    assert eff_b.daily_api_units_limit == 9000  # User B unaffected!
    assert eff_b.max_new_channels_per_day == 60

    # Expired plan falls back to `free` defaults even when custom_limits exist
    assert (
        await async_client.patch(
            f"/api/v3/admin/users/{u_a.id}/plan",
            headers=hdr_adm,
            json={"plan_expires_at": (datetime.now(UTC) - timedelta(days=1)).isoformat()},
        )
    ).status_code == 200
    db_session.expire_all()
    u_a_exp = await db_session.get(User, u_a.id)
    assert u_a_exp is not None
    eff_exp = await quota_guard.resolve_effective_plan(db_session, u_a_exp)
    assert eff_exp.plan_expired is True
    assert eff_exp.effective_plan_code == "free"
    assert eff_exp.daily_api_units_limit == 5000

    # Clear expiry & verify clear_custom_limits resets custom_limits_json to {}
    r_clr = await async_client.patch(
        f"/api/v3/admin/users/{u_a.id}/plan",
        headers=hdr_adm,
        json={"clear_plan_expiry": True, "clear_custom_limits": True},
    )
    assert r_clr.status_code == 200
    assert r_clr.json()["user"]["custom_limits_json"] == {}

    # 4. Verify all 3 abuse_flags[] signals appear on GET /api/v3/admin/users
    settings = get_settings()
    redis_q = get_redis_queue(settings)
    today_str = vn_today().isoformat()
    for _ in range(5):
        await record_abuse_event(u_a.id, "replay_or_rl", settings=settings)
    await redis_q.set(settings.prefixed_key(f"tiktok_new_ch:{u_a.id}:{today_str}"), "60", ex=3600)
    await record_abuse_event(u_a.id, "channel_cap_hit", settings=settings)

    # Seed 55 Shopee search units + 0 publishes in last 7 days for u_a
    async with with_tenant_tx(db_session, u_a.id):
        db_session.add(
            UsageDaily(
                user_id=u_a.id,
                usage_date=vn_today(),
                shopee_requests_used=55,
                shopee_signs_used=55,
                publish_total_used=0,
            )
        )
        db_session.add(
            ApiUsageLedger(
                user_id=u_a.id,
                usage_date=vn_today(),
                provider="shopee",
                action="matching.search",
                is_signed=True,
                units=55,
                status_code=200,
                latency_ms=40,
            )
        )
        await db_session.flush()
    await db_session.commit()

    r_users = await async_client.get(f"/api/v3/admin/users?search={u_a.email}", headers=hdr_adm)
    assert r_users.status_code == 200, r_users.text
    rows = r_users.json()["items"]
    assert len(rows) == 1
    flags = rows[0]["abuse_flags"]
    assert len(flags) == 3, f"Expected all 3 abuse flags, got {flags}"
    assert any("replay/rate-limit" in f for f in flags)
    assert any("chạm trần ngày" in f for f in flags)
    assert any("0 bài đăng trong 7 ngày" in f for f in flags)

    # 5. Plan duration_days (30d / permanent / custom), DELETE /admin/plans/{code}, and expired Free plan 403 gate
    r_del_free = await async_client.delete("/api/v3/admin/plans/free", headers=hdr_adm)
    assert r_del_free.status_code == 400

    r_dur_plan = await async_client.patch(
        "/api/v3/admin/plans/agency",
        headers=hdr_adm,
        json={"duration_days": 45},
    )
    assert r_dur_plan.status_code == 200
    assert r_dur_plan.json()["duration_days"] == 45

    r_apply_def = await async_client.patch(
        f"/api/v3/admin/users/{u_b.id}/plan",
        headers=hdr_adm,
        json={"plan_code": "agency", "apply_plan_default_duration": True},
    )
    assert r_apply_def.status_code == 200
    assert r_apply_def.json()["user"]["plan_expires_at"] is not None

    r_clr_dur = await async_client.patch(
        "/api/v3/admin/plans/agency",
        headers=hdr_adm,
        json={"clear_duration": True},
    )
    assert r_clr_dur.status_code == 200
    assert r_clr_dur.json()["duration_days"] is None

    r_del_agency = await async_client.delete("/api/v3/admin/plans/agency", headers=hdr_adm)
    assert r_del_agency.status_code == 200, r_del_agency.text
    assert r_del_agency.json()["deleted_code"] == "agency"
    assert r_del_agency.json()["reassigned_users_count"] >= 1

    # Expired Free plan itself must block API unit reservation with 403 PLAN_EXPIRED while keeping data intact
    await async_client.patch(
        f"/api/v3/admin/users/{u_b.id}/plan",
        headers=hdr_adm,
        json={"plan_code": "free", "plan_expires_at": (datetime.now(UTC) - timedelta(hours=2)).isoformat()},
    )
    db_session.expire_all()
    u_b_exp = await db_session.get(User, u_b.id)
    assert u_b_exp is not None
    with pytest.raises(AppError) as exc_free_exp:
        await quota_guard.reserve_api_unit(db_session, u_b_exp, provider="shopee", action="matching.search")
    assert exc_free_exp.value.status_code == 403
    assert exc_free_exp.value.code == ErrorCode.PLAN_EXPIRED

