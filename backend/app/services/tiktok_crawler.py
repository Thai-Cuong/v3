"""TikTok Crawler Service adhering to api_docs_hub/tiktok/01..04, 4 Set-Cookies, 302 Location, and QuotaGuard."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import QuotaGuard, quota_guard
from app.models.auth import User
from app.models.tiktok import TiktokChannel, TiktokProduct, TiktokVideo, TiktokVideoProduct
from app.services.egress_client import (
    EgressClient,
    EgressInternalError,
    EgressResponse,
    ProxySSRFError,
)

DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
CURL_UA = "curl/8.4.0"

_FRONTITY_RE = re.compile(
    r'<script[^>]+id="__FRONTITY_CONNECT_STATE__"[^>]*>(.*?)</script>',
    re.S | re.I,
)
_UNIVERSAL_RE = re.compile(
    r'<script[^>]+id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>',
    re.S | re.I,
)
_STRIP_PLAY_PARAMS = frozenset({"format", "source", "language", "version"})

PLACEHOLDER_SHOP_ICON_SUBSTR = "6805474799129724943shopify.png"
TIKTOK_OEC_IMAGE_PREFIX = "https://p16-oec-sg.ibyteimg.com/"
TIKTOK_OEC_IMAGE_SUFFIX = "~tplv-aphluv4xwc-resize-jpeg:800:800.jpeg"
MAX_PRODUCT_IMAGES = 9


VALID_TIKTOK_HANDLE_RE = re.compile(r"^[a-zA-Z0-9._-]+$")


def is_valid_tiktok_handle(handle: str) -> bool:
    """Return True if `handle` contains only ASCII letters, digits, dots, underscores, or hyphens."""
    return bool(handle and VALID_TIKTOK_HANDLE_RE.fullmatch(handle))


def normalize_tiktok_handle(raw: str) -> str:
    """Normalize `@handle` or full `https://www.tiktok.com/@handle/...` URL into clean handle."""
    s = raw.strip()
    if not s:
        return ""
    if "tiktok.com/" in s.lower():
        parsed = urllib.parse.urlparse(s if "://" in s else f"https://{s}")
        path = (parsed.path or "").strip("/")
        for part in path.split("/"):
            if part.startswith("@") and len(part) > 1:
                return part[1:].strip()
        if path and "/" not in path:
            return path.lstrip("@").strip()
    return s.lstrip("@").split("?")[0].split("/")[0].strip()


def extract_minimal_session_cookie(raw_cookie: str) -> str:
    """Extract only `sessionid` (or `sid_tt` if absent) for Guest-First safe fallback."""
    if not raw_cookie:
        return ""
    picked: dict[str, str] = {}
    for part in raw_cookie.replace("\r\n", ";").replace("\n", ";").split(";"):
        if "=" not in part:
            continue
        k, v = part.strip().split("=", 1)
        key = k.strip()
        val = v.strip()
        if key in ("sessionid", "sid_tt") and val:
            picked[key] = val
    if "sessionid" in picked:
        return f"sessionid={picked['sessionid']}"
    if "sid_tt" in picked:
        return f"sid_tt={picked['sid_tt']}"
    return ""


def parse_set_cookies(set_cookies: list[str]) -> dict[str, str]:
    """Parse raw `Set-Cookie` header list preserving all distinct TikTok cookies (tt_chain_token, ttwid, tt_csrf_token, msToken)."""
    parsed: dict[str, str] = {}
    for raw in set_cookies:
        if not isinstance(raw, str):
            continue
        first_pair = raw.split(";", 1)[0].strip()
        if "=" not in first_pair:
            continue
        name, value = first_pair.split("=", 1)
        clean_name = name.strip()
        clean_value = value.strip()
        if clean_name:
            parsed[clean_name] = clean_value
    return parsed


def format_cookie_header(cookies: dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in cookies.items() if k and v)


def mask_cookie_preview(raw_cookie: str) -> str:
    if not raw_cookie.strip():
        return ""
    keys: list[str] = []
    for part in raw_cookie.split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            k = k.strip()
            v = v.strip()
            if k and v:
                masked = f"{v[:3]}***{v[-2:]}" if len(v) > 8 else "****"
                keys.append(f"{k}={masked}")
    return "; ".join(keys[:6])


def _str_id(value: Any) -> str:
    """Convert a 64-bit numeric or string ID strictly to `str` without float precision loss."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, int):
        return str(value)
    return str(value).strip()


def _safe_int(value: Any, default: int = 0) -> int:
    if value is None or value == "" or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return default
        try:
            return int(s)
        except ValueError:
            return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class XBogusGenerator:
    """Pure-Python TikTok X-Bogus generator matching api_docs_hub/tiktok/03_creator_item_list_ec_anchor.py."""

    B64_CHARSET = "Dkdpgh4ZKsQB80/Mfvw36XI1R25-WUAlEi7NLboqYTOPuzmFjJnryx9HVGcaStCe"

    @staticmethod
    def _rc4(key: bytes, data: bytes) -> bytes:
        s_box = list(range(256))
        j = 0
        for i in range(256):
            j = (j + s_box[i] + key[i % len(key)]) & 0xFF
            s_box[i], s_box[j] = s_box[j], s_box[i]
        i = j = 0
        out = bytearray(len(data))
        for k, b in enumerate(data):
            i = (i + 1) & 0xFF
            j = (j + s_box[i]) & 0xFF
            s_box[i], s_box[j] = s_box[j], s_box[i]
            out[k] = b ^ s_box[(s_box[i] + s_box[j]) & 0xFF]
        return bytes(out)

    @classmethod
    def _custom_b64(cls, data: bytes) -> str:
        res: list[str] = []
        for i in range(0, len(data), 3):
            c = data[i : i + 3]
            n = (c[0] << 16) | ((c[1] if len(c) > 1 else 0) << 8) | (c[2] if len(c) > 2 else 0)
            res.append(cls.B64_CHARSET[(n >> 18) & 0x3F])
            res.append(cls.B64_CHARSET[(n >> 12) & 0x3F])
            res.append(cls.B64_CHARSET[(n >> 6) & 0x3F] if len(c) > 1 else "=")
            res.append(cls.B64_CHARSET[n & 0x3F] if len(c) > 2 else "=")
        return "".join(res)

    @classmethod
    def generate(cls, query_str: str, user_agent: str = DESKTOP_UA, body: str = "") -> str:
        q_md5 = hashlib.md5(hashlib.md5(query_str.encode("utf-8")).digest()).digest()
        b_md5 = hashlib.md5(hashlib.md5(body.encode("utf-8")).digest()).digest()
        u_md5 = hashlib.md5(base64.b64encode(cls._rc4(b"\x00\x01\x0e", user_agent.encode("utf-8")))).digest()
        ts, canvas = int(time.time()), 1489154074
        arr = [
            64,
            0,
            1,
            14,
            q_md5[14],
            q_md5[15],
            b_md5[14],
            b_md5[15],
            u_md5[14],
            u_md5[15],
            (ts >> 24) & 0xFF,
            (ts >> 16) & 0xFF,
            (ts >> 8) & 0xFF,
            ts & 0xFF,
            (canvas >> 24) & 0xFF,
            (canvas >> 16) & 0xFF,
            (canvas >> 8) & 0xFF,
            canvas & 0xFF,
        ]
        xv = 0
        for b in arr:
            xv ^= b
        arr.append(xv)
        scr = bytes(
            [
                arr[0],
                arr[2],
                arr[4],
                arr[6],
                arr[8],
                arr[10],
                arr[12],
                arr[14],
                arr[16],
                arr[18],
                arr[1],
                arr[3],
                arr[5],
                arr[7],
                arr[9],
                arr[11],
                arr[13],
                arr[15],
                arr[17],
            ]
        )
        return cls._custom_b64(b"\x02\xff" + cls._rc4(b"\xff", scr))


def clean_ec_play_url(raw_url: str) -> str:
    """Strip subtitle params (`format`, `source`, `language`, `version`) from `/aweme/v1/play/` URL."""
    parsed = urllib.parse.urlparse(raw_url)
    qs = {
        k: v[0]
        for k, v in urllib.parse.parse_qs(parsed.query).items()
        if k not in _STRIP_PLAY_PARAMS and v
    }
    return f"https://www.tiktok.com/aweme/v1/play/?{urllib.parse.urlencode(qs)}"


def extract_ec_signed_play_url(video_obj: dict[str, Any]) -> str:
    """Extract direct playAddr or signed `/aweme/v1/play/?...&signaturev3=...` from TikTok video object."""
    direct = str(video_obj.get("playAddr") or video_obj.get("downloadAddr") or "").strip()
    if direct:
        return direct
    cla_info = video_obj.get("claInfo")
    if isinstance(cla_info, dict):
        captions = cla_info.get("captionInfos")
        if isinstance(captions, list):
            for cap in captions:
                if not isinstance(cap, dict):
                    continue
                url_list = cap.get("urlList")
                if not isinstance(url_list, list):
                    continue
                for candidate in url_list:
                    if isinstance(candidate, str) and "/aweme/v1/play/" in candidate and "signaturev3=" in candidate:
                        return clean_ec_play_url(candidate)
    return ""


def _as_dict(val: Any) -> dict[str, Any]:
    return val if isinstance(val, dict) else {}


def _as_list(val: Any) -> list[Any]:
    return val if isinstance(val, list) else []


def _normalize_product_image_url(raw: str) -> str:
    """Normalize TikTok Shop product image URL/URI to full 800x800 URL; reject fake cart placeholder icon."""
    if not isinstance(raw, str):
        return ""
    u = raw.strip()
    if not u or PLACEHOLDER_SHOP_ICON_SUBSTR in u.lower():
        return ""
    if u.startswith(("http://", "https://")):
        return u
    clean = u.lstrip("/")
    if not clean:
        return ""
    if "~tplv-" not in clean:
        return f"{TIKTOK_OEC_IMAGE_PREFIX}{clean}{TIKTOK_OEC_IMAGE_SUFFIX}"
    return f"{TIKTOK_OEC_IMAGE_PREFIX}{clean}"


def _extract_image_candidates(val: Any) -> list[str]:
    out: list[str] = []
    if isinstance(val, str):
        norm = _normalize_product_image_url(val)
        if norm:
            out.append(norm)
    elif isinstance(val, dict):
        url_list = _as_list(val.get("url_list"))
        picked = ""
        for entry in url_list:
            if isinstance(entry, str):
                norm = _normalize_product_image_url(entry)
                if norm:
                    picked = norm
                    break
        if not picked:
            for field_key in ("url", "uri"):
                cand = val.get(field_key)
                if isinstance(cand, str):
                    norm = _normalize_product_image_url(cand)
                    if norm:
                        picked = norm
                        break
        if picked:
            out.append(picked)
    elif isinstance(val, list):
        for item in val:
            out.extend(_extract_image_candidates(item))
    return out


def _extract_images(pdata: dict[str, Any], inner: dict[str, Any]) -> list[str]:
    imgs: list[str] = []
    for key in ("img", "images", "image_urls", "cover_url", "cover"):
        val = pdata.get(key)
        if val is not None:
            imgs.extend(_extract_image_candidates(val))

    if not imgs:
        for fallback_key in ("thumbnail", "icon"):
            fb_val = inner.get(fallback_key)
            if fb_val is not None:
                imgs.extend(_extract_image_candidates(fb_val))
            if imgs:
                break

    # Deduplicate preserving order and cap at MAX_PRODUCT_IMAGES (9)
    seen: set[str] = set()
    unique: list[str] = []
    for url in imgs:
        if url not in seen:
            seen.add(url)
            unique.append(url)
            if len(unique) >= MAX_PRODUCT_IMAGES:
                break
    return unique


def _extract_category_path(pdata: dict[str, Any]) -> str:
    cats = pdata.get("categories")
    if isinstance(cats, list):
        names: list[str] = []
        for cat in cats:
            if isinstance(cat, str) and cat.strip():
                names.append(cat.strip())
            elif isinstance(cat, dict):
                nm = str(cat.get("name") or cat.get("category_name") or "").strip()
                if nm:
                    names.append(nm)
        return " > ".join(names)
    if isinstance(cats, str):
        return cats.strip()
    return ""


def unpack_ec_products(anchors: list[Any] | None) -> list[dict[str, Any]]:
    """Decode 2-layer TikTok Shop EC anchors (type 35 -> extra JSON array -> type 33 -> extra JSON object)."""
    products: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for anc in anchors or []:
        if not isinstance(anc, dict):
            continue
        extra = anc.get("extra")
        if not isinstance(extra, str) or not extra.strip().startswith("["):
            continue
        try:
            inner_list = json.loads(extra)
        except Exception:
            continue
        if not isinstance(inner_list, list):
            continue
        for inner in inner_list:
            if not isinstance(inner, dict):
                continue
            ie = inner.get("extra")
            pdata: dict[str, Any] = {}
            if isinstance(ie, str) and ie.strip().startswith("{"):
                try:
                    loaded = json.loads(ie)
                    if isinstance(loaded, dict):
                        pdata = loaded
                except Exception:
                    pdata = {}
            pid = _str_id(pdata.get("product_id") or inner.get("id"))
            if not pid or pid in seen_ids:
                continue
            seen_ids.add(pid)
            images = _extract_images(pdata, inner)
            products.append(
                {
                    "product_id": pid,
                    "title": str(pdata.get("title") or inner.get("keyword") or "").strip(),
                    "anchor_keyword": str(inner.get("keyword") or pdata.get("title") or "").strip(),
                    "category_path": _extract_category_path(pdata),
                    "cover_url": images[0] if images else "",
                    "images": images,
                    "seo_url": str(pdata.get("seo_url") or f"https://shop.tiktok.com/vn/pdp/{pid}?source=anchor"),
                    "seller_id": _str_id(pdata.get("seller_id")),
                    "price": _safe_int(pdata.get("price"), 0),
                }
            )
    return products


@dataclass
class CrawlChannelSummary:
    channel_id: str
    handle: str
    sec_uid: str
    requests_made: int = 0
    total_fetched: int = 0
    new_videos: int = 0
    updated_videos: int = 0
    products_found: int = 0
    crawl_status: str = "COMPLETED"
    crawl_error: str = ""
    crawled_video_ids: list[str] = field(default_factory=list)
    set_cookies: list[str] = field(default_factory=list)
    cookies: dict[str, str] = field(default_factory=dict)


class TiktokCrawlerService:
    """TikTok crawler using EgressClient + QuotaGuard Reserve & Refund (zero MP4 bytes on VPS)."""

    def __init__(
        self,
        *,
        egress_client: EgressClient | None = None,
        quota_service: QuotaGuard | None = None,
    ) -> None:
        self._egress = egress_client or EgressClient()
        self._quota = quota_service or quota_guard

    async def _request_tiktok(
        self,
        session: AsyncSession,
        user: User,
        *,
        method: str,
        url: str,
        action: str,
        headers: list[tuple[str, str]],
        egress_mode: Literal["pc_tunnel", "proxy"] = "pc_tunnel",
        proxy_url: str | None = None,
        target_machine_id: str | None = None,
        follow_redirects: bool = False,
        timeout_sec: float = 20.0,
    ) -> EgressResponse:
        reservation = await self._quota.reserve_api_unit(
            session,
            user,
            provider="tiktok",
            action=action,
            is_signed=False,
            units=1,
        )
        try:
            # Wave 8 Pillar 1: Hard-lock TikTok egress to PC Tunnel (zero VPS IP fallback)
            resp = await self._egress.request(
                user_id=user.id,
                egress_mode="pc_tunnel",
                method=method,
                url=url,
                headers=headers,
                body_bytes=None,
                tls_profile="standard",
                proxy_url=None,
                target_machine_id=target_machine_id,
                follow_redirects=follow_redirects,
                timeout_sec=timeout_sec,
            )
        except ProxySSRFError:
            await self._quota.refund(session, reservation)
            raise
        except EgressInternalError as exc:
            await self._quota.refund(session, reservation)
            raise AppError(status_code=exc.status_code, code=exc.code, message=exc.message) from exc
        except AppError:
            await self._quota.refund(session, reservation)
            raise
        except Exception as exc:
            await self._quota.refund(session, reservation)
            raise AppError(
                status_code=502,
                code=ErrorCode.INTERNAL_ERROR,
                message=f"Lỗi nội bộ trước khi gửi yêu cầu TikTok: {exc}",
            ) from exc

        await self._quota.commit_ledger(
            session,
            reservation,
            status_code=resp.status_code,
            latency_ms=resp.elapsed_ms,
        )
        return resp

    async def fetch_embed_channel_info(
        self,
        session: AsyncSession,
        user: User,
        handle: str,
        *,
        egress_mode: Literal["pc_tunnel", "proxy"] = "pc_tunnel",
        proxy_url: str | None = None,
        target_machine_id: str | None = None,
    ) -> dict[str, Any]:
        """Step 01 (`tiktok/01_embed_channel_info.md`): fetch `/embed/@{handle}` without login cookie."""
        clean = normalize_tiktok_handle(handle)
        resp = await self._request_tiktok(
            session,
            user,
            method="GET",
            url=f"https://www.tiktok.com/embed/@{clean}",
            action="tiktok.embed.channel_info",
            headers=[("User-Agent", DESKTOP_UA), ("Accept", "text/html,*/*")],
            egress_mode=egress_mode,
            proxy_url=proxy_url,
            target_machine_id=target_machine_id,
            follow_redirects=False,
        )
        text_body = resp.text()
        match = _FRONTITY_RE.search(text_body)
        if not match:
            return {
                "http_status": resp.status_code,
                "handle": clean,
                "user_info": {},
                "first_video_id": "",
                "video_ids": [],
                "set_cookies": list(resp.set_cookies),
                "cookies": parse_set_cookies(resp.set_cookies),
                "error": "Không tìm thấy __FRONTITY_CONNECT_STATE__ trên trang embed TikTok.",
            }
        try:
            payload = json.loads(match.group(1))
        except Exception:
            payload = {}
        src = payload.get("source", {}).get("data", {}) if isinstance(payload, dict) else {}
        route = src.get(f"/embed/@{clean}") or next(
            (v for k, v in src.items() if isinstance(k, str) and k.startswith("/embed/@") and isinstance(v, dict)),
            {},
        )
        vlist = route.get("videoList") if isinstance(route, dict) else []
        if not isinstance(vlist, list):
            vlist = []
        video_ids = [_str_id(v.get("id")) for v in vlist if isinstance(v, dict) and _str_id(v.get("id"))]
        user_info = route.get("userInfo") if isinstance(route, dict) and isinstance(route.get("userInfo"), dict) else {}
        return {
            "http_status": resp.status_code,
            "handle": clean,
            "user_info": user_info,
            "first_video_id": video_ids[0] if video_ids else "",
            "video_ids": video_ids,
            "set_cookies": list(resp.set_cookies),
            "cookies": parse_set_cookies(resp.set_cookies),
        }

    async def _fetch_video_page_once(
        self,
        session: AsyncSession,
        user: User,
        handle: str,
        video_id: str,
        *,
        min_cookie: str = "",
        egress_mode: Literal["pc_tunnel", "proxy"] = "pc_tunnel",
        proxy_url: str | None = None,
        target_machine_id: str | None = None,
    ) -> dict[str, Any]:
        clean_handle = normalize_tiktok_handle(handle)
        headers: list[tuple[str, str]] = [
            ("User-Agent", CURL_UA),
            ("Accept", "text/html,*/*"),
            ("Accept-Language", "vi-VN,vi;q=0.9"),
        ]
        if min_cookie:
            headers.append(("Cookie", min_cookie))
        resp = await self._request_tiktok(
            session,
            user,
            method="GET",
            url=f"https://www.tiktok.com/@{clean_handle}/video/{video_id}",
            action="tiktok.video.page_detail",
            headers=headers,
            egress_mode=egress_mode,
            proxy_url=proxy_url,
            target_machine_id=target_machine_id,
            follow_redirects=False,
        )
        cookies_dict = parse_set_cookies(resp.set_cookies)
        match = _UNIVERSAL_RE.search(resp.text())
        if not match:
            return {
                "http_status": resp.status_code,
                "video_id": _str_id(video_id),
                "sec_uid": "",
                "user_id": "",
                "signed_play_url": "",
                "set_cookies": list(resp.set_cookies),
                "cookies": cookies_dict,
                "error": "Không tìm thấy __UNIVERSAL_DATA_FOR_REHYDRATION__.",
            }
        try:
            raw_json = json.loads(match.group(1))
        except Exception:
            raw_json = {}
        item = (
            raw_json.get("__DEFAULT_SCOPE__", {})
            .get("webapp.video-detail", {})
            .get("itemInfo", {})
            .get("itemStruct", {})
            if isinstance(raw_json, dict)
            else {}
        )
        if not isinstance(item, dict):
            item = {}
        author = _as_dict(item.get("author"))
        vid = _as_dict(item.get("video"))
        stats = _as_dict(item.get("stats"))
        return {
            "http_status": resp.status_code,
            "video_id": _str_id(item.get("id") or video_id),
            "sec_uid": str(author.get("secUid") or "").strip(),
            "user_id": _str_id(author.get("id")),
            "nickname": str(author.get("nickname") or "").strip(),
            "avatar_url": str(author.get("avatarLarger") or author.get("avatarMedium") or "").strip(),
            "desc": str(item.get("desc") or "").strip(),
            "duration_sec": _safe_int(vid.get("duration"), 0),
            "cover_url": str(vid.get("cover") or vid.get("originCover") or "").strip(),
            "create_time": _safe_int(item.get("createTime"), 0),
            "views": _safe_int(stats.get("playCount"), 0),
            "likes": _safe_int(stats.get("diggCount"), 0),
            "comments": _safe_int(stats.get("commentCount"), 0),
            "shares": _safe_int(stats.get("shareCount"), 0),
            "is_ec_video": bool(item.get("isECVideo")),
            "signed_play_url": extract_ec_signed_play_url(vid),
            "products": unpack_ec_products(item.get("anchors") if isinstance(item.get("anchors"), list) else []),
            "set_cookies": list(resp.set_cookies),
            "cookies": cookies_dict,
        }

    async def fetch_video_page_detail(
        self,
        session: AsyncSession,
        user: User,
        handle: str,
        video_id: str,
        *,
        fallback_cookie: str = "",
        egress_mode: Literal["pc_tunnel", "proxy"] = "pc_tunnel",
        proxy_url: str | None = None,
        target_machine_id: str | None = None,
    ) -> dict[str, Any]:
        """Step 02 (`tiktok/02_video_page_and_cookies.md`): Guest-first SSR fetch + 4 session cookies."""
        res = await self._fetch_video_page_once(
            session,
            user,
            handle,
            video_id,
            min_cookie="",
            egress_mode=egress_mode,
            proxy_url=proxy_url,
            target_machine_id=target_machine_id,
        )
        res["used_cookie_fallback"] = False
        guest_failed = bool(res.get("error") or (not res.get("sec_uid") and not res.get("signed_play_url")))
        if guest_failed and fallback_cookie:
            min_ck = extract_minimal_session_cookie(fallback_cookie)
            if min_ck:
                res_fb = await self._fetch_video_page_once(
                    session,
                    user,
                    handle,
                    video_id,
                    min_cookie=min_ck,
                    egress_mode=egress_mode,
                    proxy_url=proxy_url,
                    target_machine_id=target_machine_id,
                )
                res_fb["used_cookie_fallback"] = True
                return res_fb
        return res

    async def _fetch_creator_items_once(
        self,
        session: AsyncSession,
        user: User,
        sec_uid: str,
        *,
        cursor_ms: int | None = None,
        count: int = 15,
        handle: str = "",
        min_cookie: str = "",
        egress_mode: Literal["pc_tunnel", "proxy"] = "pc_tunnel",
        proxy_url: str | None = None,
        target_machine_id: str | None = None,
    ) -> dict[str, Any]:
        cur = cursor_ms if cursor_ms is not None else int(time.time() * 1000)
        params = {
            "aid": "1988",
            "app_language": "vi-VN",
            "app_name": "tiktok_web",
            "browser_language": "vi-VN",
            "browser_name": "Mozilla",
            "browser_online": "true",
            "browser_platform": "Win32",
            "browser_version": (
                "5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "channel": "tiktok_web",
            "cookie_enabled": "true",
            "count": str(count),
            "cursor": str(cur),
            "device_id": "7438911920419882512",
            "device_platform": "web_pc",
            "focus_state": "true",
            "from_page": "user",
            "history_len": "2",
            "is_fullscreen": "false",
            "is_page_visible": "true",
            "language": "vi-VN",
            "os": "windows",
            "priority_region": "VN",
            "referer": "",
            "region": "VN",
            "screen_height": "1080",
            "screen_width": "1920",
            "secUid": sec_uid,
            "type": "1",
            "tz_name": "Asia/Saigon",
            "verifyFp": "verify_m3r5x2a1_9f8b7c6d_5e4f_3a2b_1c0d_9e8f7a6b5c4d",
            "webcast_language": "vi-VN",
        }
        qs = urllib.parse.urlencode(params)
        xb = XBogusGenerator.generate(qs, DESKTOP_UA)
        clean_handle = normalize_tiktok_handle(handle)
        headers: list[tuple[str, str]] = [
            ("User-Agent", DESKTOP_UA),
            ("Accept", "application/json"),
            ("Referer", f"https://www.tiktok.com/@{clean_handle}" if clean_handle else "https://www.tiktok.com/"),
        ]
        if min_cookie:
            headers.append(("Cookie", min_cookie))

        resp = await self._request_tiktok(
            session,
            user,
            method="GET",
            url=f"https://www.tiktok.com/api/creator/item_list/?{qs}&X-Bogus={xb}",
            action="tiktok.creator.item_list",
            headers=headers,
            egress_mode=egress_mode,
            proxy_url=proxy_url,
            target_machine_id=target_machine_id,
            follow_redirects=False,
        )
        try:
            data = resp.json()
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}

        raw_list = _as_list(data.get("itemList"))
        items: list[dict[str, Any]] = []
        min_create_ts: int | None = None
        for it in raw_list:
            if not isinstance(it, dict):
                continue
            vid_id = _str_id(it.get("id"))
            if not vid_id:
                continue
            stats = _as_dict(it.get("stats"))
            vid_obj = _as_dict(it.get("video"))
            create_ts = _safe_int(it.get("createTime"), 0)
            if create_ts > 0 and (min_create_ts is None or create_ts < min_create_ts):
                min_create_ts = create_ts
            products = unpack_ec_products(it.get("anchors") if isinstance(it.get("anchors"), list) else [])
            signed_play = extract_ec_signed_play_url(vid_obj)
            play_addr = str(vid_obj.get("playAddr") or vid_obj.get("downloadAddr") or "").strip()
            items.append(
                {
                    "video_id": vid_id,
                    "desc": str(it.get("desc") or "").strip(),
                    "create_time": create_ts,
                    "duration_sec": _safe_int(vid_obj.get("duration"), 0),
                    "cover_url": str(vid_obj.get("cover") or vid_obj.get("originCover") or "").strip(),
                    "play_url": play_addr,
                    "play_api_url": signed_play if "/aweme/v1/play/" in signed_play else "",
                    "views": _safe_int(stats.get("playCount"), 0),
                    "likes": _safe_int(stats.get("diggCount"), 0),
                    "comments": _safe_int(stats.get("commentCount"), 0),
                    "shares": _safe_int(stats.get("shareCount"), 0),
                    "is_ec_video": bool(it.get("isECVideo") or products),
                    "products": products,
                }
            )

        has_more = bool(data.get("hasMore") or data.get("hasMorePrevious")) and bool(items)
        next_cursor = (min_create_ts * 1000 - 1) if min_create_ts is not None else None
        return {
            "http_status": resp.status_code,
            "count": len(items),
            "items": items,
            "has_more": has_more,
            "next_cursor_ms": next_cursor,
            "set_cookies": list(resp.set_cookies),
            "cookies": parse_set_cookies(resp.set_cookies),
        }

    async def fetch_creator_items(
        self,
        session: AsyncSession,
        user: User,
        sec_uid: str,
        *,
        cursor_ms: int | None = None,
        count: int = 15,
        handle: str = "",
        fallback_cookie: str = "",
        egress_mode: Literal["pc_tunnel", "proxy"] = "pc_tunnel",
        proxy_url: str | None = None,
        target_machine_id: str | None = None,
    ) -> dict[str, Any]:
        """Step 03 (`tiktok/03_creator_item_list_ec_anchor.md`): Guest-first X-Bogus creator item list."""
        res = await self._fetch_creator_items_once(
            session,
            user,
            sec_uid,
            cursor_ms=cursor_ms,
            count=count,
            handle=handle,
            min_cookie="",
            egress_mode=egress_mode,
            proxy_url=proxy_url,
            target_machine_id=target_machine_id,
        )
        res["used_cookie_fallback"] = False
        if (res.get("http_status") != 200 or res.get("count", 0) == 0) and fallback_cookie:
            min_ck = extract_minimal_session_cookie(fallback_cookie)
            if min_ck:
                res_fb = await self._fetch_creator_items_once(
                    session,
                    user,
                    sec_uid,
                    cursor_ms=cursor_ms,
                    count=count,
                    handle=handle,
                    min_cookie=min_ck,
                    egress_mode=egress_mode,
                    proxy_url=proxy_url,
                    target_machine_id=target_machine_id,
                )
                res_fb["used_cookie_fallback"] = True
                return res_fb
        return res

    async def resolve_nowm_mp4_url(
        self,
        session: AsyncSession,
        user: User,
        signed_play_url: str,
        *,
        cookie_str: str = "",
        egress_mode: Literal["pc_tunnel", "proxy"] = "pc_tunnel",
        proxy_url: str | None = None,
        target_machine_id: str | None = None,
    ) -> dict[str, Any]:
        """Step 04 (`tiktok/04_aweme_play_nowm_mp4.md`): MUST use `follow_redirects=False` to capture 302 Location."""
        target = clean_ec_play_url(signed_play_url) if "/aweme/v1/play/" in signed_play_url else signed_play_url
        headers: list[tuple[str, str]] = [
            ("User-Agent", CURL_UA),
            ("Referer", "https://www.tiktok.com/"),
        ]
        if cookie_str.strip():
            headers.append(("Cookie", cookie_str.strip()))

        resp = await self._request_tiktok(
            session,
            user,
            method="GET",
            url=target,
            action="tiktok.video.resolve_play_url",
            headers=headers,
            egress_mode=egress_mode,
            proxy_url=proxy_url,
            target_machine_id=target_machine_id,
            follow_redirects=False,
        )
        location = ""
        for k, vals in resp.headers.items():
            if k.lower() == "location" and vals:
                location = vals[0].strip()
                break
        return {
            "http_status": resp.status_code,
            "direct_mp4_cdn_url": location or target,
            "location": location,
            "play_api_url": target,
            "followed_redirects": False,
        }

    async def crawl_channel(
        self,
        session: AsyncSession,
        user: User,
        channel: TiktokChannel,
        *,
        fallback_cookie: str = "",
        only_with_products_effective: bool = False,
        min_views_effective: int = 0,
        max_videos_override: int | None = None,
        egress_mode: Literal["pc_tunnel", "proxy"] = "pc_tunnel",
        proxy_url: str | None = None,
        target_machine_id: str | None = None,
    ) -> CrawlChannelSummary:
        """Execute full TikTok channel crawl (01 -> 02 -> 03) and upsert videos + EC products in PG."""
        max_videos = max(1, min(500, max_videos_override or channel.max_videos or 50))
        requests_made = 0
        collected_set_cookies: list[str] = []
        merged_cookies: dict[str, str] = {}

        # Step 1: Embed channel info
        embed = await self.fetch_embed_channel_info(
            session,
            user,
            channel.handle,
            egress_mode=egress_mode,
            proxy_url=proxy_url,
            target_machine_id=target_machine_id,
        )
        requests_made += 1
        collected_set_cookies.extend(embed.get("set_cookies") or [])
        merged_cookies.update(embed.get("cookies") or {})

        user_info = _as_dict(embed.get("user_info"))
        first_video_id = str(embed.get("first_video_id") or "").strip()

        sec_uid = channel.sec_uid.strip()
        first_video_detail: dict[str, Any] | None = None
        if first_video_id:
            first_video_detail = await self.fetch_video_page_detail(
                session,
                user,
                channel.handle,
                first_video_id,
                fallback_cookie=fallback_cookie,
                egress_mode=egress_mode,
                proxy_url=proxy_url,
                target_machine_id=target_machine_id,
            )
            requests_made += 2 if first_video_detail.get("used_cookie_fallback") else 1
            collected_set_cookies.extend(first_video_detail.get("set_cookies") or [])
            merged_cookies.update(first_video_detail.get("cookies") or {})
            if first_video_detail.get("sec_uid"):
                sec_uid = str(first_video_detail["sec_uid"]).strip()

        tt_chain_token = merged_cookies.get("tt_chain_token", "")

        # Step 3: Paginate creator item_list
        fetched_items: list[dict[str, Any]] = []
        seen_video_ids: set[str] = set()
        if sec_uid:
            cursor_ms: int | None = None
            max_pages = max(1, (max_videos + 14) // 15)
            for _ in range(max_pages):
                page_count = min(15, max_videos - len(fetched_items))
                if page_count <= 0:
                    break
                page = await self.fetch_creator_items(
                    session,
                    user,
                    sec_uid,
                    cursor_ms=cursor_ms,
                    count=page_count,
                    handle=channel.handle,
                    fallback_cookie=fallback_cookie,
                    egress_mode=egress_mode,
                    proxy_url=proxy_url,
                    target_machine_id=target_machine_id,
                )
                requests_made += 2 if page.get("used_cookie_fallback") else 1
                collected_set_cookies.extend(page.get("set_cookies") or [])
                merged_cookies.update(page.get("cookies") or {})
                page_items = page.get("items") or []
                for it in page_items:
                    vid = _str_id(it.get("video_id"))
                    if vid and vid not in seen_video_ids:
                        seen_video_ids.add(vid)
                        fetched_items.append(it)
                if not page.get("has_more") or not page.get("next_cursor_ms") or len(fetched_items) >= max_videos:
                    break
                cursor_ms = int(page["next_cursor_ms"])
        elif first_video_detail and first_video_detail.get("video_id"):
            fetched_items.append(
                {
                    "video_id": _str_id(first_video_detail["video_id"]),
                    "desc": first_video_detail.get("desc", ""),
                    "create_time": first_video_detail.get("create_time", 0),
                    "duration_sec": first_video_detail.get("duration_sec", 0),
                    "cover_url": first_video_detail.get("cover_url", ""),
                    "play_url": "",
                    "play_api_url": first_video_detail.get("signed_play_url", ""),
                    "views": first_video_detail.get("views", 0),
                    "likes": first_video_detail.get("likes", 0),
                    "comments": first_video_detail.get("comments", 0),
                    "shares": first_video_detail.get("shares", 0),
                    "is_ec_video": bool(first_video_detail.get("is_ec_video")),
                    "products": first_video_detail.get("products") or [],
                }
            )

        # Apply filters (`only_with_products_effective`, `min_views_effective`)
        filtered_items: list[dict[str, Any]] = []
        for it in fetched_items:
            views = _safe_int(it.get("views"), 0)
            products = it.get("products") or []
            if min_views_effective > 0 and views < min_views_effective:
                continue
            if only_with_products_effective and not products:
                continue
            filtered_items.append(it)

        now = datetime.now(UTC)
        new_videos = 0
        updated_videos = 0
        product_ids_seen: set[str] = set()

        async with with_tenant_tx(session, user.id):
            existing_vids: set[str] = set()
            if filtered_items:
                existing_vids_res = await session.execute(
                    select(TiktokVideo.video_id).where(
                        TiktokVideo.user_id == user.id,
                        TiktokVideo.video_id.in_([_str_id(it["video_id"]) for it in filtered_items]),
                    )
                )
                existing_vids = set(existing_vids_res.scalars().all())

            for it in filtered_items:
                vid_id = _str_id(it["video_id"])
                products = it.get("products") or []
                create_ts = _safe_int(it.get("create_time"), 0)
                created_dt = datetime.fromtimestamp(create_ts, tz=UTC) if create_ts > 0 else None
                if vid_id in existing_vids:
                    updated_videos += 1
                else:
                    new_videos += 1

                play_api_url = str(it.get("play_api_url") or "").strip()
                if not play_api_url and first_video_detail and _str_id(first_video_detail.get("video_id")) == vid_id:
                    play_api_url = str(first_video_detail.get("signed_play_url") or "").strip()

                vid_insert = pg_insert(TiktokVideo).values(
                    user_id=user.id,
                    channel_id=channel.id,
                    video_id=vid_id,
                    description=str(it.get("desc") or ""),
                    duration_sec=_safe_int(it.get("duration_sec"), 0),
                    cover_url=str(it.get("cover_url") or ""),
                    play_url=str(it.get("play_url") or ""),
                    play_api_url=play_api_url,
                    tt_chain_token=tt_chain_token or merged_cookies.get("tt_chain_token", ""),
                    views=_safe_int(it.get("views"), 0),
                    likes=_safe_int(it.get("likes"), 0),
                    comments=_safe_int(it.get("comments"), 0),
                    shares=_safe_int(it.get("shares"), 0),
                    has_shop_product=bool(products),
                    is_ec_video=bool(it.get("is_ec_video") or products),
                    created_time=created_dt,
                    updated_at=now,
                )
                vid_stmt = vid_insert.on_conflict_do_update(
                    index_elements=["user_id", "video_id"],
                    set_={
                        "channel_id": channel.id,
                        "description": func.coalesce(
                            func.nullif(vid_insert.excluded.description, ""),
                            TiktokVideo.description,
                        ),
                        "duration_sec": case(
                            (vid_insert.excluded.duration_sec > 0, vid_insert.excluded.duration_sec),
                            else_=TiktokVideo.duration_sec,
                        ),
                        "cover_url": func.coalesce(
                            func.nullif(vid_insert.excluded.cover_url, ""),
                            TiktokVideo.cover_url,
                        ),
                        "play_url": func.coalesce(
                            func.nullif(vid_insert.excluded.play_url, ""),
                            TiktokVideo.play_url,
                        ),
                        "play_api_url": func.coalesce(
                            func.nullif(vid_insert.excluded.play_api_url, ""),
                            TiktokVideo.play_api_url,
                        ),
                        "views": _safe_int(it.get("views"), 0),
                        "likes": _safe_int(it.get("likes"), 0),
                        "comments": _safe_int(it.get("comments"), 0),
                        "shares": _safe_int(it.get("shares"), 0),
                        "has_shop_product": bool(products),
                        "is_ec_video": bool(it.get("is_ec_video") or products),
                        "tt_chain_token": func.coalesce(
                            func.nullif(vid_insert.excluded.tt_chain_token, ""),
                            TiktokVideo.tt_chain_token,
                        ),
                        "updated_at": now,
                    },
                )
                await session.execute(vid_stmt)

                for prod in products:
                    pid = _str_id(prod.get("product_id"))
                    if not pid:
                        continue
                    product_ids_seen.add(pid)
                    raw_images = prod.get("images") if isinstance(prod.get("images"), list) else []
                    images = [
                        norm
                        for norm in (_normalize_product_image_url(str(u)) for u in raw_images)
                        if norm
                    ][:MAX_PRODUCT_IMAGES]
                    cover = _normalize_product_image_url(str(prod.get("cover_url") or "")) or (
                        images[0] if images else ""
                    )
                    prod_insert = pg_insert(TiktokProduct).values(
                        user_id=user.id,
                        product_id=pid,
                        title=str(prod.get("title") or ""),
                        anchor_keyword=str(prod.get("anchor_keyword") or prod.get("title") or ""),
                        category_path=str(prod.get("category_path") or ""),
                        cover_url=cover,
                        images_json=images,
                        updated_at=now,
                    )
                    prod_stmt = prod_insert.on_conflict_do_update(
                        index_elements=["user_id", "product_id"],
                        set_={
                            "title": func.coalesce(
                                func.nullif(prod_insert.excluded.title, ""),
                                TiktokProduct.title,
                            ),
                            "anchor_keyword": func.coalesce(
                                func.nullif(prod_insert.excluded.anchor_keyword, ""),
                                TiktokProduct.anchor_keyword,
                            ),
                            "category_path": func.coalesce(
                                func.nullif(prod_insert.excluded.category_path, ""),
                                TiktokProduct.category_path,
                            ),
                            "cover_url": func.coalesce(
                                func.nullif(prod_insert.excluded.cover_url, ""),
                                TiktokProduct.cover_url,
                            ),
                            "images_json": case(
                                (func.jsonb_array_length(prod_insert.excluded.images_json) > 0, prod_insert.excluded.images_json),
                                else_=TiktokProduct.images_json,
                            ),
                            "updated_at": now,
                        },
                    )
                    await session.execute(prod_stmt)

                    link_stmt = (
                        pg_insert(TiktokVideoProduct)
                        .values(
                            user_id=user.id,
                            video_id=vid_id,
                            product_id=pid,
                        )
                        .on_conflict_do_nothing(index_elements=["user_id", "video_id", "product_id"])
                    )
                    await session.execute(link_stmt)

            # Update channel metadata
            has_valid_user_info = bool(
                user_info
                and (
                    _str_id(user_info.get("id"))
                    or str(user_info.get("uniqueId") or "").strip()
                    or str(user_info.get("nickname") or "").strip()
                )
            )
            if not has_valid_user_info and not sec_uid and not first_video_id:
                final_crawl_status = "FAILED"
                final_crawl_error = (
                    f"Không tìm thấy kênh TikTok @{channel.handle} hoặc kênh chưa có video công khai."
                )
            else:
                final_crawl_status = "COMPLETED"
                final_crawl_error = ""

            db_ch = await session.get(TiktokChannel, channel.id)
            if db_ch is not None:
                if sec_uid:
                    db_ch.sec_uid = sec_uid
                if user_info.get("nickname") or (first_video_detail and first_video_detail.get("nickname")):
                    nick = str(user_info.get("nickname") or (first_video_detail or {}).get("nickname") or "").strip()
                    if nick:
                        db_ch.nickname = nick
                        if not db_ch.display_name:
                            db_ch.display_name = nick
                uid_str = _str_id(user_info.get("id") or (first_video_detail or {}).get("user_id"))
                if uid_str:
                    db_ch.tiktok_user_id = uid_str
                avatar = str(
                    user_info.get("avatarLarger")
                    or user_info.get("avatarMedium")
                    or (first_video_detail or {}).get("avatar_url")
                    or ""
                ).strip()
                if avatar:
                    db_ch.avatar_url = avatar
                if user_info.get("followerCount") is not None:
                    db_ch.follower_count = _safe_int(user_info.get("followerCount"), db_ch.follower_count)
                if user_info.get("heartCount") is not None:
                    db_ch.heart_count = _safe_int(user_info.get("heartCount"), db_ch.heart_count)
                if user_info.get("videoCount") is not None:
                    db_ch.profile_video_count = _safe_int(user_info.get("videoCount"), db_ch.profile_video_count)
                db_ch.crawl_status = final_crawl_status
                db_ch.crawl_error = final_crawl_error
                db_ch.last_crawl_count = len(filtered_items)
                db_ch.last_new_videos = new_videos
                db_ch.last_updated_videos = updated_videos
                db_ch.last_crawled_at = now
                db_ch.updated_at = now
                await session.flush()

        await session.commit()

        return CrawlChannelSummary(
            channel_id=str(channel.id),
            handle=channel.handle,
            sec_uid=sec_uid,
            requests_made=requests_made,
            total_fetched=len(filtered_items),
            new_videos=new_videos,
            updated_videos=updated_videos,
            products_found=len(product_ids_seen),
            crawl_status=final_crawl_status,
            crawl_error=final_crawl_error,
            crawled_video_ids=[_str_id(it["video_id"]) for it in filtered_items if _str_id(it.get("video_id"))],
            set_cookies=collected_set_cookies,
            cookies=merged_cookies,
        )


_crawler_singleton: TiktokCrawlerService | None = None


def get_tiktok_crawler() -> TiktokCrawlerService:
    global _crawler_singleton
    if _crawler_singleton is None:
        _crawler_singleton = TiktokCrawlerService()
    return _crawler_singleton
