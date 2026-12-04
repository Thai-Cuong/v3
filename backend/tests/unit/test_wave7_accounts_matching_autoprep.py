"""Wave 7 Unit & Integration Tests: W7-1 Accounts Videos, W7-2 Visual Matching & PDP, W7-3 Studio, W7-4 Auto-Prepare.

Covers TC-W7.1, TC-W7.2, TC-W7.3 (backend options), and TC-W7.5 on real PG16 (FORCE RLS) + Redis DB 1.
"""

from __future__ import annotations

import io
import json
import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl, urlparse

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.customer import accounts_sync as accounts_router
from app.core.database import with_tenant_tx
from app.core.security import encrypt_secret
from app.main import app
from app.models.matching import ProductMatch, ShopeeProduct
from app.models.shopee import ShopeeAccount, ShopeeAccountVideo
from app.models.tiktok import TiktokChannel, TiktokProduct, TiktokVideo, TiktokVideoProduct
from app.services.infra.egress_client import EgressResponse
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.tunnel_hub import TunnelRpcError
from app.services.matching.search_engine import (
    MatcherEngine,
    calc_pdp_if_none_match,
    normalize_detected_boxes,
)
from app.services.shopee.gateway_timeline import ShopeeGateway
from app.services.studio.auto_prepare import AutoPrepareManager
from app.services.studio.mix_options import to_go_mix_options
from app.services.tiktok.crawler_service import TiktokCrawlerService
from tests.conftest import UserFactory


def _make_jpeg_bytes(width: int = 400, height: int = 300) -> bytes:
    img = Image.new("RGB", (width, height), color=(210, 90, 40))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


async def _seed_shopee_account(
    db_session: AsyncSession,
    user_id: uuid.UUID,
    *,
    name: str = "Shop W7",
    spc_u: str = "9900112233",
) -> ShopeeAccount:
    async with with_tenant_tx(db_session, user_id):
        acc = ShopeeAccount(
            user_id=user_id,
            name=name,
            spc_u=spc_u,
            username=f"user_{spc_u}",
            cookie_status="LIVE",
            cookie_raw_enc=encrypt_secret(f"SPC_U={spc_u}; SPC_ST=.abc; csrftoken=tok123"),
            cookie_whitelist_enc=encrypt_secret(f"SPC_U={spc_u}; SPC_ST=.abc; csrftoken=tok123"),
            has_spc_st=True,
            egress_mode="proxy",
            device_profile_name="prof_w7",
            perf_30d_json={"channel_video_count": 3},
            timeline_has_more=True,
            timeline_next_cursor="cur_page_2",
        )
        db_session.add(acc)
        await db_session.flush()
    await db_session.commit()
    return acc


# =============================================================================
# TC-W7.1 — Accounts Videos (limit=50, pagination/refresh, bulk-delete + RLS)
# =============================================================================


async def test_w7_1_accounts_sync_limit_50_videos_pagination_bulk_delete_and_rls(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a, token_a, _ = await create_verified_user(email="w7_acc_a@test.local", plan_code="vip1")
    user_b, token_b, _ = await create_verified_user(email="w7_acc_b@test.local", plan_code="vip1")
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    acc_a = await _seed_shopee_account(db_session, user_a.id, name="Shop A", spc_u="710000111")
    monkeypatch.setattr(accounts_router, "_BULK_DELETE_PACE_SEC", 0.0)

    timeline_calls: list[dict[str, Any]] = []
    deleted_calls: list[str] = []

    class _FakeGateway(ShopeeGateway):
        async def check_live(self, session: Any, user: Any, account: Any, *, target_machine_id: str | None = None) -> dict[str, Any]:
            return {"cookie_status": "LIVE", "username": "shop_a_live", "nickname": "Shop A"}

        async def _request_for_account(self, *args: Any, **kwargs: Any) -> tuple[EgressResponse, dict[str, Any]]:
            return EgressResponse(status_code=200, final_url="https://shopee.vn", body_bytes=b"{}"), {"code": 0, "err_code": 0, "data": {}}

        async def get_performance(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            return {"orders": 5, "clicks": 100, "gmv": 500000.0, "est_commission": 25000.0, "net_commission": 20000.0}

        async def list_account_videos(
            self,
            session: AsyncSession,
            user: Any,
            account: ShopeeAccount,
            *,
            limit: int = 50,
            page_context: str = "",
            target_machine_id: str | None = None,
        ) -> dict[str, Any]:
            timeline_calls.append({"limit": limit, "page_context": page_context})
            if page_context == "cursor_p2":
                return {
                    "ok": True,
                    "has_more": False,
                    "page_context": "",
                    "videos": [
                        {
                            "post_id": "post_p2_1",
                            "video_id": "vid_p2_1",
                            "caption": "Page 2 Video",
                            "cover_url": "https://cdn.example.com/p2.jpg",
                            "video_url": "",
                            "create_time": 1730000100,
                            "posted_at": datetime.now(UTC),
                            "views": 50,
                            "likes": 5,
                            "comments": 1,
                            "shares": 0,
                            "products_count": 1,
                            "products_json": [],
                        }
                    ],
                    "total_views": 50,
                    "total_likes": 5,
                }
            return {
                "ok": True,
                "has_more": True,
                "page_context": "cursor_p2",
                "videos": [
                    {
                        "post_id": f"post_{i}",
                        "video_id": f"vid_{i}",
                        "caption": f"Video #{i}",
                        "cover_url": "",
                        "video_url": "",
                        "create_time": 1730000000 + i,
                        "posted_at": datetime.now(UTC),
                        "views": 100 + i,
                        "likes": 10 + i,
                        "comments": 2,
                        "shares": 1,
                        "products_count": 1,
                        "products_json": [],
                    }
                    for i in range(1, 4)
                ],
                "total_views": 306,
                "total_likes": 36,
            }

        async def delete_account_video(
            self,
            session: AsyncSession,
            user: Any,
            account: ShopeeAccount,
            *,
            post_id: str,
            target_machine_id: str | None = None,
        ) -> dict[str, Any]:
            deleted_calls.append(post_id)
            if post_id == "post_3":
                return {"ok": False, "post_id": post_id, "status_code": 400, "error": "Shopee denied delete"}
            return {"ok": True, "post_id": post_id, "status_code": 200, "error": ""}

    app.state.shopee_gateway = _FakeGateway()
    try:
        # 1. Sync account calls timeline/me with limit=50 and upserts page 1
        sync_resp = await async_client.post(f"/api/v3/accounts/{acc_a.id}/sync", headers=headers_a)
        assert sync_resp.status_code == 200, sync_resp.text
        assert timeline_calls[-1]["limit"] == 50
        assert sync_resp.json()["channel_video_count"] == 3
        assert sync_resp.json()["timeline_has_more"] is True
        assert sync_resp.json()["timeline_next_cursor"] == "cursor_p2"

        # 2. GET /videos (DB default limit=50, no extra gateway call)
        calls_before = len(timeline_calls)
        list_db = await async_client.get(f"/api/v3/accounts/{acc_a.id}/videos", headers=headers_a)
        assert list_db.status_code == 200
        assert len(timeline_calls) == calls_before
        assert len(list_db.json()["items"]) == 3
        assert list_db.json()["page_context"] == "cursor_p2"

        # 3. GET /videos?refresh=true&page_context=cursor_p2 returns page 2 directly without bloating DB
        list_p2 = await async_client.get(
            f"/api/v3/accounts/{acc_a.id}/videos",
            params={"refresh": "true", "page_context": "cursor_p2"},
            headers=headers_a,
        )
        assert list_p2.status_code == 200
        assert timeline_calls[-1] == {"limit": 50, "page_context": "cursor_p2"}
        assert [it["post_id"] for it in list_p2.json()["items"]] == ["post_p2_1"]

        # 4. Tenant B cannot access or bulk-delete Tenant A's account (FORCE RLS)
        rls_get = await async_client.get(f"/api/v3/accounts/{acc_a.id}/videos", headers=headers_b)
        assert rls_get.status_code == 404
        rls_del = await async_client.post(
            f"/api/v3/accounts/{acc_a.id}/videos/bulk-delete",
            headers=headers_b,
            json={"post_ids": ["post_1"]},
        )
        assert rls_del.status_code == 404

        # 5. Bulk-delete partial success: post_1 & post_2 succeed, post_3 fails
        bdel = await async_client.post(
            f"/api/v3/accounts/{acc_a.id}/videos/bulk-delete",
            headers=headers_a,
            json={"post_ids": ["post_1", "post_2", "post_3"]},
        )
        assert bdel.status_code == 200, bdel.text
        bd = bdel.json()
        assert bd["requested"] == 3
        assert bd["deleted_count"] == 2
        assert bd["failed_count"] == 1
        assert bd["deleted_post_ids"] == ["post_1", "post_2"]
        assert bd["failures"] == [{"post_id": "post_3", "error": "Shopee denied delete"}]

        # Verify DB rows under RLS: only post_3 remains
        async with with_tenant_tx(db_session, user_a.id):
            rem_posts = list(
                (
                    await db_session.execute(
                        select(ShopeeAccountVideo.post_id).where(ShopeeAccountVideo.account_id == acc_a.id)
                    )
                )
                .scalars()
                .all()
            )
        assert rem_posts == ["post_3"]
    finally:
        app.state.shopee_gateway = None


# =============================================================================
# TC-W7.2 — Detect Boxes (pixel + normalized + cache), 8-image album, Pure-Python PDP
# =============================================================================


async def test_w7_2_detect_boxes_multi_images_and_pure_python_pdp_zero_qiling(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user_a, token_a, _ = await create_verified_user(email="w7_match_a@test.local", plan_code="vip1")
    headers_a = {"Authorization": f"Bearer {token_a}"}
    await _seed_shopee_account(db_session, user_a.id, name="Shop Match", spc_u="720000222")

    # Unit check: normalize_detected_boxes handles pixel, normalized, and xmin/ymin/xmax/ymax
    norm_boxes = normalize_detected_boxes(
        [
            {"left": 80, "top": 60, "width": 200, "height": 150, "score": 0.91, "label": "shirt"},
            {"xmin": 0.1, "ymin": 0.2, "xmax": 0.6, "ymax": 0.8, "score": 0.97, "label": "bag"},
            {"x": 0.0, "y": 0.0, "w": 0.0, "h": 0.5, "score": 0.99},  # invalid zero-width -> filtered out
        ],
        img_w=400,
        img_h=300,
    )
    assert len(norm_boxes) == 2
    assert norm_boxes[0]["label"] == "bag"
    assert norm_boxes[0]["index"] == 0
    assert norm_boxes[0]["left"] == pytest.approx(0.1)
    assert norm_boxes[0]["width"] == pytest.approx(0.5)
    assert norm_boxes[1]["label"] == "shirt"
    assert norm_boxes[1]["left"] == pytest.approx(0.2)
    assert norm_boxes[1]["top"] == pytest.approx(0.2)
    assert norm_boxes[1]["x"] == 80 and norm_boxes[1]["w"] == 200

    # Seed TikTok product & Shopee product (1 image -> triggers PDP lazy fetch)
    async with with_tenant_tx(db_session, user_a.id):
        tp = TiktokProduct(
            user_id=user_a.id,
            product_id="17297770001",
            title="Áo Khoác Cardigan",
            cover_url="https://img.example.com/cardigan.jpg",
            images_json=["https://img.example.com/cardigan.jpg"],
        )
        sp_single = ShopeeProduct(
            user_id=user_a.id,
            external_id="1067911943:24000812271",
            shop_id="1067911943",
            item_id="24000812271",
            title="Cardigan Shopee",
            image_url="https://down-vn.img.susercontent.com/file/only_one",
            images_json=["https://down-vn.img.susercontent.com/file/only_one"],
        )
        sp_rich = ShopeeProduct(
            user_id=user_a.id,
            external_id="555:666",
            shop_id="555",
            item_id="666",
            title="Rich Product",
            image_url="https://down-vn.img.susercontent.com/file/a1",
            images_json=[
                "https://down-vn.img.susercontent.com/file/a1",
                "https://down-vn.img.susercontent.com/file/a2",
            ],
        )
        db_session.add_all([tp, sp_single, sp_rich])
        await db_session.flush()
    await db_session.commit()

    pdp_requests: list[dict[str, Any]] = []
    qiling_calls: list[str] = []
    bbox_calls = 0
    sample_jpeg = _make_jpeg_bytes(400, 300)

    class _FakeEgress:
        async def request(self, **kwargs: Any) -> EgressResponse:
            url = str(kwargs["url"])
            headers = dict(kwargs.get("headers") or [])
            if "mall.shopee.vn/api/v4/pdp/get" in url:
                pdp_requests.append({"url": url, "headers": headers})
                body = json.dumps(
                    {
                        "error": None,
                        "data": {
                            "item": {
                                "images": [f"hash_img_{i}" for i in range(1, 11)],  # 10 hashes -> capped at 8
                            }
                        },
                    }
                ).encode()
                return EgressResponse(status_code=200, final_url=url, body_bytes=body)
            return EgressResponse(status_code=200, final_url=url, body_bytes=sample_jpeg)

    class _FakeSigner:
        async def sign_request(self, *args: Any, **kwargs: Any) -> dict[str, str]:
            qiling_calls.append("called")
            return {}

    fake_gw = ShopeeGateway(egress_client=_FakeEgress(), signer_client=_FakeSigner())  # type: ignore[arg-type]

    class _FakeMatcher(MatcherEngine):
        async def fetch_image_from_url(self, *args: Any, **kwargs: Any) -> bytes:
            return sample_jpeg

        async def detect_image_bounding_box(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            nonlocal bbox_calls
            bbox_calls += 1
            return [
                {"left": 40, "top": 30, "width": 200, "height": 180, "score": 0.95, "label": "Top"},
                {"left": 0.5, "top": 0.1, "width": 0.4, "height": 0.6, "score": 0.82, "label": "Bag"},
            ]

    app.state.matcher_engine = _FakeMatcher(gateway=fake_gw)
    try:
        # 1. detect-boxes MISS then HIT (20-min redis-cache)
        r1 = await async_client.post(
            "/api/v3/matching/detect-boxes",
            headers=headers_a,
            json={"tiktok_product_id": tp.product_id, "image_index": 0},
        )
        assert r1.status_code == 200, r1.text
        d1 = r1.json()
        assert d1["cached"] is False
        assert d1["img_w"] == 400 and d1["img_h"] == 300
        assert len(d1["boxes"]) == 2
        assert d1["boxes"][0]["left"] == pytest.approx(0.1)
        assert d1["boxes"][0]["x"] == 40
        assert bbox_calls == 1

        r2 = await async_client.post(
            "/api/v3/matching/detect-boxes",
            headers=headers_a,
            json={"tiktok_product_id": tp.product_id, "image_index": 0},
        )
        assert r2.status_code == 200
        assert r2.json()["cached"] is True
        assert bbox_calls == 1  # Zero extra API calls on cache hit

        # 2. DB-rich product (>= 2 images) returns source="db" with 0 PDP calls
        rich_resp = await async_client.get("/api/v3/matching/shopee-item/555/666/images", headers=headers_a)
        assert rich_resp.status_code == 200
        assert rich_resp.json()["source"] == "db"
        assert len(rich_resp.json()["images"]) == 2
        assert len(pdp_requests) == 0

        # 3. Single-image product triggers pure-Python PDP with exact if-none-match- & 0 Qiling calls
        pdp_resp = await async_client.get(
            "/api/v3/matching/shopee-item/1067911943/24000812271/images",
            headers=headers_a,
        )
        assert pdp_resp.status_code == 200, pdp_resp.text
        pd = pdp_resp.json()
        assert pd["source"] == "pdp"
        assert len(pd["images"]) == 8  # capped at 8
        assert pd["images"][0] == "https://down-vn.img.susercontent.com/file/hash_img_1"
        assert len(qiling_calls) == 0  # ZERO Qiling Signer calls!
        assert len(pdp_requests) == 1

        # Verify exact if-none-match- signature formula against query string
        parsed_url = urlparse(pdp_requests[0]["url"])
        expected_sig = calc_pdp_if_none_match(parsed_url.query)
        assert pdp_requests[0]["headers"]["if-none-match-"] == expected_sig
        param_keys = [k for k, _ in parse_qsl(parsed_url.query)]
        assert param_keys == sorted(param_keys)  # alphabetical query params

        # Subsequent call hits DB (now persisted with 8 images) -> 0 additional PDP requests
        pdp_resp_2 = await async_client.get(
            "/api/v3/matching/shopee-item/1067911943/24000812271/images",
            headers=headers_a,
        )
        assert pdp_resp_2.status_code == 200
        assert pdp_resp_2.json()["source"] == "db"
        assert len(pdp_requests) == 1
    finally:
        app.state.matcher_engine = None


# =============================================================================
# TC-W7.3 (Backend options check) + TC-W7.5 (Auto-Prepare + cdn_expired retry)
# =============================================================================


def test_w7_3_studio_options_normalization_and_coercion() -> None:
    opts = to_go_mix_options(
        {
            "trim_start": 1.5,
            "trim_end": 40.0,  # clamped to 30.0
            "sharpen": True,  # accidental bool -> safe float 0.35 (never bool!)
            "mute_audio": True,
        }
    )
    assert opts["trim_start"] == 1.5
    assert opts["trim_end"] == 30.0
    assert isinstance(opts["sharpen"], float) and not isinstance(opts["sharpen"], bool)
    assert opts["sharpen"] == 0.35
    assert opts["mute"] is True

    opts2 = to_go_mix_options({"sharpen": 2.4, "mute": False})
    assert opts2["sharpen"] == 1.5
    assert opts2["mute"] is False


async def test_w7_5_auto_prepare_on_confirm_cdn_expired_retry_and_unconfirmed_skip(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user_a, token_a, _ = await create_verified_user(email="w7_autoprep@test.local", plan_code="vip1")
    headers_a = {"Authorization": f"Bearer {token_a}"}

    async with with_tenant_tx(db_session, user_a.id):
        ch = TiktokChannel(user_id=user_a.id, handle="k_autoprep", display_name="AutoPrep Channel")
        db_session.add(ch)
        await db_session.flush()

        # Video 1: linked to Product 1 (will be confirmed -> MUST auto-download + auto-mix)
        v1 = TiktokVideo(
            user_id=user_a.id,
            channel_id=ch.id,
            video_id="7440000000000000101",
            description="Video confirmed product",
            play_url="https://cdn.tiktok.test/expired_v1.mp4",
            local_status="REMOTE",
            mix_status="UNMIXED",
        )
        # Video 2: linked to Product 2 (stays REVIEW / unconfirmed -> MUST NOT be downloaded!)
        v2 = TiktokVideo(
            user_id=user_a.id,
            channel_id=ch.id,
            video_id="7440000000000000102",
            description="Video unconfirmed product",
            play_url="https://cdn.tiktok.test/v2.mp4",
            local_status="REMOTE",
            mix_status="UNMIXED",
        )
        tp1 = TiktokProduct(user_id=user_a.id, product_id="90001", title="Sản phẩm 1")
        tp2 = TiktokProduct(user_id=user_a.id, product_id="90002", title="Sản phẩm 2")
        sp1 = ShopeeProduct(
            user_id=user_a.id,
            external_id="101:201",
            shop_id="101",
            item_id="201",
            title="Shopee SP 1",
        )
        db_session.add_all([v1, v2, tp1, tp2, sp1])
        await db_session.flush()

        db_session.add_all(
            [
                TiktokVideoProduct(user_id=user_a.id, video_id=v1.video_id, product_id=tp1.product_id),
                TiktokVideoProduct(user_id=user_a.id, video_id=v2.video_id, product_id=tp2.product_id),
            ]
        )
        pm1 = ProductMatch(
            user_id=user_a.id,
            tiktok_product_id=tp1.id,
            shopee_product_id=sp1.id,
            status="REVIEW",
        )
        db_session.add(pm1)
        await db_session.flush()
    await db_session.commit()

    events_captured: list[tuple[str, dict[str, Any]]] = []

    class _CaptureRealtime(RealtimeHub):
        async def emit(self, user_id: Any, event: str, data: dict[str, Any] | None = None) -> int:
            events_captured.append((event, dict(data or {})))
            return 1

    rpc_calls: list[dict[str, Any]] = []
    dl_attempt = 0

    class _FakeTunnel:
        def get_online_devices(self, user_id: Any) -> list[dict[str, Any]]:
            return [{"machine_id": "pc-w7-01", "hostname": "WIN-W7"}]

        def is_online(self, user_id: Any, machine_id: str) -> bool:
            return machine_id == "pc-w7-01"

        async def dispatch(
            self,
            *,
            user_id: uuid.UUID,
            action: str,
            payload: dict[str, Any],
            target_machine_id: str | None = None,
            timeout_sec: float = 30.0,
        ) -> dict[str, Any]:
            nonlocal dl_attempt
            rpc_calls.append({"action": action, "payload": payload, "machine": target_machine_id})
            if action == "download":
                dl_attempt += 1
                if dl_attempt == 1:
                    # Simulate real TunnelHub raising TunnelRpcError on CDN 403 -> triggers Wave 6 2-tier refresh retry!
                    raise TunnelRpcError(
                        "cdn_expired: HTTP 403 Forbidden",
                        action="download",
                        machine_id="pc-w7-01",
                    )
                return {
                    "ok": True,
                    "data": {
                        "asset_id": payload["asset_id"],
                        "file_size": 2_000_000,
                        "duration_ms": 15_000,
                        "width": 1080,
                        "height": 1920,
                    },
                }
            if action == "mix":
                return {
                    "ok": True,
                    "data": {
                        "asset_id": payload["dst_asset_id"],
                        "file_size": 1_800_000,
                        "duration_ms": 14_800,
                        "width": 1080,
                        "height": 1920,
                    },
                }
            return {"ok": True, "data": {}}

    class _FakeCrawler(TiktokCrawlerService):
        async def fetch_video_page_detail(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            return {
                "signed_play_url": "https://api.tiktok.test/play_api_v1",
                "cookies": {"tt_chain_token": "fresh_tok"},
                "products": [],
            }

        async def resolve_nowm_mp4_url(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            return {
                "location": "https://cdn.tiktok.test/refreshed_fresh_v1.mp4",
                "http_status": 302,
            }

    mgr = AutoPrepareManager()
    app.state.realtime_hub = _CaptureRealtime()
    app.state.tunnel_hub = _FakeTunnel()
    app.state.tiktok_crawler = _FakeCrawler()
    app.state.auto_prepare_manager = mgr

    try:
        # Confirm Product 1 match -> triggers Auto-Prepare in background
        resp = await async_client.post(
            "/api/v3/matching/confirm",
            headers=headers_a,
            json={"match_id": str(pm1.id)},
        )
        assert resp.status_code == 200, resp.text
        await mgr.wait_all(max_wait_sec=10.0)

        # Verify v1 downloaded (with cdn_expired retry = 2 download RPCs) AND mixed!
        dl_rpcs = [c for c in rpc_calls if c["action"] == "download"]
        mix_rpcs = [c for c in rpc_calls if c["action"] == "mix"]
        assert len(dl_rpcs) == 2
        assert dl_rpcs[1]["payload"]["cdn_url"] == "https://cdn.tiktok.test/refreshed_fresh_v1.mp4"
        assert len(mix_rpcs) == 1

        # Verify pipeline.progress events emitted in full lifecycle
        stages = [d["stage"] for ev, d in events_captured if ev == "pipeline.progress" and d.get("video_id") == v1.video_id]
        assert stages == ["queued", "downloading", "mixing", "done"]

        # Verify DB state: v1 is MIXED, v2 (unconfirmed) is STILL REMOTE!
        v1_id = str(v1.video_id)
        v2_id = str(v2.video_id)
        tp2_pid = str(tp2.product_id)
        db_session.expire_all()
        async with with_tenant_tx(db_session, user_a.id):
            db_v1 = (
                await db_session.execute(select(TiktokVideo).where(TiktokVideo.video_id == v1_id))
            ).scalar_one()
            db_v2 = (
                await db_session.execute(select(TiktokVideo).where(TiktokVideo.video_id == v2_id))
            ).scalar_one()
        assert db_v1.local_status == "MIXED"
        assert db_v1.latest_render_asset_id.startswith("rnd_")
        assert db_v2.local_status == "REMOTE"

        # Verify offline PC emits skipped_offline cleanly without raising
        events_captured.clear()

        class _OfflineTunnel:
            def get_online_devices(self, user_id: Any) -> list[dict[str, Any]]:
                return []

            async def dispatch(self, **kwargs: Any) -> dict[str, Any]:
                raise AssertionError("Should not dispatch when offline")

        app.state.tunnel_hub = _OfflineTunnel()
        res_off = await async_client.put(
            f"/api/v3/matching/products/{tp2_pid}/matches",
            headers=headers_a,
            json={"items": [{"shop_id": "101", "item_id": "201", "title": "Shopee SP 1"}]},
        )
        assert res_off.status_code == 200, res_off.text
        off_stages = [d["stage"] for ev, d in events_captured if ev == "pipeline.progress" and d.get("video_id") == v2_id]
        assert off_stages == ["skipped_offline"]
    finally:
        await mgr.shutdown()
        app.state.realtime_hub = None
        app.state.tunnel_hub = None
        app.state.tiktok_crawler = None
        app.state.auto_prepare_manager = None


async def test_s0_2_channel_handle_extraction_validation_and_empty_crawl_failed(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user_a, token_a, _ = await create_verified_user(email="s0_2_channels@test.local", plan_code="vip1")
    headers_a = {"Authorization": f"Bearer {token_a}"}

    # 1. Accented/spaced handle WITH valid TikTok source_url -> auto-extracts @handle & preserves display_name
    r_extract = await async_client.post(
        "/api/v3/channels",
        headers=headers_a,
        json={
            "handle": "Mỹ Phẩm Chính Hãng",
            "source_url": "https://www.tiktok.com/@mypham.chinhhang_vn?lang=vi-VN",
        },
    )
    assert r_extract.status_code == 201, r_extract.text
    ch_extracted = r_extract.json()
    assert ch_extracted["handle"] == "mypham.chinhhang_vn"
    assert ch_extracted["display_name"] == "Mỹ Phẩm Chính Hãng"

    # 2. Invalid handle WITHOUT TikTok source_url -> 422 Vietnamese validation error
    r_bad = await async_client.post(
        "/api/v3/channels",
        headers=headers_a,
        json={"handle": "Kênh Sai Có Dấu"},
    )
    assert r_bad.status_code == 422
    assert "không hợp lệ" in r_bad.json()["error"]["message"]

    # 3. Crawl non-existent / 0-video channel -> sets crawl_status="FAILED" & clear Vietnamese crawl_error
    class _EmptyEmbedCrawler(TiktokCrawlerService):
        async def fetch_embed_channel_info(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            return {
                "http_status": 200,
                "handle": "mypham.chinhhang_vn",
                "user_info": {},
                "first_video_id": "",
                "video_ids": [],
                "set_cookies": [],
                "cookies": {},
            }

    app.state.tiktok_crawler = _EmptyEmbedCrawler()
    try:
        r_crawl = await async_client.post(
            f"/api/v3/channels/{ch_extracted['id']}/crawl",
            headers=headers_a,
            json={},
        )
        assert r_crawl.status_code == 200, r_crawl.text
        crawl_data = r_crawl.json()
        assert crawl_data["crawl_status"] == "FAILED"
        assert "Không tìm thấy kênh TikTok @mypham.chinhhang_vn" in crawl_data["crawl_error"]

        db_session.expire_all()
        async with with_tenant_tx(db_session, user_a.id):
            db_ch = await db_session.get(TiktokChannel, uuid.UUID(ch_extracted["id"]))
            assert db_ch is not None
            assert db_ch.crawl_status == "FAILED"
            assert "Không tìm thấy kênh TikTok @mypham.chinhhang_vn" in db_ch.crawl_error
    finally:
        app.state.tiktok_crawler = None

