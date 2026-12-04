"""TikTok HTTP / Egress fetch steps (01..04) with QuotaGuard reserve & refund."""

from __future__ import annotations

import json
import time
import urllib.parse
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.parsers import as_dict
from app.core.quota import QuotaGuard, quota_guard
from app.models.auth import User
from app.services.infra.egress_client import (
    EgressClient,
    EgressInternalError,
    EgressResponse,
    ProxySSRFError,
)
from app.services.tiktok.parser import (
    CURL_UA,
    DESKTOP_UA,
    FRONTITY_RE,
    UNIVERSAL_RE,
    XBogusGenerator,
    clean_ec_play_url,
    extract_ec_signed_play_url,
    extract_minimal_session_cookie,
    normalize_tiktok_handle,
    parse_set_cookies,
    safe_int,
    str_id,
)
from app.services.tiktok.product_extractor import unpack_ec_products


def _as_list(val: Any) -> list[Any]:
    return val if isinstance(val, list) else []


class TiktokCrawlerHttpClient:
    """Low-level TikTok steps 01-04 over PC-tunnel EgressClient + QuotaGuard."""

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
        _ = (egress_mode, proxy_url)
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
        match = FRONTITY_RE.search(text_body)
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
        video_ids = [str_id(v.get("id")) for v in vlist if isinstance(v, dict) and str_id(v.get("id"))]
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
        match = UNIVERSAL_RE.search(resp.text())
        if not match:
            return {
                "http_status": resp.status_code,
                "video_id": str_id(video_id),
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
        author = as_dict(item.get("author"))
        vid = as_dict(item.get("video"))
        stats = as_dict(item.get("stats"))
        return {
            "http_status": resp.status_code,
            "video_id": str_id(item.get("id") or video_id),
            "sec_uid": str(author.get("secUid") or "").strip(),
            "user_id": str_id(author.get("id")),
            "nickname": str(author.get("nickname") or "").strip(),
            "avatar_url": str(author.get("avatarLarger") or author.get("avatarMedium") or "").strip(),
            "desc": str(item.get("desc") or "").strip(),
            "duration_sec": safe_int(vid.get("duration"), 0),
            "cover_url": str(vid.get("cover") or vid.get("originCover") or "").strip(),
            "create_time": safe_int(item.get("createTime"), 0),
            "views": safe_int(stats.get("playCount"), 0),
            "likes": safe_int(stats.get("diggCount"), 0),
            "comments": safe_int(stats.get("commentCount"), 0),
            "shares": safe_int(stats.get("shareCount"), 0),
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
            "verifyFp": "verify_m3r5x2a1_9f8b7c6d_5e4f3a2b_1c0d_9e8f7a6b5c4d",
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
            vid_id = str_id(it.get("id"))
            if not vid_id:
                continue
            stats = as_dict(it.get("stats"))
            vid_obj = as_dict(it.get("video"))
            create_ts = safe_int(it.get("createTime"), 0)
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
                    "duration_sec": safe_int(vid_obj.get("duration"), 0),
                    "cover_url": str(vid_obj.get("cover") or vid_obj.get("originCover") or "").strip(),
                    "play_url": play_addr,
                    "play_api_url": signed_play if "/aweme/v1/play/" in signed_play else "",
                    "views": safe_int(stats.get("playCount"), 0),
                    "likes": safe_int(stats.get("diggCount"), 0),
                    "comments": safe_int(stats.get("commentCount"), 0),
                    "shares": safe_int(stats.get("shareCount"), 0),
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
