"""Shared SSRF guard with post-DNS IP checks and per-hop redirect chain validation."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import AsyncIterator, Iterable
from types import TracebackType
from typing import Any
from urllib.parse import urljoin, urlparse

import httpcore
import httpx
from httpcore._backends.auto import AutoBackend
from httpcore._backends.base import SOCKET_OPTION, AsyncNetworkBackend, AsyncNetworkStream

type IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

DEFAULT_MAX_RESPONSE_BYTES = 10 * 1024 * 1024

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


def _validate_public_url_with_ips(
    url: str,
    *,
    require_https: bool = False,
    allowed_hosts: set[str] | None = None,
    allowed_path_prefix: str | None = None,
    allowed_host_suffixes: set[str] | None = None,
    allow_userinfo: bool = False,
) -> tuple[str, str, int, list[str]]:
    """Validate URL and return `(cleaned_url, normalized_host, port, resolved_public_ips)`."""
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

    resolved_ips = _resolve_and_verify_dns(host, port, cleaned)
    return cleaned, host, port, resolved_ips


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
    cleaned, _, _, _ = _validate_public_url_with_ips(
        url,
        require_https=require_https,
        allowed_hosts=allowed_hosts,
        allowed_path_prefix=allowed_path_prefix,
        allowed_host_suffixes=allowed_host_suffixes,
        allow_userinfo=allow_userinfo,
    )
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


async def async_validate_public_url_with_ips(
    url: str,
    *,
    require_https: bool = False,
    allowed_hosts: set[str] | None = None,
    allowed_path_prefix: str | None = None,
    allowed_host_suffixes: set[str] | None = None,
    allow_userinfo: bool = False,
) -> tuple[str, str, int, list[str]]:
    """Async wrapper returning `(cleaned_url, host, port, resolved_public_ips)` for IP pinning."""
    return await asyncio.to_thread(
        _validate_public_url_with_ips,
        url,
        require_https=require_https,
        allowed_hosts=allowed_hosts,
        allowed_path_prefix=allowed_path_prefix,
        allowed_host_suffixes=allowed_host_suffixes,
        allow_userinfo=allow_userinfo,
    )


class _PinnedIPNetworkBackend(AsyncNetworkBackend):
    """Network backend that connects strictly to pre-validated public IPs (eliminates DNS rebinding TOCTOU)."""

    def __init__(
        self,
        pinned_map: dict[tuple[str, int], str],
        inner: AsyncNetworkBackend | None = None,
    ) -> None:
        self._pinned_map = pinned_map
        self._inner: AsyncNetworkBackend = inner or AutoBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109
        local_address: str | None = None,
        socket_options: Iterable[SOCKET_OPTION] | None = None,
    ) -> AsyncNetworkStream:
        norm_host = _normalize_host(host)
        target_ip = self._pinned_map.get((norm_host, port))
        if target_ip is None:
            parsed_ip = _parse_ip_literal(norm_host)
            if parsed_ip is None or not is_public_ip(parsed_ip):
                raise SSRFBlockedError(
                    f"Kết nối tới '{host}:{port}' bị chặn vì chưa qua xác thực IP công khai (chống DNS rebinding).",
                    reason="unpinned_host_blocked",
                    url=f"{host}:{port}",
                )
            target_ip = str(parsed_ip)
        elif not is_public_ip(target_ip):
            raise SSRFBlockedError(
                f"Địa chỉ IP đã ghim '{target_ip}' không phải IP công khai (chặn SSRF).",
                reason="non_public_ip",
                url=f"{host}:{port}",
            )
        return await self._inner.connect_tcp(
            host=target_ip,
            port=port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,  # noqa: ASYNC109
        socket_options: Iterable[SOCKET_OPTION] | None = None,
    ) -> AsyncNetworkStream:
        raise SSRFBlockedError(
            "Kết nối Unix domain socket bị chặn bởi SSRF Guard.",
            reason="unix_socket_blocked",
            url=path,
        )

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class _HttpcoreAsyncStream(httpx.AsyncByteStream):
    def __init__(self, stream: Any) -> None:
        self._stream = stream

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self._stream:
            yield chunk

    async def aclose(self) -> None:
        if hasattr(self._stream, "aclose"):
            await self._stream.aclose()


class _PinnedAsyncHTTPTransport(httpx.AsyncBaseTransport):
    """Async HTTP transport backed by `_PinnedIPNetworkBackend` to pin validated IPs while keeping SNI/Host intact."""

    def __init__(
        self,
        pinned_map: dict[tuple[str, int], str],
        *,
        inner_backend: AsyncNetworkBackend | None = None,
    ) -> None:
        ssl_context = httpx.create_ssl_context(verify=True)
        self._backend = _PinnedIPNetworkBackend(pinned_map, inner=inner_backend)
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl_context,
            network_backend=self._backend,
        )

    async def __aenter__(self) -> _PinnedAsyncHTTPTransport:
        await self._pool.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None = None,
        exc_value: BaseException | None = None,
        traceback: TracebackType | None = None,
    ) -> None:
        await self._pool.__aexit__(exc_type, exc_value, traceback)

    async def aclose(self) -> None:
        await self._pool.aclose()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        req = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        resp = await self._pool.handle_async_request(req)
        return httpx.Response(
            status_code=resp.status,
            headers=resp.headers,
            stream=_HttpcoreAsyncStream(resp.stream),
            extensions=resp.extensions,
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
    max_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    headers: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
    content: bytes | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.Response:
    """Execute an HTTP request with IP-pinned connect (anti-DNS-rebinding), per-hop redirect SSRF validation,
    and strict streaming response body size cap (`max_bytes`, default 10 MB).
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")

    current_url, current_host, current_port, resolved_ips = await async_validate_public_url_with_ips(
        url,
        require_https=require_https,
        allowed_hosts=allowed_hosts,
        allowed_path_prefix=allowed_path_prefix,
    )
    pinned_map: dict[tuple[str, int], str] = {(current_host, current_port): resolved_ips[0]}

    hop_hosts = redirect_allowed_hosts if redirect_allowed_hosts is not None else allowed_hosts
    hop_suffixes = redirect_allowed_host_suffixes
    hop_prefix = allowed_path_prefix if (redirect_allowed_hosts is None and redirect_allowed_host_suffixes is None) else None

    current_method = method.upper()
    req_json = json_body
    req_content = content

    active_transport: httpx.AsyncBaseTransport = (
        transport if transport is not None else _PinnedAsyncHTTPTransport(pinned_map)
    )

    async with httpx.AsyncClient(
        follow_redirects=False,
        timeout=httpx.Timeout(timeout_sec),
        transport=active_transport,
    ) as client:
        for hop in range(max_redirects + 1):
            pinned_ip = pinned_map[(current_host, current_port)]
            req_extensions = {
                "sni_hostname": current_host.encode("ascii", errors="ignore"),
                "pinned_ip": pinned_ip,
            }
            async with client.stream(
                current_method,
                current_url,
                headers=headers,
                json=req_json,
                content=req_content,
                extensions=req_extensions,
            ) as resp:
                location = resp.headers.get("location", "").strip()
                if resp.status_code in REDIRECT_STATUS_CODES and location:
                    if hop >= max_redirects:
                        raise SSRFBlockedError(
                            f"Vượt quá số lần chuyển hướng tối đa ({max_redirects}).",
                            reason="too_many_redirects",
                            url=current_url,
                        )
                    next_url = urljoin(current_url, location)
                    current_url, current_host, current_port, next_ips = await async_validate_public_url_with_ips(
                        next_url,
                        require_https=require_https,
                        allowed_hosts=hop_hosts,
                        allowed_path_prefix=hop_prefix,
                        allowed_host_suffixes=hop_suffixes,
                    )
                    pinned_map[(current_host, current_port)] = next_ips[0]
                    if resp.status_code == 303 or (resp.status_code in (301, 302) and current_method == "POST"):
                        current_method = "GET"
                        req_json = None
                        req_content = None
                    continue

                raw_cl = resp.headers.get("content-length", "").strip()
                if raw_cl.isdigit() and int(raw_cl) > max_bytes:
                    raise SSRFBlockedError(
                        f"Kích thước phản hồi ({raw_cl} bytes) vượt quá giới hạn cho phép ({max_bytes} bytes).",
                        reason="response_too_large",
                        url=current_url,
                    )

                buf = bytearray()
                async for chunk in resp.aiter_bytes():
                    if len(buf) + len(chunk) > max_bytes:
                        raise SSRFBlockedError(
                            f"Kích thước phản hồi vượt quá giới hạn cho phép ({max_bytes} bytes).",
                            reason="response_too_large",
                            url=current_url,
                        )
                    buf.extend(chunk)

                return httpx.Response(
                    status_code=resp.status_code,
                    headers=resp.headers,
                    content=bytes(buf),
                    request=resp.request,
                    extensions=resp.extensions,
                )

    raise SSRFBlockedError("Vượt quá số lần chuyển hướng tối đa.", reason="too_many_redirects", url=url)
