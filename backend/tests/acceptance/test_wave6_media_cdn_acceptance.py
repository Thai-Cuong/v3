"""Independent R1 Acceptance Suite for Wave 6 (`WAVE-6-MEDIA-CDN-LIFECYCLE`, `W6_T2_be`).

Executed against real PostgreSQL 16 (`svs_migrator` DDL + `svs_app` `NOSUPERUSER NOBYPASSRLS` runtime)
and isolated Redis DB 4 (`r1be:`). Verifies 0 schema migrations and full M0-M5 spec parity:
- Schema & RLS Invariants: 0 new migrations (`001_initial_v3_schema`), `svs_app` `NOBYPASSRLS`, 24 FORCE RLS tables
- TC-W6.0: M0 (P0) 800x800 OEC product image normalization, priority extraction, cap 9, & fake cart icon blocking
- TC-W6.1: M1 safe old-render pruning on remix (`studio` & `quick-run`), Multi-PC offline safety, best-effort resilience
- TC-W6.2: M1 active `PublishJob` render protection & post-job cleanup (`CANCELLED`, `outcome-review`, `PUBLISHED`)
- TC-W6.3: M2 2-tier single-video refresh (Tier 1 `play_api`, Tier 1->Tier 2 escalation, manual `force_page_refetch=True`, 0 channel crawl)
- TC-W6.4: M2 `crawl_channel` `play_url`/`play_api_url` updates & SQL `COALESCE(NULLIF(...))` protection against empty overwrite
- TC-W6.5: M3 1-time `cdn_expired` auto-refresh retry in `_execute_desktop_download` (distinct `message_id`, no infinite loop)
- TC-W6.6: M4 `POST /matching/products/{pid}/refresh-media` (newest video) & 1-time auto-rescue in `search` & `bulk-auto` (0B VPS)
- TC-W6.7 & TC-W6.8: M5 `POST /system/cleanup-storage` `protected_asset_ids` + automatic `sync_assets_on_connect` + `library.synced`
- TC-W6.9: M5 instant missing-asset sync on Mix, `pipeline/quick-run` (`409 LOCAL_ASSET_MISSING`), Multi-PC preservation, & Publish `LOCAL_ASSET_MISSING`
- TC-W6.10 (Backend): Strict 2-tenant `FORCE RLS` isolation under `svs_app` across all Wave 6 services and endpoints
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
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.quota import vn_today
from app.core.security import encrypt_secret
from app.core.security_guard import clear_crawl_cooldown
from app.main import create_app
from app.models.publishing import PublishJob
from app.models.shopee import ShopeeAccount
from app.models.studio import MediaAsset, MixPreset, RenderJob
from app.models.tiktok import DownloadJob, TiktokChannel, TiktokProduct, TiktokVideo, TiktokVideoProduct
from app.services.infra.egress_client import EgressClient
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.tunnel_hub import TunnelHub, TunnelRpcError
from app.services.matching.search_engine import MatcherEngine
from app.services.publishing.executor import VOD_BIZ_ID, PublishExecutor, get_wangsu_iv
from app.services.shopee.gateway_timeline import ShopeeGateway
from app.services.studio.media_gc import ACTIVE_PUBLISH_JOB_STATUSES, get_protected_asset_ids, prune_superseded_renders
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

R1_VID_1 = "7591002200330044001"
R1_VID_2 = "7591002200330044002"
R1_PROD_1 = "1732100200300400501"
R1_SHOPEE_ITEM = "2599081227198765001"
R1_SHOPEE_SHOP = "1099911943987654001"
FAKE_SHOPIFY_URL = f"https://p16-oec-va.ibyteimg.com/tos-maliva-i-o3syd03w52-us/{PLACEHOLDER_SHOP_ICON_SUBSTR}"
FAKE_SHOPIFY_UPPER = f"https://p16-oec-sg.ibyteimg.com/tos-alisg/{PLACEHOLDER_SHOP_ICON_SUBSTR.upper()}"
R1_URI_A = "tos-alisg-i-aphluv4xwc-sg/11223344556677889900aabbccddeeff"
R1_URI_B = "tos-alisg-i-aphluv4xwc-sg/ffeeddccbbaa00998877665544332211"
R1_IMG_A = f"{TIKTOK_OEC_IMAGE_PREFIX}{R1_URI_A}{TIKTOK_OEC_IMAGE_SUFFIX}"
R1_IMG_B = f"{TIKTOK_OEC_IMAGE_PREFIX}{R1_URI_B}{TIKTOK_OEC_IMAGE_SUFFIX}"


def _count_ext(root: Path, ext: str) -> int:
    return sum(1 for _ in root.rglob(f"*{ext}"))


def _make_jpeg_b64(width: int = 360, height: int = 360) -> str:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(25, 110, 195)).save(buf, format="JPEG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _enc_vod_ak(plain: str) -> str:
    raw = plain.encode("utf-8")
    pad = 16 - (len(raw) % 16)
    padded = raw + bytes([pad] * pad)
    enc = Cipher(algorithms.AES(f"shopee_vod_{VOD_BIZ_ID:05d}".encode()), modes.CBC(get_wangsu_iv())).encryptor()
    return base64.b64encode(enc.update(padded) + enc.finalize()).decode("ascii")


class R1W6Signer:
    async def sign_request(self, *, profile_name: str, url: str, body_b64: str = "") -> dict[str, Any]:
        _ = (profile_name, url, body_b64)
        return {
            "ok": True,
            "headers": {
                "x-sap-ri": "r1w6sapri001122334455",
                "af-ac-enc-dat": "R1_W6_ENC_DAT",
                "af-ac-enc-sz-token": "R1_W6_SZ_TOK",
                "sfid": "R1_W6_SFID",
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


class R1W6Realtime(RealtimeHub):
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


class R1W6DesktopTunnel(TunnelHub):
    """Real `TunnelHub` subclass (executes genuine `sync_assets_on_connect` SQL) with deterministic RPC hooks."""

    def __init__(self, *, realtime_hub: RealtimeHub) -> None:
        super().__init__(realtime_hub=realtime_hub)
        self.online_machines: set[tuple[str, str]] = set()
        self.disk_assets: dict[str, set[str]] = {}
        self.dispatches: list[dict[str, Any]] = []

        self.delete_asset_raise: str | None = None
        self.download_errors: list[str | None] = []
        self.mix_error_by_machine: dict[str, str] = {}
        self.upload_cdn_error: str | None = None

        self.play_api_mode: str = "ok"  # "ok" | "html_200_once" | "403_once"
        self.play_api_calls: int = 0
        self.video_page_calls: int = 0
        self.last_video_page_id: str = ""
        self.creator_list_calls: int = 0

        self.video_page_cover: str = "https://p16-common-sign.tiktokcdn.com/r1-fresh-48h-cover.jpeg"
        self.video_page_signed_play: str = (
            f"https://www.tiktok.com/aweme/v1/play/?video_id=vid_r1&file_id=fid_r1&item_id={R1_VID_1}&signaturev3=SIG_R1_FRESH"
        )
        self.video_page_products: list[dict[str, Any]] = [
            {
                "product_id": R1_PROD_1,
                "title": "Túi Đeo Chéo Vải Canvas Chống Nước",
                "price": 159000,
                "img": [R1_URI_A, R1_URI_B],
            }
        ]
        self.creator_list_payload: dict[str, Any] | None = None
        self.image_status_overrides: dict[str, int] = {}

    def is_online(self, user_id: str | uuid.UUID, machine_id: str) -> bool:
        return (str(user_id), machine_id) in self.online_machines

    def get_online_devices(self, user_id: str | uuid.UUID) -> list[dict[str, Any]]:
        uid = str(user_id)
        return [
            {
                "machine_id": mid,
                "hostname": f"HOST-{mid}",
                "connected_at": f"2026-12-02T00:00:0{idx}+00:00",
                "online": True,
            }
            for idx, (u, mid) in enumerate(sorted(self.online_machines))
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
        mid = (target_machine_id or "").strip()
        if not mid:
            devs = self.get_online_devices(user_id)
            mid = str(devs[0]["machine_id"]) if devs else ""
        self.dispatches.append(
            {
                "user_id": str(user_id),
                "action": action,
                "payload": dict(payload),
                "target_machine_id": mid,
                "timeout_sec": timeout_sec,
                "message_id": message_id,
            }
        )

        if action == "delete_asset":
            if self.delete_asset_raise:
                raise TunnelRpcError(self.delete_asset_raise, action="delete_asset", machine_id=mid)
            aid = str(payload.get("asset_id") or "")
            if mid in self.disk_assets:
                self.disk_assets[mid].discard(aid)
            return {"deleted": True, "asset_id": aid}

        if action == "check_assets":
            requested = [str(a) for a in (payload.get("asset_ids") or [])]
            present = self.disk_assets.get(mid, set())
            return {"assets": {aid: 3_145_728 for aid in requested if aid in present}}

        if action == "cleanup_storage":
            protected = set(payload.get("protected_asset_ids") or [])
            removed: list[str] = []
            for aid in sorted(list(self.disk_assets.get(mid, set()))):
                if aid.startswith("rnd_") and aid not in protected:
                    self.disk_assets[mid].discard(aid)
                    removed.append(aid)
            return {
                "parts_removed": 2,
                "renders_removed": len(removed),
                "freed_bytes": len(removed) * 6_000_000,
                "removed_asset_ids": removed,
            }

        if action == "download":
            if self.download_errors:
                err = self.download_errors.pop(0)
                if err:
                    raise TunnelRpcError(err, action="download", machine_id=mid)
            aid = str(payload.get("asset_id") or "")
            if mid:
                self.disk_assets.setdefault(mid, set()).add(aid)
            return {
                "asset_id": aid,
                "file_size": 5_100_000,
                "md5": "r1dlmd5",
                "sha256": "r1dlsha",
                "duration_ms": 16200,
                "width": 1080,
                "height": 1920,
            }

        if action == "mix":
            if mid in self.mix_error_by_machine:
                raise TunnelRpcError(self.mix_error_by_machine[mid], action="mix", machine_id=mid)
            dst = str(payload.get("dst_asset_id") or "")
            if mid:
                self.disk_assets.setdefault(mid, set()).add(dst)
            return {
                "asset_id": dst,
                "file_size": 4_750_000,
                "md5": "r1mixmd5",
                "sha256": "r1mixsha",
                "duration_ms": 15900,
                "width": 1080,
                "height": 1920,
                "fps": 30.0,
            }

        if action == "upload_cdn":
            if self.upload_cdn_error:
                raise TunnelRpcError(self.upload_cdn_error, action="upload_cdn", machine_id=mid)
            return {
                "serviceid": "shopeeuss",
                "vid": str(payload.get("vid") or "vn-r1-w6-vid"),
                "video_url": "https://down-sp-vn.vod.susercontent.com/api/v4/11110124/mms/r1_w6.mp4",
                "cover_url": "https://down-vn.img.susercontent.com/file/r1_w6_cover",
                "md5": "r1pubmd5",
                "file_size": 4_750_000,
                "duration_ms": 15900,
                "width": 1080,
                "height": 1920,
            }

        if action == "http_proxy":
            return self._proxy_response(str(payload.get("url") or ""))

        return {"ok": True}

    def _proxy_response(self, url: str) -> dict[str, Any]:
        if "tiktok.com/embed/@" in url:
            handle = url.split("/embed/@", 1)[1].split("?", 1)[0].strip("/")
            state = {
                "source": {
                    "data": {
                        f"/embed/@{handle}": {
                            "userInfo": {"id": "77001", "nickname": handle},
                            "videoList": [{"id": R1_VID_1}],
                        }
                    }
                }
            }
            html = f'<html><script id="__FRONTITY_CONNECT_STATE__">{json.dumps(state)}</script></html>'
            return {
                "status_code": 200,
                "final_url": url,
                "headers": {"content-type": ["text/html"]},
                "set_cookies": ["ttwid=r1_ttwid; Path=/"],
                "body_b64": base64.b64encode(html.encode("utf-8")).decode("ascii"),
                "elapsed_ms": 12,
            }

        if "tiktok.com/@" in url and "/video/" in url:
            self.video_page_calls += 1
            vid_id = url.rsplit("/video/", 1)[1].split("?", 1)[0].strip("/")
            self.last_video_page_id = vid_id
            outer = json.dumps(
                [
                    {
                        "type": 33,
                        "keyword": p.get("title", ""),
                        "icon": FAKE_SHOPIFY_URL,
                        "extra": json.dumps(p),
                    }
                    for p in self.video_page_products
                ]
            )
            rehyd = {
                "__DEFAULT_SCOPE__": {
                    "webapp.video-detail": {
                        "itemInfo": {
                            "itemStruct": {
                                "id": vid_id,
                                "desc": f"Video R1 {vid_id}",
                                "createTime": 1733100000,
                                "isECVideo": 1,
                                "author": {"id": "77001", "secUid": "SEC_R1_W6", "nickname": "R1 Shop"},
                                "video": {
                                    "duration": 16,
                                    "cover": self.video_page_cover,
                                    "claInfo": {"captionInfos": [{"urlList": [self.video_page_signed_play]}]},
                                },
                                "stats": {"playCount": 88000, "diggCount": 3100, "commentCount": 90, "shareCount": 40},
                                "anchors": [{"type": 35, "extra": outer}],
                            }
                        }
                    }
                }
            }
            html = f'<html><script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">{json.dumps(rehyd)}</script></html>'
            return {
                "status_code": 200,
                "final_url": url,
                "headers": {"content-type": ["text/html"]},
                "set_cookies": ["tt_chain_token=r1_chain_fresh; Path=/"],
                "body_b64": base64.b64encode(html.encode("utf-8")).decode("ascii"),
                "elapsed_ms": 18,
            }

        if "tiktok.com/api/creator/item_list/" in url:
            self.creator_list_calls += 1
            body = self.creator_list_payload or {"hasMore": False, "itemList": []}
            return {
                "status_code": 200,
                "final_url": url,
                "headers": {"content-type": ["application/json"]},
                "set_cookies": [],
                "body_b64": base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                "elapsed_ms": 20,
            }

        if "tiktok.com/aweme/v1/play/" in url:
            self.play_api_calls += 1
            if self.play_api_mode == "403_once" and self.play_api_calls == 1:
                return {
                    "status_code": 403,
                    "final_url": url,
                    "headers": {"content-type": ["text/plain"]},
                    "set_cookies": [],
                    "body_b64": "",
                    "elapsed_ms": 10,
                }
            if self.play_api_mode == "html_200_once" and self.play_api_calls == 1:
                return {
                    "status_code": 200,
                    "final_url": url,
                    "headers": {"content-type": ["text/html"]},
                    "set_cookies": [],
                    "body_b64": base64.b64encode(b"<html>expired</html>").decode("ascii"),
                    "elapsed_ms": 10,
                }
            suffix = "page_fresh" if "SIG_R1_FRESH" in url else f"t1_{self.play_api_calls}"
            return {
                "status_code": 302,
                "final_url": url,
                "headers": {"Location": [f"https://v16-web-newkey.tiktokcdn.com/nowm/{R1_VID_1}_{suffix}.mp4"]},
                "set_cookies": [],
                "body_b64": "",
                "elapsed_ms": 12,
            }

        if url in self.image_status_overrides:
            code = self.image_status_overrides[url]
            return {
                "status_code": code,
                "final_url": url,
                "headers": {"content-type": ["text/plain"]},
                "set_cookies": [],
                "body_b64": "",
                "elapsed_ms": 8,
            }

        if "ibyteimg.com/" in url:
            return {
                "status_code": 200,
                "final_url": url,
                "headers": {"content-type": ["image/jpeg"]},
                "set_cookies": [],
                "body_b64": _make_jpeg_b64(480, 480),
                "elapsed_ms": 12,
            }

        def _json(payload_obj: dict[str, Any]) -> dict[str, Any]:
            return {
                "status_code": 200,
                "final_url": url,
                "headers": {"content-type": ["application/json"]},
                "set_cookies": [],
                "body_b64": base64.b64encode(json.dumps(payload_obj).encode("utf-8")).decode("ascii"),
                "elapsed_ms": 12,
            }

        if "/api/v2/biz/file/image" in url:
            return _json({"code": 0, "data": [{"file_id": "vn-r1-w6-img_tn"}]})
        if "/api/v4/search/get_image_bounding_box" in url:
            return _json({"error": 0, "candidate_boxes": {"list": [{"left": 10, "top": 10, "width": 300, "height": 300}]}})
        if "/api/v4/search/image_search/image_search" in url or "/api/v4/search/search_items" in url:
            return _json(
                {
                    "error": 0,
                    "data": {
                        "items": [
                            {
                                "itemid": R1_SHOPEE_ITEM,
                                "shopid": R1_SHOPEE_SHOP,
                                "name": "Túi Đeo Chéo Vải Canvas Chống Nước Cao Cấp",
                                "price": 15900000000,
                                "historical_sold": 3400,
                                "rating_star": 4.9,
                                "is_mall": True,
                                "image": "vn-r1-shopee-canvas",
                            }
                        ],
                        "search_result": [
                            {
                                "item_info": {
                                    "item_id": R1_SHOPEE_ITEM,
                                    "shop_id": R1_SHOPEE_SHOP,
                                    "name": "Túi Đeo Chéo Vải Canvas Chống Nước Cao Cấp",
                                    "price": 15900000000,
                                    "sold": 3400,
                                    "rating_star": 4.9,
                                    "is_mall": True,
                                    "image": "vn-r1-shopee-canvas",
                                },
                                "affiliate": {
                                    "comm_rate": 12000,
                                    "offer_link": f"https://s.shopee.vn/r1_{R1_SHOPEE_ITEM}",
                                },
                            }
                        ],
                    },
                }
            )
        if "/api/v2/biz/text/precheck" in url:
            return _json({"code": 0, "msg": "ok", "data": {}})
        if "/api/v2/post/content_check" in url:
            return _json({"code": 0, "msg": "ok", "data": []})
        if "/api/v2/biz/post/precheck" in url:
            return _json({"code": 0, "msg": "ok", "data": {"can_post": True, "extra_context": "ctx_r1_w6"}})
        if "/uploadapi/api/v1/vod/preupload" in url:
            return _json(
                {
                    "code": 0,
                    "data": {
                        "vid": "vn-r1-w6-vid",
                        "services": [
                            {
                                "serviceid": "shopeeuss",
                                "access_key": _enc_vod_ak("AKIA_R1_W6"),
                                "secret_key": "SECRET_R1_W6",
                                "bucket": "mms",
                                "uploaddomain": "https://up-sp-vn.vod.susercontent.com",
                                "slicesize": 1048576,
                            }
                        ],
                    },
                }
            )
        if "/uploadapi/api/v1/vod/reportupload" in url:
            return _json({"code": 0, "msg": "ok"})
        if "/api/v2/biz/post/create" in url:
            return _json({"code": 0, "msg": "ok", "data": {"post_id": "POST_R1_W6_001"}})

        return {"status_code": 404, "final_url": url, "headers": {}, "set_cookies": [], "body_b64": "", "elapsed_ms": 5}


@pytest_asyncio.fixture
async def r1_w6_env() -> AsyncIterator[
    tuple[FastAPI, AsyncClient, R1W6DesktopTunnel, R1W6Realtime, TiktokCrawlerService, ShopeeGateway]
]:
    app = create_app()
    realtime = R1W6Realtime()
    tunnel = R1W6DesktopTunnel(realtime_hub=realtime)
    signer = R1W6Signer()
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


async def _create_shopee_acc(db_session: AsyncSession, user_id: uuid.UUID, spc_u: str) -> ShopeeAccount:
    cookie = f"SPC_U={spc_u}; SPC_ST=.r1_w6_st_{spc_u}; SPC_F=r1spcf"
    async with with_tenant_tx(db_session, user_id):
        acc = ShopeeAccount(
            user_id=user_id,
            name=f"R1 Shop {spc_u}",
            spc_u=spc_u,
            cookie_whitelist_enc=encrypt_secret(cookie),
            has_spc_st=True,
            cookie_status="LIVE",
            egress_mode="pc_tunnel",
            device_profile_name=f"r1_prof_{spc_u}",
            device_model="SM-S918B",
            device_android_id="95352996d50ca3be",
            enabled=True,
        )
        db_session.add(acc)
        await db_session.flush()
        await db_session.refresh(acc)
    await db_session.commit()
    return acc


async def _create_preset(db_session: AsyncSession, user_id: uuid.UUID) -> str:
    async with with_tenant_tx(db_session, user_id):
        preset = MixPreset(
            user_id=user_id,
            name="R1 W6 Default Mix",
            is_default=True,
            params_json={"speed": 1.04, "crop_zoom": 3.0},
        )
        db_session.add(preset)
        await db_session.flush()
        pid = str(preset.id)
    await db_session.commit()
    return pid


# =============================================================================
# 0. Schema Lock & `svs_app` NOBYPASSRLS Verification (0 New Migrations)
# =============================================================================


@pytest.mark.asyncio
async def test_r1_w6_schema_zero_migrations_and_svs_app_nobypassrls(
    db_session: AsyncSession,
    migrator_session: AsyncSession,
) -> None:
    """Verify Wave 6 adds 0 DB migrations and runtime connects strictly as `svs_app` (`NOSUPERUSER NOBYPASSRLS`)."""
    role_row = (
        await db_session.execute(
            text("SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        )
    ).one()
    assert role_row[0] == "svs_app"
    assert role_row[1] is False
    assert role_row[2] is False

    ver = (await migrator_session.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
    assert ver == "005_admin_separation_schema"

    force_rls_count = (
        await migrator_session.execute(
            text(
                """
                SELECT count(*) FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind = 'r'
                  AND c.relrowsecurity IS TRUE AND c.relforcerowsecurity IS TRUE
                """
            )
        )
    ).scalar_one()
    assert int(force_rls_count) == 24


# =============================================================================
# 1. TC-W6.0 — M0 (P0): Real TikTok Shop 800x800 Product Images & Fake Icon Filter
# =============================================================================


@pytest.mark.asyncio
async def test_r1_tc_w6_0_m0_product_image_extraction_and_poisoned_legacy_filtering(
    r1_w6_env: tuple[FastAPI, AsyncClient, R1W6DesktopTunnel, R1W6Realtime, TiktokCrawlerService, ShopeeGateway],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-W6.0: Bare OEC URIs expand to 800x800 URLs (max 9), priority order preserved, fake cart icon blocked everywhere."""
    _, client, _, _, _, _ = r1_w6_env

    assert _normalize_product_image_url("   ") == ""
    assert _normalize_product_image_url(FAKE_SHOPIFY_URL) == ""
    assert _normalize_product_image_url(FAKE_SHOPIFY_UPPER) == ""
    assert _normalize_product_image_url(R1_URI_A) == R1_IMG_A
    assert _normalize_product_image_url(f"/{R1_URI_A}") == R1_IMG_A
    custom_tplv = "tos-alisg-i-aphluv4xwc-sg/customhash~tplv-aphluv4xwc-origin-jpeg.jpeg"
    assert _normalize_product_image_url(custom_tplv) == f"{TIKTOK_OEC_IMAGE_PREFIX}{custom_tplv}"

    # Priority order across `img`, `images`, `image_urls`, `cover_url`, `cover` + deduplication + cap 9
    hashes = [f"tos-alisg-i-aphluv4xwc-sg/r1_h_{idx:02d}" for idx in range(12)]
    pdata: dict[str, Any] = {
        "product_id": R1_PROD_1,
        "title": "Túi Canvas R1",
        "img": [hashes[0], FAKE_SHOPIFY_URL, {"url_list": [FAKE_SHOPIFY_UPPER, hashes[1]]}],
        "images": [{"uri": hashes[2]}, {"url": f"https://p16-oec-sg.ibyteimg.com/{hashes[3]}{TIKTOK_OEC_IMAGE_SUFFIX}"}],
        "image_urls": [hashes[0], hashes[4]],
        "cover_url": hashes[5],
        "cover": [hashes[6], hashes[7], hashes[8], hashes[9], hashes[10]],
    }
    inner = {"id": R1_PROD_1, "icon": {"url_list": [FAKE_SHOPIFY_URL]}}
    imgs = _extract_images(pdata, inner)
    assert len(imgs) == MAX_PRODUCT_IMAGES == 9
    assert imgs[0] == f"{TIKTOK_OEC_IMAGE_PREFIX}{hashes[0]}{TIKTOK_OEC_IMAGE_SUFFIX}"
    assert imgs[1] == f"{TIKTOK_OEC_IMAGE_PREFIX}{hashes[1]}{TIKTOK_OEC_IMAGE_SUFFIX}"
    assert all(PLACEHOLDER_SHOP_ICON_SUBSTR not in u.lower() for u in imgs)

    # When product has NO real images and only fake shopify icon -> empty list (never fake icon!)
    assert _extract_images({}, {"thumbnail": FAKE_SHOPIFY_UPPER, "icon": FAKE_SHOPIFY_URL}) == []

    # 2-layer anchor unpack (`type 35 -> type 33`)
    anchors = [
        {
            "type": 35,
            "extra": json.dumps([{"type": 33, "keyword": "Túi Canvas", "icon": FAKE_SHOPIFY_URL, "extra": json.dumps(pdata)}]),
        }
    ]
    unpacked = unpack_ec_products(anchors)
    assert len(unpacked) == 1
    assert len(unpacked[0]["images"]) == 9
    assert all(u.startswith(TIKTOK_OEC_IMAGE_PREFIX) and u.endswith(".jpeg") for u in unpacked[0]["images"])

    # API filtering on legacy poisoned DB rows (`GET /matching/table` & `GET /library/videos`)
    user, token, _ = await create_verified_user(email="r1_w6_m0@test.local", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}
    legacy_imgs = [FAKE_SHOPIFY_URL] + [
        f"{TIKTOK_OEC_IMAGE_PREFIX}tos-alisg-i-aphluv4xwc-sg/leg_{i}{TIKTOK_OEC_IMAGE_SUFFIX}" for i in range(11)
    ]
    async with with_tenant_tx(db_session, user.id):
        db_session.add(TiktokVideo(user_id=user.id, video_id=R1_VID_1, description="Legacy poisoned"))
        db_session.add(
            TiktokProduct(
                user_id=user.id,
                product_id=R1_PROD_1,
                title="Legacy Poisoned Product",
                cover_url=FAKE_SHOPIFY_URL,
                images_json=legacy_imgs,
            )
        )
        await db_session.flush()
        db_session.add(TiktokVideoProduct(user_id=user.id, video_id=R1_VID_1, product_id=R1_PROD_1))
        await db_session.flush()
    await db_session.commit()

    mt_res = await client.get("/api/v3/matching/table?page=1&page_size=20", headers=headers)
    assert mt_res.status_code == 200
    mt_item = mt_res.json()["items"][0]
    assert len(mt_item["images"]) == 9
    assert all(PLACEHOLDER_SHOP_ICON_SUBSTR not in u.lower() for u in mt_item["images"])
    assert mt_item["cover_url"] == mt_item["images"][0]

    lib_res = await client.get("/api/v3/library/videos?page=1&page_size=20", headers=headers)
    assert lib_res.status_code == 200
    assert lib_res.json()["items"][0]["products"][0]["cover_url"] == ""


# =============================================================================
# 2. TC-W6.1 & TC-W6.2 — M1: Safe Old-Render Pruning & Active PublishJob Protection
# =============================================================================


@pytest.mark.asyncio
async def test_r1_tc_w6_1_and_w6_2_m1_render_pruning_and_publish_job_protection(
    r1_w6_env: tuple[FastAPI, AsyncClient, R1W6DesktopTunnel, R1W6Realtime, TiktokCrawlerService, ShopeeGateway],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-W6.1 & TC-W6.2: Unprotected superseded renders pruned (keeping render_jobs & offline PC); active PublishJobs protected until finished/cancelled."""
    _, client, tunnel, realtime, _, gateway = r1_w6_env
    assert ACTIVE_PUBLISH_JOB_STATUSES == (
        "QUEUED",
        "SCHEDULED",
        "PREPARING_MIX",
        "READY",
        "RUNNING",
        "RETRY_WAIT",
        "OUTCOME_UNKNOWN",
    )

    user, token, _ = await create_verified_user(email="r1_w6_m1@test.local", plan_code="vip2")
    headers = {"Authorization": f"Bearer {token}"}
    acc = await _create_shopee_acc(db_session, user.id, spc_u="8911002201")
    preset_id = await _create_preset(db_session, user.id)

    tunnel.online_machines.add((str(user.id), "pc-main"))
    tunnel.disk_assets["pc-main"] = {f"src_{R1_VID_1}"}
    tunnel.disk_assets["pc-off"] = {"rnd_offline_copy"}

    async with with_tenant_tx(db_session, user.id):
        db_session.add(
            TiktokVideo(
                user_id=user.id,
                video_id=R1_VID_1,
                local_status="DOWNLOADED",
                mix_status="UNMIXED",
                asset_id=f"src_{R1_VID_1}",
            )
        )
        await db_session.flush()
        db_session.add(
            MediaAsset(
                user_id=user.id,
                asset_id=f"src_{R1_VID_1}",
                kind="SOURCE",
                device_machine_id="pc-main",
                byte_size=4_000_000,
            )
        )
        db_session.add(
            RenderJob(
                user_id=user.id,
                video_id=R1_VID_1,
                device_machine_id="pc-off",
                output_asset_id="rnd_offline_copy",
                status="COMPLETED",
            )
        )
        db_session.add(
            MediaAsset(
                user_id=user.id,
                asset_id="rnd_offline_copy",
                kind="RENDER",
                device_machine_id="pc-off",
                byte_size=3_500_000,
            )
        )
        await db_session.flush()
    await db_session.commit()

    # --- TC-W6.1: Mix #1 -> rnd_1, then Mix #2 -> rnd_2 without active PublishJob ---
    m1 = await client.post("/api/v3/studio/mix/apply-bulk", headers=headers, json={"video_ids": [R1_VID_1], "preset_id": preset_id})
    assert m1.status_code == 200
    rnd_1 = m1.json()["results"][0]["output_asset_id"]
    assert rnd_1 in tunnel.disk_assets["pc-main"]

    m2 = await client.post("/api/v3/studio/mix/apply-bulk", headers=headers, json={"video_ids": [R1_VID_1], "preset_id": preset_id})
    assert m2.status_code == 200
    rnd_2 = m2.json()["results"][0]["output_asset_id"]
    assert rnd_2 != rnd_1
    assert rnd_1 not in tunnel.disk_assets["pc-main"]
    assert rnd_2 in tunnel.disk_assets["pc-main"]
    # Offline PC copy untouched (`skipped_offline`)
    assert "rnd_offline_copy" in tunnel.disk_assets["pc-off"]

    async with with_tenant_tx(db_session, user.id):
        vid_row = (
            await db_session.execute(select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == R1_VID_1))
        ).scalar_one()
        render_jobs = (
            await db_session.execute(select(RenderJob).where(RenderJob.user_id == user.id, RenderJob.video_id == R1_VID_1))
        ).scalars().all()
        media_rows = (
            await db_session.execute(select(MediaAsset).where(MediaAsset.user_id == user.id, MediaAsset.kind == "RENDER"))
        ).scalars().all()
    await db_session.commit()

    assert vid_row.latest_render_asset_id == rnd_2
    assert len(render_jobs) == 3  # 1 seeded offline + 2 studio mixes (NEVER deleted!)
    assert {(m.device_machine_id, m.asset_id) for m in media_rows} == {("pc-off", "rnd_offline_copy"), ("pc-main", rnd_2)}

    # Best-effort resilience: if `delete_asset` raises RPC error, Mix STILL succeeds!
    tunnel.delete_asset_raise = "disk_busy_temp_error"
    m3 = await client.post("/api/v3/studio/mix/apply-bulk", headers=headers, json={"video_ids": [R1_VID_1], "preset_id": preset_id})
    assert m3.status_code == 200 and m3.json()["completed"] == 1
    rnd_3 = m3.json()["results"][0]["output_asset_id"]
    tunnel.delete_asset_raise = None

    # --- TC-W6.2 (Subcase A): Schedule PublishJob using rnd_3 -> Mix #4 (rnd_4) -> rnd_3 protected -> Cancel job -> rnd_3 pruned! ---
    sched_res = await client.post(
        "/api/v3/publishing/jobs",
        headers=headers,
        json={
            "account_id": str(acc.id),
            "video_id": R1_VID_1,
            "local_asset_id": rnd_3,
            "caption": "Scheduled post using rnd_3",
            "scheduled_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
        },
    )
    assert sched_res.status_code in (200, 201), sched_res.text
    sched_job_id = sched_res.json()["id"]

    m4 = await client.post("/api/v3/studio/mix/apply-bulk", headers=headers, json={"video_ids": [R1_VID_1], "preset_id": preset_id})
    assert m4.status_code == 200
    rnd_4 = m4.json()["results"][0]["output_asset_id"]
    # rnd_2 was unprotected so now cleaned up, while rnd_3 MUST stay protected on disk & media_assets!
    assert rnd_2 not in tunnel.disk_assets["pc-main"]
    assert rnd_3 in tunnel.disk_assets["pc-main"]
    assert rnd_4 in tunnel.disk_assets["pc-main"]

    cancel_res = await client.delete(f"/api/v3/publishing/jobs/{sched_job_id}", headers=headers)
    assert cancel_res.status_code == 200
    assert cancel_res.json()["status"] == "CANCELLED"
    # Immediately after cancellation, superseded rnd_3 is automatically pruned!
    assert rnd_3 not in tunnel.disk_assets["pc-main"]
    assert rnd_4 in tunnel.disk_assets["pc-main"]

    # --- TC-W6.2 (Subcase B): Schedule PublishJob using rnd_4 -> Mix #5 (rnd_5) -> Publish completes PUBLISHED -> rnd_4 pruned! ---
    async with with_tenant_tx(db_session, user.id):
        pub_job = PublishJob(
            user_id=user.id,
            idempotency_key="r1-w6-pub-prune",
            account_id=acc.id,
            tiktok_video_id=R1_VID_1,
            local_asset_id=rnd_4,
            caption="Execute publish then auto-prune rnd_4",
            status="SCHEDULED",
            checkpoint="QUEUED",
            target_date=vn_today(),
            scheduled_at=datetime.now(UTC),
        )
        db_session.add(pub_job)
        await db_session.flush()
        pub_job_uuid = pub_job.id
    await db_session.commit()

    m5 = await client.post("/api/v3/studio/mix/apply-bulk", headers=headers, json={"video_ids": [R1_VID_1], "preset_id": preset_id})
    assert m5.status_code == 200
    rnd_5 = m5.json()["results"][0]["output_asset_id"]
    assert rnd_4 in tunnel.disk_assets["pc-main"]

    executor = PublishExecutor(
        execution_mode="api",
        gateway=gateway,
        tunnel_hub=tunnel,
        realtime_hub=realtime,
        vod_settle_delay_sec=0.0,
    )
    exec_res = await executor.execute_job(db_session, user_id=user.id, job_id=pub_job_uuid)
    assert exec_res.ok is True and exec_res.status == "PUBLISHED"
    assert rnd_4 not in tunnel.disk_assets["pc-main"]
    assert rnd_5 in tunnel.disk_assets["pc-main"]


# =============================================================================
# 3. TC-W6.3 & TC-W6.4 — M2: 2-Tier Single-Video Refresh & Safe `crawl_channel`
# =============================================================================


@pytest.mark.asyncio
async def test_r1_tc_w6_3_and_w6_4_m2_two_tier_refresh_and_safe_channel_upsert(
    r1_w6_env: tuple[FastAPI, AsyncClient, R1W6DesktopTunnel, R1W6Realtime, TiktokCrawlerService, ShopeeGateway],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-W6.3 & TC-W6.4: Tier 1 play_api, Tier 1->Tier 2 escalation, manual force_page_refetch=True, and empty-safe crawl_channel."""
    _, client, tunnel, _, crawler, _ = r1_w6_env
    user, token, _ = await create_verified_user(email="r1_w6_m2@test.local", plan_code="vip2")
    headers = {"Authorization": f"Bearer {token}"}
    tunnel.online_machines.add((str(user.id), "pc-m2"))

    async with with_tenant_tx(db_session, user.id):
        ch = TiktokChannel(user_id=user.id, handle="r1shopm2", sec_uid="SEC_R1_W6")
        db_session.add(ch)
        await db_session.flush()
        ch_id = str(ch.id)
        vid = TiktokVideo(
            user_id=user.id,
            channel_id=ch.id,
            video_id=R1_VID_1,
            description="Video M2",
            cover_url="https://old-cover.example/stale.jpeg",
            play_url="https://old-cdn.example/stale.mp4",
            play_api_url=f"https://www.tiktok.com/aweme/v1/play/?video_id=v_old&file_id=f_old&item_id={R1_VID_1}&signaturev3=OLD_SIG",
            tt_chain_token="chain_initial",
        )
        db_session.add(vid)
        await db_session.flush()
        await db_session.refresh(vid)
    await db_session.commit()

    # --- TC-W6.3a: Tier 1 (`force_page_refetch=False`) with alive `play_api_url` -> 1 play_api call, 0 video_page, 0 channel crawl ---
    tunnel.play_api_calls = 0
    tunnel.video_page_calls = 0
    tunnel.creator_list_calls = 0

    direct_url, _, _, status_code, _, prod_cnt = await _refresh_video_play_url(
        db_session,
        user,
        vid,
        channel_handle="r1shopm2",
        crawler=crawler,
        force_page_refetch=False,
    )
    assert status_code == 302
    assert direct_url.endswith("_t1_1.mp4")
    assert prod_cnt == 0
    assert tunnel.play_api_calls == 1
    assert tunnel.video_page_calls == 0
    assert tunnel.creator_list_calls == 0

    # --- TC-W6.3b (Escalation): Tier 1 returns HTTP 200 HTML without Location -> auto-escalates to Tier 2 single-video page ---
    tunnel.play_api_calls = 0
    tunnel.video_page_calls = 0
    tunnel.play_api_mode = "html_200_once"

    r_esc = await client.post(
        f"/api/v3/library/videos/{R1_VID_1}/refresh",
        headers=headers,
        json={"force_page_refetch": False},
    )
    assert r_esc.status_code == 200, r_esc.text
    esc_body = r_esc.json()
    assert esc_body["refreshed_via"] == "video_page"
    assert esc_body["followed_redirects"] is False
    assert esc_body["cover_url"] == tunnel.video_page_cover
    assert esc_body["products_refreshed"] == 1
    assert "play_url" not in esc_body
    assert "play_api_url" not in esc_body
    assert esc_body["has_playable_url"] is True
    async with with_tenant_tx(db_session, user.id):
        refreshed_play_url = (
            await db_session.execute(
                select(TiktokVideo.play_url).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == R1_VID_1)
            )
        ).scalar_one()
        assert str(refreshed_play_url).endswith("_page_fresh.mp4")
    assert tunnel.play_api_calls == 2  # 1 failed Tier 1 + 1 resolved Tier 2
    assert tunnel.video_page_calls == 1
    assert tunnel.creator_list_calls == 0
    tunnel.play_api_mode = "ok"

    # --- TC-W6.3b (Manual button): Default `POST /library/videos/{id}/refresh` runs `force_page_refetch=True` directly ---
    tunnel.play_api_calls = 0
    tunnel.video_page_calls = 0
    tunnel.video_page_cover = "https://p16-common-sign.tiktokcdn.com/r1-manual-btn-cover.jpeg"
    r_man = await client.post(f"/api/v3/library/videos/{R1_VID_1}/refresh", headers=headers, json={})
    assert r_man.status_code == 200
    assert r_man.json()["refreshed_via"] == "video_page"
    assert r_man.json()["cover_url"] == "https://p16-common-sign.tiktokcdn.com/r1-manual-btn-cover.jpeg"
    assert tunnel.video_page_calls == 1
    assert tunnel.play_api_calls == 1
    assert tunnel.creator_list_calls == 0

    # --- TC-W6.4: `crawl_channel` updates `play_url`/`play_api_url` on Pass 1, and NEVER clobbers with empty strings on Pass 2 ---
    fresh_play_addr = "https://v16-web-newkey.tiktokcdn.com/crawl_pass1_play.mp4"
    fresh_signed_api = f"https://www.tiktok.com/aweme/v1/play/?video_id=vc1&file_id=fc1&item_id={R1_VID_1}&signaturev3=SIG_CRAWL_1"
    fresh_signed_api_v2 = f"https://www.tiktok.com/aweme/v1/play/?video_id=vc2&file_id=fc2&item_id={R1_VID_2}&signaturev3=SIG_CRAWL_V2"
    fresh_cover_c1 = "https://p16-common-sign.tiktokcdn.com/crawl_pass1_cover.jpeg"
    anchor_c1 = [{"type": 35, "extra": json.dumps([{"type": 33, "keyword": "Túi", "icon": FAKE_SHOPIFY_URL, "extra": json.dumps({"product_id": R1_PROD_1, "title": "Túi C1", "img": [R1_URI_A]})}])}]

    async with with_tenant_tx(db_session, user.id):
        db_session.add(
            TiktokVideo(
                user_id=user.id,
                channel_id=ch.id,
                video_id=R1_VID_2,
                description="Old EC Video 2",
                cover_url="https://old2.example/stale.jpg",
                play_url="",
                play_api_url=f"https://www.tiktok.com/aweme/v1/play/?video_id=old2&file_id=old2&item_id={R1_VID_2}&signaturev3=OLD_V2",
            )
        )
        await db_session.flush()
    await db_session.commit()

    tunnel.video_page_signed_play = fresh_signed_api
    tunnel.creator_list_payload = {
        "hasMore": False,
        "itemList": [
            {
                "id": R1_VID_1,
                "desc": "Updated desc pass 1",
                "createTime": 1733100500,
                "isECVideo": True,
                "stats": {"playCount": 95000, "diggCount": 4000, "commentCount": 100, "shareCount": 50},
                "video": {
                    "duration": 18,
                    "cover": fresh_cover_c1,
                    "playAddr": fresh_play_addr,
                    "claInfo": {"captionInfos": [{"urlList": [fresh_signed_api]}]},
                },
                "anchors": anchor_c1,
            },
            {
                "id": R1_VID_2,
                "desc": "Updated EC video 2 pass 1",
                "createTime": 1733100400,
                "isECVideo": True,
                "stats": {"playCount": 42000, "diggCount": 1500, "commentCount": 30, "shareCount": 12},
                "video": {
                    "duration": 15,
                    "cover": fresh_cover_c1,
                    "playAddr": "",
                    "claInfo": {"captionInfos": [{"urlList": [fresh_signed_api_v2]}]},
                },
                "anchors": anchor_c1,
            },
        ],
    }
    c_pass1 = await client.post(f"/api/v3/channels/{ch_id}/crawl", headers=headers, json={})
    assert c_pass1.status_code == 200, c_pass1.text

    db_session.expire_all()
    async with with_tenant_tx(db_session, user.id):
        v_after_1 = (
            await db_session.execute(select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == R1_VID_1))
        ).scalar_one()
        v2_after_1 = (
            await db_session.execute(select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == R1_VID_2))
        ).scalar_one()
        p_after_1 = (
            await db_session.execute(select(TiktokProduct).where(TiktokProduct.user_id == user.id, TiktokProduct.product_id == R1_PROD_1))
        ).scalar_one()
    await db_session.commit()
    assert v_after_1.play_url == fresh_play_addr
    assert "SIG_CRAWL_1" in v_after_1.play_api_url
    assert "SIG_CRAWL_V2" in v2_after_1.play_api_url
    assert v_after_1.cover_url == fresh_cover_c1
    assert p_after_1.images_json == [R1_IMG_A]

    # Pass 2: creator_item_list returns empty playAddr/cover/captionInfos & product with ONLY fake icon -> existing values preserved!
    anchor_empty = [{"type": 35, "extra": json.dumps([{"type": 33, "keyword": "", "icon": FAKE_SHOPIFY_URL, "extra": json.dumps({"product_id": R1_PROD_1, "title": "", "img": [FAKE_SHOPIFY_URL]})}])}]
    tunnel.video_page_signed_play = ""
    tunnel.creator_list_payload = {
        "hasMore": False,
        "itemList": [
            {
                "id": R1_VID_1,
                "desc": "",
                "createTime": 1733100500,
                "isECVideo": True,
                "stats": {"playCount": 96000, "diggCount": 4100, "commentCount": 105, "shareCount": 52},
                "video": {"duration": 0, "cover": "", "playAddr": "", "claInfo": {"captionInfos": []}},
                "anchors": anchor_empty,
            }
        ],
    }
    # Simulate cooldown expiry before Pass 2 crawl test
    await clear_crawl_cooldown(user.id, ch_id)
    c_pass2 = await client.post(f"/api/v3/channels/{ch_id}/crawl", headers=headers, json={})
    assert c_pass2.status_code == 200, c_pass2.text

    db_session.expire_all()
    async with with_tenant_tx(db_session, user.id):
        v_after_2 = (
            await db_session.execute(select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == R1_VID_1))
        ).scalar_one()
        p_after_2 = (
            await db_session.execute(select(TiktokProduct).where(TiktokProduct.user_id == user.id, TiktokProduct.product_id == R1_PROD_1))
        ).scalar_one()
    await db_session.commit()
    assert v_after_2.play_url == fresh_play_addr
    assert "SIG_CRAWL_1" in v_after_2.play_api_url
    assert v_after_2.cover_url == fresh_cover_c1
    assert v_after_2.tt_chain_token != ""
    assert p_after_2.images_json == [R1_IMG_A]
    assert p_after_2.cover_url == R1_IMG_A


# =============================================================================
# 4. TC-W6.5 — M3: Single Auto-Refresh Retry on `cdn_expired` in Download
# =============================================================================


@pytest.mark.asyncio
async def test_r1_tc_w6_5_m3_download_cdn_expired_single_auto_retry_and_loop_guard(
    r1_w6_env: tuple[FastAPI, AsyncClient, R1W6DesktopTunnel, R1W6Realtime, TiktokCrawlerService, ShopeeGateway],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    """TC-W6.5: 1st download HTTP 403 auto-refreshes (Tier 1 -> Tier 2) with distinct message_id; double failure stops at 2."""
    _, client, tunnel, realtime, _, _ = r1_w6_env
    user, token, _ = await create_verified_user(email="r1_w6_m3@test.local", plan_code="vip2")
    headers = {"Authorization": f"Bearer {token}"}
    tunnel.online_machines.add((str(user.id), "pc-dl-r1"))

    async with with_tenant_tx(db_session, user.id):
        ch = TiktokChannel(user_id=user.id, handle="r1dlshop", sec_uid="SEC_R1_W6")
        db_session.add(ch)
        await db_session.flush()
        db_session.add(
            TiktokVideo(
                user_id=user.id,
                channel_id=ch.id,
                video_id=R1_VID_1,
                description="Expired 6h MP4 test",
                play_url="https://v16-web-newkey.tiktokcdn.com/expired_6h.mp4",
                play_api_url=f"https://www.tiktok.com/aweme/v1/play/?video_id=v_exp&file_id=f_exp&item_id={R1_VID_1}&signaturev3=SIG_EXP",
                tt_chain_token="chain_old",
            )
        )
        await db_session.flush()
    await db_session.commit()

    # Subcase A: 1st download fails `cdn_expired HTTP 403` AND Tier 1 `play_api_url` also returns 403 -> escalates Tier 2 -> 2nd download COMPLETED!
    tunnel.dispatches.clear()
    realtime.events.clear()
    tunnel.creator_list_calls = 0
    tunnel.play_api_mode = "403_once"
    tunnel.download_errors = ["cdn_expired: HTTP 403 Forbidden", None]

    dl_ok = await client.post("/api/v3/downloads", headers=headers, json={"video_ids": [R1_VID_1], "target_machine_id": "pc-dl-r1"})
    assert dl_ok.status_code == 201, dl_ok.text
    assert dl_ok.json()["completed"] == 1
    assert dl_ok.json()["jobs"][0]["status"] == "COMPLETED"
    assert tunnel.creator_list_calls == 0

    dl_dispatches = [d for d in tunnel.dispatches if d["action"] == "download"]
    assert len(dl_dispatches) == 2
    assert dl_dispatches[0]["message_id"] != dl_dispatches[1]["message_id"]
    assert dl_dispatches[0]["payload"]["cdn_url"] == "https://v16-web-newkey.tiktokcdn.com/expired_6h.mp4"
    assert dl_dispatches[1]["payload"]["cdn_url"].endswith("_page_fresh.mp4")
    assert any(ev == "download.progress" and data.get("stage") == "refreshing_url" for _, ev, data in realtime.events)
    assert _count_ext(tmp_path, ".mp4") == 0

    # Subcase B: Both 1st and 2nd download fail (`unexpected content-type: text/html`) -> stops at 2 attempts, FAILED!
    tunnel.play_api_mode = "ok"
    tunnel.dispatches.clear()
    tunnel.download_errors = ["unexpected content-type: text/html", "HTTP 410 Gone"]

    dl_fail = await client.post("/api/v3/downloads", headers=headers, json={"video_ids": [R1_VID_1], "target_machine_id": "pc-dl-r1"})
    assert dl_fail.status_code == 201
    assert dl_fail.json()["failed"] == 1
    assert dl_fail.json()["jobs"][0]["status"] == "FAILED"
    assert len([d for d in tunnel.dispatches if d["action"] == "download"]) == 2

    async with with_tenant_tx(db_session, user.id):
        fjob = await db_session.get(DownloadJob, uuid.UUID(dl_fail.json()["jobs"][0]["id"]))
        assert fjob is not None and fjob.status == "FAILED" and "1 lần thử lại" in fjob.error
    await db_session.commit()


# =============================================================================
# 5. TC-W6.6 — M4: Product Media Refresh (Newest Video) & 1-Time Matching Rescue
# =============================================================================


@pytest.mark.asyncio
async def test_r1_tc_w6_6_m4_product_media_refresh_and_matching_auto_rescue(
    r1_w6_env: tuple[FastAPI, AsyncClient, R1W6DesktopTunnel, R1W6Realtime, TiktokCrawlerService, ShopeeGateway],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """TC-W6.6: Refresh product from newest linked video + 1-time auto-rescue on fake icon & 403/404 in search & bulk-auto."""
    _, client, tunnel, _, _, _ = r1_w6_env
    user, token, _ = await create_verified_user(email="r1_w6_m4@test.local", plan_code="vip2")
    headers = {"Authorization": f"Bearer {token}"}
    acc = await _create_shopee_acc(db_session, user.id, spc_u="8911002206")
    tunnel.online_machines.add((str(user.id), "pc-m4"))

    async def _allow_public_url(url: str, *, require_https: bool = False) -> str:
        _ = require_https
        return url

    monkeypatch.setattr("app.services.matching.search_engine.async_validate_public_url", _allow_public_url)

    now = datetime.now(UTC)
    async with with_tenant_tx(db_session, user.id):
        ch = TiktokChannel(user_id=user.id, handle="r1m4shop", sec_uid="SEC_R1_W6")
        db_session.add(ch)
        await db_session.flush()
        # Two videos linked to the same product -> refresh-media MUST pick the newest video (`R1_VID_2`)!
        db_session.add_all(
            [
                TiktokVideo(
                    user_id=user.id,
                    channel_id=ch.id,
                    video_id=R1_VID_1,
                    created_time=now - timedelta(days=5),
                    cover_url="https://old1.example/c.jpg",
                ),
                TiktokVideo(
                    user_id=user.id,
                    channel_id=ch.id,
                    video_id=R1_VID_2,
                    created_time=now - timedelta(hours=1),
                    cover_url="https://old2.example/c.jpg",
                ),
                TiktokProduct(
                    user_id=user.id,
                    product_id=R1_PROD_1,
                    title="Túi Đeo Chéo Vải Canvas Chống Nước",
                    cover_url=FAKE_SHOPIFY_URL,
                    images_json=[FAKE_SHOPIFY_URL],
                ),
            ]
        )
        await db_session.flush()
        db_session.add_all(
            [
                TiktokVideoProduct(user_id=user.id, video_id=R1_VID_1, product_id=R1_PROD_1),
                TiktokVideoProduct(user_id=user.id, video_id=R1_VID_2, product_id=R1_PROD_1),
            ]
        )
        await db_session.flush()
    await db_session.commit()

    # (a) Explicit `POST /api/v3/matching/products/{pid}/refresh-media` picks newest `R1_VID_2` (1 video call, 0 channel crawl)
    tunnel.video_page_calls = 0
    tunnel.creator_list_calls = 0
    rm_res = await client.post(f"/api/v3/matching/products/{R1_PROD_1}/refresh-media", headers=headers, json={})
    assert rm_res.status_code == 200, rm_res.text
    rm_json = rm_res.json()
    assert rm_json["product_id"] == R1_PROD_1
    assert rm_json["refreshed_from_video_id"] == R1_VID_2
    assert rm_json["images"] == [R1_IMG_A, R1_IMG_B]
    assert rm_json["cover_url"] == R1_IMG_A
    assert tunnel.video_page_calls == 1 and tunnel.last_video_page_id == R1_VID_2
    assert tunnel.creator_list_calls == 0

    # (b) `POST /api/v3/matching/search(mode="image")` auto-rescues when stored URL returns HTTP 404 (with crop_box!)
    dead_404 = f"{TIKTOK_OEC_IMAGE_PREFIX}tos-alisg-i-aphluv4xwc-sg/deleted_404{TIKTOK_OEC_IMAGE_SUFFIX}"
    tunnel.image_status_overrides[dead_404] = 404
    async with with_tenant_tx(db_session, user.id):
        tp = (await db_session.execute(select(TiktokProduct).where(TiktokProduct.user_id == user.id, TiktokProduct.product_id == R1_PROD_1))).scalar_one()
        tp.cover_url = dead_404
        tp.images_json = [dead_404]
        await db_session.flush()
    await db_session.commit()

    tunnel.video_page_calls = 0
    s_404 = await client.post(
        "/api/v3/matching/search",
        headers=headers,
        json={
            "product_id": R1_PROD_1,
            "mode": "image",
            "account_id": str(acc.id),
            "crop_box": {"x": 0.1, "y": 0.1, "w": 0.8, "h": 0.8},
        },
    )
    assert s_404.status_code == 200, s_404.text
    assert s_404.json()["candidates"][0]["item_id"] == R1_SHOPEE_ITEM
    assert tunnel.video_page_calls == 1

    # (c) `POST /api/v3/matching/search(mode="image")` auto-rescues when product holds fake shopify icon
    async with with_tenant_tx(db_session, user.id):
        tp = (await db_session.execute(select(TiktokProduct).where(TiktokProduct.user_id == user.id, TiktokProduct.product_id == R1_PROD_1))).scalar_one()
        tp.cover_url = FAKE_SHOPIFY_URL
        tp.images_json = [FAKE_SHOPIFY_URL]
        await db_session.flush()
    await db_session.commit()

    tunnel.video_page_calls = 0
    s_icon = await client.post(
        "/api/v3/matching/search",
        headers=headers,
        json={"product_id": R1_PROD_1, "mode": "image", "image_index": 1, "account_id": str(acc.id)},
    )
    assert s_icon.status_code == 200, s_icon.text
    assert s_icon.json()["candidates"][0]["item_id"] == R1_SHOPEE_ITEM
    assert tunnel.video_page_calls == 1

    # (d) `POST /api/v3/matching/bulk-auto(mode="hybrid")` auto-rescues on HTTP 403 image error
    dead_403 = f"{TIKTOK_OEC_IMAGE_PREFIX}tos-alisg-i-aphluv4xwc-sg/forbidden_403{TIKTOK_OEC_IMAGE_SUFFIX}"
    tunnel.image_status_overrides[dead_403] = 403
    async with with_tenant_tx(db_session, user.id):
        tp = (await db_session.execute(select(TiktokProduct).where(TiktokProduct.user_id == user.id, TiktokProduct.product_id == R1_PROD_1))).scalar_one()
        tp.cover_url = dead_403
        tp.images_json = [dead_403]
        tp.auto_match_status = "PENDING"
        await db_session.flush()
    await db_session.commit()

    tunnel.video_page_calls = 0
    b_res = await client.post(
        "/api/v3/matching/bulk-auto",
        headers=headers,
        json={"product_ids": [R1_PROD_1], "mode": "hybrid", "account_id": str(acc.id)},
    )
    assert b_res.status_code == 200, b_res.text
    assert b_res.json()["processed"] == 1 and b_res.json()["errors"] == 0
    assert tunnel.video_page_calls == 1
    assert _count_ext(tmp_path, ".jpg") == 0 and _count_ext(tmp_path, ".jpeg") == 0


# =============================================================================
# 6. TC-W6.7, TC-W6.8 & TC-W6.9 — M5: Protected Cleanup Sync & Instant Missing-Asset Sync
# =============================================================================


@pytest.mark.asyncio
async def test_r1_tc_w6_7_w6_8_w6_9_m5_protected_cleanup_and_instant_missing_asset_sync(
    r1_w6_env: tuple[FastAPI, AsyncClient, R1W6DesktopTunnel, R1W6Realtime, TiktokCrawlerService, ShopeeGateway],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-W6.7, TC-W6.8, TC-W6.9: Protected cleanup-storage sync + instant missing-asset sync across Mix, Quick-Run & Publish."""
    _, client, tunnel, realtime, _, gateway = r1_w6_env
    user, token, _ = await create_verified_user(email="r1_w6_m5@test.local", plan_code="vip2")
    uid = user.id
    headers = {"Authorization": f"Bearer {token}"}
    acc = await _create_shopee_acc(db_session, uid, spc_u="8911002208")
    acc_id = acc.id
    preset_id = await _create_preset(db_session, uid)

    tunnel.online_machines.add((str(uid), "pc-1"))
    tunnel.online_machines.add((str(uid), "pc-2"))
    tunnel.disk_assets["pc-1"] = {f"src_{R1_VID_1}", "rnd_protected", f"src_{R1_VID_2}", "rnd_expired"}

    async with with_tenant_tx(db_session, uid):
        db_session.add_all(
            [
                TiktokVideo(
                    user_id=uid,
                    video_id=R1_VID_1,
                    local_status="MIXED",
                    mix_status="MIXED",
                    asset_id=f"src_{R1_VID_1}",
                    latest_render_asset_id="rnd_protected",
                ),
                TiktokVideo(
                    user_id=uid,
                    video_id=R1_VID_2,
                    local_status="MIXED",
                    mix_status="MIXED",
                    asset_id=f"src_{R1_VID_2}",
                    latest_render_asset_id="rnd_expired",
                ),
            ]
        )
        await db_session.flush()
        db_session.add_all(
            [
                MediaAsset(user_id=uid, asset_id=f"src_{R1_VID_1}", kind="SOURCE", device_machine_id="pc-1", byte_size=1000),
                MediaAsset(user_id=uid, asset_id="rnd_protected", kind="RENDER", device_machine_id="pc-1", byte_size=1000),
                MediaAsset(user_id=uid, asset_id=f"src_{R1_VID_2}", kind="SOURCE", device_machine_id="pc-1", byte_size=1000),
                MediaAsset(user_id=uid, asset_id="rnd_expired", kind="RENDER", device_machine_id="pc-1", byte_size=1000),
                PublishJob(
                    user_id=uid,
                    idempotency_key="r1-m5-prot",
                    account_id=acc_id,
                    tiktok_video_id=R1_VID_1,
                    local_asset_id="rnd_protected",
                    caption="Protected scheduled post",
                    status="SCHEDULED",
                    checkpoint="QUEUED",
                    target_date=vn_today(),
                    scheduled_at=datetime.now(UTC) + timedelta(hours=3),
                ),
            ]
        )
        await db_session.flush()
    await db_session.commit()

    # --- TC-W6.7 & TC-W6.8: `POST /api/v3/system/cleanup-storage` passes `protected_asset_ids` & syncs DB ---
    realtime.events.clear()
    cl_res = await client.post("/api/v3/system/cleanup-storage?target_machine_id=pc-1", headers=headers)
    assert cl_res.status_code == 200, cl_res.text
    assert cl_res.json()["renders_removed"] == 1

    cleanup_dispatch = next(d for d in tunnel.dispatches if d["action"] == "cleanup_storage")
    assert "rnd_protected" in cleanup_dispatch["payload"]["protected_asset_ids"]
    assert "rnd_protected" in tunnel.disk_assets["pc-1"]
    assert "rnd_expired" not in tunnel.disk_assets["pc-1"]
    assert any(ev == "library.synced" for _, ev, _ in realtime.events)

    db_session.expire_all()
    async with with_tenant_tx(db_session, uid):
        v2_after_clean = (
            await db_session.execute(select(TiktokVideo).where(TiktokVideo.user_id == uid, TiktokVideo.video_id == R1_VID_2))
        ).scalar_one()
        exp_ma = (
            await db_session.execute(select(MediaAsset).where(MediaAsset.user_id == uid, MediaAsset.asset_id == "rnd_expired"))
        ).scalar_one_or_none()
    await db_session.commit()
    assert exp_ma is None
    assert v2_after_clean.local_status == "DOWNLOADED"
    assert v2_after_clean.mix_status == "UNMIXED"
    assert v2_after_clean.latest_render_asset_id == ""

    # --- TC-W6.9a: Single-PC `pipeline/quick-run` hits `source_asset_not_found` -> `409 LOCAL_ASSET_MISSING` & demotes `REMOTE` ---
    tunnel.disk_assets["pc-1"].discard(f"src_{R1_VID_2}")
    tunnel.mix_error_by_machine["pc-1"] = f"source_asset_not_found: src_{R1_VID_2}"

    qr_res = await client.post(
        "/api/v3/pipeline/quick-run",
        headers=headers,
        json={
            "video_id": R1_VID_2,
            "account_id": str(acc_id),
            "preset_id": preset_id,
            "target_machine_id": "pc-1",
            "caption": "Quick run missing local file",
        },
    )
    assert qr_res.status_code == 409, qr_res.text
    assert qr_res.json()["error"]["code"] == "LOCAL_ASSET_MISSING"

    db_session.expire_all()
    async with with_tenant_tx(db_session, uid):
        v2_demoted = (
            await db_session.execute(select(TiktokVideo).where(TiktokVideo.user_id == uid, TiktokVideo.video_id == R1_VID_2))
        ).scalar_one()
    await db_session.commit()
    assert v2_demoted.local_status == "REMOTE"
    assert v2_demoted.mix_status == "NOT_DOWNLOADED"
    assert v2_demoted.asset_id == ""

    # --- TC-W6.9b: Multi-PC Mix missing on `pc-1` while `pc-2` still holds source -> keeps `DOWNLOADED` (NOT `REMOTE`)! ---
    vid_multi = "7591002200330044099"
    tunnel.disk_assets["pc-2"] = {f"src_{vid_multi}"}
    async with with_tenant_tx(db_session, uid):
        db_session.add(
            TiktokVideo(
                user_id=uid,
                video_id=vid_multi,
                local_status="DOWNLOADED",
                mix_status="UNMIXED",
                asset_id=f"src_{vid_multi}",
            )
        )
        await db_session.flush()
        db_session.add_all(
            [
                MediaAsset(
                    user_id=uid,
                    asset_id=f"src_{vid_multi}",
                    kind="SOURCE",
                    device_machine_id="pc-1",
                    byte_size=2000,
                    created_at=datetime.now(UTC),
                ),
                MediaAsset(
                    user_id=uid,
                    asset_id=f"src_{vid_multi}",
                    kind="SOURCE",
                    device_machine_id="pc-2",
                    byte_size=2000,
                    created_at=datetime.now(UTC) - timedelta(minutes=10),
                ),
            ]
        )
        await db_session.flush()
    await db_session.commit()

    mix_multi = await client.post(
        "/api/v3/studio/mix/apply-bulk",
        headers=headers,
        json={"video_ids": [vid_multi], "preset_id": preset_id},
    )
    assert mix_multi.status_code == 200 and mix_multi.json()["failed"] == 1

    db_session.expire_all()
    async with with_tenant_tx(db_session, uid):
        vm_row = (
            await db_session.execute(select(TiktokVideo).where(TiktokVideo.user_id == uid, TiktokVideo.video_id == vid_multi))
        ).scalar_one()
        rem_ma = (
            await db_session.execute(select(MediaAsset).where(MediaAsset.user_id == uid, MediaAsset.asset_id == f"src_{vid_multi}"))
        ).scalars().all()
    await db_session.commit()
    assert vm_row.local_status == "DOWNLOADED"
    assert [m.device_machine_id for m in rem_ma] == ["pc-2"]
    tunnel.mix_error_by_machine.clear()

    # --- TC-W6.9c: Publish `upload_cdn` hits `local_asset_not_found` -> immediate `FAILED` + `LOCAL_ASSET_MISSING` + DB sync ---
    vid_pub_miss = "7591002200330044100"
    tunnel.disk_assets["pc-1"] = set()
    async with with_tenant_tx(db_session, uid):
        db_session.add(
            TiktokVideo(
                user_id=uid,
                video_id=vid_pub_miss,
                local_status="MIXED",
                mix_status="MIXED",
                asset_id=f"src_{vid_pub_miss}",
                latest_render_asset_id="rnd_pub_missing",
            )
        )
        await db_session.flush()
        db_session.add(
            MediaAsset(user_id=uid, asset_id="rnd_pub_missing", kind="RENDER", device_machine_id="pc-1", byte_size=1500)
        )
        await db_session.flush()
        miss_job = PublishJob(
            user_id=uid,
            idempotency_key="r1-m5-pub-miss",
            account_id=acc_id,
            tiktok_video_id=vid_pub_miss,
            local_asset_id="rnd_pub_missing",
            caption="Missing render on publish",
            status="SCHEDULED",
            checkpoint="QUEUED",
            target_date=vn_today(),
            scheduled_at=datetime.now(UTC),
        )
        db_session.add(miss_job)
        await db_session.flush()
        miss_job_id = miss_job.id
    await db_session.commit()

    tunnel.upload_cdn_error = "local_asset_not_found: rnd_pub_missing"
    executor = PublishExecutor(
        execution_mode="api",
        gateway=gateway,
        tunnel_hub=tunnel,
        realtime_hub=realtime,
        vod_settle_delay_sec=0.0,
    )
    miss_res = await executor.execute_job(db_session, user_id=uid, job_id=miss_job_id)
    assert miss_res.ok is False
    assert miss_res.status == "FAILED"
    assert miss_res.error_code == "LOCAL_ASSET_MISSING"

    db_session.expire_all()
    async with with_tenant_tx(db_session, uid):
        db_mj = await db_session.get(PublishJob, miss_job_id)
        db_mv = (
            await db_session.execute(select(TiktokVideo).where(TiktokVideo.user_id == uid, TiktokVideo.video_id == vid_pub_miss))
        ).scalar_one()
    await db_session.commit()
    assert db_mj is not None and db_mj.status == "FAILED" and db_mj.error_code == "LOCAL_ASSET_MISSING"
    assert db_mv.local_status == "REMOTE" and db_mv.latest_render_asset_id == ""


# =============================================================================
# 7. TC-W6.10 (Backend) — 2-Tenant FORCE RLS Isolation Under `svs_app`
# =============================================================================


@pytest.mark.asyncio
async def test_r1_tc_w6_10_two_tenant_force_rls_isolation_under_svs_app(
    r1_w6_env: tuple[FastAPI, AsyncClient, R1W6DesktopTunnel, R1W6Realtime, TiktokCrawlerService, ShopeeGateway],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-W6.10 (Backend): User B cannot view, prune, refresh, or clean User A's videos, products, or renders under FORCE RLS."""
    _, client, tunnel, _, _, _ = r1_w6_env
    user_a, _, _ = await create_verified_user(email="r1_w6_tenant_a@test.local", plan_code="vip1")
    user_b, token_b, _ = await create_verified_user(email="r1_w6_tenant_b@test.local", plan_code="vip1")
    headers_b = {"Authorization": f"Bearer {token_b}"}
    acc_a = await _create_shopee_acc(db_session, user_a.id, spc_u="8911002210")
    acc_b = await _create_shopee_acc(db_session, user_b.id, spc_u="8911002211")

    tunnel.online_machines.add((str(user_a.id), "pc-a"))
    tunnel.disk_assets["pc-a"] = {"rnd_tenant_a_1", "rnd_tenant_a_2"}

    async with with_tenant_tx(db_session, user_a.id):
        ch_a = TiktokChannel(user_id=user_a.id, handle="tenant_a_shop", sec_uid="SEC_A")
        db_session.add(ch_a)
        await db_session.flush()
        db_session.add(
            TiktokVideo(
                user_id=user_a.id,
                channel_id=ch_a.id,
                video_id=R1_VID_1,
                local_status="MIXED",
                asset_id=f"src_{R1_VID_1}",
                latest_render_asset_id="rnd_tenant_a_2",
            )
        )
        db_session.add(
            TiktokProduct(
                user_id=user_a.id,
                product_id=R1_PROD_1,
                title="Secret Product Tenant A",
                cover_url=R1_IMG_A,
                images_json=[R1_IMG_A],
            )
        )
        await db_session.flush()
        db_session.add(TiktokVideoProduct(user_id=user_a.id, video_id=R1_VID_1, product_id=R1_PROD_1))
        db_session.add_all(
            [
                RenderJob(
                    user_id=user_a.id,
                    video_id=R1_VID_1,
                    device_machine_id="pc-a",
                    output_asset_id="rnd_tenant_a_1",
                    status="COMPLETED",
                ),
                MediaAsset(user_id=user_a.id, asset_id="rnd_tenant_a_1", kind="RENDER", device_machine_id="pc-a", byte_size=900),
                MediaAsset(user_id=user_a.id, asset_id="rnd_tenant_a_2", kind="RENDER", device_machine_id="pc-a", byte_size=900),
                PublishJob(
                    user_id=user_a.id,
                    idempotency_key="r1-rls-job-a",
                    account_id=acc_a.id,
                    tiktok_video_id=R1_VID_1,
                    local_asset_id="rnd_tenant_a_2",
                    caption="Tenant A scheduled",
                    status="SCHEDULED",
                    checkpoint="QUEUED",
                    target_date=vn_today(),
                    scheduled_at=datetime.now(UTC) + timedelta(hours=2),
                ),
            ]
        )
        await db_session.flush()
    await db_session.commit()

    # Service-level RLS checks
    assert "rnd_tenant_a_2" in (await get_protected_asset_ids(db_session, user_a.id))
    assert (await get_protected_asset_ids(db_session, user_b.id)) == set()

    prune_by_b = await prune_superseded_renders(
        db_session,
        user_b.id,
        video_id=R1_VID_1,
        keep_asset_id="rnd_tenant_a_2",
        tunnel=tunnel,
    )
    assert prune_by_b["removed"] == []
    assert tunnel.disk_assets["pc-a"] == {"rnd_tenant_a_1", "rnd_tenant_a_2"}

    # HTTP-level RLS checks: User B receives 404 / empty / isolated responses
    assert (await client.post(f"/api/v3/library/videos/{R1_VID_1}/refresh", headers=headers_b, json={})).status_code == 404
    assert (await client.post(f"/api/v3/matching/products/{R1_PROD_1}/refresh-media", headers=headers_b, json={})).status_code == 404
    mt_b = await client.get("/api/v3/matching/table?page=1&page_size=20", headers=headers_b)
    assert mt_b.status_code == 200 and mt_b.json()["items"] == []

    # User B passing User A's product_id in `/matching/search(mode="image")` cannot resolve User A's product (404 under FORCE RLS)
    s_b = await client.post(
        "/api/v3/matching/search",
        headers=headers_b,
        json={"product_id": R1_PROD_1, "mode": "image", "account_id": str(acc_b.id)},
    )
    assert s_b.status_code == 404

    cl_b = await client.post("/api/v3/system/cleanup-storage?target_machine_id=pc-a", headers=headers_b)
    assert cl_b.status_code == 200 and cl_b.json()["desktop_online"] is False
    assert tunnel.disk_assets["pc-a"] == {"rnd_tenant_a_1", "rnd_tenant_a_2"}
