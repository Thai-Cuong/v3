#!/usr/bin/env python3
"""
Shopee Video Studio V3 — Hardened Multi-Process Shopee Signer Pool (100% 3-Layer 76B)
-------------------------------------------------------------------------------------
Works identically on:
  - Oracle Cloud ARM64 Linux VPS (/opt/svs/native/*)
  - Local Windows PC Test Mode (auto-detects .devdata/profiles_v3 & D:\\APP\\MinShopee\\*)

Security & Reliability:
  - Shared-secret auth (`SIGNER_POOL_SECRET` / `SVS_SIGNER_SECRET`, hmac.compare_digest)
  - Strict `profile_name` path-traversal & symlink containment validation (`^[A-Za-z0-9._-]{1,64}$`)
  - Strict 100% 3-Layer 76B enforcement (`b1_len == 76`, zero legacy V2 84B fallback)
  - Dual isolated ProcessPoolExecutors (`sign_pool` + `provision_pool`) & TCP connection semaphore
  - Persistent newline-delimited JSON TCP connections for Go PoolClient connection pooling
  - Strict request validation (`url`, `body` type/size, `seed_id`, `hw_key`) & zero host-path leakage
  - Auto-recovery when a worker crashes (`BrokenProcessPool`)
"""

from __future__ import annotations

import asyncio
import base64
import gc
import hashlib
import hmac
import json
import os
import platform
import re
import secrets
import signal
import sys
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


def _configure_utf8_stdio() -> None:
    """Force UTF-8 stdio in both parent and Windows-spawned worker processes (Trap #5)."""
    os.environ.setdefault("PYTHONUTF8", "1")
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


_configure_utf8_stdio()


def _resolve_path(env_key: str, linux_default: str, win_default: str) -> str:
    val = (os.getenv(env_key) or "").strip()
    if val:
        return val
    if Path(linux_default).exists():
        return linux_default
    if Path(win_default).exists():
        return win_default
    return linux_default


def _default_win_profiles_dir() -> str:
    # Support both direct v3/signer-pool and worktree v3/.devdata/wt/<agent>/signer-pool
    repo_root = POOL_DIR.parent
    for parent in (repo_root, *repo_root.parents):
        cand = parent / ".devdata" / "profiles_v3"
        if cand.exists():
            return str(cand)
    return str(repo_root / ".devdata" / "profiles_v3")


SIGNER_WORKERS = max(1, int(os.getenv("SVS_SIGNER_WORKERS", "2")))
PROVISION_WORKERS = max(1, min(2, int(os.getenv("SVS_PROVISION_WORKERS", "1"))))
MAX_TCP_CONNS = max(1, int(os.getenv("SVS_MAX_TCP_CONNS", "32")))
MAX_AUTH_FAILURES_PER_CONN = 5
SIGNER_HOST = os.getenv("SVS_SIGNER_HOST", os.getenv("SIGNER_POOL_HOST", "127.0.0.1" if os.name == "nt" else "0.0.0.0"))
SIGNER_PORT = int(os.getenv("SVS_SIGNER_PORT", os.getenv("SIGNER_POOL_PORT", "9091")))
SIGNER_SECRET = (os.getenv("SIGNER_POOL_SECRET") or os.getenv("SVS_SIGNER_SECRET") or "").strip()
POOL_DIR = Path(__file__).resolve().parent
ROOTFS_PATH = _resolve_path("SVS_ROOTFS_PATH", "/opt/svs/native/arm64_rootfs", r"D:\APP\MinShopee\arm64_rootfs")
PROFILES_DIR = _resolve_path(
    "SVS_PROFILES_DIR",
    "/opt/svs/native/profiles",
    _default_win_profiles_dir(),
)
Path(PROFILES_DIR).mkdir(parents=True, exist_ok=True)
SIGNER_SRC_DIR = _resolve_path("SVS_SIGNER_SRC_DIR", "/opt/svs/native/signer_src", r"D:\APP\MinShopee\02_UPLOAD_KY_BANG_PC_QILING")
MAX_SIGNS_PER_WORKER = max(1, int(os.getenv("SVS_MAX_SIGNS_PER_WORKER", "100")))
MAX_PROVISIONS_PER_WORKER = max(1, int(os.getenv("SVS_MAX_PROVISIONS_PER_WORKER", "4")))
WORKER_TIMEOUT_SEC = float(os.getenv("SVS_SIGNER_TIMEOUT_SEC", "25.0"))
PROVISION_TIMEOUT_SEC = float(os.getenv("SVS_PROVISION_TIMEOUT_SEC", "90.0"))
IDLE_CONN_TIMEOUT_SEC = float(os.getenv("SVS_IDLE_CONN_TIMEOUT_SEC", "65.0"))
MAX_URL_LEN = 8192
MAX_BODY_BYTES = 8 * 1024 * 1024
STREAM_READER_LIMIT_BYTES = 16 * 1024 * 1024
REQUIRED_B1_LEN = 76

_PROFILE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_WORKER_SIGNER = None


def validate_startup_configuration() -> None:
    """Permit unauthenticated development only on a local loopback listener."""
    local_hosts = {"127.0.0.1", "::1", "localhost"}
    if SIGNER_HOST.strip().lower() not in local_hosts and not SIGNER_SECRET:
        raise RuntimeError("SIGNER_POOL_SECRET is required for a non-loopback signer listener")


def _profile_roots() -> list[Path]:
    """Return ONLY the configured 3-Layer 76B PROFILES_DIR (never legacy V2 84B roots)."""
    if not PROFILES_DIR:
        return []
    p = Path(PROFILES_DIR)
    if p.is_dir():
        return [p]
    return []


def _is_contained_file(file_path: Path, parent_resolved: Path) -> bool:
    if not file_path.exists() or file_path.is_symlink() or not file_path.is_file():
        return False
    try:
        return file_path.resolve().is_relative_to(parent_resolved)
    except OSError:
        return False


def _is_valid_profile_dir(p: Path, base_resolved: Path | None = None) -> bool:
    if not p.exists() or p.is_symlink() or not p.is_dir():
        return False
    if p.name.startswith(".tmp_") or p.name.startswith(".bak_"):
        return False
    try:
        resolved = p.resolve()
        if base_resolved is not None:
            if resolved == base_resolved or not resolved.is_relative_to(base_resolved):
                return False
    except OSError:
        return False
    return _is_contained_file(p / "properties.json", resolved) and _is_contained_file(p / "enc_dat.bin", resolved)


def _decode_device_token_b1_len(token_str: str) -> int | None:
    """Decode base64 part[1] of `p0|p1|...` device_token and return byte length (76 for 3-Layer 76B)."""
    tok = (token_str or "").strip()
    parts = tok.split("|")
    if len(parts) < 2 or not parts[1]:
        return None
    p1 = parts[1].strip()
    try:
        padded = p1 + ("=" * ((-len(p1)) % 4))
        raw = base64.b64decode(padded, validate=True)
        return len(raw)
    except Exception:
        return None


def _inspect_profile_b1_len(prof_dir: Path) -> int | None:
    """Return actual decoded b1_len from device_token.txt inside prof_dir, or None if missing/invalid."""
    try:
        prof_resolved = prof_dir.resolve()
    except OSError:
        return None
    tok_file = prof_dir / "device_token.txt"
    if not _is_contained_file(tok_file, prof_resolved):
        return None
    try:
        raw_tok = tok_file.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    return _decode_device_token_b1_len(raw_tok)


def _sanitize_profile_name(raw: Any) -> str:
    """Validate profile_name strictly without any silent fallback."""
    if not isinstance(raw, str):
        raise ValueError("invalid_profile_name")
    name = raw.strip()
    if (
        not name
        or name == "auto"
        or name in (".", "..")
        or ".." in name
        or "/" in name
        or "\\" in name
        or name.startswith(".")
        or not _PROFILE_RE.fullmatch(name)
    ):
        raise ValueError("invalid_profile_name")
    return name


def _resolve_profile_path(name: str) -> Path | None:
    try:
        safe = _sanitize_profile_name(name)
    except ValueError:
        return None
    for root in _profile_roots():
        try:
            base = root.resolve()
            raw_cand = base / safe
            if raw_cand.is_symlink():
                return None
            cand = raw_cand.resolve()
            if cand != base and cand.is_relative_to(base) and _is_valid_profile_dir(raw_cand, base):
                return cand
        except OSError:
            return None
    return None


def _validate_url(raw_url: Any) -> tuple[str | None, str | None]:
    if not isinstance(raw_url, str):
        return None, "invalid_url"
    u = raw_url.strip()
    if not u or len(u) > MAX_URL_LEN:
        return None, "invalid_url"
    parsed = urlparse(u)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None, "invalid_url"
    return u, None


def _validate_body(inp: dict[str, Any]) -> tuple[bytes | None, str | None]:
    raw_bytes = inp.get("body_bytes")
    if isinstance(raw_bytes, (bytes, bytearray)):
        if len(raw_bytes) > MAX_BODY_BYTES:
            return None, "body_too_large"
        return bytes(raw_bytes), None

    body_b64 = inp.get("body_b64")
    if body_b64 is not None:
        if not isinstance(body_b64, str):
            return None, "invalid_body_type"
        if body_b64:
            if len(body_b64) > (MAX_BODY_BYTES * 2):
                return None, "body_too_large"
            try:
                decoded = base64.b64decode(body_b64, validate=True)
            except Exception:
                return None, "invalid_body_b64"
            if len(decoded) > MAX_BODY_BYTES:
                return None, "body_too_large"
            return decoded, None

    body = inp.get("body")
    if body is None:
        return b"", None
    if not isinstance(body, str):
        return None, "invalid_body_type"
    encoded = body.encode("utf-8")
    if len(encoded) > MAX_BODY_BYTES:
        return None, "body_too_large"
    return encoded, None


_MAX_SEED_ID_32 = 2_147_483_647
_MAX_SEED_ID_64 = 9_223_372_036_854_775_807


def _validate_seed_id(raw_seed: Any) -> tuple[int | None, str | None]:
    if raw_seed is None or raw_seed == "":
        return 1001, None
    if isinstance(raw_seed, bool):
        return None, "invalid_seed_id"
    if isinstance(raw_seed, str):
        s = raw_seed.strip()
        if not s:
            return 1001, None
        if not s.isdigit():
            return None, "invalid_seed_id"
        val = int(s)
    elif isinstance(raw_seed, int):
        val = raw_seed
    else:
        return None, "invalid_seed_id"
    if val < 1 or val > _MAX_SEED_ID_64:
        return None, "invalid_seed_id"
    if val > _MAX_SEED_ID_32:
        folded = (int(hashlib.sha256(str(val).encode("utf-8")).hexdigest()[:8], 16) % (_MAX_SEED_ID_32 - 1)) + 1
        return folded, None
    return val, None


def _validate_sign_request_input(inp: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    raw_prof = inp.get("profile_name")
    if raw_prof is None or (isinstance(raw_prof, str) and raw_prof.strip() == ""):
        return None, "profile_not_found"
    try:
        safe_prof = _sanitize_profile_name(raw_prof)
    except ValueError:
        return None, "invalid_profile_name"

    url, url_err = _validate_url(inp.get("url"))
    if url_err:
        return None, url_err

    decoded_body, body_err = _validate_body(inp)
    if body_err or decoded_body is None:
        return None, body_err or "invalid_body_type"

    prof_dir = _resolve_profile_path(safe_prof)
    if prof_dir is None:
        return None, "profile_not_found"

    b1_len = _inspect_profile_b1_len(prof_dir)
    if b1_len != REQUIRED_B1_LEN:
        return None, "profile_not_3layer_76b"

    return {
        "profile_name": safe_prof,
        "url": url,
        "body_bytes": decoded_body,
    }, None


def _find_so_path(rootfs: str) -> str:
    for rel in (Path("lib64") / "libshpssdk.so", Path("system") / "lib64" / "libshpssdk.so"):
        cand = Path(rootfs) / rel
        if cand.is_file():
            return str(cand)
    return str(Path(rootfs) / "lib64" / "libshpssdk.so")


def _ping_worker() -> int:
    return os.getpid()


def _load_worker_signer(profile_name: str, force_reload: bool = False):
    """Lazily initializes TunedShopeeSignerV2 inside each isolated sign worker process."""
    global _WORKER_SIGNER
    safe_profile = _sanitize_profile_name(profile_name)
    resolved_dir = _resolve_profile_path(safe_profile)
    if resolved_dir is None:
        raise FileNotFoundError("profile_not_found")
    if _inspect_profile_b1_len(resolved_dir) != REQUIRED_B1_LEN:
        raise ValueError("profile_not_3layer_76b")

    base_dir_str = str(resolved_dir.parent)
    if force_reload:
        _WORKER_SIGNER = None
    if _WORKER_SIGNER is None:
        src_p = Path(SIGNER_SRC_DIR)
        if src_p.is_dir():
            if str(src_p) not in sys.path:
                sys.path.insert(0, str(src_p))
            parent_p = src_p.parent
            if str(parent_p) not in sys.path:
                sys.path.append(str(parent_p))
        from tune_qiling_parameters_v2 import TunedShopeeSignerV2  # type: ignore

        so_path = _find_so_path(ROOTFS_PATH)
        _WORKER_SIGNER = TunedShopeeSignerV2(
            rootfs_path=ROOTFS_PATH,
            so_path=so_path,
            default_profile=safe_profile,
            profile_base_dir=base_dir_str,
        )
    elif getattr(_WORKER_SIGNER, "profile_name", "") != safe_profile:
        _WORKER_SIGNER.set_profile(safe_profile, profile_base_dir=base_dir_str)

    return _WORKER_SIGNER


def _sign_in_worker(inp: dict[str, Any]) -> dict[str, Any]:
    global _WORKER_SIGNER
    t0 = time.perf_counter()

    if isinstance(inp.get("body_bytes"), (bytes, bytearray)) and isinstance(inp.get("profile_name"), str) and isinstance(inp.get("url"), str):
        profile_name = inp["profile_name"]
        url = inp["url"]
        body_bytes = bytes(inp["body_bytes"])
    else:
        validated, err = _validate_sign_request_input(inp)
        if err or validated is None:
            return {"ok": False, "error": err or "invalid_input"}
        profile_name = validated["profile_name"]
        url = validated["url"]
        decoded_bytes, body_err = _validate_body(validated)
        if body_err or decoded_bytes is None:
            return {"ok": False, "error": body_err or "invalid_body_type"}
        body_bytes = decoded_bytes

    last_err: Exception | None = None
    incomplete_headers = False
    for attempt in range(2):
        try:
            signer = _load_worker_signer(profile_name, force_reload=(attempt > 0))
            headers = signer.sign_request(url, body=body_bytes)
            norm_headers = {str(k): str(v) for k, v in (headers or {}).items()}
            lower_keys = {k.lower(): v for k, v in norm_headers.items()}
            if len(lower_keys.get("x-sap-ri", "")) < 16 or not lower_keys.get("af-ac-enc-dat"):
                incomplete_headers = True
                if attempt == 0:
                    _WORKER_SIGNER = None
                    gc.collect()
                    continue
                return {"ok": False, "error": "incomplete_signature_headers"}

            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            props = getattr(signer, "device_properties", None) or {}
            dev_id = str(props.get("android_id") or "").strip()
            if not dev_id:
                dev_id = hashlib.md5(profile_name.encode("utf-8")).hexdigest()[:16]
            dev_model = str(props.get("ro.product.model") or props.get("model") or "").strip()
            sdk_ver = str(props.get("ro.build.version.sdk") or props.get("sdk") or "").strip()
            return {
                "ok": True,
                "headers": norm_headers,
                "profile_name": profile_name,
                "device_id": dev_id,
                "device_model": dev_model,
                "sdk": sdk_ver,
                "worker_id": os.getpid(),
                "elapsed_ms": elapsed_ms,
            }
        except FileNotFoundError:
            return {"ok": False, "error": "profile_not_found"}
        except ValueError as exc:
            msg = str(exc)
            if msg in ("invalid_profile_name", "profile_not_3layer_76b"):
                return {"ok": False, "error": msg}
            last_err = exc
            break
        except Exception as exc:
            last_err = exc
            msg = str(exc)
            if attempt == 0 and ("UC_ERR_" in msg or "Invalid memory" in msg or "Native signing" in msg):
                _WORKER_SIGNER = None
                gc.collect()
                continue
            break

    if last_err is not None:
        print(
            f"[svs-signer-pool] ERROR: worker sign_request failed ({type(last_err).__name__}): {last_err}",
            file=sys.stderr,
            flush=True,
        )
    if incomplete_headers:
        return {"ok": False, "error": "incomplete_signature_headers"}
    return {"ok": False, "error": "sign_failed"}


def _provision_output_dir(requested: Any) -> str:
    """Keep RPC callers from selecting arbitrary filesystem write locations."""
    configured = Path(PROFILES_DIR).resolve()
    if requested:
        try:
            candidate = Path(str(requested)).expanduser().resolve()
        except (OSError, ValueError) as exc:
            raise ValueError("invalid profile output directory") from exc
        if candidate != configured:
            raise ValueError("invalid profile output directory")
    return str(configured)


_SAFE_PROVISION_ERROR_CODES = frozenset(
    {
        "profile_not_3layer_76b",
        "invalid_hw_key",
        "invalid_seed_id",
        "invalid_profile_name",
        "invalid_output_dir",
        "invalid_spc_f",
        "provision_failed",
    }
)


def _sanitize_provision_error(raw_err: Any) -> str:
    msg = str(raw_err or "").strip()
    if not msg:
        return "provision_failed"
    if msg in _SAFE_PROVISION_ERROR_CODES:
        return msg
    if msg.startswith("profile_not_3layer_76b"):
        return "profile_not_3layer_76b"
    if msg.startswith("invalid_hw_key"):
        return "invalid_hw_key"
    if "output directory" in msg.lower():
        return "invalid_output_dir"
    if "profile_name" in msg.lower() or "profile name" in msg.lower():
        return "invalid_profile_name"
    if msg.startswith("missing_asset:"):
        return "missing_asset"
    if msg.startswith("/v3/config failed:") or msg.startswith("/v3/shpsec/report failed:"):
        return "upstream_provision_failed"
    return "provision_failed"


def _sanitize_provision_response(raw_resp: dict[str, Any]) -> dict[str, Any]:
    """Strip host filesystem paths and enforce b1_len == 76 on provision results."""
    if not isinstance(raw_resp, dict):
        return {"ok": False, "error": "provision_failed"}
    resp = {k: v for k, v in raw_resp.items() if k not in ("profile_dir", "assets_dir", "rootfs_path")}
    if resp.get("ok"):
        b1_len = resp.get("b1_len")
        if b1_len != REQUIRED_B1_LEN:
            return {"ok": False, "error": "profile_not_3layer_76b"}
        resp["is_3layer_76b"] = True
        resp["search_ready"] = True
        if not resp.get("device_model") and resp.get("model"):
            resp["device_model"] = resp["model"]
        return resp
    raw_err = resp.get("error")
    safe_err = _sanitize_provision_error(raw_err)
    if safe_err != str(raw_err or "").strip():
        print(f"[signer-pool] provision error sanitized: {raw_err!r} -> {safe_err}", file=sys.stderr, flush=True)
    return {"ok": False, "error": safe_err}


def _provision_in_worker(inp: dict[str, Any]) -> dict[str, Any]:
    prof_name = _sanitize_profile_name(inp.get("profile_name"))
    seed_id, seed_err = _validate_seed_id(inp.get("seed_id"))
    if seed_err or seed_id is None:
        return {"ok": False, "error": seed_err or "invalid_seed_id"}
    hw_key = inp.get("hw_key")
    if hw_key is None:
        hw_key = "auto"
    elif not isinstance(hw_key, str):
        return {"ok": False, "error": "invalid_hw_key"}
    else:
        hw_key = hw_key.strip() or "auto"
    spc_f = inp.get("spc_f")
    if spc_f is not None and not isinstance(spc_f, str):
        return {"ok": False, "error": "invalid_spc_f"}
    out_dir = _provision_output_dir(inp.get("out_dir"))

    pool_dir = Path(__file__).resolve().parent
    if str(pool_dir) not in sys.path:
        sys.path.insert(0, str(pool_dir))

    from device_gen_3layer import provision_device_profile  # type: ignore

    try:
        res = provision_device_profile(
            profile_name=prof_name,
            seed_id=seed_id,
            hw_key=hw_key,
            spc_f=spc_f or "",
            out_base_dir=out_dir,
        )
    except ValueError as exc:
        msg = str(exc)
        safe_err = _sanitize_provision_error(msg)
        if safe_err != msg:
            print(f"[signer-pool] provision ValueError sanitized: {msg!r} -> {safe_err}", file=sys.stderr, flush=True)
        return {"ok": False, "error": safe_err}

    return _sanitize_provision_response(res)


def _validate_provision_hw_key(raw_hw_key: Any) -> str | None:
    """Validate hw_key eagerly in the RPC handler so invalid templates fail immediately."""
    if raw_hw_key is None:
        return None
    if not isinstance(raw_hw_key, str):
        return "invalid_hw_key"
    cleaned = raw_hw_key.strip()
    if not cleaned or cleaned == "auto":
        return None
    if str(POOL_DIR) not in sys.path:
        sys.path.insert(0, str(POOL_DIR))
    from device_gen_3layer import HARDWARE_TEMPLATES  # type: ignore

    if cleaned not in HARDWARE_TEMPLATES:
        return "invalid_hw_key"
    return None


def _list_profiles_local(limit: int = 200) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for base in _profile_roots():
        base_resolved = base.resolve()
        source_name = base.name
        entries = sorted(base.iterdir(), key=lambda p: p.name)
        for entry in entries:
            if entry.name in seen or not _is_valid_profile_dir(entry, base_resolved):
                continue
            seen.add(entry.name)
            props_file = entry / "properties.json"
            try:
                props = json.loads(props_file.read_text(encoding="utf-8"))
            except Exception:
                props = {}
            b1_len = _inspect_profile_b1_len(entry)
            is_76b = b1_len == REQUIRED_B1_LEN
            out.append({
                "profile_name": entry.name,
                "source": source_name,
                "model": str(props.get("ro.product.model") or props.get("model") or ""),
                "brand": str(props.get("ro.product.brand") or props.get("brand") or ""),
                "sdk": str(props.get("ro.build.version.sdk") or props.get("sdk") or props.get("sdk_ver") or ""),
                "android_id": str(props.get("android_id") or ""),
                "b1_len": b1_len,
                "is_3layer_76b": is_76b,
                "search_ready": is_76b,
                "hw_template": str(props.get("hw_template") or ""),
            })
            if len(out) >= limit:
                return out
    return out


def _count_profiles() -> int:
    seen: set[str] = set()
    for base in _profile_roots():
        try:
            base_resolved = base.resolve()
            for p in base.iterdir():
                if _is_valid_profile_dir(p, base_resolved) and _inspect_profile_b1_len(p) == REQUIRED_B1_LEN:
                    seen.add(p.name)
        except Exception:
            pass
    return len(seen)


def _reap_killed_procs(procs: list[Any]) -> None:
    """Reap SIGKILLed worker processes in background so parent process never leaks zombies (Trap #5)."""
    for proc in procs:
        try:
            if proc is not None and hasattr(proc, "join"):
                proc.join(timeout=1.0)
        except Exception:
            pass


def _kill_executor_workers(ex: ProcessPoolExecutor) -> list[int]:
    """Forcibly terminate hung child worker processes belonging to a ProcessPoolExecutor and reap them."""
    killed: list[int] = []
    killed_procs: list[Any] = []
    procs = getattr(ex, "_processes", None)
    if not isinstance(procs, dict):
        return killed
    for pid, proc in list(procs.items()):
        try:
            if proc is not None and hasattr(proc, "is_alive") and not proc.is_alive():
                killed_procs.append(proc)
                continue
        except Exception:
            pass
        terminated = False
        if os.name != "nt" and isinstance(pid, int) and pid > 0 and hasattr(signal, "SIGKILL"):
            try:
                os.kill(pid, signal.SIGKILL)
                terminated = True
            except ProcessLookupError:
                terminated = True
            except OSError:
                pass
        if not terminated and proc is not None:
            try:
                proc.kill()
                terminated = True
            except Exception:
                try:
                    proc.terminate()
                    terminated = True
                except Exception:
                    pass
        if terminated and isinstance(pid, int):
            killed.append(pid)
            if proc is not None:
                killed_procs.append(proc)
    if killed_procs:
        threading.Thread(target=_reap_killed_procs, args=(killed_procs,), daemon=True).start()
    return killed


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
            initializer=_configure_utf8_stdio,
        )

    def is_alive(self) -> bool:
        ex = self.executor
        if ex is None:
            return False
        if getattr(ex, "_broken", False):
            return False
        if getattr(ex, "_shutdown_thread", False):
            return False
        return True

    def shutdown(self, wait: bool = False, cancel_futures: bool = True) -> None:
        ex = self.executor
        if ex is not None:
            try:
                ex.shutdown(wait=wait, cancel_futures=cancel_futures)
            except Exception:
                pass

    async def rebuild(self, broken: ProcessPoolExecutor, reason: str = "BrokenProcessPool") -> None:
        async with self._lock:
            if self.executor is broken:
                killed_pids = _kill_executor_workers(broken)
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

    async def run(self, fn, *args, timeout: float = WORKER_TIMEOUT_SEC):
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
                        # Only rebuild on executor-shutdown races, never on normal worker-raised RuntimeErrors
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
        # Runs directly without touching provision_pool so slow provisions never block health probes.
        so_file = _find_so_path(ROOTFS_PATH)
        rootfs_ok = Path(ROOTFS_PATH).is_dir() and Path(so_file).is_file()
        src_ok = Path(SIGNER_SRC_DIR).is_dir() and (Path(SIGNER_SRC_DIR) / "tune_qiling_parameters_v2.py").is_file()
        prof_cnt = await asyncio.to_thread(_count_profiles)
        sign_alive = sign_pool.is_alive()
        provision_alive = provision_pool.is_alive()
        err_msg = ""
        if not rootfs_ok:
            err_msg = "missing_arm64_rootfs_or_libshpssdk"
        elif not src_ok:
            err_msg = "missing_signer_src"
        elif not sign_alive:
            err_msg = "sign_pool_unhealthy"
        elif not provision_alive:
            err_msg = "provision_pool_unhealthy"
        ok = bool(rootfs_ok and src_ok and sign_alive and provision_alive)
        return {
            "ok": ok,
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

    if action == "list_profiles":
        raw_limit = req.get("limit")
        if raw_limit is None:
            limit = 200
        elif isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
            return {"ok": False, "error": "invalid_limit"}
        else:
            limit = max(1, min(1000, raw_limit))
        profiles = await asyncio.to_thread(_list_profiles_local, limit)
        return {"ok": True, "profiles": profiles}

    if action == "sign_request":
        inp = req.get("input")
        if not isinstance(inp, dict):
            return {"ok": False, "error": "invalid_input"}
        validated, err = _validate_sign_request_input(inp)
        if err or validated is None:
            return {"ok": False, "error": err or "invalid_input"}
        return await sign_pool.run(_sign_in_worker, validated, timeout=WORKER_TIMEOUT_SEC)

    if action == "provision_profile":
        inp = req.get("input")
        if not isinstance(inp, dict):
            return {"ok": False, "error": "invalid_input"}
        try:
            safe_prof = _sanitize_profile_name(inp.get("profile_name"))
        except ValueError:
            return {"ok": False, "error": "invalid_profile_name"}
        raw_seed = inp.get("seed_id")
        if raw_seed is None or (isinstance(raw_seed, str) and not raw_seed.strip()):
            raw_seed = secrets.randbelow(_MAX_SEED_ID_32 - 1) + 1
        seed_id, seed_err = _validate_seed_id(raw_seed)
        if seed_err or seed_id is None:
            return {"ok": False, "error": seed_err or "invalid_seed_id"}
        hw_err = _validate_provision_hw_key(inp.get("hw_key"))
        if hw_err:
            return {"ok": False, "error": hw_err}
        spc_f = inp.get("spc_f")
        if spc_f is not None and (not isinstance(spc_f, str) or len(spc_f) > 128):
            return {"ok": False, "error": "invalid_spc_f"}
        try:
            _provision_output_dir(inp.get("out_dir"))
        except ValueError:
            return {"ok": False, "error": "invalid_output_dir"}

        norm_inp = dict(inp)
        norm_inp["profile_name"] = safe_prof
        norm_inp["seed_id"] = seed_id
        raw_resp = await provision_pool.run(_provision_in_worker, norm_inp, timeout=PROVISION_TIMEOUT_SEC)
        return _sanitize_provision_response(raw_resp)

    safe_action = str(action)[:64]
    return {"ok": False, "error": f"unknown_action: {safe_action}"}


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
                # Log diagnostics to stderr while never exposing local paths or internals over TCP.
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
    sign_pool = PoolHolder(
        max_workers=SIGNER_WORKERS,
        max_tasks_per_child=MAX_SIGNS_PER_WORKER,
        name="sign",
    )
    provision_pool = PoolHolder(
        max_workers=PROVISION_WORKERS,
        max_tasks_per_child=MAX_PROVISIONS_PER_WORKER,
        name="provision",
    )
    conn_sem = asyncio.Semaphore(MAX_TCP_CONNS)
    server = await asyncio.start_server(
        lambda r, w: handle_client(r, w, sign_pool, provision_pool, conn_sem),
        host=SIGNER_HOST,
        port=SIGNER_PORT,
        limit=STREAM_READER_LIMIT_BYTES,  # 16MB line limit for base64-encoded 8MB image search payloads
    )
    print(
        f"[svs-signer-pool] Listening on {SIGNER_HOST}:{SIGNER_PORT} "
        f"(sign_workers={SIGNER_WORKERS}, provision_workers={PROVISION_WORKERS}, "
        f"max_tcp_conns={MAX_TCP_CONNS}, max_tasks={MAX_SIGNS_PER_WORKER}, "
        f"auth={'enabled' if SIGNER_SECRET else 'disabled'}, "
        f"profiles_76b={_count_profiles()})",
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
