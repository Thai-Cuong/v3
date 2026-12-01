"""Async persistent TCP newline-delimited JSON client for the Shopee Signer Pool (:9091)."""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from app.core.config import Settings, get_settings

_MAX_LINE_BYTES = 16 * 1024 * 1024
_DEFAULT_CONNECT_TIMEOUT = 5.0
_DEFAULT_RPC_TIMEOUT = 30.0
_PROVISION_RPC_TIMEOUT = 95.0


class SignerClientError(RuntimeError):
    """Raised when the Signer Pool TCP RPC fails or returns `ok=False`."""

    def __init__(self, message: str, *, code: str = "signer_error") -> None:
        super().__init__(message)
        self.code = code


class SignerClient:
    """Persistent newline-delimited JSON TCP client for `signer-pool/pool_server.py`."""

    def __init__(
        self,
        *,
        host: str | None = None,
        port: int | None = None,
        secret: str | None = None,
        connect_timeout: float = _DEFAULT_CONNECT_TIMEOUT,
        read_timeout: float = _DEFAULT_RPC_TIMEOUT,
        settings: Settings | None = None,
    ) -> None:
        self._explicit_host = host
        self._explicit_port = port
        self._explicit_secret = secret
        self._settings = settings
        self._connect_timeout = connect_timeout
        self._read_timeout = read_timeout

        self._lock = asyncio.Lock()
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None

    def _resolve_endpoint(self) -> tuple[str, int, str]:
        cfg = self._settings or get_settings()
        host = (
            self._explicit_host
            or os.getenv("SVS_SIGNER_HOST", "").strip()
            or cfg.signer_pool_host
        )
        port_raw = os.getenv("SVS_SIGNER_PORT", "").strip()
        port = (
            self._explicit_port
            if self._explicit_port is not None
            else (int(port_raw) if port_raw.isdigit() else cfg.signer_pool_port)
        )
        secret = (
            self._explicit_secret
            if self._explicit_secret is not None
            else (
                os.getenv("SIGNER_POOL_SECRET", "").strip()
                or os.getenv("SVS_SIGNER_SECRET", "").strip()
                or cfg.signer_pool_secret
            )
        )
        return host, port, secret

    async def _ensure_connected(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if self._reader is not None and self._writer is not None and not self._writer.is_closing():
            return self._reader, self._writer

        await self._close_unlocked()
        host, port, _ = self._resolve_endpoint()
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, limit=_MAX_LINE_BYTES),
            timeout=self._connect_timeout,
        )
        self._reader = reader
        self._writer = writer
        return reader, writer

    async def _close_unlocked(self) -> None:
        writer = self._writer
        self._reader = None
        self._writer = None
        if writer is not None:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def close(self) -> None:
        async with self._lock:
            await self._close_unlocked()

    async def _send_rpc(
        self,
        payload: dict[str, Any],
        *,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        rpc_timeout = timeout_sec if timeout_sec is not None else self._read_timeout
        _, _, secret = self._resolve_endpoint()
        req = dict(payload)
        if secret:
            req["secret"] = secret
        encoded = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")

        async with self._lock:
            last_exc: Exception | None = None
            for attempt in range(2):
                try:
                    reader, writer = await self._ensure_connected()
                    writer.write(encoded)
                    await asyncio.wait_for(writer.drain(), timeout=self._connect_timeout)
                    raw_line = await asyncio.wait_for(reader.readline(), timeout=rpc_timeout)
                    if not raw_line:
                        raise ConnectionResetError("Signer pool closed TCP connection unexpectedly")
                    parsed = json.loads(raw_line.decode("utf-8"))
                    if not isinstance(parsed, dict):
                        raise SignerClientError("Signer pool returned non-object JSON response")
                    return parsed
                except (ConnectionError, BrokenPipeError, OSError) as exc:
                    last_exc = exc
                    await self._close_unlocked()
                    if attempt == 1:
                        raise SignerClientError(
                            f"Signer pool TCP connection failed: {exc}",
                            code="signer_connection_failed",
                        ) from exc
                except TimeoutError as exc:
                    await self._close_unlocked()
                    raise SignerClientError(
                        f"Signer pool RPC timed out after {rpc_timeout:.1f}s",
                        code="signer_timeout",
                    ) from exc
                except json.JSONDecodeError as exc:
                    await self._close_unlocked()
                    raise SignerClientError(
                        f"Signer pool returned invalid JSON: {exc}",
                        code="signer_invalid_json",
                    ) from exc

            raise SignerClientError(f"Signer pool RPC failed: {last_exc}", code="signer_error")

    async def health(self) -> dict[str, Any]:
        return await self._send_rpc({"action": "health"}, timeout_sec=10.0)

    async def list_profiles(self, limit: int = 200) -> list[dict[str, Any]]:
        clamped = max(1, min(1000, int(limit)))
        resp = await self._send_rpc({"action": "list_profiles", "limit": clamped}, timeout_sec=15.0)
        if not resp.get("ok"):
            raise SignerClientError(str(resp.get("error") or "list_profiles_failed"), code="list_profiles_failed")
        profiles = resp.get("profiles")
        if not isinstance(profiles, list):
            return []
        return [dict(item) for item in profiles if isinstance(item, dict)]

    async def sign_request(
        self,
        *,
        profile_name: str,
        url: str,
        body_b64: str = "",
    ) -> dict[str, Any]:
        resp = await self._send_rpc(
            {
                "action": "sign_request",
                "input": {
                    "profile_name": profile_name,
                    "url": url,
                    "body_b64": body_b64,
                },
            },
            timeout_sec=self._read_timeout,
        )
        if not resp.get("ok"):
            err = str(resp.get("error") or "sign_request_failed")
            raise SignerClientError(err, code=err)
        return resp

    async def provision_profile(
        self,
        *,
        profile_name: str,
        seed_id: str | int,
        hw_key: str = "auto",
        spc_f: str = "",
    ) -> dict[str, Any]:
        resp = await self._send_rpc(
            {
                "action": "provision_profile",
                "input": {
                    "profile_name": profile_name,
                    "seed_id": seed_id,
                    "hw_key": hw_key,
                    "spc_f": spc_f,
                },
            },
            timeout_sec=_PROVISION_RPC_TIMEOUT,
        )
        if not resp.get("ok"):
            err = str(resp.get("error") or "provision_profile_failed")
            raise SignerClientError(err, code=err)
        return resp


_signer_client: SignerClient | None = None


def get_signer_client() -> SignerClient:
    global _signer_client
    if _signer_client is None:
        _signer_client = SignerClient()
    return _signer_client


async def close_signer_client() -> None:
    global _signer_client
    if _signer_client is not None:
        await _signer_client.close()
        _signer_client = None
