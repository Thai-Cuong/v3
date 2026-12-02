"""Wave 5.5 unit tests for Signer Pool P1 fixes (AUD-022 & AUD-030).

Covers:
  - AUD-022: MAX_BODY_BYTES = 8 MB, STREAM_READER_LIMIT_BYTES = 16 MB, and TCP framing
    of >4 MB base64-encoded image payloads without LimitOverrunError.
  - AUD-030: Killing hung worker PIDs & rebuilding PoolHolder on TimeoutError so a single
    hung worker never deadlocks a 1-worker provision_pool; and action == 'health' checking
    both sign_pool.is_alive() and provision_pool.is_alive().
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

POOL_DIR = Path(__file__).resolve().parents[2]
if str(POOL_DIR) not in sys.path:
    sys.path.insert(0, str(POOL_DIR))

import pool_server  # noqa: E402


class _FakePoolHolder:
    def __init__(self, handler=None, max_workers: int = 1, alive: bool = True) -> None:
        self._handler = handler
        self.max_workers = max_workers
        self._alive = alive

    def is_alive(self) -> bool:
        return self._alive

    async def run(self, fn, *args, timeout: float = 10.0) -> Any:
        if self._handler is not None:
            return self._handler(fn, *args)
        return {"ok": True}


def _make_valid_76b_profile(root: Path, name: str = "prof_w55_test") -> Path:
    prof = root / name
    prof.mkdir(parents=True, exist_ok=True)
    (prof / "properties.json").write_text(
        json.dumps(
            {
                "ro.product.model": "SM-S918B",
                "ro.product.brand": "samsung",
                "ro.build.version.sdk": "36",
                "android_id": "a1b2c3d4e5f60718",
            }
        ),
        encoding="utf-8",
    )
    (prof / "enc_dat.bin").write_bytes(b"\x01\x02\x03\x04")
    p0 = base64.b64encode(b"\x01" * 16).decode("ascii")
    p1 = base64.b64encode(b"\x02" * 76).decode("ascii")
    (prof / "device_token.txt").write_text(f"{p0}|{p1}|t2|t3|t4", encoding="utf-8")
    return prof


def test_aud022_body_and_stream_limits() -> None:
    assert pool_server.MAX_BODY_BYTES == 8 * 1024 * 1024
    assert pool_server.STREAM_READER_LIMIT_BYTES == 16 * 1024 * 1024

    # 6 MB raw binary -> ~8 MB base64 string must be accepted
    raw_6mb = b"\xff" * (6 * 1024 * 1024)
    b64_6mb = base64.b64encode(raw_6mb).decode("ascii")
    decoded, err = pool_server._validate_body({"body_b64": b64_6mb})
    assert err is None
    assert decoded is not None and len(decoded) == len(raw_6mb)

    # > 8 MB raw binary must be rejected with body_too_large
    raw_over = b"\xaa" * (8 * 1024 * 1024 + 1)
    b64_over = base64.b64encode(raw_over).decode("ascii")
    decoded_over, err_over = pool_server._validate_body({"body_b64": b64_over})
    assert decoded_over is None
    assert err_over == "body_too_large"


@pytest.mark.asyncio
async def test_aud022_tcp_server_accepts_large_base64_image_payload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _make_valid_76b_profile(tmp_path, "prof_img_8mb")
    monkeypatch.setattr(pool_server, "PROFILES_DIR", str(tmp_path))
    monkeypatch.setattr(pool_server, "SIGNER_SECRET", "w55_secret")

    seen_sizes: list[int] = []

    def fake_sign(_fn, validated: dict[str, Any]) -> dict[str, Any]:
        raw, err = pool_server._validate_body(validated)
        assert err is None and raw is not None
        seen_sizes.append(len(raw))
        return {"ok": True, "headers": {"x-sap-ri": "ok"}, "profile_name": validated["profile_name"]}

    sign_pool = _FakePoolHolder(handler=fake_sign, max_workers=2, alive=True)
    prov_pool = _FakePoolHolder(max_workers=1, alive=True)

    server = await asyncio.start_server(
        lambda r, w: pool_server.handle_client(r, w, sign_pool, prov_pool),
        host="127.0.0.1",
        port=0,
        limit=pool_server.STREAM_READER_LIMIT_BYTES,
    )
    port = server.sockets[0].getsockname()[1]
    try:
        # 5 MB image -> ~6.67 MB base64 JSON line (far above old 2 MB limit)
        img_bytes = b"\x89PNG" + (b"\x42" * (5 * 1024 * 1024 - 4))
        req = {
            "secret": "w55_secret",
            "action": "sign_request",
            "input": {
                "profile_name": "prof_img_8mb",
                "url": "https://sv.shopee.vn/api/v4/search/search_items",
                "body_b64": base64.b64encode(img_bytes).decode("ascii"),
            },
        }
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", port, limit=pool_server.STREAM_READER_LIMIT_BYTES
        )
        try:
            writer.write((json.dumps(req) + "\n").encode("utf-8"))
            await writer.drain()
            raw_line = await asyncio.wait_for(reader.readline(), timeout=15.0)
            resp = json.loads(raw_line.decode("utf-8"))
            assert resp["ok"] is True
            assert seen_sizes == [len(img_bytes)]
        finally:
            writer.close()
            await writer.wait_closed()
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_aud030_pool_holder_kills_hung_worker_and_rebuilds_on_timeout() -> None:
    holder = pool_server.PoolHolder(max_workers=1, max_tasks_per_child=10, name="provision_test")
    try:
        # Warm up the single worker and capture its PID
        initial_pid = await holder.run(pool_server._ping_worker, timeout=10.0)
        assert isinstance(initial_pid, int) and initial_pid > 0
        old_executor = holder.executor

        # Hang the sole worker well past timeout
        with pytest.raises(TimeoutError):
            await holder.run(time.sleep, 30.0, timeout=0.4)

        # Executor must have been replaced with a fresh, alive pool
        assert holder.executor is not old_executor
        assert holder.is_alive() is True

        # Subsequent task must succeed immediately on a brand-new worker PID (no deadlock!)
        new_pid = await holder.run(pool_server._ping_worker, timeout=10.0)
        assert isinstance(new_pid, int) and new_pid > 0
        assert new_pid != initial_pid
    finally:
        holder.shutdown(wait=False, cancel_futures=True)


@pytest.mark.asyncio
async def test_aud030_health_checks_both_sign_and_provision_pools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rootfs = tmp_path / "rootfs"
    (rootfs / "lib64").mkdir(parents=True)
    (rootfs / "lib64" / "libshpssdk.so").write_bytes(b"ELF")
    src = tmp_path / "src"
    src.mkdir(parents=True)
    (src / "tune_qiling_parameters_v2.py").write_text("# stub\n", encoding="utf-8")

    monkeypatch.setattr(pool_server, "ROOTFS_PATH", str(rootfs))
    monkeypatch.setattr(pool_server, "SIGNER_SRC_DIR", str(src))
    monkeypatch.setattr(pool_server, "PROFILES_DIR", str(tmp_path / "profiles"))
    os.makedirs(tmp_path / "profiles", exist_ok=True)
    monkeypatch.setattr(pool_server, "SIGNER_SECRET", "")

    # 1) Both healthy -> ok=True
    r_ok = await pool_server._dispatch_request(
        {"action": "health"},
        _FakePoolHolder(max_workers=2, alive=True),
        _FakePoolHolder(max_workers=1, alive=True),
    )
    assert r_ok["ok"] is True
    assert r_ok["sign_alive"] is True
    assert r_ok["provision_alive"] is True
    assert r_ok["error"] == ""

    # 2) provision_pool dead -> ok=False with provision_pool_unhealthy
    r_prov_dead = await pool_server._dispatch_request(
        {"action": "health"},
        _FakePoolHolder(max_workers=2, alive=True),
        _FakePoolHolder(max_workers=1, alive=False),
    )
    assert r_prov_dead["ok"] is False
    assert r_prov_dead["sign_alive"] is True
    assert r_prov_dead["provision_alive"] is False
    assert r_prov_dead["error"] == "provision_pool_unhealthy"

    # 3) sign_pool dead -> ok=False with sign_pool_unhealthy
    r_sign_dead = await pool_server._dispatch_request(
        {"action": "health"},
        _FakePoolHolder(max_workers=2, alive=False),
        _FakePoolHolder(max_workers=1, alive=True),
    )
    assert r_sign_dead["ok"] is False
    assert r_sign_dead["sign_alive"] is False
    assert r_sign_dead["provision_alive"] is True
    assert r_sign_dead["error"] == "sign_pool_unhealthy"
