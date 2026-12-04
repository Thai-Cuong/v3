"""Dual-mode Egress Client (`pc_tunnel` via Desktop JSON-RPC + `proxy` via tls_client with shared `core/ssrf.py`)."""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import importlib
import json
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

from app.core.errors import AppError, ErrorCode
from app.services.infra.proxy_validator import (
    ALLOWED_PROXY_SCHEMES,
    DnsResolver,
    ProxySSRFError,
    normalize_proxy_input,
    validate_proxy_url,
)
from app.services.infra.proxy_validator import (
    validate_and_resolve_proxy as _validate_and_resolve_proxy,
)

TlsProfile = Literal["okhttp4_h1", "okhttp4_h2", "standard"]
DEFAULT_MAX_RESPONSE_BYTES = 8 * 1024 * 1024

__all__ = [
    "ALLOWED_PROXY_SCHEMES",
    "DEFAULT_MAX_RESPONSE_BYTES",
    "DnsResolver",
    "EgressClient",
    "EgressInternalError",
    "EgressResponse",
    "ProxySSRFError",
    "ProxyTestResult",
    "TlsProfile",
    "TunnelHubProtocol",
    "normalize_proxy_input",
    "validate_proxy_url",
]


class EgressInternalError(Exception):
    """Raised when a request fails internally BEFORE leaving the system (eligible for QuotaGuard.refund)."""

    def __init__(self, message: str, *, code: str = ErrorCode.BAD_REQUEST, status_code: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code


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


def _resolve_default_tunnel_hub() -> TunnelHubProtocol | None:
    try:
        mod = importlib.import_module("app.services.infra.tunnel_hub")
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
    try:
        session.proxies = {"http": proxy_url, "https": proxy_url}
        header_dict = {k: v for k, v in headers}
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
        return EgressResponse(
            status_code=int(getattr(resp, "status_code", 0) or 0),
            final_url=str(getattr(resp, "url", "") or url),
            headers=headers_map,
            set_cookies=set_cookies,
            body_bytes=body_out,
            elapsed_ms=elapsed_ms,
        )
    finally:
        with contextlib.suppress(Exception):
            session.close()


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
                "App máy tính chưa kết nối. Hãy mở ShopeeVideo.exe.",
                status_code=503,
            )
        payload: dict[str, Any] = {
            "method": method.upper(),
            "url": url,
            "headers": [[k, v] for k, v in headers],
            "body_b64": base64.b64encode(body_bytes).decode("ascii") if body_bytes else "",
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
            raise EgressInternalError(str(res.get("error") or "ShopeeVideo.exe trả lỗi không xác định."), status_code=502)

        data = res.get("data", res) if isinstance(res, dict) else {}
        if not isinstance(data, dict):
            raise EgressInternalError("Phản hồi http_proxy từ ShopeeVideo.exe không đúng định dạng.", status_code=502)

        raw_b64 = str(data.get("body_b64") or "")
        if raw_b64:
            max_b64_len = ((max_response_bytes + 2) // 3) * 4 + 64
            if len(raw_b64) > max_b64_len:
                raise EgressInternalError(
                    f"Phản hồi qua ShopeeVideo.exe vượt quá giới hạn tối đa ({max_response_bytes} bytes).",
                    code=ErrorCode.BAD_REQUEST,
                    status_code=502,
                )
            try:
                decoded_body = base64.b64decode(raw_b64, validate=False)
            except (binascii.Error, ValueError) as exc:
                raise EgressInternalError(
                    "Phản hồi body_b64 từ ShopeeVideo.exe không hợp lệ.",
                    code=ErrorCode.BAD_REQUEST,
                    status_code=502,
                ) from exc
            if len(decoded_body) > max_response_bytes:
                raise EgressInternalError(
                    f"Phản hồi qua ShopeeVideo.exe ({len(decoded_body)} bytes) vượt quá giới hạn tối đa ({max_response_bytes} bytes).",
                    code=ErrorCode.BAD_REQUEST,
                    status_code=502,
                )
        else:
            decoded_body = b""

        raw_headers = data.get("headers") or {}
        norm_headers: dict[str, list[str]] = {}
        if isinstance(raw_headers, dict):
            for k, v in raw_headers.items():
                norm_headers[str(k).lower()] = [str(x) for x in v] if isinstance(v, list) else [str(v)]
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
        _, dial_proxy_url = await asyncio.to_thread(
            _validate_and_resolve_proxy,
            proxy_url,
            dns_resolver=self._dns_resolver,
        )
        try:
            resp = await asyncio.to_thread(
                self._tls_executor,
                method=method,
                url=url,
                headers=list(headers),
                body_bytes=body_bytes,
                proxy_url=dial_proxy_url,
                tls_profile=tls_profile,
                follow_redirects=follow_redirects,
                timeout_sec=timeout_sec,
            )
        except (AppError, EgressInternalError):
            raise
        except Exception as exc:
            raise EgressInternalError(
                f"Lỗi kết nối qua Proxy: {exc}",
                code=ErrorCode.BAD_REQUEST,
                status_code=502,
            ) from exc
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
        _, validated_proxy = await asyncio.to_thread(
            _validate_and_resolve_proxy,
            proxy_url,
            dns_resolver=self._dns_resolver,
        )
        t0 = time.monotonic()
        probe_urls = (
            "https://ipwho.is/",
            "https://api4.ipify.org?format=json",
            "https://api.ipify.org?format=json",
        )
        last_error = "Không lấy được IP từ Proxy."
        last_elapsed: int | None = None
        for probe_url in probe_urls:
            try:
                resp = await asyncio.to_thread(
                    self._tls_executor,
                    method="GET",
                    url=probe_url,
                    headers=[("Accept", "application/json"), ("User-Agent", "okhttp/3.12.4")],
                    body_bytes=None,
                    proxy_url=validated_proxy,
                    tls_profile="okhttp4_h1",
                    follow_redirects=False,
                    timeout_sec=timeout_sec,
                )
                elapsed = resp.elapsed_ms or int((time.monotonic() - t0) * 1000)
                last_elapsed = elapsed
                if resp.status_code != 200:
                    last_error = f"Proxy trả về HTTP {resp.status_code}"
                    continue
                data = resp.json()
                if not isinstance(data, dict):
                    last_error = "Phản hồi kiểm tra IP không hợp lệ."
                    continue
                if data.get("success") is False:
                    last_error = str(data.get("message") or "Dịch vụ kiểm tra IP từ chối yêu cầu.")
                    continue
                ip_val = str(data.get("ip") or "").strip()
                if not ip_val:
                    last_error = "Không đọc được địa chỉ IP từ phản hồi."
                    continue
                raw_conn = data.get("connection")
                conn: dict[str, Any] = raw_conn if isinstance(raw_conn, dict) else {}
                country_str = str(data.get("country_code") or data.get("country") or "").strip()
                city_str = str(data.get("city") or "").strip()
                region_str = str(data.get("region") or "").strip()
                loc_str = city_str or region_str
                if loc_str and country_str and loc_str.lower() != country_str.lower():
                    country_str = f"{loc_str}, {country_str}"
                elif loc_str and not country_str:
                    country_str = loc_str
                return ProxyTestResult(
                    ok=True,
                    proxy_status="OK",
                    proxy_ip=ip_val,
                    proxy_country=country_str,
                    proxy_isp=str(conn.get("isp") or data.get("isp") or ""),
                    proxy_latency_ms=elapsed,
                )
            except Exception as exc:
                last_elapsed = int((time.monotonic() - t0) * 1000)
                last_error = str(exc)

        return ProxyTestResult(
            ok=False,
            proxy_status="ERROR",
            proxy_latency_ms=last_elapsed,
            error=last_error,
        )

    async def check_pc_ip(
        self,
        *,
        user_id: uuid.UUID,
        target_machine_id: str | None = None,
        timeout_sec: float = 12.0,
    ) -> ProxyTestResult:
        """Query the user's live PC public IP strictly via ShopeeVideo.exe (never falls back when offline)."""
        hub = self._get_tunnel_hub()
        if hub is None:
            return ProxyTestResult(ok=False, proxy_status="DIRECT", error="DESKTOP_OFFLINE")

        t0 = time.monotonic()
        try:
            res = await hub.dispatch(
                user_id=user_id,
                action="check_ip",
                payload={},
                target_machine_id=target_machine_id,
                timeout_sec=timeout_sec,
            )
        except AppError as exc:
            if exc.code == ErrorCode.DESKTOP_OFFLINE or exc.status_code == 503:
                return ProxyTestResult(ok=False, proxy_status="DIRECT", error="DESKTOP_OFFLINE")
            return ProxyTestResult(ok=False, proxy_status="DIRECT", error=exc.message)
        except Exception as exc:
            msg = str(exc)
            lower = msg.lower()
            if "offline" in lower or "chưa kết nối" in lower or "không có máy tính" in lower:
                return ProxyTestResult(ok=False, proxy_status="DIRECT", error="DESKTOP_OFFLINE")
            return ProxyTestResult(ok=False, proxy_status="DIRECT", error=msg)

        elapsed = int((time.monotonic() - t0) * 1000)
        data = res.get("data", res) if isinstance(res, dict) else {}
        if not isinstance(data, dict):
            return ProxyTestResult(ok=False, proxy_status="DIRECT", error="Phản hồi kiểm tra IP không hợp lệ.")
        ip_val = str(data.get("ip") or "").strip()
        if not ip_val:
            return ProxyTestResult(ok=False, proxy_status="DIRECT", error="Không lấy được IP máy tính.")
        raw_lat = data.get("latency_ms")
        latency = int(raw_lat) if isinstance(raw_lat, (int, float)) else elapsed
        return ProxyTestResult(
            ok=True,
            proxy_status="DIRECT",
            proxy_ip=ip_val,
            proxy_country=str(data.get("country") or ""),
            proxy_isp=str(data.get("isp") or ""),
            proxy_latency_ms=latency,
        )
