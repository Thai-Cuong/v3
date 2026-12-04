"""TikTok Crawler Service adhering to api_docs_hub/tiktok/01..04, 4 Set-Cookies, 302 Location, and QuotaGuard."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.parsers import as_dict
from app.models.auth import User
from app.models.tiktok import TiktokChannel
from app.services.tiktok.crawl_persistence import persist_crawled_channel_results
from app.services.tiktok.crawler_http import TiktokCrawlerHttpClient
from app.services.tiktok.parser import (
    CURL_UA,
    DESKTOP_UA,
    XBogusGenerator,
    clean_ec_play_url,
    extract_ec_signed_play_url,
    extract_minimal_session_cookie,
    format_cookie_header,
    is_valid_tiktok_handle,
    mask_cookie_preview,
    normalize_tiktok_handle,
    parse_set_cookies,
    safe_int,
    str_id,
)
from app.services.tiktok.product_extractor import (
    MAX_PRODUCT_IMAGES,
    PLACEHOLDER_SHOP_ICON_SUBSTR,
    TIKTOK_OEC_IMAGE_PREFIX,
    TIKTOK_OEC_IMAGE_SUFFIX,
    _extract_images,
    unpack_ec_products,
)
from app.services.tiktok.product_extractor import (
    normalize_product_image_url as _normalize_product_image_url,
)

__all__ = [
    "CURL_UA",
    "DESKTOP_UA",
    "MAX_PRODUCT_IMAGES",
    "PLACEHOLDER_SHOP_ICON_SUBSTR",
    "TIKTOK_OEC_IMAGE_PREFIX",
    "TIKTOK_OEC_IMAGE_SUFFIX",
    "CrawlChannelSummary",
    "TiktokCrawlerService",
    "XBogusGenerator",
    "_extract_images",
    "_normalize_product_image_url",
    "clean_ec_play_url",
    "extract_ec_signed_play_url",
    "extract_minimal_session_cookie",
    "format_cookie_header",
    "get_tiktok_crawler",
    "is_valid_tiktok_handle",
    "mask_cookie_preview",
    "normalize_tiktok_handle",
    "parse_set_cookies",
    "unpack_ec_products",
]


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


class TiktokCrawlerService(TiktokCrawlerHttpClient):
    """TikTok crawler orchestrating steps 01 -> 02 -> 03 and PG upsert (zero MP4 bytes on VPS)."""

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

        user_info = as_dict(embed.get("user_info"))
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
                for it in page.get("items") or []:
                    vid = str_id(it.get("video_id"))
                    if vid and vid not in seen_video_ids:
                        seen_video_ids.add(vid)
                        fetched_items.append(it)
                if not page.get("has_more") or not page.get("next_cursor_ms") or len(fetched_items) >= max_videos:
                    break
                cursor_ms = int(page["next_cursor_ms"])
        elif first_video_detail and first_video_detail.get("video_id"):
            fetched_items.append(
                {
                    "video_id": str_id(first_video_detail["video_id"]),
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

        filtered_items: list[dict[str, Any]] = []
        for it in fetched_items:
            views = safe_int(it.get("views"), 0)
            products = it.get("products") or []
            if min_views_effective > 0 and views < min_views_effective:
                continue
            if only_with_products_effective and not products:
                continue
            filtered_items.append(it)

        new_videos, updated_videos, products_found, final_status, final_error = await persist_crawled_channel_results(
            session,
            user_id=user.id,
            channel=channel,
            filtered_items=filtered_items,
            user_info=user_info,
            first_video_detail=first_video_detail,
            sec_uid=sec_uid,
            first_video_id=first_video_id,
            tt_chain_token=tt_chain_token,
            merged_cookies=merged_cookies,
        )

        return CrawlChannelSummary(
            channel_id=str(channel.id),
            handle=channel.handle,
            sec_uid=sec_uid,
            requests_made=requests_made,
            total_fetched=len(filtered_items),
            new_videos=new_videos,
            updated_videos=updated_videos,
            products_found=products_found,
            crawl_status=final_status,
            crawl_error=final_error,
            crawled_video_ids=[str_id(it["video_id"]) for it in filtered_items if str_id(it.get("video_id"))],
            set_cookies=collected_set_cookies,
            cookies=merged_cookies,
        )


_crawler_singleton: TiktokCrawlerService | None = None


def get_tiktok_crawler() -> TiktokCrawlerService:
    global _crawler_singleton
    if _crawler_singleton is None:
        _crawler_singleton = TiktokCrawlerService()
    return _crawler_singleton
