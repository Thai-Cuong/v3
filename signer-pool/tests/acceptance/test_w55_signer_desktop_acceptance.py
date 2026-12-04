"""R1 Independent Acceptance Suite — Wave 5.5 FIX_T3_signer_desktop.

Independently verifies 100% of Wave 5.5 P1 fixes in `signer-pool/` and `desktop/`:
1. AUD-022:
   - `MAX_BODY_BYTES == 8 MiB` and `STREAM_READER_LIMIT_BYTES == 16 MiB`.
   - Live `pool_server.py` TCP subprocess accepts an exact 8 MiB binary payload (~10.67 MiB base64 JSON line)
     without `LimitOverrunError`, rejects `8 MiB + 1B` with `body_too_large` while keeping the TCP connection
     healthy, and rejects raw lines `> 16 MiB` cleanly with `request_too_large`.
   - End-to-end `handle_client` TCP dispatch delivers an 8 MiB binary payload intact to the sign worker.
2. AUD-030:
   - Real `PoolHolder` (`ProcessPoolExecutor`) kills hung child worker PIDs at the OS level on `TimeoutError`
     and immediately rebuilds a fresh executor so neither `provision_pool` (`WORKERS=1`) nor `sign_pool`
     (`WORKERS=2`) ever deadlocks or leaks zombie processes.
   - `action == "health"` verifies BOTH `sign_pool.is_alive()` and `provision_pool.is_alive()`, exposing
     `sign_alive` and `provision_alive` and returning `ok: False` (`sign_pool_unhealthy` /
     `provision_pool_unhealthy`) when either pool is broken or shut down.
3. AUD-025:
   - `desktop/cmd/shopeevideo/main.go` configures `:17890` `OriginsFunc` with `[st.ServerURL, st.EffectiveWebURL()]`,
     all 5 browser-facing routes (`/health`, `/media/`, `/thumb/`, `/frame/`, `/local/import`) apply
     `setCORS(w, r, getOrigins()...)` while `/pair` stays strictly non-CORS.
   - Real `go build -ldflags "-X svs/desktop/internal/config.TrustedServerHostsOverride=..."` links the exact
     symbol into `ShopeeVideo.exe` (PE `MZ` executable) and Go CORS + trusted-host security tests pass.
4. AUD-026:
   - `.ibytedtos.com` is present in `desktop/internal/tunnel/client.go` `allowedSuffixes` (matching
     `desktop/internal/media/downloader.go`) and verified via Go `http_proxy` target allowlist tests.
"""

from __future__ import annotations

import asyncio
import base64
import ctypes
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
POOL_DIR = REPO_ROOT / "signer-pool"
DESKTOP_DIR = REPO_ROOT / "desktop"

if str(POOL_DIR) not in sys.path:
    sys.path.insert(0, str(POOL_DIR))

import pool_server as ps  # noqa: E402


def _find_free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _is_port_open(port: int, timeout: float = 0.25) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _is_pid_alive(pid: int) -> bool:
    """Cross-platform check whether an OS process PID is still alive."""
    if pid <= 0:
        return False
    if os.name == "nt":
        process_query_limited_information = 0x1000
        still_active = 259
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(process_query_limited_information, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return int(exit_code.value) == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _write_76b_profile(root: Path, name: str) -> Path:
    prof = root / name
    prof.mkdir(parents=True, exist_ok=True)
    (prof / "properties.json").write_text(
        json.dumps(
            {
                "ro.product.model": "SM-S918B",
                "ro.product.brand": "samsung",
                "ro.build.version.sdk": "36",
                "android_id": "1122334455667788",
            }
        ),
        encoding="utf-8",
    )
    (prof / "enc_dat.bin").write_bytes(b"\xca\xfe\xba\xbe" * 4)
    p0 = base64.b64encode(b"\x10" * 16).decode("ascii")
    p1 = base64.b64encode(b"\x20" * 76).decode("ascii")
    (prof / "device_token.txt").write_text(f"{p0}|{p1}|s2|s3|s4", encoding="utf-8")
    return prof


def _send_jsonl_line(sock: socket.socket, raw_bytes: bytes) -> dict[str, Any]:
    sock.sendall(raw_bytes)
    chunks: list[bytes] = []
    while True:
        buf = sock.recv(65536)
        if not buf:
            raise ConnectionError("EOF before newline from signer TCP server")
        chunks.append(buf)
        if b"\n" in buf:
            break
    line = b"".join(chunks).split(b"\n", 1)[0]
    return json.loads(line.decode("utf-8"))


def _terminate_process_tree(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        proc.kill()
    try:
        proc.wait(timeout=10.0)
    except subprocess.TimeoutExpired:
        proc.kill()


def test_aud022_live_subprocess_8mb_body_and_16mb_stream_framing(tmp_path: Path) -> None:
    assert ps.MAX_BODY_BYTES == 8 * 1024 * 1024
    assert ps.STREAM_READER_LIMIT_BYTES == 16 * 1024 * 1024

    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    _write_76b_profile(profiles_dir, "prof_w55_live")

    port = _find_free_tcp_port()
    rpc_secret = "r1_w55_ephemeral_test_token"
    env = os.environ.copy()
    env.update(
        {
            "SVS_SIGNER_HOST": "127.0.0.1",
            "SVS_SIGNER_PORT": str(port),
            "SVS_SIGNER_WORKERS": "2",
            "SVS_PROVISION_WORKERS": "1",
            "SVS_PROFILES_DIR": str(profiles_dir),
            "SIGNER_POOL_SECRET": rpc_secret,
        }
    )

    proc = subprocess.Popen(
        [sys.executable, "-u", str(POOL_DIR / "pool_server.py")],
        cwd=str(POOL_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out = (proc.stdout.read() if proc.stdout else b"").decode("utf-8", errors="replace")
                pytest.fail(f"pool_server.py exited prematurely ({proc.returncode}): {out}")
            if _is_port_open(port):
                break
            time.sleep(0.1)
        else:
            pytest.fail(f"pool_server.py failed to listen on 127.0.0.1:{port} within 20s")

        with socket.create_connection(("127.0.0.1", port), timeout=30.0) as sock:
            # 1) Health check over live TCP must report both pools alive (AUD-030 + AUD-022)
            health = _send_jsonl_line(
                sock,
                (json.dumps({"secret": rpc_secret, "action": "health"}) + "\n").encode("utf-8"),
            )
            assert health["sign_alive"] is True
            assert health["provision_alive"] is True
            assert health["sign_workers"] == 2
            assert health["provision_workers"] == 1

            # 2) Exact 8 MiB binary payload (~10.67 MiB base64 JSON line > old 2 MiB StreamReader & 4 MiB body cap)
            # Uses a non-existent profile name so validation passes `_validate_body` (proving 0 LimitOverrunError
            # and 0 body_too_large) and reaches `_resolve_profile_path` -> `profile_not_found`.
            exact_8mb_b64 = base64.b64encode(b"\x5a" * (8 * 1024 * 1024)).decode("ascii")
            assert len(exact_8mb_b64) > 10 * 1024 * 1024  # > 10 MiB wire line
            r_8mb = _send_jsonl_line(
                sock,
                (
                    json.dumps(
                        {
                            "secret": rpc_secret,
                            "action": "sign_request",
                            "input": {
                                "profile_name": "prof_absent_after_8mb_body_ok",
                                "url": "https://sv.shopee.vn/api/v4/search/search_items",
                                "body_b64": exact_8mb_b64,
                            },
                        }
                    )
                    + "\n"
                ).encode("utf-8"),
            )
            assert r_8mb["ok"] is False
            assert r_8mb["error"] == "profile_not_found", (
                f"Expected 8 MiB body to pass StreamReader & _validate_body, got: {r_8mb.get('error')}"
            )

            # 3) 8 MiB + 1 byte binary payload (~10.67 MiB JSON line < 16 MiB StreamReader) must return body_too_large
            # on the SAME persistent socket without dropping the connection!
            over_8mb_b64 = base64.b64encode(b"\x5b" * (8 * 1024 * 1024 + 1)).decode("ascii")
            r_over_body = _send_jsonl_line(
                sock,
                (
                    json.dumps(
                        {
                            "secret": rpc_secret,
                            "action": "sign_request",
                            "input": {
                                "profile_name": "prof_w55_live",
                                "url": "https://sv.shopee.vn/api/v4/search/search_items",
                                "body_b64": over_8mb_b64,
                            },
                        }
                    )
                    + "\n"
                ).encode("utf-8"),
            )
            assert r_over_body == {"ok": False, "error": "body_too_large"}

            # Confirm socket is still alive after body_too_large
            r_list = _send_jsonl_line(
                sock,
                (json.dumps({"secret": rpc_secret, "action": "list_profiles"}) + "\n").encode("utf-8"),
            )
            assert r_list["ok"] is True
            assert any(p["profile_name"] == "prof_w55_live" for p in r_list["profiles"])

        # 4) Raw line > 16 MiB must trigger StreamReader limit cleanly -> {"ok": False, "error": "request_too_large"}
        with socket.create_connection(("127.0.0.1", port), timeout=30.0) as sock2:
            oversized_line = (b'{"secret":"' + rpc_secret.encode("ascii") + b'","pad":"') + (
                b"A" * (16 * 1024 * 1024 + 65536)
            ) + b'"}\n'
            # Send until server responds or stops reading, then read JSON error line
            try:
                sock2.sendall(oversized_line)
            except OSError:
                pass
            chunks: list[bytes] = []
            while True:
                buf = sock2.recv(65536)
                if not buf:
                    break
                chunks.append(buf)
                if b"\n" in buf:
                    break
            raw_reply = b"".join(chunks).split(b"\n", 1)[0]
            resp_too_large = json.loads(raw_reply.decode("utf-8"))
            assert resp_too_large == {"ok": False, "error": "request_too_large"}
    finally:
        _terminate_process_tree(proc)
        deadline_close = time.monotonic() + 10.0
        while time.monotonic() < deadline_close and _is_port_open(port):
            time.sleep(0.1)
        assert not _is_port_open(port), f"Ephemeral port {port} still open after pool_server teardown"


@pytest.mark.asyncio
async def test_aud022_exact_8mb_dispatched_end_to_end_to_sign_pool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_76b_profile(tmp_path, "prof_8mb_dispatch")
    monkeypatch.setattr(ps, "PROFILES_DIR", str(tmp_path))
    monkeypatch.setattr(ps, "SIGNER_SECRET", "w55_dispatch_tok")

    received_lengths: list[int] = []

    class _StubPool:
        max_workers = 2

        def is_alive(self) -> bool:
            return True

        async def run(self, _fn: Any, validated: dict[str, Any], timeout: float = 25.0) -> dict[str, Any]:
            decoded, err = ps._validate_body(validated)
            assert err is None and decoded is not None
            received_lengths.append(len(decoded))
            return {"ok": True, "headers": {"af-ac-enc-sz-token": "ok"}, "profile_name": validated["profile_name"]}

    server = await asyncio.start_server(
        lambda r, w: ps.handle_client(r, w, _StubPool(), _StubPool()),  # type: ignore[arg-type]
        host="127.0.0.1",
        port=0,
        limit=ps.STREAM_READER_LIMIT_BYTES,
    )
    port = server.sockets[0].getsockname()[1]
    try:
        payload_8mb = b"\x89PNG\r\n\x1a\n" + (b"\x7f" * (8 * 1024 * 1024 - 8))
        req = {
            "secret": "w55_dispatch_tok",
            "action": "sign_request",
            "input": {
                "profile_name": "prof_8mb_dispatch",
                "url": "https://sv.shopee.vn/api/v4/search/search_items",
                "body_b64": base64.b64encode(payload_8mb).decode("ascii"),
            },
        }
        reader, writer = await asyncio.open_connection("127.0.0.1", port, limit=ps.STREAM_READER_LIMIT_BYTES)
        try:
            writer.write((json.dumps(req) + "\n").encode("utf-8"))
            await writer.drain()
            resp_raw = await asyncio.wait_for(reader.readline(), timeout=20.0)
            resp = json.loads(resp_raw.decode("utf-8"))
            assert resp["ok"] is True
            assert received_lengths == [8 * 1024 * 1024]
        finally:
            writer.close()
            await writer.wait_closed()
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_aud030_hung_worker_os_pid_terminated_and_no_deadlock_on_1_and_2_worker_pools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Part A: 1-worker provision_pool — hang sole worker, prove OS PID dies AND next task succeeds immediately
    prov_holder = ps.PoolHolder(max_workers=1, max_tasks_per_child=5, name="r1_provision")
    try:
        hung_pid = await prov_holder.run(ps._ping_worker, timeout=10.0)
        assert isinstance(hung_pid, int) and hung_pid > 0
        assert _is_pid_alive(hung_pid) is True
        prev_ex = prov_holder.executor

        with pytest.raises(TimeoutError):
            await prov_holder.run(time.sleep, 60.0, timeout=0.5)

        assert prov_holder.executor is not prev_ex
        assert prov_holder.is_alive() is True

        # Verify OS-level termination of hung worker PID (no leaked zombie eating RAM/CPU)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and _is_pid_alive(hung_pid):
            await asyncio.sleep(0.05)
        assert _is_pid_alive(hung_pid) is False, f"Hung worker PID {hung_pid} leaked alive after TimeoutError rebuild!"

        t0 = time.monotonic()
        fresh_pid = await prov_holder.run(ps._ping_worker, timeout=10.0)
        elapsed = time.monotonic() - t0
        assert elapsed < 5.0
        assert fresh_pid != hung_pid
    finally:
        prov_holder.shutdown(wait=False, cancel_futures=True)

    # Part B: 2-worker sign_pool — hang both workers concurrently, prove pool recovers cleanly
    sign_holder = ps.PoolHolder(max_workers=2, max_tasks_per_child=10, name="r1_sign")
    try:
        warm_pid = await sign_holder.run(ps._ping_worker, timeout=10.0)
        assert warm_pid > 0

        results = await asyncio.gather(
            sign_holder.run(time.sleep, 60.0, timeout=0.5),
            sign_holder.run(time.sleep, 60.0, timeout=0.5),
            return_exceptions=True,
        )
        assert all(isinstance(r, TimeoutError) for r in results)
        assert sign_holder.is_alive() is True

        p1, p2 = await asyncio.gather(
            sign_holder.run(ps._ping_worker, timeout=10.0),
            sign_holder.run(ps._ping_worker, timeout=10.0),
        )
        assert p1 > 0 and p2 > 0
    finally:
        sign_holder.shutdown(wait=False, cancel_futures=True)

    # Part C: Real PoolHolder `health` matrix (both alive vs provision dead vs sign dead)
    rootfs = tmp_path / "rootfs"
    (rootfs / "lib64").mkdir(parents=True)
    (rootfs / "lib64" / "libshpssdk.so").write_bytes(b"\x7fELF")
    src = tmp_path / "signer_src"
    src.mkdir(parents=True)
    (src / "tune_qiling_parameters_v2.py").write_text("X = 1\n", encoding="utf-8")
    prof_dir = tmp_path / "profiles"
    prof_dir.mkdir(parents=True)

    monkeypatch.setattr(ps, "ROOTFS_PATH", str(rootfs))
    monkeypatch.setattr(ps, "SIGNER_SRC_DIR", str(src))
    monkeypatch.setattr(ps, "PROFILES_DIR", str(prof_dir))
    monkeypatch.setattr(ps, "SIGNER_SECRET", "")

    sp = ps.PoolHolder(max_workers=2, max_tasks_per_child=10, name="sign_hc")
    pp = ps.PoolHolder(max_workers=1, max_tasks_per_child=5, name="prov_hc")
    try:
        h_both = await ps._dispatch_request({"action": "health"}, sp, pp)
        assert h_both["ok"] is True
        assert h_both["sign_alive"] is True
        assert h_both["provision_alive"] is True
        assert h_both["error"] == ""

        # Break provision_pool -> health MUST turn red with provision_pool_unhealthy
        pp.shutdown(wait=False, cancel_futures=True)
        assert pp.is_alive() is False
        h_prov_down = await ps._dispatch_request({"action": "health"}, sp, pp)
        assert h_prov_down["ok"] is False
        assert h_prov_down["sign_alive"] is True
        assert h_prov_down["provision_alive"] is False
        assert h_prov_down["error"] == "provision_pool_unhealthy"

        # Break sign_pool -> sign_pool_unhealthy
        sp.shutdown(wait=False, cancel_futures=True)
        assert sp.is_alive() is False
        h_sign_down = await ps._dispatch_request({"action": "health"}, sp, pp)
        assert h_sign_down["ok"] is False
        assert h_sign_down["sign_alive"] is False
        assert h_sign_down["provision_alive"] is False
        assert h_sign_down["error"] == "sign_pool_unhealthy"
    finally:
        sp.shutdown(wait=False, cancel_futures=True)
        pp.shutdown(wait=False, cancel_futures=True)


def test_aud025_desktop_cors_effective_web_url_and_real_ldflags_build(tmp_path: Path) -> None:
    runtime_go = (DESKTOP_DIR / "internal" / "app" / "runtime.go").read_text(encoding="utf-8")
    server_go = (DESKTOP_DIR / "internal" / "localhttp" / "server.go").read_text(encoding="utf-8")
    localhttp_handlers_src = "\n".join(
        (DESKTOP_DIR / "internal" / "localhttp" / name).read_text(encoding="utf-8")
        for name in ("server.go", "handlers_media.go", "handlers_import.go")
    )
    store_go = (DESKTOP_DIR / "internal" / "config" / "store.go").read_text(encoding="utf-8")

    # 1) app/runtime.go passes OriginsFunc combining ServerURL and EffectiveWebURL()
    assert "st.EffectiveWebURL()" in runtime_go
    assert "OriginsFunc: getAllowedOrigins" in runtime_go

    # 2) All 5 browser-accessible localhttp routes call setCORS(w, r, h.getOrigins()...) while /pair stays non-CORS
    cors_calls = re.findall(r"setCORS\(w,\s*r,\s*(?:h\.)?getOrigins\(\)\.\.\.\)", localhttp_handlers_src)
    assert len(cors_calls) == 5, f"Expected 5 CORS-protected routes in localhttp handlers, found {len(cors_calls)}"
    pair_section = server_go.split('mux.HandleFunc("/pair"', 1)[1].split('mux.HandleFunc("/media/"', 1)[0]
    assert "setCORS" not in pair_section, "/pair local IPC endpoint must never emit CORS headers"

    # 3) store.go exposes TrustedServerHostsOverride & normalizes HTTPS-only hostnames
    assert "var TrustedServerHostsOverride" in store_go
    assert "SVS_TRUSTED_SERVER_HOSTS" in store_go

    # 4) Compile real ShopeeVideo.exe with `-ldflags "-X svs/desktop/internal/config.TrustedServerHostsOverride=..."`
    # If the Go symbol path were misspelled or unexported, the Go linker drops the string and it will NOT exist in PE!
    sentinel_host = "r1-ldflags-sentinel-w55.oraclecloud.example.com"
    out_exe = tmp_path / "ShopeeVideo_w55_ldflags.exe"
    build_proc = subprocess.run(
        [
            "go",
            "build",
            "-ldflags",
            f"-X svs/desktop/internal/config.TrustedServerHostsOverride={sentinel_host}",
            "-o",
            str(out_exe),
            "./cmd/shopeevideo",
        ],
        cwd=str(DESKTOP_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert build_proc.returncode == 0, f"go build -ldflags failed:\n{build_proc.stdout}"
    exe_bytes = out_exe.read_bytes()
    assert exe_bytes[:2] == b"MZ", "Built ShopeeVideo_w55_ldflags.exe is not a valid Windows PE binary"
    assert sentinel_host.encode("ascii") in exe_bytes, (
        "Linker failed to inject svs/desktop/internal/config.TrustedServerHostsOverride into ShopeeVideo.exe!"
    )

    # 5) Run Go tests across config & localhttp with -count=1 (uncached)
    test_proc = subprocess.run(
        ["go", "test", "-count=1", "-v", "./internal/config", "./internal/localhttp"],
        cwd=str(DESKTOP_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert test_proc.returncode == 0, f"Go config/localhttp tests failed:\n{test_proc.stdout}"


def test_aud026_desktop_tunnel_allows_ibytedtos_and_matches_downloader() -> None:
    client_go = (DESKTOP_DIR / "internal" / "tunnel" / "client.go").read_text(encoding="utf-8")
    downloader_go = (DESKTOP_DIR / "internal" / "media" / "downloader.go").read_text(encoding="utf-8")

    # Verify `.ibytedtos.com` is inside `allowedSuffixes` block in `tunnel/client.go`
    suffix_block_match = re.search(r"var\s+allowedSuffixes\s*=\s*\[\]string\{([\s\S]*?)\}", client_go)
    assert suffix_block_match is not None, "Could not locate allowedSuffixes in desktop/internal/tunnel/client.go"
    suffixes = set(re.findall(r'"([^"]+)"', suffix_block_match.group(1)))
    assert ".ibytedtos.com" in suffixes
    assert ".ibyteimg.com" in suffixes
    assert ".byteimg.com" in suffixes
    assert "ibytedtos.com" in downloader_go

    # Run uncached Go tunnel tests
    tunnel_proc = subprocess.run(
        ["go", "test", "-count=1", "-v", "./internal/tunnel"],
        cwd=str(DESKTOP_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert tunnel_proc.returncode == 0, f"Go tunnel tests failed:\n{tunnel_proc.stdout}"
