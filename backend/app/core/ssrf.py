"""Shared SSRF guard with post-DNS IP checks and per-hop redirect chain validation."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Iterable
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

type IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

BLOCKED_HOSTNAMES: frozenset[str] = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "host.docker.internal",
        "gateway.docker.internal",
    }
)

BLOCKED_HOST_SUFFIXES: tuple[str, ...] = (
    ".localhost",
    ".local",
    ".localdomain",
    ".internal",
    ".home.arpa",
)

BLOCKED_IPV4_NETWORKS: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.IPv4Network("0.0.0.0/8"),
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("100.64.0.0/10"),
    ipaddress.IPv4Network("127.0.0.0/8"),
    ipaddress.IPv4Network("169.254.0.0/16"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.0.0.0/24"),
    ipaddress.IPv4Network("192.0.2.0/24"),
    ipaddress.IPv4Network("192.168.0.0/16"),
    ipaddress.IPv4Network("198.18.0.0/15"),
    ipaddress.IPv4Network("198.51.100.0/24"),
    ipaddress.IPv4Network("203.0.113.0/24"),
    ipaddress.IPv4Network("224.0.0.0/4"),
    ipaddress.IPv4Network("240.0.0.0/4"),
    ipaddress.IPv4Network("255.255.255.255/32"),
)

BLOCKED_IPV6_NETWORKS: tuple[ipaddress.IPv6Network, ...] = (
    ipaddress.IPv6Network("::/128"),
    ipaddress.IPv6Network("::1/128"),
    ipaddress.IPv6Network("fc00::/7"),
    ipaddress.IPv6Network("fe80::/10"),
    ipaddress.IPv6Network("ff00::/8"),
    ipaddress.IPv6Network("2001:db8::/32"),
)

REDIRECT_STATUS_CODES: frozenset[int] = frozenset({301, 302, 303, 307, 308})


class SSRFBlockedError(ValueError):
    """Raised when a URL, resolved IP, or redirect hop violates SSRF security rules."""

    def __init__(self, message: str, *, reason: str = "ssrf_blocked", url: str = "") -> None:
        super().__init__(message)
        self.reason = reason
        self.url = url


def _normalize_host(host: str) -> str:
    return host.strip().lower().rstrip(".")


def _parse_ip_literal(host: str) -> IPAddress | None:
    cleaned = host.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    if "%" in cleaned:
        cleaned = cleaned.split("%", 1)[0]
    try:
        return ipaddress.ip_address(cleaned)
    except ValueError:
        return None


def is_public_ip(ip_or_str: str | IPAddress) -> bool:
    """Return True iff the given IPv4/IPv6 address is strictly globally routable."""
    addr: IPAddress
    if isinstance(ip_or_str, (ipaddress.IPv4Address, ipaddress.IPv6Address)):
        addr = ip_or_str
    else:
        parsed = _parse_ip_literal(str(ip_or_str))
        if parsed is None:
            return False
        addr = parsed

    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped

    if (
        addr.is_loopback
        or addr.is_private
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or not addr.is_global
    ):
        return False

    if isinstance(addr, ipaddress.IPv4Address):
        return not any(addr in net for net in BLOCKED_IPV4_NETWORKS)
    return not any(addr in net for net in BLOCKED_IPV6_NETWORKS)


def _check_blocked_hostname(host: str, raw_url: str) -> None:
    if not host:
        raise SSRFBlockedError("URL thiếu tên miền hoặc địa chỉ đích.", reason="empty_host", url=raw_url)
    if host in BLOCKED_HOSTNAMES or any(host.endswith(suffix) for suffix in BLOCKED_HOST_SUFFIXES):
        raise SSRFBlockedError(
            f"Tên miền nội bộ '{host}' bị chặn bởi SSRF Guard.",
            reason="blocked_hostname",
            url=raw_url,
        )


def _check_host_allowlist(
    host: str,
    raw_url: str,
    *,
    allowed_hosts: set[str] | None,
    allowed_host_suffixes: set[str] | None,
) -> None:
    if allowed_hosts is None and allowed_host_suffixes is None:
        return

    norm_allowed = {_normalize_host(h) for h in (allowed_hosts or set()) if h.strip()}
    if host in norm_allowed:
        return

    if allowed_host_suffixes:
        for raw_suffix in allowed_host_suffixes:
            suffix = _normalize_host(raw_suffix).lstrip(".")
            if suffix and (host == suffix or host.endswith(f".{suffix}")):
                return

    raise SSRFBlockedError(
        f"Tên miền '{host}' không nằm trong danh sách được phép.",
        reason="host_not_allowed",
        url=raw_url,
    )


def _resolve_and_verify_dns(host: str, port: int, raw_url: str) -> list[str]:
    ip_literal = _parse_ip_literal(host)
    if ip_literal is not None:
        if not is_public_ip(ip_literal):
            raise SSRFBlockedError(
                f"Địa chỉ IP '{ip_literal}' không phải IP công khai (chặn SSRF).",
                reason="non_public_ip",
                url=raw_url,
            )
        return [str(ip_literal)]

    try:
        addr_infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise SSRFBlockedError(
            f"Không thể phân giải DNS cho tên miền '{host}': {exc}",
            reason="dns_resolution_failed",
            url=raw_url,
        ) from exc

    resolved_ips: list[str] = []
    for info in addr_infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        ip_str = str(sockaddr[0])
        if not is_public_ip(ip_str):
            raise SSRFBlockedError(
                f"Tên miền '{host}' phân giải tới địa chỉ IP nội bộ/không công khai '{ip_str}'.",
                reason="dns_resolved_non_public_ip",
                url=raw_url,
            )
        if ip_str not in resolved_ips:
            resolved_ips.append(ip_str)

    if not resolved_ips:
        raise SSRFBlockedError(
            f"Không tìm thấy bản ghi IP hợp lệ cho tên miền '{host}'.",
            reason="dns_empty",
            url=raw_url,
        )
    return resolved_ips


def validate_public_url(
    url: str,
    *,
    require_https: bool = False,
    allowed_hosts: set[str] | None = None,
    allowed_path_prefix: str | None = None,
    allowed_host_suffixes: set[str] | None = None,
    allow_userinfo: bool = False,
) -> str:
    """Validate URL scheme, host allowlist, path prefix, and post-DNS public IP records."""
    cleaned = url.strip()
    if not cleaned:
        raise SSRFBlockedError("URL không được để trống.", reason="empty_url", url=url)
    if len(cleaned) > 2048:
        raise SSRFBlockedError("URL vượt quá độ dài tối đa 2048 ký tự.", reason="url_too_long", url=cleaned[:64])
    if any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        raise SSRFBlockedError("URL chứa ký tự điều khiển không hợp lệ.", reason="control_chars", url=cleaned)

    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if require_https:
        if scheme != "https":
            raise SSRFBlockedError("Bắt buộc sử dụng giao thức HTTPS (https://).", reason="https_required", url=cleaned)
    elif scheme not in {"http", "https"}:
        raise SSRFBlockedError("Chỉ hỗ trợ giao thức http:// hoặc https://.", reason="invalid_scheme", url=cleaned)

    if not allow_userinfo and (parsed.username is not None or parsed.password is not None):
        raise SSRFBlockedError("Không cho phép nhúng thông tin đăng nhập (user:pass@) trong URL.", reason="userinfo_blocked", url=cleaned)

    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise SSRFBlockedError("Cổng (port) trong URL không hợp lệ.", reason="invalid_port", url=cleaned) from exc

    host = _normalize_host(parsed.hostname or "")
    _check_blocked_hostname(host, cleaned)
    _check_host_allowlist(
        host,
        cleaned,
        allowed_hosts=allowed_hosts,
        allowed_host_suffixes=allowed_host_suffixes,
    )

    if allowed_path_prefix is not None:
        path = parsed.path or "/"
        segments = [seg for seg in path.split("/") if seg]
        if ".." in segments:
            raise SSRFBlockedError("Đường dẫn URL chứa ký tự duyệt thư mục '..' không hợp lệ.", reason="path_traversal", url=cleaned)
        if not path.startswith(allowed_path_prefix):
            raise SSRFBlockedError(
                f"Đường dẫn URL phải bắt đầu bằng '{allowed_path_prefix}'.",
                reason="path_prefix_mismatch",
                url=cleaned,
            )

    _resolve_and_verify_dns(host, port, cleaned)
    return cleaned


async def async_validate_public_url(
    url: str,
    *,
    require_https: bool = False,
    allowed_hosts: set[str] | None = None,
    allowed_path_prefix: str | None = None,
    allowed_host_suffixes: set[str] | None = None,
    allow_userinfo: bool = False,
) -> str:
    """Async wrapper around `validate_public_url` that runs DNS checks in a worker thread."""
    return await asyncio.to_thread(
        validate_public_url,
        url,
        require_https=require_https,
        allowed_hosts=allowed_hosts,
        allowed_path_prefix=allowed_path_prefix,
        allowed_host_suffixes=allowed_host_suffixes,
        allow_userinfo=allow_userinfo,
    )


def validate_redirect_chain(
    initial_url: str,
    redirect_locations: Iterable[str],
    *,
    require_https: bool = False,
    allowed_hosts: set[str] | None = None,
    allowed_path_prefix: str | None = None,
    redirect_allowed_hosts: set[str] | None = None,
    redirect_allowed_host_suffixes: set[str] | None = None,
    max_redirects: int = 5,
) -> list[str]:
    """Validate an initial URL and every hop in a redirect chain against SSRF rules."""
    current = validate_public_url(
        initial_url,
        require_https=require_https,
        allowed_hosts=allowed_hosts,
        allowed_path_prefix=allowed_path_prefix,
    )
    validated_chain = [current]

    hop_hosts = redirect_allowed_hosts if redirect_allowed_hosts is not None else allowed_hosts
    hop_suffixes = redirect_allowed_host_suffixes
    hop_prefix = allowed_path_prefix if (redirect_allowed_hosts is None and redirect_allowed_host_suffixes is None) else None

    for idx, location in enumerate(redirect_locations, start=1):
        if idx > max_redirects:
            raise SSRFBlockedError(
                f"Vượt quá số lần chuyển hướng tối đa ({max_redirects}).",
                reason="too_many_redirects",
                url=current,
            )
        next_url = urljoin(current, location.strip())
        current = validate_public_url(
            next_url,
            require_https=require_https,
            allowed_hosts=hop_hosts,
            allowed_path_prefix=hop_prefix,
            allowed_host_suffixes=hop_suffixes,
        )
        validated_chain.append(current)
    return validated_chain


async def safe_http_request(
    method: str,
    url: str,
    *,
    require_https: bool = False,
    allowed_hosts: set[str] | None = None,
    allowed_path_prefix: str | None = None,
    redirect_allowed_hosts: set[str] | None = None,
    redirect_allowed_host_suffixes: set[str] | None = None,
    max_redirects: int = 5,
    timeout_sec: float = 15.0,
    headers: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
    content: bytes | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.Response:
    """Execute an HTTP request with manual per-hop redirect SSRF validation."""
    current_url = await async_validate_public_url(
        url,
        require_https=require_https,
        allowed_hosts=allowed_hosts,
        allowed_path_prefix=allowed_path_prefix,
    )

    hop_hosts = redirect_allowed_hosts if redirect_allowed_hosts is not None else allowed_hosts
    hop_suffixes = redirect_allowed_host_suffixes
    hop_prefix = allowed_path_prefix if (redirect_allowed_hosts is None and redirect_allowed_host_suffixes is None) else None

    current_method = method.upper()
    req_json = json_body
    req_content = content

    async with httpx.AsyncClient(
        follow_redirects=False,
        timeout=httpx.Timeout(timeout_sec),
        transport=transport,
    ) as client:
        for hop in range(max_redirects + 1):
            resp = await client.request(
                current_method,
                current_url,
                headers=headers,
                json=req_json,
                content=req_content,
            )
            if resp.status_code not in REDIRECT_STATUS_CODES:
                return resp

            location = resp.headers.get("location", "").strip()
            if not location:
                return resp
            if hop >= max_redirects:
                raise SSRFBlockedError(
                    f"Vượt quá số lần chuyển hướng tối đa ({max_redirects}).",
                    reason="too_many_redirects",
                    url=current_url,
                )

            next_url = urljoin(current_url, location)
            current_url = await async_validate_public_url(
                next_url,
                require_https=require_https,
                allowed_hosts=hop_hosts,
                allowed_path_prefix=hop_prefix,
                allowed_host_suffixes=hop_suffixes,
            )
            if resp.status_code == 303 or (resp.status_code in (301, 302) and current_method == "POST"):
                current_method = "GET"
                req_json = None
                req_content = None

    raise SSRFBlockedError("Vượt quá số lần chuyển hướng tối đa.", reason="too_many_redirects", url=url)
