#!/usr/bin/env python3
"""Shopee Video Studio V3 — Hardened Multi-Process Shopee Signer Pool TCP JSON Server (100% 3-Layer 76B)."""

from __future__ import annotations

import asyncio
import hmac
import json
import platform
import secrets
import sys
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Any

POOL_DIR = Path(__file__).resolve().parent
if str(POOL_DIR) not in sys.path:
    sys.path.insert(0, str(POOL_DIR))

import config  # noqa: E402
import workers  # noqa: E402
from profiles import list_template_summaries  # noqa: E402

config.configure_utf8_stdio()
_CFG = config.load_config()

SIGNER_WORKERS = _CFG.signer_workers
PROVISION_WORKERS = _CFG.provision_workers
MAX_TCP_CONNS = _CFG.max_tcp_conns
MAX_AUTH_FAILURES_PER_CONN = config.MAX_AUTH_FAILURES_PER_CONN
SIGNER_HOST = _CFG.signer_host
SIGNER_PORT = _CFG.signer_port
SIGNER_SECRET = _CFG.signer_secret
ROOTFS_PATH = _CFG.rootfs_path
PROFILES_DIR = _CFG.profiles_dir
SIGNER_SRC_DIR = _CFG.signer_src_dir
MAX_SIGNS_PER_WORKER = _CFG.max_signs_per_worker
MAX_PROVISIONS_PER_WORKER = _CFG.max_provisions_per_worker
WORKER_TIMEOUT_SEC = _CFG.worker_timeout_sec
PROVISION_TIMEOUT_SEC = _CFG.provision_timeout_sec
IDLE_CONN_TIMEOUT_SEC = _CFG.idle_conn_timeout_sec
MAX_URL_LEN = config.MAX_URL_LEN
MAX_BODY_BYTES = config.MAX_BODY_BYTES
STREAM_READER_LIMIT_BYTES = config.STREAM_READER_LIMIT_BYTES
REQUIRED_B1_LEN = config.REQUIRED_B1_LEN

# Backward-compatible aliases for unit/acceptance tests importing pool_server directly.
_MAX_SEED_ID_32 = workers._MAX_SEED_ID_32
_configure_utf8_stdio = config.configure_utf8_stdio
_decode_device_token_b1_len = workers.decode_device_token_b1_len
_find_so_path = workers.find_so_path
_ping_worker = workers.ping_worker
_sanitize_profile_name = workers.sanitize_profile_name
_sanitize_provision_response = workers.sanitize_provision_response
_validate_body = workers.validate_body
_validate_provision_hw_key = workers.validate_provision_hw_key
_validate_seed_id = workers.validate_seed_id
_sign_in_worker = workers.sign_in_worker
_provision_in_worker = workers.provision_in_worker


def _validate_sign_request_input(inp: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    return workers.validate_sign_request_input(inp, profiles_dir=PROFILES_DIR)


def _provision_output_dir(requested: Any) -> str:
    return workers.provision_output_dir(requested, profiles_dir=PROFILES_DIR)


def _list_profiles_local(limit: int = 200) -> list[dict[str, Any]]:
    return workers.list_profiles_local(limit, profiles_dir=PROFILES_DIR)


def _count_profiles() -> int:
    return workers.count_profiles(profiles_dir=PROFILES_DIR)


def validate_startup_configuration() -> None:
    """Permit unauthenticated development only on a local loopback listener."""
    local_hosts = {"127.0.0.1", "::1", "localhost"}
    if SIGNER_HOST.strip().lower() not in local_hosts and not SIGNER_SECRET:
        raise RuntimeError("SIGNER_POOL_SECRET is required for a non-loopback signer listener")


class PoolBusyError(RuntimeError):
    """Raised when a worker pool's admission queue is saturated."""


class PoolHolder:
    """Manages an isolated ProcessPoolExecutor with bounded admission and auto-recovery."""

    def __init__(
        self,
        max_workers: int = SIGNER_WORKERS,
        max_tasks_per_child: int | None = MAX_SIGNS_PER_WORKER,
        name: str = "sign",
    ) -> None:
        self.max_workers = max(1, int(max_workers))
        self.max_tasks_per_child = max_tasks_per_child
        self.name = name
        self._lock = asyncio.Lock()
        self._slots = asyncio.Semaphore(self.max_workers)
        self._max_inflight = max(self.max_workers * 4, 8)
        self._inflight = 0
        self.executor = self._create()

    def _create(self) -> ProcessPoolExecutor:
        return ProcessPoolExecutor(
            max_workers=self.max_workers,
            max_tasks_per_child=self.max_tasks_per_child,
            initializer=config.configure_utf8_stdio,
        )

    def is_alive(self) -> bool:
        ex = self.executor
        return bool(ex is not None and not getattr(ex, "_broken", False) and not getattr(ex, "_shutdown_thread", False))

    def shutdown(self, wait: bool = False, cancel_futures: bool = True) -> None:
        if self.executor is not None:
            try:
                self.executor.shutdown(wait=wait, cancel_futures=cancel_futures)
            except Exception:
                pass

    async def rebuild(self, broken: ProcessPoolExecutor, reason: str = "BrokenProcessPool") -> None:
        async with self._lock:
            if self.executor is broken:
                killed_pids = workers.kill_executor_workers(broken)
                try:
                    broken.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass
                print(
                    f"[svs-signer-pool] WARN: {reason} detected on '{self.name}' pool "
                    f"(killed_pids={killed_pids}) — recreating worker pool",
                    flush=True,
                )
                self.executor = self._create()

    async def run(self, fn: Any, *args: Any, timeout: float = WORKER_TIMEOUT_SEC) -> Any:
        if self._inflight >= self._max_inflight:
            raise PoolBusyError(f"{self.name}_pool_busy")
        self._inflight += 1
        try:
            queue_wait = min(timeout, 15.0)
            try:
                await asyncio.wait_for(self._slots.acquire(), timeout=queue_wait)
            except TimeoutError as exc:
                raise PoolBusyError(f"{self.name}_pool_busy") from exc
            try:
                loop = asyncio.get_running_loop()
                for attempt in range(2):
                    ex = self.executor
                    try:
                        return await asyncio.wait_for(loop.run_in_executor(ex, fn, *args), timeout=timeout)
                    except TimeoutError:
                        await self.rebuild(ex, reason=f"TimeoutError({timeout}s)")
                        raise
                    except BrokenProcessPool:
                        await self.rebuild(ex, reason="BrokenProcessPool")
                        if attempt == 1:
                            raise
                    except RuntimeError as exc:
                        # Only rebuild on executor-shutdown races, never on normal worker-raised RuntimeErrors.
                        if not self.is_alive() or "shutdown" in str(exc).lower():
                            await self.rebuild(ex, reason="ExecutorShutdownRace")
                            if attempt == 1:
                                raise
                        else:
                            raise
            finally:
                self._slots.release()
        finally:
            self._inflight -= 1


def _verify_secret(req: dict[str, Any]) -> bool:
    if not SIGNER_SECRET:
        return True
    provided = req.get("secret")
    if not isinstance(provided, str) or not provided:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), SIGNER_SECRET.encode("utf-8"))


async def _dispatch_request(
    req: dict[str, Any],
    sign_pool: PoolHolder,
    provision_pool: PoolHolder,
) -> dict[str, Any]:
    if not _verify_secret(req):
        return {"ok": False, "error": "unauthorized"}

    action = req.get("action")
    if action == "health":
        so_file = workers.find_so_path(ROOTFS_PATH)
        rootfs_ok = Path(ROOTFS_PATH).is_dir() and Path(so_file).is_file()
        src_ok = Path(SIGNER_SRC_DIR).is_dir() and (Path(SIGNER_SRC_DIR) / "tune_qiling_parameters_v2.py").is_file()
        prof_cnt = await asyncio.to_thread(_count_profiles)
        sign_alive, provision_alive = sign_pool.is_alive(), provision_pool.is_alive()
        err_msg = (
            "missing_arm64_rootfs_or_libshpssdk" if not rootfs_ok
            else "missing_signer_src" if not src_ok
            else "sign_pool_unhealthy" if not sign_alive
            else "provision_pool_unhealthy" if not provision_alive
            else ""
        )
        return {
            "ok": bool(rootfs_ok and src_ok and sign_alive and provision_alive),
            "error": err_msg,
            "workers": sign_pool.max_workers,
            "sign_workers": sign_pool.max_workers,
            "provision_workers": provision_pool.max_workers,
            "sign_alive": sign_alive,
            "provision_alive": provision_alive,
            "rootfs_present": rootfs_ok,
            "signer_src_present": src_ok,
            "profiles_count": prof_cnt,
            "platform": f"{platform.system()}/{platform.machine()}",
        }

    if action == "list_templates":
        return {"ok": True, "templates": list_template_summaries()}

    if action == "list_profiles":
        raw_limit = req.get("limit")
        if raw_limit is None:
            limit = 200
        elif isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
            return {"ok": False, "error": "invalid_limit"}
        else:
            limit = max(1, min(1000, raw_limit))
        return {"ok": True, "profiles": await asyncio.to_thread(_list_profiles_local, limit)}

    if action == "sign_request":
        inp = req.get("input")
        if not isinstance(inp, dict):
            return {"ok": False, "error": "invalid_input"}
        validated, err = _validate_sign_request_input(inp)
        if err or validated is None:
            return {"ok": False, "error": err or "invalid_input"}
        return await sign_pool.run(workers.sign_in_worker, validated, timeout=WORKER_TIMEOUT_SEC)

    if action == "provision_profile":
        inp = req.get("input")
        if not isinstance(inp, dict):
            return {"ok": False, "error": "invalid_input"}
        try:
            safe_prof = workers.sanitize_profile_name(inp.get("profile_name"))
        except ValueError:
            return {"ok": False, "error": "invalid_profile_name"}
        raw_seed = inp.get("seed_id")
        if raw_seed is None or (isinstance(raw_seed, str) and not raw_seed.strip()):
            raw_seed = secrets.randbelow(_MAX_SEED_ID_32 - 1) + 1
        seed_id, seed_err = workers.validate_seed_id(raw_seed)
        if seed_err or seed_id is None:
            return {"ok": False, "error": seed_err or "invalid_seed_id"}
        if hw_err := workers.validate_provision_hw_key(inp.get("hw_key")):
            return {"ok": False, "error": hw_err}
        spc_f = inp.get("spc_f")
        if spc_f is not None and (not isinstance(spc_f, str) or len(spc_f) > 128):
            return {"ok": False, "error": "invalid_spc_f"}
        try:
            _provision_output_dir(inp.get("out_dir"))
        except ValueError:
            return {"ok": False, "error": "invalid_output_dir"}
        norm_inp = {**inp, "profile_name": safe_prof, "seed_id": seed_id}
        raw_resp = await provision_pool.run(workers.provision_in_worker, norm_inp, timeout=PROVISION_TIMEOUT_SEC)
        return workers.sanitize_provision_response(raw_resp)

    return {"ok": False, "error": f"unknown_action: {str(action)[:64]}"}


async def handle_client(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    sign_pool: PoolHolder,
    provision_pool: PoolHolder | None = None,
    conn_sem: asyncio.Semaphore | None = None,
) -> None:
    if provision_pool is None:
        provision_pool = sign_pool

    acquired = False
    try:
        if conn_sem is not None:
            try:
                await asyncio.wait_for(conn_sem.acquire(), timeout=5.0)
                acquired = True
            except TimeoutError:
                try:
                    writer.write((json.dumps({"ok": False, "error": "too_many_connections"}) + "\n").encode("utf-8"))
                    await asyncio.wait_for(writer.drain(), timeout=2.0)
                except Exception:
                    pass
                return

        auth_failures = 0
        while True:
            try:
                line = await asyncio.wait_for(reader.readline(), timeout=IDLE_CONN_TIMEOUT_SEC)
            except TimeoutError:
                break
            except ValueError:
                resp = {"ok": False, "error": "request_too_large"}
                writer.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
                await asyncio.wait_for(writer.drain(), timeout=5.0)
                break

            if not line:
                break

            close_after = False
            req_id: str | None = None
            try:
                req = json.loads(line.decode("utf-8"))
                if not isinstance(req, dict):
                    resp = {"ok": False, "error": "invalid_request"}
                    close_after = True
                else:
                    raw_req_id = req.get("req_id")
                    if isinstance(raw_req_id, str) and raw_req_id and len(raw_req_id) <= 64:
                        req_id = raw_req_id
                    resp = await _dispatch_request(req, sign_pool, provision_pool)
                    if resp.get("error") == "unauthorized":
                        auth_failures += 1
                        if auth_failures >= MAX_AUTH_FAILURES_PER_CONN:
                            close_after = True
                    else:
                        auth_failures = 0
            except (UnicodeDecodeError, json.JSONDecodeError):
                resp = {"ok": False, "error": "invalid_json"}
                close_after = True
            except PoolBusyError:
                resp = {"ok": False, "error": "pool_busy"}
            except TimeoutError:
                resp = {"ok": False, "error": "signer_timeout"}
            except Exception as exc:
                print(
                    f"[svs-signer-pool] ERROR: unhandled RPC exception ({type(exc).__name__}): {exc}",
                    file=sys.stderr,
                    flush=True,
                )
                resp = {"ok": False, "error": "internal_error"}

            if req_id is not None and isinstance(resp, dict) and "req_id" not in resp:
                resp["req_id"] = req_id

            writer.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            await asyncio.wait_for(writer.drain(), timeout=5.0)
            if close_after:
                break
    except Exception:
        pass
    finally:
        if acquired and conn_sem is not None:
            conn_sem.release()
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


async def main() -> None:
    validate_startup_configuration()
    Path(PROFILES_DIR).mkdir(parents=True, exist_ok=True)
    sign_pool = PoolHolder(SIGNER_WORKERS, MAX_SIGNS_PER_WORKER, name="sign")
    provision_pool = PoolHolder(PROVISION_WORKERS, MAX_PROVISIONS_PER_WORKER, name="provision")
    conn_sem = asyncio.Semaphore(MAX_TCP_CONNS)
    server = await asyncio.start_server(
        lambda r, w: handle_client(r, w, sign_pool, provision_pool, conn_sem),
        host=SIGNER_HOST,
        port=SIGNER_PORT,
        limit=STREAM_READER_LIMIT_BYTES,
    )
    print(
        f"[svs-signer-pool] Listening on {SIGNER_HOST}:{SIGNER_PORT} "
        f"(sign_workers={SIGNER_WORKERS}, provision_workers={PROVISION_WORKERS}, "
        f"max_tcp_conns={MAX_TCP_CONNS}, max_tasks={MAX_SIGNS_PER_WORKER}, "
        f"auth={'enabled' if SIGNER_SECRET else 'disabled'}, profiles_76b={_count_profiles()})",
        flush=True,
    )
    try:
        async with server:
            await server.serve_forever()
    finally:
        sign_pool.shutdown(wait=False, cancel_futures=True)
        provision_pool.shutdown(wait=False, cancel_futures=True)


if __name__ == "__main__":
    asyncio.run(main())
