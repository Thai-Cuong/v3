"""Independent R1 Acceptance Test Suite for P4_T2_infra_prod (Phase 7 Production Infra & Security).

Audits and verifies all P4_T2_infra_prod deliverables against `01_input_contract.md`,
`docs/02_ARCHITECTURE_AND_INFRA.md`, `docs/03_DIRECTORY_STRUCTURE.md`, and
`docs/07_IMPLEMENTATION_AND_QA_PLAN.md` (`TC-7.3` & `TC-7.4`):
1. `docker-compose.yml`: exact 8 containers on private bridge `svs_internal`, `json-file` (`20m` / `5`)
   log rotation, exact Oracle ARM64 (3 OCPU / 18 GB RAM) CPU/RAM caps, `caddy` as the ONLY host-port
   publisher (`80:80`, `443:443`), `migrate` as the ONLY `MIGRATION_DATABASE_URL` holder (zero `env_file`
   leak into `api`/`worker`), `api` (`--workers 1 --loop uvloop --http httptools`), `worker` (`arq` +
   `INTERNAL_API_BASE_URL=http://api:8000`), `signer-pool` (`cpus: "2.0"`, `mem_limit: 4g`, `cpu_shares: 512`,
   `2 sign + 1 provision`, `MAX_SIGNS_PER_WORKER=100`, exclusive RW profiles mount), `postgres` (`postgres:16`,
   `shm_size: 2g`, `postgresql.conf`, `init_roles.sql`), Dual Redis (`redis-queue` `noeviction` + AOF ON vs
   `redis-cache` `allkeys-lru` + AOF OFF), and runtime env-var parity with `config.py`, `signer_client.py`,
   `tunnel_proxy_client.py`, `arq_settings.py`, `pool_server.py`, and `device_gen_3layer.py`.
2. `infra/caddy/Caddyfile`: brace-parsed route hierarchy proving `@internal` (`/internal` & `/internal/*`)
   responds `404` BEFORE `reverse_proxy api:8000` (`/api/v3/*`, `/healthz`, `/ws/*`), `handle_path /downloads/*`
   prefix stripping, immutable `/assets/*`, SPA `try_files`, and security hardening headers.
3. `infra/postgres/postgresql.conf` & `init_roles.sql`: exact 18 GB RAM / POSIX / SSD planner tuning & role lock.
4. `START_V3_LOCAL.bat`: byte-level strict CRLF (`0` bare LF, `0` bare CR), subcommand parity with
   `setup_local_env.py`, isolated `setlocal` migration scope, explicit clearing of `MIGRATION_DATABASE_URL`
   before runtime `start` commands, `--workers 1`, zero secrets echoed, and zero blacklisted tokens.
5. `infra/scripts/backup_pg.sh`: byte-level strict LF (`0` CR), `set -euo pipefail`, end-to-end execution
   verifying atomic `.tmp -> .sql.gz` creation, `gzip -t`, 7-day retention pruning, `>= 80%` disk warning,
   and failure cleanup leaving zero partial archives.
6. `backend/Dockerfile`, `signer-pool/Dockerfile`, `.env.example`, and `README.md`: `python:3.12-slim-bookworm`
   (`0` Alpine), 100% `Settings` alias coverage with empty secret placeholders, and Vietnamese ops guide.
7. Live PG16 (`svs_app` `NOBYPASSRLS`), live Dual Redis (`noeviction` vs `allkeys-lru`), and FastAPI ASGI
   defense-in-depth (`/healthz`, `/api/v3/desktop/download-info`, `/internal/*` `401` guard).
"""

from __future__ import annotations

import ast
import gzip
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
import yaml
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.redis_client import get_redis_cache, get_redis_queue
from app.services.infra.signer_client import SignerClient
from app.services.infra.tunnel_proxy_client import TunnelProxyClient
from app.workers.arq_settings import parse_arq_redis_settings

V3_ROOT = Path(__file__).resolve().parents[3]
COMPOSE_PATH = V3_ROOT / "docker-compose.yml"
CADDYFILE_PATH = V3_ROOT / "infra" / "caddy" / "Caddyfile"
PG_CONF_PATH = V3_ROOT / "infra" / "postgres" / "postgresql.conf"
INIT_ROLES_PATH = V3_ROOT / "infra" / "postgres" / "init_roles.sh"
LEGACY_INIT_ROLES_SQL_PATH = V3_ROOT / "infra" / "postgres" / "init_roles.sql"
BACKUP_SH_PATH = V3_ROOT / "infra" / "scripts" / "backup_pg.sh"
SETUP_LOCAL_ENV_PATH = V3_ROOT / "infra" / "scripts" / "setup_local_env.py"
VERIFY_PACKET_PATH = V3_ROOT / "infra" / "scripts" / "verify_evidence_packet.py"
START_BAT_PATH = V3_ROOT / "START_V3_LOCAL.bat"
ENV_EXAMPLE_PATH = V3_ROOT / ".env.example"
README_PATH = V3_ROOT / "README.md"
BACKEND_DOCKERFILE_PATH = V3_ROOT / "backend" / "Dockerfile"
SIGNER_DOCKERFILE_PATH = V3_ROOT / "signer-pool" / "Dockerfile"
CONFIG_PY_PATH = V3_ROOT / "backend" / "app" / "core" / "config.py"
POOL_SERVER_PY_PATH = V3_ROOT / "signer-pool" / "pool_server.py"
DEVICE_GEN_PY_PATH = V3_ROOT / "signer-pool" / "device_gen_3layer.py"

EXPECTED_RESOURCE_SPECS: dict[str, tuple[str, str, str]] = {
    "caddy": ("0.25", "256m", "unless-stopped"),
    "migrate": ("0.50", "512m", "no"),
    "api": ("0.75", "1536m", "unless-stopped"),
    "worker": ("0.50", "1024m", "unless-stopped"),
    "signer-pool": ("2.0", "4g", "unless-stopped"),
    "postgres": ("1.0", "4g", "unless-stopped"),
    "redis-queue": ("0.15", "384m", "unless-stopped"),
    "redis-cache": ("0.15", "640m", "unless-stopped"),
}


def _load_compose() -> dict[str, Any]:
    raw = yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))
    assert isinstance(raw, dict), "docker-compose.yml must parse as a YAML mapping"
    return raw


def _parse_compose_env(env_node: Any) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    if isinstance(env_node, dict):
        for key, val in env_node.items():
            out[str(key)] = None if val is None else str(val)
    elif isinstance(env_node, list):
        for item in env_node:
            entry = str(item)
            if "=" in entry:
                key, val = entry.split("=", 1)
                out[key] = val
            else:
                out[entry] = None
    return out


def _expand_compose_default(raw_val: str | None, fallback: str = "") -> str:
    if raw_val is None:
        return fallback
    match = re.fullmatch(r"\$\{[A-Za-z0-9_]+:-(.*)\}", raw_val)
    if match:
        return match.group(1)
    return raw_val


def _normalize_cmd_tokens(cmd_node: Any) -> list[str]:
    if isinstance(cmd_node, list):
        return [str(tok) for tok in cmd_node]
    if isinstance(cmd_node, str):
        return cmd_node.split()
    return []


def _parse_caddy_top_blocks(site_body: str) -> list[tuple[str, str]]:
    """Parse top-level directives/blocks inside the Caddyfile site block in exact source order."""
    blocks: list[tuple[str, str]] = []
    lines = site_body.splitlines()
    idx = 0
    while idx < len(lines):
        stripped = lines[idx].strip()
        if not stripped or stripped.startswith("#"):
            idx += 1
            continue
        if stripped.endswith("{"):
            header = stripped[:-1].strip()
            depth = 1
            body_lines: list[str] = []
            idx += 1
            while idx < len(lines) and depth > 0:
                cur = lines[idx]
                cur_strip = cur.strip()
                if not cur_strip.startswith("#"):
                    depth += cur_strip.count("{")
                    depth -= cur_strip.count("}")
                if depth > 0:
                    body_lines.append(cur_strip)
                idx += 1
            assert depth == 0, f"Unbalanced braces in Caddyfile block: {header}"
            blocks.append((header, "\n".join(body_lines)))
        else:
            blocks.append((stripped, ""))
            idx += 1
    return blocks


def _find_git_bash() -> Path | None:
    candidates = [
        Path(r"C:\Program Files\Git\bin\bash.exe"),
        Path(r"C:\Program Files\Git\usr\bin\bash.exe"),
    ]
    which_bash = shutil.which("bash")
    if which_bash:
        candidates.append(Path(which_bash))
    for cand in candidates:
        if cand.is_file() and "system32" not in str(cand).lower():
            return cand
    return None


def _to_msys_path(win_path: Path) -> str:
    resolved = win_path.resolve().as_posix()
    if len(resolved) >= 2 and resolved[1] == ":":
        drive = resolved[0].lower()
        return f"/{drive}{resolved[2:]}"
    return resolved


def test_compose_topology_network_logging_and_resource_budget() -> None:
    compose = _load_compose()
    services = compose.get("services")
    assert isinstance(services, dict)
    assert set(services.keys()) == set(EXPECTED_RESOURCE_SPECS.keys())
    assert len(services) == 8

    networks = compose.get("networks")
    assert isinstance(networks, dict)
    assert set(networks.keys()) == {"svs_internal"}
    assert networks["svs_internal"].get("driver") == "bridge"

    volumes = compose.get("volumes")
    assert isinstance(volumes, dict)
    for required_vol in ("svs_v3_pgdata", "svs_v3_redis_queue", "svs_v3_caddy_data", "svs_v3_caddy_config"):
        assert required_vol in volumes, f"Missing named volume: {required_vol}"

    for svc_name, (exp_cpus, exp_mem, exp_restart) in EXPECTED_RESOURCE_SPECS.items():
        svc = services[svc_name]
        assert str(svc.get("cpus")) == exp_cpus, f"{svc_name} cpus mismatch"
        assert str(svc.get("mem_limit")) == exp_mem, f"{svc_name} mem_limit mismatch"
        assert str(svc.get("restart")) == exp_restart, f"{svc_name} restart policy mismatch"
        assert "network_mode" not in svc, f"{svc_name} must not override network_mode"

        svc_nets = svc.get("networks")
        net_names = list(svc_nets.keys()) if isinstance(svc_nets, dict) else list(svc_nets or [])
        assert net_names == ["svs_internal"], f"{svc_name} must attach strictly to svs_internal"

        log_cfg = svc.get("logging")
        assert isinstance(log_cfg, dict), f"{svc_name} missing logging configuration"
        assert log_cfg.get("driver") == "json-file"
        opts = log_cfg.get("options")
        assert isinstance(opts, dict)
        assert opts.get("max-size") == "20m"
        assert opts.get("max-file") == "5"

    assert int(services["signer-pool"].get("cpu_shares")) == 512
    assert services["postgres"].get("shm_size") == "2g"
    assert "volumes" not in services["redis-cache"], "redis-cache must remain ephemeral (zero SSD AOF wear)"


def test_compose_host_port_and_migrator_privilege_isolation_tc73() -> None:
    compose = _load_compose()
    services = compose["services"]

    for svc_name, svc in services.items():
        if svc_name == "caddy":
            ports = [str(p) for p in svc.get("ports", [])]
            assert ports == ["80:80", "443:443"]
            caddy_vols = [str(v) for v in svc.get("volumes", [])]
            assert "./infra/caddy/Caddyfile:/etc/caddy/Caddyfile:ro" in caddy_vols
            assert "./frontend/dist:/srv/frontend:ro" in caddy_vols
            assert "./downloads:/srv/downloads:ro" in caddy_vols
        else:
            assert not svc.get("ports"), f"{svc_name} MUST NOT publish any host ports (TC-7.3)"

    migrate_svc = services["migrate"]
    assert _normalize_cmd_tokens(migrate_svc.get("command")) == ["alembic", "upgrade", "head"]
    migrate_env = _parse_compose_env(migrate_svc.get("environment"))
    assert "MIGRATION_DATABASE_URL" in migrate_env
    assert "DATABASE_URL" not in migrate_env

    for svc_name, svc in services.items():
        if svc_name == "migrate":
            continue
        assert "env_file" not in svc, (
            f"{svc_name} must NOT load env_file directly (prevents leaking MIGRATION_DATABASE_URL from .env)"
        )
        env_map = _parse_compose_env(svc.get("environment"))
        assert "MIGRATION_DATABASE_URL" not in env_map, (
            f"{svc_name} must NEVER receive MIGRATION_DATABASE_URL (TC-7.3)"
        )


def test_compose_env_wiring_matches_backend_and_signer_runtime_code(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    compose = _load_compose()
    services = compose["services"]

    # 1. Verify `api` command & runtime Settings + SignerClient resolution
    api_svc = services["api"]
    api_cmd = _normalize_cmd_tokens(api_svc.get("command"))
    assert api_cmd == [
        "uvicorn",
        "app.main:app",
        "--host",
        "0.0.0.0",
        "--port",
        "8000",
        "--workers",
        "1",
        "--loop",
        "uvloop",
        "--http",
        "httptools",
    ]
    api_env = _parse_compose_env(api_svc.get("environment"))
    for k in ("APP_ENV", "DATABASE_URL", "REDIS_QUEUE_URL", "REDIS_CACHE_URL", "INTERNAL_SECRET", "SVS_MASTER_KEY"):
        assert k in api_env, f"api missing required env var {k}"
    assert "JWT_SECRET" in api_env, "api must pass JWT_SECRET matching Settings.jwt_secret alias"
    assert "SIGNER_POOL_HOST" in api_env and api_env["SIGNER_POOL_HOST"] == "signer-pool"
    assert "SIGNER_POOL_PORT" in api_env and api_env["SIGNER_POOL_PORT"] == "9091"
    assert "SIGNER_POOL_SECRET" in api_env

    synthetic_passthrough = {
        "DATABASE_URL": "postgresql+asyncpg://svs_app:pw@postgres:5432/svs_v3",
        "SIGNER_POOL_SECRET": "sp1",
        "INTERNAL_SECRET": "in1",
        "SVS_MASTER_KEY": "mk1",
        "JWT_SECRET": "jw1",
        "JWT_SECRET_KEY": "jw1",
        "SMTP_PASSWORD": "",
    }
    with monkeypatch.context() as mp:
        mp.chdir(tmp_path)
        mp.delenv("MIGRATION_DATABASE_URL", raising=False)
        mp.delenv("SVS_SIGNER_HOST", raising=False)
        mp.delenv("SVS_SIGNER_PORT", raising=False)
        for key, raw_val in api_env.items():
            resolved = synthetic_passthrough.get(key) if raw_val is None else _expand_compose_default(raw_val)
            mp.setenv(key, resolved or "")
        cfg = Settings()
        assert cfg.app_env == "production"
        assert cfg.is_local is False
        assert cfg.migration_database_url == ""
        assert cfg.redis_queue_url == "redis://redis-queue:6379/0"
        assert cfg.redis_cache_url == "redis://redis-cache:6379/0"
        assert cfg.signer_pool_host == "signer-pool"
        assert cfg.signer_pool_port == 9091
        assert cfg.jwt_secret == "jw1"
        assert SignerClient(settings=cfg)._resolve_endpoint() == ("signer-pool", 9091, "sp1")

    # 2. Verify `worker` command & runtime TunnelProxyClient + ARQ + SignerClient resolution
    worker_svc = services["worker"]
    assert _normalize_cmd_tokens(worker_svc.get("command")) == [
        "arq",
        "app.workers.arq_settings.WorkerSettings",
    ]
    worker_env = _parse_compose_env(worker_svc.get("environment"))
    assert worker_env.get("API_INTERNAL_URL") == "http://api:8000"
    assert worker_env.get("INTERNAL_API_BASE_URL") == "http://api:8000"
    assert "INTERNAL_SECRET" in worker_env

    with monkeypatch.context() as mp:
        mp.chdir(tmp_path)
        mp.delenv("MIGRATION_DATABASE_URL", raising=False)
        mp.delenv("SVS_SIGNER_HOST", raising=False)
        mp.delenv("SVS_SIGNER_PORT", raising=False)
        for key, raw_val in worker_env.items():
            resolved = synthetic_passthrough.get(key) if raw_val is None else _expand_compose_default(raw_val)
            mp.setenv(key, resolved or "")
        w_cfg = Settings()
        assert w_cfg.migration_database_url == ""
        base_url, secret = TunnelProxyClient(settings=w_cfg)._resolve_config()
        assert base_url == "http://api:8000"
        assert secret == "in1"
        arq_redis = parse_arq_redis_settings(settings=w_cfg)
        assert arq_redis.host == "redis-queue"
        assert arq_redis.port == 6379
        assert arq_redis.database == 0
        assert SignerClient(settings=w_cfg)._resolve_endpoint() == ("signer-pool", 9091, "sp1")

    # 2b. Verify `.env.example` copied to `.env` loads cleanly into `Settings()` without SettingsError
    env_dotfile = tmp_path / ".env"
    env_dotfile.write_text(ENV_EXAMPLE_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    with monkeypatch.context() as mp:
        mp.chdir(tmp_path)
        mp.delenv("CORS_ORIGINS", raising=False)
        mp.delenv("MIGRATION_DATABASE_URL", raising=False)
        dotenv_cfg = Settings()
        assert len(dotenv_cfg.cors_origins) >= 1
        assert "http://127.0.0.1:5176" in dotenv_cfg.cors_origins

    # 3. Verify `signer-pool` env vars against actual `os.getenv` keys in pool_server.py & device_gen_3layer.py
    signer_svc = services["signer-pool"]
    signer_env = _parse_compose_env(signer_svc.get("environment"))
    expected_signer_values = {
        "SVS_SIGNER_WORKERS": "2",
        "SIGN_WORKERS": "2",
        "SVS_PROVISION_WORKERS": "1",
        "PROVISION_WORKERS": "1",
        "SVS_MAX_SIGNS_PER_WORKER": "100",
        "MAX_SIGNS_PER_WORKER": "100",
        "SVS_MAX_PROVISIONS_PER_WORKER": "4",
        "SVS_SIGNER_HOST": "0.0.0.0",
        "SIGNER_HOST": "0.0.0.0",
        "SVS_SIGNER_PORT": "9091",
        "SIGNER_PORT": "9091",
        "SVS_PROFILES_DIR": "/opt/svs/native/profiles",
        "PROFILES_DIR": "/opt/svs/native/profiles",
        "SVS_ROOTFS_PATH": "/opt/svs/native/arm64_rootfs",
        "SVS_SIGNER_SRC_DIR": "/opt/svs/native/signer_src",
        "SVS_S22_ASSETS_DIR": "/opt/svs/native/s22_assets",
    }
    for env_key, exp_val in expected_signer_values.items():
        assert signer_env.get(env_key) == exp_val, f"signer-pool {env_key} != {exp_val}"
    assert "SIGNER_POOL_SECRET" in signer_env

    # Ensure only signer-pool mounts `/opt/svs/native/profiles`, and native assets are `:ro`
    signer_vols = [str(v) for v in signer_svc.get("volumes", [])]
    assert any(v.endswith(":/opt/svs/native/profiles") and not v.endswith(":ro") for v in signer_vols)
    for ro_target in ("/opt/svs/native/arm64_rootfs:ro", "/opt/svs/native/signer_src:ro", "/opt/svs/native/s22_assets:ro"):
        assert any(v.endswith(ro_target) for v in signer_vols), f"signer-pool missing read-only mount {ro_target}"

    for other_name, other_svc in services.items():
        if other_name == "signer-pool":
            continue
        other_vols = "\n".join(str(v) for v in other_svc.get("volumes", []))
        assert "/opt/svs/native/profiles" not in other_vols, (
            f"{other_name} must NOT mount /opt/svs/native/profiles (exclusive to signer-pool)"
        )


def test_compose_dual_redis_postgres_and_dependency_graph_tc74() -> None:
    compose = _load_compose()
    services = compose["services"]

    rq_cmd = _normalize_cmd_tokens(services["redis-queue"].get("command"))
    assert rq_cmd[:7] == [
        "redis-server",
        "--appendonly",
        "yes",
        "--maxmemory",
        "256mb",
        "--maxmemory-policy",
        "noeviction",
    ]
    assert "--requirepass" in rq_cmd
    assert services["redis-queue"]["volumes"] == ["svs_v3_redis_queue:/data"]

    rc_cmd = _normalize_cmd_tokens(services["redis-cache"].get("command"))
    assert rc_cmd[:9] == [
        "redis-server",
        "--save",
        "",
        "--appendonly",
        "no",
        "--maxmemory",
        "512mb",
        "--maxmemory-policy",
        "allkeys-lru",
    ]
    assert "--requirepass" in rc_cmd

    pg_svc = services["postgres"]
    assert pg_svc.get("image") == "postgres:16"
    assert _normalize_cmd_tokens(pg_svc.get("command")) == [
        "postgres",
        "-c",
        "config_file=/etc/postgresql/postgresql.conf",
    ]
    pg_vols = [str(v) for v in pg_svc.get("volumes", [])]
    assert "./infra/postgres/postgresql.conf:/etc/postgresql/postgresql.conf:ro" in pg_vols
    assert "./infra/postgres/init_roles.sh:/docker-entrypoint-initdb.d/01_init_roles.sh:ro" in pg_vols
    assert "svs_v3_pgdata:/var/lib/postgresql/data" in pg_vols
    pg_env = _parse_compose_env(pg_svc.get("environment"))
    assert "SVS_MIGRATOR_PASSWORD" in pg_env
    assert "SVS_APP_PASSWORD" in pg_env

    # Healthcheck presence on all 7 long-running services
    for svc_name in ("caddy", "api", "worker", "signer-pool", "postgres", "redis-queue", "redis-cache"):
        hc = services[svc_name].get("healthcheck")
        assert isinstance(hc, dict) and hc.get("test"), f"{svc_name} must define a container healthcheck"

    assert "/healthz" in " ".join(_normalize_cmd_tokens(services["api"]["healthcheck"]["test"]))
    assert "9091" in " ".join(_normalize_cmd_tokens(services["signer-pool"]["healthcheck"]["test"]))

    # Startup dependency ordering
    assert services["caddy"]["depends_on"] == {"api": {"condition": "service_healthy"}}
    assert services["migrate"]["depends_on"] == {"postgres": {"condition": "service_healthy"}}
    assert services["api"]["depends_on"] == {
        "migrate": {"condition": "service_completed_successfully"},
        "redis-queue": {"condition": "service_healthy"},
        "redis-cache": {"condition": "service_healthy"},
        "signer-pool": {"condition": "service_healthy"},
    }
    assert services["worker"]["depends_on"] == {
        "migrate": {"condition": "service_completed_successfully"},
        "api": {"condition": "service_healthy"},
        "redis-queue": {"condition": "service_healthy"},
        "redis-cache": {"condition": "service_healthy"},
        "signer-pool": {"condition": "service_healthy"},
    }


def test_caddyfile_routing_precedence_and_security_headers_tc73() -> None:
    raw = CADDYFILE_PATH.read_text(encoding="utf-8")
    site_match = re.search(r"\{\$SVS_DOMAIN:localhost\}\s*\{([\s\S]*)\}\s*$", raw)
    assert site_match is not None, "Caddyfile must define `{$SVS_DOMAIN:localhost} { ... }` site block"

    blocks = _parse_caddy_top_blocks(site_match.group(1))
    headers_in_order = [hdr for hdr, _ in blocks]

    assert "encode zstd gzip" in headers_in_order
    header_blocks = [body for hdr, body in blocks if hdr == "header"]
    assert len(header_blocks) == 1
    sec_hdr_body = header_blocks[0]
    assert 'X-Content-Type-Options "nosniff"' in sec_hdr_body
    assert 'X-Frame-Options "DENY"' in sec_hdr_body
    assert 'Referrer-Policy "strict-origin-when-cross-origin"' in sec_hdr_body
    assert "-Server" in sec_hdr_body

    # Verify @internal matcher covers BOTH exact `/internal` and wildcard `/internal/*`
    assert "@internal path /internal /internal/*" in headers_in_order

    # Extract only request-handling blocks (`handle` / `handle_path`) in exact order
    handler_blocks = [(hdr, body) for hdr, body in blocks if hdr.startswith("handle")]
    handler_headers = [hdr for hdr, _ in handler_blocks]
    assert handler_headers == [
        "handle @internal",
        "handle @api",
        "handle @ws",
        "handle_path /downloads/*",
        "handle /assets/*",
        "handle",
    ]

    handler_map = dict(handler_blocks)
    assert handler_map["handle @internal"].strip() == "respond 404"
    assert "reverse_proxy" not in handler_map["handle @internal"]

    assert "@api path /api/v3/* /healthz" in headers_in_order
    assert "reverse_proxy api:8000" in handler_map["handle @api"]

    assert "@ws path /ws/*" in headers_in_order
    assert "reverse_proxy api:8000" in handler_map["handle @ws"]

    downloads_body = handler_map["handle_path /downloads/*"]
    assert "root * /srv/downloads" in downloads_body
    assert 'Content-Disposition "attachment"' in downloads_body
    assert "file_server" in downloads_body

    assets_body = handler_map["handle /assets/*"]
    assert "root * /srv/frontend" in assets_body
    assert "immutable" in assets_body
    assert "file_server" in assets_body

    spa_body = handler_map["handle"]
    assert "root * /srv/frontend" in spa_body
    assert "try_files {path} /index.html" in spa_body
    assert "file_server" in spa_body


def test_postgresql_conf_and_init_roles_alignment() -> None:
    active_kv: dict[str, str] = {}
    for raw_line in PG_CONF_PATH.read_text(encoding="utf-8").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        assert "=" in line, f"Malformed postgresql.conf line: {raw_line}"
        key, val = line.split("=", 1)
        active_kv[key.strip()] = val.strip()

    expected_pg_conf = {
        "listen_addresses": "'*'",
        "max_connections": "100",
        "shared_buffers": "2GB",
        "effective_cache_size": "10GB",
        "work_mem": "32MB",
        "maintenance_work_mem": "512MB",
        "dynamic_shared_memory_type": "posix",
        "wal_buffers": "16MB",
        "checkpoint_completion_target": "0.9",
        "random_page_cost": "1.1",
        "effective_io_concurrency": "200",
        "min_wal_size": "512MB",
        "max_wal_size": "2GB",
        "log_min_duration_statement": "500",
        "log_timezone": "'Asia/Ho_Chi_Minh'",
        "timezone": "'Asia/Ho_Chi_Minh'",
    }
    for param, expected_val in expected_pg_conf.items():
        assert active_kv.get(param) == expected_val, (
            f"postgresql.conf `{param}` expected {expected_val}, got {active_kv.get(param)}"
        )

    assert not LEGACY_INIT_ROLES_SQL_PATH.exists(), "Legacy hardcoded init_roles.sql must be removed (AUD-001)"
    roles_raw = INIT_ROLES_PATH.read_bytes()
    assert b"\r" not in roles_raw, "init_roles.sh must use strict LF line endings"
    roles_sh = roles_raw.decode("utf-8")
    assert roles_sh.startswith("#!/usr/bin/env bash\n")
    assert "set -euo pipefail" in roles_sh
    assert "SVS_MIGRATOR_PASSWORD" in roles_sh and "SVS_APP_PASSWORD" in roles_sh
    assert "PASSWORD 'dev'" not in roles_sh
    assert "svs_migrator" in roles_sh
    assert "svs_app" in roles_sh
    assert "NOSUPERUSER" in roles_sh and "NOBYPASSRLS" in roles_sh
    assert "GRANT CONNECT, CREATE ON DATABASE" in roles_sh
    for ext in ("unaccent", "pg_trgm", "pgcrypto"):
        assert f"CREATE EXTENSION IF NOT EXISTS {ext}" in roles_sh
    assert "REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC" in roles_sh


def test_start_v3_local_bat_byte_level_crlf_and_role_isolation() -> None:
    raw = START_BAT_PATH.read_bytes()
    crlf_count = raw.count(b"\r\n")
    assert crlf_count >= 50, "START_V3_LOCAL.bat on disk must use CRLF line endings throughout"
    stripped = raw.replace(b"\r\n", b"")
    assert b"\n" not in stripped, "START_V3_LOCAL.bat on disk contains bare LF (\\n) — violates Rule 10"
    assert b"\r" not in stripped, "START_V3_LOCAL.bat on disk contains bare CR (\\r)"

    # Also verify the committed Git blob in HEAD preserves CRLF (prevents core.autocrlf=input stripping \r)
    blob_proc = subprocess.run(
        ["git", "cat-file", "-p", "HEAD:START_V3_LOCAL.bat"],
        cwd=str(V3_ROOT),
        capture_output=True,
    )
    assert blob_proc.returncode == 0, "HEAD:START_V3_LOCAL.bat must exist in Git tree"
    blob_bytes = blob_proc.stdout
    assert blob_bytes.count(b"\r\n") >= 50, "Committed Git blob HEAD:START_V3_LOCAL.bat lost CRLF (stored as i/lf)"
    assert b"\n" not in blob_bytes.replace(b"\r\n", b""), "Git blob HEAD:START_V3_LOCAL.bat contains bare LF"

    text_content = raw.decode("utf-8")
    lines = text_content.split("\r\n")
    assert lines[0] == "@echo off"
    assert "setlocal EnableExtensions" in lines[:5]
    assert "chcp 65001 >nul" in lines[:5]
    assert 'cd /d "%~dp0"' in lines[:6]

    # Verify zero blacklisted tokens
    for forbidden in ("DEV_AUTH_" + "BYPASS", "creator." + "shopee.vn", "minmintool." + "site", "uiauto" + "mator"):
        assert forbidden.lower() not in text_content.lower(), f"Forbidden token in START_V3_LOCAL.bat: {forbidden}"

    # Verify .env parser never echoes secret lines/values
    for ln in lines:
        low = ln.strip().lower()
        if low.startswith("echo"):
            assert "%line%" not in low and "%%b" not in low and "%%l" not in low, (
                f"START_V3_LOCAL.bat must never echo parsed .env values: {ln}"
            )

    # Verify subcommands called on setup_local_env.py actually exist in setup_local_env.py
    setup_src = SETUP_LOCAL_ENV_PATH.read_text(encoding="utf-8")
    for subcmd in re.findall(r'setup_local_env\.py"\s+([A-Za-z0-9_-]+)', text_content):
        assert f'add_parser("{subcmd}"' in setup_src, (
            f"START_V3_LOCAL.bat calls unknown setup_local_env.py subcommand: {subcmd}"
        )

    # Verify alembic runs before clearing MIGRATION_DATABASE_URL, and clearing happens BEFORE runtime `start` calls
    alembic_pos = text_content.find("alembic upgrade head")
    clear_mig_pos = text_content.find('set "MIGRATION_DATABASE_URL="')
    clear_local_mig_pos = text_content.find('set "LOCAL_MIGRATION_URL="')
    clear_pass_pos = text_content.find('set "SVS_PG_MIGRATOR_PASS="')
    first_start_pos = text_content.find('start "SVS V3 ')

    assert alembic_pos != -1
    assert clear_mig_pos != -1 and clear_local_mig_pos != -1 and clear_pass_pos != -1
    assert first_start_pos != -1
    assert alembic_pos < clear_mig_pos < first_start_pos
    assert alembic_pos < clear_local_mig_pos < first_start_pos
    assert alembic_pos < clear_pass_pos < first_start_pos

    # Verify all 4 background services + optional ShopeeVideo.exe
    assert 'start "SVS V3 Signer Pool (:9091)"' in text_content
    assert "pool_server.py" in text_content
    assert 'start "SVS V3 API Gateway (:8000)"' in text_content
    assert "uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1" in text_content
    assert 'start "SVS V3 ARQ Worker"' in text_content
    assert "arq app.workers.arq_settings.WorkerSettings" in text_content
    assert 'start "SVS V3 Frontend Vite (:5176)"' in text_content
    assert "--port 5176" in text_content
    assert r"desktop\ShopeeVideo.exe" in text_content
    assert r"downloads\ShopeeVideo.exe" in text_content


def test_backup_pg_sh_strict_lf_and_static_contracts() -> None:
    raw = BACKUP_SH_PATH.read_bytes()
    assert b"\r" not in raw, "backup_pg.sh MUST use strict LF line endings (zero CR bytes)"
    script_text = raw.decode("utf-8")
    assert script_text.startswith("#!/usr/bin/env bash\n")
    assert "\nset -euo pipefail\n" in script_text
    assert 'TMP_FILE="${FINAL_FILE}.tmp"' in script_text
    assert "trap cleanup EXIT" in script_text
    assert "docker compose exec -T postgres pg_dump" in script_text
    assert "gzip -9" in script_text
    assert 'if [[ ! -s "${TMP_FILE}" ]]' in script_text
    assert 'gzip -t "${TMP_FILE}"' in script_text
    assert 'mv -f "${TMP_FILE}" "${FINAL_FILE}"' in script_text
    assert 'RETENTION_DAYS="${RETENTION_DAYS:-7}"' in script_text
    assert "-mtime +" in script_text and "-delete" in script_text
    assert 'DISK_WARN_PCT="${DISK_WARN_PCT:-80}"' in script_text
    assert "WARNING:" in script_text


def test_backup_pg_sh_end_to_end_execution_and_failure_rollback(tmp_path: Path) -> None:
    bash_exe = _find_git_bash()
    assert bash_exe is not None, "Git Bash executable is required on Windows QA host to validate backup_pg.sh"

    # 1. Syntax check (`bash -n`)
    syntax_proc = subprocess.run(
        [str(bash_exe), "-n", _to_msys_path(BACKUP_SH_PATH)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert syntax_proc.returncode == 0, f"bash -n failed: {syntax_proc.stderr}"

    # 2. Functional execution with mock `docker` CLI in PATH:
    #    - creates atomic `.sql.gz`, verifies via `gzip -t`
    #    - deletes stale `> 7` day backup while keeping fresh backup
    #    - emits disk utilization WARNING when threshold is exceeded (`DISK_WARN_PCT=1`)
    bin_dir = tmp_path / "mock_bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    proj_dir = tmp_path / "project"
    proj_dir.mkdir(parents=True, exist_ok=True)

    mock_docker = bin_dir / "docker"
    expected_sql = "-- PostgreSQL 16 dump for svs_v3\nSELECT 1;\n"
    mock_docker.write_bytes(
        (
            "#!/usr/bin/env bash\n"
            'if [[ "${MOCK_FAIL:-0}" == "1" ]]; then\n'
            '  echo "simulated pg_dump error" >&2\n'
            "  exit 2\n"
            "fi\n"
            f'printf "%s" "{expected_sql}"\n'
        ).encode()
    )

    stale_file = backup_dir / "svs_v3_20200101_030000.sql.gz"
    fresh_file = backup_dir / "svs_v3_20990101_030000.sql.gz"
    stale_file.write_bytes(gzip.compress(b"old"))
    fresh_file.write_bytes(gzip.compress(b"recent"))
    ten_days_ago = time.time() - (10 * 86400)
    os.utime(stale_file, (ten_days_ago, ten_days_ago))

    msys_bin = _to_msys_path(bin_dir)
    msys_script = _to_msys_path(BACKUP_SH_PATH)
    msys_backup = _to_msys_path(backup_dir)
    msys_proj = _to_msys_path(proj_dir)

    ok_proc = subprocess.run(
        [
            str(bash_exe),
            "-lc",
            f'export PATH="{msys_bin}:$PATH"; '
            f'chmod +x "{msys_bin}/docker"; '
            f'PROJECT_DIR="{msys_proj}" BACKUP_DIR="{msys_backup}" '
            f'RETENTION_DAYS=7 DISK_WARN_PCT=1 "{msys_script}"',
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert ok_proc.returncode == 0, f"backup_pg.sh failed: stdout={ok_proc.stdout}\nstderr={ok_proc.stderr}"
    assert "WARNING: Disk utilization" in ok_proc.stderr
    assert not stale_file.exists(), "Stale backup (>7 days) must be pruned"
    assert fresh_file.exists(), "Recent backup (<7 days) must be retained"
    assert list(backup_dir.glob("*.tmp")) == [], "Zero .tmp files may remain after backup"

    created_archives = [p for p in backup_dir.glob("svs_v3_*.sql.gz") if p.name != fresh_file.name]
    assert len(created_archives) == 1
    decompressed = gzip.decompress(created_archives[0].read_bytes()).decode("utf-8")
    assert "SELECT 1;" in decompressed

    # 3. Failure rollback: when `pg_dump` fails, script must exit non-zero and clean up `.tmp`
    before_files = {p.name for p in backup_dir.iterdir()}
    fail_proc = subprocess.run(
        [
            str(bash_exe),
            "-lc",
            f'export PATH="{msys_bin}:$PATH"; '
            f'MOCK_FAIL=1 PROJECT_DIR="{msys_proj}" BACKUP_DIR="{msys_backup}" "{msys_script}"',
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert fail_proc.returncode != 0, "backup_pg.sh must fail immediately when pg_dump fails"
    after_files = {p.name for p in backup_dir.iterdir()}
    assert after_files == before_files, "Failed backup must leave zero new/corrupt .sql.gz or .tmp files"


def test_python_dockerfiles_env_example_and_readme_completeness() -> None:
    # 1. Dockerfile glibc lock (python:3.12-slim-bookworm, zero Alpine)
    backend_df = BACKEND_DOCKERFILE_PATH.read_text(encoding="utf-8")
    signer_df = SIGNER_DOCKERFILE_PATH.read_text(encoding="utf-8")
    assert len(re.findall(r"^FROM\s+python:3\.12-slim-bookworm\b", backend_df, re.MULTILINE)) >= 2
    assert re.search(r"^USER\s+svs\b", backend_df, re.MULTILINE), "backend/Dockerfile must drop to non-root USER svs"
    assert re.search(r"^FROM\s+python:3\.12-slim-bookworm\b", signer_df, re.MULTILINE)
    for label, df_text in (("backend/Dockerfile", backend_df), ("signer-pool/Dockerfile", signer_df)):
        assert not re.search(r"^FROM\s+.*alpine", df_text, re.IGNORECASE | re.MULTILINE), (
            f"{label} is strictly forbidden from using Alpine"
        )

    # 2. .env.example completeness & zero secret leakage
    env_raw = ENV_EXAMPLE_PATH.read_text(encoding="utf-8")
    env_entries: dict[str, str] = {}
    for line in env_raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        k, v = stripped.split("=", 1)
        env_entries[k.strip()] = v.strip()

    # Check all Settings aliases in backend/app/core/config.py
    cfg_tree = ast.parse(CONFIG_PY_PATH.read_text(encoding="utf-8"))
    cfg_aliases: set[str] = set()
    for node in ast.walk(cfg_tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Field":
            for kw in node.keywords:
                if kw.arg == "alias" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                    cfg_aliases.add(kw.value.value)
    assert cfg_aliases.issubset(env_entries.keys()), (
        f".env.example missing Settings aliases: {sorted(cfg_aliases - env_entries.keys())}"
    )

    # Check all `${VAR}` / `${VAR:-...}` / `${VAR:?...}` and bare pass-through vars referenced in docker-compose.yml
    compose_raw = COMPOSE_PATH.read_text(encoding="utf-8")
    compose_vars = set(re.findall(r"\$\{([A-Za-z0-9_]+)(?:[:?][-?].*?)?\}", compose_raw))
    compose = _load_compose()
    for svc in compose["services"].values():
        for env_key, env_val in _parse_compose_env(svc.get("environment")).items():
            if env_val is None:
                compose_vars.add(env_key)
    assert compose_vars.issubset(env_entries.keys()), (
        f".env.example missing docker-compose variables: {sorted(compose_vars - env_entries.keys())}"
    )

    # Check all `os.getenv("SVS_...")` in pool_server.py & device_gen_3layer.py
    signer_getenv_vars: set[str] = set()
    for py_path in (POOL_SERVER_PY_PATH, DEVICE_GEN_PY_PATH):
        tree = ast.parse(py_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "getenv"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                var_name = node.args[0].value
                if var_name != "SVS_SIGNER_SECRET":  # legacy fallback alias for SIGNER_POOL_SECRET
                    signer_getenv_vars.add(var_name)
    assert signer_getenv_vars.issubset(env_entries.keys()), (
        f".env.example missing signer-pool env vars: {sorted(signer_getenv_vars - env_entries.keys())}"
    )

    for secret_key in (
        "POSTGRES_PASSWORD",
        "SVS_MIGRATOR_PASSWORD",
        "SVS_APP_PASSWORD",
        "SVS_MASTER_KEY",
        "JWT_SECRET",
        "JWT_SECRET_KEY",
        "INTERNAL_SECRET",
        "SIGNER_POOL_SECRET",
        "SMTP_PASSWORD",
        "SVS_BOOTSTRAP_ADMIN_PASSWORD",
    ):
        assert env_entries.get(secret_key) == "", f"{secret_key} in .env.example MUST be empty"

    # Run the exact SECRET_LEAK_PATTERNS from verify_evidence_packet.py against .env.example & README.md
    # (normalizing the explicit AUD-031 local-dev PG placeholders `svs_app_local_dev` / `svs_migrator_local_dev`)
    assert "svs_app:svs_app_local_dev@" in env_entries.get("DATABASE_URL", "")
    assert "svs_migrator:svs_migrator_local_dev@" in env_entries.get("MIGRATION_DATABASE_URL", "")
    vp_ns: dict[str, Any] = {}
    exec(VERIFY_PACKET_PATH.read_text(encoding="utf-8"), vp_ns)
    leak_patterns: list[tuple[str, re.Pattern[str]]] = vp_ns["SECRET_LEAK_PATTERNS"]
    for doc_name, raw_doc_text in ((".env.example", env_raw), ("README.md", README_PATH.read_text(encoding="utf-8"))):
        sanitized_doc = raw_doc_text.replace(":svs_app_local_dev@", ":[REDACTED]@").replace(
            ":svs_migrator_local_dev@", ":[REDACTED]@"
        )
        for pat_name, pat in leak_patterns:
            assert pat.search(sanitized_doc) is None, f"Secret pattern {pat_name} matched in {doc_name}"

    # 3. README.md operational completeness
    readme = README_PATH.read_text(encoding="utf-8")
    for required in (
        "0-byte MP4",
        "START_V3_LOCAL.bat",
        "docker compose up -d",
        "Oracle",
        "0 3 * * *",
        "backup_pg.sh",
        "ShopeeVideo.exe",
        "svs_internal",
        "noeviction",
        "allkeys-lru",
        "FORCE ROW LEVEL SECURITY",
        "SECURITY DEFINER",
    ):
        assert required in readme, f"README.md missing required operational section/keyword: {required}"


@pytest.mark.asyncio
async def test_live_runtime_internal_rpc_guard_healthz_and_dual_redis_policies(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    # 1. `/healthz` liveness probe used by docker-compose `api.healthcheck` & Caddy `@api`
    hz_resp = await async_client.get("/healthz")
    assert hz_resp.status_code == 200
    assert hz_resp.json() == {"ok": True}

    # 2. `/api/v3/desktop/download-info` aligns with Caddy `handle_path /downloads/*`
    dl_resp = await async_client.get("/api/v3/desktop/download-info")
    assert dl_resp.status_code == 200
    dl_body = dl_resp.json()
    assert dl_body.get("download_url") == "/downloads/ShopeeVideo.exe"

    # 3. Defense-in-depth on `/internal/*` (even inside `svs_internal`, missing/wrong secret -> 401)
    no_secret_dispatch = await async_client.post(
        "/internal/tunnel/dispatch",
        json={"user_id": "00000000-0000-0000-0000-000000000001", "action": "probe", "payload": {}},
    )
    assert no_secret_dispatch.status_code == 401

    bad_secret_emit = await async_client.post(
        "/internal/realtime/emit",
        headers={"X-Internal-Secret": "wrong_secret"},
        json={"user_id": "00000000-0000-0000-0000-000000000001", "event": "library.synced", "data": {}},
    )
    assert bad_secret_emit.status_code == 401

    # 4. Live PostgreSQL 16 runtime role privilege verification (`svs_app`: NOSUPERUSER NOBYPASSRLS)
    role_row = (
        await db_session.execute(
            text("SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        )
    ).one()
    assert role_row[0] == "svs_app"
    assert role_row[1] is False, "svs_app must NEVER have SUPERUSER"
    assert role_row[2] is False, "svs_app must NEVER have BYPASSRLS"

    # 5. Live Dual Redis isolation & eviction policy verification (`TC-7.4` foundation)
    rq = get_redis_queue()
    rc = get_redis_cache()

    rq_policy = await rq.config_get("maxmemory-policy")
    rc_policy = await rc.config_get("maxmemory-policy")
    assert rq_policy.get("maxmemory-policy") == "noeviction"
    assert rc_policy.get("maxmemory-policy") == "allkeys-lru"

    await rq.set("r1be:queue_sentinel", "arq_job_safe", ex=60)
    await rc.set("r1be:cache_item", "shopee_sp_cached", ex=60)
    assert await rq.get("r1be:cache_item") is None, "redis-cache keys must not leak into redis-queue"
    assert await rc.get("r1be:queue_sentinel") is None, "redis-queue keys must not leak into redis-cache"
    assert await rq.get("r1be:queue_sentinel") == "arq_job_safe"
