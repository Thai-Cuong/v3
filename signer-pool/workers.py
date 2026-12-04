"""Worker process entrypoints, request validators & profile filesystem helpers for Signer Pool."""

from __future__ import annotations

import base64
import gc
import hashlib
import json
import os
import re
import signal
import sys
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import config
from profiles import HARDWARE_TEMPLATES, provision_device_profile

_PROFILE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_MAX_SEED_ID_32 = 2_147_483_647
_MAX_SEED_ID_64 = 9_223_372_036_854_775_807
_WORKER_SIGNER = None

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


def profile_roots(profiles_dir: str | None = None) -> list[Path]:
    """Return ONLY the configured 3-Layer 76B PROFILES_DIR (never legacy V2 84B roots)."""
    raw = config.PROFILES_DIR if profiles_dir is None else profiles_dir
    if not raw:
        return []
    p = Path(raw)
    if p.is_dir():
        return [p]
    return []


def is_contained_file(file_path: Path, parent_resolved: Path) -> bool:
    if not file_path.exists() or file_path.is_symlink() or not file_path.is_file():
        return False
    try:
        return file_path.resolve().is_relative_to(parent_resolved)
    except OSError:
        return False


def is_valid_profile_dir(p: Path, base_resolved: Path | None = None) -> bool:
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
    return is_contained_file(p / "properties.json", resolved) and is_contained_file(p / "enc_dat.bin", resolved)


def decode_device_token_b1_len(token_str: str) -> int | None:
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


def inspect_profile_b1_len(prof_dir: Path) -> int | None:
    """Return actual decoded b1_len from device_token.txt inside prof_dir, or None if missing/invalid."""
    try:
        prof_resolved = prof_dir.resolve()
    except OSError:
        return None
    tok_file = prof_dir / "device_token.txt"
    if not is_contained_file(tok_file, prof_resolved):
        return None
    try:
        raw_tok = tok_file.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    return decode_device_token_b1_len(raw_tok)


def sanitize_profile_name(raw: Any) -> str:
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


def resolve_profile_path(name: str, profiles_dir: str | None = None) -> Path | None:
    try:
        safe = sanitize_profile_name(name)
    except ValueError:
        return None
    for root in profile_roots(profiles_dir):
        try:
            base = root.resolve()
            raw_cand = base / safe
            if raw_cand.is_symlink():
                return None
            cand = raw_cand.resolve()
            if cand != base and cand.is_relative_to(base) and is_valid_profile_dir(raw_cand, base):
                return cand
        except OSError:
            return None
    return None


def validate_url(raw_url: Any) -> tuple[str | None, str | None]:
    if not isinstance(raw_url, str):
        return None, "invalid_url"
    u = raw_url.strip()
    if not u or len(u) > config.MAX_URL_LEN:
        return None, "invalid_url"
    parsed = urlparse(u)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None, "invalid_url"
    return u, None


def validate_body(inp: dict[str, Any]) -> tuple[bytes | None, str | None]:
    raw_bytes = inp.get("body_bytes")
    if isinstance(raw_bytes, (bytes, bytearray)):
        if len(raw_bytes) > config.MAX_BODY_BYTES:
            return None, "body_too_large"
        return bytes(raw_bytes), None

    body_b64 = inp.get("body_b64")
    if body_b64 is not None:
        if not isinstance(body_b64, str):
            return None, "invalid_body_type"
        if body_b64:
            if len(body_b64) > (config.MAX_BODY_BYTES * 2):
                return None, "body_too_large"
            try:
                decoded = base64.b64decode(body_b64, validate=True)
            except Exception:
                return None, "invalid_body_b64"
            if len(decoded) > config.MAX_BODY_BYTES:
                return None, "body_too_large"
            return decoded, None

    body = inp.get("body")
    if body is None:
        return b"", None
    if not isinstance(body, str):
        return None, "invalid_body_type"
    encoded = body.encode("utf-8")
    if len(encoded) > config.MAX_BODY_BYTES:
        return None, "body_too_large"
    return encoded, None


def validate_seed_id(raw_seed: Any) -> tuple[int | None, str | None]:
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


def validate_sign_request_input(
    inp: dict[str, Any],
    profiles_dir: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    raw_prof = inp.get("profile_name")
    if raw_prof is None or (isinstance(raw_prof, str) and raw_prof.strip() == ""):
        return None, "profile_not_found"
    try:
        safe_prof = sanitize_profile_name(raw_prof)
    except ValueError:
        return None, "invalid_profile_name"

    url, url_err = validate_url(inp.get("url"))
    if url_err:
        return None, url_err

    decoded_body, body_err = validate_body(inp)
    if body_err or decoded_body is None:
        return None, body_err or "invalid_body_type"

    prof_dir = resolve_profile_path(safe_prof, profiles_dir=profiles_dir)
    if prof_dir is None:
        return None, "profile_not_found"

    b1_len = inspect_profile_b1_len(prof_dir)
    if b1_len != config.REQUIRED_B1_LEN:
        return None, "profile_not_3layer_76b"

    return {
        "profile_name": safe_prof,
        "url": url,
        "body_bytes": decoded_body,
    }, None


def validate_provision_hw_key(raw_hw_key: Any) -> str | None:
    """Validate hw_key eagerly in the RPC handler so invalid templates fail immediately."""
    if raw_hw_key is None:
        return None
    if not isinstance(raw_hw_key, str):
        return "invalid_hw_key"
    cleaned = raw_hw_key.strip()
    if not cleaned or cleaned == "auto":
        return None
    if cleaned not in HARDWARE_TEMPLATES:
        return "invalid_hw_key"
    return None


def find_so_path(rootfs: str) -> str:
    for rel in (Path("lib64") / "libshpssdk.so", Path("system") / "lib64" / "libshpssdk.so"):
        cand = Path(rootfs) / rel
        if cand.is_file():
            return str(cand)
    return str(Path(rootfs) / "lib64" / "libshpssdk.so")


def ping_worker() -> int:
    return os.getpid()


def _load_worker_signer(profile_name: str, force_reload: bool = False):
    """Lazily initialize TunedShopeeSignerV2 inside each isolated sign worker process."""
    global _WORKER_SIGNER
    cfg = config.load_config()
    safe_profile = sanitize_profile_name(profile_name)
    resolved_dir = resolve_profile_path(safe_profile, profiles_dir=cfg.profiles_dir)
    if resolved_dir is None:
        raise FileNotFoundError("profile_not_found")
    if inspect_profile_b1_len(resolved_dir) != config.REQUIRED_B1_LEN:
        raise ValueError("profile_not_3layer_76b")

    base_dir_str = str(resolved_dir.parent)
    if force_reload:
        _WORKER_SIGNER = None
    if _WORKER_SIGNER is None:
        src_p = Path(cfg.signer_src_dir)
        if src_p.is_dir():
            if str(src_p) not in sys.path:
                sys.path.insert(0, str(src_p))
            parent_p = src_p.parent
            if str(parent_p) not in sys.path:
                sys.path.append(str(parent_p))
        from tune_qiling_parameters_v2 import TunedShopeeSignerV2  # type: ignore

        so_path = find_so_path(cfg.rootfs_path)
        _WORKER_SIGNER = TunedShopeeSignerV2(
            rootfs_path=cfg.rootfs_path,
            so_path=so_path,
            default_profile=safe_profile,
            profile_base_dir=base_dir_str,
        )
    elif getattr(_WORKER_SIGNER, "profile_name", "") != safe_profile:
        _WORKER_SIGNER.set_profile(safe_profile, profile_base_dir=base_dir_str)

    return _WORKER_SIGNER


def sign_in_worker(inp: dict[str, Any]) -> dict[str, Any]:
    global _WORKER_SIGNER
    t0 = time.perf_counter()

    if (
        isinstance(inp.get("body_bytes"), (bytes, bytearray))
        and isinstance(inp.get("profile_name"), str)
        and isinstance(inp.get("url"), str)
    ):
        profile_name = inp["profile_name"]
        url = inp["url"]
        body_bytes = bytes(inp["body_bytes"])
    else:
        validated, err = validate_sign_request_input(inp, profiles_dir=config.load_config().profiles_dir)
        if err or validated is None:
            return {"ok": False, "error": err or "invalid_input"}
        profile_name = validated["profile_name"]
        url = validated["url"]
        decoded_bytes, body_err = validate_body(validated)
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


def provision_output_dir(requested: Any, profiles_dir: str | None = None) -> str:
    """Keep RPC callers from selecting arbitrary filesystem write locations."""
    configured_raw = config.PROFILES_DIR if profiles_dir is None else profiles_dir
    configured = Path(configured_raw).resolve()
    if requested:
        try:
            candidate = Path(str(requested)).expanduser().resolve()
        except (OSError, ValueError) as exc:
            raise ValueError("invalid profile output directory") from exc
        if candidate != configured:
            raise ValueError("invalid profile output directory")
    return str(configured)


def sanitize_provision_error(raw_err: Any) -> str:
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


def sanitize_provision_response(raw_resp: dict[str, Any]) -> dict[str, Any]:
    """Strip host filesystem paths and enforce b1_len == 76 on provision results."""
    if not isinstance(raw_resp, dict):
        return {"ok": False, "error": "provision_failed"}
    resp = {k: v for k, v in raw_resp.items() if k not in ("profile_dir", "assets_dir", "rootfs_path")}
    if resp.get("ok"):
        b1_len = resp.get("b1_len")
        if b1_len != config.REQUIRED_B1_LEN:
            return {"ok": False, "error": "profile_not_3layer_76b"}
        resp["is_3layer_76b"] = True
        resp["search_ready"] = True
        if not resp.get("device_model") and resp.get("model"):
            resp["device_model"] = resp["model"]
        return resp
    raw_err = resp.get("error")
    safe_err = sanitize_provision_error(raw_err)
    if safe_err != str(raw_err or "").strip():
        print(f"[signer-pool] provision error sanitized: {raw_err!r} -> {safe_err}", file=sys.stderr, flush=True)
    return {"ok": False, "error": safe_err}


def provision_in_worker(inp: dict[str, Any]) -> dict[str, Any]:
    prof_name = sanitize_profile_name(inp.get("profile_name"))
    seed_id, seed_err = validate_seed_id(inp.get("seed_id"))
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
    out_dir = provision_output_dir(inp.get("out_dir"), profiles_dir=config.load_config().profiles_dir)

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
        safe_err = sanitize_provision_error(msg)
        if safe_err != msg:
            print(f"[signer-pool] provision ValueError sanitized: {msg!r} -> {safe_err}", file=sys.stderr, flush=True)
        return {"ok": False, "error": safe_err}

    return sanitize_provision_response(res)


def list_profiles_local(limit: int = 200, profiles_dir: str | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for base in profile_roots(profiles_dir):
        base_resolved = base.resolve()
        source_name = base.name
        entries = sorted(base.iterdir(), key=lambda p: p.name)
        for entry in entries:
            if entry.name in seen or not is_valid_profile_dir(entry, base_resolved):
                continue
            seen.add(entry.name)
            props_file = entry / "properties.json"
            try:
                props = json.loads(props_file.read_text(encoding="utf-8"))
            except Exception:
                props = {}
            b1_len = inspect_profile_b1_len(entry)
            is_76b = b1_len == config.REQUIRED_B1_LEN
            out.append(
                {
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
                }
            )
            if len(out) >= limit:
                return out
    return out


def count_profiles(profiles_dir: str | None = None) -> int:
    seen: set[str] = set()
    for base in profile_roots(profiles_dir):
        try:
            base_resolved = base.resolve()
            for p in base.iterdir():
                if is_valid_profile_dir(p, base_resolved) and inspect_profile_b1_len(p) == config.REQUIRED_B1_LEN:
                    seen.add(p.name)
        except Exception:
            pass
    return len(seen)


def reap_killed_procs(procs: list[Any]) -> None:
    """Reap SIGKILLed worker processes in background so parent process never leaks zombies."""
    for proc in procs:
        try:
            if proc is not None and hasattr(proc, "join"):
                proc.join(timeout=1.0)
        except Exception:
            pass


def kill_executor_workers(ex: ProcessPoolExecutor) -> list[int]:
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
        threading.Thread(target=reap_killed_procs, args=(killed_procs,), daemon=True).start()
    return killed
