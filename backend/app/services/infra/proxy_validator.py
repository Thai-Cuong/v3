"""Proxy shorthand normalization & SSRF validation backed by SSOT `app.core.ssrf`."""

from __future__ import annotations

import ipaddress
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, unquote, urlparse

from app.core import ssrf
from app.core.errors import AppError, ErrorCode

ALLOWED_PROXY_SCHEMES = frozenset({"http", "https"})
DnsResolver = Callable[[str, int], list[str]]


class ProxySSRFError(AppError):
    """Raised when a proxy URL targets a forbidden scheme or private/internal/link-local/loopback IP."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(
            status_code=400,
            code=ErrorCode.BAD_REQUEST,
            message=message,
            details=details or {},
        )


def normalize_proxy_input(proxy_url: str) -> str:
    """Normalize shorthand proxy strings (`ip:port`, `ip:port:user:pass`, `user:pass@ip:port`) into HTTP URL form."""
    cleaned = proxy_url.strip()
    if not cleaned:
        return ""
    if "://" in cleaned:
        return cleaned
    if cleaned.startswith("[") and "]:" in cleaned:
        host_bracket, rest = cleaned.split("]:", 1)
        host_v6 = host_bracket + "]"
        rest_parts = rest.split(":", 2)
        if len(rest_parts) == 1 and rest_parts[0].strip().isdigit():
            return f"http://{host_v6}:{rest_parts[0].strip()}"
        if len(rest_parts) == 3 and rest_parts[0].strip().isdigit() and rest_parts[1]:
            port, user, password = rest_parts[0].strip(), rest_parts[1], rest_parts[2]
            return f"http://{quote(user, safe='')}:{quote(password, safe='')}@{host_v6}:{port}"
    parts = cleaned.split(":", 3)
    if len(parts) == 4:
        host, port, user, password = parts[0].strip(), parts[1].strip(), parts[2], parts[3]
        if host and "@" not in host and port.isdigit() and user:
            return f"http://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"
    if "@" in cleaned:
        return f"http://{cleaned}"
    if len(parts) == 2:
        host, port = parts[0].strip(), parts[1].strip()
        if host and port.isdigit():
            return f"http://{host}:{port}"
    return cleaned


def validate_and_resolve_proxy(
    proxy_url: str,
    *,
    dns_resolver: DnsResolver | None = None,
) -> tuple[str, str]:
    """Validate proxy URL via SSOT `core.ssrf` and return `(cleaned_url, dial_url)` with HTTP IP pinning."""
    cleaned = normalize_proxy_input(proxy_url)
    if not cleaned:
        raise ProxySSRFError("Địa chỉ Proxy không được để trống.")

    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_PROXY_SCHEMES:
        raise ProxySSRFError(
            "Chỉ hỗ trợ Proxy giao thức http hoặc https (hoặc định dạng ip:port:user:pass).",
            details={"scheme": scheme},
        )

    host = ssrf._normalize_host(parsed.hostname or "")
    try:
        ssrf._check_blocked_hostname(host, cleaned)
    except ssrf.SSRFBlockedError as exc:
        raise ProxySSRFError(
            f"Địa chỉ Proxy '{host}' không được phép sử dụng." if host else "Địa chỉ Proxy thiếu máy chủ hoặc IP.",
            details={"host": host, "reason": exc.reason},
        ) from exc

    try:
        raw_port = parsed.port
    except ValueError as exc:
        raise ProxySSRFError("Cổng (port) của Proxy không hợp lệ.", details={"host": host}) from exc

    if raw_port is not None and not (1 <= raw_port <= 65535):
        raise ProxySSRFError(
            f"Cổng (port) '{raw_port}' của Proxy phải nằm trong khoảng 1–65535.",
            details={"host": host, "port": raw_port},
        )

    port = raw_port or (443 if scheme == "https" else 80)

    literal_ip = ssrf._parse_ip_literal(host)
    if literal_ip is not None:
        if not ssrf.is_public_ip(literal_ip):
            raise ProxySSRFError(
                f"Địa chỉ IP Proxy '{host}' thuộc dải mạng nội bộ không được phép sử dụng.",
                details={"host": host, "ip": str(literal_ip)},
            )
        return cleaned, cleaned

    if dns_resolver is None:
        try:
            resolved_ips = ssrf._resolve_and_verify_dns(host, port, cleaned)
        except ssrf.SSRFBlockedError as exc:
            raise ProxySSRFError(str(exc), details={"host": host, "reason": exc.reason}) from exc
    else:
        try:
            resolved_ips = dns_resolver(host, port)
        except OSError as exc:
            raise ProxySSRFError(
                f"Không tìm thấy địa chỉ máy chủ Proxy '{host}': {exc}",
                details={"host": host},
            ) from exc
        if not resolved_ips:
            raise ProxySSRFError(
                f"Máy chủ Proxy '{host}' không trả về địa chỉ IP hợp lệ.",
                details={"host": host},
            )

    validated_v4: list[str] = []
    validated_v6: list[str] = []
    for raw_ip in resolved_ips:
        try:
            ip_obj = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise ProxySSRFError(
                f"Địa chỉ IP của Proxy '{host}' không hợp lệ.",
                details={"host": host, "ip": raw_ip},
            ) from exc
        if not ssrf.is_public_ip(ip_obj):
            raise ProxySSRFError(
                f"Proxy '{host}' trỏ tới IP nội bộ ({raw_ip}) không được phép sử dụng.",
                details={"host": host, "ip": str(ip_obj)},
            )
        (validated_v4 if ip_obj.version == 4 else validated_v6).append(str(ip_obj))

    if scheme == "http":
        chosen_ip = validated_v4[0] if validated_v4 else validated_v6[0]
        ip_host = f"[{chosen_ip}]" if ":" in chosen_ip else chosen_ip
        auth_part = ""
        if parsed.username is not None:
            auth_part = quote(unquote(parsed.username), safe="")
            if parsed.password is not None:
                auth_part += ":" + quote(unquote(parsed.password), safe="")
            auth_part += "@"
        port_part = f":{raw_port}" if raw_port is not None else ""
        path_part = parsed.path or ""
        return cleaned, f"{scheme}://{auth_part}{ip_host}{port_part}{path_part}"

    return cleaned, cleaned


def validate_proxy_url(
    proxy_url: str,
    *,
    dns_resolver: DnsResolver | None = None,
) -> str:
    """Validate proxy URL scheme & post-DNS IP resolution against SSRF via shared `core.ssrf`."""
    cleaned, _ = validate_and_resolve_proxy(proxy_url, dns_resolver=dns_resolver)
    return cleaned
