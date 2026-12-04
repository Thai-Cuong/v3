"""Shopee 4 Header Groups (1:1 parity with v2/server/internal/shopee/headers.go)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal
from urllib.parse import urlparse

from app.services.infra.egress_client import TlsProfile
from app.services.shopee.cookie_parser import (
    DEFAULT_APP_VER_CODE,
    STRICT_MOBILE_WHITELIST_ORDER,
    ParsedCookie,
    build_whitelist_cookie,
    normalize_spc_u,
    parse_shopee_cookie,
)

DEFAULT_APP_VER_STR = "3.85.27"
DEFAULT_SEARCH_APP_VER = "38338"
DEFAULT_DEVICE_ID = "95352996d50ca3be"
DEFAULT_DEVICE_MODEL = "SM-S908U1"
DEFAULT_DEVICE_SDK = "34"
DEFAULT_ANDROID_SHOPEE_UA = "Android app Shopee appver=38527 app_type=1 platform=native_android os_ver=34"
DEFAULT_OKHTTP_UA = "okhttp/3.12.4 app_type=1 platform=native_android os_ver=34 appver=38527"
DEFAULT_CLIENT_INFO = "device_id=95352996d50ca3be;device_model=SM-S908U1;os=0;os_version=34;client_version=38527"

__all__ = [
    "DEFAULT_ANDROID_SHOPEE_UA",
    "DEFAULT_APP_VER_CODE",
    "DEFAULT_APP_VER_STR",
    "DEFAULT_CLIENT_INFO",
    "DEFAULT_DEVICE_ID",
    "DEFAULT_DEVICE_MODEL",
    "DEFAULT_DEVICE_SDK",
    "DEFAULT_OKHTTP_UA",
    "DEFAULT_SEARCH_APP_VER",
    "HEADER_GROUP_POLICIES",
    "STRICT_MOBILE_WHITELIST_ORDER",
    "DeviceInfo",
    "HeaderGroup",
    "HeaderGroupPolicy",
    "ParsedCookie",
    "TlsProfile",
    "build_client_info",
    "build_search_h2_headers",
    "build_shopee_headers",
    "build_signed_mobile_headers",
    "build_unsigned_mobile_headers",
    "build_vod_upload_headers",
    "build_whitelist_cookie",
    "classify_header_group",
    "get_header_group_policy",
    "normalize_spc_u",
    "parse_shopee_cookie",
]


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
    """Group 1 — Signed Mobile (`sv.shopee.vn/*`, `live.shopee.vn/*`)."""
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
    """Group 2 — Unsigned Mobile (`mall.shopee.vn`, `affiliate.shopee.vn`)."""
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
        headers.append(("X-CSRFToken", parsed.csrf_token))
        headers.append(("x-csrftoken", parsed.csrf_token))
    return headers


def build_vod_upload_headers(
    cookie_str: str,
    *,
    sdk: str = DEFAULT_DEVICE_SDK,
) -> list[tuple[str, str]]:
    """Group 3 — VOD Upload minimal headers (`api-quic.mms.shopee.vn/uploadapi/api/v1/vod/*`)."""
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
    """Group 4 — Search H2 headers (`product_search/01..03`)."""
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
