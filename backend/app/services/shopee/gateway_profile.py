"""Core ShopeeGateway transport, QuotaGuard Reserve/Refund, and auth/profile checks (`check_live`, `full_precheck`)."""

from __future__ import annotations

import base64
import importlib
import json
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Protocol, cast, runtime_checkable

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.parsers import as_dict, safe_int
from app.core.quota import QuotaGuard, quota_guard
from app.core.security import decrypt_secret
from app.models.auth import User
from app.models.shopee import ShopeeAccount
from app.services.infra.egress_client import (
    EgressClient,
    EgressInternalError,
    EgressResponse,
    ProxySSRFError,
)
from app.services.shopee.headers import (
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

VN_TZ = timezone(timedelta(hours=7))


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
        mod = importlib.import_module("app.services.infra.signer_client")
        getter = getattr(mod, "get_signer_client", None)
        if callable(getter):
            client = getter()
            if client is not None and isinstance(client, SignerClientProtocol):
                return client
    except ImportError:
        return None
    return None


def decode_maybe_base64(value: str) -> str:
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


def mask_contact(value: str) -> str:
    s = value.strip()
    if not s:
        return ""
    if "@" in s:
        local, dom = s.split("@", 1)
        return f"{local[:3]}***@{dom}" if len(local) > 3 else f"{local[:1]}***@{dom}"
    if len(s) <= 4:
        return "****"
    return f"{s[:3]}****{s[-3:]}"


def as_list(val: Any) -> list[Any]:
    return val if isinstance(val, list) else []


def decrypt_account_secrets(account: ShopeeAccount) -> tuple[str, str]:
    cookie_str = ""
    if account.cookie_whitelist_enc:
        cookie_str = decrypt_secret(account.cookie_whitelist_enc)
    elif account.cookie_raw_enc:
        cookie_str = decrypt_secret(account.cookie_raw_enc)
    proxy_url = decrypt_secret(account.proxy_url_enc) if account.proxy_url_enc else ""
    return cookie_str, proxy_url


def range_timestamps_gmt7(perf_range: str, now_ts: int | None = None) -> tuple[int, int]:
    """Compute exact GMT+7 (Asia/Ho_Chi_Minh) calendar window `(start_ts, end_ts)`."""
    cur_ts = int(time.time()) if now_ts is None else int(now_ts)
    now_vn = datetime.fromtimestamp(cur_ts, tz=VN_TZ)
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
    start_dt = today_start - timedelta(days=29)
    return int(start_dt.timestamp()), cur_ts


def range_to_seconds(perf_range: str) -> int:
    start_ts, end_ts = range_timestamps_gmt7(perf_range)
    return max(86400, end_ts - start_ts)


class ShopeeGatewayBase:
    """Base Shopee HTTP gateway with 4 Header Groups, Signer Pool, Egress, and QuotaGuard Reserve/Refund."""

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
            raise AppError(status_code=exc.status_code, code=exc.code, message=exc.message) from exc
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
        cookie_str, proxy_url = decrypt_account_secrets(account)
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
        basic_data = as_dict(data_basic.get("data"))
        basic_ok = resp_basic.status_code == 200 and data_basic.get("error") in (0, None) and bool(basic_data.get("userid"))
        detail_inner = as_dict(data_detail.get("data"))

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

        payment_lock_info = as_dict(basic_data.get("payment_lock_info"))
        return {
            "cookie_status": cookie_status,
            "cookie_error": cookie_error,
            "username": str(basic_data.get("username") or detail_inner.get("username") or account.username),
            "nickname": str(detail_inner.get("nickname") or detail_inner.get("username") or account.nickname),
            "avatar_url": str(detail_inner.get("avatar") or basic_data.get("portrait") or account.avatar_url),
            "shop_id": str(basic_data.get("shopid") or account.shop_id or ""),
            "email_masked": mask_contact(str(basic_data.get("email") or "")),
            "phone_masked": mask_contact(str(basic_data.get("phone") or "")),
            "can_post_video": detail_inner.get("can_post") if "can_post" in detail_inner else None,
            "can_attach_cart": detail_inner.get("is_affiliate") if "is_affiliate" in detail_inner else None,
            "max_post_duration": detail_inner.get("maxPostDuration") or detail_inner.get("max_post_duration"),
            "affiliate_item_cnt": safe_int(detail_inner.get("affiliate_item_cnt"), 0),
            "payment_lock_status": (
                safe_int(payment_lock_info.get("status"), 0) if "status" in payment_lock_info else None
            ),
            "requests_made": 2,
        }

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
