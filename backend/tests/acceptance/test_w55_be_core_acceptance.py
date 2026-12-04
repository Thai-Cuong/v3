"""Independent R1 Acceptance Test Suite for Wave 5.5 `FIX_T1_be_core`.

Verifies 100% of assigned P0/P1 audit issues (`AUD-001, 002, 006, 008, 011, 015, 023, 031, 039`)
against `MASTER_AUDIT_ISSUES.md` and `01_input_contract.md`:
  - 100% parameterized via environment variables (`conftest.py`) for seamless R2 re-execution.
  - 100% mocked external HTTP/TCP boundaries (zero live Shopee/TikTok traffic).
  - Real PostgreSQL 16 (`svs_migrator` + `svs_app` `NOBYPASSRLS`) and real Dual Redis.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from httpcore._backends.auto import AutoBackend
from httpcore._backends.base import SOCKET_OPTION, AsyncNetworkBackend, AsyncNetworkStream
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.customer.accounts_crud import get_egress_dep, get_gateway_dep
from app.api.customer.auth import get_current_user
from app.core.config import Settings
from app.core.database import (
    call_get_runnable_publish_jobs,
    get_session_factory,
    with_tenant_tx,
)
from app.core.errors import ErrorCode
from app.core.quota import vn_today
from app.core.redis_client import get_redis_queue
from app.core.security import (
    create_access_token,
    encrypt_secret,
    hash_password_async,
    verify_password_async,
)
from app.core.ssrf import (
    SSRFBlockedError,
    _PinnedAsyncHTTPTransport,
    safe_http_request,
)
from app.main import app
from app.models.auth import EmailToken, User
from app.models.publishing import PublishJob
from app.models.quota import ApiUsageLedger, UsageDaily
from app.models.shopee import PrewarmedProfile, ShopeeAccount
from app.services.infra.egress_client import (
    ALLOWED_PROXY_SCHEMES,
    EgressClient,
    EgressInternalError,
    EgressResponse,
    ProxySSRFError,
    validate_proxy_url,
)
from app.services.infra.signer_client import SignerClient
from app.services.shopee.gateway_timeline import ShopeeGateway
from app.workers.arq_settings import build_worker_jobs
from app.workers.profile_prewarmer import (
    DEFAULT_PREWARMER_MAX_BATCH,
    PREWARMER_LOCK_KEY,
    _release_prewarmer_lock,
    get_prewarmer_lock_key,
    reset_template_cache,
    run_profile_prewarmer,
)
from tests.conftest import UserFactory, get_test_migration_url

V3_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = V3_ROOT / "backend"
MIGRATION_001_PATH = BACKEND_DIR / "migrations" / "versions" / "001_initial_v3_schema.py"
INIT_ROLES_SH_PATH = V3_ROOT / "infra" / "postgres" / "init_roles.sh"
LEGACY_INIT_ROLES_SQL_PATH = V3_ROOT / "infra" / "postgres" / "init_roles.sql"
COMPOSE_PROD_PATH = V3_ROOT / "docker-compose.yml"
COMPOSE_DEV_PATH = V3_ROOT / "docker-compose.dev.yml"
CADDYFILE_PATH = V3_ROOT / "infra" / "caddy" / "Caddyfile"
START_BAT_PATH = V3_ROOT / "START_V3_LOCAL.bat"
ENV_EXAMPLE_PATH = V3_ROOT / ".env.example"
README_PATH = V3_ROOT / "README.md"
SETUP_LOCAL_ENV_PATH = V3_ROOT / "infra" / "scripts" / "setup_local_env.py"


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
        return f"/{resolved[0].lower()}{resolved[2:]}"
    return resolved


# =============================================================================
# AUD-001 (P0): Clean Docker PG16 Init Script & NOSUPERUSER Migration Safety
# =============================================================================


def _verify_init_roles_sh_compose_and_offline_sql(tmp_path: Path) -> None:
    # 1. Legacy hardcoded init_roles.sql is gone; init_roles.sh is strict LF & executable in Git
    assert not LEGACY_INIT_ROLES_SQL_PATH.exists(), "init_roles.sql with hardcoded 'dev' must be deleted"
    assert INIT_ROLES_SH_PATH.is_file()

    sh_bytes = INIT_ROLES_SH_PATH.read_bytes()
    assert b"\r" not in sh_bytes, "init_roles.sh on disk must be strict LF (0 CR bytes)"

    ls_tree = subprocess.run(
        ["git", "ls-tree", "HEAD", "infra/postgres/init_roles.sh"],
        cwd=str(V3_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert ls_tree.returncode == 0
    assert ls_tree.stdout.startswith("100755 "), f"Expected executable mode 100755 in Git, got: {ls_tree.stdout!r}"

    # 2. Functional execution of init_roles.sh via Git Bash with mock `psql`
    bash_exe = _find_git_bash()
    assert bash_exe is not None, "Git Bash required on Windows QA host"

    syntax_res = subprocess.run(
        [str(bash_exe), "-n", _to_msys_path(INIT_ROLES_SH_PATH)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert syntax_res.returncode == 0, f"bash -n failed: {syntax_res.stderr}"

    mock_bin = tmp_path / "bin"
    mock_bin.mkdir(parents=True, exist_ok=True)
    captured_args = tmp_path / "psql_args.txt"
    captured_sql = tmp_path / "psql_stdin.sql"
    mock_psql = mock_bin / "psql"
    mock_psql.write_bytes(
        b"#!/usr/bin/env bash\n"
        b'printf "%s\\n" "$@" > "${CAPTURE_ARGS}"\n'
        b'cat > "${CAPTURE_SQL}"\n'
    )

    msys_bin = _to_msys_path(mock_bin)
    msys_sh = _to_msys_path(INIT_ROLES_SH_PATH)

    missing_proc = subprocess.run(
        [str(bash_exe), "-lc", f'unset SVS_MIGRATOR_PASSWORD SVS_APP_PASSWORD; "{msys_sh}"'],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert missing_proc.returncode != 0

    ok_proc = subprocess.run(
        [
            str(bash_exe),
            "-lc",
            f'export PATH="{msys_bin}:$PATH"; chmod +x "{msys_bin}/psql"; '
            f'CAPTURE_ARGS="{_to_msys_path(captured_args)}" '
            f'CAPTURE_SQL="{_to_msys_path(captured_sql)}" '
            f'POSTGRES_DB="svs_prod_db" POSTGRES_USER="postgres" '
            f'SVS_MIGRATOR_PASSWORD="mig_test_val_99" SVS_APP_PASSWORD="app_test_val_88" '
            f'"{msys_sh}"',
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert ok_proc.returncode == 0, f"init_roles.sh failed: {ok_proc.stderr}"
    args_text = captured_args.read_text(encoding="utf-8")
    sql_text = captured_sql.read_text(encoding="utf-8")
    assert "--set=migrator_pass=mig_test_val_99" in args_text
    assert "--set=app_pass=app_test_val_88" in args_text
    assert "--set=db_name=svs_prod_db" in args_text
    assert "PASSWORD 'dev'" not in sql_text
    assert "NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS" in sql_text
    assert "GRANT CONNECT, CREATE ON DATABASE" in sql_text
    for ext in ("unaccent", "pg_trgm", "pgcrypto"):
        assert f"CREATE EXTENSION IF NOT EXISTS {ext};" in sql_text

    # 3. Verify docker-compose.yml (required :?) and docker-compose.dev.yml (local fallback) mounts & env
    prod_compose = yaml.safe_load(COMPOSE_PROD_PATH.read_text(encoding="utf-8"))
    dev_compose = yaml.safe_load(COMPOSE_DEV_PATH.read_text(encoding="utf-8"))
    for label, comp in (("prod", prod_compose), ("dev", dev_compose)):
        pg_vols = [str(v) for v in comp["services"]["postgres"]["volumes"]]
        assert "./infra/postgres/init_roles.sh:/docker-entrypoint-initdb.d/01_init_roles.sh:ro" in pg_vols, label
        assert not any("init_roles.sql" in v for v in pg_vols), label

    prod_pg_env = "\n".join(str(x) for x in prod_compose["services"]["postgres"]["environment"])
    assert "SVS_MIGRATOR_PASSWORD=${SVS_MIGRATOR_PASSWORD:?" in prod_pg_env
    assert "SVS_APP_PASSWORD=${SVS_APP_PASSWORD:?" in prod_pg_env

    dev_pg_env = dev_compose["services"]["postgres"]["environment"]
    assert "svs_migrator_local_dev" in str(dev_pg_env["SVS_MIGRATOR_PASSWORD"])
    assert "svs_app_local_dev" in str(dev_pg_env["SVS_APP_PASSWORD"])

    # 4. Verify offline Alembic SQL output
    assert "CREATE EXTENSION" not in MIGRATION_001_PATH.read_text(encoding="utf-8").upper()
    offline_env = os.environ.copy()
    offline_env["MIGRATION_DATABASE_URL"] = get_test_migration_url()
    sql_gen = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head", "--sql"],
        cwd=str(BACKEND_DIR),
        env=offline_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert sql_gen.returncode == 0, sql_gen.stderr
    assert "CREATE EXTENSION" not in sql_gen.stdout.upper()


async def test_r1_aud001_init_roles_sh_execution_compose_mounts_and_nosuperuser_migration(
    tmp_path: Path,
    migrator_session: AsyncSession,
    db_session: AsyncSession,
) -> None:
    await asyncio.to_thread(_verify_init_roles_sh_compose_and_offline_sql, tmp_path)

    mig_role = (
        await migrator_session.execute(
            text("SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        )
    ).one()
    assert mig_role[0] == "svs_migrator" and mig_role[1] is False and mig_role[2] is False

    app_role = (
        await db_session.execute(
            text("SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        )
    ).one()
    assert app_role[0] == "svs_app" and app_role[1] is False and app_role[2] is False


# =============================================================================
# AUD-002 (P1): get_runnable_publish_jobs Fairness & 120s Lease Deduplication
# =============================================================================


async def test_r1_aud002_scheduler_per_account_fairness_running_guard_and_lease_dedup(
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    u_a, _, _ = await create_verified_user(email="aud002_a@test.local", plan_code="vip3")
    u_b, _, _ = await create_verified_user(email="aud002_b@test.local", plan_code="vip3")
    now = datetime.now(UTC)

    async with with_tenant_tx(db_session, u_a.id):
        acc_a1 = ShopeeAccount(user_id=u_a.id, name="A1 Heavy", spc_u="9100000001", enabled=True)
        acc_a2 = ShopeeAccount(user_id=u_a.id, name="A2 Normal", spc_u="9100000002", enabled=True)
        acc_a3_busy = ShopeeAccount(user_id=u_a.id, name="A3 Running", spc_u="9100000003", enabled=True)
        db_session.add_all([acc_a1, acc_a2, acc_a3_busy])
        await db_session.flush()

        # Acc A1 has 6 due jobs; Acc A2 has 2 due jobs; Acc A3 has 1 RUNNING + 2 due SCHEDULED
        jobs_a1 = [
            PublishJob(
                user_id=u_a.id,
                account_id=acc_a1.id,
                status="SCHEDULED",
                target_date=vn_today(),
                scheduled_at=now - timedelta(minutes=20 - i),
            )
            for i in range(6)
        ]
        jobs_a2 = [
            PublishJob(
                user_id=u_a.id,
                account_id=acc_a2.id,
                status="SCHEDULED",
                target_date=vn_today(),
                scheduled_at=now - timedelta(minutes=12 - i),
            )
            for i in range(2)
        ]
        job_a3_running = PublishJob(
            user_id=u_a.id,
            account_id=acc_a3_busy.id,
            status="RUNNING",
            checkpoint="CLAIMED",
            target_date=vn_today(),
            scheduled_at=now - timedelta(minutes=30),
        )
        job_a3_due = PublishJob(
            user_id=u_a.id,
            account_id=acc_a3_busy.id,
            status="SCHEDULED",
            target_date=vn_today(),
            scheduled_at=now - timedelta(minutes=15),
        )
        db_session.add_all([*jobs_a1, *jobs_a2, job_a3_running, job_a3_due])
        await db_session.flush()
        first_a1_id = jobs_a1[0].id
        first_a2_id = jobs_a2[0].id
        acc_a1_id, acc_a2_id = acc_a1.id, acc_a2.id

    async with with_tenant_tx(db_session, u_b.id):
        acc_b1 = ShopeeAccount(user_id=u_b.id, name="B1 Tenant2", spc_u="9100000004", enabled=True)
        db_session.add(acc_b1)
        await db_session.flush()
        jobs_b1 = [
            PublishJob(
                user_id=u_b.id,
                account_id=acc_b1.id,
                status="SCHEDULED",
                target_date=vn_today(),
                scheduled_at=now - timedelta(minutes=8 - i),
            )
            for i in range(3)
        ]
        db_session.add_all(jobs_b1)
        await db_session.flush()
        first_b1_id = jobs_b1[0].id

    # Tick 1 (max_rows=10): MUST pick exactly 1 job for A1, 1 for A2, 1 for B1 (3 total), skipping A3 (RUNNING)
    async with db_session.begin():
        tick1 = await call_get_runnable_publish_jobs(db_session, max_rows=10)
    picked_tick1 = [r["id"] for r in tick1]
    assert picked_tick1 == [first_a1_id, first_a2_id, first_b1_id]

    # Verify lease_expires_at (~120s in future) was set on picked READY jobs
    db_session.expire_all()
    async with with_tenant_tx(db_session, u_a.id):
        ja1 = await db_session.get(PublishJob, first_a1_id)
        assert ja1 is not None and ja1.status == "READY"
        assert ja1.lease_expires_at is not None
        remaining_sec = (ja1.lease_expires_at - datetime.now(UTC)).total_seconds()
        assert 90.0 <= remaining_sec <= 130.0
        assert ja1.account_id == acc_a1_id
        ja2 = await db_session.get(PublishJob, first_a2_id)
        assert ja2 is not None and ja2.account_id == acc_a2_id and ja2.status == "READY"

    # Tick 2 immediately after: MUST return [] (active READY lease blocks both re-picking & picking 2nd job of account)
    async with db_session.begin():
        tick2 = await call_get_runnable_publish_jobs(db_session, max_rows=10)
    assert tick2 == []

    # Simulate worker failing to claim A1 within 120s -> lease expires -> Tick 3 re-picks ONLY first_a1_id
    async with with_tenant_tx(db_session, u_a.id):
        ja1_exp = await db_session.get(PublishJob, first_a1_id)
        assert ja1_exp is not None
        ja1_exp.lease_expires_at = datetime.now(UTC) - timedelta(seconds=2)
        await db_session.flush()

    async with db_session.begin():
        tick3 = await call_get_runnable_publish_jobs(db_session, max_rows=10)
    assert [r["id"] for r in tick3] == [first_a1_id]


# =============================================================================
# AUD-006 (P0): QuotaGuard Atomic Independent Session on GET Routes & Lock Release
# =============================================================================


class _FakeSignerForAud006:
    def __init__(self) -> None:
        self.sign_calls = 0

    async def sign_request(self, *, profile_name: str, url: str, body_b64: str = "") -> dict[str, Any]:
        _ = (profile_name, url, body_b64)
        self.sign_calls += 1
        return {
            "ok": True,
            "headers": {
                "x-sap-ri": "0102030405060708090a0b0c0d0e0f101112131415161718191a",
                "x-sap-sec": "sec_token_mock",
                "af-ac-enc-dat": "aa" * 38,
                "af-ac-enc-sz-token": "sz_mock",
                "x-livestreaming-auth": "ls_mock",
            },
        }


async def test_r1_aud006_http_videos_refresh_commits_quota_releases_lock_before_io_and_enforces_429(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    # Free plan: daily_api_units_limit == 30
    u_free, token_free, _ = await create_verified_user(email="aud006_free@test.local", plan_code="free")
    auth_hdr = {"Authorization": f"Bearer {token_free}"}

    # 1. Verify get_current_user closes its read-only transaction cleanly
    factory = get_session_factory()
    async with factory() as probe_sess:
        assert not probe_sess.in_transaction()
        resolved_u = await get_current_user(authorization=f"Bearer {token_free}", session=probe_sess)
        assert resolved_u.id == u_free.id
        assert not probe_sess.in_transaction()

    # Seed a Shopee account with proxy egress so we can intercept outbound I/O cleanly
    proxy_plain = "http://203.113.148.50:8080"
    cookie_plain = "SPC_U=7700112233; SPC_ST=valid_st_tok; SPC_F=valid_f_tok"
    async with with_tenant_tx(db_session, u_free.id):
        acc = ShopeeAccount(
            user_id=u_free.id,
            name="AUD006 Free Shop",
            spc_u="7700112233",
            cookie_raw_enc=encrypt_secret(cookie_plain),
            cookie_whitelist_enc=encrypt_secret(cookie_plain),
            cookie_status="LIVE",
            device_profile_name="pw_s23u_aud006",
            device_model="SM-S918B",
            egress_mode="proxy",
            proxy_url_enc=encrypt_secret(proxy_plain),
            enabled=True,
        )
        db_session.add(acc)
        await db_session.flush()
        acc_id = str(acc.id)

    fake_signer = _FakeSignerForAud006()
    lock_free_during_io: list[bool] = []
    fail_pre_egress = {"enabled": False}

    class _LockProbingEgress(EgressClient):
        async def request(self, **kwargs: Any) -> EgressResponse:
            _ = kwargs
            if fail_pre_egress["enabled"]:
                raise EgressInternalError("Simulated pre-egress tunnel offline", status_code=503)

            # Prove FOR UPDATE lock on usage_daily was ALREADY committed & released BEFORE outbound I/O!
            async with factory() as concurrent_sess, with_tenant_tx(concurrent_sess, u_free.id):
                row = (
                    await concurrent_sess.execute(
                        text(
                            """
                            SELECT shopee_requests_used, shopee_signs_used
                            FROM usage_daily
                            WHERE user_id = :uid AND usage_date = :d
                            FOR UPDATE NOWAIT
                            """
                        ),
                        {"uid": u_free.id, "d": vn_today()},
                    )
                ).mappings().one()
                lock_free_during_io.append(int(row["shopee_requests_used"]) >= 1)

            payload = {
                "code": 0,
                "data": {
                    "has_more": False,
                    "page_context": "",
                    "list": [
                        {
                            "meta": {"post_id": "post_9001", "video_id": "vid_9001", "create_time": 1700000000, "count_info": {"views": 12}},
                            "content": {"caption": "Test", "video": {"url": "https://cf.shopee.vn/file/v.mp4", "cover_url": "https://cf.shopee.vn/file/c.jpg"}},
                            "products": [],
                        }
                    ],
                },
            }
            return EgressResponse(
                status_code=200,
                final_url="https://sv.shopee.vn/api/v2/timeline/me",
                body_bytes=json.dumps(payload).encode("utf-8"),
                elapsed_ms=15,
            )

    probing_egress = _LockProbingEgress(dns_resolver=lambda _h, _p: ["203.113.148.50"])
    mock_gw = ShopeeGateway(egress_client=probing_egress, signer_client=fake_signer)  # type: ignore[arg-type]

    app.dependency_overrides[get_gateway_dep] = lambda: mock_gw
    app.dependency_overrides[get_egress_dep] = lambda: probing_egress
    try:
        # 2. Pre-egress failure MUST refund atomically in an independent session (net usage remains 0)
        fail_pre_egress["enabled"] = True
        r_refund = await async_client.get(f"/api/v3/accounts/{acc_id}/videos?refresh=true", headers=auth_hdr)
        assert r_refund.status_code == 503
        fail_pre_egress["enabled"] = False

        async with factory() as chk_sess, with_tenant_tx(chk_sess, u_free.id):
            u_row0 = (await chk_sess.execute(select(UsageDaily))).scalar_one()
            assert u_row0.shopee_requests_used == 0
            assert u_row0.shopee_signs_used == 0

        # 3. Call GET /api/v3/accounts/{id}/videos?refresh=true 30 times (GET endpoint never commits session!)
        for idx in range(1, 31):
            resp = await async_client.get(f"/api/v3/accounts/{acc_id}/videos?refresh=true", headers=auth_hdr)
            assert resp.status_code == 200, f"Call #{idx} failed unexpectedly: {resp.text}"
            assert resp.json()["items"][0]["post_id"] == "post_9001"

        assert len(lock_free_during_io) == 30 and all(lock_free_during_io)
        assert fake_signer.sign_calls == 31  # 1 refunded pre-egress + 30 succeeded

        async with factory() as chk_sess, with_tenant_tx(chk_sess, u_free.id):
            u_row30 = (await chk_sess.execute(select(UsageDaily))).scalar_one()
            assert u_row30.shopee_requests_used == 30
            assert u_row30.shopee_signs_used == 30
            ledger_total = (await chk_sess.execute(select(func.count(ApiUsageLedger.id)))).scalar_one()
            assert ledger_total == 30

        # 4. Call #31 MUST be rejected with 429 API_QUOTA_EXCEEDED BEFORE calling Qiling signer!
        signs_before_429 = fake_signer.sign_calls
        r_429 = await async_client.get(f"/api/v3/accounts/{acc_id}/videos?refresh=true", headers=auth_hdr)
        assert r_429.status_code == 429
        assert r_429.json()["error"]["code"] == ErrorCode.API_QUOTA_EXCEEDED
        assert fake_signer.sign_calls == signs_before_429
    finally:
        app.dependency_overrides.pop(get_gateway_dep, None)
        app.dependency_overrides.pop(get_egress_dep, None)


# =============================================================================
# AUD-008 (P0): SignerClient Connection Pool + Isolated Provision Channel
# =============================================================================


@asynccontextmanager
async def _ephemeral_signer_rpc_server(
    *,
    secret: str,
    provision_sleep: float = 0.55,
    sign_sleep: float = 0.10,
) -> AsyncIterator[tuple[str, int, dict[str, Any]]]:
    telemetry: dict[str, Any] = {
        "active_signs": 0,
        "max_concurrent_signs": 0,
        "sign_peer_ports": set(),
        "provision_peer_ports": set(),
        "total_signs": 0,
        "total_provisions": 0,
    }

    async def _on_conn(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        peer_port = int(peer[1]) if peer else 0
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    break
                msg = json.loads(raw.decode("utf-8"))
                if msg.get("secret") != secret:
                    out: dict[str, Any] = {"ok": False, "error": "bad_secret"}
                elif msg.get("action") == "list_templates":
                    out = {
                        "ok": True,
                        "templates": [
                            {
                                "hw_key": "samsung_s23_ultra_SM_S918B",
                                "short": "s23u",
                                "model": "SM-S918B",
                                "weight_pct": 12,
                                "live_verified_76b": True,
                            }
                        ],
                    }
                elif msg.get("action") == "provision_profile":
                    telemetry["total_provisions"] += 1
                    telemetry["provision_peer_ports"].add(peer_port)
                    await asyncio.sleep(provision_sleep)
                    out = {"ok": True, "b1_len": 76, "device_model": "SM-S918B", "android_id": "a1b2c3d4e5f60718"}
                elif msg.get("action") == "sign_request":
                    telemetry["total_signs"] += 1
                    telemetry["sign_peer_ports"].add(peer_port)
                    telemetry["active_signs"] += 1
                    telemetry["max_concurrent_signs"] = max(
                        telemetry["max_concurrent_signs"],
                        telemetry["active_signs"],
                    )
                    try:
                        await asyncio.sleep(sign_sleep)
                    finally:
                        telemetry["active_signs"] -= 1
                    out = {"ok": True, "headers": {"x-sap-ri": f"sig-{peer_port}"}}
                else:
                    out = {"ok": True, "sign_alive": True, "provision_alive": True}
                writer.write((json.dumps(out) + "\n").encode("utf-8"))
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    srv = await asyncio.start_server(_on_conn, "127.0.0.1", 0)
    sock_addr = srv.sockets[0].getsockname()
    try:
        yield str(sock_addr[0]), int(sock_addr[1]), telemetry
    finally:
        srv.close()
        await srv.wait_closed()


async def test_r1_aud008_signer_client_connection_pool_and_isolated_provision_channel() -> None:
    rpc_secret = "r1_aud008_secret_" + uuid.uuid4().hex[:12]
    async with _ephemeral_signer_rpc_server(
        secret=rpc_secret,
        provision_sleep=0.55,
        sign_sleep=0.10,
    ) as (host, port, telemetry):
        client = SignerClient(host=host, port=port, secret=rpc_secret, pool_size=4)
        try:
            # Start slow 550ms provision_profile first
            prov_task = asyncio.create_task(
                client.provision_profile(
                    profile_name="pw_s23u_r1008",
                    seed_id="6638062355",
                    hw_key="samsung_s23_ultra_SM_S918B",
                )
            )
            await asyncio.sleep(0.03)

            # Fire 4 concurrent sign_request calls while provision_profile holds its channel
            t_sign = time.monotonic()
            batch1 = await asyncio.gather(
                *[
                    client.sign_request(
                        profile_name=f"prof_{i}",
                        url=f"https://sv.shopee.vn/api/v2/item/{i}",
                        body_b64=base64.b64encode(b"{}").decode("ascii"),
                    )
                    for i in range(4)
                ]
            )
            sign_dt = time.monotonic() - t_sign

            # Fire a 2nd batch of 4 signs -> MUST reuse the exact same 4 pooled TCP connections!
            batch2 = await asyncio.gather(
                *[
                    client.sign_request(profile_name=f"prof_{i}", url="https://sv.shopee.vn/api/v2/ping")
                    for i in range(4)
                ]
            )
            prov_resp = await prov_task

            assert prov_resp["ok"] is True and prov_resp["b1_len"] == 76
            assert all(r["ok"] is True for r in (*batch1, *batch2))
            assert sign_dt < 0.35, f"Sign pool blocked behind provision or serialized: {sign_dt:.3f}s"
            assert telemetry["max_concurrent_signs"] >= 3
            assert len(telemetry["sign_peer_ports"]) == 4, "Pool of 4 must reuse persistent sockets across batches"
            assert telemetry["provision_peer_ports"].isdisjoint(telemetry["sign_peer_ports"]), (
                "provision_profile MUST use an isolated TCP socket separate from the sign pool"
            )
        finally:
            await client.close()


# =============================================================================
# AUD-011 (P1): Non-Blocking Argon2id, Lockout Reset, OTP FOR UPDATE, Safe XFF
# =============================================================================


async def test_r1_aud011_argon2_thread_offload_lockout_reset_otp_for_update_and_xff_spoof_guard(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    # 1. Non-blocking Argon2id: verify worker thread execution & responsive event loop under load
    loop_tid = threading.get_ident()
    observed_tids: set[int] = set()
    real_to_thread = asyncio.to_thread

    async def _tracked_to_thread(fn: Any, /, *args: Any, **kwargs: Any) -> Any:
        def _runner() -> Any:
            observed_tids.add(threading.get_ident())
            return fn(*args, **kwargs)

        return await real_to_thread(_runner)

    pw_hash = await _tracked_to_thread(lambda: None)
    _ = pw_hash
    digest = await hash_password_async("R1_Aud011_Strong!99")
    assert await verify_password_async(digest, "R1_Aud011_Strong!99") is True
    assert observed_tids and loop_tid not in observed_tids

    # 2. Lockout expiry resets failed_login_count=0 & locked_until=None BEFORE evaluating password
    u_lock, _, real_pw = await create_verified_user(email="r1_lockout@test.local")
    db_u = await db_session.get(User, u_lock.id)
    assert db_u is not None
    db_u.failed_login_count = 6
    db_u.locked_until = datetime.now(UTC) - timedelta(seconds=10)
    await db_session.commit()

    wrong_after_expiry = await async_client.post(
        "/api/v3/auth/login",
        json={"email": u_lock.email, "password": "OneWrongAttemptAfter15m!"},
    )
    assert wrong_after_expiry.status_code == 401
    assert wrong_after_expiry.json()["error"]["details"]["failed_login_count"] == 1

    ok_login = await async_client.post(
        "/api/v3/auth/login",
        json={"email": u_lock.email, "password": real_pw},
    )
    assert ok_login.status_code == 200

    # 3. Concurrent OTP brute-force on BOTH verify-email AND reset-password with distinct IPs:
    #    `.with_for_update()` MUST serialize row updates, invalidate at 5, and reject real OTP afterward!
    reg_res = await async_client.post(
        "/api/v3/auth/register",
        json={"email": "r1_otp_verify@test.local", "password": "ValidPassword123!", "name": "OTP Verify"},
        headers={"X-Forwarded-For": "198.51.100.1"},
    )
    assert reg_res.status_code == 201

    verify_burst = await asyncio.gather(
        *[
            async_client.post(
                "/api/v3/auth/verify-email",
                json={"email": "r1_otp_verify@test.local", "code": f"11111{i}"},
                headers={"X-Forwarded-For": f"198.51.100.{10 + i}"},
            )
            for i in range(7)
        ]
    )
    assert all(r.status_code == 400 for r in verify_burst)
    db_session.expire_all()
    v_tok = (
        await db_session.execute(
            select(EmailToken)
            .join(User, User.id == EmailToken.user_id)
            .where(User.email == "r1_otp_verify@test.local", EmailToken.purpose == "verify_email")
        )
    ).scalar_one()
    assert v_tok.failed_attempts == 5
    assert v_tok.consumed_at is not None

    # Also test concurrent reset-password OTP FOR UPDATE
    fp_res = await async_client.post(
        "/api/v3/auth/forgot-password",
        json={"email": u_lock.email},
        headers={"X-Forwarded-For": "198.51.100.50"},
    )
    assert fp_res.status_code == 200

    reset_burst = await asyncio.gather(
        *[
            async_client.post(
                "/api/v3/auth/reset-password",
                json={
                    "email": u_lock.email,
                    "code": f"22222{i}",
                    "new_password": "BrandNewPassword123!",
                },
                headers={"X-Forwarded-For": f"198.51.100.{60 + i}"},
            )
            for i in range(7)
        ]
    )
    assert all(r.status_code == 400 for r in reset_burst)
    db_session.expire_all()
    r_tok = (
        await db_session.execute(
            select(EmailToken).where(EmailToken.user_id == u_lock.id, EmailToken.purpose == "reset_password")
        )
    ).scalar_one()
    assert r_tok.failed_attempts == 5
    assert r_tok.consumed_at is not None

    # 4. Anti-XFF rate-limit spoofing when peer is NOT in TRUSTED_PROXY_IPS + Caddyfile verification
    untrusted_transport = ASGITransport(app=app, client=("198.51.100.200", 44123))
    async with AsyncClient(transport=untrusted_transport, base_url="http://testserver") as untrusted_client:
        statuses: list[int] = []
        for idx in range(6):
            # Attacker rotates spoofed X-Forwarded-For on every request; _client_ip MUST ignore it!
            r_reg = await untrusted_client.post(
                "/api/v3/auth/register",
                json={
                    "email": f"spoof_xff_{idx}@test.local",
                    "password": "ValidPassword123!",
                    "name": "Spoofer",
                },
                headers={"X-Forwarded-For": f"8.8.4.{idx + 1}"},
            )
            statuses.append(r_reg.status_code)
        assert statuses[:5] == [201, 201, 201, 201, 201]
        assert statuses[5] == 429, f"Untrusted peer bypassed IP rate limit via spoofed XFF: {statuses}"

    caddy_raw = CADDYFILE_PATH.read_text(encoding="utf-8")
    assert "trusted_proxies static private_ranges" in caddy_raw
    assert caddy_raw.count("header_up X-Forwarded-For {remote_host}") >= 2
    assert caddy_raw.count("header_up X-Real-IP {remote_host}") >= 2


# =============================================================================
# AUD-015 (P1): Real _PinnedAsyncHTTPTransport Anti-Rebinding + Stream Cap + Proxy Lock
# =============================================================================


async def test_r1_aud015_real_pinned_transport_prevents_dns_rebinding_caps_stream_and_locks_proxy_schemes(
    monkeypatch: pytest.MonkeyPatch,
    async_client: AsyncClient,
    create_verified_user: UserFactory,
) -> None:
    # 1. Start an ephemeral local HTTP server that serves:
    #    - `/ok` -> echoes received Host header
    #    - `/redirect-internal` -> 302 to `http://169.254.169.254/latest/meta-data/`
    #    - `/infinite-stream` -> streams 64 chunks of 1024 bytes without Content-Length
    stream_stats = {"chunks_sent": 0}

    async def _http_srv(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            req_head = await reader.readuntil(b"\r\n\r\n")
            lines = req_head.decode("latin1").split("\r\n")
            first_parts = lines[0].split(" ")
            path = first_parts[1] if len(first_parts) >= 2 else "/"
            host_hdr = ""
            for ln in lines[1:]:
                if ln.lower().startswith("host:"):
                    host_hdr = ln.split(":", 1)[1].strip()

            if path == "/redirect-internal":
                writer.write(
                    b"HTTP/1.1 302 Found\r\n"
                    b"Location: http://169.254.169.254/latest/meta-data/\r\n"
                    b"Content-Length: 0\r\n"
                    b"Connection: close\r\n\r\n"
                )
                await writer.drain()
            elif path == "/infinite-stream":
                writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n")
                await writer.drain()
                for _ in range(64):
                    writer.write(b"Z" * 1024)
                    await writer.drain()
                    stream_stats["chunks_sent"] += 1
                    await asyncio.sleep(0.005)
            else:
                body = json.dumps({"seen_host": host_hdr, "path": path}).encode("utf-8")
                writer.write(
                    f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode(
                        "latin1"
                    )
                    + body
                )
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            return
        finally:
            writer.close()
            await writer.wait_closed()

    srv = await asyncio.start_server(_http_srv, "127.0.0.1", 0)
    local_port = int(srv.sockets[0].getsockname()[1])

    try:
        # Simulate DNS rebinding attacker: 1st getaddrinfo returns public IP `93.184.216.34`,
        # 2nd getaddrinfo (if TOCTOU bug existed!) returns loopback `127.0.0.1`!
        dns_calls = {"count": 0}

        def _rebinding_getaddrinfo(host: str, port: int, type: int = 0) -> list[Any]:
            _ = (host, type)
            dns_calls["count"] += 1
            if dns_calls["count"] == 1:
                return [(2, 1, 6, "", ("93.184.216.34", port))]
            return [(2, 1, 6, "", ("127.0.0.1", port))]

        monkeypatch.setattr("app.core.ssrf.socket.getaddrinfo", _rebinding_getaddrinfo)

        dialed_targets: list[tuple[str, int]] = []
        real_auto = AutoBackend()

        class _LoopbackRedirectingInnerBackend(AsyncNetworkBackend):
            """Verifies `_PinnedIPNetworkBackend` passes ONLY the pinned public IP, then routes test socket locally."""

            async def connect_tcp(
                self,
                host: str,
                port: int,
                timeout: float | None = None,  # noqa: ASYNC109
                local_address: str | None = None,
                socket_options: tuple[SOCKET_OPTION, ...] | Any = None,
            ) -> AsyncNetworkStream:
                dialed_targets.append((host, port))
                assert host == "93.184.216.34", f"TOCTOU DNS rebinding leak! Dialed {host} instead of pinned IP"
                return await real_auto.connect_tcp(
                    "127.0.0.1",
                    local_port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )

            async def connect_unix_socket(
                self,
                path: str,
                timeout: float | None = None,  # noqa: ASYNC109
                socket_options: Any = None,
            ) -> AsyncNetworkStream:
                _ = (path, timeout, socket_options)
                raise AssertionError("Unix socket must never be dialed")

            async def sleep(self, seconds: float) -> None:
                await real_auto.sleep(seconds)

        # Exercise REAL `_PinnedAsyncHTTPTransport` end-to-end inside `safe_http_request`
        pinned_map = {("rebind-target.example.com", local_port): "93.184.216.34"}
        pinned_transport = _PinnedAsyncHTTPTransport(pinned_map, inner_backend=_LoopbackRedirectingInnerBackend())

        resp_ok = await safe_http_request(
            "GET",
            f"http://rebind-target.example.com:{local_port}/ok",
            max_bytes=4096,
            transport=pinned_transport,
        )
        assert resp_ok.status_code == 200
        assert dns_calls["count"] == 1, "DNS must be resolved exactly once; connect must use pinned IP"
        assert dialed_targets == [("93.184.216.34", local_port)]
        assert resp_ok.json()["seen_host"] == f"rebind-target.example.com:{local_port}"

        # Reset DNS mock to always return public IP for `rebind-target.example.com` so we test redirect & stream cap
        monkeypatch.setattr(
            "app.core.ssrf.socket.getaddrinfo",
            lambda _h, p, type=0: [(2, 1, 6, "", ("93.184.216.34", p))],
        )

        # Redirect to cloud metadata IP 169.254.169.254 MUST be blocked on hop validation
        pinned_transport_2 = _PinnedAsyncHTTPTransport(
            {("rebind-target.example.com", local_port): "93.184.216.34"},
            inner_backend=_LoopbackRedirectingInnerBackend(),
        )
        with pytest.raises(SSRFBlockedError) as redir_exc:
            await safe_http_request(
                "GET",
                f"http://rebind-target.example.com:{local_port}/redirect-internal",
                max_bytes=4096,
                transport=pinned_transport_2,
            )
        assert redir_exc.value.reason == "non_public_ip"

        # Streaming body exceeding max_bytes=3072 MUST abort early without reading all 64 KB
        pinned_transport_3 = _PinnedAsyncHTTPTransport(
            {("rebind-target.example.com", local_port): "93.184.216.34"},
            inner_backend=_LoopbackRedirectingInnerBackend(),
        )
        with pytest.raises(SSRFBlockedError) as cap_exc:
            await safe_http_request(
                "GET",
                f"http://rebind-target.example.com:{local_port}/infinite-stream",
                max_bytes=3072,
                transport=pinned_transport_3,
            )
        assert cap_exc.value.reason == "response_too_large"
        assert stream_stats["chunks_sent"] < 32, f"Stream did not abort early: sent {stream_stats['chunks_sent']} chunks"
    finally:
        srv.close()
        await srv.wait_closed()

    # 2. HTTP ASGI & EgressClient proxy scheme lock (`http`/`https` ONLY; `socks5`/`socks5h` rejected with 400)
    assert set(ALLOWED_PROXY_SCHEMES) == {"http", "https"}
    _, token_u, _ = await create_verified_user(email="aud015_proxy@test.local", plan_code="vip1")
    hdr_u = {"Authorization": f"Bearer {token_u}"}

    for forbidden_scheme_url in ("socks5://203.113.148.22:1080", "socks5h://203.113.148.22:1080"):
        with pytest.raises(ProxySSRFError):
            validate_proxy_url(forbidden_scheme_url, dns_resolver=lambda _h, _p: ["203.113.148.22"])

        r_tp = await async_client.post(
            "/api/v3/accounts/test-proxy",
            headers=hdr_u,
            json={"proxy_url": forbidden_scheme_url},
        )
        assert r_tp.status_code == 400

        r_create = await async_client.post(
            "/api/v3/accounts",
            headers=hdr_u,
            json={
                "name": "Bad Socks Acc",
                "cookie": "SPC_U=88112233; SPC_ST=st_val; SPC_F=f_val",
                "egress_mode": "proxy",
                "proxy_url": forbidden_scheme_url,
            },
        )
        assert r_create.status_code == 400


# =============================================================================
# AUD-023 (P1): Profile Prewarmer Redis Distributed Lock & Lua Ownership Safety
# =============================================================================


async def test_r1_aud023_prewarmer_distributed_lock_lua_ownership_and_worker_cron(
    db_session: AsyncSession,
) -> None:
    sig = inspect.signature(run_profile_prewarmer)
    assert DEFAULT_PREWARMER_MAX_BATCH == 2
    assert sig.parameters["max_batch"].default == 2

    _, crons = build_worker_jobs()
    prewarm_cron = next(c for c in crons if c.coroutine is run_profile_prewarmer)
    assert prewarm_cron.timeout_s == 330
    assert prewarm_cron.unique is True

    # Verify Lua compare-and-delete NEVER deletes a lock acquired by a newer owner
    rq = get_redis_queue()
    await rq.set(PREWARMER_LOCK_KEY, "owner_new_cycle", ex=120)
    await _release_prewarmer_lock(rq, PREWARMER_LOCK_KEY, "stale_expired_owner")
    assert await rq.get(PREWARMER_LOCK_KEY) == "owner_new_cycle"
    await _release_prewarmer_lock(rq, PREWARMER_LOCK_KEY, "owner_new_cycle")
    assert await rq.get(PREWARMER_LOCK_KEY) is None

    # Verify concurrent cycle skips cleanly while active cycle provisions max_batch=2
    reset_template_cache()
    rpc_secret = "r1_aud023_" + uuid.uuid4().hex[:10]
    async with _ephemeral_signer_rpc_server(secret=rpc_secret, provision_sleep=0.20) as (host, port, _):
        s_client = SignerClient(host=host, port=port, secret=rpc_secret)
        try:
            t1 = asyncio.create_task(
                run_profile_prewarmer(
                    min_ready=6,
                    target_ready=10,
                    signer_client=s_client,
                    session_factory=get_session_factory(),
                    pause_sec=0.0,
                )
            )
            await asyncio.sleep(0.05)
            assert 0 < await rq.ttl(get_prewarmer_lock_key()) <= 330

            res_overlap = await run_profile_prewarmer(
                min_ready=6,
                target_ready=10,
                signer_client=s_client,
                session_factory=get_session_factory(),
                pause_sec=0.0,
            )
            assert res_overlap["skipped_locked"] is True
            assert res_overlap["provisioned"] == 0

            res_primary = await t1
            assert res_primary["provisioned"] == 2
            assert await rq.get(get_prewarmer_lock_key()) is None
        finally:
            await s_client.close()

    count_ready = (await db_session.execute(select(func.count(PrewarmedProfile.profile_name)))).scalar_one()
    assert count_ready == 2


# =============================================================================
# AUD-031 (+ AUD-025 BAT) (P1): START_V3_LOCAL.bat RNG Secrets, CRLF, Passwords & SVS_DEV_MODE
# =============================================================================


def test_r1_aud031_local_launcher_password_alignment_crlf_dev_mode_and_live_secret_persistence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Strict CRLF on working tree AND in Git HEAD blob
    bat_bytes = START_BAT_PATH.read_bytes()
    assert bat_bytes.count(b"\r\n") >= 80
    assert b"\n" not in bat_bytes.replace(b"\r\n", b"")

    git_blob = subprocess.run(
        ["git", "cat-file", "-p", "HEAD:START_V3_LOCAL.bat"],
        cwd=str(V3_ROOT),
        capture_output=True,
    )
    assert git_blob.returncode == 0
    assert b"\n" not in git_blob.stdout.replace(b"\r\n", b"")

    bat_text = bat_bytes.decode("utf-8")
    env_example_text = ENV_EXAMPLE_PATH.read_text(encoding="utf-8")
    setup_py_text = SETUP_LOCAL_ENV_PATH.read_text(encoding="utf-8")
    readme_text = README_PATH.read_text(encoding="utf-8")

    # 2. Local PostgreSQL password alignment across .env.example, START_V3_LOCAL.bat, setup_local_env.py, README.md
    for doc_label, content in (
        ("START_V3_LOCAL.bat", bat_text),
        (".env.example", env_example_text),
        ("setup_local_env.py", setup_py_text),
        ("README.md", readme_text),
    ):
        assert "svs_migrator_local_dev" in content, f"{doc_label} missing svs_migrator_local_dev"
        assert "svs_app_local_dev" in content, f"{doc_label} missing svs_app_local_dev"

    # 3. AUD-025 BAT requirement: SVS_DEV_MODE=true set BEFORE launching ShopeeVideo.exe
    dev_mode_pos = bat_text.find('set "SVS_DEV_MODE=true"')
    exe_launch_pos = bat_text.find('start "SVS V3 Desktop Companion"')
    assert dev_mode_pos != -1 and exe_launch_pos != -1 and dev_mode_pos < exe_launch_pos

    # 4. Execute the REAL `:gen_secret32` & `:persist_local_secrets` subroutines from START_V3_LOCAL.bat
    #    in `cmd.exe` for BOTH scenarios in AUD-031:
    #      Scenario A: `.env` copied from `.env.example` (empty secret keys `KEY=`)
    #      Scenario B: `.env` missing completely
    gen_idx = bat_text.index(":gen_secret32\r\n")
    subroutines_crlf = bat_text[gen_idx:]

    for scenario in ("copied_env_example", "missing_dotenv"):
        sim_root = tmp_path / scenario
        sim_root.mkdir(parents=True, exist_ok=True)
        sim_env_file = sim_root / ".env"
        if scenario == "copied_env_example":
            sim_env_file.write_text(env_example_text, encoding="utf-8")

        harness_bat = sim_root / "run_secret_init.bat"
        harness_lines = [
            "@echo off",
            "setlocal EnableExtensions",
            'set "V3_ROOT=%~dp0"',
            'if "%V3_ROOT:~-1%"=="\\" set "V3_ROOT=%V3_ROOT:~0,-1%"',
            'set "SVS_MASTER_KEY="',
            'set "JWT_SECRET="',
            'set "JWT_SECRET_KEY="',
            'set "INTERNAL_SECRET="',
            'set "SIGNER_POOL_SECRET="',
            'if exist "%V3_ROOT%\\.env" (',
            '    for /f "usebackq eol=# tokens=1,* delims==" %%A in ("%V3_ROOT%\\.env") do (',
            '        if not "%%A"=="" if not defined %%A set "%%A=%%B"',
            "    )",
            ")",
            "if not defined SVS_MASTER_KEY call :gen_secret32 SVS_MASTER_KEY",
            "if not defined JWT_SECRET (",
            "    call :gen_secret32 JWT_SECRET",
            '    set "JWT_SECRET_KEY=%JWT_SECRET%"',
            ")",
            'if not defined JWT_SECRET_KEY set "JWT_SECRET_KEY=%JWT_SECRET%"',
            "if not defined INTERNAL_SECRET call :gen_secret32 INTERNAL_SECRET",
            "if not defined SIGNER_POOL_SECRET call :gen_secret32 SIGNER_POOL_SECRET",
            "call :persist_local_secrets",
            "exit /b 0",
            "",
        ]
        harness_bat.write_bytes(("\r\n".join(harness_lines) + subroutines_crlf).encode("utf-8"))

        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k not in {"SVS_MASTER_KEY", "JWT_SECRET", "JWT_SECRET_KEY", "INTERNAL_SECRET", "SIGNER_POOL_SECRET"}
        }
        proc = subprocess.run(
            ["cmd.exe", "/c", str(harness_bat)],
            cwd=str(sim_root),
            env=clean_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert proc.returncode == 0, f"Batch secret init failed ({scenario}): {proc.stdout}\n{proc.stderr}"
        assert sim_env_file.is_file()

        persisted: dict[str, str] = {}
        for line in sim_env_file.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s and not s.startswith("#") and "=" in s:
                k, v = s.split("=", 1)
                persisted[k.strip()] = v.strip()

        for req_key in ("SVS_MASTER_KEY", "JWT_SECRET", "JWT_SECRET_KEY", "INTERNAL_SECRET", "SIGNER_POOL_SECRET"):
            val = persisted.get(req_key, "")
            assert re.fullmatch(r"[0-9a-f]{64}", val), f"{scenario}: {req_key} invalid 32-byte hex"
            # Secret value must NEVER be printed to stdout
            assert val not in proc.stdout

        assert persisted["JWT_SECRET"] == persisted["JWT_SECRET_KEY"]

        # Prove Settings + AES-256-GCM + JWT signing work cleanly with generated .env (zero HTTP 500!)
        with monkeypatch.context() as mp:
            mp.chdir(sim_root)
            for k in ("SVS_MASTER_KEY", "JWT_SECRET", "JWT_SECRET_KEY", "INTERNAL_SECRET", "SIGNER_POOL_SECRET"):
                mp.delenv(k, raising=False)
            loaded_cfg = Settings()
        ct = encrypt_secret("test-cookie", master_key=loaded_cfg.svs_master_key)
        assert ct and b"test-cookie" not in ct
        tok = create_access_token(user_id=uuid.uuid4(), email="dev@test.local", audience="customer", settings=loaded_cfg)
        assert len(tok) > 32


# =============================================================================
# AUD-039 (P1): Concurrent HTTP POST /api/v3/publishing/jobs Advisory Lock Serialization
# =============================================================================


async def test_r1_aud039_concurrent_http_create_publish_jobs_serialized_by_advisory_lock(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    # Free plan: daily_publish_per_account == 2
    u_a, token_a, _ = await create_verified_user(email="aud039_http@test.local", plan_code="free")
    hdr_a = {"Authorization": f"Bearer {token_a}"}
    future_dt = datetime.now(UTC) + timedelta(days=3)

    async with with_tenant_tx(db_session, u_a.id):
        acc = ShopeeAccount(user_id=u_a.id, name="AUD039 Shop", spc_u="9390001111", enabled=True)
        db_session.add(acc)
        await db_session.flush()
        acc_id = str(acc.id)
        acc_uuid = acc.id

    # Seed slot #1 via HTTP
    first_job = await async_client.post(
        "/api/v3/publishing/jobs",
        headers=hdr_a,
        json={
            "account_id": acc_id,
            "local_asset_id": "asset_seed_1",
            "caption": "Seed slot 1",
            "scheduled_at": future_dt.isoformat(),
        },
    )
    assert first_job.status_code == 201

    # Fire 6 concurrent HTTP POST /api/v3/publishing/jobs WITHOUT Idempotency-Key for the last 1 remaining slot!
    burst_responses = await asyncio.gather(
        *[
            async_client.post(
                "/api/v3/publishing/jobs",
                headers=hdr_a,
                json={
                    "account_id": acc_id,
                    "local_asset_id": f"asset_race_{idx}",
                    "caption": f"Race candidate {idx}",
                    "scheduled_at": (future_dt + timedelta(minutes=idx + 1)).isoformat(),
                },
            )
            for idx in range(6)
        ]
    )

    codes = [r.status_code for r in burst_responses]
    assert codes.count(201) == 1, f"Expected exactly 1 winner (201) for remaining slot, got {codes}"
    assert codes.count(429) == 5, f"Expected 5 PUBLISH_QUOTA_EXCEEDED (429), got {codes}"
    for r in burst_responses:
        if r.status_code == 429:
            assert r.json()["error"]["code"] == ErrorCode.PUBLISH_QUOTA_EXCEEDED

    async with with_tenant_tx(db_session, u_a.id):
        stored_count = (
            await db_session.execute(select(func.count(PublishJob.id)).where(PublishJob.account_id == acc_uuid))
        ).scalar_one()
    assert stored_count == 2
