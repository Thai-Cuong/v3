"""Wave 6 (`WAVE-6-MEDIA-CDN-LIFECYCLE`, M0-M5 Backend) Comprehensive PG16 `svs_app` FORCE RLS Tests.

Covers TC-W6.0 -> TC-W6.9 + 2-Tenant FORCE RLS isolation under `svs_app` (`NOBYPASSRLS`):
- TC-W6.0: M0 (P0) real TikTok Shop 800x800 product image extraction + fake cart icon blocking + matching/table cap 9
- TC-W6.1: M1 remix pruning without active PublishJob (keeps render_jobs audit, Multi-PC offline safe)
- TC-W6.2: M1 remix protection when PublishJob(SCHEDULED) exists -> auto-pruned on CANCELLED / PUBLISHED
- TC-W6.3: M2 2-tier single-video refresh (Tier 1 play_api, Tier 1 fail -> Tier 2 video_page, manual force_page_refetch=True, 0 channel crawl)
- TC-W6.4: M2 crawl_channel updates play_url/play_api_url and protects non-empty URLs/images against empty overwrite
- TC-W6.5: M3 single auto-refresh retry on cdn_expired with distinct message_id + no infinite loop
- TC-W6.6: M4 POST /matching/products/{id}/refresh-media + 1-time auto-rescue in matching/search & bulk-auto on 404/fake icon (0-byte VPS)
- TC-W6.7 + TC-W6.8: M5 cleanup-storage passes protected_asset_ids + triggers sync_assets_on_connect + WS library.synced
- TC-W6.9: M5 instant missing-asset sync on Mix (single-PC demote REMOTE, Multi-PC safe) + Publish LOCAL_ASSET_MISSING
- TC-W6.10: 2-tenant FORCE RLS isolation across all Wave 6 services and endpoints
"""

from __future__ import annotations

import base64
import io
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.quota import vn_today
from app.core.security import encrypt_secret
from app.main import create_app
from app.models.publishing import PublishJob
from app.models.shopee import ShopeeAccount
from app.models.studio import MediaAsset, RenderJob
from app.models.tiktok import DownloadJob, TiktokChannel, TiktokProduct, TiktokVideo, TiktokVideoProduct
from app.services.infra.egress_client import EgressClient
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.tunnel_hub import TunnelHub, TunnelRpcError
from app.services.matching.search_engine import MatcherEngine
from app.services.publishing.executor import VOD_BIZ_ID, PublishExecutor, get_wangsu_iv
from app.services.shopee.gateway_timeline import ShopeeGateway
from app.services.studio.media_gc import get_protected_asset_ids, prune_superseded_renders
from app.services.tiktok.crawler_service import (
    MAX_PRODUCT_IMAGES,
    PLACEHOLDER_SHOP_ICON_SUBSTR,
    TIKTOK_OEC_IMAGE_PREFIX,
    TIKTOK_OEC_IMAGE_SUFFIX,
    TiktokCrawlerService,
    _extract_images,
    _normalize_product_image_url,
    unpack_ec_products,
)
from app.services.tiktok.url_refresh_service import refresh_video_play_url as _refresh_video_play_url
from tests.conftest import UserFactory

VID_W6 = "7588990011223344551"
PROD_W6 = "1731998877665544331"
SHOPEE_ITEM_W6 = "2500081227198765491"
SHOPEE_SHOP_W6 = "1067911943987654391"
FAKE_CART_ICON = f"https://p16-oec-va.ibyteimg.com/tos-maliva-i-o3syd03w52-us/{PLACEHOLDER_SHOP_ICON_SUBSTR}"
GOOD_URI_1 = "tos-alisg-i-aphluv4xwc-sg/f3a5d090434d4c3a9173c4ee3f8ea960"
GOOD_URI_2 = "tos-alisg-i-aphluv4xwc-sg/a1b2c3d4e5f60718293a4b5c6d7e8f90"
GOOD_IMG_1 = f"{TIKTOK_OEC_IMAGE_PREFIX}{GOOD_URI_1}{TIKTOK_OEC_IMAGE_SUFFIX}"
GOOD_IMG_2 = f"{TIKTOK_OEC_IMAGE_PREFIX}{GOOD_URI_2}{TIKTOK_OEC_IMAGE_SUFFIX}"


def _count_files_with_ext(root: Path, ext: str) -> int:
    return sum(1 for _ in root.rglob(f"*{ext}"))


def _make_jpeg_bytes(width: int = 320, height: int = 240) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(40, 140, 220)).save(buf, format="JPEG")
    return buf.getvalue()


def _make_jpeg_b64(width: int = 320, height: int = 240) -> str:
    return base64.b64encode(_make_jpeg_bytes(width, height)).decode("ascii")


def _enc_vod_token(plaintext: str) -> str:
    data = plaintext.encode("utf-8")
    pad = 16 - (len(data) % 16)
    padded = data + bytes([pad] * pad)
    enc = Cipher(algorithms.AES(f"shopee_vod_{VOD_BIZ_ID:05d}".encode()), modes.CBC(get_wangsu_iv())).encryptor()
    return base64.b64encode(enc.update(padded) + enc.finalize()).decode("ascii")


class FakeSignerW6:
    async def sign_request(self, *, profile_name: str, url: str, body_b64: str = "") -> dict[str, Any]:
        _ = (profile_name, url, body_b64)
        return {
            "ok": True,
            "headers": {
                "x-sap-ri": "w6aabbccddeeff",
                "af-ac-enc-dat": "W6_SIGNED_DAT",
                "af-ac-enc-sz-token": "W6_SZ_TOK",
                "sfid": "W6_SFID",
            },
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
        _ = (seed_id, hw_key, spc_f)
        return {"ok": True, "profile_name": profile_name, "b1_len": 76}


class RecordingRealtimeHub(RealtimeHub):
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


class ScriptableTunnelHub(TunnelHub):
    """Subclass of real `TunnelHub` (inherits real `sync_assets_on_connect`) with scriptable RPC responses."""

    def __init__(self, *, realtime_hub: RealtimeHub) -> None:
        super().__init__(realtime_hub=realtime_hub)
        self.online_machines: set[tuple[str, str]] = set()
        self.dispatches: list[dict[str, Any]] = []
        # Map machine_id -> set of asset_ids currently present on disk
        self.disk_assets: dict[str, set[str]] = {}
        # Controls for HTTP proxy & RPC simulations
        self.play_api_fail_first: bool = False
        self.play_api_calls: int = 0
        self.video_page_calls: int = 0
        self.creator_list_calls: int = 0
        self.download_fail_modes: list[str | None] = []
        self.mix_fail_error: str | None = None
        self.upload_cdn_fail_error: str | None = None
        self.video_page_cover: str = "https://p16-common-sign.tiktokcdn.com/fresh-cover-48h.jpeg"
        self.video_page_play_api: str = (
            f"https://www.tiktok.com/aweme/v1/play/?video_id=v_fresh&file_id=f_fresh&item_id={VID_W6}&signaturev3=FRESH_SIG"
        )
        self.video_page_products: list[dict[str, Any]] = [
            {
                "product_id": PROD_W6,
                "title": "Áo Khoác Dù Nam Chống Nắng",
                "price": 199000,
                "img": [GOOD_URI_1, GOOD_URI_2],
            }
        ]
        self.creator_list_payload: dict[str, Any] | None = None
        self.dead_image_urls: set[str] = set()
        self.cleanup_removed_override: list[str] | None = None

    def is_online(self, user_id: str | uuid.UUID, machine_id: str) -> bool:
        return (str(user_id), machine_id) in self.online_machines

    def get_online_devices(self, user_id: str | uuid.UUID) -> list[dict[str, Any]]:
        uid = str(user_id)
        return [
            {
                "machine_id": mid,
                "hostname": mid,
                "connected_at": "2026-12-02T00:00:00+00:00",
                "online": True,
            }
            for (u, mid) in sorted(self.online_machines)
            if u == uid
        ]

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
        mid = target_machine_id or ""

        if action == "delete_asset":
            aid = str(payload.get("asset_id") or "")
            if mid in self.disk_assets:
                self.disk_assets[mid].discard(aid)
            return {"deleted": True, "asset_id": aid}

        if action == "check_assets":
            requested = [str(a) for a in (payload.get("asset_ids") or [])]
            present_set = self.disk_assets.get(mid, set())
            return {"assets": {aid: 2_000_000 for aid in requested if aid in present_set}}

        if action == "cleanup_storage":
            protected = set(payload.get("protected_asset_ids") or [])
            removed: list[str] = []
            if self.cleanup_removed_override is not None:
                for aid in self.cleanup_removed_override:
                    if aid not in protected:
                        removed.append(aid)
                        if mid in self.disk_assets:
                            self.disk_assets[mid].discard(aid)
            else:
                for aid in list(self.disk_assets.get(mid, set())):
                    if aid.startswith("rnd_") and aid not in protected:
                        self.disk_assets[mid].discard(aid)
                        removed.append(aid)
            return {
                "parts_removed": 1,
                "renders_removed": len(removed),
                "freed_bytes": len(removed) * 5_000_000,
                "removed_asset_ids": removed,
            }

        if action == "download":
            if self.download_fail_modes:
                err = self.download_fail_modes.pop(0)
                if err:
                    raise TunnelRpcError(err, action="download", machine_id=mid)
            aid = str(payload.get("asset_id") or "")
            if mid:
                self.disk_assets.setdefault(mid, set()).add(aid)
            return {
                "asset_id": aid,
                "machine_id": mid or "pc-w6-1",
                "file_size": 4_500_000,
                "md5": "abc123",
                "sha256": "def456",
                "duration_ms": 15000,
                "width": 1080,
                "height": 1920,
            }

        if action == "mix":
            if self.mix_fail_error:
                raise TunnelRpcError(self.mix_fail_error, action="mix", machine_id=mid)
            dst = str(payload.get("dst_asset_id") or "")
            if mid:
                self.disk_assets.setdefault(mid, set()).add(dst)
            return {
                "asset_id": dst,
                "file_size": 4_200_000,
                "md5": "mixmd5",
                "sha256": "mixsha",
                "duration_ms": 14800,
                "width": 1080,
                "height": 1920,
            }

        if action == "upload_cdn":
            if self.upload_cdn_fail_error:
                raise TunnelRpcError(self.upload_cdn_fail_error, action="upload_cdn", machine_id=mid)
            return {
                "serviceid": "shopeeuss",
                "video_url": "https://down-sp-vn.vod.susercontent.com/api/v4/11110124/mms/w6.mp4",
                "cover_url": "https://down-vn.img.susercontent.com/file/w6_cover",
                "md5": "mixmd5",
                "file_size": 4_200_000,
                "duration_ms": 14800,
                "width": 1080,
                "height": 1920,
            }

        if action == "http_proxy":
            return self._handle_http_proxy(str(payload.get("url") or ""))

        return {"ok": True}

    def _handle_http_proxy(self, url: str) -> dict[str, Any]:
        # TikTok embed
        if "tiktok.com/embed/@" in url:
            state = {
                "source": {
                    "data": {
                        "/embed/@shopw6": {
                            "userInfo": {"id": "70001", "nickname": "Shop W6"},
                            "videoList": [{"id": VID_W6}],
                        }
                    }
                }
            }
            html = f'<html><script id="__FRONTITY_CONNECT_STATE__">{json.dumps(state)}</script></html>'
            return {
                "status_code": 200,
                "final_url": url,
                "headers": {"content-type": ["text/html"]},
                "set_cookies": ["ttwid=ttwid_w6; Path=/"],
                "body_b64": base64.b64encode(html.encode("utf-8")).decode("ascii"),
                "elapsed_ms": 20,
            }

        # TikTok single video page
        if "tiktok.com/@" in url and "/video/" in url:
            self.video_page_calls += 1
            outer_anchor = json.dumps(
                [
                    {
                        "type": 33,
                        "keyword": p.get("title", ""),
                        "icon": FAKE_CART_ICON,
                        "extra": json.dumps(p),
                    }
                    for p in self.video_page_products
                ]
            )
            rehydration = {
                "__DEFAULT_SCOPE__": {
                    "webapp.video-detail": {
                        "itemInfo": {
                            "itemStruct": {
                                "id": VID_W6,
                                "desc": "Video Wave 6 EC",
                                "createTime": 1733000000,
                                "isECVideo": 1,
                                "author": {"id": "70001", "secUid": "SEC_W6_01", "nickname": "Shop W6"},
                                "video": {
                                    "duration": 16,
                                    "cover": self.video_page_cover,
                                    "claInfo": {
                                        "captionInfos": [{"urlList": [self.video_page_play_api]}],
                                    },
                                },
                                "stats": {"playCount": 50000, "diggCount": 2000, "commentCount": 50, "shareCount": 20},
                                "anchors": [{"type": 35, "extra": outer_anchor}],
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
                "set_cookies": ["tt_chain_token=chain_w6_fresh; Path=/"],
                "body_b64": base64.b64encode(html.encode("utf-8")).decode("ascii"),
                "elapsed_ms": 25,
            }

        # TikTok creator item list
        if "tiktok.com/api/creator/item_list/" in url:
            self.creator_list_calls += 1
            body = self.creator_list_payload or {"hasMore": False, "itemList": []}
            return {
                "status_code": 200,
                "final_url": url,
                "headers": {"content-type": ["application/json"]},
                "set_cookies": [],
                "body_b64": base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                "elapsed_ms": 30,
            }

        # TikTok aweme/v1/play/ -> 302 Location (or fail first if scripted)
        if "tiktok.com/aweme/v1/play/" in url:
            self.play_api_calls += 1
            if self.play_api_fail_first and self.play_api_calls == 1:
                return {
                    "status_code": 403,
                    "final_url": url,
                    "headers": {"content-type": ["text/html"]},
                    "set_cookies": [],
                    "body_b64": "",
                    "elapsed_ms": 15,
                }
            tag = "fresh" if "FRESH_SIG" in url else f"tier1_{self.play_api_calls}"
            return {
                "status_code": 302,
                "final_url": url,
                "headers": {
                    "location": [f"https://v16-web-newkey.tiktokcdn.com/nowm/{VID_W6}_{tag}.mp4"]
                },
                "set_cookies": [],
                "body_b64": "",
                "elapsed_ms": 18,
            }

        # Product image fetch (for Matching search)
        if url in self.dead_image_urls:
            return {
                "status_code": 404,
                "final_url": url,
                "headers": {"content-type": ["text/plain"]},
                "set_cookies": [],
                "body_b64": "",
                "elapsed_ms": 10,
            }
        if "ibyteimg.com/" in url:
            return {
                "status_code": 200,
                "final_url": url,
                "headers": {"content-type": ["image/jpeg"]},
                "set_cookies": [],
                "body_b64": _make_jpeg_b64(400, 400),
                "elapsed_ms": 15,
            }

        # Shopee endpoints (Matching + Publishing)
        def _ok_json(obj: dict[str, Any]) -> dict[str, Any]:
            return {
                "status_code": 200,
                "final_url": url,
                "headers": {"content-type": ["application/json"]},
                "set_cookies": [],
                "body_b64": base64.b64encode(json.dumps(obj).encode("utf-8")).decode("ascii"),
                "elapsed_ms": 15,
            }

        if "/api/v2/biz/file/image" in url:
            return _ok_json({"code": 0, "data": [{"file_id": "vn-w6-img_tn", "url": "https://down-vn.img.susercontent.com/file/vn-w6-img"}]})
        if "/api/v4/search/get_image_bounding_box" in url:
            return _ok_json({"error": 0, "candidate_boxes": {"list": [{"left": 0, "top": 0, "width": 400, "height": 400}]}})
        if "/api/v4/search/image_search/image_search" in url:
            return _ok_json(
                {
                    "error": 0,
                    "data": {
                        "items": [
                            {
                                "itemid": SHOPEE_ITEM_W6,
                                "shopid": SHOPEE_SHOP_W6,
                                "name": "Áo Khoác Dù Nam Shopee Mall",
                                "price": 19500000000,
                                "historical_sold": 1200,
                                "is_mall": True,
                                "image": "vn-w6-shopee-img",
                            }
                        ]
                    },
                }
            )
        if "/api/v2/biz/text/precheck" in url:
            return _ok_json({"code": 0, "msg": "ok", "data": {}})
        if "/api/v2/post/content_check" in url:
            return _ok_json({"code": 0, "msg": "ok", "data": []})
        if "/api/v2/biz/post/precheck" in url:
            return _ok_json({"code": 0, "msg": "ok", "data": {"can_post": True, "extra_context": "ctx_w6"}})
        if "/uploadapi/api/v1/vod/preupload" in url:
            return _ok_json(
                {
                    "code": 0,
                    "data": {
                        "vid": "vn-w6-vid-01",
                        "services": [
                            {
                                "serviceid": "shopeeuss",
                                "access_key": _enc_vod_token("AKIA_W6"),
                                "secret_key": "SECRET_W6",
                                "bucket": "mms",
                                "uploaddomain": "https://up-sp-vn.vod.susercontent.com",
                                "slicesize": 1048576,
                            }
                        ],
                    },
                }
            )
        if "/uploadapi/api/v1/vod/reportupload" in url:
            return _ok_json({"code": 0, "msg": "ok"})
        if "/api/v2/biz/post/create" in url:
            return _ok_json({"code": 0, "msg": "ok", "data": {"post_id": "POST_W6_999"}})

        return {"status_code": 404, "final_url": url, "headers": {}, "set_cookies": [], "body_b64": "", "elapsed_ms": 5}


@pytest_asyncio.fixture
async def w6_bundle() -> AsyncIterator[
    tuple[FastAPI, AsyncClient, ScriptableTunnelHub, RecordingRealtimeHub, TiktokCrawlerService, ShopeeGateway]
]:
    app = create_app()
    realtime = RecordingRealtimeHub()
    tunnel = ScriptableTunnelHub(realtime_hub=realtime)
    signer = FakeSignerW6()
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
        yield app, client, tunnel, realtime, crawler, gateway


async def _seed_shopee_acc(db_session: AsyncSession, user_id: uuid.UUID, spc_u: str = "8800112233") -> ShopeeAccount:
    cookie = "; ".join(
        f"{k}={v}"
        for k, v in {
            "SPC_U": spc_u,
            "SPC_ST": ".valid_w6_st",
            "SPC_F": "spcfw6",
        }.items()
    )
    async with with_tenant_tx(db_session, user_id):
        acc = ShopeeAccount(
            user_id=user_id,
            name=f"Acc {spc_u}",
            spc_u=spc_u,
            cookie_whitelist_enc=encrypt_secret(cookie),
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
# TC-W6.0 — M0 (P0): Real TikTok Shop 800x800 Product Images & Strip Fake Cart Icon
# =============================================================================


@pytest.mark.asyncio
async def test_tc_w6_0_m0_extract_real_product_images_and_strip_fake_cart_icon(
    w6_bundle: tuple[FastAPI, AsyncClient, ScriptableTunnelHub, RecordingRealtimeHub, TiktokCrawlerService, ShopeeGateway],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-W6.0: Bare OEC URIs expand to 800x800 HTTPS URLs (max 9), fake cart icon stripped everywhere."""
    # 1. Pure unit tests on _normalize_product_image_url & _extract_images & unpack_ec_products
    assert _normalize_product_image_url("") == ""
    assert _normalize_product_image_url(FAKE_CART_ICON) == ""
    assert _normalize_product_image_url(f"tos-maliva/{PLACEHOLDER_SHOP_ICON_SUBSTR}") == ""
    assert _normalize_product_image_url(GOOD_URI_1) == GOOD_IMG_1
    assert _normalize_product_image_url(f"/{GOOD_URI_1}") == GOOD_IMG_1
    already_tplv = "tos-alisg-i-aphluv4xwc-sg/hash123~tplv-aphluv4xwc-resize-jpeg:400:400.jpeg"
    assert _normalize_product_image_url(already_tplv) == f"{TIKTOK_OEC_IMAGE_PREFIX}{already_tplv}"

    raw_uris = [f"tos-alisg-i-aphluv4xwc-sg/img_hash_{i:02d}" for i in range(1, 12)]
    pdata: dict[str, Any] = {
        "product_id": PROD_W6,
        "title": "Áo Khoác Nam Cao Cấp",
        "img": [
            raw_uris[0],
            raw_uris[0],  # duplicate
            FAKE_CART_ICON,  # must be dropped
            {"uri": raw_uris[1]},
            {"url_list": [FAKE_CART_ICON, raw_uris[2]]},
            {"url": f"https://p16-oec-sg.ibyteimg.com/{raw_uris[3]}{TIKTOK_OEC_IMAGE_SUFFIX}"},
            *raw_uris[4:],
        ],
    }
    inner = {"id": PROD_W6, "keyword": "Áo Khoác", "icon": FAKE_CART_ICON}
    extracted = _extract_images(pdata, inner)
    assert len(extracted) == MAX_PRODUCT_IMAGES == 9
    assert extracted[0] == f"{TIKTOK_OEC_IMAGE_PREFIX}{raw_uris[0]}{TIKTOK_OEC_IMAGE_SUFFIX}"
    assert extracted[1] == f"{TIKTOK_OEC_IMAGE_PREFIX}{raw_uris[1]}{TIKTOK_OEC_IMAGE_SUFFIX}"
    assert extracted[2] == f"{TIKTOK_OEC_IMAGE_PREFIX}{raw_uris[2]}{TIKTOK_OEC_IMAGE_SUFFIX}"
    assert all(PLACEHOLDER_SHOP_ICON_SUBSTR not in u for u in extracted)
    assert len(set(extracted)) == 9

    # Fallback when pdata has no images: fake icon MUST be blocked; real thumbnail allowed
    assert _extract_images({}, {"icon": FAKE_CART_ICON}) == []
    assert _extract_images({}, {"thumbnail": GOOD_URI_1, "icon": FAKE_CART_ICON}) == [GOOD_IMG_1]

    # unpack_ec_products 2-layer anchor decoding
    anchors = [{"type": 35, "extra": json.dumps([{"type": 33, "keyword": "Áo Khoác", "icon": FAKE_CART_ICON, "extra": json.dumps(pdata)}])}]
    unpacked = unpack_ec_products(anchors)
    assert len(unpacked) == 1
    assert unpacked[0]["product_id"] == PROD_W6
    assert len(unpacked[0]["images"]) == 9
    assert unpacked[0]["cover_url"] == extracted[0]
    assert PLACEHOLDER_SHOP_ICON_SUBSTR not in unpacked[0]["cover_url"]

    # 2. GET /api/v3/matching/table strips legacy fake icon & returns up to 9 clean images
    _, client, _, _, _, _ = w6_bundle
    user, token, _ = await create_verified_user(email="w6_m0@test.local", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}

    ten_images = [FAKE_CART_ICON] + [f"{TIKTOK_OEC_IMAGE_PREFIX}tos-alisg-i-aphluv4xwc-sg/clean_{i}{TIKTOK_OEC_IMAGE_SUFFIX}" for i in range(10)]
    async with with_tenant_tx(db_session, user.id):
        db_session.add(
            TiktokProduct(
                user_id=user.id,
                product_id=PROD_W6,
                title="SP Legacy Fake Icon",
                cover_url=FAKE_CART_ICON,
                images_json=ten_images,
            )
        )
        await db_session.flush()
    await db_session.commit()

    resp = await client.get("/api/v3/matching/table?page=1&page_size=20", headers=headers)
    assert resp.status_code == 200, resp.text
    row = resp.json()["items"][0]
    assert len(row["images"]) == 9
    assert all(PLACEHOLDER_SHOP_ICON_SUBSTR not in u for u in row["images"])
    assert PLACEHOLDER_SHOP_ICON_SUBSTR not in row["cover_url"]
    assert row["cover_url"] == row["images"][0]


# =============================================================================
# TC-W6.1 — M1: Remix Without Active PublishJob Prunes Old Render (Keeps render_jobs & Multi-PC Safe)
# =============================================================================


@pytest.mark.asyncio
async def test_tc_w6_1_m1_remix_without_active_publish_job_prunes_old_render(
    w6_bundle: tuple[FastAPI, AsyncClient, ScriptableTunnelHub, RecordingRealtimeHub, TiktokCrawlerService, ShopeeGateway],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-W6.1: Mixing twice without active PublishJob deletes rnd_1 on online PC + media_assets, keeps 2 render_jobs."""
    _, client, tunnel, _, _, _ = w6_bundle
    user, token, _ = await create_verified_user(email="w6_m1a@test.local", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}

    tunnel.online_machines.add((str(user.id), "pc-online"))
    tunnel.disk_assets["pc-online"] = {f"src_{VID_W6}"}
    tunnel.disk_assets["pc-offline"] = {"rnd_legacy_offline"}

    presets = (await client.get("/api/v3/studio/presets", headers=headers)).json()["items"]
    preset_id = presets[0]["id"]

    async with with_tenant_tx(db_session, user.id):
        db_session.add(
            TiktokVideo(
                user_id=user.id,
                video_id=VID_W6,
                description="Remix prune test",
                local_status="DOWNLOADED",
                mix_status="UNMIXED",
                asset_id=f"src_{VID_W6}",
            )
        )
        db_session.add(
            MediaAsset(
                user_id=user.id,
                asset_id=f"src_{VID_W6}",
                kind="SOURCE",
                device_machine_id="pc-online",
                byte_size=3_000_000,
            )
        )
        await db_session.flush()
        # Also seed an old render on an OFFLINE PC to prove Multi-PC offline safety
        db_session.add(
            RenderJob(
                user_id=user.id,
                video_id=VID_W6,
                preset_id=uuid.UUID(preset_id),
                device_machine_id="pc-offline",
                status="COMPLETED",
                output_asset_id="rnd_legacy_offline",
            )
        )
        db_session.add(
            MediaAsset(
                user_id=user.id,
                asset_id="rnd_legacy_offline",
                kind="RENDER",
                device_machine_id="pc-offline",
                byte_size=2_500_000,
            )
        )
        await db_session.flush()
    await db_session.commit()

    # Mix #1 -> produces rnd_1
    r1 = await client.post("/api/v3/studio/mix/apply-bulk", headers=headers, json={"video_ids": [VID_W6], "preset_id": preset_id})
    assert r1.status_code == 200
    rnd_1 = r1.json()["results"][0]["output_asset_id"]
    assert rnd_1 in tunnel.disk_assets["pc-online"]

    # Mix #2 -> produces rnd_2 and prunes rnd_1 on pc-online (while keeping pc-offline intact!)
    r2 = await client.post("/api/v3/studio/mix/apply-bulk", headers=headers, json={"video_ids": [VID_W6], "preset_id": preset_id})
    assert r2.status_code == 200
    rnd_2 = r2.json()["results"][0]["output_asset_id"]
    assert rnd_2 != rnd_1

    del_calls = [d for d in tunnel.dispatches if d["action"] == "delete_asset"]
    assert any(d["payload"]["asset_id"] == rnd_1 and d["target_machine_id"] == "pc-online" for d in del_calls)
    assert not any(d["payload"]["asset_id"] == "rnd_legacy_offline" for d in del_calls)
    assert rnd_1 not in tunnel.disk_assets["pc-online"]
    assert rnd_2 in tunnel.disk_assets["pc-online"]

    async with with_tenant_tx(db_session, user.id):
        vid = (await db_session.execute(select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == VID_W6))).scalar_one()
        render_assets = (
            await db_session.execute(
                select(MediaAsset).where(MediaAsset.user_id == user.id, MediaAsset.kind == "RENDER")
            )
        ).scalars().all()
        render_jobs = (
            await db_session.execute(select(RenderJob).where(RenderJob.user_id == user.id, RenderJob.video_id == VID_W6))
        ).scalars().all()

    assert vid.latest_render_asset_id == rnd_2
    asset_ids_left = {(a.device_machine_id, a.asset_id) for a in render_assets}
    assert ("pc-online", rnd_1) not in asset_ids_left
    assert ("pc-online", rnd_2) in asset_ids_left
    assert ("pc-offline", "rnd_legacy_offline") in asset_ids_left
    assert len(render_jobs) == 3  # legacy offline + mix #1 + mix #2 (NEVER deleted!)


# =============================================================================
# TC-W6.2 — M1: Active PublishJob Protects Old Render -> Auto-Pruned on Cancel & Publish
# =============================================================================


@pytest.mark.asyncio
async def test_tc_w6_2_m1_active_publish_job_protects_then_prunes_on_cancel_and_publish(
    w6_bundle: tuple[FastAPI, AsyncClient, ScriptableTunnelHub, RecordingRealtimeHub, TiktokCrawlerService, ShopeeGateway],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-W6.2: SCHEDULED PublishJob protects rnd_1 during remix; cancelling OR publishing triggers cleanup of rnd_1."""
    _, client, tunnel, realtime, _, gateway = w6_bundle
    user, token, _ = await create_verified_user(email="w6_m1b@test.local", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}
    acc = await _seed_shopee_acc(db_session, user.id, spc_u="8800112244")

    tunnel.online_machines.add((str(user.id), "pc-m1"))
    tunnel.disk_assets["pc-m1"] = {f"src_{VID_W6}"}

    presets = (await client.get("/api/v3/studio/presets", headers=headers)).json()["items"]
    preset_id = presets[0]["id"]

    async with with_tenant_tx(db_session, user.id):
        db_session.add(
            TiktokVideo(
                user_id=user.id,
                video_id=VID_W6,
                description="Protected render test",
                local_status="DOWNLOADED",
                mix_status="UNMIXED",
                asset_id=f"src_{VID_W6}",
            )
        )
        db_session.add(
            MediaAsset(
                user_id=user.id,
                asset_id=f"src_{VID_W6}",
                kind="SOURCE",
                device_machine_id="pc-m1",
                byte_size=3_000_000,
            )
        )
        await db_session.flush()
    await db_session.commit()

    # Mix 1 -> rnd_1
    r1 = await client.post("/api/v3/studio/mix/apply-bulk", headers=headers, json={"video_ids": [VID_W6], "preset_id": preset_id})
    rnd_1 = r1.json()["results"][0]["output_asset_id"]

    # Create SCHEDULED PublishJob referencing rnd_1
    pj_resp = await client.post(
        "/api/v3/publishing/jobs",
        headers=headers,
        json={
            "account_id": str(acc.id),
            "video_id": VID_W6,
            "local_asset_id": rnd_1,
            "caption": "Video hen lich #shopeevideo",
            "scheduled_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
        },
    )
    assert pj_resp.status_code == 201, pj_resp.text
    job_cancel_id = pj_resp.json()["id"]

    # Mix 2 -> rnd_2: rnd_1 MUST BE PROTECTED!
    r2 = await client.post("/api/v3/studio/mix/apply-bulk", headers=headers, json={"video_ids": [VID_W6], "preset_id": preset_id})
    rnd_2 = r2.json()["results"][0]["output_asset_id"]
    assert rnd_1 in tunnel.disk_assets["pc-m1"]
    assert not any(d["action"] == "delete_asset" and d["payload"]["asset_id"] == rnd_1 for d in tunnel.dispatches)

    # Cancel job -> rnd_1 is no longer protected and MUST be auto-pruned!
    cancel_resp = await client.delete(f"/api/v3/publishing/jobs/{job_cancel_id}", headers=headers)
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "CANCELLED"
    assert rnd_1 not in tunnel.disk_assets["pc-m1"]
    assert any(d["action"] == "delete_asset" and d["payload"]["asset_id"] == rnd_1 for d in tunnel.dispatches)

    # Now verify PUBLISHED path too: create job for rnd_2, remix to rnd_3, publish rnd_2 -> rnd_2 auto-pruned!
    pj2_resp = await client.post(
        "/api/v3/publishing/jobs",
        headers=headers,
        json={
            "account_id": str(acc.id),
            "video_id": VID_W6,
            "local_asset_id": rnd_2,
            "caption": "Video dang ngay #shopeevideo",
        },
    )
    assert pj2_resp.status_code == 201
    job_pub_id = uuid.UUID(pj2_resp.json()["id"])

    r3 = await client.post("/api/v3/studio/mix/apply-bulk", headers=headers, json={"video_ids": [VID_W6], "preset_id": preset_id})
    rnd_3 = r3.json()["results"][0]["output_asset_id"]
    assert rnd_2 in tunnel.disk_assets["pc-m1"]  # still protected while SCHEDULED

    executor = PublishExecutor(
        execution_mode="api",
        gateway=gateway,
        tunnel_hub=tunnel,
        realtime_hub=realtime,
        vod_settle_delay_sec=0.0,
    )
    pub_res = await executor.execute_job(db_session, user_id=user.id, job_id=job_pub_id)
    assert pub_res.ok is True
    assert pub_res.status == "PUBLISHED"
    assert rnd_2 not in tunnel.disk_assets["pc-m1"]
    assert rnd_3 in tunnel.disk_assets["pc-m1"]


# =============================================================================
# TC-W6.3 — M2: 2-Tier Single-Video Refresh (NEVER Crawls Channel)
# =============================================================================


@pytest.mark.asyncio
async def test_tc_w6_3_m2_two_tier_single_video_refresh_never_crawls_channel(
    w6_bundle: tuple[FastAPI, AsyncClient, ScriptableTunnelHub, RecordingRealtimeHub, TiktokCrawlerService, ShopeeGateway],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-W6.3: Tier 1 uses play_api_url only (0 page fetch); Tier 1 fail escalates to Tier 2; manual refresh uses Tier 2."""
    _, client, tunnel, _, crawler, _ = w6_bundle
    user, token, _ = await create_verified_user(email="w6_m2a@test.local", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}

    async with with_tenant_tx(db_session, user.id):
        ch = TiktokChannel(user_id=user.id, handle="shopw6", sec_uid="SEC_W6_01")
        db_session.add(ch)
        await db_session.flush()
        vid = TiktokVideo(
            user_id=user.id,
            channel_id=ch.id,
            video_id=VID_W6,
            description="2-tier refresh",
            cover_url="https://p16-common-sign.tiktokcdn.com/old-expired-cover.jpeg",
            play_url="https://v16-web-newkey.tiktokcdn.com/expired.mp4",
            play_api_url=f"https://www.tiktok.com/aweme/v1/play/?video_id=v_old&item_id={VID_W6}&signaturev3=OLD_SIG",
            tt_chain_token="chain_old",
        )
        db_session.add(vid)
        await db_session.flush()
    await db_session.commit()

    # 3a. Tier 1 (`force_page_refetch=False`) with live play_api_url -> 1 resolve_nowm_mp4_url, 0 video page, 0 creator_list
    direct_url, play_api, _, status_code, _, prods_ref = await _refresh_video_play_url(
        db_session,
        user,
        vid,
        channel_handle="shopw6",
        crawler=crawler,
        force_page_refetch=False,
    )
    assert status_code == 302
    assert direct_url.startswith("https://v16-web-newkey.tiktokcdn.com/nowm/")
    assert "OLD_SIG" in play_api
    assert prods_ref == 0
    assert tunnel.play_api_calls == 1
    assert tunnel.video_page_calls == 0
    assert tunnel.creator_list_calls == 0

    # 3b. Tier 1 fails (403, no Location) -> automatically escalates to Tier 2 (fetch_video_page_detail for 1 video)
    tunnel.play_api_calls = 0
    tunnel.video_page_calls = 0
    tunnel.play_api_fail_first = True

    direct_url2, play_api2, tt_chain2, status2, cover2, prods_ref2 = await _refresh_video_play_url(
        db_session,
        user,
        vid,
        channel_handle="shopw6",
        crawler=crawler,
        force_page_refetch=False,
    )
    assert status2 == 302
    assert "FRESH_SIG" in play_api2
    assert direct_url2.endswith("_fresh.mp4")
    assert tt_chain2 == "chain_w6_fresh"
    assert cover2 == tunnel.video_page_cover
    assert prods_ref2 == 1
    assert tunnel.video_page_calls == 1
    assert tunnel.creator_list_calls == 0

    # Verify M0 clean product images were upserted in DB
    async with with_tenant_tx(db_session, user.id):
        tp = (
            await db_session.execute(
                select(TiktokProduct).where(TiktokProduct.user_id == user.id, TiktokProduct.product_id == PROD_W6)
            )
        ).scalar_one()
    assert tp.cover_url == GOOD_IMG_1
    assert tp.images_json == [GOOD_IMG_1, GOOD_IMG_2]

    # 3c. Manual POST /api/v3/library/videos/{id}/refresh (default force_page_refetch=True -> refreshed_via="video_page")
    tunnel.play_api_fail_first = False
    tunnel.video_page_calls = 0
    tunnel.video_page_cover = "https://p16-common-sign.tiktokcdn.com/manual-refreshed-cover.jpeg"
    resp = await client.post(f"/api/v3/library/videos/{VID_W6}/refresh", headers=headers, json={})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["refreshed_via"] == "video_page"
    assert data["cover_url"] == "https://p16-common-sign.tiktokcdn.com/manual-refreshed-cover.jpeg"
    assert data["products_refreshed"] == 1
    assert data["followed_redirects"] is False
    assert tunnel.video_page_calls == 1
    assert tunnel.creator_list_calls == 0


# =============================================================================
# TC-W6.4 — M2: crawl_channel Updates play_url/play_api_url & Never Overwrites With Empty
# =============================================================================


@pytest.mark.asyncio
async def test_tc_w6_4_m2_crawl_channel_updates_play_urls_and_protects_non_empty(
    w6_bundle: tuple[FastAPI, AsyncClient, ScriptableTunnelHub, RecordingRealtimeHub, TiktokCrawlerService, ShopeeGateway],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-W6.4: Re-crawling updates play_url/play_api_url when non-empty and preserves existing values when empty."""
    _, _, tunnel, _, crawler, _ = w6_bundle
    user, _, _ = await create_verified_user(email="w6_m2b@test.local", plan_code="vip1")

    async with with_tenant_tx(db_session, user.id):
        ch = TiktokChannel(user_id=user.id, handle="shopw6", sec_uid="SEC_W6_01")
        db_session.add(ch)
        await db_session.flush()
        db_session.add(
            TiktokVideo(
                user_id=user.id,
                channel_id=ch.id,
                video_id=VID_W6,
                description="Initial",
                cover_url="https://old-cover.example/c0.jpg",
                play_url="https://old-play.example/p0.mp4",
                play_api_url="https://www.tiktok.com/aweme/v1/play/?signaturev3=INIT",
                tt_chain_token="init_chain",
            )
        )
        await db_session.flush()
    await db_session.commit()

    # Crawl 1: returns fresh non-empty play_url, play_api_url, cover_url, and clean product images
    anchor_1 = json.dumps(
        [{"type": 33, "keyword": "SP1", "extra": json.dumps({"product_id": PROD_W6, "title": "SP1", "img": [GOOD_URI_1]})}]
    )
    tunnel.creator_list_payload = {
        "hasMore": False,
        "itemList": [
            {
                "id": VID_W6,
                "desc": "Updated desc 1",
                "createTime": 1733000100,
                "isECVideo": 1,
                "video": {
                    "duration": 20,
                    "cover": "https://new-cover.example/c1.jpg",
                    "playAddr": "https://new-cdn.example/p1.mp4",
                    "claInfo": {
                        "captionInfos": [
                            {"urlList": ["https://www.tiktok.com/aweme/v1/play/?video_id=v1&signaturev3=NEW1"]}
                        ]
                    },
                },
                "stats": {"playCount": 12000},
                "anchors": [{"type": 35, "extra": anchor_1}],
            }
        ],
    }
    # Ensure video_page also has new play_api for first_video_id fallback
    tunnel.video_page_play_api = "https://www.tiktok.com/aweme/v1/play/?video_id=v1&signaturev3=NEW1"
    await crawler.crawl_channel(db_session, user, ch)

    async with with_tenant_tx(db_session, user.id):
        v1 = (
            await db_session.execute(
                select(TiktokVideo)
                .where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == VID_W6)
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        p1 = (
            await db_session.execute(
                select(TiktokProduct)
                .where(TiktokProduct.user_id == user.id, TiktokProduct.product_id == PROD_W6)
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
    assert v1.play_url == "https://new-cdn.example/p1.mp4"
    assert "NEW1" in v1.play_api_url
    assert v1.cover_url == "https://new-cover.example/c1.jpg"
    assert p1.cover_url == GOOD_IMG_1
    assert p1.images_json == [GOOD_IMG_1]

    # Crawl 2: returns EMPTY strings for URLs and EMPTY images array -> MUST NOT overwrite existing non-empty fields!
    anchor_empty = json.dumps(
        [{"type": 33, "keyword": "", "extra": json.dumps({"product_id": PROD_W6, "title": "", "img": []})}]
    )
    tunnel.video_page_play_api = ""
    tunnel.video_page_cover = ""
    tunnel.creator_list_payload = {
        "hasMore": False,
        "itemList": [
            {
                "id": VID_W6,
                "desc": "",
                "createTime": 1733000100,
                "isECVideo": 1,
                "video": {"duration": 0, "cover": "", "playAddr": ""},
                "stats": {"playCount": 15000},
                "anchors": [{"type": 35, "extra": anchor_empty}],
            }
        ],
    }
    await crawler.crawl_channel(db_session, user, ch)

    async with with_tenant_tx(db_session, user.id):
        v2 = (
            await db_session.execute(
                select(TiktokVideo)
                .where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == VID_W6)
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        p2 = (
            await db_session.execute(
                select(TiktokProduct)
                .where(TiktokProduct.user_id == user.id, TiktokProduct.product_id == PROD_W6)
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
    assert v2.play_url == "https://new-cdn.example/p1.mp4"
    assert "NEW1" in v2.play_api_url
    assert v2.cover_url == "https://new-cover.example/c1.jpg"
    assert v2.views == 15000
    assert p2.cover_url == GOOD_IMG_1
    assert p2.images_json == [GOOD_IMG_1]


# =============================================================================
# TC-W6.5 — M3: Single Auto-Refresh Retry on `cdn_expired` (No Infinite Loop)
# =============================================================================


@pytest.mark.asyncio
async def test_tc_w6_5_m3_download_auto_retry_once_on_cdn_expired_and_no_infinite_loop(
    w6_bundle: tuple[FastAPI, AsyncClient, ScriptableTunnelHub, RecordingRealtimeHub, TiktokCrawlerService, ShopeeGateway],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-W6.5: cdn_expired HTTP 403 triggers WS refreshing_url + 2-tier refresh + 1 retry with new message_id; 2nd fail stops."""
    _, client, tunnel, realtime, _, _ = w6_bundle
    user, token, _ = await create_verified_user(email="w6_m3@test.local", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}
    tunnel.online_machines.add((str(user.id), "pc-dl"))

    async with with_tenant_tx(db_session, user.id):
        ch = TiktokChannel(user_id=user.id, handle="shopw6", sec_uid="SEC_W6_01")
        db_session.add(ch)
        await db_session.flush()
        db_session.add(
            TiktokVideo(
                user_id=user.id,
                channel_id=ch.id,
                video_id=VID_W6,
                description="CDN expired auto retry",
                play_url="https://v16-web-newkey.tiktokcdn.com/stale_6h.mp4",
                play_api_url=f"https://www.tiktok.com/aweme/v1/play/?video_id=v_old&item_id={VID_W6}&signaturev3=SIG_LIVE",
                local_status="REMOTE",
                mix_status="NOT_DOWNLOADED",
            )
        )
        await db_session.flush()
    await db_session.commit()

    # Case A: 1st download fails with cdn_expired HTTP 403 -> auto-refresh + 2nd attempt succeeds!
    tunnel.download_fail_modes = ["cdn_expired: HTTP 403 Forbidden", None]
    r_ok = await client.post("/api/v3/downloads", headers=headers, json={"video_ids": [VID_W6], "target_machine_id": "pc-dl"})
    assert r_ok.status_code == 201, r_ok.text
    assert r_ok.json()["completed"] == 1
    assert r_ok.json()["jobs"][0]["status"] == "COMPLETED"

    dl_calls = [d for d in tunnel.dispatches if d["action"] == "download"]
    assert len(dl_calls) == 2
    assert dl_calls[0]["message_id"] != dl_calls[1]["message_id"]
    assert dl_calls[0]["payload"]["cdn_url"] == "https://v16-web-newkey.tiktokcdn.com/stale_6h.mp4"
    assert dl_calls[1]["payload"]["cdn_url"] != "https://v16-web-newkey.tiktokcdn.com/stale_6h.mp4"
    assert any(
        ev == "download.progress" and payload.get("stage") == "refreshing_url"
        for _, ev, payload in realtime.events
    )

    # Case B: Both 1st and 2nd download fail with HTTP 403 -> stops at 2 attempts, FAILED (no infinite loop!)
    tunnel.dispatches.clear()
    tunnel.download_fail_modes = ["cdn_expired: HTTP 403", "cdn_expired: HTTP 403"]
    r_fail = await client.post("/api/v3/downloads", headers=headers, json={"video_ids": [VID_W6], "target_machine_id": "pc-dl"})
    assert r_fail.status_code == 201
    assert r_fail.json()["failed"] == 1
    assert r_fail.json()["jobs"][0]["status"] == "FAILED"
    assert len([d for d in tunnel.dispatches if d["action"] == "download"]) == 2

    # Confirm DB DownloadJob persisted FAILED
    async with with_tenant_tx(db_session, user.id):
        dj = await db_session.get(DownloadJob, uuid.UUID(r_fail.json()["jobs"][0]["id"]))
        assert dj is not None and dj.status == "FAILED"


# =============================================================================
# TC-W6.6 — M4: Product Media Refresh Endpoint & 1-Time Auto-Rescue in Matching
# =============================================================================


@pytest.mark.asyncio
async def test_tc_w6_6_m4_refresh_product_media_and_auto_rescue_in_matching(
    w6_bundle: tuple[FastAPI, AsyncClient, ScriptableTunnelHub, RecordingRealtimeHub, TiktokCrawlerService, ShopeeGateway],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """TC-W6.6: Refresh 1 product from 1 source video + auto-rescue on fake icon & 404 in search & bulk-auto (0-byte VPS)."""
    _, client, tunnel, _, _, _ = w6_bundle
    user, token, _ = await create_verified_user(email="w6_m4@test.local", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}
    acc = await _seed_shopee_acc(db_session, user.id, spc_u="8800112255")

    async def _fake_validate_public_url(url: str, *, require_https: bool = False) -> str:
        _ = require_https
        return url

    monkeypatch.setattr("app.services.matching.search_engine.async_validate_public_url", _fake_validate_public_url)

    async with with_tenant_tx(db_session, user.id):
        ch = TiktokChannel(user_id=user.id, handle="shopw6", sec_uid="SEC_W6_01")
        db_session.add(ch)
        await db_session.flush()
        db_session.add(
            TiktokVideo(
                user_id=user.id,
                channel_id=ch.id,
                video_id=VID_W6,
                description="Product media source",
                cover_url="https://old-cover.example/old.jpg",
            )
        )
        db_session.add(
            TiktokProduct(
                user_id=user.id,
                product_id=PROD_W6,
                title="Áo Khoác Dù Nam",
                cover_url=FAKE_CART_ICON,
                images_json=[FAKE_CART_ICON],
            )
        )
        await db_session.flush()
        db_session.add(TiktokVideoProduct(user_id=user.id, video_id=VID_W6, product_id=PROD_W6))
        await db_session.flush()
    await db_session.commit()

    # (a) Explicit endpoint POST /api/v3/matching/products/{pid}/refresh-media
    ref_resp = await client.post(f"/api/v3/matching/products/{PROD_W6}/refresh-media", headers=headers, json={})
    assert ref_resp.status_code == 200, ref_resp.text
    ref_data = ref_resp.json()
    assert ref_data["product_id"] == PROD_W6
    assert ref_data["refreshed_from_video_id"] == VID_W6
    assert ref_data["cover_url"] == GOOD_IMG_1
    assert ref_data["images"] == [GOOD_IMG_1, GOOD_IMG_2]
    assert tunnel.video_page_calls == 1
    assert tunnel.creator_list_calls == 0

    # (b) Auto-rescue in POST /api/v3/matching/search when product has dead 404 image URL
    dead_url = f"{TIKTOK_OEC_IMAGE_PREFIX}tos-alisg-i-aphluv4xwc-sg/deleted_by_shop{TIKTOK_OEC_IMAGE_SUFFIX}"
    tunnel.dead_image_urls.add(dead_url)
    async with with_tenant_tx(db_session, user.id):
        tp = (await db_session.execute(select(TiktokProduct).where(TiktokProduct.user_id == user.id, TiktokProduct.product_id == PROD_W6))).scalar_one()
        tp.cover_url = dead_url
        tp.images_json = [dead_url]
        await db_session.flush()
    await db_session.commit()

    tunnel.video_page_calls = 0
    s_404 = await client.post(
        "/api/v3/matching/search",
        headers=headers,
        json={"product_id": PROD_W6, "mode": "image", "account_id": str(acc.id)},
    )
    assert s_404.status_code == 200, s_404.text
    assert len(s_404.json()["candidates"]) == 1
    assert s_404.json()["candidates"][0]["item_id"] == SHOPEE_ITEM_W6
    assert tunnel.video_page_calls == 1

    # (c) Auto-rescue in POST /api/v3/matching/search when product has legacy fake cart icon
    async with with_tenant_tx(db_session, user.id):
        tp = (await db_session.execute(select(TiktokProduct).where(TiktokProduct.user_id == user.id, TiktokProduct.product_id == PROD_W6))).scalar_one()
        tp.cover_url = FAKE_CART_ICON
        tp.images_json = [FAKE_CART_ICON]
        await db_session.flush()
    await db_session.commit()

    tunnel.video_page_calls = 0
    s_fake = await client.post(
        "/api/v3/matching/search",
        headers=headers,
        json={"product_id": PROD_W6, "mode": "image", "image_index": 1, "account_id": str(acc.id)},
    )
    assert s_fake.status_code == 200, s_fake.text
    assert len(s_fake.json()["candidates"]) == 1
    assert tunnel.video_page_calls == 1

    # (d) Auto-rescue in POST /api/v3/matching/bulk-auto (mode="image") when product has dead 404 image
    async with with_tenant_tx(db_session, user.id):
        tp = (await db_session.execute(select(TiktokProduct).where(TiktokProduct.user_id == user.id, TiktokProduct.product_id == PROD_W6))).scalar_one()
        tp.cover_url = dead_url
        tp.images_json = [dead_url]
        tp.auto_match_status = "PENDING"
        await db_session.flush()
    await db_session.commit()

    tunnel.video_page_calls = 0
    bulk_resp = await client.post(
        "/api/v3/matching/bulk-auto",
        headers=headers,
        json={"product_ids": [PROD_W6], "mode": "image", "account_id": str(acc.id)},
    )
    assert bulk_resp.status_code == 200, bulk_resp.text
    assert bulk_resp.json()["errors"] == 0
    assert bulk_resp.json()["processed"] == 1
    assert tunnel.video_page_calls == 1
    assert _count_files_with_ext(tmp_path, ".jpg") == 0


# =============================================================================
# TC-W6.7 + TC-W6.8 — M5: Protected cleanup-storage + Auto sync_assets_on_connect
# =============================================================================


@pytest.mark.asyncio
async def test_tc_w6_7_and_w6_8_m5_cleanup_storage_protects_and_auto_syncs_db(
    w6_bundle: tuple[FastAPI, AsyncClient, ScriptableTunnelHub, RecordingRealtimeHub, TiktokCrawlerService, ShopeeGateway],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-W6.7 & TC-W6.8: cleanup-storage sends protected_asset_ids, removes expired renders, auto-syncs DB + WS library.synced."""
    _, client, tunnel, realtime, _, _ = w6_bundle
    user, token, _ = await create_verified_user(email="w6_m5a@test.local", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}
    acc = await _seed_shopee_acc(db_session, user.id, spc_u="8800112266")

    mid = "pc-clean-01"
    vid_prot = "7588990011223344601"
    vid_exp = "7588990011223344602"
    tunnel.online_machines.add((str(user.id), mid))
    tunnel.disk_assets[mid] = {f"src_{vid_prot}", "rnd_protected", f"src_{vid_exp}", "rnd_expired"}

    async with with_tenant_tx(db_session, user.id):
        db_session.add_all(
            [
                TiktokVideo(
                    user_id=user.id,
                    video_id=vid_prot,
                    local_status="MIXED",
                    mix_status="MIXED",
                    asset_id=f"src_{vid_prot}",
                    latest_render_asset_id="rnd_protected",
                ),
                TiktokVideo(
                    user_id=user.id,
                    video_id=vid_exp,
                    local_status="MIXED",
                    mix_status="MIXED",
                    asset_id=f"src_{vid_exp}",
                    latest_render_asset_id="rnd_expired",
                ),
                MediaAsset(user_id=user.id, asset_id=f"src_{vid_prot}", kind="SOURCE", device_machine_id=mid, byte_size=100),
                MediaAsset(user_id=user.id, asset_id="rnd_protected", kind="RENDER", device_machine_id=mid, byte_size=200),
                MediaAsset(user_id=user.id, asset_id=f"src_{vid_exp}", kind="SOURCE", device_machine_id=mid, byte_size=100),
                MediaAsset(user_id=user.id, asset_id="rnd_expired", kind="RENDER", device_machine_id=mid, byte_size=200),
            ]
        )
        await db_session.flush()
        db_session.add(
            PublishJob(
                user_id=user.id,
                idempotency_key="w6-protect-1",
                account_id=acc.id,
                tiktok_video_id=vid_prot,
                local_asset_id="rnd_protected",
                caption="Scheduled protected",
                status="SCHEDULED",
                checkpoint="QUEUED",
                target_date=vn_today(),
                scheduled_at=datetime.now(UTC) + timedelta(hours=3),
            )
        )
        await db_session.flush()
    await db_session.commit()

    resp = await client.post("/api/v3/system/cleanup-storage?retention_days=14", headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["renders_removed"] == 1

    # Verify protected_asset_ids passed to PC
    cleanup_calls = [d for d in tunnel.dispatches if d["action"] == "cleanup_storage"]
    assert len(cleanup_calls) == 1
    sent_protected = set(cleanup_calls[0]["payload"]["protected_asset_ids"])
    assert "rnd_protected" in sent_protected
    assert f"src_{vid_prot}" in sent_protected
    assert "rnd_expired" not in sent_protected

    # Verify auto sync_assets_on_connect ran (`check_assets` dispatched & WS `library.synced` emitted)
    assert any(d["action"] == "check_assets" and d["target_machine_id"] == mid for d in tunnel.dispatches)
    assert any(ev == "library.synced" and payload.get("removed") == 1 for _, ev, payload in realtime.events)

    # Verify DB state: rnd_expired deleted & vid_exp lowered to DOWNLOADED/UNMIXED; rnd_protected intact!
    async with with_tenant_tx(db_session, user.id):
        assets_left = {
            a.asset_id
            for a in (await db_session.execute(select(MediaAsset).where(MediaAsset.user_id == user.id))).scalars().all()
        }
        v_prot_db = (await db_session.execute(select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == vid_prot))).scalar_one()
        v_exp_db = (await db_session.execute(select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == vid_exp))).scalar_one()
    assert "rnd_protected" in assets_left
    assert "rnd_expired" not in assets_left
    assert v_prot_db.local_status == "MIXED"
    assert v_prot_db.latest_render_asset_id == "rnd_protected"
    assert v_exp_db.local_status == "DOWNLOADED"
    assert v_exp_db.mix_status == "UNMIXED"
    assert v_exp_db.latest_render_asset_id == ""


# =============================================================================
# TC-W6.9 — M5: Instant Missing-Asset Sync on Mix (Single-PC & Multi-PC Safe) + Publish LOCAL_ASSET_MISSING
# =============================================================================


@pytest.mark.asyncio
async def test_tc_w6_9_m5_instant_missing_asset_sync_on_mix_and_publish_multipc_safe(
    w6_bundle: tuple[FastAPI, AsyncClient, ScriptableTunnelHub, RecordingRealtimeHub, TiktokCrawlerService, ShopeeGateway],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-W6.9: Missing file during Mix syncs DB immediately (Multi-PC safe); missing file during Publish sets LOCAL_ASSET_MISSING."""
    _, client, tunnel, realtime, _, gateway = w6_bundle
    user, token, _ = await create_verified_user(email="w6_m5b@test.local", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}
    acc = await _seed_shopee_acc(db_session, user.id, spc_u="8800112277")

    presets = (await client.get("/api/v3/studio/presets", headers=headers)).json()["items"]
    preset_id = presets[0]["id"]

    vid_single = "7588990011223344701"
    vid_multi = "7588990011223344702"
    tunnel.online_machines.add((str(user.id), "pc-1"))
    tunnel.online_machines.add((str(user.id), "pc-2"))
    # User manually deleted src_vid_single and src_vid_multi on pc-1, while pc-2 still has src_vid_multi!
    tunnel.disk_assets["pc-1"] = set()
    tunnel.disk_assets["pc-2"] = {f"src_{vid_multi}"}

    async with with_tenant_tx(db_session, user.id):
        db_session.add_all(
            [
                TiktokVideo(
                    user_id=user.id,
                    video_id=vid_single,
                    local_status="DOWNLOADED",
                    mix_status="UNMIXED",
                    asset_id=f"src_{vid_single}",
                ),
                MediaAsset(user_id=user.id, asset_id=f"src_{vid_single}", kind="SOURCE", device_machine_id="pc-1", byte_size=100),
                TiktokVideo(
                    user_id=user.id,
                    video_id=vid_multi,
                    local_status="DOWNLOADED",
                    mix_status="UNMIXED",
                    asset_id=f"src_{vid_multi}",
                ),
                MediaAsset(
                    user_id=user.id,
                    asset_id=f"src_{vid_multi}",
                    kind="SOURCE",
                    device_machine_id="pc-1",
                    byte_size=100,
                    created_at=datetime.now(UTC),
                ),
                MediaAsset(
                    user_id=user.id,
                    asset_id=f"src_{vid_multi}",
                    kind="SOURCE",
                    device_machine_id="pc-2",
                    byte_size=100,
                    created_at=datetime.now(UTC) - timedelta(minutes=5),
                ),
            ]
        )
        await db_session.flush()
    await db_session.commit()

    # Case A: Single-PC Mix gets source_asset_not_found -> instant sync demotes vid_single to REMOTE!
    tunnel.mix_fail_error = "source_asset_not_found: file removed from disk"
    mix_s = await client.post("/api/v3/studio/mix/apply-bulk", headers=headers, json={"video_ids": [vid_single], "preset_id": preset_id})
    assert mix_s.status_code == 200
    assert mix_s.json()["failed"] == 1

    async with with_tenant_tx(db_session, user.id):
        vs = (await db_session.execute(select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == vid_single))).scalar_one()
    assert vs.local_status == "REMOTE"
    assert vs.mix_status == "NOT_DOWNLOADED"
    assert vs.asset_id == ""
    assert any(ev == "library.synced" for _, ev, _ in realtime.events)

    # Case B: Multi-PC Mix on pc-1 gets source_asset_not_found -> removes pc-1 row ONLY, keeps vid_multi DOWNLOADED because pc-2 still has it!
    mix_m = await client.post("/api/v3/studio/mix/apply-bulk", headers=headers, json={"video_ids": [vid_multi], "preset_id": preset_id})
    assert mix_m.status_code == 200
    async with with_tenant_tx(db_session, user.id):
        vm = (await db_session.execute(select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == vid_multi))).scalar_one()
        remaining_multi_assets = (
            await db_session.execute(
                select(MediaAsset).where(MediaAsset.user_id == user.id, MediaAsset.asset_id == f"src_{vid_multi}")
            )
        ).scalars().all()
    assert vm.local_status == "DOWNLOADED"
    assert [a.device_machine_id for a in remaining_multi_assets] == ["pc-2"]

    # Case C: Publish hits local_asset_not_found during upload_cdn -> sets error_code=LOCAL_ASSET_MISSING + syncs DB!
    vid_pub = "7588990011223344703"
    tunnel.disk_assets["pc-1"] = set()
    async with with_tenant_tx(db_session, user.id):
        db_session.add(
            TiktokVideo(
                user_id=user.id,
                video_id=vid_pub,
                local_status="MIXED",
                mix_status="MIXED",
                asset_id=f"src_{vid_pub}",
                latest_render_asset_id="rnd_gone",
            )
        )
        db_session.add(
            MediaAsset(user_id=user.id, asset_id="rnd_gone", kind="RENDER", device_machine_id="pc-1", byte_size=500)
        )
        await db_session.flush()
        pjob = PublishJob(
            user_id=user.id,
            idempotency_key="w6-missing-pub",
            account_id=acc.id,
            tiktok_video_id=vid_pub,
            local_asset_id="rnd_gone",
            caption="Publish missing local asset",
            status="SCHEDULED",
            checkpoint="QUEUED",
            target_date=vn_today(),
            scheduled_at=datetime.now(UTC),
        )
        db_session.add(pjob)
        await db_session.flush()
        pjob_id = pjob.id
    await db_session.commit()

    tunnel.upload_cdn_fail_error = "local_asset_not_found: rnd_gone.mp4 missing"
    executor = PublishExecutor(
        execution_mode="api",
        gateway=gateway,
        tunnel_hub=tunnel,
        realtime_hub=realtime,
        vod_settle_delay_sec=0.0,
    )
    pub_res = await executor.execute_job(db_session, user_id=user.id, job_id=pjob_id)
    assert pub_res.ok is False
    assert pub_res.status == "FAILED"
    assert pub_res.error_code == "LOCAL_ASSET_MISSING"

    async with with_tenant_tx(db_session, user.id):
        pj_db = await db_session.get(PublishJob, pjob_id)
        vp_db = (await db_session.execute(select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == vid_pub))).scalar_one()
    assert pj_db is not None and pj_db.error_code == "LOCAL_ASSET_MISSING"
    assert vp_db.local_status == "REMOTE"
    assert vp_db.latest_render_asset_id == ""


# =============================================================================
# TC-W6.10 — 2-Tenant FORCE RLS Isolation (`svs_app` NOBYPASSRLS) Across Wave 6
# =============================================================================


@pytest.mark.asyncio
async def test_tc_w6_10_two_tenant_force_rls_isolation_under_svs_app(
    w6_bundle: tuple[FastAPI, AsyncClient, ScriptableTunnelHub, RecordingRealtimeHub, TiktokCrawlerService, ShopeeGateway],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-W6.10: Strict 2-tenant FORCE RLS under svs_app — User B cannot see/prune/refresh User A's media or products."""
    _, client, tunnel, _, _, _ = w6_bundle
    user_a, token_a, _ = await create_verified_user(email="w6_rls_a@test.local", plan_code="vip1")
    user_b, token_b, _ = await create_verified_user(email="w6_rls_b@test.local", plan_code="vip1")
    h_b = {"Authorization": f"Bearer {token_b}"}
    acc_a = await _seed_shopee_acc(db_session, user_a.id, spc_u="8800112288")

    tunnel.online_machines.add((str(user_a.id), "pc-tenant-a"))
    tunnel.disk_assets["pc-tenant-a"] = {"rnd_a_secret"}

    async with with_tenant_tx(db_session, user_a.id):
        ch_a = TiktokChannel(user_id=user_a.id, handle="shop_tenant_a")
        db_session.add(ch_a)
        await db_session.flush()
        db_session.add(
            TiktokVideo(
                user_id=user_a.id,
                channel_id=ch_a.id,
                video_id=VID_W6,
                local_status="MIXED",
                asset_id=f"src_{VID_W6}",
                latest_render_asset_id="rnd_a_secret",
            )
        )
        db_session.add(
            TiktokProduct(
                user_id=user_a.id,
                product_id=PROD_W6,
                title="Tenant A Product",
                cover_url=GOOD_IMG_1,
                images_json=[GOOD_IMG_1],
            )
        )
        await db_session.flush()
        db_session.add(TiktokVideoProduct(user_id=user_a.id, video_id=VID_W6, product_id=PROD_W6))
        db_session.add(
            MediaAsset(user_id=user_a.id, asset_id="rnd_a_secret", kind="RENDER", device_machine_id="pc-tenant-a", byte_size=100)
        )
        db_session.add(
            PublishJob(
                user_id=user_a.id,
                idempotency_key="rls-a-job",
                account_id=acc_a.id,
                tiktok_video_id=VID_W6,
                local_asset_id="rnd_a_secret",
                caption="Tenant A only",
                status="SCHEDULED",
                checkpoint="QUEUED",
                target_date=vn_today(),
                scheduled_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )
        await db_session.flush()
    await db_session.commit()

    # 1. Service-level FORCE RLS: User B's protected IDs & prune_superseded_renders see ZERO of User A's records
    prot_a = await get_protected_asset_ids(db_session, user_a.id)
    prot_b = await get_protected_asset_ids(db_session, user_b.id)
    assert "rnd_a_secret" in prot_a
    assert prot_b == set()

    prune_b = await prune_superseded_renders(
        db_session,
        user_b.id,
        video_id=VID_W6,
        keep_asset_id="",
        tunnel=tunnel,
    )
    assert prune_b["removed"] == []
    assert "rnd_a_secret" in tunnel.disk_assets["pc-tenant-a"]

    # 2. HTTP-level FORCE RLS: User B gets 404 on User A's video refresh & product media refresh, and offline on cleanup
    assert (await client.post(f"/api/v3/library/videos/{VID_W6}/refresh", headers=h_b, json={})).status_code == 404
    assert (await client.post(f"/api/v3/matching/products/{PROD_W6}/refresh-media", headers=h_b, json={})).status_code == 404
    cleanup_b = await client.post("/api/v3/system/cleanup-storage", headers=h_b)
    assert cleanup_b.status_code == 200
    assert cleanup_b.json()["desktop_online"] is False
    assert "rnd_a_secret" in tunnel.disk_assets["pc-tenant-a"]
    _ = token_a
