"""Unit verification suite for Shopee Video Studio V3 Oracle ARM64 production infrastructure.

Verifies all deliverables for P4_T2_infra_prod:
- docker-compose.yml (exact 8 containers, resource caps, port/role isolation, Dual Redis, PG16 shm_size)
- backend/Dockerfile & signer-pool/Dockerfile (python:3.12-slim-bookworm, zero Alpine)
- infra/caddy/Caddyfile (/internal/* 404 before reverse_proxy/SPA, /api/v3/*, /ws/*, /downloads/*)
- infra/postgres/postgresql.conf (Oracle ARM64 18 GB RAM tuning)
- infra/scripts/backup_pg.sh (strict LF, set -euo pipefail, pg_dump | gzip, 7-day retention, disk warn)
- START_V3_LOCAL.bat (strict CRLF, zero bare LF, role separation, no bypass/secrets)
- .env.example (covers config.py required vars with placeholders only, zero real secrets)
- README.md (Vietnamese operational documentation covering local & Oracle ARM64 production)
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

V3_ROOT = Path(__file__).resolve().parents[3]
COMPOSE_PATH = V3_ROOT / "docker-compose.yml"
COMPOSE_DEV_PATH = V3_ROOT / "docker-compose.dev.yml"
CADDYFILE_PATH = V3_ROOT / "infra" / "caddy" / "Caddyfile"
PG_CONF_PATH = V3_ROOT / "infra" / "postgres" / "postgresql.conf"
PG_INIT_ROLES_SH = V3_ROOT / "infra" / "postgres" / "init_roles.sh"
PG_INIT_ROLES_SQL = V3_ROOT / "infra" / "postgres" / "init_roles.sql"
BACKUP_SCRIPT_PATH = V3_ROOT / "infra" / "scripts" / "backup_pg.sh"
START_BAT_PATH = V3_ROOT / "START_V3_LOCAL.bat"
ENV_EXAMPLE_PATH = V3_ROOT / ".env.example"
README_PATH = V3_ROOT / "README.md"
BACKEND_DOCKERFILE = V3_ROOT / "backend" / "Dockerfile"
SIGNER_DOCKERFILE = V3_ROOT / "signer-pool" / "Dockerfile"
CONFIG_PY_PATH = V3_ROOT / "backend" / "app" / "core" / "config.py"

EXPECTED_SERVICES = {
    "caddy",
    "migrate",
    "api",
    "worker",
    "signer-pool",
    "postgres",
    "redis-queue",
    "redis-cache",
}


def _load_compose() -> dict[str, Any]:
    data = yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _env_to_map(env_block: Any) -> dict[str, str | None]:
    result: dict[str, str | None] = {}
    if isinstance(env_block, dict):
        for k, v in env_block.items():
            result[str(k)] = None if v is None else str(v)
    elif isinstance(env_block, list):
        for item in env_block:
            s = str(item)
            if "=" in s:
                k, v = s.split("=", 1)
                result[k] = v
            else:
                result[s] = None
    return result


def _command_to_str(cmd: Any) -> str:
    if isinstance(cmd, list):
        return " ".join(str(x) for x in cmd)
    return str(cmd or "")


def test_compose_exact_eight_services_and_private_network() -> None:
    compose = _load_compose()
    services = compose["services"]
    assert set(services.keys()) == EXPECTED_SERVICES

    networks = compose.get("networks", {})
    assert "svs_internal" in networks
    for svc_name, svc in services.items():
        svc_nets = svc.get("networks", [])
        if isinstance(svc_nets, dict):
            assert "svs_internal" in svc_nets, f"{svc_name} must attach to svs_internal"
        else:
            assert "svs_internal" in svc_nets, f"{svc_name} must attach to svs_internal"
        logging_cfg = svc.get("logging", {})
        assert logging_cfg.get("driver") == "json-file", f"{svc_name} must use json-file logging"
        opts = logging_cfg.get("options", {})
        assert opts.get("max-size") == "20m"
        assert opts.get("max-file") == "5"


def test_compose_only_caddy_publishes_host_ports() -> None:
    compose = _load_compose()
    services = compose["services"]
    for svc_name, svc in services.items():
        if svc_name == "caddy":
            ports = [str(p) for p in svc.get("ports", [])]
            assert "80:80" in ports
            assert "443:443" in ports
        else:
            assert "ports" not in svc or not svc["ports"], f"{svc_name} must NOT publish host ports"


def test_compose_only_migrate_receives_migration_database_url() -> None:
    compose = _load_compose()
    services = compose["services"]

    migrate = services["migrate"]
    assert migrate.get("restart") == "no"
    assert "alembic upgrade head" in _command_to_str(migrate.get("command"))
    migrate_env = _env_to_map(migrate.get("environment"))
    assert "MIGRATION_DATABASE_URL" in migrate_env

    for svc_name, svc in services.items():
        if svc_name == "migrate":
            continue
        env_map = _env_to_map(svc.get("environment"))
        assert "MIGRATION_DATABASE_URL" not in env_map, (
            f"{svc_name} must NEVER receive MIGRATION_DATABASE_URL"
        )


def test_compose_api_and_worker_configuration() -> None:
    compose = _load_compose()
    api = compose["services"]["api"]
    worker = compose["services"]["worker"]

    api_cmd = _command_to_str(api.get("command"))
    assert "uvicorn" in api_cmd
    assert "--workers 1" in api_cmd
    assert "--loop uvloop" in api_cmd
    assert "--http httptools" in api_cmd
    assert str(api.get("cpus")) == "0.75"
    assert api.get("mem_limit") == "1536m"

    api_env = _env_to_map(api.get("environment"))
    for key in ("DATABASE_URL", "REDIS_QUEUE_URL", "REDIS_CACHE_URL", "INTERNAL_SECRET", "SVS_MASTER_KEY"):
        assert key in api_env
    assert api_env.get("APP_ENV") == "production"
    assert api_env.get("SIGNER_POOL_HOST") == "signer-pool"
    assert api_env.get("SIGNER_HOST") == "signer-pool"
    assert str(api_env.get("SIGNER_PORT")) == "9091"

    api_deps = api.get("depends_on", {})
    assert api_deps["migrate"]["condition"] == "service_completed_successfully"
    assert api_deps["redis-queue"]["condition"] == "service_healthy"
    assert api_deps["redis-cache"]["condition"] == "service_healthy"
    assert api_deps["signer-pool"]["condition"] == "service_healthy"
    assert "healthcheck" in api

    worker_cmd = _command_to_str(worker.get("command"))
    assert "arq app.workers.arq_settings.WorkerSettings" in worker_cmd
    assert str(worker.get("cpus")) == "0.50"
    assert worker.get("mem_limit") == "1024m"
    worker_env = _env_to_map(worker.get("environment"))
    assert worker_env.get("API_INTERNAL_URL") == "http://api:8000"
    assert worker_env.get("INTERNAL_API_BASE_URL") == "http://api:8000"
    assert "INTERNAL_SECRET" in worker_env
    assert worker["depends_on"]["api"]["condition"] == "service_healthy"


def test_compose_signer_pool_postgres_and_dual_redis() -> None:
    compose = _load_compose()

    signer = compose["services"]["signer-pool"]
    assert str(signer.get("cpus")) == "2.0"
    assert signer.get("mem_limit") == "4g"
    assert int(signer.get("cpu_shares")) == 512
    signer_env = _env_to_map(signer.get("environment"))
    assert signer_env.get("SIGN_WORKERS") == "2"
    assert signer_env.get("SVS_SIGNER_WORKERS") == "2"
    assert signer_env.get("PROVISION_WORKERS") == "1"
    assert signer_env.get("SVS_PROVISION_WORKERS") == "1"
    assert signer_env.get("MAX_SIGNS_PER_WORKER") == "100"
    assert signer_env.get("SVS_MAX_SIGNS_PER_WORKER") == "100"
    assert signer_env.get("PROFILES_DIR") == "/opt/svs/native/profiles"
    assert signer_env.get("SVS_PROFILES_DIR") == "/opt/svs/native/profiles"
    assert "healthcheck" in signer

    pg = compose["services"]["postgres"]
    assert pg.get("image") == "postgres:16"
    assert pg.get("shm_size") == "2g"
    assert str(pg.get("cpus")) == "1.0"
    assert pg.get("mem_limit") == "4g"
    assert "config_file=/etc/postgresql/postgresql.conf" in _command_to_str(pg.get("command"))
    pg_env = _env_to_map(pg.get("environment"))
    assert "SVS_MIGRATOR_PASSWORD" in pg_env
    assert "SVS_APP_PASSWORD" in pg_env
    assert "pg_isready" in _command_to_str(pg.get("healthcheck", {}).get("test"))
    pg_vols = "\n".join(str(v) for v in pg.get("volumes", []))
    assert "./infra/postgres/postgresql.conf:/etc/postgresql/postgresql.conf:ro" in pg_vols
    assert "./infra/postgres/init_roles.sh:/docker-entrypoint-initdb.d/01_init_roles.sh:ro" in pg_vols
    assert "init_roles.sql" not in pg_vols

    rq = compose["services"]["redis-queue"]
    assert rq.get("image") == "redis:7-alpine"
    rq_cmd = _command_to_str(rq.get("command"))
    assert "--appendonly yes" in rq_cmd
    assert "--maxmemory 256mb" in rq_cmd
    assert "--maxmemory-policy noeviction" in rq_cmd

    rc = compose["services"]["redis-cache"]
    assert rc.get("image") == "redis:7-alpine"
    rc_cmd = _command_to_str(rc.get("command"))
    assert "--appendonly no" in rc_cmd
    assert "--maxmemory 512mb" in rc_cmd
    assert "--maxmemory-policy allkeys-lru" in rc_cmd


def test_python_dockerfiles_use_slim_bookworm_never_alpine() -> None:
    for df_path in (BACKEND_DOCKERFILE, SIGNER_DOCKERFILE):
        text = df_path.read_text(encoding="utf-8")
        assert "python:3.12-slim-bookworm" in text, f"{df_path} must use python:3.12-slim-bookworm"
        assert not re.search(r"FROM\s+python:.*alpine", text, re.IGNORECASE), (
            f"{df_path} must NEVER use python alpine"
        )


def test_caddyfile_blocks_internal_with_404_before_proxy_and_spa() -> None:
    text = CADDYFILE_PATH.read_text(encoding="utf-8")
    assert "{$SVS_DOMAIN:localhost}" in text
    assert "encode zstd gzip" in text

    internal_pos = text.find("@internal")
    respond_404_pos = text.find("respond 404")
    proxy_pos = text.find("reverse_proxy api:8000")
    spa_pos = text.find("try_files {path} /index.html")

    assert internal_pos != -1
    assert respond_404_pos != -1
    assert proxy_pos != -1
    assert spa_pos != -1
    assert internal_pos < respond_404_pos < proxy_pos < spa_pos

    assert "/internal/*" in text
    assert "/api/v3/*" in text
    assert "/healthz" in text
    assert "/ws/*" in text
    assert "/downloads/*" in text
    assert "/srv/downloads" in text
    assert "/srv/frontend" in text
    assert "X-Content-Type-Options" in text
    assert "X-Frame-Options" in text
    assert "Referrer-Policy" in text
    # AUD-011: trusted_proxies & authentic client IP forwarding
    assert "trusted_proxies static private_ranges" in text
    assert "header_up X-Real-IP {remote_host}" in text
    assert "header_up X-Forwarded-For {remote_host}" in text


def test_init_roles_sh_strict_lf_env_passwords_and_extensions() -> None:
    assert PG_INIT_ROLES_SH.is_file(), "infra/postgres/init_roles.sh must exist (AUD-001)"
    assert not PG_INIT_ROLES_SQL.exists(), "legacy hardcoded init_roles.sql must be removed (AUD-001)"

    raw = PG_INIT_ROLES_SH.read_bytes()
    assert b"\r\n" not in raw, "init_roles.sh MUST use strict LF line endings"
    text = raw.decode("utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    assert "set -euo pipefail" in text
    assert "SVS_MIGRATOR_PASSWORD" in text
    assert "SVS_APP_PASSWORD" in text
    assert "PASSWORD 'dev'" not in text
    assert "NOSUPERUSER" in text
    assert "NOBYPASSRLS" in text
    assert "CREATE ON DATABASE" in text
    assert "GRANT USAGE, CREATE ON SCHEMA public TO svs_migrator" in text
    assert "CREATE EXTENSION IF NOT EXISTS unaccent" in text
    assert "CREATE EXTENSION IF NOT EXISTS pg_trgm" in text
    assert "CREATE EXTENSION IF NOT EXISTS pgcrypto" in text

    dev_compose = yaml.safe_load(COMPOSE_DEV_PATH.read_text(encoding="utf-8"))
    dev_pg = dev_compose["services"]["postgres"]
    dev_vols = "\n".join(str(v) for v in dev_pg.get("volumes", []))
    assert "./infra/postgres/init_roles.sh:/docker-entrypoint-initdb.d/01_init_roles.sh:ro" in dev_vols
    dev_env = _env_to_map(dev_pg.get("environment"))
    assert "svs_migrator_local_dev" in str(dev_env.get("SVS_MIGRATOR_PASSWORD"))
    assert "svs_app_local_dev" in str(dev_env.get("SVS_APP_PASSWORD"))


def test_postgresql_conf_oracle_arm64_tuning() -> None:
    text = PG_CONF_PATH.read_text(encoding="utf-8")
    expected_settings = [
        (r"^\s*listen_addresses\s*=\s*'\*'", "listen_addresses = '*'"),
        (r"^\s*max_connections\s*=\s*100\b", "max_connections = 100"),
        (r"^\s*shared_buffers\s*=\s*2GB\b", "shared_buffers = 2GB"),
        (r"^\s*effective_cache_size\s*=\s*10GB\b", "effective_cache_size = 10GB"),
        (r"^\s*work_mem\s*=\s*32MB\b", "work_mem = 32MB"),
        (r"^\s*maintenance_work_mem\s*=\s*512MB\b", "maintenance_work_mem = 512MB"),
        (r"^\s*dynamic_shared_memory_type\s*=\s*posix\b", "dynamic_shared_memory_type = posix"),
        (r"^\s*wal_buffers\s*=\s*16MB\b", "wal_buffers = 16MB"),
        (r"^\s*checkpoint_completion_target\s*=\s*0\.9\b", "checkpoint_completion_target = 0.9"),
        (r"^\s*random_page_cost\s*=\s*1\.1\b", "random_page_cost = 1.1"),
        (r"^\s*effective_io_concurrency\s*=\s*200\b", "effective_io_concurrency = 200"),
        (r"^\s*min_wal_size\s*=\s*512MB\b", "min_wal_size = 512MB"),
        (r"^\s*max_wal_size\s*=\s*2GB\b", "max_wal_size = 2GB"),
        (r"^\s*log_min_duration_statement\s*=\s*500\b", "log_min_duration_statement = 500"),
    ]
    for pattern, label in expected_settings:
        assert re.search(pattern, text, re.MULTILINE), f"Missing PostgreSQL setting: {label}"


def test_backup_pg_sh_strict_lf_and_safety() -> None:
    raw = BACKUP_SCRIPT_PATH.read_bytes()
    assert b"\r\n" not in raw, "backup_pg.sh MUST use LF line endings (no CRLF)"
    text = raw.decode("utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    assert "set -euo pipefail" in text
    assert "pg_dump" in text
    assert "gzip" in text
    assert "gzip -t" in text
    assert "RETENTION_DAYS" in text
    assert "-mtime +" in text
    assert "DISK_WARN_PCT" in text


def test_start_v3_local_bat_strict_crlf_and_security() -> None:
    raw = START_BAT_PATH.read_bytes()
    assert b"\r\n" in raw, "START_V3_LOCAL.bat must contain CRLF line endings"
    assert b"\n" not in raw.replace(b"\r\n", b""), "START_V3_LOCAL.bat must have ZERO bare LF"

    # Also verify Git index/HEAD blob preserves CRLF (guards against core.autocrlf=input stripping CR)
    proc = subprocess.run(
        ["git", "cat-file", "-p", "HEAD:START_V3_LOCAL.bat"],
        cwd=str(V3_ROOT),
        capture_output=True,
        check=False,
    )
    if proc.returncode == 0:
        blob = proc.stdout
        assert b"\r\n" in blob, "Git HEAD blob for START_V3_LOCAL.bat must preserve CRLF"
        assert b"\n" not in blob.replace(b"\r\n", b""), (
            "Git HEAD blob for START_V3_LOCAL.bat must have ZERO bare LF"
        )

    text = raw.decode("utf-8")
    forbidden_bypass = "DEV_AUTH_" + "BYPASS"
    assert forbidden_bypass not in text
    assert "chcp 65001" in text
    assert 'for /f "usebackq eol=# tokens=1,* delims==" %%A in ("%V3_ROOT%\\.env")' in text
    assert "setup_local_env.py" in text
    assert "alembic upgrade head" in text
    assert 'set "MIGRATION_DATABASE_URL="' in text
    assert "uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1" in text
    assert "arq app.workers.arq_settings.WorkerSettings" in text
    assert "pool_server.py" in text
    assert "--port 5176" in text
    assert "ShopeeVideo.exe" in text
    # AUD-031 & AUD-025: aligned local dev PG passwords, auto-generated local dev secrets, SVS_DEV_MODE=true
    assert "svs_app_local_dev" in text
    assert "svs_migrator_local_dev" in text
    assert ":gen_secret32" in text
    assert ":persist_local_secrets" in text
    assert "JWT_SECRET_KEY" in text
    assert "SVS_MASTER_KEY" in text
    assert "INTERNAL_SECRET" in text
    assert 'set "SVS_DEV_MODE=true"' in text
    assert "python -c" not in text.lower()


def test_start_v3_local_bat_live_secret_generation_and_persistence(tmp_path: Path) -> None:
    """Execute START_V3_LOCAL.bat's :gen_secret32 & :persist_local_secrets via cmd.exe on:
    1) missing .env, 2) 0-byte .env, and 3) copied .env.example (AUD-031).
    """
    bat_text = START_BAT_PATH.read_text(encoding="utf-8")
    gen_idx = bat_text.find("\n:gen_secret32")
    assert gen_idx != -1
    subroutines = bat_text[gen_idx + 1 :]
    secret_keys = (
        "SVS_MASTER_KEY",
        "JWT_SECRET",
        "JWT_SECRET_KEY",
        "INTERNAL_SECRET",
        "SIGNER_POOL_SECRET",
    )

    def _run_case(case_dir: Path) -> dict[str, str]:
        harness = (
            "@echo off\r\n"
            "setlocal EnableExtensions\r\n"
            f'set "V3_ROOT={case_dir}"\r\n'
            'if exist "%V3_ROOT%\\.env" (\r\n'
            '    for /f "usebackq eol=# tokens=1,* delims==" %%A in ("%V3_ROOT%\\.env") do (\r\n'
            '        if not "%%A"=="" if not defined %%A set "%%A=%%B"\r\n'
            "    )\r\n"
            ")\r\n"
            'if defined JWT_SECRET if not defined JWT_SECRET_KEY set "JWT_SECRET_KEY=%JWT_SECRET%"\r\n'
            'if defined JWT_SECRET_KEY if not defined JWT_SECRET set "JWT_SECRET=%JWT_SECRET_KEY%"\r\n'
            'if not defined SVS_MASTER_KEY call :gen_secret32 SVS_MASTER_KEY\r\n'
            'if not defined JWT_SECRET (\r\n'
            "    call :gen_secret32 JWT_SECRET\r\n"
            '    set "JWT_SECRET_KEY=%JWT_SECRET%"\r\n'
            ")\r\n"
            'if not defined JWT_SECRET_KEY set "JWT_SECRET_KEY=%JWT_SECRET%"\r\n'
            'if not defined INTERNAL_SECRET call :gen_secret32 INTERNAL_SECRET\r\n'
            'if not defined SIGNER_POOL_SECRET call :gen_secret32 SIGNER_POOL_SECRET\r\n'
            "call :persist_local_secrets\r\n"
            "exit /b 0\r\n\r\n"
            + subroutines.replace("\r\n", "\n").replace("\n", "\r\n")
        )
        harness_path = case_dir / "test_harness.bat"
        harness_path.write_bytes(harness.encode("utf-8"))

        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() not in set(secret_keys)
        }
        proc = subprocess.run(
            ["cmd.exe", "/c", str(harness_path)],
            cwd=str(case_dir),
            env=clean_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        assert proc.returncode == 0, f"cmd harness failed: stdout={proc.stdout!r} stderr={proc.stderr!r}"
        assert proc.stderr.strip() == "", f"Expected 0 stderr, got: {proc.stderr!r}"

        env_file = case_dir / ".env"
        assert env_file.is_file()
        parsed: dict[str, str] = {}
        for line in env_file.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            k, v = stripped.split("=", 1)
            parsed[k.strip()] = v.strip()
        for key in secret_keys:
            val = parsed.get(key, "")
            assert re.fullmatch(r"[0-9a-f]{64}", val), f"{key} invalid in {case_dir.name}: {val!r}"
        assert parsed["JWT_SECRET"] == parsed["JWT_SECRET_KEY"]
        return parsed

    # Case 1: Missing .env (AUD-031 Branch #2)
    missing_dir = tmp_path / "missing_env"
    missing_dir.mkdir()
    missing_vals = _run_case(missing_dir)

    # Case 2: 0-byte .env
    empty_dir = tmp_path / "empty_env"
    empty_dir.mkdir()
    (empty_dir / ".env").write_bytes(b"")
    _run_case(empty_dir)

    # Case 3: Copied .env.example (AUD-031 Branch #1) + idempotent re-run preserves keys
    example_dir = tmp_path / "example_env"
    example_dir.mkdir()
    (example_dir / ".env").write_text(ENV_EXAMPLE_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    first_vals = _run_case(example_dir)
    assert "svs_app:svs_app_local_dev@" in first_vals["DATABASE_URL"]
    assert "svs_migrator:svs_migrator_local_dev@" in first_vals["MIGRATION_DATABASE_URL"]
    second_vals = _run_case(example_dir)
    for key in secret_keys:
        assert second_vals[key] == first_vals[key], f"{key} changed across restart!"
    assert missing_vals["SVS_MASTER_KEY"] != first_vals["SVS_MASTER_KEY"]


def test_cors_origins_parses_cleanly_in_pydantic_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    backend_dir = str(V3_ROOT / "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)
    from app.core.config import Settings

    # 1. Verify .env.example loads into Settings() with 0 SettingsError
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    env_settings = Settings(_env_file=str(ENV_EXAMPLE_PATH))
    assert env_settings.cors_origins == ["http://127.0.0.1:5176", "http://localhost:5176"]

    # 2. Verify docker-compose.yml api default CORS_ORIGINS loads into Settings() with 0 SettingsError
    compose = _load_compose()
    api_env = _env_to_map(compose["services"]["api"].get("environment"))
    raw_compose_cors = api_env.get("CORS_ORIGINS") or ""
    match = re.match(r"^\$\{CORS_ORIGINS:-(.+)\}$", raw_compose_cors)
    assert match is not None, f"Unexpected compose CORS_ORIGINS expression: {raw_compose_cors!r}"
    default_cors = match.group(1)

    monkeypatch.setenv("CORS_ORIGINS", default_cors)
    prod_settings = Settings(_env_file=None)
    assert prod_settings.cors_origins == ["https://localhost"]


def test_env_example_covers_config_py_and_has_no_real_secrets() -> None:
    env_text = ENV_EXAMPLE_PATH.read_text(encoding="utf-8")
    env_keys: dict[str, str] = {}
    for line in env_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        k, v = stripped.split("=", 1)
        env_keys[k.strip()] = v.strip()

    # Extract all Field(..., alias="...") from backend/app/core/config.py via AST
    tree = ast.parse(CONFIG_PY_PATH.read_text(encoding="utf-8"))
    config_aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Field":
            for kw in node.keywords:
                if kw.arg == "alias" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                    config_aliases.add(kw.value.value)

    missing = sorted(config_aliases - set(env_keys.keys()))
    assert not missing, f".env.example missing config.py variables: {missing}"

    # Secret fields MUST remain empty placeholders in .env.example
    for secret_key in (
        "POSTGRES_PASSWORD",
        "SVS_MIGRATOR_PASSWORD",
        "SVS_APP_PASSWORD",
        "SVS_MASTER_KEY",
        "JWT_SECRET",
        "INTERNAL_SECRET",
        "SIGNER_POOL_SECRET",
        "SMTP_PASSWORD",
        "SVS_BOOTSTRAP_ADMIN_PASSWORD",
    ):
        assert env_keys.get(secret_key, "") == "", f"{secret_key} must be empty in .env.example"

    # AUD-031: local dev URLs aligned with setup_local_env.py
    assert "svs_app:svs_app_local_dev@" in env_keys.get("DATABASE_URL", "")
    assert "svs_migrator:svs_migrator_local_dev@" in env_keys.get("MIGRATION_DATABASE_URL", "")


def test_readme_covers_architecture_local_and_oracle_prod() -> None:
    text = README_PATH.read_text(encoding="utf-8")
    for required_token in (
        "START_V3_LOCAL.bat",
        "docker compose up -d",
        "Oracle",
        "0 3 * * *",
        "backup_pg.sh",
        "ShopeeVideo.exe",
        "redis-queue",
        "redis-cache",
        "FORCE ROW LEVEL SECURITY",
        "SECURITY DEFINER",
    ):
        assert required_token in text, f"README.md missing operational topic: {required_token}"
