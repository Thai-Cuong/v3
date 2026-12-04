"""ShopeeGateway timeline, post deletion, and full account sync (`ShopeeGateway` facade)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlencode

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.parsers import as_dict, safe_int
from app.models.auth import User
from app.models.shopee import ShopeeAccount
from app.services.shopee.gateway_analytics import ShopeeAnalyticsGateway
from app.services.shopee.gateway_profile import (
    PAYMENT_STATUS_MAP,
    VALID_NOTIF_CATEGORIES,
    as_list,
    resolve_default_signer_client,
)
from app.services.shopee.gateway_profile import (
    range_timestamps_gmt7 as _range_timestamps_gmt7,
)
from app.services.shopee.headers import HeaderGroup

__all__ = [
    "PAYMENT_STATUS_MAP",
    "VALID_NOTIF_CATEGORIES",
    "ShopeeGateway",
    "_range_timestamps_gmt7",
    "get_shopee_gateway",
    "resolve_default_signer_client",
]


class ShopeeGateway(ShopeeAnalyticsGateway):
    """Unified Shopee Mobile API gateway composing profile, analytics, notifications, timeline, and sync."""

    async def list_account_videos(
        self,
        session: AsyncSession,
        user: User,
        account: ShopeeAccount,
        *,
        limit: int = 50,
        page_context: str = "",
        target_machine_id: str | None = None,
    ) -> dict[str, Any]:
        """video_view_tracking/01: GET sv.shopee.vn/api/v2/timeline/me (Signed Mobile)."""
        params: dict[str, Any] = {
            "request_user_id": account.spc_u,
            "limit": min(max(limit, 1), 50),
            "need_product_v2": "true",
        }
        if page_context:
            params["page_context"] = page_context
        url = f"https://sv.shopee.vn/api/v2/timeline/me?{urlencode(params)}"
        resp, data = await self._request_for_account(
            session,
            user,
            account,
            method="GET",
            url=url,
            action="shopee.video.timeline_me",
            header_group=HeaderGroup.SIGNED_MOBILE,
            target_machine_id=target_machine_id,
        )
        inner = as_dict(data.get("data"))
        raw_list = as_list(inner.get("list"))
        videos: list[dict[str, Any]] = []
        total_views = 0
        total_likes = 0
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            meta = as_dict(item.get("meta"))
            content = as_dict(item.get("content"))
            video = as_dict(content.get("video"))
            counts = as_dict(meta.get("count_info"))
            products = as_list(item.get("products"))

            views = safe_int(counts.get("views"), 0)
            likes = safe_int(counts.get("likes"), 0)
            comments = safe_int(counts.get("comment_Total") or counts.get("comments"), 0)
            shares = safe_int(counts.get("shares"), 0)
            raw_ts = safe_int(
                meta.get("create_time") or meta.get("ptime") or meta.get("ctime"),
                0,
            )
            create_time = raw_ts // 1000 if raw_ts >= 10_000_000_000 else raw_ts
            total_views += views
            total_likes += likes

            post_id = str(meta.get("post_id") or "")
            if not post_id:
                continue
            cover_url = str(
                video.get("cover")
                or video.get("cover_url")
                or video.get("watermark_cover_url")
                or content.get("cover")
                or content.get("cover_url")
                or ""
            ).strip()
            videos.append(
                {
                    "post_id": post_id,
                    "video_id": str(video.get("video_id") or meta.get("video_id") or ""),
                    "caption": str(content.get("caption") or ""),
                    "cover_url": cover_url,
                    "video_url": str(video.get("url") or ""),
                    "create_time": create_time,
                    "posted_at": datetime.fromtimestamp(create_time, tz=UTC) if create_time > 0 else None,
                    "views": views,
                    "likes": likes,
                    "comments": comments,
                    "shares": shares,
                    "products_count": len(products),
                    "products_json": products,
                }
            )

        return {
            "ok": resp.status_code == 200 and data.get("code") == 0,
            "has_more": bool(inner.get("has_more")),
            "page_context": str(inner.get("page_context") or ""),
            "videos": videos,
            "total_views": total_views,
            "total_likes": total_likes,
        }

    async def delete_account_video(
        self,
        session: AsyncSession,
        user: User,
        account: ShopeeAccount,
        *,
        post_id: str,
        target_machine_id: str | None = None,
    ) -> dict[str, Any]:
        """DELETE sv.shopee.vn/api/v2/biz/post?post_id=... (Signed Mobile)."""
        url = f"https://sv.shopee.vn/api/v2/biz/post?post_id={quote(post_id, safe='')}"
        resp, data = await self._request_for_account(
            session,
            user,
            account,
            method="DELETE",
            url=url,
            action="shopee.video.delete_post",
            header_group=HeaderGroup.SIGNED_MOBILE,
            target_machine_id=target_machine_id,
        )
        ok = resp.status_code == 200 and data.get("code") in (0, None)
        return {
            "ok": ok,
            "post_id": post_id,
            "status_code": resp.status_code,
            "error": "" if ok else str(data.get("msg") or f"HTTP {resp.status_code}"),
        }

    async def sync_account(
        self,
        session: AsyncSession,
        user: User,
        account: ShopeeAccount,
        *,
        perf_range: str = "7d",
        target_machine_id: str | None = None,
    ) -> dict[str, Any]:
        """Full account sync: auth/01+03, commission/03+04, livestream/03, notification/01, timeline/me."""
        live = await self.check_live(session, user, account, target_machine_id=target_machine_id)
        if live.get("cookie_status") != "LIVE":
            return {"live": live, "synced": False}

        resp_aff, data_aff = await self._request_for_account(
            session,
            user,
            account,
            method="GET",
            url="https://affiliate.shopee.vn/api/v3/user/profile",
            action="shopee.commission.user_profile",
            header_group=HeaderGroup.UNSIGNED_MOBILE,
            target_machine_id=target_machine_id,
        )
        aff_inner = as_dict(data_aff.get("data")) if resp_aff.status_code == 200 else {}

        perf = await self.get_performance(
            session,
            user,
            account,
            perf_range=perf_range,
            max_pages=10,
            target_machine_id=target_machine_id,
        )

        resp_live, data_live = await self._request_for_account(
            session,
            user,
            account,
            method="GET",
            url="https://live.shopee.vn/api/v1/session",
            action="shopee.livestream.check_permission",
            header_group=HeaderGroup.SIGNED_MOBILE,
            target_machine_id=target_machine_id,
        )
        can_live = resp_live.status_code == 200 and data_live.get("err_code") == 0
        live_perm_msg = str(data_live.get("err_msg") or "")

        resp_notif, data_notif = await self._request_for_account(
            session,
            user,
            account,
            method="POST",
            url="https://mall.shopee.vn/api/v4/notification/get_unread_count",
            action="shopee.notification.unread_count",
            header_group=HeaderGroup.UNSIGNED_MOBILE,
            body_json={"action_category_list": list(VALID_NOTIF_CATEGORIES)},
            target_machine_id=target_machine_id,
        )
        unread_total = 0
        if resp_notif.status_code == 200 and isinstance(data_notif.get("data"), dict):
            for entry in data_notif["data"].get("unread_count_list") or []:
                if isinstance(entry, dict):
                    unread_total += safe_int(entry.get("unread_count"), 0)

        timeline = await self.list_account_videos(
            session,
            user,
            account,
            limit=50,
            target_machine_id=target_machine_id,
        )

        pay_code = safe_int(aff_inner.get("payment_setting_status"), -1)
        tax_code = safe_int(aff_inner.get("payment_setting_tax_status"), -1)
        frozen_reason = str(aff_inner.get("frozen_reason") or "")
        affiliate_id = str(aff_inner.get("affiliate_id") or account.affiliate_id or "")

        return {
            "synced": True,
            "live": live,
            "affiliate_id": affiliate_id,
            "affiliate_frozen_reason": frozen_reason,
            "payment_status": PAYMENT_STATUS_MAP.get(pay_code, "UNKNOWN"),
            "tax_status": PAYMENT_STATUS_MAP.get(tax_code, "UNKNOWN"),
            "can_live": can_live,
            "live_permission_msg": live_perm_msg,
            "perf": perf,
            "unread_notifications": unread_total,
            "timeline": timeline,
        }


_default_gateway: ShopeeGateway | None = None


def get_shopee_gateway() -> ShopeeGateway:
    global _default_gateway
    if _default_gateway is None:
        _default_gateway = ShopeeGateway()
    return _default_gateway
