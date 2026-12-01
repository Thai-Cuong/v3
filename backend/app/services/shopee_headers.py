"""Shopee 4 Header Groups (1:1 parity with v2/server/internal/shopee/headers.go) and Cookie parser/whitelist."""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal
from urllib.parse import urlparse

DEFAULT_APP_VER_CODE = "38527"
DEFAULT_APP_VER_STR = "3.85.27"
DEFAULT_SEARCH_APP_VER = "38338"
DEFAULT_DEVICE_ID = "95352996d50ca3be"
DEFAULT_DEVICE_MODEL = "SM-S908U1"
DEFAULT_DEVICE_SDK = "34"
DEFAULT_ANDROID_SHOPEE_UA = "Android app Shopee appver=38527 app_type=1 platform=native_android os_ver=34"
DEFAULT_OKHTTP_UA = "okhttp/3.12.4 app_type=1 platform=native_android os_ver=34 appver=38527"
DEFAULT_CLIENT_INFO = "device_id=95352996d50ca3be;device_model=SM-S908U1;os=0;os_version=34;client_version=38527"

STRICT_MOBILE_WHITELIST_ORDER: tuple[str, ...] = (
    "SPC_U",
    "SPC_ST",
    "SPC_F",
    "SPC_CLIENTID",
    "SPC_EC",
    "csrftoken",
)

TlsProfile = Literal["okhttp4_h1", "okhttp4_h2", "standard"]


class HeaderGroup(StrEnum):
    SIGNED_MOBILE = "SIGNED_MOBILE"
    UNSIGNED_MOBILE = "UNSIGNED_MOBILE"
    VOD_UPLOAD = "VOD_UPLOAD"
    SEARCH_H2 = "SEARCH_H2"


@dataclass(frozen=True)
class HeaderGroupPolicy:
    group: HeaderGroup
    requires_sign: bool
    tls_profile: TlsProfile


HEADER_GROUP_POLICIES: dict[HeaderGroup, HeaderGroupPolicy] = {
    HeaderGroup.SIGNED_MOBILE: HeaderGroupPolicy(
        group=HeaderGroup.SIGNED_MOBILE,
        requires_sign=True,
        tls_profile="okhttp4_h1",
    ),
    HeaderGroup.UNSIGNED_MOBILE: HeaderGroupPolicy(
        group=HeaderGroup.UNSIGNED_MOBILE,
        requires_sign=False,
        tls_profile="okhttp4_h1",
    ),
    HeaderGroup.VOD_UPLOAD: HeaderGroupPolicy(
        group=HeaderGroup.VOD_UPLOAD,
        requires_sign=False,
        tls_profile="okhttp4_h1",
    ),
    HeaderGroup.SEARCH_H2: HeaderGroupPolicy(
        group=HeaderGroup.SEARCH_H2,
        requires_sign=True,
        tls_profile="okhttp4_h2",
    ),
}


@dataclass(frozen=True)
class DeviceInfo:
    device_id: str = DEFAULT_DEVICE_ID
    device_model: str = DEFAULT_DEVICE_MODEL
    sdk: str = DEFAULT_DEVICE_SDK

    def normalized(self) -> DeviceInfo:
        return DeviceInfo(
            device_id=self.device_id.strip() or DEFAULT_DEVICE_ID,
            device_model=self.device_model.strip() or DEFAULT_DEVICE_MODEL,
            sdk=self.sdk.strip() or DEFAULT_DEVICE_SDK,
        )


@dataclass
class ParsedCookie:
    raw: str
    web_cookie: str
    whitelist: str
    valid_syntax: bool
    spc_u: str
    csrf_token: str
    spc_f: str
    has_spc_st: bool
    whitelist_keys: list[str] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)
    preview: str = ""
    warnings: list[str] = field(default_factory=list)
    pairs: dict[str, str] = field(default_factory=dict)


def _clean_ascii_printable(value: str) -> str:
    return "".join(ch for ch in value if 32 <= ord(ch) <= 126).strip()


def _mask_secret(value: str) -> str:
    if len(value) <= 4:
        return "****"
    if len(value) <= 12:
        return f"{value[:2]}...{value[-2:]}"
    return f"{value[:8]}...{value[-4:]}"


def normalize_spc_u(raw_spc_u: str) -> str:
    cleaned = _clean_ascii_printable(raw_spc_u)
    digits = re.sub(r"\D+", "", cleaned)
    return digits


def parse_shopee_cookie(raw_cookie: str) -> ParsedCookie:
    """Parse 4 cookie input formats: Cookie-Editor JSON array, wrapped JSON, flat JSON, or k=v string."""
    s = raw_cookie.strip().lstrip("\ufeff").replace("\u200b", "").strip("\"'")
    if s.lower().startswith("cookie:"):
        s = s[7:].strip()

    pairs: dict[str, str] = {}

    def _set_pair(k: str, v: str) -> None:
        ck = _clean_ascii_printable(k)
        cv = _clean_ascii_printable(v)
        if not ck or not cv or cv == "-":
            return
        pairs[ck] = cv

    parsed_json = False
    if s.startswith("["):
        try:
            arr = json.loads(s)
            if isinstance(arr, list) and arr:
                for item in arr:
                    if isinstance(item, dict) and isinstance(item.get("name"), str) and item.get("value") is not None:
                        _set_pair(item["name"], str(item["value"]))
                parsed_json = bool(pairs)
        except json.JSONDecodeError:
            parsed_json = False
    elif s.startswith("{"):
        try:
            obj = json.loads(s)
            if isinstance(obj, dict) and obj:
                cookies_list = obj.get("cookies")
                if isinstance(cookies_list, list) and cookies_list:
                    for item in cookies_list:
                        if isinstance(item, dict) and isinstance(item.get("name"), str) and item.get("value") is not None:
                            _set_pair(item["name"], str(item["value"]))
                    parsed_json = bool(pairs)
                else:
                    for k, v in obj.items():
                        if isinstance(k, str) and isinstance(v, (str, int, float)):
                            _set_pair(k, str(v))
                    parsed_json = bool(pairs)
        except json.JSONDecodeError:
            parsed_json = False

    if not parsed_json:
        normalized = s.replace("\r\n", ";").replace("\n", ";")
        for part in normalized.split(";"):
            part = part.strip()
            if not part or "=" not in part:
                continue
            k, v = part.split("=", 1)
            _set_pair(k, v)

    # Normalize SPC_U strictly to digits-only when present
    if "SPC_U" in pairs:
        norm_uid = normalize_spc_u(pairs["SPC_U"])
        if norm_uid:
            pairs["SPC_U"] = norm_uid
        else:
            del pairs["SPC_U"]

    sorted_keys = sorted(pairs.keys())
    web_str = "; ".join(f"{k}={pairs[k]}" for k in sorted_keys)

    wl_parts: list[str] = []
    wl_keys: list[str] = []
    preview_parts: list[str] = []
    for k in STRICT_MOBILE_WHITELIST_ORDER:
        v = pairs.get(k, "")
        if v:
            wl_parts.append(f"{k}={v}")
            wl_keys.append(k)
            if k == "SPC_U":
                preview_parts.append(f"{k}={v}")
            else:
                preview_parts.append(f"{k}={_mask_secret(v)}")

    warnings: list[str] = []
    if not pairs.get("SPC_U"):
        warnings.append("Thiếu SPC_U (Shopee User ID)")
    if not pairs.get("SPC_ST"):
        warnings.append("Thiếu SPC_ST (không thể ký Mobile APK để đăng video)")
    if not pairs.get("csrftoken"):
        warnings.append("Thiếu csrftoken (một số thao tác web/affiliate có thể bị hạn chế)")

    has_st = bool(pairs.get("SPC_ST"))
    return ParsedCookie(
        raw=web_str,
        web_cookie=web_str,
        whitelist="; ".join(wl_parts),
        valid_syntax=bool(pairs),
        spc_u=pairs.get("SPC_U", ""),
        csrf_token=pairs.get("csrftoken", ""),
        spc_f=pairs.get("SPC_F", ""),
        has_spc_st=has_st,
        whitelist_keys=wl_keys,
        keys=sorted_keys,
        preview="; ".join(preview_parts),
        warnings=warnings,
        pairs=pairs,
    )


def build_whitelist_cookie(
    raw_cookie: str,
    app_ver: str = DEFAULT_APP_VER_CODE,
    include_app_meta: bool = True,
) -> str:
    """Filter raw cookie to strict 6-key mobile whitelist and optionally append shopee_app_version & language."""
    raw = raw_cookie.strip()
    if not raw:
        return ""
    parsed = parse_shopee_cookie(raw)
    cookie_str = parsed.whitelist or raw
    if not include_app_meta:
        return cookie_str
    lower = cookie_str.lower()
    if app_ver and "shopee_app_version=" not in lower:
        cookie_str += f"; shopee_app_version={app_ver}"
    if "language=" not in lower:
        cookie_str += "; language=vi"
    return cookie_str


def build_client_info(dev: DeviceInfo | None = None) -> str:
    d = (dev or DeviceInfo()).normalized()
    return (
        f"device_id={d.device_id};device_model={d.device_model};"
        f"os=0;os_version={d.sdk};client_version={DEFAULT_APP_VER_CODE}"
    )


def classify_header_group(url: str) -> HeaderGroup:
    """Determine which of the 4 Shopee header groups applies to the target URL."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()

    if host == "api-quic.mms.shopee.vn" or "/uploadapi/api/v1/vod/" in path:
        return HeaderGroup.VOD_UPLOAD

    if (
        "/api/v4/search/" in path
        or "/api/v4/pdp/get_image_bounding_box" in path
        or "/api/v2/search" in path
        or "image_search" in path
        or "unisearch" in path
    ):
        return HeaderGroup.SEARCH_H2

    if host == "affiliate.shopee.vn" or (
        host == "mall.shopee.vn"
        and (
            path.startswith("/api/v4/account/basic/get_account_info")
            or path.startswith("/api/v4/notification/")
        )
    ):
        return HeaderGroup.UNSIGNED_MOBILE

    if host in ("sv.shopee.vn", "live.shopee.vn"):
        return HeaderGroup.SIGNED_MOBILE

    return HeaderGroup.UNSIGNED_MOBILE


def get_header_group_policy(group: HeaderGroup) -> HeaderGroupPolicy:
    return HEADER_GROUP_POLICIES[group]


def _set_header_exact(headers: list[tuple[str, str]], key: str, value: str) -> None:
    if not key:
        return
    lower_k = key.lower()
    # Replace any existing header matching case-insensitively while preserving exact wire casing
    for idx, (existing_k, _) in enumerate(headers):
        if existing_k.lower() == lower_k:
            headers[idx] = (key, value)
            return
    headers.append((key, value))


def build_signed_mobile_headers(
    cookie_str: str,
    sig_headers: dict[str, str] | None = None,
    *,
    dev: DeviceInfo | None = None,
    content_type: str | None = None,
) -> list[tuple[str, str]]:
    """Group 1 — Signed Mobile (`sv.shopee.vn/*`, `live.shopee.vn/*`), exact parity with ApplyShopeeMobileHeaders."""
    d = (dev or DeviceInfo()).normalized()
    parsed = parse_shopee_cookie(cookie_str)
    headers: list[tuple[str, str]] = []
    _set_header_exact(
        headers,
        "User-Agent",
        f"okhttp/3.12.4 app_type=1 platform=native_android os_ver={d.sdk} appver={DEFAULT_APP_VER_CODE}",
    )
    _set_header_exact(headers, "Accept", "application/json")
    if content_type:
        _set_header_exact(headers, "Content-Type", content_type)
    _set_header_exact(headers, "X-API-SOURCE", "rn")
    # Rule #1: ONLY `x-sap-type: Set-Cookie`, NEVER `X-SAP-Type: 1`
    _set_header_exact(headers, "x-sap-type", "Set-Cookie")
    _set_header_exact(headers, "client-info", build_client_info(d))
    _set_header_exact(headers, "Client-Request-Id", f"{uuid.uuid4()}.10")
    _set_header_exact(headers, "language", "vi")
    _set_header_exact(headers, "x-shopee-language", "vi")
    _set_header_exact(headers, "x-shopee-client-timezone", "Asia/Ho_Chi_Minh")
    if cookie_str:
        _set_header_exact(headers, "Cookie", build_whitelist_cookie(cookie_str, DEFAULT_APP_VER_CODE, True))
    if parsed.csrf_token:
        _set_header_exact(headers, "X-CSRFToken", parsed.csrf_token)
    if sig_headers:
        for k, v in sig_headers.items():
            if k.lower() == "x-sap-type":
                continue
            _set_header_exact(headers, k, v)
    return headers


def build_unsigned_mobile_headers(
    cookie_str: str,
    *,
    is_affiliate: bool = False,
    dev: DeviceInfo | None = None,
    content_type: str | None = None,
) -> list[tuple[str, str]]:
    """Group 2 — Unsigned Mobile (`mall.shopee.vn`, `affiliate.shopee.vn`). NEVER attaches af-ac-enc-dat or Origin/Referer."""
    d = (dev or DeviceInfo()).normalized()
    parsed = parse_shopee_cookie(cookie_str)
    headers: list[tuple[str, str]] = []
    if is_affiliate:
        _set_header_exact(
            headers,
            "User-Agent",
            f"Android app Shopee appver={DEFAULT_APP_VER_CODE} app_type=1 platform=native_android os_ver={d.sdk}",
        )
        _set_header_exact(headers, "Affiliate-Program-Type", "1")
    else:
        _set_header_exact(
            headers,
            "User-Agent",
            f"okhttp/3.12.4 app_type=1 platform=native_android os_ver={d.sdk} appver={DEFAULT_APP_VER_CODE}",
        )
    _set_header_exact(headers, "Accept", "application/json")
    if content_type:
        _set_header_exact(headers, "Content-Type", content_type)
    _set_header_exact(headers, "X-API-SOURCE", "rn")
    _set_header_exact(headers, "x-sap-type", "Set-Cookie")
    _set_header_exact(headers, "client-info", build_client_info(d))
    _set_header_exact(headers, "Client-Request-Id", f"{uuid.uuid4()}.10")
    _set_header_exact(headers, "language", "vi")
    _set_header_exact(headers, "x-shopee-language", "vi")
    _set_header_exact(headers, "x-shopee-client-timezone", "Asia/Ho_Chi_Minh")
    if cookie_str:
        _set_header_exact(headers, "Cookie", build_whitelist_cookie(cookie_str, DEFAULT_APP_VER_CODE, True))
    if parsed.csrf_token:
        # Preserve both exact casings matching headers.go lines 139-140
        headers.append(("X-CSRFToken", parsed.csrf_token))
        headers.append(("x-csrftoken", parsed.csrf_token))
    return headers


def build_vod_upload_headers(
    cookie_str: str,
    *,
    sdk: str = DEFAULT_DEVICE_SDK,
) -> list[tuple[str, str]]:
    """Group 3 — VOD Upload minimal headers (`api-quic.mms.shopee.vn/uploadapi/api/v1/vod/*`). NEVER signed."""
    clean_sdk = sdk.strip() or DEFAULT_DEVICE_SDK
    headers: list[tuple[str, str]] = []
    _set_header_exact(
        headers,
        "User-Agent",
        f"okhttp/3.12.4 app_type=1 os_ver={clean_sdk} appver={DEFAULT_APP_VER_CODE}",
    )
    _set_header_exact(headers, "Content-Type", "application/json; charset=utf-8")
    _set_header_exact(headers, "Client-Request-Id", f"{uuid.uuid4()}.10")
    if cookie_str:
        _set_header_exact(headers, "Cookie", build_whitelist_cookie(cookie_str, "", False))
    return headers


def build_search_h2_headers(
    cookie_str: str,
    sig_headers: dict[str, str] | None = None,
    *,
    kind: Literal["bbox", "image_search", "unisearch"] = "unisearch",
    content_type: str | None = None,
) -> list[tuple[str, str]]:
    """Group 4 — Search H2 headers (`product_search/01..03`), exact parity with ApplyShopeeSearchHeaders."""
    parsed = parse_shopee_cookie(cookie_str)
    headers: list[tuple[str, str]] = []
    _set_header_exact(headers, "Accept", "application/json")
    if content_type:
        _set_header_exact(headers, "Content-Type", content_type)
    _set_header_exact(headers, "X-API-SOURCE", "rn")
    _set_header_exact(headers, "User-Agent", "okhttp/4.12.0")
    if cookie_str:
        _set_header_exact(headers, "Cookie", build_whitelist_cookie(cookie_str, DEFAULT_SEARCH_APP_VER, True))
    if parsed.csrf_token:
        _set_header_exact(headers, "x-csrftoken", parsed.csrf_token)

    if kind == "bbox":
        _set_header_exact(headers, "Client-Request-Id", f"{uuid.uuid4()}.10")
    elif kind == "image_search":
        _set_header_exact(headers, "Accept-Language", "vi-VN,vi;q=0.9")
        _set_header_exact(headers, "x-shopee-language", "vi")
        _set_header_exact(headers, "X-Shopee-Client-Timezone", "Asia/Ho_Chi_Minh")
        _set_header_exact(headers, "Referer", "https://mall.shopee.vn/")
        _set_header_exact(headers, "x-search-entrance", "camera")
        _set_header_exact(headers, "x-search-image-source", "local")
    elif kind == "unisearch":
        _set_header_exact(headers, "Accept-Language", "vi-VN,vi;q=0.9")
        _set_header_exact(headers, "x-shopee-language", "vi")
        _set_header_exact(headers, "X-Shopee-Client-Timezone", "Asia/Ho_Chi_Minh")
        _set_header_exact(headers, "Referer", "https://sv.shopee.vn/")
        _set_header_exact(headers, "Client-Request-Id", f"{uuid.uuid4()}.10")

    if sig_headers:
        for k, v in sig_headers.items():
            if k.lower() == "x-sap-type":
                continue
            _set_header_exact(headers, k, v)
    return headers


def build_shopee_headers(
    group: HeaderGroup,
    cookie_str: str,
    *,
    url: str = "",
    sig_headers: dict[str, str] | None = None,
    dev: DeviceInfo | None = None,
    search_kind: Literal["bbox", "image_search", "unisearch"] = "unisearch",
    content_type: str | None = None,
) -> list[tuple[str, str]]:
    """Unified dispatcher for all 4 Shopee header groups."""
    if group == HeaderGroup.SIGNED_MOBILE:
        return build_signed_mobile_headers(cookie_str, sig_headers, dev=dev, content_type=content_type)
    if group == HeaderGroup.UNSIGNED_MOBILE:
        host = (urlparse(url).hostname or "").lower() if url else ""
        is_affiliate = host == "affiliate.shopee.vn"
        return build_unsigned_mobile_headers(
            cookie_str,
            is_affiliate=is_affiliate,
            dev=dev,
            content_type=content_type,
        )
    if group == HeaderGroup.VOD_UPLOAD:
        sdk = dev.normalized().sdk if dev else DEFAULT_DEVICE_SDK
        return build_vod_upload_headers(cookie_str, sdk=sdk)
    if group == HeaderGroup.SEARCH_H2:
        return build_search_h2_headers(
            cookie_str,
            sig_headers,
            kind=search_kind,
            content_type=content_type,
        )
    raise ValueError(f"Unsupported Shopee header group: {group}")
