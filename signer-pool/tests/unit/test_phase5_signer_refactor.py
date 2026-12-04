"""Phase 5 Signer Pool Verification Suite (TC-R5.1 through TC-R5.6)."""

from __future__ import annotations

import ast
import asyncio
import base64
import configparser
import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

POOL_DIR = Path(__file__).resolve().parents[2]
if str(POOL_DIR) not in sys.path:
    sys.path.insert(0, str(POOL_DIR))

import config  # noqa: E402
import pool_server  # noqa: E402
import profiles  # noqa: E402
import workers  # noqa: E402


def _raise_ordinary_worker_runtime_error() -> None:
    raise RuntimeError("ordinary_business_failure_no_sigkill")


def _sample_base_tags() -> dict[int, str]:
    tags: dict[int, str] = {
        2: "00:00:00:00:00:00",
        3: "OLD_SERIAL",
        4: "old-uuid",
        5: "old-android-id",
        6: "old-t6",
        7: "old-t7",
        8: "0",
        9: "samsung",
        10: "SM-S908U1",
        12: "15",
        15: "00:00:00:00:00:00",
        16: "OLD_SSID",
        17: "old/fp",
        18: "[]",
        23: "0,0,0",
        28: "charging",
        29: "0",
        34: "[]",
        35: "0GB,0B,0B",
        36: "0GB,0,0B,0B",
        41: json.dumps({"N7": "old", "frida": {"frida_charact_files": ["x"]}, "injectso": {"old": []}}),
        47: "old",
        48: "old",
        49: "0",
        51: "old",
        52: "samsung",
        53: "old",
        56: json.dumps([{"T14": {"S3": "old", "gaid": "old"}}]),
        59: "old",
        60: "old",
        64: "127.0.0.1",
        83: "old",
        84: "old",
        85: "old",
        90: "35",
        91: "old",
        92: "old",
        95: "/tmp",
        96: "old",
        109: "[1]",
        117: "/old/libshpssdk.so",
        119: "1001",
        127: "35",
        145: "{}",
        148: "0",
        149: "0",
        156: "00:00:00:00:00:00",
        169: "0",
        170: "0",
        173: "0",
        185: "old",
        215: "old",
        218: "old218",
        219: "old219",
        220: "0",
        224: "old",
        226: "old",
        236: "{}",
        243: "[]",
        248: "old",
        252: "old",
        253: "old",
        256: "{}",
        267: "0",
        296: "fe80::1",
        311: "0",
        312: "0",
        326: "[]",
        346: "old",
        354: "old",
        383: "old",
        8193: "old",
        8194: "old",
        8268: "old",
        8269: "old",
        8323: "old",
    }
    for locked_tag in profiles.LOCKED_APK_INTEGRITY_HASH_TAGS:
        tags[locked_tag] = "placeholder"
    return tags


# =============================================================================
# TC-R5.1: profiles/identity.py single-pass synchronized identity before Stage-A
# =============================================================================


def test_tcr51_synchronized_identity_12_templates_before_stage_a() -> None:
    assert len(profiles.HARDWARE_TEMPLATES) == 12
    assert len(profiles.LOCKED_APK_INTEGRITY_HASH_TAGS) == 14

    base_tags = _sample_base_tags()
    seen_gsf_ids: set[str] = set()

    for idx, (hw_key, hw) in enumerate(profiles.HARDWARE_TEMPLATES.items(), start=1):
        seed_id = 8100 + idx
        ident = profiles.generate_synchronized_identity(
            seed_id=seed_id,
            hw_key=hw_key,
            base_tags=base_tags,
            profile_name=f"pw_sync_{idx}",
            now_ms=1786621068000,
        )
        props = ident.props
        tags = ident.tags

        # Deterministic reproducibility before Stage-A
        ident_repeat = profiles.generate_synchronized_identity(
            seed_id=seed_id,
            hw_key=hw_key,
            base_tags=base_tags,
            profile_name=f"pw_sync_{idx}",
            now_ms=1786621068000,
        )
        assert props == ident_repeat.props

        # Model, brand, fingerprint, serial, MAC, LAN IP, android_id, GAID, SPC_F
        assert props["ro.product.model"] == tags[10] == hw["model"]
        assert props["ro.product.brand"] == tags[9] == tags[52] == hw["brand"]
        assert props["ro.build.fingerprint"] == tags[17] == hw["fingerprint"]
        assert props["ro.serialno"] == props["ro.boot.serialno"] == tags[3]
        assert props["wifi_mac"] == props["mac_addr"] == tags[2] == tags[156]
        assert props["local_ip"] == tags[64]
        assert props["android_id"] == tags[5]
        assert props["gaid"] == json.loads(tags[56])[0]["T14"]["gaid"]
        assert props["spc_f"] == json.loads(tags[256])["sdf"]

        # ram, apk_rand1/2, wifi_list, ime_list, storage_gb, gsf_id (pre-Stage-A parity)
        ram_parts = [p.strip().rstrip("B") for p in tags[35].split(",")]
        assert props["ram"] == f"{ram_parts[1]}|{ram_parts[2]}"
        assert props["apk_rand1"] == tags[218]
        assert props["apk_rand2"] == tags[219]
        assert f"~~{props['apk_rand1']}/com.shopee.vn-{props['apk_rand2']}/" in tags[117]
        assert f"com.shopee.vn-{props['apk_rand2']}" in json.loads(tags[41])["injectso"]
        assert props["wifi_list"] == json.loads(tags[34])
        assert props["ime_list"] == json.loads(tags[18])
        assert tags[36].startswith(f"{props['storage_gb']}GB,")
        assert re.fullmatch(r"[0-9A-F]{16}", str(props["gsf_id"])) is not None
        seen_gsf_ids.add(str(props["gsf_id"]))

        # All 14 locked APK integrity hashes preserved identically
        for locked_tag, expected_hash in profiles.LOCKED_APK_INTEGRITY_HASH_TAGS.items():
            assert tags[locked_tag] == expected_hash

        # Subsequent Stage-A rounds (65530 & 65535 R2) keep identical device identity
        tags_65530 = ident.render_tags(base_tags, now_ms=1786621069000, round_idx=1, is_65530=True)
        tags_r2 = ident.render_tags(base_tags, now_ms=1786621070000, round_idx=2, is_65530=False)
        for stable_tag in (2, 3, 5, 9, 10, 17, 18, 34, 35, 36, 64, 218, 219):
            assert tags_65530[stable_tag] == tags[stable_tag]
            assert tags_r2[stable_tag] == tags[stable_tag]
        assert json.loads(tags_65530[256]) == {"sdf": props["spc_f"]}

    assert len(seen_gsf_ids) == 12


# =============================================================================
# TC-R5.2: Pure env config.py & 0 hardcoded external paths (incl. parent / "v2")
# =============================================================================


def test_tcr52_zero_hardcoded_external_paths_and_pure_env_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prod_py_files = [
        p
        for p in POOL_DIR.rglob("*.py")
        if "tests" not in p.relative_to(POOL_DIR).parts
    ]
    assert len(prod_py_files) >= 8

    forbidden_substrings = (
        r"D:\APP\MinShopee",
        r"D:\\APP\\MinShopee",
        "../v2/",
        "..\\v2\\",
    )
    parent_v2_re = re.compile(r"parent\s*/\s*['\"]v2['\"]")

    for py_file in prod_py_files:
        text = py_file.read_text(encoding="utf-8")
        for pat in forbidden_substrings:
            assert pat not in text, f"Forbidden hardcoded external path {pat!r} found in {py_file}"
        assert parent_v2_re.search(text) is None, f"Forbidden `parent / 'v2'` pattern found in {py_file}"

        # AST check for any Path BinOp dividing by literal "v2"
        tree = ast.parse(text, filename=str(py_file))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.BinOp)
                and isinstance(node.op, ast.Div)
                and isinstance(node.right, ast.Constant)
                and node.right.value == "v2"
            ):
                pytest.fail(f"Forbidden AST path division `/ 'v2'` found in {py_file}:{node.lineno}")

    # Env override check via tmp_path
    rootfs_tmp = tmp_path / "rootfs"
    profiles_tmp = tmp_path / "profiles"
    src_tmp = tmp_path / "signer_src"
    assets_tmp = tmp_path / "s22_assets"
    monkeypatch.setenv("SVS_ROOTFS_PATH", str(rootfs_tmp))
    monkeypatch.setenv("SVS_PROFILES_DIR", str(profiles_tmp))
    monkeypatch.setenv("SVS_SIGNER_SRC_DIR", str(src_tmp))
    monkeypatch.setenv("SVS_S22_ASSETS_DIR", str(assets_tmp))
    monkeypatch.delenv("SVS_MAX_TCP_CONNS", raising=False)

    cfg_env = config.load_config()
    assert cfg_env.rootfs_path == str(rootfs_tmp)
    assert cfg_env.profiles_dir == str(profiles_tmp)
    assert cfg_env.signer_src_dir == str(src_tmp)
    assert cfg_env.assets_dir == assets_tmp
    assert cfg_env.max_tcp_conns == 128

    # Unset env -> strict /opt/svs/native/* fallbacks
    for k in ("SVS_ROOTFS_PATH", "SVS_PROFILES_DIR", "SVS_SIGNER_SRC_DIR", "SVS_S22_ASSETS_DIR"):
        monkeypatch.delenv(k, raising=False)

    cfg_default = config.load_config()
    assert cfg_default.rootfs_path == "/opt/svs/native/arm64_rootfs"
    assert cfg_default.profiles_dir == "/opt/svs/native/profiles"
    assert cfg_default.signer_src_dir == "/opt/svs/native/signer_src"
    if not (POOL_DIR / "assets").is_dir():
        assert cfg_default.assets_dir.as_posix() == "/opt/svs/native/s22_assets"


# =============================================================================
# TC-R5.3: pool_server.py (<400L), workers.py, SVS_MAX_TCP_CONNS=128 & worker isolation
# =============================================================================


@pytest.mark.asyncio
async def test_tcr53_pool_server_workers_contracts_and_no_sigkill_on_business_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Line ceiling checks
    pool_lines = len((POOL_DIR / "pool_server.py").read_text(encoding="utf-8").splitlines())
    assert pool_lines < 400, f"pool_server.py must be < 400 lines, got {pool_lines}"
    for py_file in (POOL_DIR / "workers.py", *(POOL_DIR / "profiles").glob("*.py"), POOL_DIR / "config.py"):
        cnt = len(py_file.read_text(encoding="utf-8").splitlines())
        assert cnt <= 650, f"{py_file.name} exceeds 650-line ceiling ({cnt} lines)"

    # Default SVS_MAX_TCP_CONNS == 128
    monkeypatch.delenv("SVS_MAX_TCP_CONNS", raising=False)
    assert config.load_config().max_tcp_conns == 128
    assert pool_server._validate_seed_id(None) == (1001, None)

    # CSPRNG seed_id generation when omitted in provision_profile RPC
    captured_seeds: list[int] = []

    class _CapturePool:
        max_workers = 1

        def is_alive(self) -> bool:
            return True

        async def run(self, _fn: Any, norm_inp: dict[str, Any], timeout: float = 90.0) -> dict[str, Any]:
            captured_seeds.append(int(norm_inp["seed_id"]))
            return {"ok": True, "profile_name": norm_inp["profile_name"], "b1_len": 76, "device_model": "SM-S918B"}

    monkeypatch.setattr(pool_server, "PROFILES_DIR", str(tmp_path))
    monkeypatch.setattr(pool_server, "SIGNER_SECRET", "csprng_sec")
    cap = _CapturePool()
    for i in range(5):
        resp = await pool_server._dispatch_request(
            {
                "action": "provision_profile",
                "secret": "csprng_sec",
                "input": {"profile_name": f"pw_csprng_{i}", "hw_key": "auto"},
            },
            cap,  # type: ignore[arg-type]
            cap,  # type: ignore[arg-type]
        )
        assert resp["ok"] is True
    assert all(1 <= s <= workers._MAX_SEED_ID_32 for s in captured_seeds)
    assert len(set(captured_seeds)) >= 4, f"Expected CSPRNG distinct seed_ids, got {captured_seeds}"

    # Ordinary error in 1 worker MUST NOT rebuild / SIGKILL healthy workers in real PoolHolder
    holder = pool_server.PoolHolder(max_workers=2, max_tasks_per_child=10, name="tcr53_isolation")
    try:
        pid_before = await holder.run(workers.ping_worker, timeout=10.0)
        ex_before = holder.executor
        with pytest.raises(RuntimeError, match="ordinary_business_failure_no_sigkill"):
            await holder.run(_raise_ordinary_worker_runtime_error, timeout=10.0)
        assert holder.executor is ex_before, "Ordinary worker RuntimeError must NOT rebuild executor"
        assert holder.is_alive() is True
        live_procs = getattr(holder.executor, "_processes", {})
        assert pid_before in live_procs and live_procs[pid_before].is_alive(), (
            f"Healthy worker PID {pid_before} must remain alive after sibling ordinary error"
        )
        pids_after = set(
            await asyncio.gather(
                holder.run(workers.ping_worker, timeout=10.0),
                holder.run(workers.ping_worker, timeout=10.0),
            )
        )
        assert pids_after and pids_after.issubset(set(live_procs.keys()))
    finally:
        holder.shutdown(wait=False, cancel_futures=True)


def test_tcr51_write_profile_atomic_create_overwrite_and_rollback(tmp_path: Path) -> None:
    p0 = base64.b64encode(b"\x01" * 16).decode("ascii")
    p1 = base64.b64encode(b"\x02" * 76).decode("ascii")
    tok_v1 = f"{p0}|{p1}|v1|b|c"
    tok_v2 = f"{p0}|{p1}|v2|b|c"

    prof_dir = profiles.write_profile_atomic(
        target_root=tmp_path,
        profile_name="pw_atomic_01",
        risk_token=tok_v1,
        enc_dat_raw=b"\xaa\xbb\xcc",
        props={"ro.product.model": "SM-S918B", "b1_len": 76},
        tags_map={10: "SM-S918B", 119: "1001"},
    )
    assert (prof_dir / "device_token.txt").read_text(encoding="utf-8") == tok_v1
    assert (prof_dir / "enc_dat.bin").read_bytes() == b"\xaa\xbb\xcc"
    assert json.loads((prof_dir / "properties.json").read_text(encoding="utf-8"))["ro.product.model"] == "SM-S918B"
    assert json.loads((prof_dir / "tags_310.json").read_text(encoding="utf-8"))["10"] == "SM-S918B"

    # Atomic overwrite cleans up .tmp_ / .bak_ dirs
    profiles.write_profile_atomic(
        target_root=tmp_path,
        profile_name="pw_atomic_01",
        risk_token=tok_v2,
        enc_dat_raw=b"\xdd\xee",
        props={"ro.product.model": "23127PN0CG", "b1_len": 76},
        tags_map={10: "23127PN0CG"},
    )
    assert (prof_dir / "device_token.txt").read_text(encoding="utf-8") == tok_v2
    assert (prof_dir / "enc_dat.bin").read_bytes() == b"\xdd\xee"
    assert [p.name for p in tmp_path.iterdir()] == ["pw_atomic_01"]

    # Rollback preserves existing profile when serialization fails mid-write
    with pytest.raises(TypeError):
        profiles.write_profile_atomic(
            target_root=tmp_path,
            profile_name="pw_atomic_01",
            risk_token=tok_v1,
            enc_dat_raw=b"\x00",
            props={"bad": object()},
            tags_map={10: "bad"},
        )
    assert (prof_dir / "device_token.txt").read_text(encoding="utf-8") == tok_v2
    assert [p.name for p in tmp_path.iterdir()] == ["pw_atomic_01"]


# =============================================================================
# TC-R5.4: qiling_core black-box layout, pytest.ini marker & TLV 76B codec
# =============================================================================


def test_tcr54_qiling_core_pytest_ini_and_tlv_76b() -> None:
    assert (POOL_DIR / "qiling_core" / "__init__.py").is_file()
    assert (POOL_DIR / "qiling_core" / "exp9_runtime.py").is_file()
    assert (POOL_DIR / "qiling_core" / "s22_runtime.py").is_file()
    assert not (POOL_DIR / "qiling_runtime").exists(), "Legacy qiling_runtime/ must be removed"
    assert not (POOL_DIR / "device_gen_3layer.py").exists(), "Legacy device_gen_3layer.py must be removed"

    ini_path = POOL_DIR / "pytest.ini"
    assert ini_path.is_file()
    parser = configparser.ConfigParser()
    parser.read(ini_path, encoding="utf-8")
    assert "qiling_slow" in parser.get("pytest", "markers")

    # TLV pack -> parse round-trip + 76B riskToken validation
    xor_key = b"\x13\x37\xca\xfe"
    sample = {9: "samsung", 10: "SM-S918B", 119: "1001"}
    packed = profiles.pack_inner_tlv_buffer([119, 9, 10], sample, xor_key)
    parsed = profiles.parse_inner_tlv_clean(packed)
    assert parsed["tags"] == sample
    assert parsed["xor_key_hex"] == xor_key.hex()

    p0 = base64.b64encode(b"\x01" * 16).decode("ascii")
    p1_76 = base64.b64encode(b"\x02" * 76).decode("ascii")
    info_76 = profiles.decode_risk_token_info(f"{p0}|{p1_76}|a|b|c")
    assert info_76["valid"] is True and info_76["b1_len"] == 76

    p1_84 = base64.b64encode(b"\x02" * 84).decode("ascii")
    info_84 = profiles.decode_risk_token_info(f"{p0}|{p1_84}|a|b|c")
    assert info_84["b1_len"] == 84


# =============================================================================
# TC-R5.5: Static Dockerfile verification (every COPY exists & non-root USER svs)
# =============================================================================


def test_tcr55_dockerfile_copy_paths_and_non_root_user() -> None:
    dockerfile_text = (POOL_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^FROM\s+python:3\.12-slim-bookworm\b", dockerfile_text, re.MULTILINE)
    assert re.search(r"^USER\s+svs\b", dockerfile_text, re.MULTILINE)

    copied_sources: list[str] = []
    for raw_line in dockerfile_text.splitlines():
        line = raw_line.strip()
        if line.upper().startswith("COPY "):
            parts = line.split()
            assert len(parts) >= 3, f"Malformed COPY line: {line}"
            src = parts[1]
            copied_sources.append(src)
            assert (POOL_DIR / src).exists(), f"Dockerfile COPY source does not exist: {src}"

    for expected in ("requirements.txt", "config.py", "pool_server.py", "workers.py", "profiles", "qiling_core"):
        assert expected in copied_sources, f"Dockerfile missing COPY for {expected}"
    assert "device_gen_3layer.py" not in copied_sources
    assert "qiling_runtime" not in copied_sources


# =============================================================================
# TC-R5.6 (Part 1): TCP RPC `list_templates` auth + SSOT schema
# =============================================================================


@pytest.mark.asyncio
async def test_tcr56_tcp_rpc_list_templates_auth_and_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pool_server, "SIGNER_SECRET", "rpc_tpl_secret_56")

    class _NoopPool:
        max_workers = 1

        def is_alive(self) -> bool:
            return True

    server = await asyncio.start_server(
        lambda r, w: pool_server.handle_client(r, w, _NoopPool(), _NoopPool()),  # type: ignore[arg-type]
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
                line = await asyncio.wait_for(reader.readline(), timeout=5.0)
                return json.loads(line.decode("utf-8"))

            # Missing or wrong secret MUST be rejected with unauthorized
            assert await rpc({"action": "list_templates"}) == {"ok": False, "error": "unauthorized"}
            assert await rpc({"action": "list_templates", "secret": "wrong"}) == {"ok": False, "error": "unauthorized"}

            # Valid secret returns exact 12-template SSOT catalog + 8 live_verified_76b
            res = await rpc({"action": "list_templates", "secret": "rpc_tpl_secret_56", "req_id": "req-tpl-1"})
            assert res["ok"] is True
            assert res["req_id"] == "req-tpl-1"
            templates = res["templates"]
            assert len(templates) == 12
            assert sum(int(t["weight_pct"]) for t in templates) == 100
            assert sum(1 for t in templates if t["live_verified_76b"]) == 8
            for item in templates:
                assert set(item.keys()) == {"hw_key", "short", "model", "weight_pct", "live_verified_76b"}
                assert isinstance(item["hw_key"], str) and item["hw_key"]
                assert isinstance(item["short"], str) and item["short"]
                assert isinstance(item["model"], str) and item["model"]
                assert isinstance(item["weight_pct"], int) and item["weight_pct"] > 0
                assert isinstance(item["live_verified_76b"], bool)
        finally:
            writer.close()
            await writer.wait_closed()
    finally:
        server.close()
        await server.wait_closed()
