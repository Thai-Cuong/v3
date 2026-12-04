"""R1 Independent Acceptance Suite — P3_T1_be_domain_p4_p5 (Real PG16 `svs_app` NOBYPASSRLS + Dual Redis).

Validates 100% of `P3_T1_be_domain_p4_p5` Input Contract (`TC-4.1..4.3`, `TC-5.1..5.3`, 64-bit IDs,
`D:\\APP\\MinShopee\\api_docs_hub\\` wire schemas, and `desktop/internal/tunnel/client.go` RPC contracts)
with zero external requests to Shopee or TikTok:
- Strict HTTP 401 JWT gate across all `/api/v3/{channels,library,downloads,pipeline,matching,studio}` endpoints.
- `TC-4.1`: TikTok crawl (`tiktok/01..04`), 4 `set_cookies` (`tt_chain_token`, `ttwid`, `tt_csrf_token`, `msToken`),
  2-layer EC anchor decode (`type=35 -> type=33`), 19-digit `str` IDs (`> 2^53 - 1`, immune to float rounding),
  `aweme/v1/play/` `follow_redirects=False` (`302 Location`), AES-256-GCM fallback cookie, `QuotaGuard`
  Reserve/Commit/Refund (`tiktok_requests_used` & `api_usage_ledger(provider='tiktok')`), and `user_settings`
  inheritance (`tiktok.only_with_products`, `tiktok.min_views`, `tiktok.default_video_count`).
- `TC-4.2`: 0-byte VPS MP4 download via `ShopeeVideo.exe` exact `client.go:565-587` RPC contract
  (`payload={asset_id, cdn_url, tt_chain_token}` -> unwrapped `data={asset_id, file_size, md5, sha256, ...}`),
  resolving real online PC `machine_id` (never `"pc-default"`) when `target_machine_id` is omitted.
- `TC-4.3`: `max_tiktok_channels` enforcement (`429 CHANNEL_LIMIT_REACHED`) for `free` & expired VIP plans.
- `TC-5.1`: `/api/v3/matching/table?page=1&page_size=20` `< 60 KB`; Group 4 `SEARCH_H2` (`okhttp4_h2` + Qiling)
  with mandatory `"body": {...}` envelope on `unisearch/search` (`product_search/03`); 20-min `redis-cache` hit
  consuming `0` quota; Group 2 `UNSIGNED_MOBILE` batch 20 SP/req commission refresh (`0` `af-ac-enc-dat`).
- `TC-5.2`: Pillow crop (`crop_box` normalized & pixel, supporting both `image_b64` and `product_id`/`image_url`) +
  Shopee CDN upload (`POST /api/v2/biz/file/image` -> `file_id` per `video_upload/07` & `product_search/02`) +
  `get_image_bounding_box` + `image_search` (`md5 == file_id`) + max-5 confirmed Shopee products lock (`409
  MATCH_LIMIT_REACHED` + `match_audit`) + 19-digit bit-exact `str` IDs.
- `TC-5.3`: `409 ASSET_NOT_DOWNLOADED` hard block on `REMOTE` / missing-SOURCE videos; Preset CRUD & duplicate
  rename `409 CONFLICT`; Multi-PC `target_machine_id` routing with `ShopeeVideo.exe` exact `client.go:589-625`
  `action="mix"` contract (`payload={src_asset_id, dst_asset_id, options}` -> unwrapped `data={asset_id, file_size, ...}`).
- Two-tenant PostgreSQL 16 `FORCE RLS` isolation under `svs_app` (`NOSUPERUSER NOBYPASSRLS`).
"""

from __future__ import annotations

import base64
import inspect
import io
import json
import re
import socket
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.customer import library as library_router_mod
from app.core.config import get_settings
from app.core.database import with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import vn_today
from app.core.redis_client import get_redis_cache
from app.core.security import encrypt_secret
from app.main import create_app
from app.models.matching import MatchAudit, ProductMatch, ShopeeProduct
from app.models.publishing import PublishJob, UserSetting
from app.models.quota import ApiUsageLedger, UsageDaily
from app.models.shopee import ShopeeAccount
from app.models.studio import MediaAsset, MixPreset, RenderJob
from app.models.tiktok import DownloadJob, TiktokChannel, TiktokProduct, TiktokVideo
from app.services.infra.egress_client import EgressClient, EgressInternalError
from app.services.infra.realtime_hub import RealtimeHub
from app.services.matching.search_engine import MatcherEngine
from app.services.shopee.gateway_timeline import ShopeeGateway
from app.services.tiktok.crawler_service import TiktokCrawlerService
from tests.conftest import V3_ROOT, UserFactory

# 19-digit IDs strictly > JS Number.MAX_SAFE_INTEGER (9_007_199_254_740_991) ending in odd digits
# that `int(float(...))` would corrupt immediately (`int(float("7456789012345678917")) == 7456789012345678848`)!
VID_64_A = "7456789012345678917"
VID_64_B = "7456789012345678923"
TT_PROD_64 = "1729384756192837469"
SP_ITEM_64_BASE = 2400081227198765400
SP_SHOP_64_BASE = 1067911943987654300
CDN_FILE_ID = "vn-11134207-7r98o-r1crop76b"

SAFE_ASSET_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")

MOCK_SHOPEE_COOKIE = (
    "SPC_U=6638062355; SPC_ST=R1St7; SPC_F=spcf_r1_01; "
    "SPC_CLIENTID=cid_r1_01; SPC_EC=R1Ec7; csrftoken=csrf_r1_01"
)


def _make_rgb_png_bytes(width: int = 400, height: int = 300) -> bytes:
    img = Image.new("RGB", (width, height), color=(210, 65, 45))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _headers_list_to_lower_dict(raw_headers: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(raw_headers, list):
        for pair in raw_headers:
            if isinstance(pair, (list, tuple)) and len(pair) == 2:
                out[str(pair[0]).lower()] = str(pair[1])
    elif isinstance(raw_headers, dict):
        for k, v in raw_headers.items():
            out[str(k).lower()] = str(v)
    return out


class R1SignerReplay:
    """Replay Signer matching `SignerClientProtocol` without touching real `:9091`."""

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
                "x-sap-ri": "0123456789abcdef0123456789abcdef",
                "af-ac-enc-dat": "QILING_SIG_SHORT_R1",
                "af-ac-enc-sz-token": "sz_r1_tok",
                "sfid": "sfid_r1_tok",
                "11223344": "h1",
                "55667788": "h2",
                "99aabbcc": "h3",
                "ddeeff00": "h4",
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
        return {"ok": True, "profile_name": profile_name, "b1_len": 76, "is_3layer_76b": True}


class R1RealtimeCapture(RealtimeHub):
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


class R1StrictDesktopTunnel:
    """Simulates real `TunnelHub` + `desktop/internal/tunnel/client.go` (`ShopeeVideo.exe`) wire contracts!

    Unlike forgiving unit stubs:
    - `TunnelHub.dispatch` returns unwrapped `data` dict (NO outer `{"ok": True, "data": ...}` wrapper, NO `"machine_id"`).
    - `action="download"` strictly requires `payload["asset_id"]` (safe regex) and `payload["cdn_url"]`,
      returning `{"asset_id", "file_size", "md5", "sha256", "width", "height", "duration_ms"}` (`file_size`, NOT `byte_size`!).
    - `action="mix"` strictly requires `payload["src_asset_id"]`, `payload["dst_asset_id"]` (safe regex), and
      `payload["options"]` (matching Go `media.MixOptions`), returning `{"asset_id", "file_size", ...}`!
    - `action="http_proxy"` validates `api_docs_hub` wire schemas (`tiktok/01..04`, `video_upload/07`,
      `product_search/01..03`, `commission/01`).
    """

    def __init__(self) -> None:
        self.offline: bool = False
        self.guest_video_blocked: bool = False
        self.dispatches: list[dict[str, Any]] = []
        self.online_devices_by_user: dict[str, list[dict[str, Any]]] = {}
        self.uploaded_file_ids: set[str] = set()

    def register_online_pc(
        self,
        user_id: str | uuid.UUID,
        machine_id: str,
        *,
        connected_at: str = "2026-12-02T00:00:00+00:00",
    ) -> None:
        bucket = self.online_devices_by_user.setdefault(str(user_id), [])
        bucket[:] = [d for d in bucket if d["machine_id"] != machine_id]
        bucket.append(
            {
                "machine_id": machine_id,
                "hostname": f"HOST-{machine_id}",
                "preview_addr": "http://127.0.0.1:17890",
                "preview_token": "tok_preview",
                "connected_at": connected_at,
                "online": True,
            }
        )

    def is_online(self, user_id: str | uuid.UUID, machine_id: str) -> bool:
        if self.offline:
            return False
        return any(d["machine_id"] == machine_id for d in self.online_devices_by_user.get(str(user_id), []))

    def get_online_devices(self, user_id: str | uuid.UUID) -> list[dict[str, Any]]:
        if self.offline:
            return []
        return list(self.online_devices_by_user.get(str(user_id), []))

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
                "user_id": str(user_id),
                "action": action,
                "payload": payload,
                "target_machine_id": target_machine_id,
                "timeout_sec": timeout_sec,
            }
        )
        if self.offline:
            raise EgressInternalError(
                "Không có máy tính ShopeeVideo.exe nào đang trực tuyến.",
                code="DESKTOP_OFFLINE",
                status_code=503,
            )

        uid_str = str(user_id)
        online_list = self.online_devices_by_user.get(uid_str, [])
        if target_machine_id and online_list and not any(d["machine_id"] == target_machine_id for d in online_list):
            raise AppError(
                status_code=503,
                code="DESKTOP_OFFLINE",
                message=f"Máy tính {target_machine_id} đang lưu video này hiện offline",
                details={"machine_id": target_machine_id},
            )

        if action == "download":
            # Exact Go contract in desktop/internal/tunnel/client.go:572-587
            asset_id = payload.get("asset_id")
            cdn_url = payload.get("cdn_url")
            tt_token = payload.get("tt_chain_token")
            if not isinstance(asset_id, str) or not SAFE_ASSET_ID_RE.match(asset_id):
                raise AppError(
                    status_code=502,
                    code="DESKTOP_RPC_ERROR",
                    message=f"invalid asset_id {asset_id!r} (allowed: a-zA-Z0-9_- max 64 chars)",
                )
            if not isinstance(cdn_url, str) or not cdn_url.startswith("https://"):
                raise AppError(
                    status_code=502,
                    code="DESKTOP_RPC_ERROR",
                    message=f"invalid download URL {cdn_url!r}",
                )
            if not isinstance(tt_token, str):
                raise AppError(status_code=502, code="DESKTOP_RPC_ERROR", message="tt_chain_token must be string")
            return {
                "asset_id": asset_id,
                "file_size": 4_812_345,
                "md5": "d41d8cd98f00b204e9800998ecf8427e",
                "sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
                "width": 1080,
                "height": 1920,
                "duration_ms": 18500,
            }

        if action == "mix":
            # Exact Go contract in desktop/internal/tunnel/client.go:596-624 & media/ffmpeg_mix.go:25-55
            src_asset = payload.get("src_asset_id")
            dst_asset = payload.get("dst_asset_id")
            options = payload.get("options")
            if not isinstance(src_asset, str) or not SAFE_ASSET_ID_RE.match(src_asset):
                raise AppError(
                    status_code=502,
                    code="DESKTOP_RPC_ERROR",
                    message=f"source_asset_not_found: {src_asset!r}",
                )
            if not isinstance(dst_asset, str) or not SAFE_ASSET_ID_RE.match(dst_asset):
                raise AppError(
                    status_code=502,
                    code="DESKTOP_RPC_ERROR",
                    message=f"invalid asset_id {dst_asset!r} (allowed: a-zA-Z0-9_- max 64 chars)",
                )
            if not isinstance(options, dict):
                raise AppError(
                    status_code=502,
                    code="DESKTOP_RPC_ERROR",
                    message="mix payload missing 'options' object matching media.MixOptions",
                )
            return {
                "asset_id": dst_asset,
                "file_size": 3_987_654,
                "duration_ms": 18100,
                "width": 1080,
                "height": 1920,
                "fps": 30.0,
                "md5": "99887766554433221100ffeeddccbbaa",
                "sha256": "11223344556677889900aabbccddeeff11223344556677889900aabbccddeeff",
            }

        if action == "http_proxy":
            return self._handle_http_proxy(payload)

        raise AppError(status_code=502, code="DESKTOP_RPC_ERROR", message=f"Unsupported action: {action}")

    def _handle_http_proxy(self, payload: dict[str, Any]) -> dict[str, Any]:
        url = str(payload.get("url") or "")
        method = str(payload.get("method") or "GET").upper()
        tls_profile = str(payload.get("tls_profile") or "")
        follow_redirects = bool(payload.get("follow_redirects", False))
        hdrs = _headers_list_to_lower_dict(payload.get("headers"))
        raw_body = base64.b64decode(payload["body_b64"]) if payload.get("body_b64") else b""

        # TikTok CDN image fetch for matching/search via image_url
        if "ibyteimg.com/" in url or "tiktokcdn.com/prod_img/" in url:
            img_bytes = _make_rgb_png_bytes(400, 300)
            return {
                "status_code": 200,
                "final_url": url,
                "headers": {"content-type": ["image/png"]},
                "set_cookies": [],
                "body_b64": base64.b64encode(img_bytes).decode("ascii"),
                "elapsed_ms": 25,
            }

        # TikTok 01: /embed/@{handle}
        if "tiktok.com/embed/@" in url:
            assert follow_redirects is False
            handle = url.split("/embed/@", 1)[1].split("?")[0]
            state = {
                "source": {
                    "data": {
                        f"/embed/@{handle}": {
                            "userInfo": {
                                "id": "6899887766554433221",
                                "nickname": "R1 TikTok Shop Official",
                                "avatarLarger": "https://p16-sign.tiktokcdn.com/avatar_r1.jpg",
                                "followerCount": 250000,
                                "heartCount": 1800000,
                                "videoCount": 88,
                            },
                            "videoList": [{"id": VID_64_A}, {"id": VID_64_B}],
                        }
                    }
                }
            }
            html = f'<html><script id="__FRONTITY_CONNECT_STATE__">{json.dumps(state)}</script></html>'
            return {
                "status_code": 200,
                "final_url": url,
                "headers": {"content-type": ["text/html"]},
                "set_cookies": ["ttwid=ttwid_embed_r1; Path=/"],
                "body_b64": base64.b64encode(html.encode("utf-8")).decode("ascii"),
                "elapsed_ms": 40,
            }

        # TikTok 02: /@{handle}/video/{video_id}
        if "tiktok.com/@" in url and "/video/" in url:
            assert follow_redirects is False
            assert hdrs.get("user-agent") == "curl/8.4.0"
            vid_id = url.rsplit("/video/", 1)[1].split("?")[0]
            if self.guest_video_blocked and "sessionid=" not in hdrs.get("cookie", ""):
                return {
                    "status_code": 200,
                    "final_url": url,
                    "headers": {"content-type": ["text/html"]},
                    "set_cookies": [],
                    "body_b64": base64.b64encode(b"<html>blocked</html>").decode("ascii"),
                    "elapsed_ms": 20,
                }
            rehydration = {
                "__DEFAULT_SCOPE__": {
                    "webapp.video-detail": {
                        "itemInfo": {
                            "itemStruct": {
                                "id": vid_id,
                                "desc": "Áo khoác dù nam chống tia UV #r1test",
                                "createTime": 1731000000,
                                "isECVideo": 1,
                                "author": {
                                    "id": "6899887766554433221",
                                    "secUid": "MS4wLjABAAAA_R1_SEC_UID_777",
                                    "nickname": "R1 TikTok Shop Official",
                                },
                                "video": {
                                    "duration": 19,
                                    "cover": "https://p16-sign.tiktokcdn.com/cover_r1.jpg",
                                    "claInfo": {
                                        "captionInfos": [
                                            {
                                                "urlList": [
                                                    f"https://www.tiktok.com/aweme/v1/play/?video_id=v09044g4&file_id=f999&item_id={vid_id}&format=webvtt&source=ASR&language=vi&version=1&signaturev3=SIGV3_R1_OK"
                                                ]
                                            }
                                        ]
                                    },
                                },
                                "stats": {
                                    "playCount": 145000,
                                    "diggCount": 6100,
                                    "commentCount": 210,
                                    "shareCount": 95,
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
                    "tt_chain_token=chain_r1_alpha; Path=/; HttpOnly",
                    "ttwid=ttwid_r1_beta; Path=/",
                    "tt_csrf_token=csrf_r1_gamma; Path=/",
                    "msToken=mstok_r1_delta; Path=/",
                ],
                "body_b64": base64.b64encode(html.encode("utf-8")).decode("ascii"),
                "elapsed_ms": 50,
            }

        # TikTok 03: /api/creator/item_list/
        if "tiktok.com/api/creator/item_list/" in url:
            assert "X-Bogus=" in url
            inner_prod = json.dumps(
                {
                    "product_id": TT_PROD_64,
                    "title": "Áo Khoác Dù Nam Chống Tia UV Cao Cấp",
                    "seller_id": "7494999888777666555",
                    "price": 219000,
                    "img": ["https://p16-oec-va.ibyteimg.com/prod_r1_main.jpg"],
                    "categories": [{"name": "Thời trang nam"}, {"name": "Áo khoác"}],
                }
            )
            outer_anc = json.dumps(
                [
                    {
                        "type": 33,
                        "component_key": "anchor_shop",
                        "keyword": "Áo Khoác Dù Nam",
                        "extra": inner_prod,
                    }
                ]
            )
            body = {
                "hasMore": False,
                "itemList": [
                    {
                        "id": VID_64_A,
                        "desc": "Áo khoác dù nam chống tia UV #r1test",
                        "createTime": 1731000000,
                        "isECVideo": 1,
                        "video": {"duration": 19, "cover": "https://p16-sign.tiktokcdn.com/cover_r1.jpg"},
                        "stats": {"playCount": 145000, "diggCount": 6100, "commentCount": 210, "shareCount": 95},
                        "anchors": [{"type": 35, "extra": outer_anc}],
                    },
                    {
                        "id": VID_64_B,
                        "desc": "Video hậu trường không gắn giỏ",
                        "createTime": 1730990000,
                        "isECVideo": 0,
                        "video": {"duration": 12, "cover": "https://p16-sign.tiktokcdn.com/cover_b.jpg"},
                        "stats": {"playCount": 500, "diggCount": 20, "commentCount": 2, "shareCount": 1},
                        "anchors": [],
                    },
                ],
            }
            return {
                "status_code": 200,
                "final_url": url,
                "headers": {"content-type": ["application/json"]},
                "set_cookies": [],
                "body_b64": base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                "elapsed_ms": 65,
            }

        # TikTok 04: /aweme/v1/play/ -> 302 Location without body
        if "tiktok.com/aweme/v1/play/" in url:
            assert follow_redirects is False, "aweme/v1/play/ MUST set follow_redirects=False!"
            assert hdrs.get("user-agent") == "curl/8.4.0"
            for forbidden_param in ("format=", "source=", "language=", "version="):
                assert forbidden_param not in url, f"Subtitle param {forbidden_param} must be stripped!"
            return {
                "status_code": 302,
                "final_url": url,
                "headers": {"location": [f"https://v19-web-newkey.tiktokcdn.com/nowm/{VID_64_A}.mp4?tk=ok"]},
                "set_cookies": [],
                "body_b64": "",
                "elapsed_ms": 30,
            }

        # Shopee Video Upload 07 (used by image search to obtain CDN file_id): POST /api/v2/biz/file/image
        if "sv.shopee.vn/api/v2/biz/file/image" in url:
            assert method == "POST"
            assert b'name="file"' in raw_body
            assert b"\xff\xd8\xff" in raw_body, "Uploaded search image must be valid JPEG bytes!"
            self.uploaded_file_ids.add(CDN_FILE_ID)
            body = {
                "code": 0,
                "msg": "Success",
                "data": [
                    {
                        "file_id": CDN_FILE_ID,
                        "url": f"https://down-vn.img.susercontent.com/file/{CDN_FILE_ID}",
                    }
                ],
            }
            return {
                "status_code": 200,
                "final_url": url,
                "headers": {"content-type": ["application/json"]},
                "set_cookies": [],
                "body_b64": base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                "elapsed_ms": 70,
            }

        # Shopee Search 01: POST https://shopee.vn/api/v4/search/get_image_bounding_box
        if "/api/v4/search/get_image_bounding_box" in url:
            assert method == "POST"
            assert tls_profile == "okhttp4_h2"
            assert hdrs.get("user-agent") == "okhttp/4.12.0"
            assert hdrs.get("x-api-source") == "rn"
            assert "af-ac-enc-dat" in hdrs
            assert b'name="file"; filename="image.jpg"' in raw_body
            body = {
                "error": 0,
                "candidate_boxes": {
                    "list": [{"left": 8, "top": 10, "width": 160, "height": 120, "score": 0.96, "label": "Outerwear"}]
                },
            }
            return {
                "status_code": 200,
                "final_url": url,
                "headers": {"content-type": ["application/json"]},
                "set_cookies": [],
                "body_b64": base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii"),
                "elapsed_ms": 80,
            }

        # Shopee Search 02: POST https://mall.shopee.vn/api/v4/search/image_search/image_search
        if "/api/v4/search/image_search/image_search" in url:
            assert method == "POST"
            assert tls_profile == "okhttp4_h2"
            assert hdrs.get("user-agent") == "okhttp/4.12.0"
            assert hdrs.get("x-search-entrance") == "camera"
            assert hdrs.get("x-search-image-source") == "local"
            assert "af-ac-enc-dat" in hdrs
            body_txt = raw_body.decode("utf-8", errors="replace")
            # Wire contract (`02_image_search.md` & `matcher_visual.go`): `md5` MUST be CDN `file_id` from `biz/file/image`!
            if f'name="md5"\r\n\r\n{CDN_FILE_ID}\r\n' not in body_txt:
                raise AppError(
                    status_code=502,
                    code="WIRE_SCHEMA_VIOLATION",
                    message=(
                        "image_search field 'md5' MUST be Shopee CDN file_id uploaded via "
                        f"sv.shopee.vn/api/v2/biz/file/image ({CDN_FILE_ID}), got: {body_txt!r}"
                    ),
                )
            items = [
                {
                    "itemid": str(SP_ITEM_64_BASE + 17),
                    "shopid": str(SP_SHOP_64_BASE + 19),
                    "name": "Áo Khoác Dù Nam Chống Tia UV Chính Hãng",
                    "price": 21500000000,
                    "historical_sold": 3100,
                    "is_mall": True,
                    "image": CDN_FILE_ID,
                }
            ]
            return {
                "status_code": 200,
                "final_url": url,
                "headers": {"content-type": ["application/json"]},
                "set_cookies": [],
                "body_b64": base64.b64encode(
                    json.dumps({"error": 0, "data": {"total_count": 1, "items": items}}).encode("utf-8")
                ).decode("ascii"),
                "elapsed_ms": 95,
            }

        # Shopee Search 03: POST https://sv.shopee.vn/api/v4/unisearch/search
        if "/api/v4/unisearch/search" in url:
            assert method == "POST"
            assert tls_profile == "okhttp4_h2"
            assert hdrs.get("user-agent") == "okhttp/4.12.0"
            assert hdrs.get("x-api-source") == "rn"
            assert "af-ac-enc-dat" in hdrs
            req_json = json.loads(raw_body.decode("utf-8"))
            # Wire contract (`03_unisearch_keyword.py:48-58` & `matcher_visual.go:494-509`): MUST wrap in `"body": {...}`!
            inner_body = req_json.get("body")
            if not isinstance(inner_body, dict) or inner_body.get("cmd") != "video_affiliate":
                raise AppError(
                    status_code=502,
                    code="WIRE_SCHEMA_VIOLATION",
                    message=f"unisearch/search JSON payload MUST be wrapped in {{\"body\": {{\"cmd\": \"video_affiliate\", ...}}}}, got keys: {list(req_json.keys())}",
                )
            search_result = [
                {
                    "item_info": {
                        "item_id": SP_ITEM_64_BASE + 17,
                        "shop_id": SP_SHOP_64_BASE + 19,
                        "name": "Áo Khoác Dù Nam Chống Tia UV Chính Hãng",
                        "price": 21500000000,
                        "sold": 3100,
                        "rating_star": 4.9,
                        "is_mall": True,
                        "image": CDN_FILE_ID,
                    },
                    "affiliate": {
                        "comm_rate": 12500,
                        "offer_link": "https://shope.ee/r1_offer_17",
                    },
                },
                {
                    "item_info": {
                        "item_id": SP_ITEM_64_BASE + 23,
                        "shop_id": SP_SHOP_64_BASE + 29,
                        "name": "Áo Khoác Gió Nam 2 Lớp Chống Nước",
                        "price": 18900000000,
                        "sold": 900,
                        "rating_star": 4.8,
                        "is_mall": False,
                        "image": CDN_FILE_ID,
                    },
                    "affiliate": {
                        "comm_rate": 8000,
                        "offer_link": "https://shope.ee/r1_offer_23",
                    },
                },
            ]
            return {
                "status_code": 200,
                "final_url": url,
                "headers": {"content-type": ["application/json"]},
                "set_cookies": [],
                "body_b64": base64.b64encode(
                    json.dumps({"code": 0, "data": {"has_more": False, "search_result": search_result}}).encode("utf-8")
                ).decode("ascii"),
                "elapsed_ms": 82,
            }

        # Shopee Commission 01: POST https://sv.shopee.vn/api/v1/affiliate/item/list (Group 1 SIGNED_MOBILE — 8 Qiling Security Headers per AUD-010)
        if "/api/v1/affiliate/item/list" in url:
            assert method == "POST"
            assert tls_profile == "okhttp4_h1"
            assert hdrs.get("x-sap-type") == "Set-Cookie"
            for req_sec_hdr in (
                "x-sap-ri",
                "af-ac-enc-dat",
                "af-ac-enc-sz-token",
                "sfid",
                "11223344",
                "55667788",
                "99aabbcc",
                "ddeeff00",
            ):
                assert req_sec_hdr in hdrs, f"SIGNED_MOBILE commission/01 MUST attach {req_sec_hdr} (AUD-010)!"
            req_json = json.loads(raw_body.decode("utf-8"))
            assert req_json.get("need_item_info") is True
            shop_item_ids = req_json.get("shop_item_ids")
            assert isinstance(shop_item_ids, list) and 1 <= len(shop_item_ids) <= 20
            resp_items = [
                {
                    "item": {
                        "item_id": int(entry["item_id"]),
                        "shop_id": int(entry["shop_id"]),
                        "name": f"SP Shopee {entry['item_id']}",
                        "price": 19900000000,
                        "currency": "VND",
                    },
                    "affiliate": {"comm_rate": 14500},
                }
                for entry in shop_item_ids
            ]
            return {
                "status_code": 200,
                "final_url": url,
                "headers": {"content-type": ["application/json"]},
                "set_cookies": [],
                "body_b64": base64.b64encode(
                    json.dumps({"code": 0, "msg": "", "data": {"items": resp_items}}).encode("utf-8")
                ).decode("ascii"),
                "elapsed_ms": 55,
            }

        raise AppError(status_code=502, code="UNEXPECTED_MOCK_URL", message=f"Unhandled mock URL: {url}")


@pytest_asyncio.fixture
async def r1_bundle(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[
    tuple[FastAPI, AsyncClient, R1StrictDesktopTunnel, R1SignerReplay, R1RealtimeCapture]
]:
    real_getaddrinfo = socket.getaddrinfo

    def _mock_test_cdn_dns(host: str, port: Any, *args: Any, **kwargs: Any) -> Any:
        if host in {"p16-oec-va.ibyteimg.com", "p16-sign.tiktokcdn.com"}:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("104.18.12.34", int(port or 443)))]
        return real_getaddrinfo(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", _mock_test_cdn_dns)

    tunnel = R1StrictDesktopTunnel()
    signer = R1SignerReplay()
    realtime = R1RealtimeCapture()
    egress = EgressClient(tunnel_hub=tunnel)
    gateway = ShopeeGateway(egress_client=egress, signer_client=signer)
    crawler = TiktokCrawlerService(egress_client=egress)
    matcher = MatcherEngine(gateway=gateway)

    test_app = create_app()
    test_app.state.tunnel_hub = tunnel
    test_app.state.realtime_hub = realtime
    test_app.state.shopee_gateway = gateway
    test_app.state.tiktok_crawler = crawler
    test_app.state.matcher_engine = matcher

    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield test_app, client, tunnel, signer, realtime


async def _seed_shopee_account(session: AsyncSession, user_id: uuid.UUID, spc_u: str = "6638062355") -> ShopeeAccount:
    async with with_tenant_tx(session, user_id):
        acc = ShopeeAccount(
            user_id=user_id,
            name=f"Shopee-{spc_u[-4:]}",
            spc_u=spc_u,
            username=f"user_{spc_u[-4:]}",
            cookie_raw_enc=encrypt_secret(MOCK_SHOPEE_COOKIE),
            cookie_whitelist_enc=encrypt_secret(MOCK_SHOPEE_COOKIE),
            cookie_status="LIVE",
            device_profile_name="dev_r1_sm_s918b",
            device_model="SM-S918B",
            device_android_id="95352996d50ca3be",
            egress_mode="pc_tunnel",
            enabled=True,
        )
        session.add(acc)
        await session.flush()
        await session.refresh(acc)
    await session.commit()
    return acc


@pytest.mark.asyncio
async def test_r1_strict_401_auth_gate_and_library_no_100k_filter(
    r1_bundle: tuple[FastAPI, AsyncClient, R1StrictDesktopTunnel, R1SignerReplay, R1RealtimeCapture],
) -> None:
    """Every Phase 4 & Phase 5 endpoint MUST reject missing/invalid JWT with 401, and library has no >100K/min_views param."""
    _, client, _, _, _ = r1_bundle
    fake_uuid = str(uuid.uuid4())
    endpoints: list[tuple[str, str, dict[str, Any] | None]] = [
        ("GET", "/api/v3/channels", None),
        ("POST", "/api/v3/channels", {"handle": "@test"}),
        ("PATCH", f"/api/v3/channels/{fake_uuid}", {"notes": "x"}),
        ("DELETE", f"/api/v3/channels/{fake_uuid}", None),
        ("POST", "/api/v3/channels/bulk-import", {"handles": ["@a"]}),
        ("POST", "/api/v3/channels/bulk-archive", {"channel_ids": [fake_uuid]}),
        ("GET", "/api/v3/channels/fallback-cookie", None),
        ("PUT", "/api/v3/channels/fallback-cookie", {"cookie": "sessionid=abc"}),
        ("POST", f"/api/v3/channels/{fake_uuid}/crawl", {}),
        ("GET", "/api/v3/library/videos", None),
        ("POST", f"/api/v3/library/videos/{VID_64_A}/refresh", {}),
        ("GET", "/api/v3/downloads", None),
        ("POST", "/api/v3/downloads", {"video_ids": [VID_64_A]}),
        ("POST", f"/api/v3/downloads/{fake_uuid}/retry", None),
        ("POST", "/api/v3/pipeline/quick-run", {"video_id": VID_64_A}),
        ("GET", "/api/v3/matching/table", None),
        ("POST", "/api/v3/matching/search", {"mode": "text", "keyword": "ao"}),
        ("POST", "/api/v3/matching/bulk-auto", {}),
        ("GET", "/api/v3/matching/bulk-status", None),
        ("POST", "/api/v3/matching/refresh-commissions", {"items": [{"item_id": "1", "shop_id": "2"}]}),
        ("POST", "/api/v3/matching/confirm", {"match_id": fake_uuid}),
        ("POST", "/api/v3/matching/bulk-confirm", {"match_ids": [fake_uuid]}),
        ("POST", "/api/v3/matching/reject", {"match_ids": [fake_uuid]}),
        ("POST", f"/api/v3/matching/{TT_PROD_64}/save-matches", {"items": []}),
        ("GET", "/api/v3/studio/videos", None),
        ("GET", "/api/v3/studio/presets", None),
        ("POST", "/api/v3/studio/presets/reset-defaults", None),
        ("POST", "/api/v3/studio/presets", {"name": "P1", "params": {}}),
        ("PATCH", f"/api/v3/studio/presets/{fake_uuid}", {"name": "P2"}),
        ("DELETE", f"/api/v3/studio/presets/{fake_uuid}", None),
        ("POST", "/api/v3/studio/mix/apply-bulk", {"video_ids": [VID_64_A], "preset_id": fake_uuid}),
        ("POST", "/api/v3/studio/mix/test-preset", {"video_id": VID_64_A}),
    ]
    for method, path, body in endpoints:
        resp_no_auth = await client.request(method, path, json=body)
        assert resp_no_auth.status_code == 401, f"{method} {path} missing 401 on unauthenticated request"
        resp_bad_jwt = await client.request(
            method, path, json=body, headers={"Authorization": "Bearer invalid.jwt.token"}
        )
        assert resp_bad_jwt.status_code == 401, f"{method} {path} missing 401 on invalid JWT"

    # Contract check: `list_library_videos` MUST NOT expose `min_views` / `views` (> 100K) filter parameter
    sig = inspect.signature(library_router_mod.list_library_videos)
    for forbidden_filter in ("min_views", "views", "over_100k"):
        assert forbidden_filter not in sig.parameters


@pytest.mark.asyncio
async def test_r1_tc_4_1_crawl_4_cookies_302_location_fallback_cookie_and_quota_refund(
    r1_bundle: tuple[FastAPI, AsyncClient, R1StrictDesktopTunnel, R1SignerReplay, R1RealtimeCapture],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-4.1: Crawl TikTok channel, capture 4 cookies, 302 Location without body, 19-digit str IDs, settings inheritance, and Quota refund."""
    _, client, tunnel, _, _ = r1_bundle
    user, access_token, _ = await create_verified_user(email="r1_tc41@example.com", plan_code="vip1")
    headers = {"Authorization": f"Bearer {access_token}"}
    tunnel.register_online_pc(user.id, "pc-crawl-01")

    # Configure user_settings inheritance (`tiktok.only_with_products=True`, `tiktok.min_views=1000`, `tiktok.default_video_count=35`)
    async with with_tenant_tx(db_session, user.id):
        db_session.add_all(
            [
                UserSetting(user_id=user.id, key="tiktok.only_with_products", value_json=True),
                UserSetting(user_id=user.id, key="tiktok.min_views", value_json=1000),
                UserSetting(user_id=user.id, key="tiktok.default_video_count", value_json=35),
            ]
        )
        await db_session.flush()
    await db_session.commit()

    # Save AES-256-GCM encrypted fallback cookie
    raw_tt_cookie = "sessionid=tt_sess_secret_999; tt_target_idc=alisg"
    put_ck = await client.put(
        "/api/v3/channels/fallback-cookie",
        headers=headers,
        json={"cookie": raw_tt_cookie},
    )
    assert put_ck.status_code == 200
    assert put_ck.json()["has_cookie"] is True
    assert "tt_sess_secret_999" not in put_ck.json()["preview"]

    async with with_tenant_tx(db_session, user.id):
        ck_row = (
            await db_session.execute(
                select(UserSetting).where(
                    UserSetting.user_id == user.id,
                    UserSetting.key == "tiktok.fallback_cookie_enc",
                )
            )
        ).scalar_one()
        assert "tt_sess_secret_999" not in json.dumps(ck_row.value_json)
    await db_session.commit()

    # Create channel with NULL overrides -> inherits `only_with_products=True`, `min_views=1000`, `max_videos=35`
    ch_res = await client.post(
        "/api/v3/channels",
        headers=headers,
        json={"handle": "https://www.tiktok.com/@r1shopvn"},
    )
    assert ch_res.status_code == 201, ch_res.text
    ch_json = ch_res.json()
    channel_id = ch_json["id"]
    assert ch_json["handle"] == "r1shopvn"
    assert ch_json["only_with_products"] is None
    assert ch_json["min_views"] is None
    assert ch_json["effective_only_with_products"] is True
    assert ch_json["effective_min_views"] == 1000
    assert ch_json["max_videos"] == 35

    # Pre-egress failure (`DESKTOP_OFFLINE`) MUST refund QuotaGuard (`0` tiktok_requests_used, `0` ledger rows)
    tunnel.offline = True
    fail_crawl = await client.post(f"/api/v3/channels/{channel_id}/crawl", headers=headers, json={})
    assert fail_crawl.status_code == 503
    tunnel.offline = False

    async with with_tenant_tx(db_session, user.id):
        ud_zero = (
            await db_session.execute(
                select(UsageDaily).where(UsageDaily.user_id == user.id, UsageDaily.usage_date == vn_today())
            )
        ).scalar_one_or_none()
        assert ud_zero is None or ud_zero.tiktok_requests_used == 0
        led_zero = (
            await db_session.execute(select(ApiUsageLedger).where(ApiUsageLedger.user_id == user.id))
        ).scalars().all()
        assert len(led_zero) == 0
    await db_session.commit()

    # Online crawl with Guest-First fallback cookie triggered on video page -> 4 requests (embed + guest_fail + cookie_ok + item_list)
    tunnel.guest_video_blocked = True
    ok_crawl = await client.post(f"/api/v3/channels/{channel_id}/crawl", headers=headers, json={})
    assert ok_crawl.status_code == 200, ok_crawl.text
    crawl_body = ok_crawl.json()
    assert crawl_body["requests_made"] == 4
    # VID_64_B (500 views, 0 products) filtered out by inherited `only_with_products=True` & `min_views=1000`!
    assert crawl_body["new_videos"] == 1
    assert crawl_body["products_found"] == 1
    for ck_name in ("tt_chain_token", "ttwid", "tt_csrf_token", "msToken"):
        assert ck_name in crawl_body["cookies_captured"]
    tunnel.guest_video_blocked = False

    # Verify library preserves exact 19-digit string IDs (`VID_64_A`, `TT_PROD_64`) without float rounding
    lib_res = await client.get("/api/v3/library/videos?page=1&page_size=20", headers=headers)
    assert lib_res.status_code == 200
    lib_items = lib_res.json()["items"]
    assert len(lib_items) == 1
    assert isinstance(lib_items[0]["video_id"], str)
    assert lib_items[0]["video_id"] == VID_64_A
    assert lib_items[0]["local_status"] == "REMOTE"
    assert lib_items[0]["products"][0]["product_id"] == TT_PROD_64

    # Refresh MP4 URL -> Wave 6 M2 `force_page_refetch=True` (1 single-video page + 1 `302 Location` = +2 TikTok requests -> 6 total)
    ref_res = await client.post(f"/api/v3/library/videos/{VID_64_A}/refresh", headers=headers, json={})
    assert ref_res.status_code == 200, ref_res.text
    ref_body = ref_res.json()
    assert ref_body["video_id"] == VID_64_A
    assert ref_body["http_status"] == 302
    assert ref_body["followed_redirects"] is False
    assert ref_body["refreshed_via"] == "video_page"
    # Wave 8 Pillar 1: play_url / play_api_url are kept strictly server-side (never returned to browser)
    assert "play_url" not in ref_body
    assert "play_api_url" not in ref_body
    assert ref_body["has_playable_url"] is True

    # Verify `usage_daily.tiktok_requests_used == 6`, 6 ledger entries, and DB play_url updated server-side
    db_session.expire_all()
    async with with_tenant_tx(db_session, user.id):
        db_vid = (
            await db_session.execute(
                select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == VID_64_A)
            )
        ).scalar_one()
        assert db_vid.play_url == f"https://v19-web-newkey.tiktokcdn.com/nowm/{VID_64_A}.mp4?tk=ok"
        ud = (
            await db_session.execute(
                select(UsageDaily).where(UsageDaily.user_id == user.id, UsageDaily.usage_date == vn_today())
            )
        ).scalar_one()
        assert ud.tiktok_requests_used == 6
        ledgers = (
            await db_session.execute(
                select(ApiUsageLedger).where(
                    ApiUsageLedger.user_id == user.id,
                    ApiUsageLedger.provider == "tiktok",
                )
            )
        ).scalars().all()
        assert len(ledgers) == 6
    await db_session.commit()


@pytest.mark.asyncio
async def test_r1_tc_4_2_and_4_3_zero_byte_vps_download_real_go_contract_and_channel_limits(
    r1_bundle: tuple[FastAPI, AsyncClient, R1StrictDesktopTunnel, R1SignerReplay, R1RealtimeCapture],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-4.2 & TC-4.3: Exact Go `download` RPC contract (`asset_id`, `cdn_url`, `file_size`), real online PC resolution, 0B VPS, & `429 CHANNEL_LIMIT_REACHED`."""
    _, client, tunnel, _, realtime = r1_bundle

    # 1. TC-4.3: Free user (limit 3) & expired VIP2 user (downgraded to free limit 3) blocked on 4th channel
    free_user, free_tok, _ = await create_verified_user(email="r1_tc43_free@example.com", plan_code="free")
    free_hdrs = {"Authorization": f"Bearer {free_tok}"}

    bulk_res = await client.post(
        "/api/v3/channels/bulk-import",
        headers=free_hdrs,
        json={"handles": ["@ch_one", "@ch_two", "@ch_three", "@ch_four"]},
    )
    assert bulk_res.status_code == 200
    assert bulk_res.json()["created"] == 3
    assert bulk_res.json()["errors"] == 1

    fourth_res = await client.post("/api/v3/channels", headers=free_hdrs, json={"handle": "@ch_fourth_direct"})
    assert fourth_res.status_code == 429
    assert fourth_res.json()["error"]["code"] == ErrorCode.CHANNEL_LIMIT_REACHED
    assert fourth_res.json()["error"]["details"]["limit"] == 3

    # Expired VIP2 user -> `plan_expired == True`, capped at 3 channels
    exp_user, exp_tok, _ = await create_verified_user(
        email="r1_tc43_expired@example.com",
        plan_code="vip2",
        plan_expires_at=datetime.now(UTC) - timedelta(hours=2),
    )
    exp_hdrs = {"Authorization": f"Bearer {exp_tok}"}
    for idx in range(3):
        r_ok = await client.post("/api/v3/channels", headers=exp_hdrs, json={"handle": f"@exp_ch_{idx}"})
        assert r_ok.status_code == 201
    r_exp_block = await client.post("/api/v3/channels", headers=exp_hdrs, json={"handle": "@exp_ch_overflow"})
    assert r_exp_block.status_code == 429
    assert r_exp_block.json()["error"]["code"] == ErrorCode.CHANNEL_LIMIT_REACHED
    assert r_exp_block.json()["error"]["details"]["plan_expired"] is True

    # 2. TC-4.2: Download MP4 WITHOUT specifying `target_machine_id` -> must pick real online PC `"pc-alpha-win11"`,
    # send `asset_id` + `cdn_url` + refreshed `tt_chain_token`, and record `file_size` into `byte_size`!
    tunnel.register_online_pc(free_user.id, "pc-alpha-win11")
    ch_list = (await client.get("/api/v3/channels", headers=free_hdrs)).json()["items"]
    crawl_r = await client.post(f"/api/v3/channels/{ch_list[0]['id']}/crawl", headers=free_hdrs, json={})
    assert crawl_r.status_code == 200

    # Clear video's `play_url` & `tt_chain_token` to verify first-time auto-refresh passes fresh `tt_chain_token` to Go RPC!
    async with with_tenant_tx(db_session, free_user.id):
        vid_row = (
            await db_session.execute(
                select(TiktokVideo).where(TiktokVideo.user_id == free_user.id, TiktokVideo.video_id == VID_64_A)
            )
        ).scalar_one()
        vid_row.play_url = ""
        vid_row.play_api_url = ""
        vid_row.tt_chain_token = ""
        await db_session.flush()
    await db_session.commit()

    dl_res = await client.post(
        "/api/v3/downloads",
        headers=free_hdrs,
        json={"video_ids": [VID_64_A]},  # target_machine_id omitted intentionally!
    )
    assert dl_res.status_code == 201, dl_res.text
    dl_body = dl_res.json()
    assert dl_body["completed"] == 1
    assert dl_body["failed"] == 0
    job_item = dl_body["jobs"][0]
    assert job_item["status"] == "COMPLETED"
    assert job_item["device_machine_id"] == "pc-alpha-win11"
    assert job_item["byte_size"] == 4_812_345

    dl_rpcs = [d for d in tunnel.dispatches if d["action"] == "download"]
    assert len(dl_rpcs) == 1
    assert dl_rpcs[0]["target_machine_id"] == "pc-alpha-win11"
    assert dl_rpcs[0]["payload"]["cdn_url"] == f"https://v19-web-newkey.tiktokcdn.com/nowm/{VID_64_A}.mp4?tk=ok"
    assert dl_rpcs[0]["payload"]["tt_chain_token"] == "chain_r1_alpha"
    assert SAFE_ASSET_ID_RE.match(dl_rpcs[0]["payload"]["asset_id"])

    # Verify DB state (`MediaAsset` + `TiktokVideo.local_status == 'DOWNLOADED'`) & 0 bytes `.mp4` on backend disk
    db_session.expire_all()
    async with with_tenant_tx(db_session, free_user.id):
        ma = (
            await db_session.execute(
                select(MediaAsset).where(
                    MediaAsset.user_id == free_user.id,
                    MediaAsset.kind == "SOURCE",
                )
            )
        ).scalar_one()
        assert ma.device_machine_id == "pc-alpha-win11"
        assert ma.byte_size == 4_812_345
        db_vid = (
            await db_session.execute(
                select(TiktokVideo).where(TiktokVideo.user_id == free_user.id, TiktokVideo.video_id == VID_64_A)
            )
        ).scalar_one()
        assert db_vid.local_status == "DOWNLOADED"
    await db_session.commit()

    mp4_on_backend = list((V3_ROOT / "backend").rglob("*.mp4"))
    assert mp4_on_backend == [], f"Zero .mp4 files allowed on VPS backend, found: {mp4_on_backend}"
    assert any(ev == "download.progress" and d.get("status") == "COMPLETED" for _, ev, d in realtime.events)


@pytest.mark.asyncio
async def test_r1_tc_5_1_and_5_2_h2_search_body_envelope_cdn_crop_redis_cache_and_max_5_lock(
    r1_bundle: tuple[FastAPI, AsyncClient, R1StrictDesktopTunnel, R1SignerReplay, R1RealtimeCapture],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-5.1 & TC-5.2: Compact table <60KB, H2 search (`unisearch` body envelope + CDN `file_id` image crop), `redis-cache` 0-quota hit, batch-20 Unsigned commission, and max-5 lock."""
    _, client, tunnel, signer, _ = r1_bundle
    user, access_token, _ = await create_verified_user(email="r1_tc51_52@example.com", plan_code="vip2")
    headers = {"Authorization": f"Bearer {access_token}"}
    tunnel.register_online_pc(user.id, "pc-match-01")
    await _seed_shopee_account(db_session, user.id)

    # Seed 25 TikTok products to verify 20-per-page pagination & `< 60 KB` payload size
    async with with_tenant_tx(db_session, user.id):
        for i in range(25):
            pid = TT_PROD_64 if i == 0 else f"1729384756192837{100 + i:03d}"
            db_session.add(
                TiktokProduct(
                    user_id=user.id,
                    product_id=pid,
                    title=f"Áo Khoác Dù Nam Chống Tia UV Mẫu {i}",
                    anchor_keyword="Áo Khoác Dù Nam",
                    category_path="Thời trang nam > Áo khoác",
                    cover_url="https://p16-oec-va.ibyteimg.com/prod_r1_main.jpg",
                    images_json=["https://p16-oec-va.ibyteimg.com/prod_r1_main.jpg"],
                )
            )
        await db_session.flush()
    await db_session.commit()

    tbl_res = await client.get("/api/v3/matching/table?page=1&page_size=20", headers=headers)
    assert tbl_res.status_code == 200
    assert len(tbl_res.content) < 60 * 1024, f"Table payload {len(tbl_res.content)}B exceeds 60KB limit!"
    tbl_data = tbl_res.json()
    assert tbl_data["total"] == 25
    assert len(tbl_data["items"]) == 20

    # Wave 8 Pillar 1: arbitrary standalone `image_url` (including IMDS SSRF probe) is rejected at schema layer (422)!
    ssrf_img_res = await client.post(
        "/api/v3/matching/search",
        headers=headers,
        json={"mode": "image", "image_url": "http://169.254.169.254/latest/meta-data/"},
    )
    assert ssrf_img_res.status_code == 422

    # 1. Hybrid search using `product_id` + normalized `crop_box` (WITHOUT `image_b64` -> fetches `tp.images_json[0]`,
    # crops 400x300 -> 200x150 JPEG, uploads to `sv.shopee.vn/api/v2/biz/file/image` -> `CDN_FILE_ID`, calls `bbox` +
    # `image_search(md5=CDN_FILE_ID)` + `unisearch({"body": {...}})`!)
    s1 = await client.post(
        "/api/v3/matching/search",
        headers=headers,
        json={
            "product_id": TT_PROD_64,
            "mode": "hybrid",
            "image_index": 0,
            "crop_box": {"x": 0.1, "y": 0.1, "w": 0.5, "h": 0.5},
        },
    )
    assert s1.status_code == 200, s1.text
    s1_json = s1.json()
    assert s1_json["cached"] is False
    assert s1_json["cropped_width"] == 200
    assert s1_json["cropped_height"] == 150
    assert s1_json["requests_made"] >= 3
    assert len(s1_json["candidates"]) >= 2
    assert s1_json["candidates"][0]["item_id"] == str(SP_ITEM_64_BASE + 17)
    assert s1_json["candidates"][0]["shop_id"] == str(SP_SHOP_64_BASE + 19)

    async with with_tenant_tx(db_session, user.id):
        ud_after_s1 = (
            await db_session.execute(
                select(UsageDaily).where(UsageDaily.user_id == user.id, UsageDaily.usage_date == vn_today())
            )
        ).scalar_one()
        quota_after_miss = ud_after_s1.shopee_requests_used
        assert quota_after_miss >= 3
    await db_session.commit()

    # Verify real `redis-cache` key exists with TTL <= 1200s and tenant prefix
    rc = get_redis_cache()
    prefix = get_settings().redis_key_prefix
    cache_keys = [k async for k in rc.scan_iter(match=f"{prefix}match_search:{user.id}:*")]
    assert len(cache_keys) == 1
    ttl_sec = await rc.ttl(cache_keys[0])
    assert 0 < ttl_sec <= 1200

    # 2. Repeat identical search -> MUST hit `redis-cache` and consume ZERO `shopee_requests_used` (`TC-5.1`)!
    sign_count_before = len(signer.sign_calls)
    s2 = await client.post(
        "/api/v3/matching/search",
        headers=headers,
        json={
            "product_id": TT_PROD_64,
            "mode": "hybrid",
            "image_index": 0,
            "crop_box": {"x": 0.1, "y": 0.1, "w": 0.5, "h": 0.5},
        },
    )
    assert s2.status_code == 200
    assert s2.json()["cached"] is True
    assert s2.json()["requests_made"] == 0
    assert len(signer.sign_calls) == sign_count_before

    async with with_tenant_tx(db_session, user.id):
        ud_after_s2 = (
            await db_session.execute(
                select(UsageDaily).where(UsageDaily.user_id == user.id, UsageDaily.usage_date == vn_today())
            )
        ).scalar_one()
        assert ud_after_s2.shopee_requests_used == quota_after_miss
    await db_session.commit()

    # 3. Commission refresh with 25 owned items -> 2 batches (20 + 5) via Group 1 SIGNED_MOBILE (2 Qiling signs per AUD-010!)
    comm_items = [
        {"item_id": str(SP_ITEM_64_BASE + 100 + idx), "shop_id": str(SP_SHOP_64_BASE + 200 + idx)}
        for idx in range(25)
    ]
    async with with_tenant_tx(db_session, user.id):
        for ci in comm_items:
            db_session.add(
                ShopeeProduct(
                    user_id=user.id,
                    external_id=f"{ci['shop_id']}:{ci['item_id']}",
                    shop_id=ci["shop_id"],
                    item_id=ci["item_id"],
                    title="Seeded Comm Item",
                    price_vnd=120000,
                )
            )
        await db_session.flush()
    await db_session.commit()
    comm_res = await client.post(
        "/api/v3/matching/refresh-commissions",
        headers=headers,
        json={"items": comm_items},
    )
    assert comm_res.status_code == 200, comm_res.text
    assert comm_res.json()["updated_count"] == 25
    assert len(signer.sign_calls) == sign_count_before + 2, (
        "refresh-commissions MUST sign both batches (20 + 5) via Qiling SIGNED_MOBILE (AUD-010)!"
    )

    # 4. TC-5.2: Lock max 5 Shopee products (19-digit string IDs ending in odd digits) -> 6th product blocked!
    five_items = [
        {
            "item_id": str(SP_ITEM_64_BASE + (idx * 2 + 1)),
            "shop_id": str(SP_SHOP_64_BASE + (idx * 2 + 3)),
            "title": f"Áo Khoác Shopee Locked #{idx + 1}",
            "price_vnd": 199000 + idx * 5000,
            "comm_rate": 10.5,
            "confidence": 0.92,
        }
        for idx in range(5)
    ]
    save_5 = await client.post(
        f"/api/v3/matching/{TT_PROD_64}/save-matches",
        headers=headers,
        json={
            "items": five_items,
            "selected_image_index": 0,
            "crop_box": {"x": 0.1, "y": 0.1, "w": 0.5, "h": 0.5},
        },
    )
    assert save_5.status_code == 200, save_5.text
    assert save_5.json()["confirmed_count"] == 5
    returned_iids = [m["item_id"] for m in save_5.json()["matches"]]
    assert returned_iids == [it["item_id"] for it in five_items]

    # Attempting to save 6 products MUST fail with 409 MATCH_LIMIT_REACHED and record MatchAudit
    six_items = [
        *five_items,
        {
            "item_id": str(SP_ITEM_64_BASE + 99),
            "shop_id": str(SP_SHOP_64_BASE + 99),
            "title": "Overflow Product #6",
        },
    ]
    save_6 = await client.post(
        f"/api/v3/matching/{TT_PROD_64}/save-matches",
        headers=headers,
        json={"items": six_items},
    )
    assert save_6.status_code == 409
    assert save_6.json()["error"]["code"] == "MATCH_LIMIT_REACHED"

    # Also attempting `/confirm` on an existing REVIEW match when 5 are already CONFIRMED -> 409 MATCH_LIMIT_REACHED
    tbl_reload = await client.get(f"/api/v3/matching/table?search={TT_PROD_64}", headers=headers)
    assert tbl_reload.status_code == 200
    row0 = tbl_reload.json()["items"][0]
    assert row0["confirmed_count"] == 5
    review_matches = [m for m in row0["matches"] if m["status"] == "REVIEW"]
    assert len(review_matches) >= 1
    conf_6th = await client.post(
        "/api/v3/matching/confirm",
        headers=headers,
        json={"match_id": review_matches[0]["match_id"]},
    )
    assert conf_6th.status_code == 409
    assert conf_6th.json()["error"]["code"] == "MATCH_LIMIT_REACHED"

    db_session.expire_all()
    async with with_tenant_tx(db_session, user.id):
        blocked_audits = (
            await db_session.execute(
                select(MatchAudit).where(
                    MatchAudit.user_id == user.id,
                    MatchAudit.action.in_(("SAVE_MATCHES_BLOCKED_MAX_5", "CONFIRM_BLOCKED_MAX_5")),
                )
            )
        ).scalars().all()
        assert len(blocked_audits) >= 1
        all_audits = (
            await db_session.execute(select(MatchAudit).where(MatchAudit.user_id == user.id))
        ).scalars().all()
        assert len(all_audits) >= 6
    await db_session.commit()


@pytest.mark.asyncio
async def test_r1_tc_5_3_studio_409_remote_guard_preset_conflict_and_multi_pc_go_mix_contract(
    r1_bundle: tuple[FastAPI, AsyncClient, R1StrictDesktopTunnel, R1SignerReplay, R1RealtimeCapture],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """TC-5.3: Hard 409 ASSET_NOT_DOWNLOADED on REMOTE, preset duplicate rename 409, and exact Go `mix` contract on Multi-PC."""
    _, client, tunnel, _, realtime = r1_bundle
    user, access_token, _ = await create_verified_user(email="r1_tc53@example.com", plan_code="vip2")
    headers = {"Authorization": f"Bearer {access_token}"}
    await _seed_shopee_account(db_session, user.id)

    # Seed 1 REMOTE video (`VID_64_A`) and 1 DOWNLOADED video (`VID_64_B`) copied on 2 PCs (offline + online)
    async with with_tenant_tx(db_session, user.id):
        db_session.add_all(
            [
                TiktokVideo(
                    user_id=user.id,
                    video_id=VID_64_A,
                    description="Remote video not downloaded yet",
                    duration_sec=15,
                    local_status="REMOTE",
                    mix_status="NOT_DOWNLOADED",
                ),
                TiktokVideo(
                    user_id=user.id,
                    video_id=VID_64_B,
                    description="Downloaded video ready for Studio mix",
                    duration_sec=18,
                    local_status="DOWNLOADED",
                    asset_id=f"src_{VID_64_B}",
                    mix_status="UNMIXED",
                ),
                MediaAsset(
                    user_id=user.id,
                    asset_id=f"src_{VID_64_B}",
                    kind="SOURCE",
                    device_machine_id="pc-offline-old",
                    byte_size=4_500_000,
                    duration_ms=18000,
                    width=1080,
                    height=1920,
                ),
                MediaAsset(
                    user_id=user.id,
                    asset_id=f"src_{VID_64_B}",
                    kind="SOURCE",
                    device_machine_id="pc-studio-online",
                    byte_size=4_500_000,
                    duration_ms=18000,
                    width=1080,
                    height=1920,
                ),
            ]
        )
        await db_session.flush()
    await db_session.commit()

    # Only `pc-studio-online` is connected!
    tunnel.register_online_pc(user.id, "pc-studio-online")

    # Auto-seed Android-Clean presets & test duplicate rename -> MUST return 409 CONFLICT (never 500 IntegrityError!)
    presets_res = await client.get("/api/v3/studio/presets", headers=headers)
    assert presets_res.status_code == 200
    presets = presets_res.json()["items"]
    assert len(presets) >= 3
    default_preset_id = presets[0]["id"]

    custom_p = await client.post(
        "/api/v3/studio/presets",
        headers=headers,
        json={"name": "Custom Clean R1", "description": "test", "params": {"speed": 1.03, "crop_zoom": 2.5}},
    )
    assert custom_p.status_code == 201
    dup_patch = await client.patch(
        f"/api/v3/studio/presets/{custom_p.json()['id']}",
        headers=headers,
        json={"name": presets[0]["name"]},
    )
    assert dup_patch.status_code == 409, f"Expected 409 CONFLICT on duplicate preset rename, got {dup_patch.status_code}"

    # Studio video listing separates NOT_DOWNLOADED vs UNMIXED
    vlist = await client.get("/api/v3/studio/videos", headers=headers)
    assert vlist.status_code == 200
    assert vlist.json()["counts"]["NOT_DOWNLOADED"] == 1
    assert vlist.json()["counts"]["UNMIXED"] == 1

    # REMOTE video MUST be hard-blocked with 409 ASSET_NOT_DOWNLOADED on both apply-bulk and test-preset!
    block_bulk = await client.post(
        "/api/v3/studio/mix/apply-bulk",
        headers=headers,
        json={"video_ids": [VID_64_A], "preset_id": default_preset_id},
    )
    assert block_bulk.status_code == 409
    assert block_bulk.json()["error"]["code"] == ErrorCode.ASSET_NOT_DOWNLOADED

    block_test = await client.post(
        "/api/v3/studio/mix/test-preset",
        headers=headers,
        json={"video_id": VID_64_A, "preset_id": default_preset_id},
    )
    assert block_test.status_code == 409
    assert block_test.json()["error"]["code"] == ErrorCode.ASSET_NOT_DOWNLOADED
    assert [d for d in tunnel.dispatches if d["action"] == "mix"] == []

    # DOWNLOADED video routes specifically to `pc-studio-online` (`timeout_sec=300.0`) with Go `MixOptions` contract!
    mix_ok = await client.post(
        "/api/v3/studio/mix/apply-bulk",
        headers=headers,
        json={"video_ids": [VID_64_B], "preset_id": default_preset_id},
    )
    assert mix_ok.status_code == 200, mix_ok.text
    mix_body = mix_ok.json()
    assert mix_body["completed"] == 1
    assert mix_body["failed"] == 0
    res0 = mix_body["results"][0]
    assert res0["status"] == "COMPLETED"
    assert res0["device_machine_id"] == "pc-studio-online"
    assert res0["byte_size"] == 3_987_654
    assert SAFE_ASSET_ID_RE.match(res0["output_asset_id"])

    mix_rpcs = [d for d in tunnel.dispatches if d["action"] == "mix"]
    assert len(mix_rpcs) == 1
    assert mix_rpcs[0]["target_machine_id"] == "pc-studio-online"
    assert mix_rpcs[0]["timeout_sec"] == 300.0
    assert mix_rpcs[0]["payload"]["src_asset_id"] == f"src_{VID_64_B}"
    assert mix_rpcs[0]["payload"]["dst_asset_id"] == res0["output_asset_id"]
    assert isinstance(mix_rpcs[0]["payload"]["options"], dict)
    assert any(ev == "mix.progress" and d.get("status") == "COMPLETED" for _, ev, d in realtime.events)


@pytest.mark.asyncio
async def test_r1_pipeline_quick_run_and_pg16_force_rls_isolation(
    r1_bundle: tuple[FastAPI, AsyncClient, R1StrictDesktopTunnel, R1SignerReplay, R1RealtimeCapture],
    create_verified_user: UserFactory,
    db_session: AsyncSession,
) -> None:
    """Verify `/api/v3/pipeline/quick-run` end-to-end with Go contracts + strict 2-tenant PG16 `svs_app` FORCE RLS."""
    _, client, tunnel, _, _ = r1_bundle
    user_a, tok_a, _ = await create_verified_user(email="r1_rls_a@example.com", plan_code="vip1")
    user_b, tok_b, _ = await create_verified_user(email="r1_rls_b@example.com", plan_code="vip1")
    hdr_a = {"Authorization": f"Bearer {tok_a}"}
    hdr_b = {"Authorization": f"Bearer {tok_b}"}

    # Verify DB session is truly connected as non-superuser NOBYPASSRLS `svs_app`
    role_row = (
        await db_session.execute(
            text("SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        )
    ).one()
    assert role_row[0] == "svs_app"
    assert role_row[1] is False
    assert role_row[2] is False
    await db_session.commit()

    acc_a = await _seed_shopee_account(db_session, user_a.id, spc_u="6638062355")

    ch_a = (await client.post("/api/v3/channels", headers=hdr_a, json={"handle": "@quickshop_a"})).json()
    await client.post(f"/api/v3/channels/{ch_a['id']}/crawl", headers=hdr_a, json={})
    presets_a = (await client.get("/api/v3/studio/presets", headers=hdr_a)).json()["items"]
    save_m = await client.post(
        f"/api/v3/matching/{TT_PROD_64}/save-matches",
        headers=hdr_a,
        json={
            "items": [
                {
                    "item_id": str(SP_ITEM_64_BASE + 17),
                    "shop_id": str(SP_SHOP_64_BASE + 19),
                    "title": "Áo Khoác Dù QuickRun",
                    "price_vnd": 215000,
                    "comm_rate": 12.5,
                }
            ]
        },
    )
    assert save_m.status_code == 200

    # Bring PC online right before quick-run so W7-4 Auto-Prepare does not pre-download VID_64_A during save-matches
    tunnel.register_online_pc(user_a.id, "pc-quickrun-a")

    # Quick-run on REMOTE video: Download -> Mix -> Create PublishJob
    qr = await client.post(
        "/api/v3/pipeline/quick-run",
        headers=hdr_a,
        json={
            "video_id": VID_64_A,
            "preset_id": presets_a[0]["id"],
            "account_id": str(acc_a.id),
            "caption": "Áo khoác dù siêu nhẹ chống UV",
        },
    )
    assert qr.status_code == 200, qr.text
    qr_body = qr.json()
    assert qr_body["steps_completed"] == ["download", "mix", "publish"]
    assert qr_body["local_status"] == "MIXED"
    assert qr_body["publish_job_id"] is not None

    # Tenant B MUST see ZERO rows of Tenant A across every API and direct SQL transaction under `svs_app`!
    assert (await client.get("/api/v3/channels", headers=hdr_b)).json()["items"] == []
    assert (await client.get("/api/v3/library/videos", headers=hdr_b)).json()["items"] == []
    assert (await client.get("/api/v3/downloads", headers=hdr_b)).json()["items"] == []
    assert (await client.get("/api/v3/matching/table", headers=hdr_b)).json()["items"] == []
    assert (await client.get("/api/v3/studio/videos", headers=hdr_b)).json()["items"] == []

    async with with_tenant_tx(db_session, user_b.id):
        for model_cls in (
            TiktokChannel,
            TiktokVideo,
            TiktokProduct,
            DownloadJob,
            ShopeeProduct,
            ProductMatch,
            MatchAudit,
            MixPreset,
            MediaAsset,
            RenderJob,
            PublishJob,
        ):
            rows_b = (await db_session.execute(select(model_cls))).scalars().all()
            assert rows_b == [], f"RLS leak: Tenant B read {len(rows_b)} rows from {model_cls.__tablename__}!"
    await db_session.commit()
