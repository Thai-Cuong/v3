"""ShopeeGateway analytics, MCN reply, and notification operations."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from urllib.parse import urlencode

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.parsers import as_dict, safe_float, safe_int
from app.models.auth import User
from app.models.shopee import ShopeeAccount
from app.services.shopee.gateway_profile import (
    VALID_NOTIF_CATEGORIES,
    VN_TZ,
    ShopeeGatewayBase,
    as_list,
    decode_maybe_base64,
    range_timestamps_gmt7,
)
from app.services.shopee.headers import HeaderGroup


class ShopeeAnalyticsGateway(ShopeeGatewayBase):
    """Adds commission performance, MCN reply, and notification APIs onto `ShopeeGatewayBase`."""

    async def get_performance(
        self,
        session: AsyncSession,
        user: User,
        account: ShopeeAccount,
        *,
        perf_range: str = "7d",
        max_pages: int = 10,
        target_machine_id: str | None = None,
    ) -> dict[str, Any]:
        """commission/04: report/list (paginated up to 10 pages) + click_report/list (Unsigned Mobile)."""
        start_ts, end_ts = range_timestamps_gmt7(perf_range)

        orders = 0
        gmv_vnd = 0.0
        est_comm_vnd = 0.0
        net_comm_vnd = 0.0
        latest_data_ts = 0

        for page_num in range(1, max_pages + 1):
            qs = urlencode(
                {
                    "page_size": 20,
                    "page_num": page_num,
                    "purchase_time_s": start_ts,
                    "purchase_time_e": end_ts,
                    "version": 1,
                }
            )
            resp, data = await self._request_for_account(
                session,
                user,
                account,
                method="GET",
                url=f"https://affiliate.shopee.vn/api/v3/report/list?{qs}",
                action="shopee.commission.report_list",
                header_group=HeaderGroup.UNSIGNED_MOBILE,
                target_machine_id=target_machine_id,
            )
            if resp.status_code != 200 or data.get("code") != 0:
                break
            inner = as_dict(data.get("data"))
            items = as_list(inner.get("list"))
            total_count = safe_int(inner.get("total_count"), 0)
            if page_num == 1 and total_count > 0:
                orders = total_count
            if not items:
                break
            for item in items:
                if not isinstance(item, dict):
                    continue
                if total_count == 0:
                    orders += 1
                item_ts = safe_int(item.get("purchase_time") or item.get("checkout_time") or item.get("complete_time"), 0)
                if item_ts > latest_data_ts:
                    latest_data_ts = item_ts
                gmv_vnd += safe_float(item.get("purchase_value"), 0.0) / 100_000.0
                est_comm_vnd += safe_float(item.get("estimated_total_commission"), 0.0) / 100_000.0
                net_comm_vnd += safe_float(item.get("net_commission"), 0.0) / 100_000.0
            if len(items) < 20:
                break

        click_qs = urlencode({"click_time_s": start_ts, "click_time_e": end_ts})
        resp_c, data_c = await self._request_for_account(
            session,
            user,
            account,
            method="GET",
            url=f"https://affiliate.shopee.vn/api/v1/click_report/list?{click_qs}",
            action="shopee.commission.click_report",
            header_group=HeaderGroup.UNSIGNED_MOBILE,
            target_machine_id=target_machine_id,
        )
        clicks = 0
        if resp_c.status_code == 200 and data_c.get("code") == 0:
            c_inner = as_dict(data_c.get("data"))
            clicks = safe_int(c_inner.get("total_count") or c_inner.get("totalClicks") or c_inner.get("total_clicks"), 0)
            c_list = as_list(c_inner.get("list"))
            if clicks == 0 and c_list:
                clicks = sum(
                    safe_int(row.get("clicks") or row.get("click_count") or row.get("count"), 1)
                    for row in c_list
                    if isinstance(row, dict)
                )
            for row in c_list:
                if not isinstance(row, dict):
                    continue
                c_ts = safe_int(row.get("click_time") or row.get("timestamp") or row.get("time"), 0)
                if c_ts > latest_data_ts:
                    latest_data_ts = c_ts

        latest_data_date = ""
        if latest_data_ts > 0:
            latest_data_date = datetime.fromtimestamp(latest_data_ts, tz=VN_TZ).strftime("%Y-%m-%d")

        return {
            "range": perf_range,
            "orders": orders,
            "clicks": clicks,
            "gmv": round(gmv_vnd, 2),
            "est_commission": round(est_comm_vnd, 2),
            "net_commission": round(net_comm_vnd, 2),
            "latest_data_date": latest_data_date,
        }

    async def mcn_reply(
        self,
        session: AsyncSession,
        user: User,
        account: ShopeeAccount,
        *,
        mcn_id: str,
        request_id: str,
        request_type: str,
        is_accept: bool,
        target_machine_id: str | None = None,
    ) -> dict[str, Any]:
        """POST affiliate.shopee.vn/api/v3/gql/?q=mcnKOLReplyToMCNRequest (Unsigned Mobile)."""
        clean_mcn = mcn_id.strip()
        clean_req = request_id.strip()
        if not clean_mcn.isdigit() or not clean_req.isdigit():
            raise AppError(
                status_code=422,
                code=ErrorCode.VALIDATION_ERROR,
                message="mcn_id và request_id bắt buộc là chuỗi chữ số nguyên hợp lệ.",
            )
        body = {
            "operationName": "mcnKOLReplyToMCNRequest",
            "query": (
                "mutation mcnKOLReplyToMCNRequest($mcnId: Long, $requestId: Long, "
                "$requestType: RequestType, $isAccept: Boolean) { "
                "mcnKOLReplyToMCNRequest(mcnId: $mcnId, requestId: $requestId, "
                "requestType: $requestType, isAccept: $isAccept) { isSuccess } }"
            ),
            "variables": {
                "mcnId": int(clean_mcn),
                "requestId": int(clean_req),
                "requestType": request_type,
                "isAccept": is_accept,
            },
        }
        resp, data = await self._request_for_account(
            session,
            user,
            account,
            method="POST",
            url="https://affiliate.shopee.vn/api/v3/gql/?q=mcnKOLReplyToMCNRequest",
            action="shopee.affiliate.mcn_reply",
            header_group=HeaderGroup.UNSIGNED_MOBILE,
            body_json=body,
            target_machine_id=target_machine_id,
        )
        root = as_dict(data.get("data"))
        reply_obj = as_dict(root.get("mcnKOLReplyToMCNRequest"))
        has_gql_errors = bool(data.get("errors"))
        return {
            "ok": resp.status_code == 200 and not has_gql_errors and bool(reply_obj.get("isSuccess", False)),
            "status_code": resp.status_code,
            "data": data,
        }

    async def get_notifications(
        self,
        session: AsyncSession,
        user: User,
        account: ShopeeAccount,
        *,
        limit: int = 10,
        target_machine_id: str | None = None,
    ) -> dict[str, Any]:
        """notification/01 (get_unread_count) + notification/02 (get_action_id_list + get_action_content_list)."""
        resp_u, data_u = await self._request_for_account(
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
        active_cats: list[int] = []
        total_unread = 0
        if resp_u.status_code == 200 and isinstance(data_u.get("data"), dict):
            for entry in data_u["data"].get("unread_count_list") or []:
                if not isinstance(entry, dict):
                    continue
                cnt = safe_int(entry.get("unread_count"), 0)
                cat = safe_int(entry.get("action_cate") or entry.get("action_category"), 0)
                total_unread += cnt
                if cnt > 0 and cat > 0:
                    active_cats.append(cat)

        if not active_cats:
            active_cats = [1]

        action_ids: list[int] = []
        unread_map: dict[int, bool] = {}
        for cat in active_cats[:3]:
            resp_ids, data_ids = await self._request_for_account(
                session,
                user,
                account,
                method="POST",
                url="https://mall.shopee.vn/api/v4/notification/get_action_id_list",
                action="shopee.notification.action_id_list",
                header_group=HeaderGroup.UNSIGNED_MOBILE,
                body_json={"action_cate": cat, "limit": limit, "offset": 0, "last_action_id": 0},
                target_machine_id=target_machine_id,
            )
            if resp_ids.status_code == 200 and isinstance(data_ids.get("data"), dict):
                for item in data_ids["data"].get("simple_action_list") or []:
                    if not isinstance(item, dict):
                        continue
                    aid = safe_int(item.get("action_id"), 0)
                    if aid > 0 and aid not in unread_map:
                        unread_map[aid] = bool(item.get("is_unread"))
                        action_ids.append(aid)

        items_out: list[dict[str, Any]] = []
        if action_ids:
            resp_c, data_c = await self._request_for_account(
                session,
                user,
                account,
                method="POST",
                url="https://mall.shopee.vn/api/v4/notification/get_action_content_list",
                action="shopee.notification.action_content_list",
                header_group=HeaderGroup.UNSIGNED_MOBILE,
                body_json={"actionid_list": action_ids},
                target_machine_id=target_machine_id,
            )
            if resp_c.status_code == 200 and isinstance(data_c.get("data"), dict):
                for raw_item in data_c["data"].get("action_content_list") or []:
                    if not isinstance(raw_item, dict):
                        continue
                    aid = safe_int(raw_item.get("action_id"), 0)
                    items_out.append(
                        {
                            "action_id": str(aid),
                            "action_cate": safe_int(raw_item.get("action_cate"), 0),
                            "action_type": safe_int(raw_item.get("action_type"), 0),
                            "title": decode_maybe_base64(str(raw_item.get("title") or "")),
                            "content": decode_maybe_base64(str(raw_item.get("content") or "")),
                            "images": [str(x) for x in (raw_item.get("images") or [])],
                            "createtime": safe_int(raw_item.get("createtime"), 0),
                            "is_unread": unread_map.get(aid, False),
                            "url": str(raw_item.get("action_redirect_url") or raw_item.get("apprl") or ""),
                        }
                    )

        return {"unread_count": total_unread, "items": items_out}

    async def mark_notifications_read(
        self,
        session: AsyncSession,
        user: User,
        account: ShopeeAccount,
        *,
        action_ids: list[str] | None = None,
        category_data: list[dict[str, Any]] | None = None,
        target_machine_id: str | None = None,
    ) -> dict[str, Any]:
        """notification/03: mark_action_list_as_read, mark_action_cate_list_as_read, or 3-step 1-click mark-all."""
        if action_ids:
            clean_ids: list[int] = []
            for aid in action_ids:
                s = str(aid).strip()
                if not s.isdigit():
                    raise AppError(
                        status_code=422,
                        code=ErrorCode.VALIDATION_ERROR,
                        message=f"action_id '{aid}' không phải chuỗi số nguyên hợp lệ.",
                    )
                clean_ids.append(int(s))
            resp, data = await self._request_for_account(
                session,
                user,
                account,
                method="POST",
                url="https://mall.shopee.vn/api/v4/notification/mark_action_list_as_read",
                action="shopee.notification.mark_list_read",
                header_group=HeaderGroup.UNSIGNED_MOBILE,
                body_json={"action_id_list": clean_ids},
                target_machine_id=target_machine_id,
            )
            return {
                "ok": resp.status_code == 200 and data.get("error") in (None, 0),
                "marked_ids": [str(x) for x in clean_ids],
                "all_read": False,
            }

        payload_list: list[dict[str, int]] = []
        is_mark_all = False

        if category_data:
            for item in category_data:
                if not isinstance(item, dict) or "action_category" not in item or "last_action_id" not in item:
                    raise AppError(
                        status_code=422,
                        code=ErrorCode.VALIDATION_ERROR,
                        message="Mỗi phần tử category_data bắt buộc có 'action_category' và 'last_action_id'.",
                    )
                try:
                    cat_int = int(str(item["action_category"]).strip())
                    last_id_int = int(str(item["last_action_id"]).strip())
                except (TypeError, ValueError) as exc:
                    raise AppError(
                        status_code=422,
                        code=ErrorCode.VALIDATION_ERROR,
                        message="action_category và last_action_id phải là số nguyên hợp lệ.",
                    ) from exc
                payload_list.append({"action_category": cat_int, "last_action_id": last_id_int})
        else:
            is_mark_all = True
            resp_u, data_u = await self._request_for_account(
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
            unread_cats: list[int] = []
            if resp_u.status_code == 200:
                u_inner = as_dict(data_u.get("data"))
                for entry in as_list(u_inner.get("unread_count_list")):
                    if not isinstance(entry, dict):
                        continue
                    cnt = safe_int(entry.get("unread_count"), 0)
                    cat = safe_int(entry.get("action_cate") or entry.get("action_category"), 0)
                    if cnt > 0 and cat > 0 and cat not in unread_cats:
                        unread_cats.append(cat)

            if not unread_cats:
                return {"ok": True, "marked_categories": 0, "marked_category_ids": [], "all_read": True}

            for cat in unread_cats:
                resp_id, data_id = await self._request_for_account(
                    session,
                    user,
                    account,
                    method="POST",
                    url="https://mall.shopee.vn/api/v4/notification/get_action_id_list",
                    action="shopee.notification.action_id_list",
                    header_group=HeaderGroup.UNSIGNED_MOBILE,
                    body_json={"action_cate": cat, "limit": 1, "offset": 0, "last_action_id": 0},
                    target_machine_id=target_machine_id,
                )
                if resp_id.status_code == 200:
                    id_inner = as_dict(data_id.get("data"))
                    slist = as_list(id_inner.get("simple_action_list"))
                    if slist and isinstance(slist[0], dict):
                        latest_aid = safe_int(slist[0].get("action_id"), 0)
                        if latest_aid > 0:
                            payload_list.append({"action_category": cat, "last_action_id": latest_aid})

            if not payload_list:
                return {"ok": True, "marked_categories": 0, "marked_category_ids": [], "all_read": True}

        resp, data = await self._request_for_account(
            session,
            user,
            account,
            method="POST",
            url="https://mall.shopee.vn/api/v4/notification/mark_action_cate_list_as_read",
            action="shopee.notification.mark_cate_read",
            header_group=HeaderGroup.UNSIGNED_MOBILE,
            body_json={"action_category_data_list": payload_list, "platform_type": 1},
            target_machine_id=target_machine_id,
        )
        return {
            "ok": resp.status_code == 200 and data.get("error") in (None, 0),
            "marked_categories": len(payload_list),
            "marked_category_ids": [item["action_category"] for item in payload_list],
            "all_read": is_mark_all,
        }
