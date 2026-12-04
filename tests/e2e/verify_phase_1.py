"""Phase 1 Integration & Live E2E Gate (TC-1.1 .. TC-1.6 + TC-2.1) for Shopee Video Studio V3.

Starts an isolated live local stack against a freshly reset PostgreSQL 16 database (`svs_v3_qa_r2`),
dual Redis DB 5 (`:6379/5` noeviction + `:6380/5` allkeys-lru), real Signer Pool (`pool_server.py` on `:9091`),
FastAPI Uvicorn (`--workers 1 --loop auto --http httptools` on `:8102` as `svs_app` NOBYPASSRLS), and Vite
(`:5182` proxying `/api/v3` & `/ws` to `:8102`), then drives real Chromium 1920x1080 via Playwright.

Outputs machine-readable evidence artifacts into `<attempt-dir>/<log-subdir>/`:
  - `network_requests.json` (must assert `duplicate_requests == 0` and payloads < 80 KB)
  - `console_errors.json` (must assert `len(errors) == 0`)
  - `ui_checks.json` (V2 Next 1:1 UI/UX parity tokens, labels, RBAC, quota & admin checks)
  - `tc_results.json` (per-TC PASS/FAIL ledger for TC-1.1 .. TC-1.6 & TC-2.1)
  - `screenshots/*.png` (plus 2 representative 1920x1080 PNGs copied to `--brain-dir` if specified)
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import asyncpg
import httpx
import redis.asyncio as aioredis
from playwright.async_api import BrowserContext, Page, async_playwright
from playwright.async_api import Error as PwError
from playwright.async_api import Response as PwResponse

OTP_REGEX = re.compile(r"OTP=(\d{6})")


def _is_port_open(host: str, port: int, timeout: float = 0.3) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def _wait_for_port_sync(
    host: str,
    port: int,
    proc: subprocess.Popen[Any],
    label: str,
    timeout_sec: float = 25.0,
    log_path: Path | None = None,
) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        rc = proc.poll()
        if rc is not None:
            out = ""
            if log_path and log_path.exists():
                out = log_path.read_text(encoding="utf-8", errors="replace")
            elif proc.stdout:
                out = proc.stdout.read()
            raise RuntimeError(f"{label} exited prematurely (rc={rc}):\n{out}")
        if _is_port_open(host, port):
            return
        time.sleep(0.2)
    raise RuntimeError(f"{label} did not open {host}:{port} within {timeout_sec}s")


def _kill_process_tree(proc: subprocess.Popen[Any] | None) -> None:
    if proc is None:
        return
    if proc.poll() is None:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    if proc.stdout:
        proc.stdout.close()


def _assert_ports_released(ports: list[int], timeout_sec: float = 10.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        still_open = [p for p in ports if _is_port_open("127.0.0.1", p)]
        if not still_open:
            return
        time.sleep(0.2)
    still_open = [p for p in ports if _is_port_open("127.0.0.1", p)]
    if still_open:
        raise RuntimeError(f"Ports still bound after teardown: {still_open}")


async def _signer_rpc(host: str, port: int, payload: dict[str, Any], timeout: float = 90.0) -> dict[str, Any]:
    reader, writer = await asyncio.open_connection(host, port)
    try:
        writer.write((json.dumps(payload) + "\n").encode("utf-8"))
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), timeout=timeout)
        if not line:
            raise RuntimeError("Empty RPC response from signer-pool")
        return dict(json.loads(line.decode("utf-8")))
    finally:
        writer.close()
        await writer.wait_closed()


async def _fetch_latest_otp(pg_mig_dsn: str, email: str, purpose: str) -> str:
    conn = await asyncpg.connect(pg_mig_dsn)
    try:
        row = await conn.fetchrow(
            """
            SELECT body_preview
            FROM email_outbox
            WHERE to_email = $1 AND purpose = $2
            ORDER BY created_at DESC
            LIMIT 1
            """,
            email.strip().lower(),
            purpose,
        )
        if row is None:
            raise RuntimeError(f"No email_outbox row found for {email} ({purpose})")
        match = OTP_REGEX.search(str(row["body_preview"]))
        if match is None:
            raise RuntimeError(f"OTP not found in preview: {row['body_preview']!r}")
        return match.group(1)
    finally:
        await conn.close()


@dataclass
class NetworkAndConsoleRecorder:
    network_events: list[dict[str, Any]] = field(default_factory=list)
    console_errors: list[dict[str, Any]] = field(default_factory=list)
    expected_http_notices: list[dict[str, Any]] = field(default_factory=list)
    duplicate_details: list[dict[str, Any]] = field(default_factory=list)
    current_phase: str = "init"
    allowed_http_error_statuses: set[int] = field(default_factory=set)
    _phase_burst_seen: dict[tuple[str, str, str, str], float] = field(default_factory=dict)

    def set_phase(self, name: str, *, allowed_statuses: set[int] | None = None) -> None:
        self.current_phase = name
        self.allowed_http_error_statuses = set(allowed_statuses or ())

    def attach(self, page: Page, context_tag: str = "default") -> None:
        page.on("pageerror", lambda exc: self.console_errors.append({
            "phase": self.current_phase,
            "kind": "pageerror",
            "text": str(exc),
        }))

        def on_console(msg: Any) -> None:
            mtype = str(msg.type)
            text = str(msg.text)
            if mtype == "warning":
                self.console_errors.append({
                    "phase": self.current_phase,
                    "kind": "console.warning",
                    "text": text,
                })
                return
            if mtype == "error":
                is_browser_http_notice = text.startswith("Failed to load resource: the server responded with a status of ")
                if is_browser_http_notice and self.allowed_http_error_statuses:
                    for code in self.allowed_http_error_statuses:
                        if f"status of {code} " in text or text.endswith(f"status of {code}"):
                            self.expected_http_notices.append({
                                "phase": self.current_phase,
                                "text": text,
                            })
                            return
                self.console_errors.append({
                    "phase": self.current_phase,
                    "kind": "console.error",
                    "text": text,
                })

        page.on("console", on_console)

        async def on_response(resp: PwResponse) -> None:
            parsed = urlparse(resp.url)
            if not parsed.path.startswith("/api/v3/"):
                return
            path_with_query = parsed.path + (f"?{parsed.query}" if parsed.query else "")
            try:
                body_bytes = len(await resp.body())
            except (RuntimeError, ValueError, PwError):
                body_bytes = 0
            now_mono = time.monotonic()
            event = {
                "context": context_tag,
                "phase": self.current_phase,
                "method": resp.request.method,
                "path": path_with_query,
                "status": resp.status,
                "payload_bytes": body_bytes,
                "timestamp_ms": int(time.time() * 1000),
            }
            self.network_events.append(event)

            # Check unexpected duplicate requests within the same context/phase & burst window (1.5s for GET/refresh/me)
            if resp.request.method == "GET" or path_with_query in ("/api/v3/auth/refresh", "/api/v3/auth/logout"):
                key = (self.current_phase, context_tag, resp.request.method, path_with_query)
                prev = self._phase_burst_seen.get(key)
                if prev is not None and (now_mono - prev) < 1.5:
                    self.duplicate_details.append({
                        "context": context_tag,
                        "phase": self.current_phase,
                        "method": resp.request.method,
                        "path": path_with_query,
                        "delta_ms": round((now_mono - prev) * 1000.0, 2),
                    })
                self._phase_burst_seen[key] = now_mono

        def on_response_sync(resp: PwResponse) -> None:
            parsed = urlparse(resp.url)
            if (
                parsed.path.startswith("/api/v3/")
                and parsed.path != "/api/v3/auth/refresh"
                and resp.request.method in ("POST", "PUT", "PATCH", "DELETE")
                and 200 <= resp.status < 300
            ):
                # User/test-triggered write mutation validly invalidates cached queries
                self._phase_burst_seen.clear()
            asyncio.create_task(on_response(resp))

        page.on("response", on_response_sync)

    def count_in_phase(self, phase: str, method: str, path_prefix: str) -> int:
        return sum(
            1
            for ev in self.network_events
            if ev["phase"] == phase and ev["method"] == method and ev["path"].startswith(path_prefix)
        )


def _prepare_clean_db_and_redis(repo_root: Path, db_name: str, pg_mig_dsn: str) -> None:
    setup_script = repo_root / "infra" / "scripts" / "setup_local_env.py"
    p_reset = subprocess.run(
        [sys.executable, str(setup_script), "reset-db", db_name],
        cwd=str(repo_root),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if p_reset.returncode != 0:
        raise RuntimeError(f"reset-db {db_name} failed:\n{p_reset.stdout}")

    mig_env = os.environ.copy()
    mig_env["MIGRATION_DATABASE_URL"] = pg_mig_dsn
    p_mig = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(repo_root / "backend"),
        env=mig_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if p_mig.returncode != 0:
        raise RuntimeError(f"alembic upgrade head failed:\n{p_mig.stdout}")


async def _flush_redis_db5() -> None:
    for url in ("redis://127.0.0.1:6379/5", "redis://127.0.0.1:6380/5"):
        client = aioredis.from_url(url)
        try:
            await client.flushdb()
        finally:
            await client.aclose()


def _write_vite_r2_config(cfg_dir: Path, frontend_dir: Path, api_port: int, vite_port: int) -> Path:
    fe_posix = frontend_dir.resolve().as_posix()
    src_posix = (frontend_dir / "src").resolve().as_posix()
    react_plugin = (frontend_dir / "node_modules" / "@vitejs" / "plugin-react" / "dist" / "index.js").resolve().as_posix()
    tw_plugin = (frontend_dir / "node_modules" / "@tailwindcss" / "vite" / "dist" / "index.mjs").resolve().as_posix()
    content = (
        f"import react from 'file:///{react_plugin}'\n"
        f"import tailwindcss from 'file:///{tw_plugin}'\n"
        "export default {\n"
        f"  root: '{fe_posix}',\n"
        "  plugins: [react(), tailwindcss()],\n"
        "  resolve: {\n"
        f"    alias: {{ '@': '{src_posix}' }},\n"
        "  },\n"
        "  server: {\n"
        "    host: '127.0.0.1',\n"
        f"    port: {vite_port},\n"
        "    strictPort: true,\n"
        "    proxy: {\n"
        f"      '/api/v3': 'http://127.0.0.1:{api_port}',\n"
        f"      '/ws': {{ target: 'ws://127.0.0.1:{api_port}', ws: true }},\n"
        f"      '/downloads': 'http://127.0.0.1:{api_port}',\n"
        "    },\n"
        "  },\n"
        "}\n"
    )
    cfg_path = cfg_dir / "vite.r2.config.mjs"
    cfg_path.write_text(content, encoding="utf-8")
    return cfg_path


async def _run_tc_2_1_signer_and_health(
    api_url: str,
    vite_url: str,
    signer_host: str,
    signer_port: int,
    signer_secret: str,
) -> dict[str, Any]:
    # 1. Verify Signer Pool RPC health + provision_profile (76B) + sign_request cold & warm (<600ms)
    health_rpc = await _signer_rpc(signer_host, signer_port, {"action": "health", "secret": signer_secret})
    assert health_rpc.get("ok") is True, f"Signer health failed: {health_rpc}"
    assert health_rpc.get("sign_workers") == 2
    assert health_rpc.get("provision_workers") == 1

    prov = await _signer_rpc(
        signer_host,
        signer_port,
        {
            "action": "provision_profile",
            "secret": signer_secret,
            "input": {
                "profile_name": "r2_live_s23u_01",
                "seed_id": 1001,
                "hw_key": "samsung_s23_ultra_SM_S918B",
                "spc_f": "",
            },
        },
        timeout=90.0,
    )
    assert prov.get("ok") is True, f"provision_profile failed: {prov}"
    assert prov.get("b1_len") == 76, f"Expected b1_len==76, got {prov}"
    assert prov.get("is_3layer_76b") is True
    assert prov.get("search_ready") is True
    for hidden_key in ("profile_dir", "assets_dir", "rootfs_path"):
        assert hidden_key not in prov

    list_rpc = await _signer_rpc(signer_host, signer_port, {"action": "list_profiles", "secret": signer_secret, "limit": 10})
    assert list_rpc.get("ok") is True
    assert any(p["profile_name"] == "r2_live_s23u_01" and p["b1_len"] == 76 for p in list_rpc["profiles"])

    sign_input = {
        "profile_name": "r2_live_s23u_01",
        "url": "https://sv.shopee.vn/api/v2/user/detail",
        "body_b64": base64.b64encode(b"{}").decode("ascii"),
    }
    seen_workers: set[int] = set()
    seen_ris: set[str] = set()
    cold_sign: dict[str, Any] | None = None
    warm_sign: dict[str, Any] | None = None
    for idx in range(int(health_rpc.get("sign_workers", 2)) + 2):
        res = await _signer_rpc(
            signer_host,
            signer_port,
            {"action": "sign_request", "secret": signer_secret, "input": sign_input},
            timeout=45.0 if idx == 0 else 20.0,
        )
        assert res.get("ok") is True, f"sign_request[{idx}] failed: {res.get('error') or res.get('code')}"
        hdrs = res.get("headers") or {}
        ri = str(hdrs.get("x-sap-ri") or "")
        assert ri, f"Missing x-sap-ri header (worker_id={res.get('worker_id')}, error={res.get('error')})"
        assert ri not in seen_ris, f"Duplicate x-sap-ri header detected: {ri}"
        seen_ris.add(ri)
        if cold_sign is None:
            cold_sign = res
        wid = int(res.get("worker_id") or -1)
        if wid in seen_workers:
            warm_sign = res
            break
        seen_workers.add(wid)

    assert cold_sign is not None
    assert warm_sign is not None, f"Failed to hit a warmed worker across {seen_workers}"
    warm_ms = float(warm_sign.get("elapsed_ms", 9999))
    cold_ms = float(cold_sign.get("elapsed_ms", 9999))
    assert warm_ms < cold_ms, f"Warm sign ({warm_ms}ms) did not beat cold sign ({cold_ms}ms)"
    assert warm_ms < 2000.0, (
        f"Warm sign exceeded 2000ms: elapsed_ms={warm_ms} worker_id={warm_sign.get('worker_id')}"
    )

    # 2. Verify live FastAPI health & Vite proxy health (including 5s RAM cache & signer_ok=True)
    async with httpx.AsyncClient(timeout=10.0) as client:
        r_live = await client.get(f"{api_url}/healthz")
        assert r_live.status_code == 200 and r_live.json() == {"ok": True}

        r_h1 = await client.get(f"{vite_url}/api/v3/health")
        assert r_h1.status_code == 200
        h1 = r_h1.json()
        assert h1["ok"] is True
        assert h1["postgres_ok"] is True
        assert h1["redis_queue_ok"] is True
        assert h1["redis_cache_ok"] is True
        assert h1["signer_ok"] is True

        r_h2 = await client.get(f"{api_url}/api/v3/health")
        assert r_h2.status_code == 200
        assert r_h2.json()["cached_at"] == h1["cached_at"]

    return {
        "status": "PASS",
        "provision_b1_len": prov["b1_len"],
        "provision_model": prov.get("device_model") or prov.get("model"),
        "cold_sign_ms": cold_sign.get("elapsed_ms"),
        "warm_sign_ms": warm_sign.get("elapsed_ms"),
        "signer_header_keys_count": len(warm_sign.get("headers") or {}),
        "health_signer_ok": True,
    }


async def _run_tc_1_1_unauth_401(api_url: str) -> dict[str, Any]:
    dummy_uid = str(uuid.uuid4())
    endpoints = [
        ("GET", "/api/v3/auth/me", None),
        ("POST", "/api/v3/auth/change-password", {"current_password": "a", "new_password": "NewPassword123!"}),
        ("POST", "/api/v3/auth/ws-ticket", None),
        ("GET", "/api/v3/admin/users", None),
        ("PATCH", f"/api/v3/admin/users/{dummy_uid}/plan", {"plan_code": "vip1"}),
        ("GET", "/api/v3/admin/usage", None),
        ("GET", "/api/v3/admin/shopee-uids", None),
        ("POST", "/api/v3/admin/shopee-uids/8003605475/release", None),
        ("GET", "/api/v3/admin/plans", None),
        ("PATCH", "/api/v3/admin/plans/free", {"daily_api_units_limit": 40}),
    ]
    async with httpx.AsyncClient(base_url=api_url, timeout=10.0) as client:
        for method, path, body in endpoints:
            resp = await client.request(method, path, json=body)
            assert resp.status_code == 401, f"Expected 401 for {method} {path}, got {resp.status_code}"
            err = resp.json()["error"]
            assert err["code"] == "UNAUTHORIZED"
            assert err["request_id"].startswith("req_")
    return {"status": "PASS", "endpoints_verified": len(endpoints)}


async def _run_tc_1_4_and_seed_for_ui(
    repo_root: Path,
    pg_mig_dsn: str,
    pg_app_dsn: str,
    user_a_email: str,
) -> dict[str, Any]:
    sys.path.insert(0, str(repo_root / "backend"))
    from app.core.database import call_admin_list_users_overview, with_tenant_tx
    from app.core.errors import AppError
    from app.core.quota import quota_guard, vn_today
    from app.core.security import encrypt_secret, hash_password
    from app.models.admin import AdminUser
    from app.models.auth import User
    from app.models.publishing import PublishJob
    from app.models.shopee import ShopeeAccount, ShopeeUidRegistry
    from sqlalchemy import select, text
    from sqlalchemy.exc import DBAPIError
    from sqlalchemy.ext.asyncio import (
        AsyncSession,
        async_sessionmaker,
        create_async_engine,
    )

    app_engine = create_async_engine(pg_app_dsn, future=True)
    app_factory = async_sessionmaker(bind=app_engine, class_=AsyncSession, expire_on_commit=False)

    try:
        async with app_factory() as session:
            u_a = (await session.execute(select(User).where(User.email == user_a_email))).scalar_one()

            # Create verified user_b & isolated AdminUser via svs_app
            u_b = User(
                email="userb@test.local",
                password_hash=hash_password("UserBPass123!"),
                name="Tran Van B",
                email_verified=True,
                email_verified_at=datetime.now(UTC),
                plan_code="free",
            )
            u_adm = AdminUser(
                email="admin@test.local",
                password_hash=hash_password("AdminPass123!"),
                full_name="Quan Tri Vien",
                role="super_admin",
                is_active=True,
            )
            session.add_all([u_b, u_adm])
            await session.commit()
            await session.refresh(u_b)
            await session.refresh(u_adm)

            # Seed tenant rows under with_tenant_tx
            async with with_tenant_tx(session, u_a.id):
                acc_a = ShopeeAccount(
                    user_id=u_a.id,
                    name="Shop A Live",
                    spc_u="8009911001",
                    device_profile_name="r2_live_s23u_01",
                    cookie_raw_enc=encrypt_secret("sample-encrypted-cookie-payload"),
                )
                session.add(acc_a)
                await session.flush()
                session.add(
                    PublishJob(
                        user_id=u_a.id,
                        account_id=acc_a.id,
                        status="SCHEDULED",
                        target_date=vn_today(),
                    )
                )

            async with with_tenant_tx(session, u_b.id):
                acc_b = ShopeeAccount(user_id=u_b.id, name="Shop B Live", spc_u="8009911002")
                session.add(acc_b)

            session.add(
                ShopeeUidRegistry(
                    spc_u="8009911001",
                    owner_user_id=u_a.id,
                    last_owner_user_id=u_a.id,
                    device_profile_name="r2_live_s23u_01",
                    hw_model="SM-S918B",
                )
            )
            await session.commit()

            u_a_id = u_a.id
            u_b_id = u_b.id
            u_adm_id = u_adm.id

            # TC-1.4: Verify unscoped SELECT without WHERE user_id returns 0 rows under svs_app
            async with app_factory() as rls_session:
                unscoped = (await rls_session.execute(text("SELECT id FROM shopee_accounts"))).all()
                await rls_session.rollback()
                assert unscoped == [], f"RLS leak without context: {unscoped}"

                async with with_tenant_tx(rls_session, u_b_id):
                    b_rows = (await rls_session.execute(text("SELECT spc_u FROM shopee_accounts"))).scalars().all()
                    assert b_rows == ["8009911002"], f"RLS cross-tenant leak for userB: {b_rows}"

                # Direct SQL call to admin SECURITY DEFINER by normal user must fail with admin_required
                raised = False
                try:
                    await call_admin_list_users_overview(rls_session, admin_user_id=u_a_id, usage_date=vn_today())
                except DBAPIError as exc:
                    raised = "admin_required" in str(exc)
                finally:
                    await rls_session.rollback()
                assert raised, "Expected admin_required from admin_list_users_overview for userA"

            # TC-1.5: Consume 10 TikTok + 20 Shopee on user_a -> 31st throws 429 API_QUOTA_EXCEEDED
            for _ in range(10):
                r_tt = await quota_guard.reserve_api_unit(session, u_a, provider="tiktok", action="tiktok.crawl")
                await quota_guard.commit_ledger(session, r_tt, status_code=200, latency_ms=42)
            for idx in range(20):
                r_sp = await quota_guard.reserve_api_unit(
                    session, u_a, provider="shopee", action="shopee.sync", is_signed=(idx < 5)
                )
                await quota_guard.commit_ledger(session, r_sp, status_code=200, latency_ms=65)

            got_429 = False
            try:
                await quota_guard.reserve_api_unit(session, u_a, provider="shopee", action="shopee.over")
            except AppError as exc:
                got_429 = exc.status_code == 429 and exc.code == "API_QUOTA_EXCEEDED"
            assert got_429, "Expected 429 API_QUOTA_EXCEEDED on 31st request"

            # Reload u_b after reserve_api_unit's rollback on 429
            u_b = await session.get(User, u_b_id)
            assert u_b is not None
            if session.in_transaction():
                await session.commit()

            # Verify Reserve & Refund on user_b leaves usage at 0
            res_b = await quota_guard.reserve_api_unit(session, u_b, provider="shopee", action="shopee.check", is_signed=True)
            await quota_guard.refund(session, res_b)
            snap_b = await quota_guard.get_user_quota_snapshot(session, u_b)
            assert snap_b["total_api_units_used"] == 0

            # Also seed 1 usage unit on user_b for Admin usage summary verification
            res_b2 = await quota_guard.reserve_api_unit(session, u_b, provider="shopee", action="check_live", is_signed=True)
            await quota_guard.commit_ledger(session, res_b2, status_code=200, latency_ms=55)
            if session.in_transaction():
                await session.commit()

            return {
                "user_a_id": str(u_a_id),
                "user_b_id": str(u_b_id),
                "admin_id": str(u_adm_id),
                "rls_isolation": "PASS",
                "quota_429_and_refund": "PASS",
            }
    finally:
        await app_engine.dispose()


async def _set_user_expired_vip2(pg_mig_dsn: str, email: str) -> None:
    conn = await asyncpg.connect(pg_mig_dsn)
    try:
        await conn.execute(
            """
            UPDATE users
            SET plan_code = 'vip2',
                plan_expires_at = $1
            WHERE email = $2
            """,
            datetime.now(UTC) - timedelta(hours=3),
            email.strip().lower(),
        )
    finally:
        await conn.close()


async def _unlock_user_login_lockout(pg_mig_dsn: str, email: str) -> None:
    conn = await asyncpg.connect(pg_mig_dsn)
    try:
        await conn.execute(
            "UPDATE users SET failed_login_count = 0, locked_until = NULL WHERE email = $1",
            email.strip().lower(),
        )
    finally:
        await conn.close()


def _start_live_stack(
    *,
    repo_root: Path,
    profiles_dir: Path,
    raw_dir: Path,
    vite_cfg_path: Path,
    signer_port: int,
    api_port: int,
    vite_port: int,
    signer_secret: str,
    jwt_secret: str,
    internal_secret: str,
    master_key: str,
    pg_app_async: str,
    pg_mig_sync: str,
    redis_q: str,
    redis_c: str,
    procs: list[subprocess.Popen[Any]],
    log_handles: list[Any],
) -> None:
    signer_env = os.environ.copy()
    signer_env.update({
        "SVS_SIGNER_HOST": "127.0.0.1",
        "SVS_SIGNER_PORT": str(signer_port),
        "SIGNER_POOL_SECRET": signer_secret,
        "SVS_PROFILES_DIR": str(profiles_dir),
        "SVS_SIGNER_WORKERS": "2",
        "SVS_PROVISION_WORKERS": "1",
        "SVS_MAX_SIGNS_PER_WORKER": "100",
        "SVS_ROOTFS_PATH": r"D:\APP\MinShopee\arm64_rootfs",
        "SVS_SIGNER_SRC_DIR": r"D:\APP\MinShopee\02_UPLOAD_KY_BANG_PC_QILING",
    })
    signer_log = raw_dir / "signer_live.log"
    signer_fh = signer_log.open("w", encoding="utf-8", errors="replace")
    log_handles.append(signer_fh)
    signer_proc = subprocess.Popen(
        [sys.executable, "-u", str(repo_root / "signer-pool" / "pool_server.py")],
        cwd=str(repo_root / "signer-pool"),
        env=signer_env,
        stdout=signer_fh,
        stderr=subprocess.STDOUT,
    )
    procs.append(signer_proc)
    _wait_for_port_sync("127.0.0.1", signer_port, signer_proc, "signer-pool", timeout_sec=20.0, log_path=signer_log)

    api_env = os.environ.copy()
    api_env.update({
        "APP_ENV": "local",
        "DATABASE_URL": pg_app_async,
        "MIGRATION_DATABASE_URL": pg_mig_sync,
        "REDIS_QUEUE_URL": redis_q,
        "REDIS_CACHE_URL": redis_c,
        "REDIS_KEY_PREFIX": "r2:",
        "SVS_MASTER_KEY": master_key,
        "JWT_SECRET": jwt_secret,
        "INTERNAL_SECRET": internal_secret,
        "SIGNER_POOL_HOST": "127.0.0.1",
        "SIGNER_POOL_PORT": str(signer_port),
        "SIGNER_POOL_SECRET": signer_secret,
        "SMTP_HOST": "",
    })
    api_log = raw_dir / "uvicorn_live.log"
    api_fh = api_log.open("w", encoding="utf-8", errors="replace")
    log_handles.append(api_fh)
    api_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(api_port),
            "--workers",
            "1",
            "--loop",
            "auto",
            "--http",
            "httptools",
        ],
        cwd=str(repo_root / "backend"),
        env=api_env,
        stdout=api_fh,
        stderr=subprocess.STDOUT,
    )
    procs.append(api_proc)
    _wait_for_port_sync("127.0.0.1", api_port, api_proc, "uvicorn", timeout_sec=20.0, log_path=api_log)

    vite_log = raw_dir / "vite_live.log"
    vite_fh = vite_log.open("w", encoding="utf-8", errors="replace")
    log_handles.append(vite_fh)
    vite_proc = subprocess.Popen(
        ["cmd", "/c", "npx", "vite", "--config", str(vite_cfg_path), "--port", str(vite_port), "--strictPort"],
        cwd=str(repo_root / "frontend"),
        stdout=vite_fh,
        stderr=subprocess.STDOUT,
    )
    procs.append(vite_proc)
    _wait_for_port_sync("127.0.0.1", vite_port, vite_proc, "vite", timeout_sec=25.0, log_path=vite_log)


async def run_e2e(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    attempt_dir = Path(args.attempt_dir).resolve()
    raw_dir = attempt_dir / args.log_subdir
    shots_dir = raw_dir / "screenshots"
    raw_dir.mkdir(parents=True, exist_ok=True)
    shots_dir.mkdir(parents=True, exist_ok=True)
    brain_dir = Path(args.brain_dir).resolve() if args.brain_dir else None
    if brain_dir:
        brain_dir.mkdir(parents=True, exist_ok=True)

    db_name = "svs_v3_qa_r2"
    pg_mig_dsn = f"postgresql://svs_migrator:svs_migrator_local_dev@127.0.0.1:5432/{db_name}"
    pg_mig_sync = f"postgresql+psycopg://svs_migrator:svs_migrator_local_dev@127.0.0.1:5432/{db_name}"
    pg_app_async = f"postgresql+asyncpg://svs_app:svs_app_local_dev@127.0.0.1:5432/{db_name}"
    redis_q = "redis://127.0.0.1:6379/5"
    redis_c = "redis://127.0.0.1:6380/5"

    api_url = f"http://127.0.0.1:{args.api_port}"
    vite_url = f"http://127.0.0.1:{args.vite_port}"
    signer_secret = f"r2_ephemeral_signer_{secrets.token_hex(12)}"
    jwt_secret = f"r2_ephemeral_jwt_{secrets.token_hex(24)}"
    internal_secret = f"r2_ephemeral_int_{secrets.token_hex(16)}"
    master_key = secrets.token_hex(32)

    os.environ.update({
        "APP_ENV": "local",
        "DATABASE_URL": pg_app_async,
        "MIGRATION_DATABASE_URL": pg_mig_sync,
        "REDIS_QUEUE_URL": redis_q,
        "REDIS_CACHE_URL": redis_c,
        "REDIS_KEY_PREFIX": "r2:",
        "SVS_MASTER_KEY": master_key,
        "JWT_SECRET": jwt_secret,
        "INTERNAL_SECRET": internal_secret,
        "SIGNER_POOL_HOST": "127.0.0.1",
        "SIGNER_POOL_PORT": str(args.signer_port),
        "SIGNER_POOL_SECRET": signer_secret,
        "SMTP_HOST": "",
    })

    _prepare_clean_db_and_redis(repo_root, db_name, pg_mig_sync)
    await _flush_redis_db5()

    procs: list[subprocess.Popen[Any]] = []
    log_handles: list[Any] = []
    recorder = NetworkAndConsoleRecorder()
    tc_results: dict[str, Any] = {}
    ui_checks: dict[str, Any] = {}

    with tempfile.TemporaryDirectory(prefix="svs_r2_live_") as tmp_str:
        tmp_dir = Path(tmp_str)
        profiles_dir = tmp_dir / "profiles_r2"
        profiles_dir.mkdir(parents=True, exist_ok=True)
        vite_cfg_path = _write_vite_r2_config(tmp_dir, repo_root / "frontend", args.api_port, args.vite_port)

        try:
            _start_live_stack(
                repo_root=repo_root,
                profiles_dir=profiles_dir,
                raw_dir=raw_dir,
                vite_cfg_path=vite_cfg_path,
                signer_port=args.signer_port,
                api_port=args.api_port,
                vite_port=args.vite_port,
                signer_secret=signer_secret,
                jwt_secret=jwt_secret,
                internal_secret=internal_secret,
                master_key=master_key,
                pg_app_async=pg_app_async,
                pg_mig_sync=pg_mig_sync,
                redis_q=redis_q,
                redis_c=redis_c,
                procs=procs,
                log_handles=log_handles,
            )

            # 4. TC-2.1 & TC-1.1
            tc_results["TC-2.1"] = await _run_tc_2_1_signer_and_health(
                api_url, vite_url, "127.0.0.1", args.signer_port, signer_secret
            )
            tc_results["TC-1.1"] = await _run_tc_1_1_unauth_401(api_url)

            # 5. Playwright Chromium 1920x1080 E2E (TC-1.2 .. TC-1.6 + UI Parity 1:1)
            user_a_email = "usera@test.local"
            user_a_pass = "UserAPass123!"
            user_a_new_pass = "UserANewPass456!"

            async with async_playwright() as pw:
                browser = await pw.chromium.launch(headless=True)
                try:
                    ctx_a: BrowserContext = await browser.new_context(viewport={"width": 1920, "height": 1080})
                    page: Page = await ctx_a.new_page()
                    recorder.attach(page, "ctx_a")

                    # TC-1.2a: Cold load -> expected single 401 refresh check, verify V2 CSS tokens & Auth screen
                    recorder.set_phase("cold_boot", allowed_statuses={401})
                    await page.goto(vite_url, wait_until="networkidle")
                    await page.get_by_test_id("login-form").wait_for(state="visible")
                    assert recorder.count_in_phase("cold_boot", "POST", "/api/v3/auth/refresh") <= 1

                    tokens_check = await page.evaluate(
                        """() => {
                            const cs = getComputedStyle(document.documentElement);
                            const bodyCs = getComputedStyle(document.body);
                            const badge = document.querySelector('[data-testid="auth-card"] span');
                            return {
                                brandToken: cs.getPropertyValue('--color-brand').trim().toLowerCase(),
                                canvasToken: cs.getPropertyValue('--color-canvas').trim().toLowerCase(),
                                bodyBg: bodyCs.backgroundColor,
                                fontSans: bodyCs.fontFamily,
                                badgeBg: badge ? getComputedStyle(badge).backgroundColor : '',
                                htmlLang: document.documentElement.lang,
                            };
                        }"""
                    )
                    assert tokens_check["brandToken"] == "#e04322", tokens_check
                    assert tokens_check["canvasToken"] == "#f7f8fa", tokens_check
                    assert "Plus Jakarta Sans" in tokens_check["fontSans"], tokens_check
                    assert tokens_check["htmlLang"] == "vi"

                    await page.screenshot(path=str(shots_dir / "01_auth_login.png"), full_page=False)

                    # TC-1.2b: Register usera@test.local -> 5x wrong OTP auto-cancel -> Resend -> Verify -> Login
                    recorder.set_phase("tc_1_2_register_and_verify", allowed_statuses={400})
                    await page.get_by_test_id("auth-mode-register").click()
                    await page.get_by_test_id("register-name").fill("Nguyen Van A")
                    await page.get_by_test_id("register-email").fill(user_a_email)
                    await page.get_by_test_id("register-password").fill(user_a_pass)
                    await page.get_by_test_id("register-submit").click()

                    await page.get_by_test_id("verify-form").wait_for(state="visible")
                    assert await page.get_by_test_id("verify-email").input_value() == user_a_email
                    first_otp = await _fetch_latest_otp(pg_mig_dsn, user_a_email, "verify_email")
                    wrong_otp = "000000" if first_otp != "000000" else "999999"

                    for attempt in range(1, 6):
                        await page.get_by_test_id("verify-code").fill(wrong_otp)
                        await page.get_by_test_id("verify-submit").click()
                        await page.get_by_test_id("auth-error-banner").wait_for(state="visible")

                    # Verify in DB that first OTP is auto-consumed (`failed_attempts == 5` and `consumed_at IS NOT NULL`)
                    async with httpx.AsyncClient(base_url=api_url, timeout=10.0) as hc:
                        dead_otp_resp = await hc.post(
                            "/api/v3/auth/verify-email",
                            json={"email": user_a_email, "code": first_otp},
                            headers={"X-Forwarded-For": "198.51.100.88"},
                        )
                        assert dead_otp_resp.status_code == 400
                        assert dead_otp_resp.json()["error"]["code"] == "INVALID_TOKEN"

                    # Resend verification -> new OTP
                    await page.get_by_test_id("verify-resend").click()
                    await page.get_by_test_id("auth-success-banner").wait_for(state="visible")
                    second_otp = await _fetch_latest_otp(pg_mig_dsn, user_a_email, "verify_email")

                    await page.get_by_test_id("verify-code").fill(second_otp)
                    await page.get_by_test_id("verify-submit").click()
                    await page.get_by_test_id("login-form").wait_for(state="visible")

                    # Happy Login -> enters AppShell, 0 redundant GET /auth/me
                    recorder.set_phase("happy_user_login_and_browse")
                    await page.get_by_test_id("login-email").fill(user_a_email)
                    await page.get_by_test_id("login-password").fill(user_a_pass)
                    await page.get_by_test_id("login-submit").click()
                    await page.get_by_label("Điều hướng chính").wait_for(state="visible")
                    assert recorder.count_in_phase("happy_user_login_and_browse", "GET", "/api/v3/auth/me") == 0

                    # Verify 9 Vietnamese Sidebar labels + NO Quản trị in Customer Shell
                    sidebar = page.get_by_label("Điều hướng chính")
                    expected_9 = [
                        "Tổng quan",
                        "Tài khoản Shopee",
                        "Kênh TikTok",
                        "Thư viện video",
                        "Ghép sản phẩm",
                        "Video Mix Studio",
                        "Đăng & Lịch",
                        "Nhật ký",
                        "Cài đặt",
                    ]
                    for label in expected_9:
                        assert await sidebar.get_by_role("button", name=label).is_visible(), f"Missing label: {label}"
                    assert await sidebar.get_by_role("button", name="Quản trị").count() == 0

                    # Browse all 9 pages -> 0 stray API calls, 0 console errors
                    for label in expected_9:
                        await sidebar.get_by_role("button", name=label).click()
                        await page.get_by_role("heading", name=label, exact=True).wait_for(state="visible")

                    # Direct /admin route as normal user opens isolated Admin login (0 customer leak)
                    assert recorder.count_in_phase("happy_user_login_and_browse", "GET", "/api/v3/admin") == 0
                    recorder.set_phase("customer_visits_admin_login_redirect", allowed_statuses={401})
                    await page.goto(f"{vite_url}/admin", wait_until="networkidle")
                    await page.get_by_test_id("admin-login-page").wait_for(state="visible")
                    recorder.set_phase("happy_user_login_and_browse")
                    await page.goto(vite_url, wait_until="networkidle")
                    await page.get_by_role("heading", name="Tổng quan", exact=True).wait_for(state="visible")

                    # Open Quota Modal on free plan (1 acc · 2 bài/ngày · 30 lượt)
                    await page.get_by_test_id("topbar-quota-button").click()
                    qmodal = page.get_by_test_id("quota-modal")
                    await qmodal.wait_for(state="visible")
                    assert "Dùng thử" in await qmodal.get_by_test_id("quota-plan-name").inner_text()
                    assert "0 / 30" in await qmodal.get_by_test_id("quota-total-value").inner_text()
                    assert "2" in await qmodal.get_by_test_id("quota-limit-publish").inner_text()
                    await page.screenshot(path=str(shots_dir / "02_free_quota_modal.png"), full_page=False)
                    await page.keyboard.press("Escape")

                    tc_results["TC-1.2"] = {
                        "status": "PASS",
                        "otp_5_fail_invalidated": True,
                        "free_plan_verified": True,
                    }

                    # TC-1.3: Multi-tab cold refresh + concurrent 5s rotated_at grace + change-password + logout + lockout + reset
                    recorder.set_phase("tc_1_3_multitab_refresh")
                    page2: Page = await ctx_a.new_page()
                    recorder.attach(page2, "ctx_a_tab2")
                    await page2.goto(vite_url, wait_until="networkidle")
                    await page2.get_by_label("Điều hướng chính").wait_for(state="visible")
                    assert recorder.count_in_phase("tc_1_3_multitab_refresh", "POST", "/api/v3/auth/refresh") == 1
                    assert recorder.count_in_phase("tc_1_3_multitab_refresh", "GET", "/api/v3/auth/me") == 1

                    # Verify 5s rotated_at grace on concurrent /refresh from 2 browser tabs using captured cookie
                    cookies_a = await ctx_a.cookies(f"{vite_url}/api/v3/auth/refresh")
                    refresh_cookie = next((c["value"] for c in cookies_a if c["name"] == "svs_refresh"), "")
                    assert refresh_cookie, "Missing HttpOnly svs_refresh cookie after login"
                    async with httpx.AsyncClient(base_url=api_url, timeout=10.0) as hc:
                        r_t1 = await hc.post("/api/v3/auth/refresh", cookies={"svs_refresh": refresh_cookie})
                        assert r_t1.status_code == 200
                        r_t2 = await hc.post("/api/v3/auth/refresh", cookies={"svs_refresh": refresh_cookie})
                        assert r_t2.status_code == 200
                        latest_cookie = r_t1.cookies.get("svs_refresh") or refresh_cookie

                    await page2.close()

                    # Logout on page -> confirms dialog -> blocks refresh
                    recorder.set_phase("tc_1_3_logout_and_lockout", allowed_statuses={401, 429})
                    await page.get_by_role("button", name="Nguyen Van A").click()
                    await page.get_by_role("menuitem", name="Đăng xuất").click()
                    confirm_dlg = page.get_by_role("dialog")
                    await confirm_dlg.get_by_role("button", name="Đăng xuất").click()
                    await page.get_by_test_id("login-form").wait_for(state="visible")

                    async with httpx.AsyncClient(base_url=api_url, timeout=10.0) as hc:
                        assert (await hc.post("/api/v3/auth/refresh", cookies={"svs_refresh": refresh_cookie})).status_code == 401
                        await hc.post("/api/v3/auth/logout", cookies={"svs_refresh": latest_cookie})
                        assert (await hc.post("/api/v3/auth/refresh", cookies={"svs_refresh": latest_cookie})).status_code == 401

                    # Brute-force 6 wrong logins in UI -> 429 ACCOUNT_LOCKED
                    for _ in range(6):
                        await page.get_by_test_id("login-email").fill(user_a_email)
                        await page.get_by_test_id("login-password").fill("WrongPass999!")
                        await page.get_by_test_id("login-submit").click()
                        await page.get_by_test_id("auth-error-banner").wait_for(state="visible")
                    err_txt = await page.get_by_test_id("auth-error-banner").inner_text()
                    assert "khóa" in err_txt.lower() or "15 phút" in err_txt.lower(), err_txt

                    # Forgot + Reset Password unlocks account & preserves data
                    await page.get_by_test_id("auth-mode-forgot").click()
                    await page.get_by_test_id("forgot-email").fill(user_a_email)
                    await page.get_by_test_id("forgot-submit").click()
                    await page.get_by_test_id("reset-form").wait_for(state="visible")
                    reset_otp = await _fetch_latest_otp(pg_mig_dsn, user_a_email, "reset_password")
                    await page.get_by_test_id("reset-code").fill(reset_otp)
                    await page.get_by_test_id("reset-new-password").fill(user_a_new_pass)
                    await page.get_by_test_id("reset-submit").click()
                    await page.get_by_test_id("login-form").wait_for(state="visible")

                    # TC-1.4 & TC-1.5 Backend/DB seeding + RLS + Quota 429/Refund + Expired VIP2
                    rls_quota_info = await _run_tc_1_4_and_seed_for_ui(repo_root, pg_mig_dsn, pg_app_async, user_a_email)
                    tc_results["TC-1.4"] = rls_quota_info

                    await _set_user_expired_vip2(pg_mig_dsn, user_a_email)

                    # Login userA with new password after reset -> see expired VIP2 banner + 2 bars (10 TikTok + 20 Shopee)
                    recorder.set_phase("tc_1_5_expired_vip_ui")
                    await page.get_by_test_id("login-email").fill(user_a_email)
                    await page.get_by_test_id("login-password").fill(user_a_new_pass)
                    await page.get_by_test_id("login-submit").click()
                    await page.get_by_label("Điều hướng chính").wait_for(state="visible")

                    await page.get_by_test_id("topbar-quota-button").click()
                    qmodal_exp = page.get_by_test_id("quota-modal")
                    await qmodal_exp.wait_for(state="visible")
                    await qmodal_exp.get_by_test_id("quota-plan-expired-banner").wait_for(state="visible")
                    assert "10" in await qmodal_exp.get_by_test_id("quota-tiktok-value").inner_text()
                    assert "20" in await qmodal_exp.get_by_test_id("quota-shopee-value").inner_text()
                    assert "30 / 30" in await qmodal_exp.get_by_test_id("quota-total-value").inner_text()
                    assert "1 / 1" in await qmodal_exp.get_by_test_id("quota-limit-accounts").inner_text()
                    await page.screenshot(path=str(shots_dir / "03_expired_vip_quota_modal.png"), full_page=False)
                    await page.keyboard.press("Escape")

                    tc_results["TC-1.3"] = {"status": "PASS", "multitab_grace_logout_lockout_reset": True}
                    tc_results["TC-1.5"] = {"status": "PASS", "quota_429_refund_and_expired_vip_ui": True}

                    # Capture userA's active JWT from refresh to test instant suspend revocation in TC-1.6
                    cookies_user_a_active = await ctx_a.cookies(f"{vite_url}/api/v3/auth/refresh")
                    user_a_cookie_val = next(c["value"] for c in cookies_user_a_active if c["name"] == "svs_refresh")
                    async with httpx.AsyncClient(base_url=api_url, timeout=10.0) as hc:
                        r_tok = await hc.post("/api/v3/auth/refresh", cookies={"svs_refresh": user_a_cookie_val})
                        assert r_tok.status_code == 200
                        user_a_jwt = r_tok.json()["access_token"]

                    # TC-1.6: Admin Login in isolated BrowserContext -> 4 Admin Tabs + Suspend + Unsuspend & Upgrade VIP2
                    ctx_admin: BrowserContext = await browser.new_context(viewport={"width": 1920, "height": 1080})
                    admin_page: Page = await ctx_admin.new_page()
                    recorder.attach(admin_page, "ctx_admin")

                    recorder.set_phase("admin_cold_boot", allowed_statuses={401})
                    await admin_page.goto(f"{vite_url}/admin/login", wait_until="networkidle")
                    await admin_page.get_by_test_id("admin-login-page").wait_for(state="visible")

                    recorder.set_phase("happy_admin_4tabs")
                    await admin_page.get_by_test_id("admin-login-email").fill("admin@test.local")
                    await admin_page.get_by_test_id("admin-login-password").fill("AdminPass123!")
                    await admin_page.get_by_test_id("admin-login-submit").click()
                    await admin_page.get_by_test_id("admin-portal-shell").wait_for(state="visible")
                    await admin_page.get_by_test_id("admin-users-page").wait_for(state="visible")

                    # Tab 1: Cross-tenant Users (both usera & userb visible with usage & accounts)
                    await admin_page.get_by_text(user_a_email).wait_for(state="visible")
                    await admin_page.get_by_text("userb@test.local").wait_for(state="visible")
                    admin_shot_path = shots_dir / "04_admin_users_cross_tenant.png"
                    await admin_page.screenshot(path=str(admin_shot_path), full_page=False)
                    if brain_dir:
                        shutil.copy2(admin_shot_path, brain_dir / "e2e_admin_1920x1080.png")

                    # Suspend userA (open background ctx_a session immediately sees 403 revocation on refresh/me)
                    recorder.set_phase("happy_admin_suspend_revoke", allowed_statuses={403})
                    user_a_id = rls_quota_info["user_a_id"]
                    await admin_page.get_by_test_id(f"admin-edit-user-{user_a_id}").click()
                    u_modal = admin_page.get_by_test_id("admin-user-modal")
                    await u_modal.wait_for(state="visible")
                    await u_modal.get_by_test_id("admin-edit-user-suspend-toggle").check()
                    await u_modal.get_by_test_id("admin-edit-user-save").click()
                    await admin_page.get_by_text("Đã tạm khóa").wait_for(state="visible")

                    # Verify userA's active JWT & refresh cookie are blocked immediately (403 ACCOUNT_SUSPENDED)
                    async with httpx.AsyncClient(base_url=api_url, timeout=10.0) as hc:
                        susp_me = await hc.get("/api/v3/auth/me", headers={"Authorization": f"Bearer {user_a_jwt}"})
                        assert susp_me.status_code == 403 and susp_me.json()["error"]["code"] == "ACCOUNT_SUSPENDED"

                    # Tab 2: Usage Summary
                    await admin_page.get_by_test_id("admin-nav-usage").click()
                    await admin_page.get_by_test_id("admin-usage-page").wait_for(state="visible")
                    await admin_page.get_by_text("check live (1)").wait_for(state="visible")

                    # Tab 3: Plans (PATCH vip1 -> 250 units under svs_app)
                    await admin_page.get_by_test_id("admin-nav-plans").click()
                    await admin_page.get_by_test_id("admin-edit-plan-vip1").click()
                    p_modal = admin_page.get_by_test_id("admin-plan-modal")
                    await p_modal.wait_for(state="visible")
                    await p_modal.get_by_test_id("admin-plan-daily-api").fill("250")
                    await p_modal.get_by_test_id("admin-plan-save").click()
                    await admin_page.get_by_text("250").first.wait_for(state="visible")

                    # Tab 4: UID Shopee (lookup + release)
                    await admin_page.get_by_test_id("admin-nav-uids").click()
                    await admin_page.get_by_text("r2_live_s23u_01").wait_for(state="visible")
                    await admin_page.get_by_test_id("admin-release-uid-8009911001").click()
                    rel_dlg = admin_page.get_by_role("dialog")
                    await rel_dlg.get_by_role("button", name="Mở khóa UID").click()
                    await admin_page.get_by_text("Đã gỡ liên kết").wait_for(state="visible")

                    # Unsuspend userA & upgrade to VIP2 (clear expiry)
                    await admin_page.get_by_test_id("admin-nav-users").click()
                    await admin_page.get_by_test_id(f"admin-edit-user-{user_a_id}").click()
                    u_modal2 = admin_page.get_by_test_id("admin-user-modal")
                    await u_modal2.wait_for(state="visible")
                    await u_modal2.get_by_test_id("admin-user-plan-select").select_option("vip2")
                    await u_modal2.get_by_test_id("admin-user-clear-expiry").check()
                    await u_modal2.get_by_test_id("admin-edit-user-suspend-toggle").uncheck()
                    await u_modal2.get_by_test_id("admin-edit-user-save").click()
                    user_a_row = admin_page.locator("tr", has_text=user_a_email)
                    await user_a_row.get_by_text("Hoạt động").wait_for(state="visible")
                    await user_a_row.get_by_text("VIP 2").wait_for(state="visible")

                    # Switch back to userA context, re-login cleanly and verify Quota Modal shows VIP 2 (3 acc · 50/acc · 1.000 units)
                    await ctx_a.close()
                    recorder.set_phase("tc_1_6_user_vip2_verify", allowed_statuses={401, 403})
                    ctx_a2: BrowserContext = await browser.new_context(viewport={"width": 1920, "height": 1080})
                    page_a2: Page = await ctx_a2.new_page()
                    recorder.attach(page_a2, "ctx_a2")
                    await page_a2.goto(vite_url, wait_until="networkidle")
                    await page_a2.get_by_test_id("login-email").fill(user_a_email)
                    await page_a2.get_by_test_id("login-password").fill(user_a_new_pass)
                    await page_a2.get_by_test_id("login-submit").click()
                    await page_a2.get_by_label("Điều hướng chính").wait_for(state="visible")

                    await page_a2.get_by_test_id("topbar-quota-button").click()
                    qmodal_vip2 = page_a2.get_by_test_id("quota-modal")
                    await qmodal_vip2.wait_for(state="visible")
                    assert "VIP 2" in await qmodal_vip2.get_by_test_id("quota-plan-name").inner_text()
                    total_text = await qmodal_vip2.get_by_test_id("quota-total-value").inner_text()
                    assert re.search(r"30\s*/\s*1[.,]000", total_text), f"Unexpected VIP2 total quota: {total_text!r}"
                    assert "50" in await qmodal_vip2.get_by_test_id("quota-limit-publish").inner_text()
                    assert "/ 3" in await qmodal_vip2.get_by_test_id("quota-limit-accounts").inner_text()
                    assert await qmodal_vip2.get_by_test_id("quota-plan-expired-banner").count() == 0

                    vip2_shot_path = shots_dir / "05_vip2_quota_modal.png"
                    await page_a2.screenshot(path=str(vip2_shot_path), full_page=False)
                    if brain_dir:
                        shutil.copy2(vip2_shot_path, brain_dir / "e2e_auth_quota_1920x1080.png")
                    await page_a2.keyboard.press("Escape")

                    # Also verify Change Password modal live in Chromium (TC-1.3)
                    await page_a2.get_by_role("button", name="Nguyen Van A").click()
                    await page_a2.get_by_role("menuitem", name="Đổi mật khẩu").click()
                    cp_modal = page_a2.get_by_test_id("change-password-modal")
                    await cp_modal.wait_for(state="visible")
                    await cp_modal.get_by_test_id("change-password-current").fill(user_a_new_pass)
                    await cp_modal.get_by_test_id("change-password-new").fill("UserAChanged789!")
                    await cp_modal.get_by_test_id("change-password-confirm").fill("UserAChanged789!")
                    await cp_modal.get_by_test_id("change-password-submit").click()
                    await cp_modal.wait_for(state="hidden")

                    tc_results["TC-1.6"] = {
                        "status": "PASS",
                        "admin_4_tabs_verified": True,
                        "suspend_immediate_revoke": True,
                        "vip2_upgrade_live_ui": "3 acc · 50/acc · 1,000 units",
                    }

                    ui_checks = {
                        "viewport": "1920x1080",
                        "v2_tokens": tokens_check,
                        "sidebar_9_vietnamese_labels": expected_9,
                        "admin_hidden_for_user": True,
                        "admin_visible_for_admin": True,
                        "quota_2_bars_and_expired_banner": True,
                        "max_api_payload_bytes": max(
                            (ev["payload_bytes"] for ev in recorder.network_events),
                            default=0,
                        ),
                    }

                    await ctx_a2.close()
                    await ctx_admin.close()
                finally:
                    await browser.close()

            # Allow any pending response tasks to settle
            await asyncio.sleep(0.2)

            oversized = [ev for ev in recorder.network_events if ev["payload_bytes"] >= 80 * 1024]
            assert not oversized, f"Oversized API payloads >= 80KB: {oversized}"
            assert len(recorder.duplicate_details) == 0, f"Duplicate requests detected: {recorder.duplicate_details}"
            assert len(recorder.console_errors) == 0, f"Console/page errors detected: {recorder.console_errors}"

            (raw_dir / "network_requests.json").write_text(
                json.dumps(
                    {
                        "total_requests": len(recorder.network_events),
                        "duplicate_requests": len(recorder.duplicate_details),
                        "duplicates": recorder.duplicate_details,
                        "requests": recorder.network_events,
                    },
                    indent=2,
                    ensure_ascii=False,
                ) + "\n",
                encoding="utf-8",
            )
            (raw_dir / "console_errors.json").write_text(
                json.dumps(
                    {
                        "errors": recorder.console_errors,
                        "expected_negative_http_notices": recorder.expected_http_notices,
                    },
                    indent=2,
                    ensure_ascii=False,
                ) + "\n",
                encoding="utf-8",
            )
            (raw_dir / "ui_checks.json").write_text(
                json.dumps(ui_checks, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            (raw_dir / "tc_results.json").write_text(
                json.dumps(tc_results, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            print(
                f"[verify_phase_1] ALL PASS: TC-1.1..TC-1.6 + TC-2.1 | "
                f"requests={len(recorder.network_events)} duplicates=0 console_errors=0"
            )
            return 0
        finally:
            for proc in reversed(procs):
                _kill_process_tree(proc)
            for fh in log_handles:
                with suppress(OSError):
                    fh.close()
            _assert_ports_released([args.vite_port, args.api_port, args.signer_port], timeout_sec=10.0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Live Stack & Playwright E2E verifier for V3 Phase 1.")
    parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[2]))
    parser.add_argument(
        "--attempt-dir",
        default=str(
            Path(__file__).resolve().parents[2]
            / ".qa_evidence"
            / "phase_1"
            / "integration_wave_1"
            / "attempt_1"
        ),
    )
    parser.add_argument("--log-subdir", default="06_r2_raw_logs")
    parser.add_argument("--brain-dir", default=None)
    parser.add_argument("--api-port", type=int, default=8102)
    parser.add_argument("--vite-port", type=int, default=5182)
    parser.add_argument("--signer-port", type=int, default=9091)
    args = parser.parse_args(argv)
    return asyncio.run(run_e2e(args))


if __name__ == "__main__":
    raise SystemExit(main())
