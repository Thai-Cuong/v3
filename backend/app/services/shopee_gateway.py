"""ShopeeGateway: unified Shopee API gateway with 4 Header Groups, QuotaGuard Reserve & Refund, and api_docs_hub methods."""

from __future__ import annotations

import base64
import importlib
import json
import time
import uuid
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, Literal, Protocol, cast, runtime_checkable
from urllib.parse import quote, urlencode

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.quota import QuotaGuard, quota_guard
from app.core.security import decrypt_secret
from app.models.auth import User
from app.models.shopee import ShopeeAccount
from app.services.egress_client import (
    EgressClient,
    EgressInternalError,
    EgressResponse,
    ProxySSRFError,
)
from app.services.shopee_headers import (
    DEFAULT_DEVICE_SDK,
    DeviceInfo,
    HeaderGroup,
    build_shopee_headers,
    classify_header_group,
    get_header_group_policy,
)

VALID_NOTIF_CATEGORIES: tuple[int, ...] = (
    1, 2, 3, 4, 5, 6, 7, 8, 10, 11, 13, 15, 17, 18, 19, 20, 21, 22, 23, 24, 32, 33
)

PAYMENT_STATUS_MAP: dict[int, str] = {
    0: "UNSUBMITTED",
    1: "PENDING",
    2: "APPROVED",
    3: "REJECTED",
}


class SignerInternalError(EgressInternalError):
    """Raised when signer-pool fails internally before egress (eligible for QuotaGuard.refund)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code=ErrorCode.INTERNAL_ERROR, status_code=503)


@runtime_checkable
class SignerClientProtocol(Protocol):
    async def sign_request(
        self,
        *,
        profile_name: str,
        url: str,
        body_b64: str = "",
    ) -> dict[str, Any]: ...

    async def provision_profile(
        self,
        *,
        profile_name: str,
        seed_id: int | str,
        hw_key: str = "auto",
        spc_f: str = "",
    ) -> dict[str, Any]: ...


def resolve_default_signer_client() -> SignerClientProtocol | None:
    try:
        mod = importlib.import_module("app.services.signer_client")
        getter = getattr(mod, "get_signer_client", None)
        if callable(getter):
            client = getter()
            if client is not None and isinstance(client, SignerClientProtocol):
                return client
    except ImportError:
        return None
    return None


def _decode_maybe_base64(value: str) -> str:
    raw = value.strip()
    if not raw:
        return ""
    try:
        decoded = base64.b64decode(raw, validate=True).decode("utf-8")
        if decoded:
            return decoded
    except Exception:
        pass
    return raw


def _mask_contact(value: str) -> str:
    s = value.strip()
    if not s:
        return ""
    if "@" in s:
        local, dom = s.split("@", 1)
        return f"{local[:3]}***@{dom}" if len(local) > 3 else f"{local[:1]}***@{dom}"
    if len(s) <= 4:
        return "****"
    return f"{s[:3]}****{s[-3:]}"


def _safe_int(val: Any, default: int = 0) -> int:
    if val is None or val == "" or isinstance(val, bool):
        return default
    if isinstance(val, int):
        return val
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return default
        try:
            return int(s)
        except ValueError:
            try:
                return int(float(s))
            except ValueError:
                return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        if val is None or val == "":
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


def _as_dict(val: Any) -> dict[str, Any]:
    return val if isinstance(val, dict) else {}


def _as_list(val: Any) -> list[Any]:
    return val if isinstance(val, list) else []


def _decrypt_account_secrets(account: ShopeeAccount) -> tuple[str, str]:
    cookie_str = ""
    if account.cookie_whitelist_enc:
        cookie_str = decrypt_secret(account.cookie_whitelist_enc)
    elif account.cookie_raw_enc:
        cookie_str = decrypt_secret(account.cookie_raw_enc)
    proxy_url = decrypt_secret(account.proxy_url_enc) if account.proxy_url_enc else ""
    return cookie_str, proxy_url


_VN_TZ = timezone(timedelta(hours=7))


def _range_timestamps_gmt7(perf_range: str, now_ts: int | None = None) -> tuple[int, int]:
    """Compute exact GMT+7 (Asia/Ho_Chi_Minh) calendar window `(start_ts, end_ts)`.

    Shopee Affiliate settles conversions with a 24-48h lag, so `2d` spans D-2 00:00 -> now
    to capture both yesterday and the day before yesterday cleanly.
    """
    cur_ts = int(time.time()) if now_ts is None else int(now_ts)
    now_vn = datetime.fromtimestamp(cur_ts, tz=_VN_TZ)
    today_start = now_vn.replace(hour=0, minute=0, second=0, microsecond=0)
    if perf_range == "yesterday":
        y_start = today_start - timedelta(days=1)
        y_end = today_start - timedelta(seconds=1)
        return int(y_start.timestamp()), int(y_end.timestamp())
    if perf_range == "2d":
        start_dt = today_start - timedelta(days=2)
        return int(start_dt.timestamp()), cur_ts
    if perf_range == "7d":
        start_dt = today_start - timedelta(days=6)
        return int(start_dt.timestamp()), cur_ts
    # Default 30d
    start_dt = today_start - timedelta(days=29)
    return int(start_dt.timestamp()), cur_ts


def _range_to_seconds(perf_range: str) -> int:
    start_ts, end_ts = _range_timestamps_gmt7(perf_range)
    return max(86400, end_ts - start_ts)


class ShopeeGateway:
    """Executes Shopee Mobile API calls with strict 4-group header policy and atomic QuotaGuard Reserve & Refund."""

    def __init__(
        self,
        *,
        egress_client: EgressClient | None = None,
        signer_client: SignerClientProtocol | None = None,
        quota_service: QuotaGuard | None = None,
    ) -> None:
        self._egress = egress_client or EgressClient()
        self._signer = signer_client
        self._quota = quota_service or quota_guard

    def _get_signer(self) -> SignerClientProtocol | None:
        if self._signer is not None:
            return self._signer
        return resolve_default_signer_client()

    async def request(
        self,
        session: AsyncSession,
        user: User,
        *,
        method: str,
        url: str,
        action: str,
        cookie_str: str,
        egress_mode: Literal["pc_tunnel", "proxy"] = "pc_tunnel",
        proxy_url: str | None = None,
        account_id: uuid.UUID | None = None,
        device_profile_name: str = "",
        device_info: DeviceInfo | None = None,
        header_group: HeaderGroup | None = None,
        body_json: dict[str, Any] | list[Any] | None = None,
        body_bytes: bytes | None = None,
        content_type: str | None = None,
        search_kind: Literal["bbox", "image_search", "unisearch"] = "unisearch",
        target_machine_id: str | None = None,
        follow_redirects: bool = False,
        timeout_sec: float = 25.0,
    ) -> EgressResponse:
        group = header_group or classify_header_group(url)
        policy = get_header_group_policy(group)

        # 1. Atomic Reserve (+1 shopee_requests_used, +1 shopee_signs_used if signed)
        reservation = await self._quota.reserve_api_unit(
            session,
            user,
            provider="shopee",
            action=action,
            is_signed=policy.requires_sign,
            account_id=account_id,
            units=1,
        )

        try:
            payload_bytes: bytes | None = body_bytes
            effective_ct = content_type
            if body_json is not None:
                payload_bytes = json.dumps(body_json, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                if not effective_ct:
                    effective_ct = "application/json; charset=UTF-8"

            sig_headers: dict[str, str] | None = None
            eff_dev = (device_info or DeviceInfo()).normalized()

            if policy.requires_sign:
                signer = self._get_signer()
                if signer is None:
                    raise SignerInternalError("Dịch vụ ký số (signer-pool) hiện không khả dụng.")
                body_b64 = base64.b64encode(payload_bytes).decode("ascii") if payload_bytes else ""
                try:
                    sign_res = await signer.sign_request(
                        profile_name=device_profile_name,
                        url=url,
                        body_b64=body_b64,
                    )
                except Exception as exc:
                    raise SignerInternalError(f"Lỗi gọi dịch vụ ký số: {exc}") from exc

                if not isinstance(sign_res, dict) or not sign_res.get("ok"):
                    err_msg = (
                        str(sign_res.get("error") or "Ký request thất bại.")
                        if isinstance(sign_res, dict)
                        else "Phản hồi dịch vụ ký số không hợp lệ."
                    )
                    raise SignerInternalError(err_msg)

                raw_sig_headers = sign_res.get("headers") or {}
                sig_headers = {str(k): str(v) for k, v in raw_sig_headers.items()}
                eff_dev = DeviceInfo(
                    device_id=str(sign_res.get("device_id") or eff_dev.device_id),
                    device_model=str(sign_res.get("device_model") or eff_dev.device_model),
                    sdk=str(sign_res.get("sdk") or eff_dev.sdk),
                ).normalized()

            headers = build_shopee_headers(
                group,
                cookie_str,
                url=url,
                sig_headers=sig_headers,
                dev=eff_dev,
                search_kind=search_kind,
                content_type=effective_ct,
            )

            resp = await self._egress.request(
                user_id=user.id,
                egress_mode=egress_mode,
                method=method,
                url=url,
                headers=headers,
                body_bytes=payload_bytes,
                tls_profile=policy.tls_profile,
                proxy_url=proxy_url,
                target_machine_id=target_machine_id,
                follow_redirects=follow_redirects,
                timeout_sec=timeout_sec,
            )
        except ProxySSRFError:
            await self._quota.refund(session, reservation)
            raise
        except EgressInternalError as exc:
            await self._quota.refund(session, reservation)
            raise AppError(
                status_code=exc.status_code,
                code=exc.code,
                message=exc.message,
            ) from exc
        except AppError:
            await self._quota.refund(session, reservation)
            raise
        except Exception as exc:
            await self._quota.refund(session, reservation)
            raise AppError(
                status_code=502,
                code=ErrorCode.INTERNAL_ERROR,
                message=f"Lỗi nội bộ trước khi gửi yêu cầu Shopee: {exc}",
            ) from exc

        # 2. Request actually left the system -> commit ledger
        await self._quota.commit_ledger(
            session,
            reservation,
            status_code=resp.status_code,
            latency_ms=resp.elapsed_ms,
        )
        return resp

    async def _request_for_account(
        self,
        session: AsyncSession,
        user: User,
        account: ShopeeAccount,
        *,
        method: str,
        url: str,
        action: str,
        header_group: HeaderGroup | None = None,
        body_json: dict[str, Any] | list[Any] | None = None,
        target_machine_id: str | None = None,
    ) -> tuple[EgressResponse, dict[str, Any]]:
        cookie_str, proxy_url = _decrypt_account_secrets(account)
        dev = DeviceInfo(
            device_id=account.device_android_id or "",
            device_model=account.device_model or "",
            sdk=DEFAULT_DEVICE_SDK,
        ).normalized()
        egress_mode = cast(Literal["pc_tunnel", "proxy"], account.egress_mode)
        resp = await self.request(
            session,
            user,
            method=method,
            url=url,
            action=action,
            cookie_str=cookie_str,
            egress_mode=egress_mode,
            proxy_url=proxy_url or None,
            account_id=account.id,
            device_profile_name=account.device_profile_name,
            device_info=dev,
            header_group=header_group,
            body_json=body_json,
            target_machine_id=target_machine_id,
        )
        try:
            parsed = resp.json()
            data = parsed if isinstance(parsed, dict) else {}
        except Exception:
            data = {}
        return resp, data

    # =========================================================================
    # Business Operations matching D:\APP\MinShopee\api_docs_hub\
    # =========================================================================

    async def check_live(
        self,
        session: AsyncSession,
        user: User,
        account: ShopeeAccount,
        *,
        target_machine_id: str | None = None,
    ) -> dict[str, Any]:
        """auth/01 (Signed) + auth/03 (Unsigned)."""
        if not account.has_spc_st:
            return {
                "cookie_status": "NO_SPC_ST",
                "cookie_error": "Thiếu SPC_ST trong Cookie di động.",
                "requests_made": 0,
            }

        resp_detail, data_detail = await self._request_for_account(
            session,
            user,
            account,
            method="GET",
            url="https://sv.shopee.vn/api/v2/user/detail?need_friends_status_switch=1&with_affiliate=1&with_fb_account=1",
            action="shopee.auth.user_detail",
            header_group=HeaderGroup.SIGNED_MOBILE,
            target_machine_id=target_machine_id,
        )
        resp_basic, data_basic = await self._request_for_account(
            session,
            user,
            account,
            method="GET",
            url="https://mall.shopee.vn/api/v4/account/basic/get_account_info",
            action="shopee.auth.account_info",
            header_group=HeaderGroup.UNSIGNED_MOBILE,
            target_machine_id=target_machine_id,
        )

        detail_ok = resp_detail.status_code == 200 and data_detail.get("code") == 0
        basic_data = _as_dict(data_basic.get("data"))
        basic_ok = resp_basic.status_code == 200 and data_basic.get("error") in (0, None) and bool(basic_data.get("userid"))

        detail_inner = _as_dict(data_detail.get("data"))

        if detail_ok or basic_ok:
            cookie_status = "LIVE"
            cookie_error = ""
        elif resp_detail.status_code in (401, 403) or resp_basic.status_code in (401, 403):
            cookie_status = "EXPIRED"
            cookie_error = "Phiên SPC_ST đã hết hạn hoặc bị đăng xuất."
        else:
            cookie_status = "EXPIRED" if (data_detail.get("code") or data_basic.get("error")) else "ERROR"
            cookie_error = str(
                data_detail.get("msg")
                or data_basic.get("error_msg")
                or f"HTTP {resp_detail.status_code}/{resp_basic.status_code}"
            )

        payment_lock_info = _as_dict(basic_data.get("payment_lock_info"))

        result: dict[str, Any] = {
            "cookie_status": cookie_status,
            "cookie_error": cookie_error,
            "username": str(basic_data.get("username") or detail_inner.get("username") or account.username),
            "nickname": str(detail_inner.get("nickname") or detail_inner.get("username") or account.nickname),
            "avatar_url": str(detail_inner.get("avatar") or basic_data.get("portrait") or account.avatar_url),
            "shop_id": str(basic_data.get("shopid") or account.shop_id or ""),
            "email_masked": _mask_contact(str(basic_data.get("email") or "")),
            "phone_masked": _mask_contact(str(basic_data.get("phone") or "")),
            "can_post_video": detail_inner.get("can_post") if "can_post" in detail_inner else None,
            "can_attach_cart": detail_inner.get("is_affiliate") if "is_affiliate" in detail_inner else None,
            "max_post_duration": detail_inner.get("maxPostDuration") or detail_inner.get("max_post_duration"),
            "affiliate_item_cnt": _safe_int(detail_inner.get("affiliate_item_cnt"), 0),
            "payment_lock_status": (
                _safe_int(payment_lock_info.get("status"), 0) if "status" in payment_lock_info else None
            ),
            "requests_made": 2,
        }
        return result

    async def full_precheck(
        self,
        session: AsyncSession,
        user: User,
        account: ShopeeAccount,
        *,
        caption_text: str = "Review san pham thuc te #shopee",
        target_machine_id: str | None = None,
    ) -> dict[str, Any]:
        """auth/01 (Signed) + auth/03 (Unsigned) + video_upload/01 text/precheck (Signed)."""
        live_res = await self.check_live(session, user, account, target_machine_id=target_machine_id)
        if live_res.get("cookie_status") != "LIVE":
            live_res["precheck_ready"] = False
            live_res["text_precheck_ok"] = False
            return live_res

        resp_text, data_text = await self._request_for_account(
            session,
            user,
            account,
            method="POST",
            url="https://sv.shopee.vn/api/v2/biz/text/precheck",
            action="shopee.video.text_precheck",
            header_group=HeaderGroup.SIGNED_MOBILE,
            body_json={"text": caption_text},
            target_machine_id=target_machine_id,
        )
        text_ok = resp_text.status_code == 200 and data_text.get("code") == 0
        live_res["text_precheck_ok"] = text_ok
        live_res["precheck_ready"] = bool(text_ok and live_res.get("can_post_video") is not False)
        live_res["requests_made"] = int(live_res.get("requests_made", 2)) + 1
        return live_res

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
        start_ts, end_ts = _range_timestamps_gmt7(perf_range)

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
            inner = _as_dict(data.get("data"))
            items = _as_list(inner.get("list"))
            total_count = _safe_int(inner.get("total_count"), 0)
            if page_num == 1 and total_count > 0:
                orders = total_count
            if not items:
                break
            for item in items:
                if not isinstance(item, dict):
                    continue
                if total_count == 0:
                    orders += 1
                item_ts = _safe_int(item.get("purchase_time") or item.get("checkout_time") or item.get("complete_time"), 0)
                if item_ts > latest_data_ts:
                    latest_data_ts = item_ts
                gmv_vnd += _safe_float(item.get("purchase_value"), 0.0) / 100_000.0
                est_comm_vnd += _safe_float(item.get("estimated_total_commission"), 0.0) / 100_000.0
                net_comm_vnd += _safe_float(item.get("net_commission"), 0.0) / 100_000.0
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
            c_inner = _as_dict(data_c.get("data"))
            clicks = _safe_int(c_inner.get("total_count") or c_inner.get("totalClicks") or c_inner.get("total_clicks"), 0)
            c_list = _as_list(c_inner.get("list"))
            if clicks == 0 and c_list:
                clicks = sum(
                    _safe_int(row.get("clicks") or row.get("click_count") or row.get("count"), 1)
                    for row in c_list
                    if isinstance(row, dict)
                )
            for row in c_list:
                if not isinstance(row, dict):
                    continue
                c_ts = _safe_int(row.get("click_time") or row.get("timestamp") or row.get("time"), 0)
                if c_ts > latest_data_ts:
                    latest_data_ts = c_ts

        latest_data_date = ""
        if latest_data_ts > 0:
            latest_data_date = datetime.fromtimestamp(latest_data_ts, tz=_VN_TZ).strftime("%Y-%m-%d")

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
        root = _as_dict(data.get("data"))
        reply_obj = _as_dict(root.get("mcnKOLReplyToMCNRequest"))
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
        """notification/01 (get_unread_count) + notification/02 (get_action_id_list + get_action_content_list), Unsigned."""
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
                cnt = _safe_int(entry.get("unread_count"), 0)
                cat = _safe_int(entry.get("action_cate") or entry.get("action_category"), 0)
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
                    aid = _safe_int(item.get("action_id"), 0)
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
                    aid = _safe_int(raw_item.get("action_id"), 0)
                    items_out.append(
                        {
                            "action_id": str(aid),
                            "action_cate": _safe_int(raw_item.get("action_cate"), 0),
                            "action_type": _safe_int(raw_item.get("action_type"), 0),
                            "title": _decode_maybe_base64(str(raw_item.get("title") or "")),
                            "content": _decode_maybe_base64(str(raw_item.get("content") or "")),
                            "images": [str(x) for x in (raw_item.get("images") or [])],
                            "createtime": _safe_int(raw_item.get("createtime"), 0),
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
            # 1-click mark_all_as_read (3-step flow per api_docs_hub/notification/03):
            # Step 1: get_unread_count -> categories with unread_count > 0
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
                u_inner = _as_dict(data_u.get("data"))
                for entry in _as_list(u_inner.get("unread_count_list")):
                    if not isinstance(entry, dict):
                        continue
                    cnt = _safe_int(entry.get("unread_count"), 0)
                    cat = _safe_int(entry.get("action_cate") or entry.get("action_category"), 0)
                    if cnt > 0 and cat > 0 and cat not in unread_cats:
                        unread_cats.append(cat)

            if not unread_cats:
                return {"ok": True, "marked_categories": 0, "marked_category_ids": [], "all_read": True}

            # Step 2: get_action_id_list(limit=1) per unread category -> latest last_action_id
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
                    id_inner = _as_dict(data_id.get("data"))
                    slist = _as_list(id_inner.get("simple_action_list"))
                    if slist and isinstance(slist[0], dict):
                        latest_aid = _safe_int(slist[0].get("action_id"), 0)
                        if latest_aid > 0:
                            payload_list.append({"action_category": cat, "last_action_id": latest_aid})

            if not payload_list:
                return {"ok": True, "marked_categories": 0, "marked_category_ids": [], "all_read": True}

        # Step 3: mark_action_cate_list_as_read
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
        inner = _as_dict(data.get("data"))
        raw_list = _as_list(inner.get("list"))
        videos: list[dict[str, Any]] = []
        total_views = 0
        total_likes = 0
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            meta = _as_dict(item.get("meta"))
            content = _as_dict(item.get("content"))
            video = _as_dict(content.get("video"))
            counts = _as_dict(meta.get("count_info"))
            products = _as_list(item.get("products"))

            views = _safe_int(counts.get("views"), 0)
            likes = _safe_int(counts.get("likes"), 0)
            comments = _safe_int(counts.get("comment_Total") or counts.get("comments"), 0)
            shares = _safe_int(counts.get("shares"), 0)
            create_time = _safe_int(meta.get("create_time"), 0)
            total_views += views
            total_likes += likes

            post_id = str(meta.get("post_id") or "")
            if not post_id:
                continue
            videos.append(
                {
                    "post_id": post_id,
                    "video_id": str(video.get("video_id") or meta.get("video_id") or ""),
                    "caption": str(content.get("caption") or ""),
                    "cover_url": str(video.get("cover_url") or content.get("cover_url") or ""),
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
        """Full account sync: auth/01 (Signed), auth/03 (Unsigned), commission/03+04 (Unsigned),
        livestream/03 (Signed), notification/01 (Unsigned), video_view_tracking/01 (Signed)."""
        live = await self.check_live(session, user, account, target_machine_id=target_machine_id)
        if live.get("cookie_status") != "LIVE":
            return {"live": live, "synced": False}

        # commission/03 (Unsigned)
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
        aff_inner = _as_dict(data_aff.get("data")) if resp_aff.status_code == 200 else {}

        # commission/04 (Unsigned)
        perf = await self.get_performance(
            session,
            user,
            account,
            perf_range=perf_range,
            max_pages=10,
            target_machine_id=target_machine_id,
        )

        # livestream/03 (Signed)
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

        # notification/01 (Unsigned)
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
                    unread_total += _safe_int(entry.get("unread_count"), 0)

        # video_view_tracking/01 (Signed) — fetch full page 1 (up to 50 videos)
        timeline = await self.list_account_videos(
            session,
            user,
            account,
            limit=50,
            target_machine_id=target_machine_id,
        )

        pay_code = _safe_int(aff_inner.get("payment_setting_status"), -1)
        tax_code = _safe_int(aff_inner.get("payment_setting_tax_status"), -1)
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
