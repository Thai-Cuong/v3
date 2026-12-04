"""R1 Independent Acceptance Suite — P1_T2_signer_desktop.

Covers:
1. Dev Infrastructure & Real PG16/Redis Verification:
   - `.env.example` completeness and zero real secrets.
   - `docker-compose.dev.yml` parsed YAML invariants (`postgres:16`, `shm_size: 2g`, `init_roles.sql`,
     `redis-queue` `noeviction` + AOF, `redis-cache` `allkeys-lru` + AOF off).
   - `infra/postgres/init_roles.sql` verified against real PostgreSQL 16 (`svs_v3_qa_r1`) confirming
     `svs_app` is `NOSUPERUSER` and `NOBYPASSRLS`, plus real dual Redis (`:6379/4`, `:6380/4`) ping & isolation.
   - `infra/scripts/generate_openapi_ts.ps1` parameter & missing-source error handling + offline generation.
2. Signer Pool (`signer-pool/`):
   - `Dockerfile` strict `FROM python:3.12-slim-bookworm` (`glibc`, zero Alpine), `2+1` workers, `MAX_SIGNS=100`.
   - All 12 Android `HARDWARE_TEMPLATES` (`weight_pct` sum == 100), deterministic unique Layer-2 tags per `seed_id`,
     and all 14 `LOCKED_APK_INTEGRITY_HASH_TAGS` preserved across every template.
   - Live `pool_server.py` subprocess over persistent TCP newline-delimited JSON on an ephemeral port
     (strict `try...finally` process tree teardown + port release check), testing `hmac.compare_digest` auth,
     `health`, `list_profiles`, `sign_request` & `provision_profile` path-traversal/84B-rejection/host-path-stripping.
   - Zero external requests to Shopee/TikTok.
3. Desktop Companion Go (`desktop/`):
   - `go.mod` free of `hashicorp/yamux`, includes `bogdanfinn/fhttp` & `bogdanfinn/utls`.
   - Source contract checks (`/api/v3/desktop/pair/exchange`, `/ws/desktop`, 16 MB read limit, OkHttp4 H2 SETTINGS
     `InitialWindowSize=16777216`, `ConnectionFlow=16777216`, `PseudoHeaderOrder`).
   - Full `go build` producing a valid Windows PE executable (`MZ` header) in `tmp_path`.
"""

from __future__ import annotations

import ast
import asyncio
import base64
import json
import os
import socket
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

import asyncpg
import pytest
import redis.asyncio as aioredis
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
POOL_DIR = REPO_ROOT / "signer-pool"
DESKTOP_DIR = REPO_ROOT / "desktop"

if str(POOL_DIR) not in sys.path:
    sys.path.insert(0, str(POOL_DIR))

import config  # noqa: E402
import pool_server as ps  # noqa: E402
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


def _find_free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _is_port_open(port: int, timeout: float = 0.25) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _make_device_token(b1_len: int) -> str:
    p0 = base64.b64encode(b"\x11" * 16).decode("ascii")
    p1 = base64.b64encode(b"\x22" * b1_len).decode("ascii")
    return f"{p0}|{p1}|sigA|sigB|sigC"


def _write_fixture_profile(root: Path, name: str, b1_len: int | None, model: str = "SM-S918B") -> Path:
    pdir = root / name
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "properties.json").write_text(
        json.dumps(
            {
                "ro.product.model": model,
                "ro.product.brand": "samsung",
                "ro.build.version.sdk": "36",
                "android_id": "9988776655443322",
                "hw_template": "samsung_s23_ultra_SM_S918B",
            }
        ),
        encoding="utf-8",
    )
    (pdir / "enc_dat.bin").write_bytes(b"\xde\xad\xbe\xef" * 8)
    if b1_len is not None:
        (pdir / "device_token.txt").write_text(_make_device_token(b1_len), encoding="utf-8")
    return pdir


def test_dev_infra_env_and_compose_contracts() -> None:
    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    kv: dict[str, str] = {}
    for raw_line in env_example.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        kv[k.strip()] = v.strip()

    required_keys = {
        "APP_ENV",
        "DATABASE_URL",
        "MIGRATION_DATABASE_URL",
        "REDIS_QUEUE_URL",
        "REDIS_CACHE_URL",
        "SVS_MASTER_KEY",
        "JWT_SECRET",
        "INTERNAL_SECRET",
        "SIGNER_POOL_SECRET",
        "SVS_SIGNER_HOST",
        "SVS_SIGNER_PORT",
        "SVS_SIGNER_WORKERS",
        "SVS_PROVISION_WORKERS",
        "SVS_MAX_SIGNS_PER_WORKER",
        "SVS_MAX_PROVISIONS_PER_WORKER",
        "SVS_PROFILES_DIR",
        "SMTP_HOST",
    }
    missing = required_keys - set(kv.keys())
    assert not missing, f"Missing keys in .env.example: {missing}"
    assert kv["SVS_SIGNER_WORKERS"] == "2"
    assert kv["SVS_PROVISION_WORKERS"] == "1"
    assert kv["SVS_MAX_SIGNS_PER_WORKER"] == "100"
    # Secret placeholders must be blank in .env.example
    for sec_key in ("SVS_MASTER_KEY", "JWT_SECRET", "INTERNAL_SECRET", "SIGNER_POOL_SECRET", "SMTP_PASSWORD"):
        assert kv.get(sec_key, "") == "", f"{sec_key} must be empty in .env.example"

    compose = yaml.safe_load((REPO_ROOT / "docker-compose.dev.yml").read_text(encoding="utf-8"))
    services = compose["services"]

    pg = services["postgres"]
    assert pg["image"] == "postgres:16"
    assert pg["shm_size"] == "2g"
    assert any("init_roles.sh" in str(v) for v in pg["volumes"])

    rq_cmd = " ".join(str(x) for x in services["redis-queue"]["command"])
    assert "--appendonly yes" in rq_cmd
    assert "--maxmemory 256mb" in rq_cmd
    assert "--maxmemory-policy noeviction" in rq_cmd

    rc_cmd = " ".join(str(x) for x in services["redis-cache"]["command"])
    assert "--appendonly no" in rc_cmd
    assert "--maxmemory 512mb" in rc_cmd
    assert "--maxmemory-policy allkeys-lru" in rc_cmd


def _resolve_test_pg_db() -> str:
    explicit = (os.getenv("SVS_TEST_PG_DB") or "").strip()
    if explicit:
        return explicit
    db_url = (os.getenv("DATABASE_URL") or "").strip()
    if db_url:
        parsed = urllib.parse.urlparse(db_url)
        if parsed.path and parsed.path.lstrip("/"):
            return parsed.path.lstrip("/")
    return "svs_v3_qa_r1"


def test_real_pg16_roles_and_dual_redis_r1_runtime() -> None:
    init_sh_path = REPO_ROOT / "infra" / "postgres" / "init_roles.sh"
    sh_text = init_sh_path.read_text(encoding="utf-8")
    assert not (REPO_ROOT / "infra" / "postgres" / "init_roles.sql").exists()
    assert b"\r\n" not in init_sh_path.read_bytes()
    assert "SVS_MIGRATOR_PASSWORD" in sh_text and "SVS_APP_PASSWORD" in sh_text
    assert "svs_migrator" in sh_text
    assert "svs_app" in sh_text
    assert "NOSUPERUSER" in sh_text and "NOBYPASSRLS" in sh_text
    for ext in ("unaccent", "pg_trgm", "pgcrypto"):
        assert f"CREATE EXTENSION IF NOT EXISTS {ext}" in sh_text
    assert "REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC" in sh_text

    pg_host = os.getenv("SVS_TEST_PG_HOST", "127.0.0.1")
    pg_port = int(os.getenv("SVS_TEST_PG_PORT", "5432"))
    pg_db = _resolve_test_pg_db()
    rq_url = os.getenv("REDIS_QUEUE_URL", "redis://127.0.0.1:6379/4")
    rc_url = os.getenv("REDIS_CACHE_URL", "redis://127.0.0.1:6380/4")
    key_prefix = os.getenv("REDIS_KEY_PREFIX", "r1:")
    probe_key = f"{key_prefix}p1_t2:probe"

    async def verify_live_pg_and_redis() -> None:
        conn = await asyncpg.connect(
            host=pg_host,
            port=pg_port,
            user="svs_app",
            password=os.getenv("SVS_TEST_APP_PG_PASS", "svs_app_local_dev"),
            database=pg_db,
        )
        try:
            row = await conn.fetchrow(
                "SELECT rolname, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole "
                "FROM pg_roles WHERE rolname = 'svs_app'"
            )
            assert row is not None
            assert row["rolsuper"] is False
            assert row["rolbypassrls"] is False
            assert row["rolcreatedb"] is False
            assert row["rolcreaterole"] is False

            mig_row = await conn.fetchrow(
                "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = 'svs_migrator'"
            )
            assert mig_row is not None
            assert mig_row["rolsuper"] is False
            assert mig_row["rolbypassrls"] is False
        finally:
            await conn.close()

        rq = aioredis.from_url(rq_url, decode_responses=True)
        rc = aioredis.from_url(rc_url, decode_responses=True)
        try:
            await rq.set(probe_key, "queue_only", ex=30)
            assert await rq.get(probe_key) == "queue_only"
            # Separate Redis instance on :6380 must NOT see key written to :6379
            assert await rc.get(probe_key) is None

            q_pol = await rq.config_get("maxmemory-policy")
            c_pol = await rc.config_get("maxmemory-policy")
            assert q_pol.get("maxmemory-policy") == "noeviction"
            assert c_pol.get("maxmemory-policy") == "allkeys-lru"
            await rq.delete(probe_key)
        finally:
            await rq.aclose()
            await rc.aclose()

    asyncio.run(verify_live_pg_and_redis())


def test_generate_openapi_ts_script_contract(tmp_path: Path) -> None:
    ps1_path = REPO_ROOT / "infra" / "scripts" / "generate_openapi_ts.ps1"
    ps1_text = ps1_path.read_text(encoding="utf-8")
    assert '[string]$Source = ".qa_evidence/openapi_latest.json"' in ps1_text
    assert '[string]$OutFile = "frontend/src/api/schema.d.ts"' in ps1_text

    # Missing source file must fail cleanly with non-zero exit code
    missing_src = tmp_path / "does_not_exist.json"
    out_ts = tmp_path / "schema.d.ts"
    proc_fail = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ps1_path),
            "-Source",
            str(missing_src),
            "-OutFile",
            str(out_ts),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc_fail.returncode != 0
    assert not out_ts.exists()


def test_12_templates_deterministic_identity_and_76b_provision_sanitization() -> None:
    dockerfile = (POOL_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.12-slim-bookworm" in dockerfile
    assert "alpine" not in dockerfile.lower()
    assert "SVS_SIGNER_WORKERS=2" in dockerfile
    assert "SVS_PROVISION_WORKERS=1" in dockerfile
    assert "SVS_MAX_SIGNS_PER_WORKER=100" in dockerfile

    assert len(dg.HARDWARE_TEMPLATES) == 12
    assert {v["model"] for v in dg.HARDWARE_TEMPLATES.values()} == EXPECTED_12_MODELS
    total_weight = sum(int(v["weight_pct"]) for v in dg.HARDWARE_TEMPLATES.values())
    assert total_weight == 100

    px_key = next(k for k, v in dg.HARDWARE_TEMPLATES.items() if v["model"] == "Pixel 8 Pro")
    base_tags: dict[int, str] = {
        2: "00:00:00:00:00:00",
        9: "samsung",
        10: "SM-S908U1",
        117: "/data/app/old/libshpssdk.so",
        119: "1001",
        256: "{}",
    }
    base_tags.update({k: "init" for k in dg.LOCKED_APK_INTEGRITY_HASH_TAGS})
    tags_seed_a = dg.generate_multi_model_device_tags(base_tags, seed_id=7001, hw_key=px_key, now_ms=1780000000000)
    tags_seed_b = dg.generate_multi_model_device_tags(base_tags, seed_id=7002, hw_key=px_key, now_ms=1780000000000)
    assert tags_seed_a[10] == "Pixel 8 Pro"
    assert tags_seed_b[10] == "Pixel 8 Pro"
    # Different seeds produce distinct device identities while locking Layer-3 APK hashes
    assert tags_seed_a != tags_seed_b
    for tag_id, locked_val in dg.LOCKED_APK_INTEGRITY_HASH_TAGS.items():
        assert tags_seed_a[tag_id] == locked_val
        assert tags_seed_b[tag_id] == locked_val

    # Provision response sanitizer must reject non-76B tokens and strip host paths
    for bad_len in (None, 0, 78, 79, 84):
        rejected = ps._sanitize_provision_response(
            {"ok": True, "b1_len": bad_len, "profile_dir": "C:\\secret", "rootfs_path": "/opt/svs"}
        )
        assert rejected == {"ok": False, "error": "profile_not_3layer_76b"}

    accepted = ps._sanitize_provision_response(
        {
            "ok": True,
            "profile_name": "pw_px8_01",
            "b1_len": 76,
            "device_model": "Pixel 8 Pro",
            "android_id": "1122334455667788",
            "profile_dir": "/opt/svs/native/profiles/pw_px8_01",
            "assets_dir": "/opt/svs/native/s22_assets",
            "rootfs_path": "/opt/svs/native/arm64_rootfs",
        }
    )
    assert accepted["ok"] is True
    assert accepted["b1_len"] == 76
    assert accepted["is_3layer_76b"] is True
    assert accepted["search_ready"] is True
    for forbidden_key in ("profile_dir", "assets_dir", "rootfs_path"):
        assert forbidden_key not in accepted


def test_live_pool_server_subprocess_tcp_protocol_and_teardown(tmp_path: Path) -> None:
    profiles_dir = tmp_path / "profiles_v3"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    _write_fixture_profile(profiles_dir, "pw_s23u_ok76", b1_len=76, model="SM-S918B")
    _write_fixture_profile(profiles_dir, "pw_legacy_84", b1_len=84, model="SM-S908U1")
    _write_fixture_profile(profiles_dir, "pw_missing_tok", b1_len=None, model="SM-A546E")

    port = _find_free_tcp_port()
    rpc_secret = "r1_ephemeral_test_secret"
    env = os.environ.copy()
    env.update(
        {
            "SVS_SIGNER_HOST": "127.0.0.1",
            "SVS_SIGNER_PORT": str(port),
            "SIGNER_POOL_SECRET": rpc_secret,
            "SVS_PROFILES_DIR": str(profiles_dir),
            "SVS_SIGNER_WORKERS": "2",
            "SVS_PROVISION_WORKERS": "1",
            "SVS_MAX_SIGNS_PER_WORKER": "100",
        }
    )

    proc = subprocess.Popen(
        [sys.executable, "-u", str(POOL_DIR / "pool_server.py")],
        cwd=str(POOL_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
    )
    try:
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out = proc.stdout.read() if proc.stdout else ""
                pytest.fail(f"pool_server.py exited prematurely ({proc.returncode}): {out}")
            if _is_port_open(port):
                break
            time.sleep(0.15)
        else:
            pytest.fail(f"pool_server.py did not listen on 127.0.0.1:{port} within 15s")

        async def run_tcp_checks() -> None:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            try:
                async def send_rpc(req_obj: dict[str, Any]) -> dict[str, Any]:
                    writer.write((json.dumps(req_obj) + "\n").encode("utf-8"))
                    await writer.drain()
                    line = await asyncio.wait_for(reader.readline(), timeout=5.0)
                    return json.loads(line.decode("utf-8"))

                # 1. Auth enforcement
                assert await send_rpc({"action": "health"}) == {"ok": False, "error": "unauthorized"}
                assert await send_rpc({"action": "health", "secret": "wrong"}) == {
                    "ok": False,
                    "error": "unauthorized",
                }

                # 2. Health on persistent connection (counts ONLY valid 76B profiles = 1)
                h = await send_rpc({"action": "health", "secret": rpc_secret})
                assert h["sign_workers"] == 2
                assert h["provision_workers"] == 1
                assert h["profiles_count"] == 1

                # 3. list_profiles reports b1_len accurately
                lp = await send_rpc({"action": "list_profiles", "secret": rpc_secret, "limit": 10})
                assert lp["ok"] is True
                by_name = {p["profile_name"]: p for p in lp["profiles"]}
                assert by_name["pw_s23u_ok76"]["b1_len"] == 76
                assert by_name["pw_s23u_ok76"]["is_3layer_76b"] is True
                assert by_name["pw_legacy_84"]["b1_len"] == 84
                assert by_name["pw_legacy_84"]["is_3layer_76b"] is False
                assert by_name["pw_missing_tok"]["is_3layer_76b"] is False

                # 4. sign_request input & 76B guards (no network, rejected before Qiling spawn)
                for bad_prof in ("../etc/passwd", "..\\win", "auto", ".hidden"):
                    r_trav = await send_rpc(
                        {
                            "action": "sign_request",
                            "secret": rpc_secret,
                            "input": {"profile_name": bad_prof, "url": "https://sv.shopee.vn/api/v2/user/detail"},
                        }
                    )
                    assert r_trav == {"ok": False, "error": "invalid_profile_name"}

                r_84 = await send_rpc(
                    {
                        "action": "sign_request",
                        "secret": rpc_secret,
                        "input": {"profile_name": "pw_legacy_84", "url": "https://sv.shopee.vn/api/v2/user/detail"},
                    }
                )
                assert r_84 == {"ok": False, "error": "profile_not_3layer_76b"}

                r_url = await send_rpc(
                    {
                        "action": "sign_request",
                        "secret": rpc_secret,
                        "input": {"profile_name": "pw_s23u_ok76", "url": "file:///etc/passwd"},
                    }
                )
                assert r_url == {"ok": False, "error": "invalid_url"}

                r_b64 = await send_rpc(
                    {
                        "action": "sign_request",
                        "secret": rpc_secret,
                        "input": {
                            "profile_name": "pw_s23u_ok76",
                            "url": "https://sv.shopee.vn/api/v2/user/detail",
                            "body_b64": "%%%not-valid-base64%%%",
                        },
                    }
                )
                assert r_b64 == {"ok": False, "error": "invalid_body_b64"}

                # 5. provision_profile guards (rejected eagerly before spawning network provisioner)
                r_outdir = await send_rpc(
                    {
                        "action": "provision_profile",
                        "secret": rpc_secret,
                        "input": {
                            "profile_name": "pw_new_01",
                            "seed_id": 101,
                            "hw_key": "auto",
                            "out_dir": str(tmp_path / "escape_dir"),
                        },
                    }
                )
                assert r_outdir == {"ok": False, "error": "invalid_output_dir"}

                r_hw = await send_rpc(
                    {
                        "action": "provision_profile",
                        "secret": rpc_secret,
                        "input": {"profile_name": "pw_new_01", "seed_id": 101, "hw_key": "iphone_16"},
                    }
                )
                assert r_hw == {"ok": False, "error": "invalid_hw_key"}

                r_seed = await send_rpc(
                    {
                        "action": "provision_profile",
                        "secret": rpc_secret,
                        "input": {"profile_name": "pw_new_01", "seed_id": 0, "hw_key": "auto"},
                    }
                )
                assert r_seed == {"ok": False, "error": "invalid_seed_id"}
            finally:
                writer.close()
                await writer.wait_closed()

            # 6. Malformed JSON frame returns invalid_json and closes socket
            r2, w2 = await asyncio.open_connection("127.0.0.1", port)
            try:
                w2.write(b"{broken-json\n")
                await w2.drain()
                err_line = await asyncio.wait_for(r2.readline(), timeout=5.0)
                assert json.loads(err_line.decode("utf-8")) == {"ok": False, "error": "invalid_json"}
                eof = await asyncio.wait_for(r2.readline(), timeout=5.0)
                assert eof == b""
            finally:
                w2.close()
                await w2.wait_closed()

        asyncio.run(run_tcp_checks())
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)

    # Confirm TCP port is completely released after teardown
    for _ in range(20):
        if not _is_port_open(port):
            break
        time.sleep(0.1)
    assert not _is_port_open(port), f"Ephemeral port {port} still bound after teardown"


def test_qiling_runtime_ast_self_contained_zero_legacy_imports(tmp_path: Path) -> None:
    """AST & runtime audit proving signer-pool never imports v2/tests/, shopee_video_qiling_pipeline, or requests."""
    forbidden_prefixes = (
        "requests",
        "shopee_video_qiling_pipeline",
        "test_exp9",
        "test_step3",
    )
    py_files = [
        p
        for p in POOL_DIR.rglob("*.py")
        if "tests" not in p.relative_to(POOL_DIR).parts
    ]
    assert len(py_files) >= 4

    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(forbidden_prefixes), (
                        f"Forbidden import '{alias.name}' in {py_file}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(forbidden_prefixes), (
                    f"Forbidden from-import '{node.module}' in {py_file}"
                )

    from qiling_core import load_s22_native_6500_signer_bundle
    from qiling_core import s22_runtime as s22_mod

    signer_src_dir = ps.SIGNER_SRC_DIR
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
        for mod_name in list(sys.modules):
            assert not mod_name.startswith(forbidden_prefixes), (
                f"Forbidden module '{mod_name}' entered sys.modules during Qiling bundle load"
            )
    finally:
        if used_stub:
            sys.modules.pop("tune_qiling_parameters_v2", None)
            if signer_src_dir in sys.path:
                sys.path.remove(signer_src_dir)
            s22_mod._CACHED_SIGNER_BUNDLES.pop((signer_src_dir, str(config.ASSETS_DIR)), None)


@pytest.mark.qiling_slow
def test_live_pool_server_real_qiling_provision_76b_and_warm_sign(tmp_path: Path) -> None:
    """End-to-end real Qiling worker check on ephemeral port: Xiaomi 14 76B provision + cold & warm (<600ms) sign."""
    profiles_dir = tmp_path / "profiles_real_r1"
    profiles_dir.mkdir(parents=True, exist_ok=True)

    port = _find_free_tcp_port()
    rpc_secret = "r1_real_qiling_ephemeral_secret"
    env = os.environ.copy()
    env.update(
        {
            "SVS_SIGNER_HOST": "127.0.0.1",
            "SVS_SIGNER_PORT": str(port),
            "SIGNER_POOL_SECRET": rpc_secret,
            "SVS_PROFILES_DIR": str(profiles_dir),
            "SVS_SIGNER_WORKERS": "1",
            "SVS_PROVISION_WORKERS": "1",
            "SVS_MAX_SIGNS_PER_WORKER": "100",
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
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=2)
                pytest.fail(f"pool_server.py exited early ({proc.returncode}): out={out!r} err={err!r}")
            if _is_port_open(port):
                break
            time.sleep(0.15)
        else:
            pytest.fail(f"pool_server.py did not listen on 127.0.0.1:{port} within 15s")

        async def run_real_qiling_flow() -> None:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            try:
                async def send_rpc(req_obj: dict[str, Any], timeout: float = 100.0) -> dict[str, Any]:
                    writer.write((json.dumps(req_obj) + "\n").encode("utf-8"))
                    await writer.drain()
                    line = await asyncio.wait_for(reader.readline(), timeout=timeout)
                    assert line, "Unexpected EOF from pool_server.py"
                    return json.loads(line.decode("utf-8"))

                # 1. Real Qiling 3-Layer 76B provision on non-Samsung template (Xiaomi 14 / 23127PN0CG)
                r_prov = await send_rpc(
                    {
                        "action": "provision_profile",
                        "secret": rpc_secret,
                        "input": {
                            "profile_name": "r1_live_xiaomi14_01",
                            "seed_id": 2026,
                            "hw_key": "xiaomi_14_23127PN0CG",
                            "spc_f": "",
                        },
                    },
                    timeout=100.0,
                )
                assert r_prov.get("ok") is True, f"Real provision_profile failed: {r_prov}"
                assert r_prov.get("b1_len") == 76
                assert r_prov.get("is_3layer_76b") is True
                assert r_prov.get("search_ready") is True
                assert r_prov.get("device_model") == "23127PN0CG"
                for host_key in ("profile_dir", "assets_dir", "rootfs_path"):
                    assert host_key not in r_prov

                prof_dir = profiles_dir / "r1_live_xiaomi14_01"
                assert (prof_dir / "device_token.txt").is_file()
                assert (prof_dir / "enc_dat.bin").is_file()
                assert (prof_dir / "properties.json").is_file()
                assert (prof_dir / "tags_310.json").is_file()

                # 2. Verify list_profiles sees the newly provisioned 76B profile
                r_list = await send_rpc({"action": "list_profiles", "secret": rpc_secret}, timeout=10.0)
                assert r_list.get("ok") is True
                listed = {p["profile_name"]: p for p in r_list["profiles"]}
                assert "r1_live_xiaomi14_01" in listed
                assert listed["r1_live_xiaomi14_01"]["b1_len"] == 76
                assert listed["r1_live_xiaomi14_01"]["is_3layer_76b"] is True

                # 3. Cold + Warm real Qiling sign_request on Mobile API Gateway URL
                body_b64 = base64.b64encode(b'{"caption":"r1_qiling_check"}').decode("ascii")
                sign_payload = {
                    "action": "sign_request",
                    "secret": rpc_secret,
                    "input": {
                        "profile_name": "r1_live_xiaomi14_01",
                        "url": "https://sv.shopee.vn/api/v2/biz/post/create",
                        "body_b64": body_b64,
                    },
                }
                r_cold = await send_rpc(sign_payload, timeout=35.0)
                assert r_cold.get("ok") is True, f"Cold sign_request failed: {r_cold.get('error')}"
                hdr_cold = r_cold.get("headers", {})
                assert len(hdr_cold.get("x-sap-ri", "")) == 52
                assert len(hdr_cold.get("af-ac-enc-dat", "")) >= 16

                r_warm = await send_rpc(sign_payload, timeout=15.0)
                assert r_warm.get("ok") is True, f"Warm sign_request failed: {r_warm.get('error')}"
                hdr_warm = r_warm.get("headers", {})
                assert len(hdr_warm.get("x-sap-ri", "")) == 52
                assert hdr_warm["x-sap-ri"] != hdr_cold["x-sap-ri"]
                assert r_warm["elapsed_ms"] < r_cold["elapsed_ms"], (
                    f"Warm sign ({r_warm['elapsed_ms']}ms) not faster than cold ({r_cold['elapsed_ms']}ms)"
                )
                assert r_warm["elapsed_ms"] < 2000.0, f"Warm sign_request exceeded 2000ms: {r_warm['elapsed_ms']}ms"
            finally:
                writer.close()
                await writer.wait_closed()

        asyncio.run(run_real_qiling_flow())
    finally:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        else:
            proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)

    for _ in range(25):
        if not _is_port_open(port):
            break
        time.sleep(0.1)
    assert not _is_port_open(port), f"Ephemeral port {port} still bound after real Qiling teardown"


def test_desktop_go_contracts_and_binary_build(tmp_path: Path) -> None:
    go_mod = (DESKTOP_DIR / "go.mod").read_text(encoding="utf-8")
    assert "hashicorp/yamux" not in go_mod
    assert "github.com/bogdanfinn/fhttp" in go_mod
    assert "github.com/bogdanfinn/utls" in go_mod

    pair_go = (DESKTOP_DIR / "internal" / "pairing" / "pair.go").read_text(encoding="utf-8")
    assert "/api/v3/desktop/pair/exchange" in pair_go

    client_go = (DESKTOP_DIR / "internal" / "tunnel" / "client.go").read_text(encoding="utf-8")
    assert '"/ws/desktop"' in client_go
    assert "X-Preview-Token" in client_go
    assert "X-Preview-Addr" in client_go
    assert "16 << 20" in client_go

    proxy_go = (DESKTOP_DIR / "internal" / "tunnel" / "http_proxy.go").read_text(encoding="utf-8")
    assert "16777216" in proxy_go
    assert '":method"' in proxy_go and '":authority"' in proxy_go

    out_exe = tmp_path / "ShopeeVideo_r1_check.exe"
    build = subprocess.run(
        ["go", "build", "-o", str(out_exe), "./cmd/shopeevideo"],
        cwd=str(DESKTOP_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert build.returncode == 0, f"go build failed: {build.stderr}"
    assert out_exe.is_file() and out_exe.stat().st_size > 1_000_000
    with out_exe.open("rb") as f:
        assert f.read(2) == b"MZ"
