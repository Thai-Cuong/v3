"""Phase 4, 5 & 6 Integration & Live E2E Gate (TC-4.1..4.3, TC-5.1..5.3, TC-6.1..6.3) for Shopee Video Studio V3.

Starts an isolated live local stack against a freshly reset PostgreSQL 16 database (`svs_v3_qa_r2`),
dual Redis DB 5 (`:6379/5` noeviction + `:6380/5` allkeys-lru), real Signer Pool (`pool_server.py` on `:9091`),
FastAPI Uvicorn (`--workers 1 --loop auto --http httptools` on `:8102` as `svs_app` NOBYPASSRLS),
real ARQ background worker (`app.workers.arq_settings.WorkerSettings`),
Vite (`:5182` proxying `/api/v3` & `/ws` to `:8102`), and a freshly compiled real `ShopeeVideo.exe`
running in an isolated AppData/LocalAppData sandbox on `:17890`, then drives real Chromium 1920x1080
via Playwright against:
- Real public TikTok creator channel (`@tramtramthattha`, guest-first, 0-byte VPS MP4 download + Mix Android-Clean)
- Real Shopee Search H2 (`okhttp4_h2` + Pillow Crop + `redis-cache` 0-quota hit + Max 5 lock)
- Real Shopee Publishing: EXACTLY 1 real video test WITHOUT cart (`no_cart_policy='post_without_cart'`)
  via ARQ worker -> `/internal/tunnel/dispatch` -> `video_upload/01..08`, PLUS 5-product cart `DRYRUN_OK`,
  `NO_CART_BLOCKED`, Future-Day `D+1` quota, `plan_expires_at`, `OUTCOME_UNKNOWN` + `/outcome-review`,
  stale recovery, and `.xlsx` / Google Sheets SSRF checks.

SECURITY: Never prints, logs, or writes raw cookie strings / `SPC_ST` / `SPC_EC` / `X-Local-Token`
to stdout, stderr, JSON artifacts, or screenshots.
"""

from __future__ import annotations

import argparse
import asyncio
import io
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

import httpx
import redis.asyncio as aioredis
from arq import create_pool
from arq.connections import RedisSettings
from openpyxl import Workbook, load_workbook
from playwright.async_api import BrowserContext, Page, async_playwright
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Response as PwResponse

TIKTOK_PUBLIC_HANDLES = ("tramtramthattha", "reviewcungtui", "shopee_vn")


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


def _load_live_test_credentials(env_path: Path) -> dict[str, str]:
    """Read real Shopee test credentials from disk without exposing any secret values."""
    if not env_path.is_file():
        raise FileNotFoundError(f"Missing live credentials file: {env_path}")
    parsed: dict[str, str] = {}
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip()
        val = v.strip()
        if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
            val = val[1:-1]
        parsed[key] = val
    for req_key in ("SHOPEE_COOKIE_1", "SHOPEE_COOKIE_2"):
        if not parsed.get(req_key):
            raise RuntimeError(f"Missing {req_key} in {env_path}")
    return parsed


def _extract_spc_u(cookie_str: str) -> str:
    match = re.search(r"(?:^|[;\s])SPC_U=([0-9]+)", cookie_str)
    if not match:
        raise RuntimeError("Cookie missing numeric SPC_U")
    return match.group(1)


@dataclass
class NetworkAndConsoleRecorder:
    network_events: list[dict[str, Any]] = field(default_factory=list)
    console_errors: list[dict[str, Any]] = field(default_factory=list)
    expected_http_notices: list[dict[str, Any]] = field(default_factory=list)
    duplicate_details: list[dict[str, Any]] = field(default_factory=list)
    current_phase: str = "init"
    allowed_http_error_statuses: set[int] = field(default_factory=set)
    _phase_burst_seen: dict[tuple[str, str, str], float] = field(default_factory=dict)

    def set_phase(self, name: str, *, allowed_statuses: set[int] | None = None) -> None:
        self.current_phase = name
        self.allowed_http_error_statuses = set(allowed_statuses or ())

    def attach(self, page: Page) -> None:
        page.on(
            "pageerror",
            lambda exc: self.console_errors.append(
                {"phase": self.current_phase, "kind": "pageerror", "text": str(exc)}
            ),
        )

        def on_console(msg: Any) -> None:
            mtype = str(msg.type)
            text = str(msg.text)
            loc = msg.location if hasattr(msg, "location") else {}
            loc_url = str(loc.get("url", "")) if isinstance(loc, dict) else ""
            if mtype == "warning":
                self.console_errors.append({"phase": self.current_phase, "kind": "console.warning", "text": text})
                return
            if mtype == "error":
                is_browser_http_notice = text.startswith(
                    "Failed to load resource: the server responded with a status of "
                )
                if is_browser_http_notice:
                    # External third-party CDN image failures (if any) are handled gracefully by MediaThumb onError
                    parsed_loc = urlparse(loc_url) if loc_url else None
                    is_local = parsed_loc is None or parsed_loc.hostname in (None, "", "127.0.0.1", "localhost")
                    if not is_local:
                        self.expected_http_notices.append(
                            {"phase": self.current_phase, "url": loc_url, "text": text}
                        )
                        return
                    if self.allowed_http_error_statuses:
                        for code in self.allowed_http_error_statuses:
                            if f"status of {code} " in text or text.endswith(f"status of {code}"):
                                self.expected_http_notices.append({"phase": self.current_phase, "text": text})
                                return
                self.console_errors.append(
                    {"phase": self.current_phase, "kind": "console.error", "text": text, "url": loc_url}
                )

        page.on("console", on_console)

        async def on_response(resp: PwResponse) -> None:
            parsed = urlparse(resp.url)
            if not parsed.path.startswith("/api/v3/"):
                return
            path_with_query = parsed.path + (f"?{parsed.query}" if parsed.query else "")
            try:
                body_bytes = len(await resp.body())
            except PlaywrightError:
                body_bytes = 0
            now_mono = time.monotonic()
            self.network_events.append(
                {
                    "phase": self.current_phase,
                    "method": resp.request.method,
                    "path": path_with_query,
                    "status": resp.status,
                    "payload_bytes": body_bytes,
                    "timestamp_ms": int(time.time() * 1000),
                }
            )
            if resp.request.method == "GET" or path_with_query in ("/api/v3/auth/refresh", "/api/v3/auth/logout"):
                key = (self.current_phase, resp.request.method, path_with_query)
                prev = self._phase_burst_seen.get(key)
                if prev is not None and (now_mono - prev) < 1.5:
                    self.duplicate_details.append(
                        {
                            "phase": self.current_phase,
                            "method": resp.request.method,
                            "path": path_with_query,
                            "delta_ms": round((now_mono - prev) * 1000.0, 2),
                        }
                    )
                self._phase_burst_seen[key] = now_mono

        def on_response_sync(resp: PwResponse) -> None:
            parsed = urlparse(resp.url)
            if (
                parsed.path.startswith("/api/v3/")
                and parsed.path != "/api/v3/auth/refresh"
                and resp.request.method in ("POST", "PUT", "PATCH", "DELETE")
                and 200 <= resp.status < 300
            ):
                self._phase_burst_seen.clear()
            asyncio.create_task(on_response(resp))

        page.on("response", on_response_sync)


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
    react_plugin = (
        frontend_dir / "node_modules" / "@vitejs" / "plugin-react" / "dist" / "index.js"
    ).resolve().as_posix()
    tw_plugin = (
        frontend_dir / "node_modules" / "@tailwindcss" / "vite" / "dist" / "index.mjs"
    ).resolve().as_posix()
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


def _build_desktop_exe(repo_root: Path, out_exe: Path) -> None:
    proc = subprocess.run(
        ["go", "build", "-tags", "dev", "-o", str(out_exe), "./cmd/shopeevideo"],
        cwd=str(repo_root / "desktop"),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0 or not out_exe.is_file():
        raise RuntimeError(f"go build ShopeeVideo.exe failed:\n{proc.stdout}")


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
    signer_env.update(
        {
            "SVS_SIGNER_HOST": "127.0.0.1",
            "SVS_SIGNER_PORT": str(signer_port),
            "SIGNER_POOL_SECRET": signer_secret,
            "SVS_PROFILES_DIR": str(profiles_dir),
            "SVS_SIGNER_WORKERS": "2",
            "SVS_PROVISION_WORKERS": "1",
            "SVS_MAX_SIGNS_PER_WORKER": "100",
            "SVS_ROOTFS_PATH": r"D:\APP\MinShopee\arm64_rootfs",
            "SVS_SIGNER_SRC_DIR": r"D:\APP\MinShopee\02_UPLOAD_KY_BANG_PC_QILING",
        }
    )
    signer_log = raw_dir / "signer_live_w3.log"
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

    common_backend_env = os.environ.copy()
    common_backend_env.update(
        {
            "APP_ENV": "local",
            "DATABASE_URL": pg_app_async,
            "MIGRATION_DATABASE_URL": pg_mig_sync,
            "REDIS_QUEUE_URL": redis_q,
            "REDIS_CACHE_URL": redis_c,
            "REDIS_KEY_PREFIX": "r2:",
            "SVS_MASTER_KEY": master_key,
            "JWT_SECRET": jwt_secret,
            "INTERNAL_SECRET": internal_secret,
            "INTERNAL_API_BASE_URL": f"http://127.0.0.1:{api_port}",
            "SIGNER_POOL_HOST": "127.0.0.1",
            "SIGNER_POOL_PORT": str(signer_port),
            "SIGNER_POOL_SECRET": signer_secret,
            "SMTP_HOST": "",
        }
    )

    api_log = raw_dir / "uvicorn_live_w3.log"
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
        env=common_backend_env,
        stdout=api_fh,
        stderr=subprocess.STDOUT,
    )
    procs.append(api_proc)
    _wait_for_port_sync("127.0.0.1", api_port, api_proc, "uvicorn", timeout_sec=20.0, log_path=api_log)

    arq_log = raw_dir / "arq_worker_live_w3.log"
    arq_fh = arq_log.open("w", encoding="utf-8", errors="replace")
    log_handles.append(arq_fh)
    arq_proc = subprocess.Popen(
        [sys.executable, "-u", "-m", "arq", "app.workers.arq_settings.WorkerSettings"],
        cwd=str(repo_root / "backend"),
        env=common_backend_env,
        stdout=arq_fh,
        stderr=subprocess.STDOUT,
    )
    procs.append(arq_proc)
    time.sleep(1.2)
    if arq_proc.poll() is not None:
        raise RuntimeError(f"ARQ worker exited prematurely:\n{arq_log.read_text(encoding='utf-8', errors='replace')}")

    vite_log = raw_dir / "vite_live_w3.log"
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


def _start_desktop_exe(
    *,
    exe_path: Path,
    tmp_dir: Path,
    raw_dir: Path,
    desktop_roaming: Path,
    desktop_local: Path,
    api_url: str,
    preview_port: int,
    pair_code: str,
    procs: list[subprocess.Popen[Any]],
    log_handles: list[Any],
) -> None:
    exe_env = os.environ.copy()
    exe_env.update(
        {
            "APPDATA": str(desktop_roaming),
            "LOCALAPPDATA": str(desktop_local),
            "SVS_DEV_MODE": "true",
        }
    )
    exe_log = raw_dir / "shopeevideo_exe_live_w3.log"
    exe_fh = exe_log.open("w", encoding="utf-8", errors="replace")
    log_handles.append(exe_fh)
    exe_proc = subprocess.Popen(
        [
            str(exe_path),
            "-register-uri=false",
            "-server",
            api_url,
            "-preview-addr",
            f"127.0.0.1:{preview_port}",
            "-pair",
            pair_code,
        ],
        cwd=str(tmp_dir),
        env=exe_env,
        stdout=exe_fh,
        stderr=subprocess.STDOUT,
    )
    procs.append(exe_proc)
    _wait_for_port_sync("127.0.0.1", preview_port, exe_proc, "ShopeeVideo.exe", timeout_sec=20.0, log_path=exe_log)


async def _seed_users(
    repo_root: Path,
    pg_app_async: str,
    user_a_email: str,
    user_a_pass: str,
    user_b_email: str,
    user_b_pass: str,
    admin_email: str,
    admin_pass: str,
) -> dict[str, str]:
    sys.path.insert(0, str(repo_root / "backend"))
    from app.core.security import hash_password
    from app.models.auth import User
    from sqlalchemy.ext.asyncio import (
        AsyncSession,
        async_sessionmaker,
        create_async_engine,
    )

    engine = create_async_engine(pg_app_async, future=True)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as session:
            u_a = User(
                email=user_a_email,
                password_hash=hash_password(user_a_pass),
                name="Nguyen Van A",
                role="user",
                email_verified=True,
                email_verified_at=datetime.now(UTC),
                plan_code="free",
            )
            u_b = User(
                email=user_b_email,
                password_hash=hash_password(user_b_pass),
                name="Tran Van B",
                role="user",
                email_verified=True,
                email_verified_at=datetime.now(UTC),
                plan_code="vip1",
            )
            u_adm = User(
                email=admin_email,
                password_hash=hash_password(admin_pass),
                name="Quan Tri Vien",
                role="admin",
                email_verified=True,
                email_verified_at=datetime.now(UTC),
                plan_code="vip3",
            )
            session.add_all([u_a, u_b, u_adm])
            await session.commit()
            await session.refresh(u_a)
            await session.refresh(u_b)
            await session.refresh(u_adm)
            return {
                "user_a_id": str(u_a.id),
                "user_b_id": str(u_b.id),
                "admin_id": str(u_adm.id),
            }
    finally:
        await engine.dispose()


async def _run_live_prewarmer(
    repo_root: Path,
    pg_app_async: str,
    signer_port: int,
    signer_secret: str,
    count: int = 2,
) -> dict[str, Any]:
    sys.path.insert(0, str(repo_root / "backend"))
    from app.services.signer_client import SignerClient
    from app.workers.profile_prewarmer import run_profile_prewarmer
    from sqlalchemy.ext.asyncio import (
        AsyncSession,
        async_sessionmaker,
        create_async_engine,
    )

    engine = create_async_engine(pg_app_async, future=True)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    signer = SignerClient(host="127.0.0.1", port=signer_port, secret=signer_secret)
    try:
        return await run_profile_prewarmer(
            min_ready=count,
            target_ready=count,
            max_batch=count,
            signer_client=signer,
            session_factory=factory,
            pause_sec=0.2,
        )
    finally:
        await signer.close()
        await engine.dispose()


async def _inspect_usage_and_assets(
    repo_root: Path,
    pg_app_async: str,
    user_a_id: str,
    video_id: str,
) -> dict[str, Any]:
    sys.path.insert(0, str(repo_root / "backend"))
    from app.core.database import with_tenant_tx
    from app.models.quota import ApiUsageLedger
    from app.models.studio import MediaAsset
    from app.models.tiktok import TiktokVideo
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import (
        AsyncSession,
        async_sessionmaker,
        create_async_engine,
    )

    uid = uuid.UUID(user_a_id)
    engine = create_async_engine(pg_app_async, future=True)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as session, with_tenant_tx(session, uid):
            tt_rows = (
                await session.execute(
                    select(ApiUsageLedger).where(
                        ApiUsageLedger.user_id == uid,
                        ApiUsageLedger.provider == "tiktok",
                    )
                )
            ).scalars().all()
            sp_rows = (
                await session.execute(
                    select(ApiUsageLedger).where(
                        ApiUsageLedger.user_id == uid,
                        ApiUsageLedger.provider == "shopee",
                    )
                )
            ).scalars().all()
            vid = (
                await session.execute(
                    select(TiktokVideo).where(TiktokVideo.user_id == uid, TiktokVideo.video_id == video_id)
                )
            ).scalar_one_or_none()
            assets = (
                await session.execute(select(MediaAsset).where(MediaAsset.user_id == uid))
            ).scalars().all()
            return {
                "tiktok_ledger_count": len(tt_rows),
                "tiktok_actions": [r.action for r in tt_rows],
                "shopee_ledger_count": len(sp_rows),
                "shopee_actions": [r.action for r in sp_rows],
                "tt_chain_token_len": len(vid.tt_chain_token) if vid else 0,
                "local_status": vid.local_status if vid else "",
                "asset_count": len(assets),
                "asset_bytes": {a.asset_id: a.byte_size for a in assets},
            }
    finally:
        await engine.dispose()


async def _inspect_publish_transitions(
    repo_root: Path,
    pg_app_async: str,
    user_a_id: str,
    job_id: str,
) -> list[dict[str, str]]:
    sys.path.insert(0, str(repo_root / "backend"))
    from app.core.database import with_tenant_tx
    from app.models.publishing import PublishJobTransition
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import (
        AsyncSession,
        async_sessionmaker,
        create_async_engine,
    )

    uid = uuid.UUID(user_a_id)
    jid = uuid.UUID(job_id)
    engine = create_async_engine(pg_app_async, future=True)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as session, with_tenant_tx(session, uid):
            rows = (
                await session.execute(
                    select(PublishJobTransition)
                    .where(
                        PublishJobTransition.user_id == uid,
                        PublishJobTransition.job_id == jid,
                    )
                    .order_by(PublishJobTransition.id.asc())
                )
            ).scalars().all()
            return [
                {
                    "from_status": r.from_status,
                    "to_status": r.to_status,
                    "checkpoint": r.checkpoint,
                    "note": r.note,
                }
                for r in rows
            ]
    finally:
        await engine.dispose()


async def _verify_tc_6_1_6_2_6_3(
    *,
    repo_root: Path,
    pg_app_async: str,
    pg_mig_sync: str,
    api_url: str,
    user_b_id: str,
    user_b_jwt: str,
    admin_jwt: str,
) -> dict[str, Any]:
    """Verify TC-6.1 (Day D+1 quota & anti-delete-bypass), TC-6.2 (plan_expires_at, OUTCOME_UNKNOWN, stale recovery), TC-6.3 (.xlsx & Sheets SSRF)."""
    sys.path.insert(0, str(repo_root / "backend"))
    from app.core.database import (
        call_recover_stale_background_jobs,
        call_recover_stale_running_publish_jobs,
        with_tenant_tx,
    )
    from app.core.quota import vn_today
    from app.core.security import encrypt_secret
    from app.models.publishing import PublishJob
    from app.models.quota import UsageDailyAccount
    from app.models.shopee import ShopeeAccount
    from app.models.studio import RenderJob
    from app.models.tiktok import TiktokChannel, TiktokVideo
    from sqlalchemy.ext.asyncio import (
        AsyncSession,
        async_sessionmaker,
        create_async_engine,
    )

    uid_b = uuid.UUID(user_b_id)
    tomorrow = vn_today() + timedelta(days=1)

    engine = create_async_engine(pg_app_async, future=True)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as session, with_tenant_tx(session, uid_b):
            acc_b1 = ShopeeAccount(
                user_id=uid_b,
                name="UserB_Shop1",
                spc_u="8811000011",
                cookie_raw_enc=encrypt_secret("SPC_U=8811000011; SPC_ST=tok_b1; csrftoken=csrf_b1"),
                cookie_whitelist_enc=encrypt_secret("SPC_U=8811000011; SPC_ST=tok_b1; csrftoken=csrf_b1"),
                has_spc_st=True,
                cookie_status="LIVE",
                daily_quota=5,
                no_cart_policy="post_without_cart",
            )
            acc_b2 = ShopeeAccount(
                user_id=uid_b,
                name="UserB_Shop2",
                spc_u="8811000022",
                cookie_raw_enc=encrypt_secret("SPC_U=8811000022; SPC_ST=tok_b2; csrftoken=csrf_b2"),
                cookie_whitelist_enc=encrypt_secret("SPC_U=8811000022; SPC_ST=tok_b2; csrftoken=csrf_b2"),
                has_spc_st=True,
                cookie_status="LIVE",
                daily_quota=5,
                no_cart_policy="post_without_cart",
            )
            ch_b = TiktokChannel(user_id=uid_b, handle="userb_demo_ch", display_name="User B Demo")
            session.add_all([acc_b1, acc_b2, ch_b])
            await session.flush()

            ready_videos_b: list[TiktokVideo] = []
            for idx in range(7):
                v = TiktokVideo(
                    user_id=uid_b,
                    channel_id=ch_b.id,
                    video_id=f"749900000000000010{idx}",
                    description=f"Video test số {idx} #review #thoitrang",
                    local_status="DOWNLOADED",
                    mix_status="UNMIXED",
                    asset_id=f"src_749900000000000010{idx}",
                    has_shop_product=False,
                )
                session.add(v)
                ready_videos_b.append(v)
            await session.commit()
            acc_b1_id = str(acc_b1.id)
            acc_b2_id = str(acc_b2.id)
    finally:
        await engine.dispose()

    headers_b = {"Authorization": f"Bearer {user_b_jwt}"}
    async with httpx.AsyncClient(base_url=api_url, timeout=20.0) as client:
        # TC-6.1: Campaign auto-schedule for D+1 (5/5 on vip1) -> 0 deducted today, captions <=150 & 0 placeholders
        camp_res = await client.post(
            "/api/v3/publishing/campaigns",
            headers=headers_b,
            json={
                "name": "Camp Future D+1",
                "account_id": acc_b1_id,
                "channel_handles": ["userb_demo_ch"],
                "daily_quota": 5,
                "caption_template": "{video_caption} {hashtags} - Mua ngay!",
                "auto_attach_product": False,
                "enabled": True,
            },
        )
        assert camp_res.status_code == 201, camp_res.text
        camp_id = camp_res.json()["id"]

        sched_res = await client.post(
            f"/api/v3/publishing/campaigns/{camp_id}/schedule",
            headers=headers_b,
            json={"target_date": tomorrow.isoformat(), "max_count": 5},
        )
        assert sched_res.status_code == 200, sched_res.text
        sched_data = sched_res.json()
        assert sched_data["created_count"] == 5
        for j in sched_data["jobs"]:
            cap = j["caption"]
            assert len(cap) <= 150
            assert "{hashtags}" not in cap and "{product_title}" not in cap and "{video_caption}" not in cap

        # 6th job on D+1 must be blocked 429 PUBLISH_QUOTA_EXCEEDED
        sched_dt_tmr = datetime.combine(tomorrow, datetime.min.time(), tzinfo=UTC).replace(hour=4, minute=0)
        job_6 = await client.post(
            "/api/v3/publishing/jobs",
            headers=headers_b,
            json={
                "account_id": acc_b1_id,
                "caption": "Bài thứ 6 vượt hạn mức D+1",
                "scheduled_at": sched_dt_tmr.isoformat(),
            },
        )
        assert job_6.status_code == 429 and job_6.json()["error"]["code"] == "PUBLISH_QUOTA_EXCEEDED"

        # Today's quota must still show 0 used/reserved for acc_b1
        ov = (await client.get("/api/v3/publishing/overview", headers=headers_b)).json()
        acc1_today = next(a for a in ov["accounts"] if a["id"] == acc_b1_id)
        assert acc1_today["published_today"] == 0

        # Cancel 1 SCHEDULED job -> slot returns immediately
        job_to_cancel = sched_data["jobs"][0]["id"]
        del_sched = await client.delete(f"/api/v3/publishing/jobs/{job_to_cancel}", headers=headers_b)
        assert del_sched.status_code == 200 and del_sched.json()["action"] == "CANCELLED"

        # Acc 2 on vip1 can still schedule 5/5 independently on D+1
        job_b2 = await client.post(
            "/api/v3/publishing/jobs",
            headers=headers_b,
            json={
                "account_id": acc_b2_id,
                "caption": "Bài độc lập Acc 2 ngày D+1",
                "scheduled_at": sched_dt_tmr.isoformat(),
            },
        )
        assert job_b2.status_code == 201
        job_b2_id = job_b2.json()["id"]

        # Anti-delete-bypass on PUBLISHED: set 5 PUBLISHED on D+1, delete 2 history rows -> 6th still 429
        engine = create_async_engine(pg_app_async, future=True)
        factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
        pub_ids_to_delete: list[str] = []
        try:
            async with factory() as session, with_tenant_tx(session, uid_b):
                for j_meta in sched_data["jobs"][1:3]:
                    row_j = await session.get(PublishJob, uuid.UUID(j_meta["id"]))
                    if row_j:
                        row_j.status = "PUBLISHED"
                        pub_ids_to_delete.append(str(row_j.id))
                session.add(
                    UsageDailyAccount(
                        user_id=uid_b,
                        account_id=uuid.UUID(acc_b1_id),
                        usage_date=tomorrow,
                        publish_count=5,
                    )
                )
                await session.commit()
        finally:
            await engine.dispose()

        for pid_del in pub_ids_to_delete:
            r_del_pub = await client.delete(f"/api/v3/publishing/jobs/{pid_del}", headers=headers_b)
            assert r_del_pub.status_code == 200 and r_del_pub.json()["action"] == "DELETED"

        bypass_6 = await client.post(
            "/api/v3/publishing/jobs",
            headers=headers_b,
            json={
                "account_id": acc_b1_id,
                "caption": "Lách xóa lịch sử PUBLISHED",
                "scheduled_at": sched_dt_tmr.isoformat(),
            },
        )
        assert bypass_6.status_code == 429 and bypass_6.json()["error"]["code"] == "PUBLISH_QUOTA_EXCEEDED"

        # TC-6.3: .xlsx template, mixed preview error reporting, valid import, and Google Sheets SSRF
        tpl_res = await client.get("/api/v3/publishing/sheets/template", headers=headers_b)
        assert tpl_res.status_code == 200
        assert "LichDangVideo" in load_workbook(io.BytesIO(tpl_res.content)).sheetnames

        wb = Workbook()
        ws = wb.active
        assert ws is not None
        ws.append(["tai_khoan", "nguon_video", "san_pham_shopee", "caption", "preset_mix", "thoi_gian_dang", "ghi_chu_key"])
        ws.append(["UserB_Shop2", "7499000000000000105", "1067911943:24000812271", "Excel valid #shopee", "KHONG_MIX", f"{tomorrow.isoformat()} 11:00", "r2_xl_1"])
        ws.append(["NonExistentAcc", "7499000000000000106", "bad_prod", "Bad row", "KHONG_MIX", "not-a-date", "r2_xl_2"])
        xbuf = io.BytesIO()
        wb.save(xbuf)
        prev_res = await client.post(
            "/api/v3/publishing/sheets/preview",
            headers=headers_b,
            files={"file": ("test.xlsx", xbuf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert prev_res.status_code == 200
        pdata = prev_res.json()
        assert pdata["valid_rows"] == 1 and pdata["error_rows"] == 1 and len(pdata["issues"]) >= 1

        wb_imp = Workbook()
        ws_imp = wb_imp.active
        assert ws_imp is not None
        ws_imp.append(["tai_khoan", "nguon_video", "san_pham_shopee", "caption", "preset_mix", "thoi_gian_dang", "ghi_chu_key"])
        ws_imp.append(["UserB_Shop2", "7499000000000000105", "1067911943:24000812271", "Excel import valid #shopee", "KHONG_MIX", f"{tomorrow.isoformat()} 12:00", "r2_xl_imp_1"])
        xbuf_imp = io.BytesIO()
        wb_imp.save(xbuf_imp)
        imp_res = await client.post(
            "/api/v3/publishing/sheets/import",
            headers=headers_b,
            files={"file": ("import_valid.xlsx", xbuf_imp.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert imp_res.status_code == 200, imp_res.text
        idata = imp_res.json()
        assert idata["created_count"] == 1 and len(idata["jobs"]) == 1
        assert isinstance(idata["jobs"][0]["video_id"], str)

        for ssrf_url in (
            "http://127.0.0.1:8102/internal/tunnel/dispatch",
            "http://169.254.169.254/latest/meta-data",
        ):
            r_ssrf = await client.post(
                "/api/v3/publishing/sheets/preview",
                headers=headers_b,
                json={"google_sheet_url": ssrf_url},
            )
            assert r_ssrf.status_code == 400 and r_ssrf.json()["error"]["details"].get("ssrf_blocked") is True

        # TC-6.2: plan_expires_at runtime check -> FAILED PLAN_EXPIRED, stale recovery -> OUTCOME_UNKNOWN + /outcome-review
        past_exp = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
        exp_patch = await client.patch(
            f"/api/v3/admin/users/{user_b_id}/plan",
            headers={"Authorization": f"Bearer {admin_jwt}"},
            json={"plan_code": "vip1", "plan_expires_at": past_exp},
        )
        assert exp_patch.status_code == 200

        exec_exp = await client.post(f"/api/v3/publishing/jobs/{job_b2_id}/execute", headers=headers_b)
        assert exec_exp.status_code == 200
        assert exec_exp.json()["job"]["status"] == "FAILED"
        assert exec_exp.json()["job"]["error_code"] == "PLAN_EXPIRED"

        # Restore userB plan and test stale recovery (`PUBLISH_SENT -> OUTCOME_UNKNOWN` + `PREPARING_MIX/render_jobs -> FAILED`)
        await client.patch(
            f"/api/v3/admin/users/{user_b_id}/plan",
            headers={"Authorization": f"Bearer {admin_jwt}"},
            json={"plan_code": "vip1", "plan_expires_at": (datetime.now(UTC) + timedelta(days=30)).isoformat()},
        )

        engine = create_async_engine(pg_app_async, future=True)
        factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
        stale_pub_id = ""
        stale_mix_id = ""
        stale_render_id = ""
        try:
            stale_ts = datetime.now(UTC) - timedelta(minutes=45)
            async with factory() as session, with_tenant_tx(session, uid_b):
                jp_stale = PublishJob(
                    user_id=uid_b,
                    account_id=uuid.UUID(acc_b2_id),
                    status="RUNNING",
                    checkpoint="PUBLISH_SENT",
                    lease_token=uuid.uuid4(),
                    lease_expires_at=stale_ts,
                    target_date=tomorrow,
                    updated_at=stale_ts,
                )
                jm_stale = PublishJob(
                    user_id=uid_b,
                    account_id=uuid.UUID(acc_b2_id),
                    status="PREPARING_MIX",
                    checkpoint="QUEUED",
                    target_date=tomorrow,
                    updated_at=stale_ts,
                )
                rj_stale = RenderJob(
                    user_id=uid_b,
                    video_id="7499000000000000105",
                    device_machine_id="pc-stale",
                    status="RUNNING",
                    updated_at=stale_ts,
                )
                session.add_all([jp_stale, jm_stale, rj_stale])
                await session.flush()
                stale_pub_id = str(jp_stale.id)
                stale_mix_id = str(jm_stale.id)
                stale_render_id = str(rj_stale.id)
                await session.commit()

            async with factory() as session, session.begin():
                pub_rec = await call_recover_stale_running_publish_jobs(session, stale_minutes=15)
                rnd_rec, mix_rec = await call_recover_stale_background_jobs(session, stale_minutes=30)
                assert pub_rec >= 1 and rnd_rec >= 1 and mix_rec >= 1

            async with factory() as session, with_tenant_tx(session, uid_b):
                assert (await session.get(PublishJob, uuid.UUID(stale_pub_id))).status == "OUTCOME_UNKNOWN"
                assert (await session.get(PublishJob, uuid.UUID(stale_mix_id))).status == "FAILED"
                assert (await session.get(RenderJob, uuid.UUID(stale_render_id))).status == "FAILED"
        finally:
            await engine.dispose()

        rev_res = await client.post(
            f"/api/v3/publishing/jobs/{stale_pub_id}/outcome-review",
            headers=headers_b,
            json={"decision": "FAILED", "note": "Xác minh thủ công bài chưa lên Shopee"},
        )
        assert rev_res.status_code == 200
        assert rev_res.json()["status"] == "FAILED"

    return {
        "tc_6_1": {
            "status": "PASS",
            "future_day_d_plus_1_quota": True,
            "anti_delete_bypass_published": True,
            "cancel_scheduled_frees_slot": True,
            "captions_clean_le_150": True,
        },
        "tc_6_2_extra": {
            "status": "PASS",
            "runtime_plan_expired": True,
            "stale_publish_sent_to_outcome_unknown": True,
            "stale_preparing_mix_and_render_recovered": True,
            "outcome_review_ok": True,
        },
        "tc_6_3_extra": {
            "status": "PASS",
            "xlsx_preview_errors_reported": True,
            "google_sheets_ssrf_blocked": True,
        },
    }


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

    live_creds = _load_live_test_credentials(Path(args.env_live))
    cookie_1 = live_creds["SHOPEE_COOKIE_1"]
    cookie_2 = live_creds["SHOPEE_COOKIE_2"]
    uid_1 = _extract_spc_u(cookie_1)
    uid_2 = _extract_spc_u(cookie_2)

    db_name = "svs_v3_qa_r2"
    pg_mig_sync = f"postgresql+psycopg://svs_migrator:svs_migrator_local_dev@127.0.0.1:5432/{db_name}"
    pg_app_async = f"postgresql+asyncpg://svs_app:svs_app_local_dev@127.0.0.1:5432/{db_name}"
    redis_q = "redis://127.0.0.1:6379/5"
    redis_c = "redis://127.0.0.1:6380/5"

    api_url = f"http://127.0.0.1:{args.api_port}"
    vite_url = f"http://127.0.0.1:{args.vite_port}"
    preview_url = f"http://127.0.0.1:{args.preview_port}"

    signer_secret = f"r2_ephemeral_signer_{secrets.token_hex(12)}"
    jwt_secret = f"r2_ephemeral_jwt_{secrets.token_hex(24)}"
    internal_secret = f"r2_ephemeral_int_{secrets.token_hex(16)}"
    master_key = secrets.token_hex(32)

    os.environ.update(
        {
            "APP_ENV": "local",
            "DATABASE_URL": pg_app_async,
            "MIGRATION_DATABASE_URL": pg_mig_sync,
            "REDIS_QUEUE_URL": redis_q,
            "REDIS_CACHE_URL": redis_c,
            "REDIS_KEY_PREFIX": "r2:",
            "SVS_MASTER_KEY": master_key,
            "JWT_SECRET": jwt_secret,
            "INTERNAL_SECRET": internal_secret,
            "INTERNAL_API_BASE_URL": api_url,
            "SIGNER_POOL_HOST": "127.0.0.1",
            "SIGNER_POOL_PORT": str(args.signer_port),
            "SIGNER_POOL_SECRET": signer_secret,
            "SMTP_HOST": "",
        }
    )

    _prepare_clean_db_and_redis(repo_root, db_name, pg_mig_sync)
    await _flush_redis_db5()

    procs: list[subprocess.Popen[Any]] = []
    log_handles: list[Any] = []
    recorder = NetworkAndConsoleRecorder()
    tc_results: dict[str, Any] = {}

    with tempfile.TemporaryDirectory(prefix="svs_r2_w3_live_") as tmp_str:
        tmp_dir = Path(tmp_str)
        profiles_dir = tmp_dir / "profiles_r2"
        profiles_dir.mkdir(parents=True, exist_ok=True)
        desktop_roaming = tmp_dir / "appdata_roaming"
        desktop_local = tmp_dir / "appdata_local"
        desktop_roaming.mkdir(parents=True, exist_ok=True)
        desktop_local.mkdir(parents=True, exist_ok=True)
        exe_path = tmp_dir / "ShopeeVideo.exe"
        _build_desktop_exe(repo_root, exe_path)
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

            user_a_email = "usera_w3@test.local"
            user_a_pass = "UserAW3Pass123!"
            user_b_email = "userb_w3@test.local"
            user_b_pass = "UserBW3Pass123!"
            admin_email = "admin_w3@test.local"
            admin_pass = "AdminW3Pass123!"

            ids = await _seed_users(
                repo_root, pg_app_async, user_a_email, user_a_pass, user_b_email, user_b_pass, admin_email, admin_pass
            )
            user_a_id = ids["user_a_id"]
            user_b_id = ids["user_b_id"]

            async with httpx.AsyncClient(base_url=api_url, timeout=30.0) as api_hc:
                admin_jwt = (
                    await api_hc.post("/api/v3/auth/login", json={"email": admin_email, "password": admin_pass})
                ).json()["access_token"]
                user_b_jwt = (
                    await api_hc.post("/api/v3/auth/login", json={"email": user_b_email, "password": user_b_pass})
                ).json()["access_token"]

            async with async_playwright() as pw:
                browser = await pw.chromium.launch(headless=True)
                try:
                    ctx_a: BrowserContext = await browser.new_context(
                        viewport={"width": 1920, "height": 1080},
                        permissions=["clipboard-read", "clipboard-write"],
                    )
                    page: Page = await ctx_a.new_page()
                    recorder.attach(page)

                    # Login userA via UI
                    recorder.set_phase("w3_login_user_a", allowed_statuses={401})
                    await page.goto(vite_url, wait_until="networkidle")
                    await page.get_by_test_id("login-email").fill(user_a_email)
                    await page.get_by_test_id("login-password").fill(user_a_pass)
                    await page.get_by_test_id("login-submit").click()
                    await page.get_by_label("Điều hướng chính").wait_for(state="visible")

                    async with httpx.AsyncClient(base_url=api_url, timeout=30.0) as api_hc:
                        user_a_jwt = (
                            await api_hc.post("/api/v3/auth/login", json={"email": user_a_email, "password": user_a_pass})
                        ).json()["access_token"]
                    hdr_a = {"Authorization": f"Bearer {user_a_jwt}"}

                    # Pair real ShopeeVideo.exe
                    recorder.set_phase("w3_pair_desktop_exe")
                    await page.get_by_test_id("topbar-desktop-button").click()
                    await page.get_by_test_id("desktop-modal").wait_for(state="visible")
                    await page.get_by_test_id("desktop-generate-pair-code").click()
                    await page.get_by_test_id("desktop-pair-code-copy").wait_for(state="visible")
                    pair_code = (await page.get_by_test_id("desktop-pair-code-value").inner_text()).strip()
                    _start_desktop_exe(
                        exe_path=exe_path,
                        tmp_dir=tmp_dir,
                        raw_dir=raw_dir,
                        desktop_roaming=desktop_roaming,
                        desktop_local=desktop_local,
                        api_url=api_url,
                        preview_port=args.preview_port,
                        pair_code=pair_code,
                        procs=procs,
                        log_handles=log_handles,
                    )
                    await page.get_by_test_id("topbar-desktop-button").get_by_text("Online (1 PC)").wait_for(
                        state="visible", timeout=15000
                    )
                    await page.keyboard.press("Escape")

                    async with httpx.AsyncClient(base_url=api_url, timeout=30.0) as api_hc:
                        devs = (await api_hc.get("/api/v3/desktop/devices", headers=hdr_a)).json()["items"]
                        exe_machine_id = devs[0]["machine_id"]
                        preview_token = devs[0]["preview_token"]

                    # TC-4.3: Free plan 429 CHANNEL_LIMIT_REACHED on 4th channel
                    recorder.set_phase("tc_4_3_free_channel_limit", allowed_statuses={429})
                    dummy_ch_ids: list[str] = []
                    async with httpx.AsyncClient(base_url=api_url, timeout=20.0) as api_hc:
                        for idx in range(3):
                            r_ch = await api_hc.post(
                                "/api/v3/channels", headers=hdr_a, json={"handle": f"dummy_free_ch_{idx}"}
                            )
                            assert r_ch.status_code == 201
                            dummy_ch_ids.append(r_ch.json()["id"])
                        r_ch_4 = await api_hc.post(
                            "/api/v3/channels", headers=hdr_a, json={"handle": "dummy_free_ch_4"}
                        )
                        assert r_ch_4.status_code == 429
                        assert r_ch_4.json()["error"]["code"] == "CHANNEL_LIMIT_REACHED"
                        for cid in dummy_ch_ids:
                            await api_hc.delete(f"/api/v3/channels/{cid}?hard=true", headers=hdr_a)

                        # Admin upgrades userA -> vip2
                        up_res = await api_hc.patch(
                            f"/api/v3/admin/users/{user_a_id}/plan",
                            headers={"Authorization": f"Bearer {admin_jwt}"},
                            json={"plan_code": "vip2"},
                        )
                        assert up_res.status_code == 200

                    # Reload UI so VIP2 quota takes effect
                    recorder.set_phase("w3_reload_vip2", allowed_statuses={401})
                    await page.reload(wait_until="networkidle")

                    # Prewarm 2 live 76B profiles and add real Shopee Accounts 1 & 2
                    prewarm_live = await _run_live_prewarmer(
                        repo_root, pg_app_async, args.signer_port, signer_secret, count=2
                    )
                    assert prewarm_live["ready_after"] >= 2
                    async with httpx.AsyncClient(base_url=api_url, timeout=60.0) as api_hc:
                        acc1_res = await api_hc.post(
                            "/api/v3/accounts",
                            headers=hdr_a,
                            json={"name": "Live Shop 1", "cookie": cookie_1, "no_cart_policy": "block"},
                        )
                        assert acc1_res.status_code == 201, acc1_res.text
                        acc1_id = acc1_res.json()["id"]
                        assert acc1_res.json()["spc_u"] == uid_1

                        acc2_res = await api_hc.post(
                            "/api/v3/accounts",
                            headers=hdr_a,
                            json={"name": "Live Shop 2", "cookie": cookie_2, "no_cart_policy": "block"},
                        )
                        assert acc2_res.status_code == 201, acc2_res.text
                        acc2_id = acc2_res.json()["id"]
                        assert acc2_res.json()["spc_u"] == uid_2

                        pre_1 = await api_hc.post(f"/api/v3/accounts/{acc1_id}/full-precheck", headers=hdr_a)
                        assert pre_1.status_code == 200

                    # =========================================================================
                    # TC-4.1..4.3: Real Public TikTok Channel Crawl + 0-Byte VPS Download + Library UI Lock
                    # =========================================================================
                    recorder.set_phase("tc_4_channels_navigate")
                    await page.get_by_label("Điều hướng chính").get_by_role("button", name="Kênh TikTok").click()
                    await page.get_by_role("heading", name="Kênh TikTok").wait_for(state="visible")

                    selected_handle = ""
                    crawl_summary: dict[str, Any] = {}
                    for cand_handle in TIKTOK_PUBLIC_HANDLES:
                        recorder.set_phase(f"tc_4_1_add_and_crawl_{cand_handle}")
                        await page.get_by_role("button", name="Thêm kênh", exact=True).click()
                        dlg = page.get_by_role("dialog")
                        await dlg.wait_for(state="visible")
                        await dlg.get_by_placeholder("@reviewgiadung hoặc https://www.tiktok.com/@...").fill(f"@{cand_handle}")
                        await dlg.get_by_role("button", name="Thêm kênh", exact=True).click()
                        await dlg.wait_for(state="hidden", timeout=15000)

                        ch_row = page.locator("tr", has_text=f"@{cand_handle}")
                        await ch_row.wait_for(state="visible", timeout=10000)
                        await ch_row.get_by_role("button", name="Quét", exact=True).click()
                        await ch_row.get_by_text(re.compile(r"Đã quét xong|Quét một phần|Lỗi quét")).wait_for(
                            state="visible", timeout=90000
                        )
                        assert await ch_row.get_by_text("Lỗi quét").count() == 0, f"Channel @{cand_handle} crawl failed"

                        async with httpx.AsyncClient(base_url=api_url, timeout=30.0) as api_hc:
                            vids_resp = (
                                await api_hc.get(
                                    f"/api/v3/library/videos?channel={cand_handle}&page=1&page_size=20",
                                    headers=hdr_a,
                                )
                            ).json()
                            ec_vids = [v for v in vids_resp["items"] if v.get("products")]
                            if len(vids_resp["items"]) >= 2 and ec_vids:
                                for cand_ec in ec_vids[:8]:
                                    cand_vid = str(cand_ec["video_id"])
                                    ref_res = await api_hc.post(
                                        f"/api/v3/library/videos/{cand_vid}/refresh",
                                        headers=hdr_a,
                                        json={"target_machine_id": exe_machine_id},
                                    )
                                    if ref_res.status_code != 200:
                                        continue
                                    ref_json = ref_res.json()
                                    if (
                                        ref_json.get("followed_redirects") is False
                                        and ref_json.get("http_status") in (200, 302)
                                        and str(ref_json.get("play_url") or "").startswith("http")
                                    ):
                                        selected_handle = cand_handle
                                        crawl_summary = {
                                            "handle": cand_handle,
                                            "total_videos": vids_resp["total"],
                                            "ec_videos": len(ec_vids),
                                            "sample_video_id": cand_vid,
                                            "ref_json": ref_json,
                                        }
                                        break
                                if selected_handle:
                                    break

                    assert selected_handle, "No real public TikTok handle yielded >=2 videos and >=1 refreshable EC video"
                    sample_ec_vid = str(crawl_summary["sample_video_id"])
                    assert sample_ec_vid.isdigit() and len(sample_ec_vid) >= 15

                    # Find a 2nd video on same channel to remain REMOTE for TC-5.3 409 check
                    async with httpx.AsyncClient(base_url=api_url, timeout=30.0) as api_hc:
                        vids_list = (
                            await api_hc.get(
                                f"/api/v3/library/videos?channel={selected_handle}&page=1&page_size=20",
                                headers=hdr_a,
                            )
                        ).json()["items"]
                        ec_video_obj = next(v for v in vids_list if v["video_id"] == sample_ec_vid)
                        remote_video_obj = next(v for v in vids_list if v["video_id"] != sample_ec_vid)
                        remote_vid_id = str(remote_video_obj["video_id"])
                        target_tiktok_product = ec_video_obj["products"][0]
                        target_tiktok_product_id = str(target_tiktok_product["product_id"])
                        assert target_tiktok_product_id.isdigit()
                        ref_json = crawl_summary["ref_json"]
                        assert ref_json["followed_redirects"] is False
                        assert ref_json["http_status"] in (200, 302)
                        assert ref_json["play_url"].startswith("http")

                    # Navigate to LibraryPage & verify STRICT UI LOCK (no > 100K / Lượt xem dropdown)
                    recorder.set_phase("tc_4_2_library_ui_and_download")
                    await page.get_by_label("Điều hướng chính").get_by_role("button", name="Thư viện video").click()
                    await page.get_by_role("heading", name="Thư viện video").wait_for(state="visible")

                    assert await page.get_by_text("> 100K").count() == 0, "UI Lock violation: '> 100K' present"
                    assert await page.locator("select", has_text="Lượt xem").count() == 0, "UI Lock violation: 'Lượt xem' filter present"

                    # Search sample_ec_vid in Library and open SideSheet -> click Tải MP4 về PC
                    await page.get_by_placeholder("Tìm mô tả, mã video...").fill(sample_ec_vid)
                    vid_row = page.locator("tbody tr", has_text=f"@{selected_handle}").first
                    await vid_row.wait_for(state="visible", timeout=10000)
                    await vid_row.click()

                    sheet = page.locator('[role="dialog"]').last
                    await sheet.wait_for(state="visible")
                    await sheet.get_by_text(f"ID: {sample_ec_vid}").wait_for(state="visible", timeout=10000)
                    await sheet.get_by_role("button", name="Tải MP4 về PC").click()
                    # Wait for live SideSheet transition to DOWNLOADED + :17890 <video>
                    await sheet.get_by_text("Đã tải MP4").wait_for(state="visible", timeout=90000)
                    drawer_vid_el = sheet.locator("video")
                    await drawer_vid_el.wait_for(state="visible", timeout=15000)
                    drawer_src = await drawer_vid_el.get_attribute("src")
                    assert drawer_src and "127.0.0.1:17890/media/" in drawer_src
                    await page.keyboard.press("Escape")

                    # Verify 0 bytes .mp4 on VPS/backend & verify :17890 206 Partial Content
                    vps_mp4s = [
                        p
                        for p in repo_root.rglob("*.mp4")
                        if ".devdata" not in p.parts
                    ]
                    assert vps_mp4s == [], f"0-byte VPS violation: found MP4s in repo: {vps_mp4s}"

                    usage_after_dl = await _inspect_usage_and_assets(repo_root, pg_app_async, user_a_id, sample_ec_vid)
                    assert usage_after_dl["tiktok_ledger_count"] >= 3
                    assert usage_after_dl["local_status"] == "DOWNLOADED"
                    src_asset_id = f"src_{sample_ec_vid}"
                    assert usage_after_dl["asset_bytes"].get(src_asset_id, 0) > 10_000

                    async with httpx.AsyncClient(base_url=preview_url, timeout=15.0) as p_hc:
                        r_206 = await p_hc.get(
                            f"/media/{src_asset_id}?token={preview_token}",
                            headers={"Range": "bytes=0-1023"},
                        )
                        assert r_206.status_code == 206 and len(r_206.content) == 1024

                    tc_results["TC-4.1"] = {
                        "status": "PASS",
                        "channel": selected_handle,
                        "tiktok_requests_used": usage_after_dl["tiktok_ledger_count"],
                        "tt_chain_token_len": usage_after_dl["tt_chain_token_len"],
                        "sample_ec_video_id_str": sample_ec_vid,
                        "refresh_302_no_redirect": True,
                    }
                    tc_results["TC-4.2"] = {
                        "status": "PASS",
                        "vps_mp4_files_count": 0,
                        "downloaded_asset_id": src_asset_id,
                        "downloaded_bytes": usage_after_dl["asset_bytes"][src_asset_id],
                        "preview_17890_206_range": True,
                    }
                    tc_results["TC-4.3"] = {
                        "status": "PASS",
                        "free_429_channel_limit_reached": True,
                        "library_ui_lock_no_100k_no_views_dropdown": True,
                    }

                    # =========================================================================
                    # TC-5.1 & TC-5.2: Real Shopee H2 Search + Crop + redis-cache + Max 5 Lock + F5
                    # =========================================================================
                    recorder.set_phase("tc_5_matching_navigate")
                    await page.get_by_label("Điều hướng chính").get_by_role("button", name="Ghép sản phẩm").click()
                    await page.get_by_role("heading", name="Ghép sản phẩm").wait_for(state="visible")

                    async with httpx.AsyncClient(base_url=api_url, timeout=20.0) as api_hc:
                        tbl_res = await api_hc.get("/api/v3/matching/table?page=1&page_size=20", headers=hdr_a)
                        assert tbl_res.status_code == 200
                        assert len(tbl_res.content) < 80 * 1024

                    await page.get_by_placeholder("Tìm tên SP, mã sản phẩm...").fill(target_tiktok_product_id)
                    prod_row = page.locator("tr", has_text=target_tiktok_product_id)
                    await prod_row.wait_for(state="visible", timeout=10000)
                    await prod_row.get_by_role("button", name="Tìm & ghép").click()

                    modal = page.get_by_role("dialog")
                    await modal.wait_for(state="visible")
                    stage = modal.get_by_test_id("crop-image-stage")
                    box = await stage.bounding_box()
                    assert box is not None
                    await page.mouse.move(box["x"] + box["width"] * 0.15, box["y"] + box["height"] * 0.15)
                    await page.mouse.down()
                    await page.mouse.move(box["x"] + box["width"] * 0.75, box["y"] + box["height"] * 0.75, steps=5)
                    await page.mouse.up()

                    # Force `text` or `hybrid` keyword to reliable Vietnamese query if product title is sparse, else keep natural
                    kw_input = modal.get_by_label("Từ khóa tìm sản phẩm Shopee")
                    cur_kw = (await kw_input.input_value()).strip()
                    if len(cur_kw) < 3:
                        await kw_input.fill("áo thun nữ")

                    async with httpx.AsyncClient(base_url=api_url, timeout=15.0) as api_hc:
                        quota_before_s1 = (await api_hc.get("/api/v3/auth/me", headers=hdr_a)).json()["quota"]["shopee_requests_used"]

                    recorder.set_phase("tc_5_1_live_h2_search_1")
                    await modal.get_by_role("button", name="Tìm trên Shopee").click()
                    # Wait for candidates grid to populate
                    cand_btns = modal.locator('[data-testid^="candidate-"]')
                    await cand_btns.first.wait_for(state="visible", timeout=60000)
                    cand_count = await cand_btns.count()
                    assert cand_count >= 6, f"Expected >=6 Shopee H2 candidates, got {cand_count}"

                    async with httpx.AsyncClient(base_url=api_url, timeout=15.0) as api_hc:
                        quota_after_s1 = (await api_hc.get("/api/v3/auth/me", headers=hdr_a)).json()["quota"]["shopee_requests_used"]
                    assert quota_after_s1 > quota_before_s1, "Expected live Shopee Search #1 to charge quota"

                    # Search #2 (exact same parameters) -> MUST hit redis-cache with 0 quota charged!
                    recorder.set_phase("tc_5_1_live_h2_search_2_cache_hit")
                    await modal.get_by_role("button", name="Tìm trên Shopee").click()
                    await modal.get_by_test_id("redis-cache-badge").wait_for(state="visible", timeout=15000)

                    async with httpx.AsyncClient(base_url=api_url, timeout=15.0) as api_hc:
                        quota_after_s2 = (await api_hc.get("/api/v3/auth/me", headers=hdr_a)).json()["quota"]["shopee_requests_used"]
                    assert quota_after_s2 == quota_after_s1, (
                        f"redis-cache hit must deduct 0 quota ({quota_after_s1} -> {quota_after_s2})"
                    )

                    # Select 5 Shopee candidates + try clicking 6th -> blocked with max-5-warning
                    recorder.set_phase("tc_5_2_max_5_selection")
                    selected_5_ids: list[str] = []
                    for i in range(5):
                        btn = cand_btns.nth(i)
                        tid = (await btn.get_attribute("data-testid")) or ""
                        selected_5_ids.append(tid.replace("candidate-", ""))
                        await btn.click()

                    await modal.get_by_test_id("max-5-warning").wait_for(state="visible")
                    btn_6 = cand_btns.nth(5)
                    assert await btn_6.get_attribute("aria-disabled") == "true"
                    await btn_6.click(force=True)
                    assert await btn_6.get_attribute("aria-pressed") == "false"

                    # Screenshot #1: Matching Search Modal with redis-cache + 5/5 locked
                    match_shot = shots_dir / "01_matching_search_h2_cache_5_locked.png"
                    await page.screenshot(path=str(match_shot), full_page=False)
                    if brain_dir:
                        shutil.copy2(match_shot, brain_dir / "e2e_matching_h2_cache_1920x1080.png")

                    await modal.get_by_role("button", name="Lưu ghép (5/5)").click()
                    await modal.wait_for(state="hidden", timeout=15000)

                    # F5 reload & verify 5/5 persisted with 64-bit string IDs
                    recorder.set_phase("tc_5_2_f5_persist", allowed_statuses={401, 409})
                    await page.reload(wait_until="networkidle")
                    await page.get_by_label("Điều hướng chính").get_by_role("button", name="Ghép sản phẩm").click()
                    await page.get_by_placeholder("Tìm tên SP, mã sản phẩm...").fill(target_tiktok_product_id)
                    await page.locator("tr", has_text=target_tiktok_product_id).get_by_text("Đã ghép (5)").wait_for(
                        state="visible", timeout=10000
                    )

                    # Also verify API 409 MATCH_LIMIT_REACHED when saving 6 items & extract saved 5 products
                    async with httpx.AsyncClient(base_url=api_url, timeout=20.0) as api_hc:
                        tbl_after = (
                            await api_hc.get(
                                f"/api/v3/matching/table?page=1&page_size=20&search={target_tiktok_product_id}",
                                headers=hdr_a,
                            )
                        ).json()["items"]
                        saved_row = next(r for r in tbl_after if r["product_id"] == target_tiktok_product_id)
                        confirmed_5 = [m for m in saved_row["matches"] if m["status"] == "CONFIRMED"]
                        assert len(confirmed_5) == 5
                        assert all(isinstance(m["item_id"], str) and isinstance(m["shop_id"], str) for m in confirmed_5)

                        six_payload = [
                            {"item_id": m["item_id"], "shop_id": m["shop_id"], "title": m["title"]}
                            for m in confirmed_5
                        ] + [{"item_id": "2400081227999999999", "shop_id": "1067911943", "title": "6th item"}]
                        r_409_max5 = await api_hc.post(
                            f"/api/v3/matching/{target_tiktok_product_id}/save-matches",
                            headers=hdr_a,
                            json={"items": six_payload},
                        )
                        assert r_409_max5.status_code == 409
                        assert r_409_max5.json()["error"]["code"] == "MATCH_LIMIT_REACHED"

                    tc_results["TC-5.1"] = {
                        "status": "PASS",
                        "table_payload_bytes": len(tbl_res.content),
                        "search_1_quota_before": quota_before_s1,
                        "search_1_quota_after": quota_after_s1,
                        "search_2_cache_hit_quota_after": quota_after_s2,
                        "cache_hit_zero_quota": True,
                    }
                    tc_results["TC-5.2"] = {
                        "status": "PASS",
                        "crop_box_applied": True,
                        "confirmed_count_after_f5": 5,
                        "max_5_ui_and_409_blocked": True,
                        "id_types_str": True,
                    }

                    # =========================================================================
                    # TC-5.3: Studio REMOTE 409 Guard + Real FFmpeg Mix Android-Clean + A/B Preview
                    # =========================================================================
                    recorder.set_phase("tc_5_3_studio_mix_and_ab", allowed_statuses={409})
                    await page.get_by_label("Điều hướng chính").get_by_role("button", name="Video Mix Studio").click()
                    await page.get_by_role("heading", name="Video Mix Studio").wait_for(state="visible")

                    # Check REMOTE video disabled button + API 409 ASSET_NOT_DOWNLOADED
                    studio_search = page.get_by_placeholder("Tìm mã video, mô tả...")
                    await studio_search.fill(remote_vid_id)
                    await page.get_by_test_id(f"mix-disabled-{remote_vid_id}").wait_for(state="visible", timeout=10000)
                    async with httpx.AsyncClient(base_url=api_url, timeout=20.0) as api_hc:
                        presets_res = (await api_hc.get("/api/v3/studio/presets", headers=hdr_a)).json()
                        default_preset_id = presets_res["items"][0]["id"]
                        r_409_rem = await api_hc.post(
                            "/api/v3/studio/mix/apply-bulk",
                            headers=hdr_a,
                            json={"video_ids": [remote_vid_id], "preset_id": default_preset_id},
                        )
                        assert r_409_rem.status_code == 409, r_409_rem.text
                        assert r_409_rem.json()["error"]["code"] == "ASSET_NOT_DOWNLOADED"

                    # Mix downloaded video via UI -> ShopeeVideo.exe runs real FFmpeg Android-Clean
                    await studio_search.fill(sample_ec_vid)
                    studio_dl_row = page.locator("tr", has_text=sample_ec_vid)
                    await studio_dl_row.wait_for(state="visible")
                    await studio_dl_row.get_by_role("button", name="Mix", exact=True).click()
                    await studio_dl_row.get_by_text("Đã Mix", exact=True).wait_for(state="visible", timeout=120000)

                    # Open A/B Preview modal -> both <video> elements point to :17890
                    await studio_dl_row.get_by_title("Xem trước A/B cục bộ (:17890)").click()
                    ab_dlg = page.get_by_role("dialog")
                    await ab_dlg.wait_for(state="visible")
                    ab_orig = ab_dlg.get_by_test_id("ab-video-original")
                    ab_mix = ab_dlg.get_by_test_id("ab-video-mixed")
                    await ab_orig.wait_for(state="visible")
                    await ab_mix.wait_for(state="visible")
                    orig_src = await ab_orig.get_attribute("src")
                    mix_src = await ab_mix.get_attribute("src")
                    assert orig_src and ":17890/media/" in orig_src
                    assert mix_src and ":17890/media/" in mix_src

                    # Screenshot #2: Studio A/B Local Preview (:17890)
                    ab_shot = shots_dir / "02_studio_ab_preview_17890.png"
                    await page.screenshot(path=str(ab_shot), full_page=False)
                    if brain_dir:
                        shutil.copy2(ab_shot, brain_dir / "e2e_studio_ab_preview_1920x1080.png")

                    await page.keyboard.press("Escape")
                    await ab_dlg.wait_for(state="hidden", timeout=10000)

                    async with httpx.AsyncClient(base_url=api_url, timeout=20.0) as api_hc:
                        studio_data = (
                            await api_hc.get(f"/api/v3/studio/videos?search={sample_ec_vid}", headers=hdr_a)
                        ).json()
                        mixed_row = next(v for v in studio_data["items"] if v["video_id"] == sample_ec_vid)
                        mixed_asset_id = str(mixed_row["latest_render_asset_id"])
                        assert mixed_asset_id.startswith("rnd_")

                    async with httpx.AsyncClient(base_url=preview_url, timeout=15.0) as p_hc:
                        r_mix_206 = await p_hc.get(
                            f"/media/{mixed_asset_id}?token={preview_token}",
                            headers={"Range": "bytes=0-1023"},
                        )
                        assert r_mix_206.status_code == 206 and len(r_mix_206.content) == 1024

                    tc_results["TC-5.3"] = {
                        "status": "PASS",
                        "remote_409_asset_not_downloaded": True,
                        "mixed_asset_id": mixed_asset_id,
                        "ab_preview_17890_206_range": True,
                    }

                    # =========================================================================
                    # TC-6.2 Live Publish: NO_CART_BLOCKED, 5-Cart DRYRUN_OK, and EXACTLY 1 Real Video Publish (no cart) via ARQ Worker
                    # =========================================================================
                    recorder.set_phase("tc_6_2_live_publish_and_arq_worker")
                    async with httpx.AsyncClient(base_url=api_url, timeout=60.0) as api_hc:
                        # 1. Verify NO_CART_BLOCKED on Acc 1 (`no_cart_policy='block'`, `can_attach_cart=false`)
                        j_blk = await api_hc.post(
                            "/api/v3/publishing/jobs",
                            headers=hdr_a,
                            json={
                                "account_id": acc1_id,
                                "video_id": sample_ec_vid,
                                "local_asset_id": mixed_asset_id,
                                "caption": "Kiem tra chan khong gio",
                                "products": [],
                            },
                        )
                        assert j_blk.status_code == 201
                        ex_blk = await api_hc.post(
                            f"/api/v3/publishing/jobs/{j_blk.json()['id']}/execute?dry_run=true",
                            headers=hdr_a,
                        )
                        assert ex_blk.status_code == 200
                        assert ex_blk.json()["job"]["status"] == "FAILED"
                        assert ex_blk.json()["job"]["error_code"] == "NO_CART_BLOCKED"

                        # 2. Verify 5-Cart DRYRUN_OK on Acc 2 (`can_attach_cart=None`, zero post/create fired)
                        j_dry = await api_hc.post(
                            "/api/v3/publishing/jobs",
                            headers=hdr_a,
                            json={
                                "account_id": acc2_id,
                                "video_id": sample_ec_vid,
                                "local_asset_id": mixed_asset_id,
                                "caption": "Kiem tra dry-run 5 san pham #shopee",
                                "products": [
                                    {
                                        "item_id": m["item_id"],
                                        "shop_id": m["shop_id"],
                                        "title": m["title"],
                                    }
                                    for m in confirmed_5[:5]
                                ],
                            },
                        )
                        assert j_dry.status_code == 201
                        ex_dry = await api_hc.post(
                            f"/api/v3/publishing/jobs/{j_dry.json()['id']}/execute?dry_run=true",
                            headers=hdr_a,
                        )
                        assert ex_dry.status_code == 200
                        dry_json = ex_dry.json()
                        assert dry_json["ok"] is True, (
                            f"dry_run failed: status={dry_json['job'].get('status')} "
                            f"err={dry_json['job'].get('error_code')}:{dry_json['job'].get('error_message')}"
                        )
                        assert dry_json["job"]["status"] == "DRYRUN_OK"
                        dry_prods = dry_json["dry_run_payload"]["content"]["products"]
                        assert len(dry_prods) == 5
                        assert all(isinstance(p["item_id"], int) and isinstance(p["shop_id"], int) for p in dry_prods)

                        # Now run live check on Acc 2 to verify live cookie/permissions on Shopee
                        chk_2 = await api_hc.post(f"/api/v3/accounts/{acc2_id}/check-live", headers=hdr_a)
                        assert chk_2.status_code == 200
                        assert chk_2.json()["cookie_status"] == "LIVE"

                        # 3. EXACTLY 1 REAL VIDEO PUBLISH WITHOUT CART (`no_cart_policy='post_without_cart'`) via ARQ Worker
                        p_acc1 = await api_hc.patch(
                            f"/api/v3/accounts/{acc1_id}",
                            headers=hdr_a,
                            json={"no_cart_policy": "post_without_cart"},
                        )
                        assert p_acc1.status_code == 200

                        due_at = (datetime.now(UTC) - timedelta(seconds=5)).isoformat()
                        j_live = await api_hc.post(
                            "/api/v3/publishing/jobs",
                            headers=hdr_a,
                            json={
                                "account_id": acc1_id,
                                "video_id": sample_ec_vid,
                                "local_asset_id": mixed_asset_id,
                                "caption": "Video test kiem dinh V3 khong gio #review",
                                "products": [],
                                "scheduled_at": due_at,
                            },
                        )
                        assert j_live.status_code == 201, j_live.text
                        live_job_id = j_live.json()["id"]

                        # Trigger ARQ worker `run_publish_scheduler_tick` on real Redis queue DB 5
                        arq_pool = await create_pool(RedisSettings(host="127.0.0.1", port=6379, database=5))
                        try:
                            await arq_pool.enqueue_job("run_publish_scheduler_tick")
                        finally:
                            await arq_pool.aclose()

                        # Poll /publishing/overview until ARQ worker completes all 8 APIs (video_upload/01..08) -> PUBLISHED
                        pub_job: dict[str, Any] = {}
                        acc1_ov_today = 0
                        deadline = time.monotonic() + 180.0
                        while time.monotonic() < deadline:
                            g_res = await api_hc.get("/api/v3/publishing/overview", headers=hdr_a)
                            assert g_res.status_code == 200
                            ov_json = g_res.json()
                            pub_job = next((j for j in ov_json.get("jobs", []) if j["id"] == live_job_id), {})
                            acc1_ov = next((a for a in ov_json.get("accounts", []) if a["id"] == acc1_id), None)
                            acc1_ov_today = int(acc1_ov["published_today"]) if acc1_ov else 0
                            if pub_job.get("status") in ("PUBLISHED", "FAILED", "OUTCOME_UNKNOWN"):
                                break
                            await asyncio.sleep(1.5)

                        assert pub_job.get("status") == "PUBLISHED", (
                            f"Live 1-video publish did not reach PUBLISHED: status={pub_job.get('status')} "
                            f"checkpoint={pub_job.get('checkpoint')} err={pub_job.get('error_code')}:{pub_job.get('error_message')}"
                        )
                        assert acc1_ov_today == 1, f"Expected acc1 published_today == 1, got {acc1_ov_today}"
                        real_post_id = str(pub_job.get("published_post_id") or "")
                        assert real_post_id, "Expected non-empty real Shopee published_post_id"
                        transitions = await _inspect_publish_transitions(
                            repo_root, pg_app_async, user_a_id, live_job_id
                        )
                        checkpoints = [t["checkpoint"] for t in transitions]
                        for req_cp in (
                            "CLAIMED",
                            "PRECHECKED",
                            "UPLOAD_DISPATCHED",
                            "UPLOAD_RECEIPTED",
                            "REPORTED",
                            "PUBLISH_SENT",
                        ):
                            assert req_cp in checkpoints, f"Missing checkpoint {req_cp} in {transitions}"
                        assert any(
                            t["to_status"] == "PUBLISHED" and "Published successfully" in t["note"]
                            for t in transitions
                        ), f"Expected PUBLISHED transition note in {transitions}"

                    # Cleanup the 1 real test video on Shopee if desired (optional, record status)
                    async with httpx.AsyncClient(base_url=api_url, timeout=30.0) as api_hc:
                        del_live = await api_hc.delete(
                            f"/api/v3/accounts/{acc1_id}/videos/{real_post_id}",
                            headers=hdr_a,
                        )
                        live_cleanup_ok = del_live.status_code == 200 and bool(del_live.json().get("ok"))

                    tc_results["TC-6.2_live_publish"] = {
                        "status": "PASS",
                        "no_cart_blocked_verified": True,
                        "dryrun_ok_5_cart_verified": True,
                        "real_videos_published_count": 1,
                        "published_post_id": real_post_id,
                        "checkpoints_verified": checkpoints,
                        "executed_via_arq_worker_internal_rpc": True,
                        "cleanup_test_post_status": live_cleanup_ok,
                    }

                    # =========================================================================
                    # TC-6.1, TC-6.2 (plan_expires/OUTCOME_UNKNOWN/recovery) & TC-6.3 (Excel/SSRF)
                    # =========================================================================
                    extra_p6 = await _verify_tc_6_1_6_2_6_3(
                        repo_root=repo_root,
                        pg_app_async=pg_app_async,
                        pg_mig_sync=pg_mig_sync,
                        api_url=api_url,
                        user_b_id=user_b_id,
                        user_b_jwt=user_b_jwt,
                        admin_jwt=admin_jwt,
                    )
                    tc_results.update(extra_p6)

                    await ctx_a.close()
                finally:
                    await browser.close()

            await asyncio.sleep(0.2)
            oversized = [ev for ev in recorder.network_events if ev["payload_bytes"] >= 80 * 1024]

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
                )
                + "\n",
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
                )
                + "\n",
                encoding="utf-8",
            )
            (raw_dir / "ui_checks.json").write_text(
                json.dumps(
                    {
                        "viewport": "1920x1080",
                        "pages_verified": ["Kênh TikTok", "Thư viện video", "Ghép sản phẩm", "Video Mix Studio"],
                        "library_no_100k_no_views_dropdown": True,
                        "matching_crop_redis_cache_max_5": True,
                        "studio_remote_disabled_and_ab_17890": True,
                        "max_api_payload_bytes": max((ev["payload_bytes"] for ev in recorder.network_events), default=0),
                    },
                    indent=2,
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            (raw_dir / "tc_results.json").write_text(
                json.dumps(tc_results, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            (raw_dir / "playwright_r2.json").write_text(
                json.dumps(
                    {
                        "viewport": "1920x1080",
                        "total_requests": len(recorder.network_events),
                        "duplicate_requests": len(recorder.duplicate_details),
                        "console_errors_count": len(recorder.console_errors),
                        "tc_results": tc_results,
                    },
                    indent=2,
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )

            assert not oversized, f"Oversized API payloads >= 80KB: {oversized}"
            assert len(recorder.duplicate_details) == 0, f"Duplicate requests detected: {recorder.duplicate_details}"
            assert len(recorder.console_errors) == 0, f"Console/page errors detected: {recorder.console_errors}"
            print(
                f"[verify_phase_4_5_6] ALL PASS: TC-4.1..4.3 + TC-5.1..5.3 + TC-6.1..6.3 | "
                f"requests={len(recorder.network_events)} duplicates=0 console_errors=0"
            )
            return 0
        finally:
            for proc in reversed(procs):
                _kill_process_tree(proc)
            for fh in log_handles:
                with suppress(OSError):
                    fh.close()
            _assert_ports_released([args.vite_port, args.api_port, args.signer_port, args.preview_port], timeout_sec=10.0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Live Stack & Playwright E2E verifier for V3 Phase 4, 5 & 6.")
    parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[2]))
    parser.add_argument(
        "--attempt-dir",
        default=str(
            Path(__file__).resolve().parents[2] / ".qa_evidence" / "phase_3" / "integration_wave_3" / "attempt_1"
        ),
    )
    parser.add_argument("--log-subdir", default="06_r2_raw_logs")
    parser.add_argument("--brain-dir", default=None)
    parser.add_argument("--api-port", type=int, default=8102)
    parser.add_argument("--vite-port", type=int, default=5182)
    parser.add_argument("--signer-port", type=int, default=9091)
    parser.add_argument("--preview-port", type=int, default=17890)
    parser.add_argument(
        "--env-live",
        default=r"e:\PROJECT\SHOPEE VIDEO APP\ShopeeVideoStudio_Git\v3\.env.live_test.local",
    )
    args = parser.parse_args(argv)
    return asyncio.run(run_e2e(args))


if __name__ == "__main__":
    raise SystemExit(main())
