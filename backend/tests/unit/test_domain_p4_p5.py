"""Unit & integration tests for P3_T1_be_domain_p4_p5: TC-4.1..4.3, TC-5.1..5.3, and RLS isolation."""

from __future__ import annotations

import base64
import io
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.errors import ErrorCode
from app.core.quota import vn_today
from app.core.security import encrypt_secret
from app.main import create_app
from app.models.matching import MatchAudit, ProductMatch, ShopeeProduct
from app.models.quota import ApiUsageLedger, UsageDaily
from app.models.shopee import ShopeeAccount
from app.models.studio import MediaAsset, MixPreset, RenderJob
from app.models.tiktok import TiktokChannel, TiktokProduct, TiktokVideo
from app.services.infra.egress_client import EgressClient
from app.services.infra.realtime_hub import RealtimeHub
from app.services.matching.search_engine import MatcherEngine
from app.services.shopee.gateway_timeline import ShopeeGateway
from app.services.tiktok.crawler_service import TiktokCrawlerService
from tests.conftest import UserFactory

LONG_VIDEO_ID = "7456789012345678917"  # 19-digit ID (> JS MAX_SAFE_INTEGER)
LONG_PRODUCT_ID = "1729384756192837465"  # 19-digit TikTok Shop product ID
LONG_SHOPEE_ITEM_ID = "2400081227198765431"  # 19-digit Shopee item_id
LONG_SHOPEE_SHOP_ID = "1067911943987654321"  # 19-digit Shopee shop_id

SAMPLE_COOKIE = "; ".join(
    f"{k}={v}"
    for k, v in {
        "SPC_U": "8003605475",
        "SPC_ST": "TestMobileToken_P4P5_123",
        "SPC_F": "abcdef123456",
        "SPC_CLIENTID": "cid_999",
        "SPC_EC": "ec_999",
        "csrftoken": "csrf_p4p5",
    }.items()
)


def _make_sample_png_b64(width: int = 400, height: int = 300) -> str:
    img = Image.new("RGB", (width, height), color=(220, 80, 40))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


class FakeSignerClient:
    def __init__(self) -> None:
        self.sign_calls: list[dict[str, Any]] = []

    async def sign_request(
        self,
        *,
        profile_name: str,
        url: str,
        body_b64: str = "",
    ) -> dict[str, Any]:
        self.sign_calls.append({"profile_name": profile_name, "url": url, "body_b64": body_b64})
        return {
            "ok": True,
            "headers": {
                "x-sap-ri": "aabbccddeeff",
                "af-ac-enc-dat": "QILING_SIGNED_PAYLOAD_H2",
                "af-ac-enc-sz-token": "SZ_TOKEN_H2",
                "sfid": "SFID_H2",
                "11223344": "d1",
                "55667788": "d2",
                "99aabbcc": "d3",
                "ddeeff00": "d4",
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
        return {"ok": True, "profile_name": profile_name, "b1_len": 76}


class FakeRealtimeHub(RealtimeHub):
    def __init__(self) -> None:
        super().__init__()
        self.events: list[tuple[str, str, dict[str, Any]]] = []

    async def emit(
        self,
        user_id: str | uuid.UUID,
        event: str,
        data: dict[str, Any] | None = None,
    ) -> int:
        self.events.append((str(user_id), event, dict(data or {})))
        return 1


class FakeDomainTunnelHub:
    """Simulates ShopeeVideo.exe JSON-RPC (exact Go client.go + TunnelHub flat data contracts)."""

    def __init__(self, *, fail_egress: bool = False) -> None:
        self.fail_egress = fail_egress
        self.dispatches: list[dict[str, Any]] = []
        self.online_machines: set[tuple[str, str]] = set()

    def is_online(self, user_id: str | uuid.UUID, machine_id: str) -> bool:
        return (str(user_id), machine_id) in self.online_machines

    def get_online_devices(self, user_id: str | uuid.UUID) -> list[dict[str, Any]]:
        uid = str(user_id)
        return [
            {"machine_id": mid, "hostname": mid, "connected_at": "2026-12-02T00:00:00+00:00", "online": True}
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
                "timeout_sec": timeout_sec,
            }
        )
        if self.fail_egress:
            raise RuntimeError("desktop_offline_simulated")

        if action == "download":
            asset_id = str(payload.get("asset_id") or "")
            cdn_url = str(payload.get("cdn_url") or "")
            if not asset_id or not cdn_url:
                raise RuntimeError(f"invalid download payload: asset_id={asset_id!r}, cdn_url={cdn_url!r}")
            return {
                "asset_id": asset_id,
                "file_size": 4_250_000,
                "md5": "d41d8cd98f00b204e9800998ecf8427e",
                "sha256": "e3b0c44298fc1c149afbf4c8996fb924",
                "duration_ms": 18500,
                "width": 1080,
                "height": 1920,
            }

        if action == "mix":
            src_asset = str(payload.get("src_asset_id") or "")
            dst_asset = str(payload.get("dst_asset_id") or "")
            options = payload.get("options")
            if not src_asset or not dst_asset or not isinstance(options, dict):
                raise RuntimeError("invalid mix payload: requires src_asset_id, dst_asset_id, options")
            return {
                "asset_id": dst_asset,
                "file_size": 4_110_000,
                "md5": "11112222333344445555666677778888",
                "sha256": "aaaabbbbccccddddeeeeffff00001111",
                "duration_ms": 18200,
                "width": 1080,
                "height": 1920,
                "fps": 30,
            }

        if action == "http_proxy":
            url = str(payload.get("url") or "")
            # TikTok 01: /embed/@handle
            if "tiktok.com/embed/@" in url:
                state = {
                    "source": {
                        "data": {
                            "/embed/@shopdemo": {
                                "userInfo": {
                                    "id": "6812345678901234567",
                                    "nickname": "Shop Demo VN",
                                    "avatarLarger": "https://p16-sign.tiktokcdn.com/avatar.jpg",
                                    "followerCount": 125000,
                                    "heartCount": 950000,
                                    "videoCount": 42,
                                },
                                "videoList": [{"id": LONG_VIDEO_ID}],
                            }
                        }
                    }
                }
                html = f'<html><script id="__FRONTITY_CONNECT_STATE__">{json.dumps(state)}</script></html>'
                return {
                    "status_code": 200,
                    "final_url": url,
                    "headers": {"content-type": ["text/html"]},
                    "set_cookies": ["ttwid=ttwid_embed_001; Path=/"],
                    "body_b64": base64.b64encode(html.encode("utf-8")).decode("ascii"),
                    "elapsed_ms": 55,
                }

            # TikTok 02: /@handle/video/{id} -> returns all 4 distinct cookies
            if "tiktok.com/@" in url and "/video/" in url:
                rehydration = {
                    "__DEFAULT_SCOPE__": {
                        "webapp.video-detail": {
                            "itemInfo": {
                                "itemStruct": {
                                    "id": LONG_VIDEO_ID,
                                    "desc": "Review áo polo nam mát lạnh #thoitrang",
                                    "createTime": 1730000000,
                                    "isECVideo": 1,
                                    "author": {
                                        "id": "6812345678901234567",
                                        "secUid": "MS4wLjABAAAA_TEST_SEC_UID_001",
                                        "nickname": "Shop Demo VN",
                                    },
                                    "video": {
                                        "duration": 18,
                                        "cover": "https://p16-sign.tiktokcdn.com/cover.jpg",
                                        "claInfo": {
                                            "captionInfos": [
                                                {
                                                    "urlList": [
                                                        f"https://www.tiktok.com/aweme/v1/play/?video_id=v09044g4&file_id=f123&item_id={LONG_VIDEO_ID}&format=webvtt&source=ASR&language=vi&version=1&signaturev3=SIGV3_ABC"
                                                    ]
                                                }
                                            ]
                                        },
                                    },
                                    "stats": {
                                        "playCount": 88000,
                                        "diggCount": 4200,
                                        "commentCount": 120,
                                        "shareCount": 85,
                                    },
                                }
                            }
                        }
                    }
                }
                html = f'<html><script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">{json.dumps(rehydration)}</script></html>'
                return {
                    "status_code": 200,
                    "final_url": url,
                    "headers": {"content-type": ["text/html"]},
                    "set_cookies": [
                        "tt_chain_token=chain_tok_111; Path=/; HttpOnly",
                        "ttwid=ttwid_val_222; Path=/",
                        "tt_csrf_token=csrf_val_333; Path=/",
                        "msToken=ms_val_444; Path=/",
                    ],
                    "body_b64": base64.b64encode(html.encode("utf-8")).decode("ascii"),
                    "elapsed_ms": 62,
                }

            # TikTok 03: /api/creator/item_list/
            if "tiktok.com/api/creator/item_list/" in url:
                inner_product_json = json.dumps(
                    {
                        "product_id": LONG_PRODUCT_ID,
                        "title": "Áo Polo Nam Cổ Bẻ Vải Cá Sấu Cao Cấp",
                        "seller_id": "7494123456789012345",
                        "price": 189000,
                        "img": ["https://p16-oec-va.ibyteimg.com/prod1.jpg"],
                        "categories": [{"name": "Thời trang nam"}, {"name": "Áo polo"}],
                    }
                )
                outer_anchor_json = json.dumps(
                    [
                        {
                            "type": 33,
                            "component_key": "anchor_shop",
                            "keyword": "Áo Polo Nam",
                            "extra": inner_product_json,
                        }
                    ]
                )
                body = {
                    "hasMore": False,
                    "itemList": [
                        {
                            "id": LONG_VIDEO_ID,
                            "desc": "Review áo polo nam mát lạnh #thoitrang",
                            "createTime": 1730000000,
                            "isECVideo": 1,
                            "video": {
                                "duration": 18,
                                "cover": "https://p16-sign.tiktokcdn.com/cover.jpg",
                            },
                            "stats": {
                                "playCount": 88000,
                                "diggCount": 4200,
                                "commentCount": 120,
                                "shareCount": 85,
                            },
                            "anchors": [{"type": 35, "extra": outer_anchor_json}],
                        }
                    ],
                }
                return {
                    "status_code": 200,
                    "final_url": url,
                    "headers": {"content-type": ["application/json"]},
                    "set_cookies": [],
                    "body_b64": base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                    "elapsed_ms": 75,
                }

            # TikTok 04: /aweme/v1/play/ -> 302 Location (NO body)
            if "tiktok.com/aweme/v1/play/" in url:
                return {
                    "status_code": 302,
                    "final_url": url,
                    "headers": {
                        "location": [f"https://v19-web-newkey.tiktokcdn.com/nowm/{LONG_VIDEO_ID}.mp4?sig=ok"]
                    },
                    "set_cookies": [],
                    "body_b64": "",
                    "elapsed_ms": 38,
                }

            # Shopee Cover Image Upload 07: /api/v2/biz/file/image (Unsigned) -> CDN file_id
            if "/api/v2/biz/file/image" in url:
                body = {"code": 0, "data": [{"file_id": "vn-11134207-cropped_tn"}]}
                return {
                    "status_code": 200,
                    "final_url": url,
                    "headers": {"content-type": ["application/json"]},
                    "set_cookies": [],
                    "body_b64": base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                    "elapsed_ms": 45,
                }

            # Public product image download (for image_url search without image_b64)
            if "cdn.example.com/" in url and url.endswith(".jpg"):
                return {
                    "status_code": 200,
                    "final_url": url,
                    "headers": {"content-type": ["image/png"]},
                    "set_cookies": [],
                    "body_b64": _make_sample_png_b64(400, 300),
                    "elapsed_ms": 30,
                }

            # Shopee Search 01: get_image_bounding_box
            if "/api/v4/search/get_image_bounding_box" in url:
                body = {
                    "error": 0,
                    "candidate_boxes": {
                        "list": [{"left": 10, "top": 12, "width": 160, "height": 120, "score": 0.95, "label": "Top"}]
                    },
                }
                return {
                    "status_code": 200,
                    "final_url": url,
                    "headers": {"content-type": ["application/json"]},
                    "set_cookies": [],
                    "body_b64": base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                    "elapsed_ms": 95,
                }

            # Shopee Search 02: image_search
            if "/api/v4/search/image_search/image_search" in url:
                body = {
                    "error": 0,
                    "data": {
                        "total_count": 1,
                        "items": [
                            {
                                "itemid": LONG_SHOPEE_ITEM_ID,
                                "shopid": LONG_SHOPEE_SHOP_ID,
                                "name": "Áo Polo Nam Cổ Bẻ Shopee Mall",
                                "price": 19900000000,
                                "historical_sold": 2400,
                                "is_mall": True,
                                "image": "vn-11134207-polo",
                            }
                        ],
                    },
                }
                return {
                    "status_code": 200,
                    "final_url": url,
                    "headers": {"content-type": ["application/json"]},
                    "set_cookies": [],
                    "body_b64": base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                    "elapsed_ms": 110,
                }

            # Shopee Search 03: unisearch/search
            if "/api/v4/unisearch/search" in url:
                body = {
                    "code": 0,
                    "data": {
                        "has_more": False,
                        "search_result": [
                            {
                                "item_info": {
                                    "item_id": LONG_SHOPEE_ITEM_ID,
                                    "shop_id": LONG_SHOPEE_SHOP_ID,
                                    "name": "Áo Polo Nam Cổ Bẻ Vải Cá Sấu Cao Cấp",
                                    "price": 19900000000,
                                    "sold": 2400,
                                    "rating_star": 4.9,
                                    "is_mall": True,
                                    "image": "vn-11134207-polo",
                                },
                                "affiliate": {
                                    "comm_rate": 12000,
                                    "offer_link": "https://shope.ee/offer_polo_1",
                                },
                            }
                        ],
                    },
                }
                return {
                    "status_code": 200,
                    "final_url": url,
                    "headers": {"content-type": ["application/json"]},
                    "set_cookies": [],
                    "body_b64": base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                    "elapsed_ms": 88,
                }

            # Shopee Commission 01: /api/v1/affiliate/item/list (Unsigned)
            if "/api/v1/affiliate/item/list" in url:
                body = {
                    "code": 0,
                    "msg": "",
                    "data": {
                        "items": [
                            {
                                "item": {
                                    "item_id": int(LONG_SHOPEE_ITEM_ID),
                                    "shop_id": int(LONG_SHOPEE_SHOP_ID),
                                    "name": "Áo Polo Nam Cổ Bẻ Vải Cá Sấu Cao Cấp",
                                    "price": 18500000000,
                                    "currency": "VND",
                                },
                                "affiliate": {
                                    "comm_rate": 15000,
                                },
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
                    "elapsed_ms": 60,
                }

        return {"status_code": 404, "final_url": "", "headers": {}, "set_cookies": [], "body_b64": "", "elapsed_ms": 10}


@pytest_asyncio.fixture
async def domain_app_bundle() -> AsyncIterator[
    tuple[FastAPI, AsyncClient, FakeDomainTunnelHub, FakeSignerClient, FakeRealtimeHub]
]:
    app = create_app()
    tunnel = FakeDomainTunnelHub()
    signer = FakeSignerClient()
    realtime = FakeRealtimeHub()
    egress = EgressClient(tunnel_hub=tunnel)
    gateway = ShopeeGateway(egress_client=egress, signer_client=signer)
    crawler = TiktokCrawlerService(egress_client=egress)
    matcher = MatcherEngine(gateway=gateway)

    app.state.tunnel_hub = tunnel
    app.state.realtime_hub = realtime
    app.state.egress_client = egress
    app.state.shopee_gateway = gateway
    app.state.tiktok_crawler = crawler
    app.state.matcher_engine = matcher

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield app, client, tunnel, signer, realtime


async def _seed_shopee_account(db_session: AsyncSession, user_id: uuid.UUID) -> ShopeeAccount:
    async with with_tenant_tx(db_session, user_id):
        acc = ShopeeAccount(
            user_id=user_id,
            name="Shopee Test Acc",
            spc_u="8003605475",
            cookie_whitelist_enc=encrypt_secret(SAMPLE_COOKIE),
            has_spc_st=True,
            cookie_status="LIVE",
            egress_mode="pc_tunnel",
            device_profile_name="prof_8003605475",
            device_model="SM-S918B",
            device_android_id="95352996d50ca3be",
            enabled=True,
        )
        db_session.add(acc)
        await db_session.flush()
        await db_session.refresh(acc)
    await db_session.commit()
    return acc


@pytest.mark.asyncio
async def test_tc_4_1_tiktok_crawl_cookies_quota_and_302_refresh(
    domain_app_bundle: tuple[FastAPI, AsyncClient, FakeDomainTunnelHub, FakeSignerClient, FakeRealtimeHub],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-4.1: Crawl collects all 4 Set-Cookies, logs tiktok_requests_used & ledger, 302 Location with follow_redirects=False, 19-digit str IDs."""
    _, client, tunnel, _, realtime = domain_app_bundle
    user, token, _ = await create_verified_user(email="tc41@example.com", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}

    # Store AES-256-GCM fallback cookie and verify plaintext is never returned
    put_ck = await client.put(
        "/api/v3/channels/fallback-cookie",
        headers=headers,
        json={"cookie": "sessionid=secret_tiktok_sess_999; sid_tt=secret_sid_888"},
    )
    assert put_ck.status_code == 200
    assert put_ck.json()["has_cookie"] is True
    assert "secret_tiktok_sess_999" not in put_ck.text

    # Create channel
    cr = await client.post("/api/v3/channels", headers=headers, json={"handle": "@shopdemo"})
    assert cr.status_code == 201
    ch_id = cr.json()["id"]
    assert cr.json()["only_with_products"] is None
    assert cr.json()["min_views"] is None

    # Crawl channel
    crawl_res = await client.post(f"/api/v3/channels/{ch_id}/crawl", headers=headers, json={})
    assert crawl_res.status_code == 200
    body = crawl_res.json()
    assert body["sec_uid"] == "MS4wLjABAAAA_TEST_SEC_UID_001"
    assert body["new_videos"] == 1
    assert body["products_found"] == 1
    # All 4 distinct Set-Cookies captured!
    for ck_name in ("tt_chain_token", "ttwid", "tt_csrf_token", "msToken"):
        assert ck_name in body["cookies_captured"]

    # Verify Library returns exact 19-digit video_id and product_id as strings
    lib_res = await client.get("/api/v3/library/videos?page=1&page_size=20", headers=headers)
    assert lib_res.status_code == 200
    vids = lib_res.json()["items"]
    assert len(vids) == 1
    assert vids[0]["video_id"] == LONG_VIDEO_ID
    assert isinstance(vids[0]["video_id"], str)
    assert vids[0]["products"][0]["product_id"] == LONG_PRODUCT_ID
    assert isinstance(vids[0]["products"][0]["product_id"], str)

    # Refresh MP4 URL via aweme/v1/play/ -> MUST use follow_redirects=False and capture 302 Location
    ref_res = await client.post(f"/api/v3/library/videos/{LONG_VIDEO_ID}/refresh", headers=headers, json={})
    assert ref_res.status_code == 200
    ref_data = ref_res.json()
    assert ref_data["http_status"] == 302
    assert ref_data["followed_redirects"] is False
    assert "play_url" not in ref_data
    assert "play_api_url" not in ref_data
    assert ref_data["has_playable_url"] is True
    db_session.expire_all()
    async with with_tenant_tx(db_session, user.id):
        db_vid = (
            await db_session.execute(
                select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == LONG_VIDEO_ID)
            )
        ).scalar_one()
        assert db_vid.play_url.startswith("https://v19-web-newkey.tiktokcdn.com/nowm/")

    play_dispatches = [
        d for d in tunnel.dispatches if d["action"] == "http_proxy" and "/aweme/v1/play/" in str(d["payload"].get("url"))
    ]
    assert len(play_dispatches) == 1
    assert play_dispatches[0]["payload"]["follow_redirects"] is False

    # Verify QuotaGuard usage_daily.tiktok_requests_used & api_usage_ledger(provider='tiktok')
    async with with_tenant_tx(db_session, user.id):
        usage = (
            await db_session.execute(
                select(UsageDaily).where(UsageDaily.user_id == user.id, UsageDaily.usage_date == vn_today())
            )
        ).scalar_one()
        ledger = list(
            (
                await db_session.execute(
                    select(ApiUsageLedger).where(
                        ApiUsageLedger.user_id == user.id,
                        ApiUsageLedger.provider == "tiktok",
                    )
                )
            )
            .scalars()
            .all()
        )
    assert usage.tiktok_requests_used == 5  # embed + video_page + creator_item_list + refresh video_page (M2 force_page_refetch) + resolve_play_url
    assert len(ledger) == 5
    assert any(ev == "crawl.progress" for _, ev, _ in realtime.events)


@pytest.mark.asyncio
async def test_tc_4_2_zero_byte_vps_download_and_media_assets(
    domain_app_bundle: tuple[FastAPI, AsyncClient, FakeDomainTunnelHub, FakeSignerClient, FakeRealtimeHub],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
    tmp_path: Any,
) -> None:
    """TC-4.2: Download via tunnel_hub updates media_assets & local_status='DOWNLOADED', 0 .mp4 files on VPS."""
    _, client, tunnel, _, realtime = domain_app_bundle
    user, token, _ = await create_verified_user(email="tc42@example.com", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}

    async with with_tenant_tx(db_session, user.id):
        db_session.add(
            TiktokVideo(
                user_id=user.id,
                video_id=LONG_VIDEO_ID,
                description="Test download 0-byte VPS",
                play_url="https://v19-web-newkey.tiktokcdn.com/nowm/sample.mp4",
                local_status="REMOTE",
                mix_status="NOT_DOWNLOADED",
            )
        )
        await db_session.flush()
    await db_session.commit()

    res = await client.post(
        "/api/v3/downloads",
        headers=headers,
        json={"video_ids": [LONG_VIDEO_ID], "target_machine_id": "pc-office-02"},
    )
    assert res.status_code == 201
    data = res.json()
    assert data["completed"] == 1
    assert data["jobs"][0]["status"] == "COMPLETED"
    assert data["jobs"][0]["device_machine_id"] == "pc-office-02"
    assert data["jobs"][0]["asset_id"] == f"src_{LONG_VIDEO_ID}"

    # Verify DB state
    async with with_tenant_tx(db_session, user.id):
        vid = (
            await db_session.execute(
                select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == LONG_VIDEO_ID)
            )
        ).scalar_one()
        asset = (
            await db_session.execute(
                select(MediaAsset).where(
                    MediaAsset.user_id == user.id,
                    MediaAsset.asset_id == f"src_{LONG_VIDEO_ID}",
                    MediaAsset.kind == "SOURCE",
                )
            )
        ).scalar_one()
    assert vid.local_status == "DOWNLOADED"
    assert vid.mix_status == "UNMIXED"
    assert asset.device_machine_id == "pc-office-02"
    assert asset.byte_size == 4_250_000
    assert any(d["action"] == "download" and d["target_machine_id"] == "pc-office-02" for d in tunnel.dispatches)
    assert any(ev == "download.progress" and payload.get("status") == "COMPLETED" for _, ev, payload in realtime.events)
    assert list(tmp_path.glob("**/*.mp4")) == []


@pytest.mark.asyncio
async def test_tc_4_3_free_plan_channel_limit_429(
    domain_app_bundle: tuple[FastAPI, AsyncClient, FakeDomainTunnelHub, FakeSignerClient, FakeRealtimeHub],
    create_verified_user: UserFactory,
) -> None:
    """TC-4.3: Free plan allows 3 TikTok channels; 4th channel returns 429 CHANNEL_LIMIT_REACHED."""
    _, client, _, _, _ = domain_app_bundle
    _, token, _ = await create_verified_user(email="tc43@example.com", plan_code="free")
    headers = {"Authorization": f"Bearer {token}"}

    for idx in range(1, 4):
        r = await client.post("/api/v3/channels", headers=headers, json={"handle": f"@channel_{idx}"})
        assert r.status_code == 201

    r4 = await client.post("/api/v3/channels", headers=headers, json={"handle": "@channel_4"})
    assert r4.status_code == 429
    err = r4.json()["error"]
    assert err["code"] == ErrorCode.CHANNEL_LIMIT_REACHED
    assert err["details"]["limit"] == 3
    assert err["details"]["plan_expired"] is False


@pytest.mark.asyncio
async def test_tc_5_1_matching_table_lightweight_h2_search_and_redis_cache_zero_quota(
    domain_app_bundle: tuple[FastAPI, AsyncClient, FakeDomainTunnelHub, FakeSignerClient, FakeRealtimeHub],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-5.1: matching/table < 60KB, okhttp4_h2 search succeeds, 2nd call hits redis-cache with 0 quota deducted, commission Unsigned."""
    _, client, tunnel, signer, _ = domain_app_bundle
    user, token, _ = await create_verified_user(email="tc51@example.com", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}
    acc = await _seed_shopee_account(db_session, user.id)

    # Seed 25 TikTok products
    async with with_tenant_tx(db_session, user.id):
        for i in range(25):
            db_session.add(
                TiktokProduct(
                    user_id=user.id,
                    product_id=f"17293847561928374{i:02d}",
                    title=f"Áo Polo Nam Cao Cấp Mẫu {i}",
                    anchor_keyword="Áo Polo Nam",
                    cover_url=f"https://cdn.example.com/p{i}.jpg",
                    images_json=[f"https://cdn.example.com/p{i}.jpg"],
                )
            )
        await db_session.flush()
    await db_session.commit()

    # 1. Server-paginated table < 60 KB
    tbl_res = await client.get("/api/v3/matching/table?page=1&page_size=20", headers=headers)
    assert tbl_res.status_code == 200
    assert len(tbl_res.content) < 60 * 1024
    tbl_data = tbl_res.json()
    assert len(tbl_data["items"]) == 20
    assert tbl_data["total"] == 25

    # 2. First search -> cache MISS -> Group 4 SEARCH_H2 (`okhttp4_h2`) + Qiling signed -> +1 shopee_requests_used
    s1 = await client.post(
        "/api/v3/matching/search",
        headers=headers,
        json={
            "product_id": "1729384756192837400",
            "mode": "text",
            "keyword": "Áo Polo Nam",
            "account_id": str(acc.id),
        },
    )
    assert s1.status_code == 200
    d1 = s1.json()
    assert d1["cached"] is False
    assert d1["requests_made"] == 1
    assert d1["candidates"][0]["item_id"] == LONG_SHOPEE_ITEM_ID
    assert d1["candidates"][0]["shop_id"] == LONG_SHOPEE_SHOP_ID
    assert len(signer.sign_calls) == 1

    h2_dispatches = [
        d for d in tunnel.dispatches if d["action"] == "http_proxy" and "/api/v4/unisearch/search" in str(d["payload"].get("url"))
    ]
    assert len(h2_dispatches) == 1
    assert h2_dispatches[0]["payload"]["tls_profile"] == "okhttp4_h2"
    # Verify 03_unisearch_keyword wire contract: outer {"body": {"cmd": "video_affiliate", ...}}
    unisearch_sent = json.loads(base64.b64decode(h2_dispatches[0]["payload"]["body_b64"]).decode("utf-8"))
    assert "body" in unisearch_sent
    assert unisearch_sent["body"]["cmd"] == "video_affiliate"
    assert unisearch_sent["body"]["keyword"] == "Áo Polo Nam"

    # 3. Second identical search -> cache HIT on redis-cache -> 0 quota deducted!
    s2 = await client.post(
        "/api/v3/matching/search",
        headers=headers,
        json={
            "product_id": "1729384756192837400",
            "mode": "text",
            "keyword": "Áo Polo Nam",
            "account_id": str(acc.id),
        },
    )
    assert s2.status_code == 200
    d2 = s2.json()
    assert d2["cached"] is True
    assert d2["requests_made"] == 0
    assert len(d2["candidates"]) == 1

    async with with_tenant_tx(db_session, user.id):
        usage = (
            await db_session.execute(
                select(UsageDaily).where(UsageDaily.user_id == user.id, UsageDaily.usage_date == vn_today())
            )
        ).scalar_one()
    assert usage.shopee_requests_used == 1  # still 1, NOT 2!
    assert usage.shopee_signs_used == 1

    # 4. Refresh commissions via Group 1 SIGNED_MOBILE (AUD-010: attaches Qiling af-ac-enc-dat)
    comm_res = await client.post(
        "/api/v3/matching/refresh-commissions",
        headers=headers,
        json={
            "account_id": str(acc.id),
            "items": [{"item_id": LONG_SHOPEE_ITEM_ID, "shop_id": LONG_SHOPEE_SHOP_ID}],
        },
    )
    assert comm_res.status_code == 200
    assert comm_res.json()["updated_count"] == 1
    assert comm_res.json()["items"][0]["comm_rate"] == 15.0

    comm_dispatches = [
        d for d in tunnel.dispatches if d["action"] == "http_proxy" and "/api/v1/affiliate/item/list" in str(d["payload"].get("url"))
    ]
    assert len(comm_dispatches) == 1
    sent_header_names = {pair[0].lower() for pair in comm_dispatches[0]["payload"]["headers"]}
    assert "af-ac-enc-dat" in sent_header_names


@pytest.mark.asyncio
async def test_tc_5_2_pillow_crop_and_max_5_confirmed_matches_64bit_str(
    domain_app_bundle: tuple[FastAPI, AsyncClient, FakeDomainTunnelHub, FakeSignerClient, FakeRealtimeHub],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-5.2: Pillow crop works on image search; saving 5 Shopee products succeeds (64-bit str); 6th is blocked with 409."""
    app_inst, client, tunnel, _, _ = domain_app_bundle
    user, token, _ = await create_verified_user(email="tc52@example.com", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}
    acc = await _seed_shopee_account(db_session, user.id)

    async with with_tenant_tx(db_session, user.id):
        tp = TiktokProduct(
            user_id=user.id,
            product_id=LONG_PRODUCT_ID,
            title="Áo Polo Crop Test",
            cover_url="https://cdn.example.com/polo.jpg",
        )
        db_session.add(tp)
        await db_session.flush()
    await db_session.commit()

    async def _fake_fetch_image(*_args: Any, **_kwargs: Any) -> bytes:
        return base64.b64decode(_make_sample_png_b64(400, 300))

    app_inst.state.matcher_engine.fetch_image_from_url = _fake_fetch_image  # type: ignore[method-assign]

    # 1. Image search with Pillow crop_box (0.1, 0.2, 0.5, 0.5 of 400x300 -> 200x150) using DB-owned product cover
    img_res = await client.post(
        "/api/v3/matching/search",
        headers=headers,
        json={
            "product_id": LONG_PRODUCT_ID,
            "mode": "image",
            "crop_box": {"x": 0.1, "y": 0.2, "w": 0.5, "h": 0.5},
            "account_id": str(acc.id),
        },
    )
    assert img_res.status_code == 200
    img_data = img_res.json()
    assert img_data["cropped_width"] == 200
    assert img_data["cropped_height"] == 150
    assert any(
        d["action"] == "http_proxy"
        and "/api/v2/biz/file/image" in str(d["payload"].get("url"))
        for d in tunnel.dispatches
    )
    img_search_dispatches = [
        d
        for d in tunnel.dispatches
        if d["action"] == "http_proxy" and "/api/v4/search/image_search/image_search" in str(d["payload"].get("url"))
    ]
    assert len(img_search_dispatches) == 1
    # Verify CDN file_id (with _tn stripped) was sent as `md5` field, NOT local MD5
    img_search_body = base64.b64decode(img_search_dispatches[0]["payload"]["body_b64"]).decode("utf-8")
    assert "vn-11134207-cropped" in img_search_body
    assert "vn-11134207-cropped_tn" not in img_search_body
    assert any(
        d["action"] == "http_proxy"
        and "/api/v4/search/get_image_bounding_box" in str(d["payload"].get("url"))
        and d["payload"]["tls_profile"] == "okhttp4_h2"
        for d in tunnel.dispatches
    )

    # 2. Save 5 locked Shopee products with 64-bit string IDs
    five_items = [
        {
            "item_id": f"240008122719876543{i}",
            "shop_id": f"106791194398765432{i}",
            "title": f"Shopee SP {i}",
            "price_vnd": 150000 + i * 1000,
            "comm_rate": 8.5,
        }
        for i in range(1, 6)
    ]
    save5 = await client.post(
        f"/api/v3/matching/{LONG_PRODUCT_ID}/save-matches",
        headers=headers,
        json={"items": five_items},
    )
    assert save5.status_code == 200
    assert save5.json()["confirmed_count"] == 5
    saved_item_ids = {m["item_id"] for m in save5.json()["matches"]}
    assert saved_item_ids == {it["item_id"] for it in five_items}

    # 3. Attempting to save 6 items -> blocked cleanly with 409 MATCH_LIMIT_REACHED
    six_items = five_items + [
        {
            "item_id": "2400081227198765436",
            "shop_id": "1067911943987654326",
            "title": "Shopee SP 6 (Blocked)",
            "price_vnd": 199000,
            "comm_rate": 9.0,
        }
    ]
    save6 = await client.post(
        f"/api/v3/matching/{LONG_PRODUCT_ID}/save-matches",
        headers=headers,
        json={"items": six_items},
    )
    assert save6.status_code == 409
    assert save6.json()["error"]["code"] == "MATCH_LIMIT_REACHED"

    # Verify MatchAudit recorded the block
    async with with_tenant_tx(db_session, user.id):
        audits = list(
            (await db_session.execute(select(MatchAudit).where(MatchAudit.user_id == user.id))).scalars().all()
        )
    assert any(a.action == "SAVE_MATCHES_BLOCKED_MAX_5" for a in audits)


@pytest.mark.asyncio
async def test_tc_5_3_studio_blocks_remote_409_and_routes_downloaded_to_target_machine(
    domain_app_bundle: tuple[FastAPI, AsyncClient, FakeDomainTunnelHub, FakeSignerClient, FakeRealtimeHub],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-5.3: REMOTE video -> 409 ASSET_NOT_DOWNLOADED; DOWNLOADED video -> routes mix to target_machine_id & updates MIXED."""
    _, client, tunnel, _, realtime = domain_app_bundle
    user, token, _ = await create_verified_user(email="tc53@example.com", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Auto-seed Android-Clean presets
    presets_res = await client.get("/api/v3/studio/presets", headers=headers)
    assert presets_res.status_code == 200
    presets = presets_res.json()["items"]
    assert len(presets) >= 3
    preset_id = presets[0]["id"]

    # Seed 1 REMOTE video and 1 DOWNLOADED video on specific PC `pc-render-node-7`
    remote_vid_id = "7456789012345678991"
    dl_vid_id = "7456789012345678992"
    async with with_tenant_tx(db_session, user.id):
        db_session.add(
            TiktokVideo(
                user_id=user.id,
                video_id=remote_vid_id,
                description="Remote video",
                local_status="REMOTE",
                mix_status="NOT_DOWNLOADED",
            )
        )
        db_session.add(
            TiktokVideo(
                user_id=user.id,
                video_id=dl_vid_id,
                description="Downloaded video",
                local_status="DOWNLOADED",
                mix_status="UNMIXED",
                asset_id=f"src_{dl_vid_id}",
            )
        )
        db_session.add(
            MediaAsset(
                user_id=user.id,
                asset_id=f"src_{dl_vid_id}",
                kind="SOURCE",
                device_machine_id="pc-render-node-7",
                byte_size=3_500_000,
                duration_ms=15000,
                width=1080,
                height=1920,
            )
        )
        await db_session.flush()
    await db_session.commit()
    tunnel.online_machines.add((str(user.id), "pc-render-node-7"))

    # 2. REMOTE video mix -> HARD BLOCK 409 ASSET_NOT_DOWNLOADED
    bad_mix = await client.post(
        "/api/v3/studio/mix/apply-bulk",
        headers=headers,
        json={"video_ids": [remote_vid_id], "preset_id": preset_id},
    )
    assert bad_mix.status_code == 409
    assert bad_mix.json()["error"]["code"] == ErrorCode.ASSET_NOT_DOWNLOADED

    # 3. DOWNLOADED video mix -> routes directly to `pc-render-node-7` and marks MIXED
    ok_mix = await client.post(
        "/api/v3/studio/mix/apply-bulk",
        headers=headers,
        json={"video_ids": [dl_vid_id], "preset_id": preset_id},
    )
    assert ok_mix.status_code == 200
    mix_data = ok_mix.json()
    assert mix_data["completed"] == 1
    assert mix_data["results"][0]["device_machine_id"] == "pc-render-node-7"
    out_aid = mix_data["results"][0]["output_asset_id"]
    assert out_aid.startswith("rnd_")
    assert mix_data["results"][0]["byte_size"] == 4_110_000

    mix_dispatches = [d for d in tunnel.dispatches if d["action"] == "mix"]
    assert len(mix_dispatches) == 1
    assert mix_dispatches[0]["target_machine_id"] == "pc-render-node-7"
    assert mix_dispatches[0]["timeout_sec"] == 300.0
    assert mix_dispatches[0]["payload"]["src_asset_id"] == f"src_{dl_vid_id}"
    assert mix_dispatches[0]["payload"]["dst_asset_id"] == out_aid
    assert mix_dispatches[0]["payload"]["options"]["android_clean"] is True

    # Verify DB state
    async with with_tenant_tx(db_session, user.id):
        vid = (
            await db_session.execute(
                select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == dl_vid_id)
            )
        ).scalar_one()
        render_asset = (
            await db_session.execute(
                select(MediaAsset).where(
                    MediaAsset.user_id == user.id,
                    MediaAsset.asset_id == out_aid,
                    MediaAsset.kind == "RENDER",
                )
            )
        ).scalar_one()
        rjob = (
            await db_session.execute(select(RenderJob).where(RenderJob.user_id == user.id, RenderJob.video_id == dl_vid_id))
        ).scalar_one()
    assert vid.local_status == "MIXED"
    assert vid.mix_status == "MIXED"
    assert vid.latest_render_asset_id == out_aid
    assert render_asset.device_machine_id == "pc-render-node-7"
    assert render_asset.byte_size == 4_110_000
    assert rjob.status == "COMPLETED"
    assert any(ev == "mix.progress" and payload.get("status") == "COMPLETED" for _, ev, payload in realtime.events)


@pytest.mark.asyncio
async def test_rls_isolation_across_phase_4_5_tables(
    domain_app_bundle: tuple[FastAPI, AsyncClient, FakeDomainTunnelHub, FakeSignerClient, FakeRealtimeHub],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """Verify strict PostgreSQL RLS isolation under `svs_app` NOBYPASSRLS for 2 tenants across all P4/P5 tables."""
    _, client, _, _, _ = domain_app_bundle
    user_a, token_a, _ = await create_verified_user(email="rls_a@example.com", plan_code="vip1")
    user_b, token_b, _ = await create_verified_user(email="rls_b@example.com", plan_code="vip1")
    h_a = {"Authorization": f"Bearer {token_a}"}
    h_b = {"Authorization": f"Bearer {token_b}"}

    # User A creates channel, video, product + match, preset, render_job
    ch_res = await client.post("/api/v3/channels", headers=h_a, json={"handle": "@tenant_a_ch"})
    assert ch_res.status_code == 201
    ch_a_id = ch_res.json()["id"]

    pr_res = await client.post(
        "/api/v3/studio/presets",
        headers=h_a,
        json={"name": "Tenant A Secret Preset", "params": {"fps": 30}},
    )
    assert pr_res.status_code == 201
    preset_a_id = pr_res.json()["id"]

    async with with_tenant_tx(db_session, user_a.id):
        vid_a = TiktokVideo(user_id=user_a.id, video_id="7456789012345678001", description="A only")
        tp_a = TiktokProduct(user_id=user_a.id, product_id="1729384756192837001", title="A product")
        sp_a = ShopeeProduct(
            user_id=user_a.id,
            external_id="100:200",
            item_id="200",
            shop_id="100",
            title="A shopee",
        )
        db_session.add_all([vid_a, tp_a, sp_a])
        await db_session.flush()
        db_session.add(
            ProductMatch(
                user_id=user_a.id,
                tiktok_product_id=tp_a.id,
                shopee_product_id=sp_a.id,
                status="CONFIRMED",
            )
        )
        db_session.add(
            RenderJob(
                user_id=user_a.id,
                video_id=vid_a.video_id,
                preset_id=uuid.UUID(preset_a_id),
                device_machine_id="pc-a",
                status="COMPLETED",
            )
        )
        await db_session.flush()
    await db_session.commit()

    # User B sees 0 rows via API endpoints and gets 404 on User A's IDs
    assert (await client.get("/api/v3/channels", headers=h_b)).json()["total"] == 0
    assert (await client.delete(f"/api/v3/channels/{ch_a_id}", headers=h_b)).status_code == 404
    assert (await client.get("/api/v3/library/videos", headers=h_b)).json()["total"] == 0
    assert (await client.get("/api/v3/matching/table", headers=h_b)).json()["total"] == 0
    assert (await client.get("/api/v3/studio/videos", headers=h_b)).json()["total"] == 0
    assert (await client.delete(f"/api/v3/studio/presets/{preset_a_id}", headers=h_b)).status_code == 404

    # Direct SQL under User B's tenant transaction under `svs_app` NOBYPASSRLS returns 0 rows for all 5 tables
    async with with_tenant_tx(db_session, user_b.id):
        assert len((await db_session.execute(select(TiktokChannel))).scalars().all()) == 0
        assert len((await db_session.execute(select(TiktokVideo))).scalars().all()) == 0
        assert len((await db_session.execute(select(ProductMatch))).scalars().all()) == 0
        assert len((await db_session.execute(select(MixPreset))).scalars().all()) == 0
        assert len((await db_session.execute(select(RenderJob))).scalars().all()) == 0
    await db_session.commit()


@pytest.mark.asyncio
async def test_r1_regression_fixes_bug_dom_w3_01_to_05(
    domain_app_bundle: tuple[FastAPI, AsyncClient, FakeDomainTunnelHub, FakeSignerClient, FakeRealtimeHub],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify all 5 R1 defects (BUG-DOM-W3-01..05): online machine resolve, image_url fetch, 409 preset rename, default_video_count."""
    from app.models.publishing import UserSetting

    _, client, tunnel, _, _ = domain_app_bundle
    user, token, _ = await create_verified_user(email="r1reg@example.com", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}
    acc = await _seed_shopee_account(db_session, user.id)
    tunnel.online_machines.add((str(user.id), "pc_real_01"))

    # BUG-DOM-W3-05: tiktok.default_video_count inheritance when max_videos omitted
    async with with_tenant_tx(db_session, user.id):
        db_session.add(UserSetting(user_id=user.id, key="tiktok.default_video_count", value_json=35))
        await db_session.flush()
    await db_session.commit()

    ch_res = await client.post("/api/v3/channels", headers=headers, json={"handle": "@shopdemo"})
    assert ch_res.status_code == 201
    assert ch_res.json()["max_videos"] == 35
    ch_id = ch_res.json()["id"]

    # BUG-DOM-W3-01: download without target_machine_id resolves `pc_real_01`, refreshes tt_chain_token, sends asset_id+cdn_url
    async with with_tenant_tx(db_session, user.id):
        db_session.add(
            TiktokVideo(
                user_id=user.id,
                channel_id=uuid.UUID(ch_id),
                video_id=LONG_VIDEO_ID,
                description="Need refresh before download",
                play_url="",
                play_api_url="",
                tt_chain_token="",
                local_status="REMOTE",
                mix_status="NOT_DOWNLOADED",
            )
        )
        await db_session.flush()
    await db_session.commit()

    dl_res = await client.post("/api/v3/downloads", headers=headers, json={"video_ids": [LONG_VIDEO_ID]})
    assert dl_res.status_code == 201
    dl_data = dl_res.json()
    assert dl_data["completed"] == 1
    assert dl_data["jobs"][0]["device_machine_id"] == "pc_real_01"
    assert dl_data["jobs"][0]["byte_size"] == 4_250_000
    dl_dispatches = [d for d in tunnel.dispatches if d["action"] == "download"]
    assert len(dl_dispatches) == 1
    assert dl_dispatches[0]["target_machine_id"] == "pc_real_01"
    assert dl_dispatches[0]["payload"]["asset_id"] == f"src_{LONG_VIDEO_ID}"
    assert dl_dispatches[0]["payload"]["cdn_url"].startswith("https://v19-web-newkey.tiktokcdn.com/nowm/")
    assert dl_dispatches[0]["payload"]["tt_chain_token"] == "chain_tok_111"

    # BUG-DOM-W3-03: image search using product cover_url WITHOUT image_b64 (mock DNS for cdn.example.com)
    async def _fake_validate_public_url(url: str, *, require_https: bool = False) -> str:
        _ = require_https
        return url

    monkeypatch.setattr("app.services.matching.search_engine.async_validate_public_url", _fake_validate_public_url)
    async with with_tenant_tx(db_session, user.id):
        db_session.add(
            TiktokProduct(
                user_id=user.id,
                product_id=LONG_PRODUCT_ID,
                title="Áo Polo URL Search",
                cover_url="https://cdn.example.com/polo.jpg",
                images_json=["https://cdn.example.com/polo.jpg"],
            )
        )
        await db_session.flush()
    await db_session.commit()

    url_search = await client.post(
        "/api/v3/matching/search",
        headers=headers,
        json={"product_id": LONG_PRODUCT_ID, "mode": "image", "account_id": str(acc.id)},
    )
    assert url_search.status_code == 200
    assert url_search.json()["cropped_width"] == 400
    assert url_search.json()["cropped_height"] == 300

    # BUG-DOM-W3-04: PATCH /api/v3/studio/presets/{id} duplicate name -> 409 CONFLICT (not 500) & is_default demotion
    p1 = await client.post("/api/v3/studio/presets", headers=headers, json={"name": "Preset Alpha", "is_default": True})
    p2 = await client.post("/api/v3/studio/presets", headers=headers, json={"name": "Preset Beta", "is_default": True})
    assert p1.status_code == 201 and p2.status_code == 201
    p1_id, p2_id = p1.json()["id"], p2.json()["id"]

    dup_patch = await client.patch(f"/api/v3/studio/presets/{p2_id}", headers=headers, json={"name": "Preset Alpha"})
    assert dup_patch.status_code == 409
    assert dup_patch.json()["error"]["code"] == ErrorCode.CONFLICT

    all_presets = (await client.get("/api/v3/studio/presets", headers=headers)).json()["items"]
    defaults = [p["id"] for p in all_presets if p["is_default"]]
    assert defaults == [p2_id] and p1_id not in defaults

