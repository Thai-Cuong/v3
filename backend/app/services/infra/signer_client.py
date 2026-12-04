"""Async pooled persistent TCP newline-delimited JSON client for the Shopee Signer Pool (:9091)."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from typing import Any, Literal

from app.core.config import Settings, get_settings
from app.core.logging import get_correlation_id

_MAX_LINE_BYTES = 16 * 1024 * 1024
_DEFAULT_CONNECT_TIMEOUT = 5.0
_DEFAULT_RPC_TIMEOUT = 30.0
_PROVISION_RPC_TIMEOUT = 95.0
_DEFAULT_POOL_SIZE = 4


class SignerClientError(RuntimeError):
    """Raised when the Signer Pool TCP RPC fails or returns `ok=False`."""

    def __init__(self, message: str, *, code: str = "signer_error") -> None:
        super().__init__(message)
        self.code = code


class _SignerConnection:
    """Single persistent TCP newline-delimited JSON connection to `signer-pool`."""

    __slots__ = ("reader", "writer")

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer

    def is_usable(self) -> bool:
        return not self.writer.is_closing() and not self.reader.at_eof()

    async def close(self) -> None:
        try:
            self.writer.close()
            await self.writer.wait_closed()
        except Exception:
            pass


class SignerClient:
    """Pooled persistent TCP client for `signer-pool/pool_server.py`."""

    def __init__(
        self,
        *,
        host: str | None = None,
        port: int | None = None,
        secret: str | None = None,
        connect_timeout: float = _DEFAULT_CONNECT_TIMEOUT,
        read_timeout: float = _DEFAULT_RPC_TIMEOUT,
        pool_size: int = _DEFAULT_POOL_SIZE,
        settings: Settings | None = None,
    ) -> None:
        self._explicit_host = host
        self._explicit_port = port
        self._explicit_secret = secret
        self._settings = settings
        self._connect_timeout = connect_timeout
        self._read_timeout = read_timeout
        self._pool_size = max(1, int(pool_size))

        self._sign_sem = asyncio.Semaphore(self._pool_size)
        self._sign_pool: asyncio.Queue[_SignerConnection] = asyncio.Queue(maxsize=self._pool_size)

        self._provision_lock = asyncio.Lock()
        self._provision_conn: _SignerConnection | None = None
        self._closed = False

    @property
    def pool_size(self) -> int:
        return self._pool_size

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

    async def _open_connection(self) -> _SignerConnection:
        host, port, _ = self._resolve_endpoint()
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, limit=_MAX_LINE_BYTES),
            timeout=self._connect_timeout,
        )
        return _SignerConnection(reader, writer)

    async def _acquire_pooled_connection(self) -> _SignerConnection:
        while True:
            try:
                conn = self._sign_pool.get_nowait()
            except asyncio.QueueEmpty:
                return await self._open_connection()
            if conn.is_usable():
                return conn
            await conn.close()

    async def _release_pooled_connection(self, conn: _SignerConnection | None) -> None:
        if conn is None:
            return
        if not self._closed and conn.is_usable():
            try:
                self._sign_pool.put_nowait(conn)
                return
            except asyncio.QueueFull:
                pass
        await conn.close()

    async def _exchange_on_connection(
        self,
        conn: _SignerConnection,
        encoded: bytes,
        rpc_timeout: float,
        *,
        expected_req_id: str | None = None,
    ) -> dict[str, Any]:
        conn.writer.write(encoded)
        await asyncio.wait_for(conn.writer.drain(), timeout=self._connect_timeout)
        raw_line = await asyncio.wait_for(conn.reader.readline(), timeout=rpc_timeout)
        if not raw_line:
            raise ConnectionResetError("Signer pool closed TCP connection unexpectedly")
        parsed = json.loads(raw_line.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise SignerClientError("Signer pool returned non-object JSON response")
        if expected_req_id is not None:
            got_req_id = parsed.get("req_id")
            if got_req_id is not None and str(got_req_id) != expected_req_id:
                raise SignerClientError(
                    f"Signer pool response req_id mismatch (expected={expected_req_id}, got={got_req_id})",
                    code="signer_desync",
                )
        return parsed

    async def _send_via_sign_pool(
        self,
        encoded: bytes,
        rpc_timeout: float,
        *,
        expected_req_id: str | None = None,
    ) -> dict[str, Any]:
        async with self._sign_sem:
            last_exc: Exception | None = None
            conn: _SignerConnection | None = None
            completed = False
            try:
                for attempt in range(2):
                    try:
                        if conn is None:
                            conn = await (self._acquire_pooled_connection() if attempt == 0 else self._open_connection())
                        resp = await self._exchange_on_connection(
                            conn,
                            encoded,
                            rpc_timeout,
                            expected_req_id=expected_req_id,
                        )
                        completed = True
                        return resp
                    except TimeoutError as exc:
                        if conn is not None:
                            await conn.close()
                            conn = None
                        raise SignerClientError(
                            f"Signer pool RPC timed out after {rpc_timeout:.1f}s",
                            code="signer_timeout",
                        ) from exc
                    except (ConnectionError, BrokenPipeError, OSError) as exc:
                        last_exc = exc
                        if conn is not None:
                            await conn.close()
                            conn = None
                        if attempt == 1:
                            raise SignerClientError(
                                f"Signer pool TCP connection failed: {exc}",
                                code="signer_connection_failed",
                            ) from exc
                    except json.JSONDecodeError as exc:
                        if conn is not None:
                            await conn.close()
                            conn = None
                        raise SignerClientError(
                            f"Signer pool returned invalid JSON: {exc}",
                            code="signer_invalid_json",
                        ) from exc
                    except (UnicodeDecodeError, ValueError, SignerClientError):
                        if conn is not None:
                            await conn.close()
                            conn = None
                        raise
                raise SignerClientError(f"Signer pool RPC failed: {last_exc}", code="signer_error")
            finally:
                if conn is not None:
                    if completed and conn.is_usable():
                        await self._release_pooled_connection(conn)
                    else:
                        await conn.close()

    async def _send_via_provision_channel(
        self,
        encoded: bytes,
        rpc_timeout: float,
        *,
        expected_req_id: str | None = None,
    ) -> dict[str, Any]:
        async with self._provision_lock:
            last_exc: Exception | None = None
            completed = False
            try:
                for attempt in range(2):
                    try:
                        if self._provision_conn is None or not self._provision_conn.is_usable():
                            if self._provision_conn is not None:
                                await self._provision_conn.close()
                                self._provision_conn = None
                            self._provision_conn = await self._open_connection()
                        resp = await self._exchange_on_connection(
                            self._provision_conn,
                            encoded,
                            rpc_timeout,
                            expected_req_id=expected_req_id,
                        )
                        completed = True
                        return resp
                    except TimeoutError as exc:
                        if self._provision_conn is not None:
                            await self._provision_conn.close()
                            self._provision_conn = None
                        raise SignerClientError(
                            f"Signer pool RPC timed out after {rpc_timeout:.1f}s",
                            code="signer_timeout",
                        ) from exc
                    except (ConnectionError, BrokenPipeError, OSError) as exc:
                        last_exc = exc
                        if self._provision_conn is not None:
                            await self._provision_conn.close()
                            self._provision_conn = None
                        if attempt == 1:
                            raise SignerClientError(
                                f"Signer pool TCP connection failed: {exc}",
                                code="signer_connection_failed",
                            ) from exc
                    except json.JSONDecodeError as exc:
                        if self._provision_conn is not None:
                            await self._provision_conn.close()
                            self._provision_conn = None
                        raise SignerClientError(
                            f"Signer pool returned invalid JSON: {exc}",
                            code="signer_invalid_json",
                        ) from exc
                    except (UnicodeDecodeError, ValueError, SignerClientError):
                        if self._provision_conn is not None:
                            await self._provision_conn.close()
                            self._provision_conn = None
                        raise
                raise SignerClientError(f"Signer pool RPC failed: {last_exc}", code="signer_error")
            finally:
                if not completed and self._provision_conn is not None:
                    bad_conn = self._provision_conn
                    self._provision_conn = None
                    await bad_conn.close()

    async def close(self) -> None:
        self._closed = True
        while True:
            try:
                conn = self._sign_pool.get_nowait()
            except asyncio.QueueEmpty:
                break
            await conn.close()
        async with self._provision_lock:
            if self._provision_conn is not None:
                await self._provision_conn.close()
                self._provision_conn = None

    async def _send_rpc(
        self,
        payload: dict[str, Any],
        *,
        timeout_sec: float | None = None,
        channel: Literal["sign", "provision"] = "sign",
    ) -> dict[str, Any]:
        rpc_timeout = timeout_sec if timeout_sec is not None else self._read_timeout
        _, _, secret = self._resolve_endpoint()
        req_id = uuid.uuid4().hex[:16]
        req = dict(payload)
        req["req_id"] = req_id
        cid = get_correlation_id()
        if cid:
            req["correlation_id"] = cid
        if secret:
            req["secret"] = secret
        encoded = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")

        if channel == "provision":
            return await self._send_via_provision_channel(encoded, rpc_timeout, expected_req_id=req_id)
        return await self._send_via_sign_pool(encoded, rpc_timeout, expected_req_id=req_id)

    async def health(self) -> dict[str, Any]:
        return await self._send_rpc({"action": "health"}, timeout_sec=10.0, channel="sign")

    async def list_templates(self) -> list[dict[str, Any]]:
        """Query SSOT hardware templates catalog from `signer-pool` (`action=list_templates`)."""
        resp = await self._send_rpc(
            {"action": "list_templates"},
            timeout_sec=10.0,
            channel="sign",
        )
        if not resp.get("ok"):
            raise SignerClientError(str(resp.get("error") or "list_templates_failed"), code="list_templates_failed")
        templates = resp.get("templates")
        if not isinstance(templates, list):
            return []
        return [dict(item) for item in templates if isinstance(item, dict)]

    async def list_profiles(self, limit: int = 200) -> list[dict[str, Any]]:
        clamped = max(1, min(1000, int(limit)))
        resp = await self._send_rpc(
            {"action": "list_profiles", "limit": clamped},
            timeout_sec=15.0,
            channel="sign",
        )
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
            channel="sign",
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
            channel="provision",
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
