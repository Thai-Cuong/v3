"""Dual-mode Egress Client (`pc_tunnel` via Desktop JSON-RPC + `proxy` via tls_client with SSRF post-DNS guard)."""

from __future__ import annotations

import asyncio
import base64
import importlib
import ipaddress
import json
import socket
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable
from urllib.parse import urlparse

from app.core.errors import AppError, ErrorCode
from app.services.shopee_headers import TlsProfile

ALLOWED_PROXY_SCHEMES = frozenset({"http", "https"})
DEFAULT_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")


class EgressInternalError(Exception):
    """Raised when a request fails internally BEFORE leaving the system (eligible for QuotaGuard.refund)."""

    def __init__(self, message: str, *, code: str = ErrorCode.BAD_REQUEST, status_code: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code


class ProxySSRFError(AppError):
    """Raised when a proxy URL targets a forbidden scheme or private/internal/link-local/loopback IP."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(
            status_code=400,
            code=ErrorCode.BAD_REQUEST,
            message=message,
            details=details or {},
        )


@dataclass
class EgressResponse:
    status_code: int
    final_url: str
    headers: dict[str, list[str]] = field(default_factory=dict)
    set_cookies: list[str] = field(default_factory=list)
    body_bytes: bytes = b""
    elapsed_ms: int = 0

    def text(self) -> str:
        return self.body_bytes.decode("utf-8", errors="replace")

    def json(self) -> Any:
        if not self.body_bytes:
            return {}
        return json.loads(self.body_bytes.decode("utf-8", errors="replace"))


@dataclass
class ProxyTestResult:
    ok: bool
    proxy_status: Literal["DIRECT", "OK", "ERROR", "UNCHECKED"]
    proxy_ip: str = ""
    proxy_country: str = ""
    proxy_isp: str = ""
    proxy_latency_ms: int | None = None
    error: str = ""


@runtime_checkable
class TunnelHubProtocol(Protocol):
    async def dispatch(
        self,
        *,
        user_id: uuid.UUID,
        action: str,
        payload: dict[str, Any],
        target_machine_id: str | None = None,
        timeout_sec: float = 30.0,
    ) -> dict[str, Any]: ...


DnsResolver = Callable[[str, int], list[str]]


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        return True
    return isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_NET


def _default_dns_resolve(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr and isinstance(sockaddr[0], str):
            ips.append(sockaddr[0])
    return ips


def validate_proxy_url(
    proxy_url: str,
    *,
    dns_resolver: DnsResolver | None = None,
) -> str:
    """Validate proxy URL scheme & post-DNS IP resolution against SSRF (blocks loopback/RFC1918/IMDS/link-local)."""
    cleaned = proxy_url.strip()
    if not cleaned:
        raise ProxySSRFError("Proxy URL không được để trống.")

    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_PROXY_SCHEMES:
        raise ProxySSRFError(
            f"Giao thức proxy '{scheme}' không được hỗ trợ. Chỉ chấp nhận http hoặc https.",
            details={"scheme": scheme},
        )

    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ProxySSRFError("Proxy URL thiếu địa chỉ máy chủ (hostname).")

    if host in ("localhost", "localhost.localdomain") or host.endswith(".local") or host.endswith(".internal"):
        raise ProxySSRFError(
            f"Proxy host '{host}' bị chặn bởi chính sách chống SSRF.",
            details={"host": host},
        )

    try:
        raw_port = parsed.port
    except ValueError as exc:
        raise ProxySSRFError(
            "Cổng (port) trong Proxy URL không hợp lệ.",
            details={"host": host},
        ) from exc

    if raw_port is not None and not (1 <= raw_port <= 65535):
        raise ProxySSRFError(
            f"Cổng (port) '{raw_port}' trong Proxy URL vượt quá phạm vi 1-65535.",
            details={"host": host, "port": raw_port},
        )

    port = raw_port or (443 if scheme == "https" else 80)

    # Direct IP literal check
    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if _is_forbidden_ip(literal_ip):
            raise ProxySSRFError(
                f"Địa chỉ IP proxy '{host}' thuộc dải nội bộ/cấm truy cập (chống SSRF).",
                details={"host": host, "ip": str(literal_ip)},
            )
        return cleaned

    # Post-DNS resolution check
    resolver = dns_resolver or _default_dns_resolve
    try:
        resolved_ips = resolver(host, port)
    except OSError as exc:
        raise ProxySSRFError(
            f"Không thể phân giải DNS cho máy chủ proxy '{host}': {exc}",
            details={"host": host},
        ) from exc

    if not resolved_ips:
        raise ProxySSRFError(
            f"Máy chủ proxy '{host}' không trả về địa chỉ IP hợp lệ.",
            details={"host": host},
        )

    for raw_ip in resolved_ips:
        try:
            ip_obj = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise ProxySSRFError(
                f"Địa chỉ IP phân giải không hợp lệ cho proxy '{host}'.",
                details={"host": host, "ip": raw_ip},
            ) from exc
        if _is_forbidden_ip(ip_obj):
            raise ProxySSRFError(
                f"Proxy '{host}' phân giải sang IP nội bộ/cấm truy cập ({raw_ip}) — bị chặn bởi SSRF guard.",
                details={"host": host, "ip": str(ip_obj)},
            )

    return cleaned


def _resolve_default_tunnel_hub() -> TunnelHubProtocol | None:
    try:
        mod = importlib.import_module("app.services.tunnel_hub")
        getter = getattr(mod, "get_tunnel_hub", None)
        if callable(getter):
            hub = getter()
            if hub is not None and isinstance(hub, TunnelHubProtocol):
                return hub
    except ImportError:
        return None
    return None


def _extract_set_cookies_from_tls_response(resp: Any) -> tuple[dict[str, list[str]], list[str]]:
    headers_map: dict[str, list[str]] = {}
    set_cookies: list[str] = []
    raw_headers = getattr(resp, "headers", None)
    if raw_headers is not None:
        items = raw_headers.items() if hasattr(raw_headers, "items") else []
        for k, v in items:
            key = str(k)
            vals = [str(item) for item in v] if isinstance(v, list) else [str(v)]
            headers_map.setdefault(key.lower(), []).extend(vals)
            if key.lower() == "set-cookie":
                set_cookies.extend(vals)
    return headers_map, set_cookies


def _sync_tls_client_request(
    *,
    method: str,
    url: str,
    headers: Sequence[tuple[str, str]],
    body_bytes: bytes | None,
    proxy_url: str,
    tls_profile: TlsProfile,
    follow_redirects: bool,
    timeout_sec: float,
) -> EgressResponse:
    import tls_client

    client_id: Literal["okhttp4_android_13", "chrome_120"] = (
        "chrome_120" if tls_profile == "standard" else "okhttp4_android_13"
    )

    session = tls_client.Session(
        client_identifier=client_id,
        random_tls_extension_order=True,
    )
    session.proxies = {"http": proxy_url, "https": proxy_url}

    header_dict: dict[str, str] = {}
    for k, v in headers:
        header_dict[k] = v

    t0 = time.monotonic()
    resp = session.execute_request(
        method=method.upper(),
        url=url,
        headers=header_dict,
        data=body_bytes if body_bytes else None,
        allow_redirects=follow_redirects,
        timeout_seconds=int(max(1, round(timeout_sec))),
    )
    elapsed_ms = int((time.monotonic() - t0) * 1000)

    headers_map, set_cookies = _extract_set_cookies_from_tls_response(resp)
    raw_content = getattr(resp, "content", b"")
    if isinstance(raw_content, str):
        body_out = raw_content.encode("utf-8")
    elif isinstance(raw_content, (bytes, bytearray)):
        body_out = bytes(raw_content)
    else:
        body_out = b""

    final_url = str(getattr(resp, "url", "") or url)
    status_code = int(getattr(resp, "status_code", 0) or 0)
    return EgressResponse(
        status_code=status_code,
        final_url=final_url,
        headers=headers_map,
        set_cookies=set_cookies,
        body_bytes=body_out,
        elapsed_ms=elapsed_ms,
    )


class EgressClient:
    """Routes outbound HTTP calls via user's Desktop PC (`pc_tunnel`) or validated `proxy` via `tls_client`."""

    def __init__(
        self,
        *,
        tunnel_hub: TunnelHubProtocol | None = None,
        dns_resolver: DnsResolver | None = None,
        tls_executor: Callable[..., EgressResponse] | None = None,
    ) -> None:
        self._tunnel_hub = tunnel_hub
        self._dns_resolver = dns_resolver
        self._tls_executor = tls_executor or _sync_tls_client_request

    def _get_tunnel_hub(self) -> TunnelHubProtocol | None:
        if self._tunnel_hub is not None:
            return self._tunnel_hub
        return _resolve_default_tunnel_hub()

    async def request(
        self,
        *,
        user_id: uuid.UUID,
        egress_mode: Literal["pc_tunnel", "proxy"],
        method: str,
        url: str,
        headers: Sequence[tuple[str, str]],
        body_bytes: bytes | None = None,
        tls_profile: TlsProfile = "okhttp4_h1",
        proxy_url: str | None = None,
        target_machine_id: str | None = None,
        follow_redirects: bool = False,
        timeout_sec: float = 25.0,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    ) -> EgressResponse:
        if egress_mode == "pc_tunnel":
            return await self._request_via_pc_tunnel(
                user_id=user_id,
                method=method,
                url=url,
                headers=headers,
                body_bytes=body_bytes,
                tls_profile=tls_profile,
                target_machine_id=target_machine_id,
                follow_redirects=follow_redirects,
                timeout_sec=timeout_sec,
                max_response_bytes=max_response_bytes,
            )

        if egress_mode == "proxy":
            return await self._request_via_proxy(
                method=method,
                url=url,
                headers=headers,
                body_bytes=body_bytes,
                proxy_url=proxy_url or "",
                tls_profile=tls_profile,
                follow_redirects=follow_redirects,
                timeout_sec=timeout_sec,
                max_response_bytes=max_response_bytes,
            )

        raise EgressInternalError(f"Chế độ egress không hợp lệ: {egress_mode}")

    async def _request_via_pc_tunnel(
        self,
        *,
        user_id: uuid.UUID,
        method: str,
        url: str,
        headers: Sequence[tuple[str, str]],
        body_bytes: bytes | None,
        tls_profile: TlsProfile,
        target_machine_id: str | None,
        follow_redirects: bool,
        timeout_sec: float,
        max_response_bytes: int,
    ) -> EgressResponse:
        hub = self._get_tunnel_hub()
        if hub is None:
            raise EgressInternalError(
                "Chưa bật ShopeeVideo.exe trên máy tính (Desktop Tunnel chưa khả dụng).",
                status_code=503,
            )

        body_b64 = base64.b64encode(body_bytes).decode("ascii") if body_bytes else ""
        payload: dict[str, Any] = {
            "method": method.upper(),
            "url": url,
            "headers": [[k, v] for k, v in headers],
            "body_b64": body_b64,
            "tls_profile": tls_profile,
            "follow_redirects": follow_redirects,
            "timeout_sec": int(max(1, round(timeout_sec))),
            "max_response_bytes": max_response_bytes,
        }

        try:
            res = await hub.dispatch(
                user_id=user_id,
                action="http_proxy",
                payload=payload,
                target_machine_id=target_machine_id,
                timeout_sec=timeout_sec + 5.0,
            )
        except AppError:
            raise
        except Exception as exc:
            raise EgressInternalError(
                f"Không thể gửi yêu cầu qua ShopeeVideo.exe: {exc}",
                status_code=503,
            ) from exc

        if isinstance(res, dict) and res.get("ok") is False:
            err_msg = str(res.get("error") or "ShopeeVideo.exe trả lỗi không xác định.")
            raise EgressInternalError(err_msg, status_code=502)

        data = res.get("data", res) if isinstance(res, dict) else {}
        if not isinstance(data, dict):
            raise EgressInternalError("Phản hồi http_proxy từ ShopeeVideo.exe không đúng định dạng.", status_code=502)

        raw_b64 = str(data.get("body_b64") or "")
        decoded_body = base64.b64decode(raw_b64) if raw_b64 else b""

        raw_headers = data.get("headers") or {}
        norm_headers: dict[str, list[str]] = {}
        if isinstance(raw_headers, dict):
            for k, v in raw_headers.items():
                if isinstance(v, list):
                    norm_headers[str(k).lower()] = [str(x) for x in v]
                else:
                    norm_headers[str(k).lower()] = [str(v)]

        raw_cookies = data.get("set_cookies") or []
        set_cookies = [str(c) for c in raw_cookies] if isinstance(raw_cookies, list) else []

        return EgressResponse(
            status_code=int(data.get("status_code") or 0),
            final_url=str(data.get("final_url") or url),
            headers=norm_headers,
            set_cookies=set_cookies,
            body_bytes=decoded_body,
            elapsed_ms=int(data.get("elapsed_ms") or 0),
        )

    async def _request_via_proxy(
        self,
        *,
        method: str,
        url: str,
        headers: Sequence[tuple[str, str]],
        body_bytes: bytes | None,
        proxy_url: str,
        tls_profile: TlsProfile,
        follow_redirects: bool,
        timeout_sec: float,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    ) -> EgressResponse:
        if max_response_bytes <= 0:
            raise ValueError("max_response_bytes must be positive")
        validated_proxy = await asyncio.to_thread(
            validate_proxy_url,
            proxy_url,
            dns_resolver=self._dns_resolver,
        )
        resp = await asyncio.to_thread(
            self._tls_executor,
            method=method,
            url=url,
            headers=list(headers),
            body_bytes=body_bytes,
            proxy_url=validated_proxy,
            tls_profile=tls_profile,
            follow_redirects=follow_redirects,
            timeout_sec=timeout_sec,
        )
        if len(resp.body_bytes) > max_response_bytes:
            raise EgressInternalError(
                f"Phản hồi qua proxy ({len(resp.body_bytes)} bytes) vượt quá giới hạn tối đa ({max_response_bytes} bytes).",
                code=ErrorCode.BAD_REQUEST,
                status_code=502,
            )
        return resp

    async def test_proxy(
        self,
        proxy_url: str,
        *,
        timeout_sec: float = 10.0,
    ) -> ProxyTestResult:
        """Validate proxy against SSRF guard and probe public IP/country/ISP/latency."""
        validated_proxy = await asyncio.to_thread(
            validate_proxy_url,
            proxy_url,
            dns_resolver=self._dns_resolver,
        )
        t0 = time.monotonic()
        try:
            resp = await asyncio.to_thread(
                self._tls_executor,
                method="GET",
                url="https://ipwho.is/",
                headers=[("Accept", "application/json"), ("User-Agent", "okhttp/3.12.4")],
                body_bytes=None,
                proxy_url=validated_proxy,
                tls_profile="okhttp4_h1",
                follow_redirects=False,
                timeout_sec=timeout_sec,
            )
            elapsed = resp.elapsed_ms or int((time.monotonic() - t0) * 1000)
            if resp.status_code != 200:
                return ProxyTestResult(
                    ok=False,
                    proxy_status="ERROR",
                    proxy_latency_ms=elapsed,
                    error=f"Proxy trả về HTTP {resp.status_code}",
                )
            data = resp.json()
            if not isinstance(data, dict):
                return ProxyTestResult(
                    ok=False,
                    proxy_status="ERROR",
                    proxy_latency_ms=elapsed,
                    error="Phản hồi kiểm tra IP không hợp lệ.",
                )
            raw_conn = data.get("connection")
            conn: dict[str, Any] = raw_conn if isinstance(raw_conn, dict) else {}
            return ProxyTestResult(
                ok=True,
                proxy_status="OK",
                proxy_ip=str(data.get("ip") or ""),
                proxy_country=str(data.get("country_code") or data.get("country") or ""),
                proxy_isp=str(conn.get("isp") or data.get("isp") or ""),
                proxy_latency_ms=elapsed,
            )
        except Exception as exc:
            elapsed = int((time.monotonic() - t0) * 1000)
            return ProxyTestResult(
                ok=False,
                proxy_status="ERROR",
                proxy_latency_ms=elapsed,
                error=str(exc),
            )
