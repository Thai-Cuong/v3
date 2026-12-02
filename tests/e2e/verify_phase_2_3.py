"""Phase 2 & Phase 3 Integration & Live E2E Gate (TC-2.2..2.4, TC-3.1..3.4, TC-6.3) for Shopee Video Studio V3.

Starts an isolated live local stack against a freshly reset PostgreSQL 16 database (`svs_v3_qa_r2`),
dual Redis DB 5 (`:6379/5` noeviction + `:6380/5` allkeys-lru), real Signer Pool (`pool_server.py` on `:9091`),
FastAPI Uvicorn (`--workers 1 --loop auto --http httptools` on `:8102` as `svs_app` NOBYPASSRLS),
Vite (`:5182` proxying `/api/v3` & `/ws` to `:8102`), and a freshly compiled real `ShopeeVideo.exe`
running in an isolated AppData/LocalAppData sandbox on `:17890`, then drives real Chromium 1920x1080
via Playwright against 2 real Shopee accounts loaded directly from `.env.live_test.local`.

SECURITY: Never prints, logs, or writes raw cookie strings / `SPC_ST` / `SPC_EC` / `X-Local-Token`
to stdout, stderr, JSON artifacts, or screenshots.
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
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import redis.asyncio as aioredis
import websockets
from playwright.async_api import BrowserContext, Page, async_playwright
from playwright.async_api import Response as PwResponse

def _generate_valid_mp4_bytes(tmp_dir: Path) -> bytes:
    """Generate a genuine minimal MP4 container via ffmpeg so ffprobe validation passes."""
    out_mp4 = tmp_dir / "sample_valid.mp4"
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=240x320:d=0.4",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0 or not out_mp4.is_file():
        raise RuntimeError(f"ffmpeg failed to generate sample MP4:\n{proc.stdout}")
    return out_mp4.read_bytes()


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
            if mtype == "warning":
                self.console_errors.append({"phase": self.current_phase, "kind": "console.warning", "text": text})
                return
            if mtype == "error":
                is_browser_http_notice = text.startswith(
                    "Failed to load resource: the server responded with a status of "
                )
                if is_browser_http_notice and self.allowed_http_error_statuses:
                    for code in self.allowed_http_error_statuses:
                        if f"status of {code} " in text or text.endswith(f"status of {code}"):
                            self.expected_http_notices.append({"phase": self.current_phase, "text": text})
                            return
                self.console_errors.append({"phase": self.current_phase, "kind": "console.error", "text": text})

        page.on("console", on_console)

        async def on_response(resp: PwResponse) -> None:
            parsed = urlparse(resp.url)
            if not parsed.path.startswith("/api/v3/"):
                return
            path_with_query = parsed.path + (f"?{parsed.query}" if parsed.query else "")
            try:
                body_bytes = len(await resp.body())
            except Exception:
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
    signer_log = raw_dir / "signer_live_w2.log"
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
    api_env.update(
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
            "SIGNER_POOL_HOST": "127.0.0.1",
            "SIGNER_POOL_PORT": str(signer_port),
            "SIGNER_POOL_SECRET": signer_secret,
            "SMTP_HOST": "",
        }
    )
    api_log = raw_dir / "uvicorn_live_w2.log"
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

    vite_log = raw_dir / "vite_live_w2.log"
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
    exe_log = raw_dir / "shopeevideo_exe_live.log"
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


async def _seed_users_and_profiles(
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
                plan_code="vip2",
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
    """Run real `run_profile_prewarmer` against live Signer Pool & Shopee `/v3/shpsec/report` (`b1_len == 76`)."""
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


async def _seed_tc63_searchable_data(repo_root: Path, pg_app_async: str, user_a_id: str) -> None:
    sys.path.insert(0, str(repo_root / "backend"))
    from app.core.database import with_tenant_tx
    from app.models.tiktok import TiktokChannel, TiktokVideo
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
            ch = TiktokChannel(
                user_id=uid,
                handle="thoitrang_damxinh",
                display_name="Thời Trang Đầm Xinh",
                nickname="Đầm Dự Tiệc",
            )
            session.add(ch)
            await session.flush()
            session.add(
                TiktokVideo(
                    user_id=uid,
                    channel_id=ch.id,
                    video_id="7400000000000000001",
                    description="Đầm dự tiệc dáng ôm sang trọng",
                    local_status="REMOTE",
                    mix_status="NOT_DOWNLOADED",
                )
            )
            await session.commit()
    finally:
        await engine.dispose()


async def _seed_multipc_media_assets(
    repo_root: Path,
    pg_app_async: str,
    user_a_id: str,
    exe_machine_id: str,
    exe_asset_id: str,
    exe_asset_size: int,
    pcb_machine_id: str,
    pcb_asset_id: str,
) -> tuple[str, str]:
    sys.path.insert(0, str(repo_root / "backend"))
    from app.core.database import with_tenant_tx
    from app.models.studio import MediaAsset
    from app.models.tiktok import TiktokChannel, TiktokVideo
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import (
        AsyncSession,
        async_sessionmaker,
        create_async_engine,
    )

    uid = uuid.UUID(user_a_id)
    vid_a_id = "7400000000000001001"
    vid_b_id = "7400000000000001002"
    engine = create_async_engine(pg_app_async, future=True)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as session, with_tenant_tx(session, uid):
            ch = (
                await session.execute(select(TiktokChannel).where(TiktokChannel.user_id == uid).limit(1))
            ).scalar_one_or_none()
            if ch is None:
                ch = TiktokChannel(user_id=uid, handle="multipc_chan", display_name="MultiPC Channel")
                session.add(ch)
                await session.flush()

            session.add_all(
                [
                    TiktokVideo(
                        user_id=uid,
                        channel_id=ch.id,
                        video_id=vid_a_id,
                        description="Video PC A (ShopeeVideo.exe)",
                        local_status="DOWNLOADED",
                        mix_status="UNMIXED",
                        asset_id=exe_asset_id,
                    ),
                    TiktokVideo(
                        user_id=uid,
                        channel_id=ch.id,
                        video_id=vid_b_id,
                        description="Video PC B (Synthetic)",
                        local_status="DOWNLOADED",
                        mix_status="UNMIXED",
                        asset_id=pcb_asset_id,
                    ),
                    MediaAsset(
                        user_id=uid,
                        asset_id=exe_asset_id,
                        kind="SOURCE",
                        device_machine_id=exe_machine_id,
                        byte_size=exe_asset_size,
                    ),
                    MediaAsset(
                        user_id=uid,
                        asset_id=pcb_asset_id,
                        kind="SOURCE",
                        device_machine_id=pcb_machine_id,
                        byte_size=2048,
                    ),
                ]
            )
            await session.commit()
    finally:
        await engine.dispose()
    return vid_a_id, vid_b_id


async def _fetch_video_statuses(repo_root: Path, pg_app_async: str, user_a_id: str, video_ids: list[str]) -> dict[str, str]:
    sys.path.insert(0, str(repo_root / "backend"))
    from app.core.database import with_tenant_tx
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
            rows = (
                await session.execute(select(TiktokVideo).where(TiktokVideo.video_id.in_(video_ids)))
            ).scalars().all()
            return {r.video_id: r.local_status for r in rows}
    finally:
        await engine.dispose()


async def _seed_cancellable_job_for_account(
    repo_root: Path,
    pg_app_async: str,
    user_a_id: str,
    account_id: str,
) -> str:
    sys.path.insert(0, str(repo_root / "backend"))
    from app.core.database import with_tenant_tx
    from app.core.quota import vn_today
    from app.models.publishing import PublishJob
    from sqlalchemy.ext.asyncio import (
        AsyncSession,
        async_sessionmaker,
        create_async_engine,
    )

    uid = uuid.UUID(user_a_id)
    acc_uuid = uuid.UUID(account_id)
    engine = create_async_engine(pg_app_async, future=True)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as session, with_tenant_tx(session, uid):
            job = PublishJob(
                user_id=uid,
                account_id=acc_uuid,
                status="SCHEDULED",
                target_date=vn_today(),
            )
            session.add(job)
            await session.flush()
            return str(job.id)
    finally:
        await engine.dispose()


async def _get_publish_job_status(repo_root: Path, pg_app_async: str, user_a_id: str, job_id: str) -> str:
    sys.path.insert(0, str(repo_root / "backend"))
    from app.core.database import with_tenant_tx
    from app.models.publishing import PublishJob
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
            job = (
                await session.execute(select(PublishJob).where(PublishJob.id == uuid.UUID(job_id)))
            ).scalar_one()
            return str(job.status)
    finally:
        await engine.dispose()


async def _inspect_shopee_ledger(repo_root: Path, pg_app_async: str, user_a_id: str) -> list[dict[str, Any]]:
    sys.path.insert(0, str(repo_root / "backend"))
    from app.core.database import with_tenant_tx
    from app.models.quota import ApiUsageLedger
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
            rows = (
                await session.execute(
                    select(ApiUsageLedger)
                    .where(ApiUsageLedger.user_id == uid, ApiUsageLedger.provider == "shopee")
                    .order_by(ApiUsageLedger.created_at.asc())
                )
            ).scalars().all()
            return [
                {
                    "action": r.action,
                    "is_signed": bool(r.is_signed),
                    "status_code": r.status_code,
                    "latency_ms": r.latency_ms,
                }
                for r in rows
            ]
    finally:
        await engine.dispose()


async def _verify_tc_2_3_and_2_4(
    *,
    repo_root: Path,
    api_url: str,
    ws_base: str,
    internal_secret: str,
    user_a_id: str,
    user_a_jwt: str,
    exe_machine_id: str,
    recorder: NetworkAndConsoleRecorder,
) -> tuple[dict[str, Any], dict[str, Any]]:
    sys.path.insert(0, str(repo_root / "backend"))
    from app.services.tunnel_proxy_client import get_action_timeouts

    async with httpx.AsyncClient(base_url=api_url, timeout=30.0) as client:
        # TC-2.4a: 401 when missing/invalid X-Internal-Secret
        for bad_hdrs in ({}, {"X-Internal-Secret": "wrong-secret-value"}):
            r_disp = await client.post(
                "/internal/tunnel/dispatch",
                headers=bad_hdrs,
                json={"user_id": user_a_id, "action": "check_assets", "payload": {"asset_ids": []}},
            )
            assert r_disp.status_code == 401, f"Expected 401, got {r_disp.status_code}"
            r_emit = await client.post(
                "/internal/realtime/emit",
                headers=bad_hdrs,
                json={"user_id": user_a_id, "event": "desktop.status", "data": {}},
            )
            assert r_emit.status_code == 401, f"Expected 401, got {r_emit.status_code}"

        # Verify tiered timeout constants (35s http_proxy, 300s upload_cdn)
        assert get_action_timeouts("http_proxy") == (30.0, 45.0)
        assert get_action_timeouts("upload_cdn") == (300.0, 315.0)
        assert get_action_timeouts("check_assets") == (20.0, 35.0)

        int_hdr = {"X-Internal-Secret": internal_secret}

        # TC-2.3a: Live SSRF blocks through real ShopeeVideo.exe `http_proxy`
        blocked_urls = [
            "https://127.0.0.1/ssrf",
            "http://192.168.1.1/ssrf",
            "http://169.254.169.254/latest/meta-data",
            "https://evil.example.com/blocked",
        ]
        for bad_url in blocked_urls:
            ssrf_res = await client.post(
                "/internal/tunnel/dispatch",
                headers=int_hdr,
                json={
                    "user_id": user_a_id,
                    "target_machine_id": exe_machine_id,
                    "action": "http_proxy",
                    "payload": {
                        "method": "GET",
                        "url": bad_url,
                        "headers": [["Accept", "application/json"]],
                        "tls_profile": "okhttp4_h1",
                        "follow_redirects": False,
                        "timeout_sec": 10,
                    },
                },
            )
            assert ssrf_res.status_code == 502, f"Expected 502 SSRF reject for {bad_url}, got {ssrf_res.status_code}"

        # TC-2.3b: Live H1 and H2 (gzip + set_cookies) against real Shopee public endpoint through ShopeeVideo.exe
        h1_res = await client.post(
            "/internal/tunnel/dispatch",
            headers=int_hdr,
            json={
                "user_id": user_a_id,
                "target_machine_id": exe_machine_id,
                "action": "http_proxy",
                "payload": {
                    "method": "GET",
                    "url": "https://mall.shopee.vn/api/v4/account/basic/get_account_info",
                    "headers": [
                        ["Accept", "application/json"],
                        ["Accept-Encoding", "gzip"],
                        ["User-Agent", "okhttp/3.12.4 app_type=1 platform=native_android os_ver=34 appver=38527"],
                    ],
                    "tls_profile": "okhttp4_h1",
                    "follow_redirects": False,
                    "timeout_sec": 20,
                },
            },
        )
        assert h1_res.status_code == 200, h1_res.text
        h1_data = h1_res.json()["data"]
        assert h1_data["status_code"] == 200
        h1_json = json.loads(base64.b64decode(h1_data["body_b64"]).decode("utf-8"))
        assert isinstance(h1_json, dict)
        assert isinstance(h1_data.get("set_cookies"), list)

        h2_res = await client.post(
            "/internal/tunnel/dispatch",
            headers=int_hdr,
            json={
                "user_id": user_a_id,
                "target_machine_id": exe_machine_id,
                "action": "http_proxy",
                "payload": {
                    "method": "GET",
                    "url": "https://mall.shopee.vn/api/v4/account/basic/get_account_info",
                    "headers": [
                        ["Accept", "application/json"],
                        ["Accept-Encoding", "gzip"],
                        ["User-Agent", "okhttp/4.12.0"],
                    ],
                    "tls_profile": "okhttp4_h2",
                    "follow_redirects": False,
                    "timeout_sec": 20,
                },
            },
        )
        assert h2_res.status_code == 200, h2_res.text
        h2_data = h2_res.json()["data"]
        assert h2_data["status_code"] == 200
        h2_json = json.loads(base64.b64decode(h2_data["body_b64"]).decode("utf-8"))
        assert isinstance(h2_json, dict)

        # TC-2.4b: Connect hanging secondary PC to verify 504 DESKTOP_RPC_TIMEOUT & /internal/realtime/emit
        recorder.set_phase("tc_2_4_timeout_probe")
        pair_resp = await client.post("/api/v3/desktop/pair-code", headers={"Authorization": f"Bearer {user_a_jwt}"})
        assert pair_resp.status_code == 200
        pc_b_code = pair_resp.json()["pair_code"]
        ex_b = await client.post(
            "/api/v3/desktop/pair/exchange",
            json={"pair_code": pc_b_code, "machine_id": "pc-timeout-probe", "hostname": "TIMEOUT-PROBE-PC"},
        )
        assert ex_b.status_code == 200
        tok_b = ex_b.json()["device_token"]

        async with websockets.connect(
            f"{ws_base}/ws/desktop",
            additional_headers={"Authorization": f"Bearer {tok_b}"},
        ) as ws_hang:
            async def _hang_loop() -> None:
                with suppress(Exception):
                    async for raw in ws_hang:
                        frame = json.loads(raw)
                        if frame.get("action") == "check_assets":
                            await ws_hang.send(json.dumps({"id": frame["id"], "ok": True, "data": {"assets": {}}}))
                        # Intentionally ignore `probe` to trigger timeout

            hang_task = asyncio.create_task(_hang_loop())
            try:
                await asyncio.sleep(0.25)
                timeout_res = await client.post(
                    "/internal/tunnel/dispatch",
                    headers=int_hdr,
                    json={
                        "user_id": user_a_id,
                        "target_machine_id": "pc-timeout-probe",
                        "action": "probe",
                        "payload": {"asset_id": "hang"},
                        "timeout_sec": 0.4,
                    },
                )
                assert timeout_res.status_code == 504, f"Expected 504 timeout, got {timeout_res.status_code}"
                assert timeout_res.json()["error"]["code"] == "DESKTOP_RPC_TIMEOUT"
            finally:
                hang_task.cancel()
                with suppress(asyncio.CancelledError):
                    await hang_task

        recorder.set_phase("tc_2_4_timeout_disconnect")
        await asyncio.sleep(1.2)
        recorder.set_phase("tc_2_4_timeout_delete")
        await client.delete("/api/v3/desktop/devices/pc-timeout-probe", headers={"Authorization": f"Bearer {user_a_jwt}"})
        await asyncio.sleep(0.8)

        emit_res = await client.post(
            "/internal/realtime/emit",
            headers=int_hdr,
            json={"user_id": user_a_id, "event": "accounts.updated", "data": {"source": "r2_e2e"}},
        )
        assert emit_res.status_code == 200 and emit_res.json()["ok"] is True

    return (
        {
            "status": "PASS",
            "ssrf_blocked": len(blocked_urls),
            "h1_status": h1_data["status_code"],
            "h2_status": h2_data["status_code"],
            "h1_set_cookies_count": len(h1_data.get("set_cookies") or []),
        },
        {
            "status": "PASS",
            "unauthorized_401": True,
            "http_proxy_timeout_30_45": True,
            "upload_cdn_timeout_300_315": True,
            "rpc_timeout_504": True,
            "realtime_emit_ok": True,
        },
    )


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
    ws_base = f"ws://127.0.0.1:{args.api_port}"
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

    with tempfile.TemporaryDirectory(prefix="svs_r2_w2_live_") as tmp_str:
        tmp_dir = Path(tmp_str)
        profiles_dir = tmp_dir / "profiles_r2"
        profiles_dir.mkdir(parents=True, exist_ok=True)
        desktop_roaming = tmp_dir / "appdata_roaming"
        desktop_local = tmp_dir / "appdata_local"
        desktop_roaming.mkdir(parents=True, exist_ok=True)
        desktop_local.mkdir(parents=True, exist_ok=True)
        exe_path = tmp_dir / "ShopeeVideo.exe"
        _build_desktop_exe(repo_root, exe_path)
        mp4_blob = _generate_valid_mp4_bytes(tmp_dir)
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

            user_a_email = "usera_w2@test.local"
            user_a_pass = "UserAW2Pass123!"
            user_b_email = "userb_w2@test.local"
            user_b_pass = "UserBW2Pass123!"
            admin_email = "admin_w2@test.local"
            admin_pass = "AdminW2Pass123!"

            ids = await _seed_users_and_profiles(
                repo_root, pg_app_async, user_a_email, user_a_pass, user_b_email, user_b_pass, admin_email, admin_pass
            )
            user_a_id = ids["user_a_id"]
            await _seed_tc63_searchable_data(repo_root, pg_app_async, user_a_id)

            async with httpx.AsyncClient(base_url=api_url, timeout=20.0) as api_hc:
                r_adm_login = await api_hc.post("/api/v3/auth/login", json={"email": admin_email, "password": admin_pass})
                assert r_adm_login.status_code == 200
                admin_jwt = r_adm_login.json()["access_token"]

                r_b_login = await api_hc.post("/api/v3/auth/login", json={"email": user_b_email, "password": user_b_pass})
                assert r_b_login.status_code == 200
                user_b_jwt = r_b_login.json()["access_token"]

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
                    recorder.set_phase("w2_login_user_a", allowed_statuses={401})
                    await page.goto(vite_url, wait_until="networkidle")
                    await page.get_by_test_id("login-email").fill(user_a_email)
                    await page.get_by_test_id("login-password").fill(user_a_pass)
                    await page.get_by_test_id("login-submit").click()
                    await page.get_by_label("Điều hướng chính").wait_for(state="visible")

                    # Obtain an independent API JWT for userA (never consume ctx_a's rotating svs_refresh cookie!)
                    async with httpx.AsyncClient(base_url=api_url, timeout=15.0) as api_hc:
                        r_tok_a = await api_hc.post(
                            "/api/v3/auth/login",
                            json={"email": user_a_email, "password": user_a_pass},
                        )
                        assert r_tok_a.status_code == 200
                        user_a_jwt = r_tok_a.json()["access_token"]

                    # =========================================================================
                    # TC-2.2: Pair real ShopeeVideo.exe via DesktopManagerModal + Preview :17890
                    # =========================================================================
                    recorder.set_phase("tc_2_2_pair_desktop_exe")
                    await page.get_by_test_id("topbar-desktop-button").click()
                    await page.get_by_test_id("desktop-modal").wait_for(state="visible")
                    await page.get_by_test_id("desktop-generate-pair-code").click()
                    await page.get_by_test_id("desktop-pair-code-copy").wait_for(state="visible")
                    pair_code = (await page.get_by_test_id("desktop-pair-code-value").inner_text()).strip()
                    assert len(pair_code) == 8, f"Unexpected pair code: {pair_code!r}"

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

                    # Wait for Topbar / Modal to flip Online (1 PC) via /ws/web realtime event
                    await page.get_by_test_id("topbar-desktop-button").get_by_text("Online (1 PC)").wait_for(
                        state="visible", timeout=15000
                    )
                    recorder.set_phase("tc_2_2_manual_refresh")
                    await page.get_by_test_id("desktop-refresh-btn").click()
                    await page.get_by_text("Online", exact=True).first.wait_for(state="visible", timeout=10000)

                    # Fetch live device list to obtain machine_id + ephemeral preview_token
                    async with httpx.AsyncClient(base_url=api_url, timeout=10.0) as api_hc:
                        dev_res = await api_hc.get("/api/v3/desktop/devices", headers={"Authorization": f"Bearer {user_a_jwt}"})
                        assert dev_res.status_code == 200
                        devs = dev_res.json()["items"]
                        assert len(devs) == 1 and devs[0]["online"] is True
                        exe_machine_id = devs[0]["machine_id"]
                        preview_token = devs[0]["preview_token"]
                        assert preview_token, "Expected non-empty ephemeral preview_token"

                    # Verify :17890 auth fail-closed (401) + valid X-Local-Token /local/import + 206 Range
                    async with httpx.AsyncClient(base_url=preview_url, timeout=10.0) as p_hc:
                        unauth_imp = await p_hc.post("/local/import", content=mp4_blob)
                        assert unauth_imp.status_code == 401
                        imp_res = await p_hc.post(
                            "/local/import",
                            headers={"X-Local-Token": preview_token, "Content-Type": "application/octet-stream"},
                            content=mp4_blob,
                        )
                        assert imp_res.status_code == 200, f"/local/import failed: {imp_res.status_code} {imp_res.text}"
                        exe_asset_id = imp_res.json()["asset_id"]

                        unauth_med = await p_hc.get(f"/media/{exe_asset_id}")
                        assert unauth_med.status_code == 401
                        med_206 = await p_hc.get(
                            f"/media/{exe_asset_id}?token={preview_token}",
                            headers={"Range": "bytes=0-15"},
                        )
                        assert med_206.status_code == 206 and med_206.content == mp4_blob[:16]

                    # Probe browser CORS from Vite origin (127.0.0.1:5182) against ShopeeVideo.exe (:17890)
                    cors_probe = await page.evaluate(
                        """async ({ previewUrl }) => {
                            try {
                                const r = await fetch(`${previewUrl}/health`);
                                const body = await r.json();
                                return { ok: r.ok, status: r.status, service: body.service || '' };
                            } catch (e) {
                                return { ok: false, error: String(e) };
                            }
                        }""",
                        {"previewUrl": preview_url},
                    )
                    cors_findings: list[str] = []
                    if not cors_probe.get("ok"):
                        cors_findings.append(
                            f"Browser CORS from {vite_url} to ShopeeVideo.exe {preview_url}/health failed: {cors_probe}"
                        )

                    await page.keyboard.press("Escape")

                    # Verify free plan enforces 429 DEVICE_LIMIT_REACHED on 2nd PC before upgrading to VIP2
                    pcb_machine_id = "pc-b-multipc-w2"
                    pcb_asset_id = "src_pcb_only_w2"
                    async with httpx.AsyncClient(base_url=api_url, timeout=15.0) as api_hc:
                        r_pc_free = await api_hc.post(
                            "/api/v3/desktop/pair-code", headers={"Authorization": f"Bearer {user_a_jwt}"}
                        )
                        assert r_pc_free.status_code == 200
                        ex_free_429 = await api_hc.post(
                            "/api/v3/desktop/pair/exchange",
                            json={
                                "pair_code": r_pc_free.json()["pair_code"],
                                "machine_id": pcb_machine_id,
                                "hostname": "MULTIPC-B",
                            },
                        )
                        assert ex_free_429.status_code == 429
                        assert ex_free_429.json()["error"]["code"] == "DEVICE_LIMIT_REACHED"

                    # Verify free plan enforces 429 ACCOUNT_LIMIT_REACHED after adding Acc 1 on UI
                    recorder.set_phase("tc_3_accounts_navigate_free")
                    await page.get_by_label("Điều hướng chính").get_by_role("button", name="Tài khoản Shopee").click()
                    await page.get_by_test_id("accounts-page").wait_for(state="visible")

                    recorder.set_phase("tc_3_add_acc_1")
                    await page.get_by_test_id("accounts-add-btn").click()
                    await page.get_by_test_id("account-form-modal").wait_for(state="visible")
                    await page.get_by_test_id("account-name-input").fill("Live Shop 1")
                    await page.get_by_test_id("account-cookie-input").fill(cookie_1)
                    await page.get_by_test_id("parse-cookie-spc-u").wait_for(state="visible")
                    assert uid_1 in await page.get_by_test_id("parse-cookie-spc-u").inner_text()
                    await page.get_by_test_id("account-form-submit").click()

                    modal_loc = page.get_by_test_id("account-form-modal")
                    err_loc = page.get_by_test_id("account-form-error")
                    deadline = time.monotonic() + 90.0
                    add_outcome = "timeout"
                    fallback_err_text = ""
                    while time.monotonic() < deadline:
                        if not await modal_loc.is_visible():
                            add_outcome = "created"
                            break
                        if await err_loc.is_visible():
                            add_outcome = "error"
                            fallback_err_text = (await err_loc.inner_text()).strip()
                            break
                        await asyncio.sleep(0.25)

                    integration_findings: list[str] = list(cors_findings)
                    if add_outcome == "created":
                        tc_results["tc_3_empty_prewarm_fallback_acc1"] = {
                            "status": "PASS",
                            "spc_u": uid_1,
                            "provisioned_on_demand": True,
                        }
                    else:
                        finding_msg = (
                            f"Empty prewarmed_profiles fallback POST /api/v3/accounts failed ({add_outcome}): "
                            f"{fallback_err_text}"
                        )
                        integration_findings.append(finding_msg)
                        tc_results["tc_3_empty_prewarm_fallback_acc1"] = {
                            "status": "FAIL",
                            "outcome": add_outcome,
                            "error": fallback_err_text,
                        }
                        raise RuntimeError(finding_msg)

                    await page.locator("tr", has_text=uid_1).wait_for(state="visible")

                    recorder.set_phase("tc_3_free_limit_429", allowed_statuses={429})
                    await page.get_by_test_id("accounts-add-btn").click()
                    await page.get_by_test_id("account-form-modal").wait_for(state="visible")
                    await page.get_by_test_id("account-name-input").fill("Live Shop 2 Free Blocked")
                    await page.get_by_test_id("account-cookie-input").fill(cookie_2)
                    await page.get_by_test_id("account-form-submit").click()
                    await page.get_by_test_id("account-form-error").wait_for(state="visible")
                    await page.keyboard.press("Escape")

                    # Admin upgrades userA -> vip2 (3 PCs, 3 Shopee accounts, 1000 daily units)
                    async with httpx.AsyncClient(base_url=api_url, timeout=15.0) as api_hc:
                        up_res = await api_hc.patch(
                            f"/api/v3/admin/users/{user_a_id}/plan",
                            headers={"Authorization": f"Bearer {admin_jwt}"},
                            json={"plan_code": "vip2"},
                        )
                        assert up_res.status_code == 200
                        acc_list_1 = (
                            await api_hc.get("/api/v3/accounts", headers={"Authorization": f"Bearer {user_a_jwt}"})
                        ).json()["items"]
                        acc1_id = acc_list_1[0]["id"]

                    # Multi-PC check_assets isolation (ShopeeVideo.exe + synthetic PC B) now on VIP2
                    recorder.set_phase("tc_2_2_multipc")
                    vid_a_id, vid_b_id = await _seed_multipc_media_assets(
                        repo_root,
                        pg_app_async,
                        user_a_id,
                        exe_machine_id,
                        exe_asset_id,
                        len(mp4_blob),
                        pcb_machine_id,
                        pcb_asset_id,
                    )

                    async with httpx.AsyncClient(base_url=api_url, timeout=10.0) as api_hc:
                        r_pc = await api_hc.post(
                            "/api/v3/desktop/pair-code", headers={"Authorization": f"Bearer {user_a_jwt}"}
                        )
                        b_code = r_pc.json()["pair_code"]
                        ex_b = await api_hc.post(
                            "/api/v3/desktop/pair/exchange",
                            json={"pair_code": b_code, "machine_id": pcb_machine_id, "hostname": "MULTIPC-B"},
                        )
                        assert ex_b.status_code == 200, f"VIP2 pair/exchange failed: {ex_b.status_code} {ex_b.text}"
                        tok_b = ex_b.json()["device_token"]

                    pcb_checks: list[list[str]] = []
                    pcb_actions: list[str] = []
                    async with websockets.connect(
                        f"{ws_base}/ws/desktop",
                        additional_headers={"Authorization": f"Bearer {tok_b}"},
                    ) as ws_b:
                        async def _serve_pcb() -> None:
                            with suppress(Exception):
                                async for raw in ws_b:
                                    frame = json.loads(raw)
                                    act = frame.get("action")
                                    if act == "check_assets":
                                        ids_list = list((frame.get("payload") or {}).get("asset_ids") or [])
                                        pcb_checks.append(ids_list)
                                        await ws_b.send(
                                            json.dumps(
                                                {
                                                    "id": frame["id"],
                                                    "ok": True,
                                                    "data": {"assets": {aid: 2048 for aid in ids_list}},
                                                }
                                            )
                                        )
                                    else:
                                        pcb_actions.append(str(act))
                                        await ws_b.send(json.dumps({"id": frame["id"], "ok": True, "data": {"ok": True}}))

                        pcb_task = asyncio.create_task(_serve_pcb())
                        try:
                            for _ in range(40):
                                if pcb_checks:
                                    break
                                await asyncio.sleep(0.05)
                            assert pcb_checks and pcb_checks[0] == [pcb_asset_id], f"Multi-PC leak: {pcb_checks}"

                            # Verify Vid A on ShopeeVideo.exe was NOT demoted when PC B ran check_assets
                            st_map = await _fetch_video_statuses(repo_root, pg_app_async, user_a_id, [vid_a_id, vid_b_id])
                            assert st_map[vid_a_id] == "DOWNLOADED" and st_map[vid_b_id] == "DOWNLOADED"

                            # Verify target_machine_id routing hits exact PC
                            async with httpx.AsyncClient(base_url=api_url, timeout=10.0) as api_hc:
                                d_a = await api_hc.post(
                                    "/internal/tunnel/dispatch",
                                    headers={"X-Internal-Secret": internal_secret},
                                    json={
                                        "user_id": user_a_id,
                                        "target_machine_id": exe_machine_id,
                                        "action": "check_assets",
                                        "payload": {"asset_ids": [exe_asset_id]},
                                    },
                                )
                                assert d_a.status_code == 200
                                assert d_a.json()["data"]["assets"].get(exe_asset_id, 0) == len(mp4_blob)
                                assert pcb_actions == []

                                d_b = await api_hc.post(
                                    "/internal/tunnel/dispatch",
                                    headers={"X-Internal-Secret": internal_secret},
                                    json={
                                        "user_id": user_a_id,
                                        "target_machine_id": pcb_machine_id,
                                        "action": "probe",
                                        "payload": {"asset_id": pcb_asset_id},
                                    },
                                )
                                assert d_b.status_code == 200
                                assert "probe" in pcb_actions
                        finally:
                            pcb_task.cancel()
                            with suppress(asyncio.CancelledError):
                                await pcb_task

                    recorder.set_phase("tc_2_2_multipc_disconnect")
                    await asyncio.sleep(1.2)
                    recorder.set_phase("tc_2_2_multipc_delete")
                    async with httpx.AsyncClient(base_url=api_url, timeout=10.0) as api_hc:
                        await api_hc.delete(
                            f"/api/v3/desktop/devices/{pcb_machine_id}",
                            headers={"Authorization": f"Bearer {user_a_jwt}"},
                        )
                    await asyncio.sleep(0.8)

                    tc_results["TC-2.2"] = {
                        "status": "FAIL" if cors_findings else "PASS",
                        "exe_machine_id": exe_machine_id,
                        "preview_17890_local_import_206": True,
                        "browser_cors_17890_from_vite": cors_probe,
                        "multipc_check_assets_isolated": True,
                        "target_machine_id_routing": True,
                    }

                    # =========================================================================
                    # TC-2.3 & TC-2.4: Live http_proxy H1/H2/SSRF + Internal RPC + Tiered Timeouts
                    # =========================================================================
                    recorder.set_phase("tc_2_3_2_4_internal_rpc")
                    tc_results["TC-2.3"], tc_results["TC-2.4"] = await _verify_tc_2_3_and_2_4(
                        repo_root=repo_root,
                        api_url=api_url,
                        ws_base=ws_base,
                        internal_secret=internal_secret,
                        user_a_id=user_a_id,
                        user_a_jwt=user_a_jwt,
                        exe_machine_id=exe_machine_id,
                        recorder=recorder,
                    )

                    # =========================================================================
                    # TC-3.1..TC-3.4: Live Shopee 2 Real Accounts + 409/429 Locks + UI Parity
                    # =========================================================================
                    # Reload UI after plan upgrade so quota strip refreshes to VIP 2 (3 acc)
                    recorder.set_phase("tc_3_reload_vip2", allowed_statuses={401})
                    await page.reload(wait_until="networkidle")
                    await page.get_by_label("Điều hướng chính").get_by_role("button", name="Tài khoản Shopee").click()
                    await page.get_by_test_id("accounts-page").wait_for(state="visible")

                    # Add Acc 2 on vip2 -> succeeds via live Qiling 76B
                    recorder.set_phase("tc_3_add_acc_2")
                    await page.get_by_test_id("accounts-add-btn").click()
                    await page.get_by_test_id("account-form-modal").wait_for(state="visible")
                    await page.get_by_test_id("account-name-input").fill("Live Shop 2")
                    await page.get_by_test_id("account-cookie-input").fill(cookie_2)
                    await page.get_by_test_id("account-form-submit").click()
                    await page.get_by_test_id("account-form-modal").wait_for(state="hidden", timeout=90000)
                    await page.locator("tr", has_text=uid_2).wait_for(state="visible")

                    async with httpx.AsyncClient(base_url=api_url, timeout=15.0) as api_hc:
                        acc_list_2 = (
                            await api_hc.get("/api/v3/accounts", headers={"Authorization": f"Bearer {user_a_jwt}"})
                        ).json()["items"]
                        acc2_row = next(a for a in acc_list_2 if a["spc_u"] == uid_2)
                        acc2_id = acc2_row["id"]
                        acc2_orig_profile = acc2_row["device_profile"]

                    tc_results["tc_3_empty_prewarm_fallback_acc2"] = {
                        "status": "PASS",
                        "spc_u": uid_2,
                        "device_profile": acc2_orig_profile,
                    }
                    # Verify real run_profile_prewarmer provisions 2 clean 76B profiles live on Shopee
                    prewarm_live = await _run_live_prewarmer(
                        repo_root,
                        pg_app_async,
                        args.signer_port,
                        signer_secret,
                        count=2,
                    )
                    assert prewarm_live["provisioned"] == 2 and prewarm_live["failed"] == 0 and prewarm_live["ready_after"] == 2, (
                        f"Live run_profile_prewarmer failed: {prewarm_live}"
                    )
                    tc_results["tc_prewarmer_live"] = prewarm_live

                    # Live Shopee check-live + full-precheck + sync + 5 Drawer tabs on Acc 1 (through ShopeeVideo.exe + Qiling 76B)
                    recorder.set_phase("tc_3_live_shopee_sync_and_drawer")
                    await page.get_by_test_id(f"account-row-open-{acc1_id}").click()
                    await page.get_by_test_id("account-detail-drawer").wait_for(state="visible")

                    await page.get_by_test_id("full-precheck").click()
                    await page.get_by_text("Kiểm tra toàn diện hoàn tất").first.wait_for(state="visible", timeout=60000)

                    await page.get_by_test_id("drawer-sync").click()
                    await page.get_by_text("Đã đồng bộ tài khoản (Sống)").first.wait_for(state="visible", timeout=90000)

                    # Verify Khóa giỏ badge & copy-cookie
                    assert "Khóa giỏ" in await page.get_by_test_id("drawer-panel-overview").inner_text()
                    await page.get_by_test_id("copy-cookie").click()
                    await page.get_by_text(f"Đã sao chép Cookie của UID {uid_1}").first.wait_for(state="visible")

                    # Visit Tab 2 (Performance), Tab 3 (Notifications), Tab 4 (Videos), Tab 5 (Read-Only Device)
                    await page.get_by_test_id("drawer-tab-performance").click()
                    await page.get_by_test_id("drawer-panel-performance").wait_for(state="visible")
                    await page.get_by_test_id("drawer-tab-notifications").click()
                    await page.get_by_test_id("drawer-panel-notifications").wait_for(state="visible")
                    await page.get_by_test_id("refresh-notifications").click()
                    await page.get_by_test_id("drawer-tab-videos").click()
                    await page.get_by_test_id("drawer-panel-videos").wait_for(state="visible")
                    await page.get_by_test_id("drawer-tab-device").click()
                    dev_tab = page.get_by_test_id("device-tab-readonly")
                    await dev_tab.wait_for(state="visible")
                    assert "76 bytes" in await dev_tab.inner_text()
                    assert "Chỉ đọc (Read-Only)" in await dev_tab.inner_text()
                    assert await dev_tab.locator("button, input, select, textarea").count() == 0

                    drawer_shot = shots_dir / "01_accounts_drawer_device_readonly.png"
                    await page.screenshot(path=str(drawer_shot), full_page=False)
                    if brain_dir:
                        shutil.copy2(drawer_shot, brain_dir / "e2e_accounts_drawer_1920x1080.png")

                    await page.keyboard.press("Escape")

                    # Also check-live on real Acc 2 via API/UI
                    row2 = page.locator("tr", has_text=uid_2)
                    await row2.get_by_role("button", name="Thao tác khác").click()
                    await page.get_by_role("button", name="Kiểm tra sống").click()
                    await page.get_by_text('Kiểm tra "Live Shop 2": Sống').first.wait_for(state="visible", timeout=60000)

                    # Verify ledger has 0 HTTP 400/431 across all live Shopee 4 header groups
                    ledger_rows = await _inspect_shopee_ledger(repo_root, pg_app_async, user_a_id)
                    assert len(ledger_rows) >= 8, f"Expected >=8 live Shopee requests in ledger, got {ledger_rows}"
                    bad_statuses = [r for r in ledger_rows if r["status_code"] in (400, 431) or r["status_code"] != 200]
                    assert not bad_statuses, f"Unexpected live Shopee status codes: {bad_statuses}"
                    assert any(r["is_signed"] for r in ledger_rows)
                    assert any(not r["is_signed"] for r in ledger_rows)

                    # TC-3.2 & TC-3.3: Duplicate workspace 409, cross-user 409, PATCH mismatch 409, Cooldown 24h & Admin Release
                    recorder.set_phase("tc_3_2_3_3_uid_locks", allowed_statuses={400, 409})
                    # Same user duplicate -> UI 409 SHOPEE_UID_DUPLICATE_IN_WORKSPACE
                    await page.get_by_test_id("accounts-add-btn").click()
                    await page.get_by_test_id("account-form-modal").wait_for(state="visible")
                    await page.get_by_test_id("account-name-input").fill("Dup Same Email")
                    await page.get_by_test_id("account-cookie-input").fill(cookie_1)
                    await page.get_by_test_id("parse-cookie-uid-warning").wait_for(state="visible")
                    await page.get_by_test_id("account-form-submit").click()
                    await page.get_by_test_id("account-form-error").wait_for(state="visible")
                    await page.keyboard.press("Escape")
                    await page.get_by_test_id("account-form-modal").wait_for(state="hidden", timeout=10000)

                    # PATCH Acc 1 with Acc 2's cookie -> UI 409 SHOPEE_UID_MISMATCH
                    row1 = page.locator("tr", has_text=uid_1)
                    await row1.get_by_role("button", name="Thao tác khác").click()
                    await page.get_by_role("button", name="Chỉnh sửa").click()
                    await page.get_by_test_id("account-form-modal").wait_for(state="visible")
                    await page.get_by_test_id("account-cookie-input").fill(cookie_2)
                    await page.get_by_test_id("account-form-submit").click()
                    await page.get_by_test_id("account-form-error").wait_for(state="visible", timeout=15000)
                    err_mismatch = await page.get_by_test_id("account-form-error").inner_text()
                    assert "khớp UID Shopee" in err_mismatch
                    await page.keyboard.press("Escape")
                    await page.get_by_test_id("account-form-modal").wait_for(state="hidden", timeout=10000)

                    # Cross-user 409 SHOPEE_UID_ALREADY_BOUND + SSRF test-proxy 400 + Cooldown 24h + Rebind
                    job_id_acc2 = await _seed_cancellable_job_for_account(repo_root, pg_app_async, user_a_id, acc2_id)
                    async with httpx.AsyncClient(base_url=api_url, timeout=30.0) as api_hc:
                        hdr_a = {"Authorization": f"Bearer {user_a_jwt}"}
                        hdr_b = {"Authorization": f"Bearer {user_b_jwt}"}

                        r_bound = await api_hc.post(
                            "/api/v3/accounts", headers=hdr_b, json={"name": "Cross User", "cookie": cookie_1}
                        )
                        assert r_bound.status_code == 409
                        assert r_bound.json()["error"]["code"] == "SHOPEE_UID_ALREADY_BOUND"
                        assert "use***@test.local" == r_bound.json()["error"]["details"]["owner_email_masked"]

                        r_ssrf_proxy = await api_hc.post(
                            "/api/v3/accounts/test-proxy",
                            headers=hdr_a,
                            json={"proxy_url": "http://127.0.0.1:8080"},
                        )
                        assert r_ssrf_proxy.status_code == 400

                        r_del2 = await api_hc.delete(f"/api/v3/accounts/{acc2_id}", headers=hdr_a)
                        assert r_del2.status_code == 200 and r_del2.json()["jobs_cancelled"] == 1
                        assert await _get_publish_job_status(repo_root, pg_app_async, user_a_id, job_id_acc2) == "CANCELLED"

                        # User B blocked by 24h cooldown
                        r_cool = await api_hc.post(
                            "/api/v3/accounts", headers=hdr_b, json={"name": "Cooldown Blocked", "cookie": cookie_2}
                        )
                        assert r_cool.status_code == 409 and r_cool.json()["error"]["code"] == "SHOPEE_UID_COOLDOWN"

                        # User A rebinds immediately & keeps exact device_profile_name
                        r_rebind = await api_hc.post(
                            "/api/v3/accounts", headers=hdr_a, json={"name": "Live Shop 2 Rebound", "cookie": cookie_2}
                        )
                        assert r_rebind.status_code == 201
                        assert r_rebind.json()["device_profile"] == acc2_orig_profile

                    # =========================================================================
                    # TC-6.3 Independent: Command Search unaccent_vi (`dam` -> `Đầm`), 39 Settings, Webhook SSRF
                    # =========================================================================
                    recorder.set_phase("tc_6_3_command_search_and_ssrf", allowed_statuses={409, 422})
                    await page.keyboard.press("/")
                    await page.get_by_test_id("command-palette").wait_for(state="visible")
                    await page.get_by_test_id("command-palette-input").fill("dam")
                    await page.get_by_text("Đầm dự tiệc dáng ôm sang trọng").wait_for(state="visible", timeout=10000)
                    await page.keyboard.press("Escape")

                    async with httpx.AsyncClient(base_url=api_url, timeout=15.0) as api_hc:
                        hdr_a = {"Authorization": f"Bearer {user_a_jwt}"}
                        s_schema = await api_hc.get("/api/v3/settings/schema", headers=hdr_a)
                        assert s_schema.status_code == 200 and s_schema.json()["total"] == 39
                        cur_settings = (await api_hc.get("/api/v3/settings", headers=hdr_a)).json()
                        rev = cur_settings["revision"]
                        p_ok = await api_hc.patch(
                            "/api/v3/settings",
                            headers=hdr_a,
                            json={"base_revision": rev, "changes": {"tiktok.default_video_count": 25}},
                        )
                        assert p_ok.status_code == 200
                        p_stale = await api_hc.patch(
                            "/api/v3/settings",
                            headers=hdr_a,
                            json={"base_revision": rev, "changes": {"tiktok.default_video_count": 30}},
                        )
                        assert p_stale.status_code == 409

                        for bad_hook in ("http://127.0.0.1:8000/hook", "http://169.254.169.254/latest/meta-data"):
                            r_wh = await api_hc.post(
                                "/api/v3/system/test-webhook", headers=hdr_a, json={"webhook_url": bad_hook}
                            )
                            assert r_wh.status_code == 422

                    tc_results["TC-6.3"] = {
                        "status": "PASS",
                        "unaccent_vi_dam_to_dam_viet": True,
                        "settings_39_optimistic_409": True,
                        "webhook_ssrf_422": True,
                    }

                    # =========================================================================
                    # Admin Tab UID Shopee Release -> User B claims UID 2 preserving 76B profile
                    # =========================================================================
                    ctx_adm: BrowserContext = await browser.new_context(viewport={"width": 1920, "height": 1080})
                    adm_page: Page = await ctx_adm.new_page()
                    recorder.attach(adm_page)
                    recorder.set_phase("tc_3_3_admin_uid_release", allowed_statuses={401})
                    await adm_page.goto(vite_url, wait_until="networkidle")
                    await adm_page.get_by_test_id("login-email").fill(admin_email)
                    await adm_page.get_by_test_id("login-password").fill(admin_pass)
                    await adm_page.get_by_test_id("login-submit").click()
                    await adm_page.get_by_label("Điều hướng chính").get_by_role("button", name="Quản trị").click()
                    await adm_page.get_by_test_id("admin-page").wait_for(state="visible")
                    await adm_page.get_by_test_id("admin-tab-uids").click()
                    await adm_page.get_by_test_id(f"admin-uid-release-{uid_2}").wait_for(state="visible")

                    admin_uid_shot = shots_dir / "02_admin_uid_shopee_release.png"
                    await adm_page.screenshot(path=str(admin_uid_shot), full_page=False)
                    if brain_dir:
                        shutil.copy2(admin_uid_shot, brain_dir / "e2e_desktop_admin_uid_1920x1080.png")

                    await adm_page.get_by_test_id(f"admin-uid-release-{uid_2}").click()
                    await adm_page.get_by_role("dialog").get_by_role("button", name="Xác nhận mở khóa").click()
                    await adm_page.locator("tr", has_text=uid_2).get_by_text("Đã gỡ liên kết").wait_for(
                        state="visible", timeout=15000
                    )

                    async with httpx.AsyncClient(base_url=api_url, timeout=20.0) as api_hc:
                        r_claim_b = await api_hc.post(
                            "/api/v3/accounts",
                            headers={"Authorization": f"Bearer {user_b_jwt}"},
                            json={"name": "UserB Claimed Acc2", "cookie": cookie_2},
                        )
                        assert r_claim_b.status_code == 201
                        assert r_claim_b.json()["device_profile"] == acc2_orig_profile

                    tc_results["TC-3.1"] = {
                        "status": "PASS",
                        "live_accounts_tested": 2,
                        "ledger_requests_count": len(ledger_rows),
                        "http_400_431_count": 0,
                        "can_attach_cart_false_badge": "Khóa giỏ",
                    }
                    tc_results["TC-3.2"] = {"status": "PASS", "free_429": True, "dup_409": True, "bound_409": True}
                    tc_results["TC-3.3"] = {
                        "status": "PASS",
                        "patch_mismatch_409": True,
                        "delete_cancels_jobs": True,
                        "cooldown_24h_409": True,
                        "admin_release_preserves_profile": True,
                    }
                    tc_results["TC-3.4"] = {
                        "status": "PASS",
                        "drawer_5_tabs": True,
                        "device_tab_readonly_zero_controls": True,
                        "copy_cookie_and_sync_ui": True,
                    }

                    await ctx_adm.close()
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
                        "desktop_online_1_pc_badge": True,
                        "accounts_drawer_5_tabs": True,
                        "device_tab_readonly": True,
                        "cart_badge_khoa_gio": True,
                        "admin_uid_tab": True,
                        "command_palette_unaccent_vi": True,
                        "browser_cors_17890_from_vite": cors_probe,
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
            assert not integration_findings, f"Wave 2 integration checks failed: {integration_findings}"
            assert not oversized, f"Oversized API payloads >= 80KB: {oversized}"
            assert len(recorder.duplicate_details) == 0, f"Duplicate requests detected: {recorder.duplicate_details}"
            assert len(recorder.console_errors) == 0, f"Console/page errors detected: {recorder.console_errors}"
            print(
                f"[verify_phase_2_3] ALL PASS: TC-2.2..2.4 + TC-3.1..3.4 + TC-6.3 | "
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
    parser = argparse.ArgumentParser(description="Live Stack & Playwright E2E verifier for V3 Phase 2 & 3.")
    parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[2]))
    parser.add_argument(
        "--attempt-dir",
        default=str(
            Path(__file__).resolve().parents[2] / ".qa_evidence" / "phase_2" / "integration_wave_2" / "attempt_1"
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
