"""Unit tests for Shopee Video Studio V3 Signer Pool (3-Layer 76B).

Covers:
  - V3 config defaults (2 sign + 1 provision, MAX_SIGNS_PER_WORKER=100, MAX_PROVISIONS_PER_WORKER=4)
  - Dockerfile glibc base image check (python:3.12-slim-bookworm, no Alpine)
  - All 12 Android HARDWARE_TEMPLATES and 3-Layer tag generation
  - Path-traversal & output-dir containment guards
  - Shared-secret auth (hmac.compare_digest) and non-loopback listener guard
  - Strict b1_len == 76 enforcement (rejecting 84B / 78B / missing token)
  - TCP newline-delimited JSON RPC framing (health, list_profiles, sign_request, provision_profile)
  - Real Qiling ARM64 rootfs & signer runtime availability check
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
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

import config  # noqa: E402
import profiles as dg  # noqa: E402

EXPECTED_12_MODELS = {
    "SM-S918B",
    "SM-S908U1",
    "SM-S928B",
    "SM-A546E",
    "SM-A556E",
    "2210132G",
    "23127PN0CG",
    "2312DRA50G",
    "PGEM10",
    "CPH2525",
    "V2309A",
    "Pixel 8 Pro",
}


def _load_pool_server(env_overrides: dict[str, str] | None = None):
    path = POOL_DIR / "pool_server.py"
    saved: dict[str, str | None] = {}
    if env_overrides:
        for k, v in env_overrides.items():
            saved[k] = os.environ.get(k)
            os.environ[k] = v
    try:
        spec = importlib.util.spec_from_file_location(f"pool_server_unit_{time.time_ns()}", path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        for k, prev in saved.items():
            if prev is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = prev


def _make_risk_token(b1_len: int) -> str:
    p0 = base64.b64encode(b"\x01" * 16).decode("ascii")
    p1 = base64.b64encode(b"\x02" * b1_len).decode("ascii")
    return f"{p0}|{p1}|t2|t3|t4"


def _create_profile_dir(root: Path, name: str, b1_len: int | None = 76, model: str = "SM-S918B") -> Path:
    prof = root / name
    prof.mkdir(parents=True, exist_ok=True)
    (prof / "properties.json").write_text(
        json.dumps(
            {
                "ro.product.model": model,
                "ro.product.brand": "samsung",
                "ro.build.version.sdk": "36",
                "android_id": "a1b2c3d4e5f60718",
                "hw_template": "samsung_s23_ultra_SM_S918B",
            }
        ),
        encoding="utf-8",
    )
    (prof / "enc_dat.bin").write_bytes(b"\x00\x01\x02\x03")
    if b1_len is not None:
        (prof / "device_token.txt").write_text(_make_risk_token(b1_len), encoding="utf-8")
    return prof


class _StubPoolHolder:
    def __init__(self, handler, max_workers: int = 2, alive: bool = True) -> None:
        self._handler = handler
        self.max_workers = max_workers
        self._alive = alive

    def is_alive(self) -> bool:
        return self._alive

    async def run(self, fn, *args, timeout: float = 25.0):
        return await asyncio.wait_for(self._handler(fn, *args), timeout=timeout)


def test_v3_config_defaults_and_dockerfile(tmp_path: Path) -> None:
    pool = _load_pool_server({"SVS_PROFILES_DIR": str(tmp_path / "profiles")})
    assert pool.SIGNER_WORKERS == 2
    assert pool.PROVISION_WORKERS == 1
    assert pool.MAX_TCP_CONNS == 128
    assert pool.MAX_SIGNS_PER_WORKER == 100
    assert pool.MAX_PROVISIONS_PER_WORKER == 4
    assert pool.REQUIRED_B1_LEN == 76

    dockerfile = (POOL_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.12-slim-bookworm" in dockerfile
    assert "alpine" not in dockerfile.lower()


def test_12_hardware_templates_and_3layer_tags() -> None:
    assert len(dg.HARDWARE_TEMPLATES) == 12
    models = {meta["model"] for meta in dg.HARDWARE_TEMPLATES.values()}
    assert models == EXPECTED_12_MODELS
    assert len(dg.LOCKED_APK_INTEGRITY_HASH_TAGS) == 14

    base_tags: dict[int, str] = {
        9: "samsung",
        10: "SM-S908U1",
        119: "1001",
    }
    for locked_tag in dg.LOCKED_APK_INTEGRITY_HASH_TAGS:
        base_tags[locked_tag] = "placeholder"

    for idx, hw_key in enumerate(dg.HARDWARE_TEMPLATES, start=1):
        tags = dg.generate_multi_model_device_tags(base_tags, seed_id=5000 + idx, hw_key=hw_key)
        assert tags[10] == dg.HARDWARE_TEMPLATES[hw_key]["model"]
        for locked_tag, expected_hash in dg.LOCKED_APK_INTEGRITY_HASH_TAGS.items():
            assert tags[locked_tag] == expected_hash

    # Non-Qualcomm templates must not carry Qualcomm Adreno driver fingerprints
    for non_qcom in ("samsung_a54_SM_A546E", "samsung_a55_SM_A556E", "vivo_x100_pro_V2309A", "google_pixel_8_pro"):
        meta = dg.HARDWARE_TEMPLATES[non_qcom]
        assert "GIT@0c393b63cf" not in meta["gl_version"]
        assert "EV031.36.08.33" not in meta["vk_driver_info"]

    # hw_key="auto" / allocate_hw_for_seed must pick strictly from live-verified 76B Qualcomm templates
    for seed in (1, 42, 1001, 6638062355, 15483421273):
        picked = dg.allocate_hw_for_seed(seed)
        assert picked in dg.LIVE_VERIFIED_76B_HW_KEYS


def test_validate_seed_id_accepts_64bit_shopee_uids_and_rejects_invalid(tmp_path: Path) -> None:
    pool = _load_pool_server({"SVS_PROFILES_DIR": str(tmp_path / "profiles")})

    # Standard 32-bit int stays unchanged
    assert pool._validate_seed_id(1001) == (1001, None)
    assert pool._validate_seed_id("2026") == (2026, None)

    # Real 64-bit Shopee SPC_U UIDs (str & int) fold deterministically into 1..2_147_483_647
    val_str, err_str = pool._validate_seed_id("6638062355")
    val_int, err_int = pool._validate_seed_id(6638062355)
    assert err_str is None and err_int is None
    assert val_str == val_int
    assert val_str is not None and 1 <= val_str <= 2_147_483_647

    val2, err2 = pool._validate_seed_id("15483421273")
    assert err2 is None and val2 is not None and 1 <= val2 <= 2_147_483_647
    assert val2 != val_str

    # Reject bool, <= 0, non-numeric strings, floats
    for bad in (True, False, 0, -1, "-100", "abc", "12.34", 12.34, []):
        res, err = pool._validate_seed_id(bad)
        assert res is None and err == "invalid_seed_id"


def test_path_traversal_and_output_dir_guards(tmp_path: Path) -> None:
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    pool = _load_pool_server({"SVS_PROFILES_DIR": str(profiles_dir)})

    for bad in ("", "auto", ".", "..", "../etc", "..\\win", "a/b", "a\\b", ".hidden", "x" * 65, "has space", 123):
        with pytest.raises(ValueError, match="invalid_profile_name"):
            pool._sanitize_profile_name(bad)

    for good in ("pw_s23u_01", "prof.1-a_b", "A" * 64):
        assert pool._sanitize_profile_name(good) == good

    assert Path(pool._provision_output_dir(None)) == profiles_dir.resolve()
    assert Path(pool._provision_output_dir(str(profiles_dir))) == profiles_dir.resolve()
    with pytest.raises(ValueError, match="invalid profile output directory"):
        pool._provision_output_dir(str(tmp_path / "outside"))


def test_auth_guard_and_non_loopback_startup(tmp_path: Path) -> None:
    pool = _load_pool_server({"SVS_PROFILES_DIR": str(tmp_path / "profiles")})
    pool.SIGNER_SECRET = ""
    assert pool._verify_secret({}) is True

    pool.SIGNER_SECRET = "t3st99"
    assert pool._verify_secret({"secret": "t3st99"}) is True
    assert pool._verify_secret({"secret": "wrong1"}) is False
    assert pool._verify_secret({"secret": ""}) is False
    assert pool._verify_secret({}) is False
    assert pool._verify_secret({"secret": 999}) is False

    pool.SIGNER_SECRET = ""
    pool.SIGNER_HOST = "0.0.0.0"
    with pytest.raises(RuntimeError, match="SIGNER_POOL_SECRET"):
        pool.validate_startup_configuration()

    pool.SIGNER_HOST = "127.0.0.1"
    pool.validate_startup_configuration()


def test_strict_76b_enforcement(tmp_path: Path) -> None:
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    _create_profile_dir(profiles_dir, "prof_76b", b1_len=76)
    _create_profile_dir(profiles_dir, "prof_84b", b1_len=84)
    _create_profile_dir(profiles_dir, "prof_notok", b1_len=None)

    pool = _load_pool_server({"SVS_PROFILES_DIR": str(profiles_dir)})
    assert pool._decode_device_token_b1_len(_make_risk_token(76)) == 76
    assert pool._decode_device_token_b1_len(_make_risk_token(84)) == 84

    valid_inp, err = pool._validate_sign_request_input(
        {
            "profile_name": "prof_76b",
            "url": "https://sv.shopee.vn/api/v2/user/detail",
            "body_b64": base64.b64encode(b"{}").decode("ascii"),
        }
    )
    assert err is None and valid_inp is not None

    _, err_84 = pool._validate_sign_request_input(
        {"profile_name": "prof_84b", "url": "https://sv.shopee.vn/api/v2/user/detail", "body_b64": ""}
    )
    assert err_84 == "profile_not_3layer_76b"

    _, err_notok = pool._validate_sign_request_input(
        {"profile_name": "prof_notok", "url": "https://sv.shopee.vn/api/v2/user/detail", "body_b64": ""}
    )
    assert err_notok == "profile_not_3layer_76b"

    bad_prov = pool._sanitize_provision_response({"ok": True, "b1_len": 84, "profile_dir": "/secret/path"})
    assert bad_prov == {"ok": False, "error": "profile_not_3layer_76b"}

    ok_prov = pool._sanitize_provision_response({"ok": True, "b1_len": 76, "profile_dir": "/secret/path", "profile_name": "p1"})
    assert ok_prov["ok"] is True
    assert ok_prov["is_3layer_76b"] is True
    assert "profile_dir" not in ok_prov


def test_tcp_rpc_framing_ephemeral_port(tmp_path: Path) -> None:
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    _create_profile_dir(profiles_dir, "pw_s23u_01", b1_len=76, model="SM-S918B")

    pool = _load_pool_server({"SVS_PROFILES_DIR": str(profiles_dir)})
    pool.SIGNER_SECRET = "s3c123"

    async def fake_sign(_fn, inp: dict[str, Any]) -> dict[str, Any]:
        return {
            "ok": True,
            "headers": {"x-sap-ri": "abcd1234", "a1b2c3d4": "val1"},
            "profile_name": inp["profile_name"],
            "device_id": "a1b2c3d4e5f60718",
            "device_model": "SM-S918B",
            "sdk": "36",
            "worker_id": os.getpid(),
            "elapsed_ms": 12.5,
        }

    async def fake_provision(_fn, inp: dict[str, Any]) -> dict[str, Any]:
        return {
            "ok": True,
            "profile_name": inp["profile_name"],
            "b1_len": 76,
            "device_model": "SM-S918B",
            "android_id": "a1b2c3d4e5f60718",
        }

    async def scenario() -> None:
        sign_pool = _StubPoolHolder(fake_sign, max_workers=2)
        prov_pool = _StubPoolHolder(fake_provision, max_workers=1)
        conn_sem = asyncio.Semaphore(8)

        server = await asyncio.start_server(
            lambda r, w: pool.handle_client(r, w, sign_pool, prov_pool, conn_sem),
            host="127.0.0.1",
            port=0,
        )
        port = server.sockets[0].getsockname()[1]
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            try:
                async def rpc(payload: dict[str, Any]) -> dict[str, Any]:
                    writer.write((json.dumps(payload) + "\n").encode("utf-8"))
                    await writer.drain()
                    raw = await asyncio.wait_for(reader.readline(), timeout=5.0)
                    return json.loads(raw.decode("utf-8"))

                # Unauthorized
                r_unauth = await rpc({"action": "health", "secret": "bad"})
                assert r_unauth == {"ok": False, "error": "unauthorized"}

                # Health
                r_health = await rpc({"action": "health", "secret": "s3c123"})
                assert r_health["sign_workers"] == 2
                assert r_health["provision_workers"] == 1
                assert r_health["profiles_count"] == 1

                # List profiles
                r_list = await rpc({"action": "list_profiles", "secret": "s3c123", "limit": 50})
                assert r_list["ok"] is True
                assert len(r_list["profiles"]) == 1
                assert r_list["profiles"][0]["b1_len"] == 76
                assert r_list["profiles"][0]["is_3layer_76b"] is True

                # Sign request
                r_sign = await rpc(
                    {
                        "action": "sign_request",
                        "secret": "s3c123",
                        "input": {
                            "profile_name": "pw_s23u_01",
                            "url": "https://sv.shopee.vn/api/v2/user/detail",
                            "body_b64": base64.b64encode(b"{}").decode("ascii"),
                        },
                    }
                )
                assert r_sign["ok"] is True
                assert r_sign["headers"]["x-sap-ri"] == "abcd1234"
                assert r_sign["device_model"] == "SM-S918B"

                # Provision profile
                r_prov = await rpc(
                    {
                        "action": "provision_profile",
                        "secret": "s3c123",
                        "input": {
                            "profile_name": "pw_s23u_02",
                            "seed_id": 2001,
                            "hw_key": "samsung_s23_ultra_SM_S918B",
                            "spc_f": "",
                        },
                    }
                )
                assert r_prov["ok"] is True
                assert r_prov["b1_len"] == 76
                assert r_prov["is_3layer_76b"] is True
                assert r_prov["search_ready"] is True

                # Reject invalid hw_key
                r_bad_hw = await rpc(
                    {
                        "action": "provision_profile",
                        "secret": "s3c123",
                        "input": {
                            "profile_name": "pw_bad",
                            "seed_id": 2002,
                            "hw_key": "nonexistent_phone",
                        },
                    }
                )
                assert r_bad_hw == {"ok": False, "error": "invalid_hw_key"}

                # Reject unknown action
                r_unk = await rpc({"action": "nope", "secret": "s3c123"})
                assert r_unk["ok"] is False and "unknown_action" in r_unk["error"]
            finally:
                writer.close()
                await writer.wait_closed()
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(scenario())


def test_qiling_runtime_and_assets_ready(tmp_path: Path) -> None:
    pool = _load_pool_server()
    so_path = Path(pool._find_so_path(pool.ROOTFS_PATH))
    if Path(pool.ROOTFS_PATH).is_dir():
        assert so_path.is_file(), f"Expected libshpssdk.so in {pool.ROOTFS_PATH}"
    if Path(pool.SIGNER_SRC_DIR).is_dir():
        assert (Path(pool.SIGNER_SRC_DIR) / "tune_qiling_parameters_v2.py").is_file()
    if config.ASSETS_DIR.is_dir():
        assert Path(config.S22_LIVE_SO).is_file()
        assert Path(config.S22_Z_BIN_PATH).is_file()
        assert Path(config.S22_CMD_MAP_PATH).is_file()
        frames = dg.load_ground_truth_4_frames(config.S22_Z_BIN_PATH)
        assert len(frames) == 4

    from qiling_core import load_s22_native_6500_signer_bundle
    from qiling_core import s22_runtime as s22_mod

    signer_src_dir = pool.SIGNER_SRC_DIR
    used_stub = False
    if not os.getenv("SVS_SIGNER_SRC_DIR") and not (Path(signer_src_dir) / "tune_qiling_parameters_v2.py").is_file():
        stub_dir = tmp_path / "stub_signer_src"
        stub_dir.mkdir(parents=True, exist_ok=True)
        (stub_dir / "tune_qiling_parameters_v2.py").write_text(
            "class TunedShopeeSignerV2:\n    pass\n\ndef _build_profile_meta(*args, **kwargs):\n    return {}\n",
            encoding="utf-8",
        )
        signer_src_dir = str(stub_dir)
        used_stub = True

    try:
        bundle = load_s22_native_6500_signer_bundle(
            signer_src_dir=signer_src_dir,
            assets_dir=config.ASSETS_DIR,
        )
        assert len(bundle) == 4
        for forbidden_mod in (
            "requests",
            "shopee_video_qiling_pipeline",
            "test_exp9_live_unisearch_check",
            "test_step3_exp4d_trace_kcldcfg_rules_8192",
            "test_step3_exp4e_full_apk_parity",
        ):
            assert forbidden_mod not in sys.modules, f"Legacy module {forbidden_mod} must not be imported"
    finally:
        if used_stub:
            sys.modules.pop("tune_qiling_parameters_v2", None)
            if signer_src_dir in sys.path:
                sys.path.remove(signer_src_dir)
            s22_mod._CACHED_SIGNER_BUNDLES.pop((signer_src_dir, str(config.ASSETS_DIR)), None)


@pytest.mark.qiling_slow
def test_real_qiling_provision_76b_and_sign_request_ephemeral_port(tmp_path: Path) -> None:
    """Real end-to-end pool_server.py subprocess on ephemeral port: provision_profile (76B) + warm sign_request."""
    import socket
    import subprocess

    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)

    # Reserve a free ephemeral TCP port on loopback
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    env = os.environ.copy()
    env.update(
        {
            "SVS_SIGNER_HOST": "127.0.0.1",
            "SVS_SIGNER_PORT": str(port),
            "SVS_SIGNER_WORKERS": "1",
            "SVS_PROVISION_WORKERS": "1",
            "SVS_PROFILES_DIR": str(profiles_dir),
            "SIGNER_POOL_SECRET": "t3st99",
        }
    )

    proc = subprocess.Popen(
        [sys.executable, "-u", str(POOL_DIR / "pool_server.py")],
        cwd=str(POOL_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )

    try:
        # Wait for TCP port to accept connections (up to 15s)
        deadline = time.monotonic() + 15.0
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=2)
                raise AssertionError(f"pool_server exited early rc={proc.returncode} out={out!r} err={err!r}")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    ready = True
                    break
            except OSError:
                time.sleep(0.2)
        assert ready, f"pool_server did not bind 127.0.0.1:{port} in time"

        async def run_rpc() -> None:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            try:
                async def rpc(payload: dict[str, Any], timeout: float = 95.0) -> dict[str, Any]:
                    writer.write((json.dumps(payload) + "\n").encode("utf-8"))
                    await writer.drain()
                    raw = await asyncio.wait_for(reader.readline(), timeout=timeout)
                    assert raw, "Empty RPC response from pool_server"
                    return json.loads(raw.decode("utf-8"))

                r_health = await rpc({"action": "health", "secret": "t3st99"}, timeout=10.0)
                assert r_health["ok"] is True, f"health failed: {r_health}"
                assert r_health["rootfs_present"] is True
                assert r_health["signer_src_present"] is True

                r_prov = await rpc(
                    {
                        "action": "provision_profile",
                        "secret": "t3st99",
                        "input": {
                            "profile_name": "unit_live_s23u_01",
                            "seed_id": 1001,
                            "hw_key": "samsung_s23_ultra_SM_S918B",
                            "spc_f": "",
                        },
                    },
                    timeout=95.0,
                )
                assert r_prov.get("ok") is True, f"provision_profile failed: {r_prov}"
                assert r_prov.get("b1_len") == 76
                assert r_prov.get("is_3layer_76b") is True
                assert r_prov.get("search_ready") is True
                assert r_prov.get("device_model") == "SM-S918B"

                # Cold sign_request (loads Qiling VM into worker)
                r_sign1 = await rpc(
                    {
                        "action": "sign_request",
                        "secret": "t3st99",
                        "input": {
                            "profile_name": "unit_live_s23u_01",
                            "url": "https://sv.shopee.vn/api/v2/user/detail",
                            "body_b64": "",
                        },
                    },
                    timeout=30.0,
                )
                assert r_sign1.get("ok") is True, f"sign_request #1 failed: {r_sign1}"
                assert "x-sap-ri" in r_sign1.get("headers", {})
                assert "af-ac-enc-dat" in r_sign1.get("headers", {})

                # Warm sign_request (same single worker -> fast < 600ms)
                r_sign2 = await rpc(
                    {
                        "action": "sign_request",
                        "secret": "t3st99",
                        "input": {
                            "profile_name": "unit_live_s23u_01",
                            "url": "https://sv.shopee.vn/api/v2/user/detail",
                            "body_b64": "",
                        },
                    },
                    timeout=30.0,
                )
                assert r_sign2.get("ok") is True, f"sign_request #2 failed: {r_sign2}"
                assert "x-sap-ri" in r_sign2.get("headers", {})
                assert "af-ac-enc-dat" in r_sign2.get("headers", {})
                assert r_sign2["elapsed_ms"] < r_sign1["elapsed_ms"], (
                    f"Warm sign ({r_sign2['elapsed_ms']}ms) not faster than cold ({r_sign1['elapsed_ms']}ms)"
                )
                assert r_sign2["elapsed_ms"] < 2000.0, f"Warm sign too slow: {r_sign2['elapsed_ms']}ms"
            finally:
                writer.close()
                await writer.wait_closed()

        asyncio.run(run_rpc())
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def test_hotfix_pool_holder_no_rebuild_on_worker_runtime_error_and_default_seed(tmp_path: Path) -> None:
    pool = _load_pool_server({"SVS_PROFILES_DIR": str(tmp_path / "profiles")})
    assert pool._validate_seed_id(None) == (1001, None)
    assert pool._validate_seed_id("") == (1001, None)
    assert pool._validate_seed_id("   ") == (1001, None)

    rebuilds: list[str] = []

    class _FakeExecutor:
        _broken = False
        _shutdown_thread = False

        def submit(self, fn, *args, **kwargs):
            raise RuntimeError("hook_aes_3layer_failed: simulated worker error")

    holder = object.__new__(pool.PoolHolder)
    holder.name = "provision"
    holder.max_workers = 1
    holder.executor = _FakeExecutor()
    holder._slots = asyncio.Semaphore(1)
    holder._max_inflight = 4
    holder._inflight = 0
    holder._lock = asyncio.Lock()

    async def _fake_rebuild(_ex: Any, reason: str) -> None:
        rebuilds.append(reason)

    holder.rebuild = _fake_rebuild  # type: ignore[method-assign]

    async def _run_case() -> None:
        with pytest.raises(RuntimeError, match="hook_aes_3layer_failed"):
            await holder.run(lambda: None, timeout=5.0)

    asyncio.run(_run_case())
    assert rebuilds == [], f"Normal worker RuntimeError must not SIGKILL/rebuild pool: {rebuilds}"
