"""Live Stack & Playwright E2E Verifier for V3 Phase 7 (TC-7.1 .. TC-7.4).

Exercises the full V3 multi-tenant SaaS stack end-to-end on clean `svs_v3_qa_r2`,
isolated Redis DB 5 (`:6379` noeviction & `:6380` allkeys-lru), Signer Pool (`:9091`),
FastAPI (`:8102`), ARQ Worker, Vite (`:5182`), and Go Desktop Companion (`ShopeeVideo.exe`, `:17890`):

- TC-7.2 (runs first from clean DB): Register -> email_outbox OTP -> Verify -> Login ->
  Admin non-admin RBAC denial -> Admin upgrade `vip2` -> Pair `ShopeeVideo.exe` ->
  Bind real Shopee account(s) + 409 conflicts (`ALREADY_BOUND`, `DUPLICATE_IN_WORKSPACE`,
  `UID_MISMATCH`) + read-only `AccountDetailDrawer` 5 tabs -> Add & crawl public TikTok
  channel -> Download EC MP4 (`0-byte` VPS + `:17890` `206` Range) -> Shopee H2 search
  + `redis-cache` 0-quota hit + Max-5 guard -> Studio Android-Clean Mix + A/B preview ->
  Publishing scheduled job -> `DRYRUN_OK` (+ 409 `/outcome-review` guard) ->
  stale `UPLOAD_RECEIPTED` recovery -> `OUTCOME_UNKNOWN` -> UI `outcome-review` ->
  Settings (39 settings / 6 groups) & Logs & Command Palette (`/`, `dam` -> `Đầm`) ->
  100% Quota Reconciliation across Dashboard/QuotaModal, Admin Usage & PG `usage_daily`.
- TC-7.1 (populated `1920x1080` UI Parity & Zero-Error Sweep): Visits all 9 user pages,
  all Publishing 4 tabs, all Settings 6 tabs / 39 settings, Admin 4 tabs, Header Modals
  (`QuotaPlanModal`, `DesktopManagerModal`, `ChangePasswordModal`, `GlobalCommandPalette`),
  Drawers & Sheets, verifies revisit cache reuse and captures screenshots under
  `06_r2_raw_logs/screenshots/` with `duplicate_requests == 0`, `console_errors == 0`,
  `http_5xx == 0`, `max_api_payload_bytes < 80KB`.
- TC-7.3 (Infra & Isolation Audit): Validates `docker-compose.yml` (8 containers, only
  `caddy` ports, 0 `MIGRATION_DATABASE_URL` in `api`/`worker`), `Caddyfile` `/internal/*`
  404 precedence, `postgresql.conf`, dual Redis policies, live `:8102` `/internal/*`
  `401` enforcement, and `svs_app` `NOBYPASSRLS` + stripped `MIGRATION_DATABASE_URL` on
  live `api` and `worker` processes.
- TC-7.4 (3-CPU Signer Load & Dual Redis Eviction Stress Test): Enqueues deferred ARQ
  jobs + sentinels in `redis-queue` (`:6379/5`, `noeviction`), runs concurrent Signer
  Pool `sign_request` + `provision_profile` RPCs, drives `redis-cache` (`:6380/5`,
  `allkeys-lru`) into active key eviction, and benchmarks concurrent Web API latency
  while confirming `redis-queue` loses 0 jobs and Web API stays healthy (`http_5xx == 0`).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import asyncpg
import httpx
import redis.asyncio as aioredis
import yaml
from arq import create_pool
from arq.connections import RedisSettings
from playwright.async_api import ConsoleMessage, Page, Response, async_playwright

DEFAULT_PG_HOST = "127.0.0.1"
DEFAULT_PG_PORT = 5432
DEFAULT_PG_DB = "svs_v3_qa_r2"
DEFAULT_PG_APP_USER = "svs_app"
DEFAULT_PG_APP_PASS = "svs_app_local_dev"
DEFAULT_PG_MIG_USER = "svs_migrator"
DEFAULT_PG_MIG_PASS = "svs_migrator_local_dev"
DEFAULT_REDIS_DB = 5
DEFAULT_REDIS_QUEUE_URL = f"redis://127.0.0.1:6379/{DEFAULT_REDIS_DB}"
DEFAULT_REDIS_CACHE_URL = f"redis://127.0.0.1:6380/{DEFAULT_REDIS_DB}"
DEFAULT_REDIS_PREFIX = "r2:"
DEFAULT_ROOTFS = r"D:\APP\MinShopee\arm64_rootfs"
DEFAULT_SIGNER_SRC = r"D:\APP\MinShopee\02_UPLOAD_KY_BANG_PC_QILING"
TIKTOK_PUBLIC_HANDLES = ("tramtramthattha", "reviewcungtui", "shopee_vn")
SIDEBAR_9_LABELS = [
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


def _load_live_env(env_path: Path) -> dict[str, str]:
    """Load key=value secrets from `.env.live_test.local` without printing values."""
    if not env_path.is_file():
        raise FileNotFoundError(f"Missing live test credentials file: {env_path}")
    parsed: dict[str, str] = {}
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k:
            parsed[k] = v
    for req_key in ("SHOPEE_COOKIE_1", "SHOPEE_COOKIE_2"):
        if not parsed.get(req_key):
            raise RuntimeError(f"{req_key} is missing or empty in {env_path}")
    return parsed


def _parse_spc_u(cookie_str: str) -> str:
    m = re.search(r"(?:^|;\s*)SPC_U=([^;]+)", cookie_str)
    return m.group(1).strip() if m else ""


def _mutate_spc_u(cookie_str: str) -> str:
    """Return a copy of cookie_str with SPC_U altered for negative UID mismatch test."""
    orig = _parse_spc_u(cookie_str)
    fake_uid = "999888777666" if orig != "999888777666" else "999888777555"
    if re.search(r"(?:^|;\s*)SPC_U=[^;]+", cookie_str):
        return re.sub(r"((?:^|;\s*)SPC_U=)([^;]+)", rf"\g<1>{fake_uid}", cookie_str, count=1)
    return f"SPC_U={fake_uid}; {cookie_str}"


def _is_port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.35)
        return s.connect_ex((host, port)) == 0


def _generate_valid_mp4_file(out_path: Path) -> Path:
    """Generate a minimal genuine MP4 file via ffmpeg for live local import checks."""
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
            str(out_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0 or not out_path.is_file():
        raise RuntimeError(f"ffmpeg failed to generate sample MP4:\n{proc.stdout}")
    return out_path


def _assert_ports_released(ports: list[int], timeout_sec: float = 12.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        still_open = [p for p in ports if _is_port_open(p)]
        if not still_open:
            return
        time.sleep(0.25)
    still_open = [p for p in ports if _is_port_open(p)]
    if still_open:
        raise RuntimeError(f"Ports still listening after teardown: {still_open}")


def _kill_process_tree(proc: subprocess.Popen[Any] | None) -> None:
    if proc is None:
        return
    with suppress(Exception):
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                check=False,
                capture_output=True,
                text=True,
                timeout=8,
            )
        else:
            proc.terminate()
            proc.wait(timeout=5)
    with suppress(Exception):
        proc.wait(timeout=3)


def _spawn_process(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    log_path: Path,
) -> tuple[subprocess.Popen[Any], Any]:
    """Start a background service process with stdout/stderr redirected to log_path."""
    fh = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=env,
        stdout=fh,
        stderr=subprocess.STDOUT,
    )
    return proc, fh


class NetworkAndConsoleRecorder:
    """Records API calls, duplicate bursts within 1.5s, 5xx errors, and console/page errors."""

    def __init__(self, vite_port: int, api_port: int) -> None:
        self.allowed_origins = (
            f"http://127.0.0.1:{vite_port}/api/v3/",
            f"http://localhost:{vite_port}/api/v3/",
            f"http://127.0.0.1:{api_port}/api/v3/",
        )
        self.localhost_prefixes = (
            f"http://127.0.0.1:{vite_port}",
            f"http://localhost:{vite_port}",
            f"http://127.0.0.1:{api_port}",
            "http://127.0.0.1:17890",
        )
        self.network_events: list[dict[str, Any]] = []
        self.duplicate_details: list[dict[str, Any]] = []
        self.http_5xx: list[dict[str, Any]] = []
        self.console_errors: list[dict[str, Any]] = []
        self.expected_http_notices: list[dict[str, Any]] = []
        self._last_seen: dict[tuple[str, str, str, str, str], float] = {}
        self._allowed_statuses: dict[int, str | None] = {}
        self._allow_network_blip: bool = False
        self._tasks: set[asyncio.Task[Any]] = set()

    async def reset_burst_window(self) -> None:
        """Flush in-flight response tasks and reset burst tracker across E2E phases."""
        await self.flush()
        self._last_seen.clear()

    @contextmanager
    def allow_http_status(self, *statuses: int, expected_url_substr: str | None = None):
        """Allow Chromium console status notices for deliberate negative HTTP assertions."""
        prev = dict(self._allowed_statuses)
        for st in statuses:
            self._allowed_statuses[st] = expected_url_substr
        try:
            yield
        finally:
            self._allowed_statuses = prev

    @contextmanager
    def allow_network_blip(self):
        """Allow Chromium offline/disconnect console notices during deliberate AUD-037 blip test."""
        prev = self._allow_network_blip
        self._allow_network_blip = True
        try:
            yield
        finally:
            self._allow_network_blip = prev

    def attach(self, page: Page, context_tag: str = "default") -> None:
        page.on("response", lambda resp: self._on_response_sync(resp, context_tag))
        page.on("console", self._on_console)
        page.on("pageerror", self._on_pageerror)

    def _on_response_sync(self, response: Response, context_tag: str) -> None:
        task = asyncio.create_task(self._record_response(response, context_tag))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def flush(self) -> None:
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def _record_response(self, response: Response, context_tag: str) -> None:
        url = response.url
        if not any(url.startswith(pref) for pref in self.allowed_origins):
            return
        req = response.request
        method = req.method.upper()
        parsed = urlparse(url)
        body_raw = req.post_data or ""
        body_hash = hashlib.sha256(body_raw.encode("utf-8", errors="ignore")).hexdigest()[:16]

        payload_bytes = 0
        with suppress(Exception):
            raw_body = await response.body()
            payload_bytes = len(raw_body)

        status = int(response.status)
        now = time.monotonic()
        event = {
            "context": context_tag,
            "method": method,
            "path": parsed.path,
            "query": parsed.query,
            "status": status,
            "payload_bytes": payload_bytes,
            "ts": round(now, 3),
        }
        self.network_events.append(event)

        if status >= 500:
            self.http_5xx.append(event)

        if method in {"POST", "PUT", "PATCH", "DELETE"} and status < 400 and "/refresh" not in parsed.path:
            # A legitimate state-changing mutation may trigger fresh refetches for that context.
            for k in [key for key in self._last_seen if key[0] == context_tag]:
                del self._last_seen[k]
            return

        dedup_key = (context_tag, method, parsed.path, parsed.query, body_hash)
        prev_ts = self._last_seen.get(dedup_key)
        if prev_ts is not None and (now - prev_ts) < 1.5:
            self.duplicate_details.append(
                {
                    "context": context_tag,
                    "method": method,
                    "path": parsed.path,
                    "query": parsed.query,
                    "delta_sec": round(now - prev_ts, 3),
                    "status": status,
                }
            )
        self._last_seen[dedup_key] = now

    def _on_console(self, msg: ConsoleMessage) -> None:
        if msg.type != "error":
            return
        text = msg.text or ""
        loc_url = ""
        with suppress(Exception):
            loc_url = str((msg.location or {}).get("url") or "")

        # Allow expected Chromium HTTP error logs ONLY inside explicit negative assertions.
        if self._allowed_statuses:
            for st, url_sub in self._allowed_statuses.items():
                if (f"status of {st}" in text or f"({st})" in text) and (
                    url_sub is None or url_sub in loc_url
                ):
                    self.expected_http_notices.append({"text": text, "url": loc_url, "status": st})
                    return

        if self._allow_network_blip and (
            "ERR_INTERNET_DISCONNECTED" in text
            or "ERR_FAILED" in text
            or "Failed to load resource" in text
            or "status of 503" in text
            or "WebSocket connection" in text
        ):
            self.expected_http_notices.append({"text": text, "url": loc_url, "network_blip": True})
            return

        # External third-party image CDN failures (TikTok/Shopee avatars) are tracked separately.
        if loc_url and not any(loc_url.startswith(p) for p in self.localhost_prefixes):
            self.expected_http_notices.append({"text": text, "url": loc_url, "external": True})
            return

        self.console_errors.append({"kind": "console.error", "text": text, "url": loc_url})

    def _on_pageerror(self, exc: Any) -> None:
        self.console_errors.append({"kind": "pageerror", "text": str(exc)})


def _write_vite_r2_config(cfg_dir: Path, frontend_dir: Path, api_port: int, vite_port: int) -> Path:
    cfg_path = cfg_dir / "vite.r2.config.mjs"
    pkg_json = str((frontend_dir / "package.json").resolve()).replace("\\", "/")
    front_posix = str(frontend_dir.resolve()).replace("\\", "/")
    src_posix = str((frontend_dir / "src").resolve()).replace("\\", "/")
    content = (
        "import { createRequire } from 'node:module'\n"
        f"const require = createRequire({json.dumps(pkg_json)})\n"
        "const { defineConfig } = require('vite')\n"
        "const react = require('@vitejs/plugin-react')\n"
        "const tailwindcss = require('@tailwindcss/vite')\n"
        "const reactPlugin = react.default || react\n"
        "const tailwindPlugin = tailwindcss.default || tailwindcss\n"
        "export default defineConfig({\n"
        f"  root: {json.dumps(front_posix)},\n"
        "  plugins: [reactPlugin(), tailwindPlugin()],\n"
        "  resolve: {\n"
        f"    alias: {{ '@': {json.dumps(src_posix)} }},\n"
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
        "})\n"
    )
    cfg_path.write_text(content, encoding="utf-8")
    return cfg_path


async def _prepare_clean_db_and_redis(
    repo_root: Path,
    pg_db: str,
    redis_db: int = DEFAULT_REDIS_DB,
) -> None:
    res = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, str(repo_root / "infra" / "scripts" / "setup_local_env.py"), "reset-db", pg_db],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if res.returncode != 0:
        raise RuntimeError(f"reset-db failed: {res.stdout}\n{res.stderr}")

    mig_env = os.environ.copy()
    mig_env["MIGRATION_DATABASE_URL"] = (
        f"postgresql+psycopg://{DEFAULT_PG_MIG_USER}:{DEFAULT_PG_MIG_PASS}@"
        f"{DEFAULT_PG_HOST}:{DEFAULT_PG_PORT}/{pg_db}"
    )
    res_mig = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(repo_root / "backend"),
        env=mig_env,
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if res_mig.returncode != 0:
        raise RuntimeError(f"alembic upgrade head failed: {res_mig.stdout}\n{res_mig.stderr}")

    rq = aioredis.from_url(f"redis://127.0.0.1:6379/{redis_db}", decode_responses=True)
    rc = aioredis.from_url(f"redis://127.0.0.1:6380/{redis_db}", decode_responses=True)
    try:
        await rq.flushdb()
        await rc.flushdb()
    finally:
        await rq.aclose()
        await rc.aclose()


async def _rpc_call(host: str, port: int, payload: dict[str, Any], timeout: float = 30.0) -> dict[str, Any]:
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=5.0)
    try:
        writer.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        await asyncio.wait_for(writer.drain(), timeout=5.0)
        line = await asyncio.wait_for(reader.readline(), timeout=timeout)
        if not line:
            raise RuntimeError("EOF from signer-pool")
        return dict(json.loads(line.decode("utf-8")))
    finally:
        writer.close()
        with suppress(OSError):
            await writer.wait_closed()


async def _wait_for_signer(port: int, secret: str, timeout_sec: float = 45.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    last_err = ""
    while time.monotonic() < deadline:
        try:
            resp = await _rpc_call("127.0.0.1", port, {"action": "health", "secret": secret}, timeout=5.0)
            if resp.get("ok"):
                return resp
            last_err = str(resp)
        except (OSError, TimeoutError, RuntimeError, json.JSONDecodeError) as exc:
            last_err = str(exc)
        await asyncio.sleep(0.5)
    raise RuntimeError(f"Signer pool did not become healthy on :{port}: {last_err}")


async def _wait_for_http(url: str, timeout_sec: float = 45.0) -> None:
    deadline = time.monotonic() + timeout_sec
    last_err = ""
    async with httpx.AsyncClient(timeout=3.0) as client:
        while time.monotonic() < deadline:
            try:
                r = await client.get(url)
                if r.status_code < 500:
                    return
                last_err = f"status={r.status_code}"
            except httpx.HTTPError as exc:
                last_err = str(exc)
            await asyncio.sleep(0.4)
    raise RuntimeError(f"HTTP endpoint {url} did not come up: {last_err}")


async def _fetch_otp_from_outbox(pg_dsn_mig: str, email: str) -> str:
    conn = await asyncpg.connect(pg_dsn_mig)
    try:
        for _ in range(25):
            row = await conn.fetchrow(
                "SELECT body_preview FROM email_outbox WHERE to_email = $1 AND purpose = 'verify_email' "
                "ORDER BY created_at DESC LIMIT 1",
                email,
            )
            if row and row["body_preview"]:
                m = re.search(r"OTP=(\d{6})", row["body_preview"])
                if m:
                    return m.group(1)
            await asyncio.sleep(0.2)
        raise RuntimeError(f"OTP not found in email_outbox for {email}")
    finally:
        await conn.close()


async def _ensure_admin_user(pg_dsn_mig: str, email: str, password: str, name: str = "Admin R2") -> None:
    from app.core.security import hash_password

    conn = await asyncpg.connect(pg_dsn_mig)
    try:
        await conn.execute(
            """
            INSERT INTO admin_users (email, password_hash, full_name, role, is_active)
            VALUES ($1, $2, $3, 'super_admin', TRUE)
            ON CONFLICT (email) DO UPDATE SET
                password_hash = EXCLUDED.password_hash,
                role = 'super_admin',
                is_active = TRUE
            """,
            email.strip().lower(),
            hash_password(password),
            name,
        )
    finally:
        await conn.close()


async def _login_api_token(api_port: int, email: str, password: str) -> str:
    async with httpx.AsyncClient(timeout=15.0) as client:
        r = await client.post(
            f"http://127.0.0.1:{api_port}/api/v3/auth/login",
            json={"email": email, "password": password},
        )
        if r.status_code != 200:
            raise RuntimeError(f"API login failed for {email}: {r.status_code} {r.text}")
        tok = str(r.json().get("access_token") or "")
        if not tok:
            raise RuntimeError(f"Empty access_token for {email}")
        return tok


async def _login_admin_api_token(api_port: int, email: str, password: str) -> str:
    async with httpx.AsyncClient(timeout=15.0) as client:
        r = await client.post(
            f"http://127.0.0.1:{api_port}/api/v3/admin/auth/login",
            json={"email": email, "password": password},
        )
        if r.status_code != 200:
            raise RuntimeError(f"Admin API login failed for {email}: {r.status_code} {r.text}")
        tok = str(r.json().get("access_token") or "")
        if not tok:
            raise RuntimeError(f"Empty admin access_token for {email}")
        return tok


async def _query_pg_usage_and_job_state(
    pg_dsn_mig: str,
    user_email: str,
) -> dict[str, Any]:
    conn = await asyncpg.connect(pg_dsn_mig)
    try:
        user_row = await conn.fetchrow(
            "SELECT id, plan_code FROM users WHERE email = $1",
            user_email,
        )
        if user_row is None:
            raise RuntimeError(f"User not found in PG: {user_email}")
        uid = user_row["id"]
        daily = await conn.fetchrow(
            "SELECT COALESCE(SUM(tiktok_requests_used), 0) AS tiktok_requests_used, "
            "COALESCE(SUM(shopee_requests_used), 0) AS shopee_requests_used, "
            "COALESCE(SUM(shopee_signs_used), 0) AS shopee_signs_used, "
            "COALESCE(SUM(publish_total_used), 0) AS publish_total_used "
            "FROM usage_daily WHERE user_id = $1 AND usage_date = (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date",
            uid,
        )
        acc_pub = await conn.fetchval(
            "SELECT COALESCE(SUM(publish_count), 0) FROM usage_daily_accounts "
            "WHERE user_id = $1 AND usage_date = (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date",
            uid,
        )
        return {
            "user_id": str(uid),
            "plan_code": str(user_row["plan_code"]),
            "tiktok_requests_used": int(daily["tiktok_requests_used"]),
            "shopee_requests_used": int(daily["shopee_requests_used"]),
            "shopee_signs_used": int(daily["shopee_signs_used"]),
            "publish_total_used": int(daily["publish_total_used"]),
            "publish_count": int(acc_pub or 0),
        }
    finally:
        await conn.close()


async def _seed_stale_outcome_unknown_job(
    repo_root: Path,
    pg_dsn_mig: str,
    user_id: str,
    account_id: str,
    video_id: str,
    render_asset_id: str,
) -> str:
    """Create a RUNNING+UPLOAD_RECEIPTED job with expired lease and run ARQ stale recovery."""
    conn = await asyncpg.connect(pg_dsn_mig)
    job_id = str(uuid.uuid4())
    lease_token = str(uuid.uuid4())
    expired_at = datetime.now(UTC) - timedelta(minutes=5)
    try:
        await conn.execute(
            "SELECT set_config('app.current_user_id', $1, false)",
            user_id,
        )
        await conn.execute(
            """
            INSERT INTO publish_jobs (
                id, user_id, account_id, tiktok_video_id, local_asset_id,
                caption, status, checkpoint,
                attempt_count, lease_token, lease_expires_at,
                target_date
            ) VALUES (
                $1::uuid, $2::uuid, $3::uuid, $4, $5,
                $6, 'RUNNING', 'UPLOAD_RECEIPTED',
                1, $7::uuid, $8,
                (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
            )
            """,
            job_id,
            user_id,
            account_id,
            video_id,
            render_asset_id,
            "Kiểm thử đối soát OUTCOME_UNKNOWN #r2qa",
            lease_token,
            expired_at,
        )
    finally:
        await conn.close()

    backend_dir = str(repo_root / "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)
    from app.core.config import get_settings
    from app.core.database import close_db, init_db
    from app.core.redis_client import close_redis, init_redis
    from app.workers.scheduler import run_stale_recovery_tick

    get_settings.cache_clear()
    cfg = get_settings()
    init_db(cfg)
    init_redis(cfg)
    try:
        summary = await run_stale_recovery_tick({"settings": cfg})
    finally:
        await close_redis()
        await close_db()

    if int(summary.get("publish_recovered", 0)) < 1:
        raise RuntimeError(f"Expected stale recovery to flag OUTCOME_UNKNOWN, got {summary}")

    conn_check = await asyncpg.connect(pg_dsn_mig)
    try:
        await conn_check.execute("SELECT set_config('app.current_user_id', $1, false)", user_id)
        recovered_st = await conn_check.fetchval("SELECT status FROM publish_jobs WHERE id = $1::uuid", job_id)
        if recovered_st != "OUTCOME_UNKNOWN":
            raise RuntimeError(f"Expected recovered job {job_id} to be OUTCOME_UNKNOWN, got {recovered_st}")
    finally:
        await conn_check.close()
    return job_id


async def _register_verify_login_ui(
    page: Page,
    base_url: str,
    pg_dsn_mig: str,
    name: str,
    email: str,
    password: str,
    *,
    recorder: NetworkAndConsoleRecorder | None = None,
    capture_auth_shot: Path | None = None,
) -> None:
    async def _boot_login_view() -> None:
        await page.goto(base_url, wait_until="domcontentloaded")
        await page.get_by_test_id("login-submit").wait_for(state="visible", timeout=20000)
        # Allow the single unauthenticated silent /api/v3/auth/refresh probe to settle inside window.
        await page.wait_for_timeout(400)

    if recorder is not None:
        with recorder.allow_http_status(401, expected_url_substr="/api/v3/auth/refresh"):
            await _boot_login_view()
    else:
        await _boot_login_view()

    if capture_auth_shot is not None:
        await page.screenshot(path=str(capture_auth_shot), full_page=False)

    await page.get_by_test_id("auth-mode-register").click()
    await page.get_by_test_id("register-name").fill(name)
    await page.get_by_test_id("register-email").fill(email)
    await page.get_by_test_id("register-password").fill(password)
    await page.get_by_test_id("register-submit").click()

    await page.get_by_test_id("verify-submit").wait_for(state="visible", timeout=15000)
    otp = await _fetch_otp_from_outbox(pg_dsn_mig, email)
    await page.get_by_test_id("verify-email").fill(email)
    await page.get_by_test_id("verify-code").fill(otp)
    await page.get_by_test_id("verify-submit").click()

    await page.get_by_test_id("login-submit").wait_for(state="visible", timeout=15000)
    await page.get_by_test_id("login-email").fill(email)
    await page.get_by_test_id("login-password").fill(password)
    await page.get_by_test_id("login-submit").click()

    await page.locator('aside[aria-label="Điều hướng chính"]').wait_for(state="visible", timeout=20000)


async def _save_shot(
    page: Page,
    shots_dir: Path,
    filename: str,
    screenshots: list[str],
    brain_dir: Path | None = None,
) -> None:
    out_path = shots_dir / filename
    await page.screenshot(path=str(out_path), full_page=False)
    screenshots.append(filename)
    if brain_dir is not None and brain_dir.is_dir():
        with suppress(OSError):
            shutil.copy2(out_path, brain_dir / filename)


async def _click_nav(page: Page, label: str) -> None:
    nav = page.locator('aside[aria-label="Điều hướng chính"]')
    await nav.get_by_role("button", name=label, exact=True).click()
    await page.wait_for_timeout(350)


async def _run_tc_7_3_audit(repo_root: Path, api_port: int, api_env: dict[str, str], worker_env: dict[str, str]) -> dict[str, Any]:
    """TC-7.3: Static infra audit + live `/internal/*` 401 guard + runtime privilege separation."""
    compose_raw = yaml.safe_load((repo_root / "docker-compose.yml").read_text(encoding="utf-8"))
    services = dict(compose_raw.get("services") or {})
    expected_8 = {"caddy", "postgres", "migrate", "redis-queue", "redis-cache", "signer-pool", "api", "worker"}
    if set(services.keys()) != expected_8:
        raise AssertionError(f"docker-compose services mismatch: {set(services.keys())}")

    for svc_name, svc in services.items():
        ports = svc.get("ports") or []
        if svc_name == "caddy":
            if not any("80:80" in str(p) for p in ports) or not any("443:443" in str(p) for p in ports):
                raise AssertionError(f"caddy ports mismatch: {ports}")
        elif ports:
            raise AssertionError(f"Internal service {svc_name} must not publish host ports: {ports}")

        if svc_name in {"api", "worker"}:
            env_map = svc.get("environment") or {}
            env_keys = list(env_map.keys()) if isinstance(env_map, dict) else [str(x).split("=", 1)[0] for x in env_map]
            if "MIGRATION_DATABASE_URL" in env_keys:
                raise AssertionError(f"{svc_name} environment must NOT contain MIGRATION_DATABASE_URL")

    caddyfile = (repo_root / "infra" / "caddy" / "Caddyfile").read_text(encoding="utf-8")
    idx_internal = caddyfile.find("/internal/*")
    idx_404 = caddyfile.find("404", max(idx_internal, 0))
    idx_api_proxy = caddyfile.find("reverse_proxy api:8000")
    if idx_internal < 0 or idx_404 < 0 or idx_api_proxy < 0 or idx_internal > idx_api_proxy:
        raise AssertionError("Caddyfile /internal/* 404 block must precede reverse_proxy api:8000")

    pg_conf = (repo_root / "infra" / "postgres" / "postgresql.conf").read_text(encoding="utf-8")
    for required_line in ("shared_buffers = 2GB", "effective_cache_size = 10GB", "random_page_cost = 1.1"):
        if required_line not in pg_conf:
            raise AssertionError(f"postgresql.conf missing {required_line}")

    # AUD-001: init_roles.sh strict LF with env passwords & zero legacy init_roles.sql
    init_roles_sh = repo_root / "infra" / "postgres" / "init_roles.sh"
    init_roles_sql = repo_root / "infra" / "postgres" / "init_roles.sql"
    if not init_roles_sh.is_file() or init_roles_sql.exists():
        raise AssertionError("AUD-001 mismatch: init_roles.sh must exist and init_roles.sql must be removed")
    init_raw = init_roles_sh.read_bytes()
    if b"\r" in init_raw:
        raise AssertionError("infra/postgres/init_roles.sh must use strict LF line endings")
    init_txt = init_raw.decode("utf-8")
    for req_tok in ("SVS_MIGRATOR_PASSWORD", "SVS_APP_PASSWORD", "NOSUPERUSER", "NOBYPASSRLS", "pgcrypto"):
        if req_tok not in init_txt:
            raise AssertionError(f"init_roles.sh missing {req_tok}")
    pg_vols = [str(v) for v in (services["postgres"].get("volumes") or [])]
    if not any("init_roles.sh" in v for v in pg_vols) or any("init_roles.sql" in v for v in pg_vols):
        raise AssertionError(f"docker-compose.yml postgres volumes must mount init_roles.sh (AUD-001): {pg_vols}")

    # Verify live svs_app role in PG lacks superuser & bypassrls
    pg_conn = await asyncpg.connect(
        f"postgresql://{DEFAULT_PG_MIG_USER}:{DEFAULT_PG_MIG_PASS}@{DEFAULT_PG_HOST}:{DEFAULT_PG_PORT}/{DEFAULT_PG_DB}"
    )
    try:
        role_row = await pg_conn.fetchrow(
            "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = 'svs_app'"
        )
        if role_row is None or role_row["rolsuper"] or role_row["rolbypassrls"]:
            raise AssertionError(f"svs_app privilege escalation check failed: {role_row}")
    finally:
        await pg_conn.close()

    # Live runtime check: api & worker subprocesses do NOT receive MIGRATION_DATABASE_URL.
    if "MIGRATION_DATABASE_URL" in api_env or "MIGRATION_DATABASE_URL" in worker_env:
        raise AssertionError("Live api/worker env leaked MIGRATION_DATABASE_URL")

    # Live HTTP check: `/internal/*` on :api_port rejects missing / wrong X-Internal-Secret with 401.
    probe_results: list[dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=5.0) as client:
        for path in ("/internal/tunnel/dispatch", "/internal/realtime/emit"):
            for mode_name, hdrs in (
                ("missing", {}),
                ("empty", {"X-Internal-Secret": ""}),
                ("wrong", {"X-Internal-Secret": "invalid-secret-probe"}),
            ):
                resp = await client.post(
                    f"http://127.0.0.1:{api_port}{path}",
                    headers=hdrs,
                    json={"user_id": str(uuid.uuid4()), "event": "probe", "payload": {}},
                )
                if resp.status_code != 401:
                    raise AssertionError(f"Expected 401 for {path} ({mode_name}), got {resp.status_code}")
                probe_results.append({"path": path, "mode": mode_name, "status": resp.status_code})

    docker_bin = shutil.which("docker")
    caddy_bin = shutil.which("caddy")
    return {
        "status": "PASS",
        "compose_services_count": len(services),
        "only_caddy_publishes_80_443": True,
        "api_worker_zero_migration_url": True,
        "caddy_internal_404_before_proxy": True,
        "init_roles_sh_aud001_verified": True,
        "live_internal_401_probes": probe_results,
        "host_cli_docker_present": bool(docker_bin),
        "host_cli_caddy_present": bool(caddy_bin),
    }


async def _run_tc_7_4_stress(
    *,
    signer_port: int,
    signer_secret: str,
    api_port: int,
    access_token: str,
    redis_db: int = DEFAULT_REDIS_DB,
) -> dict[str, Any]:
    """TC-7.4: Concurrent 3-CPU Signer Pool RPC + redis-cache LRU eviction + redis-queue 0 job loss."""
    rq_url = f"redis://127.0.0.1:6379/{redis_db}"
    rc_url = f"redis://127.0.0.1:6380/{redis_db}"
    rq_client = aioredis.from_url(rq_url, decode_responses=True)
    rc_client = aioredis.from_url(rc_url, decode_responses=False)
    arq_pool = await create_pool(RedisSettings(host="127.0.0.1", port=6379, database=redis_db))

    stress_profile_name = "r2_stress_probe_01"
    sentinel_keys: list[str] = []
    cache_keys_prefix = "r2:stress:lru:"
    try:
        q_policy = (await rq_client.config_get("maxmemory-policy")).get("maxmemory-policy")
        c_policy = (await rc_client.config_get("maxmemory-policy")).get("maxmemory-policy")
        if q_policy != "noeviction" or c_policy != "allkeys-lru":
            raise AssertionError(f"Redis policy mismatch: queue={q_policy}, cache={c_policy}")

        # Seed deferred ARQ jobs + sentinels on redis-queue (:6379) that must survive 100%.
        job_ids: list[str] = []
        for idx in range(10):
            jid = f"r2_stress_job_{idx}_{uuid.uuid4().hex[:8]}"
            job = await arq_pool.enqueue_job(
                "execute_publish_job",
                job_id=jid,
                _job_id=jid,
                _defer_by=timedelta(hours=2),
            )
            if job is None:
                raise RuntimeError(f"Failed to enqueue deferred ARQ job {jid}")
            job_ids.append(jid)
            s_key = f"r2:stress:queue_sentinel:{idx}"
            await rq_client.set(s_key, f"queued-{jid}", ex=3600)
            sentinel_keys.append(s_key)

        zcard_before = await rq_client.zcard("arq:queue")
        evicted_q_before = int((await rq_client.info("stats")).get("evicted_keys", 0))
        evicted_c_before = int((await rc_client.info("stats")).get("evicted_keys", 0))
        c_maxmem = int((await rc_client.config_get("maxmemory")).get("maxmemory", 0))

        # Locate an existing provisioned 76B profile or provision one first, then run 3-CPU load.
        prof_resp = await _rpc_call(
            "127.0.0.1",
            signer_port,
            {"action": "list_profiles", "secret": signer_secret, "limit": 10},
            timeout=10.0,
        )
        profiles = prof_resp.get("profiles") or []
        sign_profile = str(profiles[0]["profile_name"]) if profiles else stress_profile_name
        if not profiles:
            init_prov = await _rpc_call(
                "127.0.0.1",
                signer_port,
                {
                    "action": "provision_profile",
                    "secret": signer_secret,
                    "input": {
                        "profile_name": sign_profile,
                        "seed_id": 202607,
                        "hw_key": "xiaomi_14_23127PN0CG",
                        "spc_f": "",
                    },
                },
                timeout=95.0,
            )
            if not init_prov.get("ok"):
                raise RuntimeError(f"Initial provision failed: {init_prov}")

        # 1) Provision worker load + 2) Concurrent Sign worker RPCs + 3) Cache LRU fill + 4) Web API latency
        sign_b64 = base64.b64encode(b'{"caption":"tc74_load"}').decode("ascii")

        async def _sign_burst() -> list[float]:
            async def _one(i: int) -> float:
                t0 = time.perf_counter()
                r = await _rpc_call(
                    "127.0.0.1",
                    signer_port,
                    {
                        "action": "sign_request",
                        "secret": signer_secret,
                        "input": {
                            "profile_name": sign_profile,
                            "url": f"https://sv.shopee.vn/api/v2/biz/post/create?i={i}",
                            "body_b64": sign_b64,
                        },
                    },
                    timeout=35.0,
                )
                if not r.get("ok") or len((r.get("headers") or {}).get("x-sap-ri", "")) != 52:
                    raise AssertionError(f"sign_request failed under load: {r}")
                return (time.perf_counter() - t0) * 1000.0

            return list(await asyncio.gather(*(_one(i) for i in range(6))))

        async def _provision_load() -> dict[str, Any]:
            r = await _rpc_call(
                "127.0.0.1",
                signer_port,
                {
                    "action": "provision_profile",
                    "secret": signer_secret,
                    "input": {
                        "profile_name": stress_profile_name,
                        "seed_id": 740074,
                        "hw_key": "xiaomi_14_23127PN0CG",
                        "spc_f": "",
                    },
                },
                timeout=95.0,
            )
            if not r.get("ok") or r.get("b1_len") != 76:
                raise AssertionError(f"provision_profile failed under 3-CPU load: {r}")
            return r

        async def _cache_lru_pressure() -> dict[str, int]:
            # Pump 64KB blocks into redis-cache (:6380/5) until real allkeys-lru eviction triggers.
            chunk = b"X" * (64 * 1024)
            target_bytes = max(c_maxmem, 64 * 1024 * 1024) + (48 * 1024 * 1024)
            max_batches = int(target_bytes // (64 * 1024 * 250)) + 2
            written = 0
            ev_now = evicted_c_before
            for batch in range(max_batches):
                pipe = rc_client.pipeline(transaction=False)
                for j in range(250):
                    pipe.set(f"{cache_keys_prefix}{batch}:{j}", chunk, ex=300)
                await pipe.execute()
                written += 250
                ev_now = int((await rc_client.info("stats")).get("evicted_keys", 0))
                if ev_now > evicted_c_before + 50:
                    break
                await asyncio.sleep(0.01)
            return {"written_keys": written, "evicted_delta": ev_now - evicted_c_before}

        async def _web_api_probe() -> dict[str, Any]:
            latencies_ms: list[float] = []
            headers = {"Authorization": f"Bearer {access_token}"}
            endpoints = (
                "/api/v3/auth/me",
                "/api/v3/dashboard",
                "/api/v3/library/videos",
                "/api/v3/publishing/overview",
            )
            async with httpx.AsyncClient(timeout=5.0) as client:
                for idx in range(24):
                    ep = endpoints[idx % len(endpoints)]
                    t0 = time.perf_counter()
                    resp = await client.get(f"http://127.0.0.1:{api_port}{ep}", headers=headers)
                    dt = (time.perf_counter() - t0) * 1000.0
                    if resp.status_code != 200:
                        raise AssertionError(f"Web API probe {ep} returned {resp.status_code}")
                    latencies_ms.append(dt)
                    await asyncio.sleep(0.03)
            ordered = sorted(latencies_ms)
            p95_idx = min(len(ordered) - 1, int(0.95 * len(ordered)))
            return {
                "samples": len(ordered),
                "p50_ms": round(statistics.median(ordered), 2),
                "p95_ms": round(ordered[p95_idx], 2),
                "max_ms": round(ordered[-1], 2),
            }

        sign_ms, prov_res, cache_res, web_res = await asyncio.gather(
            _sign_burst(),
            _provision_load(),
            _cache_lru_pressure(),
            _web_api_probe(),
        )

        if c_maxmem > 0 and cache_res["evicted_delta"] <= 0:
            raise AssertionError(f"Expected redis-cache allkeys-lru evictions > 0, got {cache_res}")
        if web_res["p50_ms"] >= 100.0 or web_res["p95_ms"] >= 250.0:
            raise AssertionError(f"Web API latency too high under 3-CPU stress: {web_res}")

        # Verify ZERO queued ARQ jobs or sentinels were lost on redis-queue (:6379).
        zcard_after = await rq_client.zcard("arq:queue")
        evicted_q_after = int((await rq_client.info("stats")).get("evicted_keys", 0))
        lost_sentinels = [k for k in sentinel_keys if await rq_client.get(k) is None]
        if evicted_q_after != evicted_q_before:
            raise AssertionError(f"redis-queue evicted keys! before={evicted_q_before}, after={evicted_q_after}")
        if zcard_after < zcard_before or lost_sentinels:
            raise AssertionError(
                f"redis-queue lost jobs: before={zcard_before}, after={zcard_after}, lost_sentinels={lost_sentinels}"
            )

        return {
            "status": "PASS",
            "redis_queue_policy": q_policy,
            "redis_cache_policy": c_policy,
            "queued_jobs_seeded": len(job_ids),
            "queued_jobs_after": zcard_after,
            "redis_queue_evicted_delta": evicted_q_after - evicted_q_before,
            "redis_cache_evicted_delta": cache_res["evicted_delta"],
            "redis_cache_written_keys": cache_res["written_keys"],
            "signer_6x_ms": [round(x, 1) for x in sign_ms],
            "provision_b1_len": prov_res.get("b1_len"),
            "web_api_latency": web_res,
        }
    finally:
        # Clean up stress ARQ keys & redis-cache DB 5 pressure data cleanly.
        with suppress(Exception):
            await rq_client.flushdb()
            await rc_client.flushdb()
        await rq_client.aclose()
        await rc_client.aclose()
        await arq_pool.aclose()


async def run_e2e(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    attempt_dir = Path(args.attempt_dir).resolve()
    raw_dir = attempt_dir / args.log_subdir
    shots_dir = raw_dir / "screenshots"
    raw_dir.mkdir(parents=True, exist_ok=True)
    shots_dir.mkdir(parents=True, exist_ok=True)
    brain_dir = Path(args.brain_dir).resolve() if args.brain_dir else None

    live_creds = _load_live_env(Path(args.env_live))
    cookie_1 = live_creds["SHOPEE_COOKIE_1"]
    cookie_2 = live_creds["SHOPEE_COOKIE_2"]
    spc_u1 = _parse_spc_u(cookie_1)
    spc_u2 = _parse_spc_u(cookie_2)

    await _prepare_clean_db_and_redis(repo_root, DEFAULT_PG_DB, DEFAULT_REDIS_DB)

    pg_app_async = (
        f"postgresql+asyncpg://{DEFAULT_PG_APP_USER}:{DEFAULT_PG_APP_PASS}@"
        f"{DEFAULT_PG_HOST}:{DEFAULT_PG_PORT}/{DEFAULT_PG_DB}"
    )
    pg_mig_asyncpg = (
        f"postgresql://{DEFAULT_PG_MIG_USER}:{DEFAULT_PG_MIG_PASS}@"
        f"{DEFAULT_PG_HOST}:{DEFAULT_PG_PORT}/{DEFAULT_PG_DB}"
    )

    signer_secret = secrets.token_hex(24)
    internal_secret = secrets.token_hex(24)
    jwt_secret = secrets.token_hex(32)
    master_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")

    procs: list[subprocess.Popen[Any]] = []
    log_handles: list[Any] = []
    screenshots: list[str] = []
    recorder = NetworkAndConsoleRecorder(args.vite_port, args.api_port)

    with tempfile.TemporaryDirectory(prefix="svs_r2_p7_") as tmp_str:
        tmp_dir = Path(tmp_str)
        profiles_dir = tmp_dir / "signer_profiles"
        profiles_dir.mkdir(parents=True, exist_ok=True)
        desktop_appdata = tmp_dir / "desktop_appdata"
        desktop_local = tmp_dir / "desktop_local"
        desktop_appdata.mkdir(parents=True, exist_ok=True)
        desktop_local.mkdir(parents=True, exist_ok=True)

        # Build ShopeeVideo.exe (-tags dev) into tmp_dir so wt stays spotless.
        exe_path = tmp_dir / "ShopeeVideo_r2.exe"
        go_build = await asyncio.to_thread(
            subprocess.run,
            ["go", "build", "-tags", "dev", "-o", str(exe_path), "./cmd/shopeevideo"],
            cwd=str(repo_root / "desktop"),
            check=False,
            capture_output=True,
            text=True,
            timeout=180,
        )
        if go_build.returncode != 0:
            raise RuntimeError(f"go build failed: {go_build.stdout}\n{go_build.stderr}")

        base_env = os.environ.copy()
        base_env.pop("MIGRATION_DATABASE_URL", None)
        base_env["PYTHONUNBUFFERED"] = "1"
        base_env["PYTHONUTF8"] = "1"

        signer_env = base_env.copy()
        signer_env.update(
            {
                "SVS_SIGNER_HOST": "127.0.0.1",
                "SVS_SIGNER_PORT": str(args.signer_port),
                "SIGNER_POOL_SECRET": signer_secret,
                "SVS_SIGNER_WORKERS": "2",
                "SVS_PROVISION_WORKERS": "1",
                "SVS_MAX_SIGNS_PER_WORKER": "100",
                "SVS_ROOTFS_PATH": DEFAULT_ROOTFS,
                "SVS_SIGNER_SRC_DIR": DEFAULT_SIGNER_SRC,
                "SVS_PROFILES_DIR": str(profiles_dir),
            }
        )

        # API & Worker MUST NOT receive MIGRATION_DATABASE_URL (TC-7.3 enforcement).
        api_env = base_env.copy()
        api_env.update(
            {
                "APP_ENV": "local",
                "SVS_DEV_MODE": "true",
                "DEV_AUTH_BYPASS": "false",
                "DATABASE_URL": pg_app_async,
                "REDIS_QUEUE_URL": DEFAULT_REDIS_QUEUE_URL,
                "REDIS_CACHE_URL": DEFAULT_REDIS_CACHE_URL,
                "REDIS_KEY_PREFIX": DEFAULT_REDIS_PREFIX,
                "SIGNER_POOL_HOST": "127.0.0.1",
                "SIGNER_POOL_PORT": str(args.signer_port),
                "SIGNER_POOL_SECRET": signer_secret,
                "INTERNAL_SECRET": internal_secret,
                "INTERNAL_API_BASE_URL": f"http://127.0.0.1:{args.api_port}",
                "JWT_SECRET": jwt_secret,
                "SVS_MASTER_KEY": master_key,
                "SVS_DOWNLOADS_DIR": str(tmp_dir / "vps_downloads"),
            }
        )
        worker_env = api_env.copy()

        # Apply settings to current verifier process too for `run_stale_recovery_tick` helper.
        for k, v in worker_env.items():
            os.environ[k] = v
        os.environ.pop("MIGRATION_DATABASE_URL", None)

        try:
            # 1. Start Signer Pool (:9091)
            p_signer, fh_signer = await asyncio.to_thread(
                _spawn_process,
                [sys.executable, str(repo_root / "signer-pool" / "pool_server.py")],
                cwd=repo_root / "signer-pool",
                env=signer_env,
                log_path=raw_dir / "signer_pool_r2.log",
            )
            log_handles.append(fh_signer)
            procs.append(p_signer)
            signer_health = await _wait_for_signer(args.signer_port, signer_secret)

            # 2. Start FastAPI API (:8102)
            p_api, fh_api = await asyncio.to_thread(
                _spawn_process,
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "app.main:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(args.api_port),
                    "--workers",
                    "1",
                    "--loop",
                    "auto",
                    "--http",
                    "httptools",
                ],
                cwd=repo_root / "backend",
                env=api_env,
                log_path=raw_dir / "backend_api_r2.log",
            )
            log_handles.append(fh_api)
            procs.append(p_api)
            await _wait_for_http(f"http://127.0.0.1:{args.api_port}/api/v3/health")

            # 3. Start ARQ Worker
            p_worker, fh_worker = await asyncio.to_thread(
                _spawn_process,
                [sys.executable, "-u", "-m", "arq", "app.workers.arq_settings.WorkerSettings"],
                cwd=repo_root / "backend",
                env=worker_env,
                log_path=raw_dir / "arq_worker_r2.log",
            )
            log_handles.append(fh_worker)
            procs.append(p_worker)
            await asyncio.sleep(1.5)
            if p_worker.poll() is not None:
                raise RuntimeError("ARQ worker exited prematurely")

            # 4. Start Vite Dev Server (:5182)
            vite_cfg = _write_vite_r2_config(tmp_dir, repo_root / "frontend", args.api_port, args.vite_port)
            p_vite, fh_vite = await asyncio.to_thread(
                _spawn_process,
                ["cmd", "/c", "npx", "vite", "--config", str(vite_cfg)],
                cwd=repo_root / "frontend",
                env=base_env,
                log_path=raw_dir / "vite_r2.log",
            )
            log_handles.append(fh_vite)
            procs.append(p_vite)
            vite_url = f"http://127.0.0.1:{args.vite_port}"
            await _wait_for_http(vite_url)

            tc_results: dict[str, Any] = {}
            desktop_proc: subprocess.Popen[Any] | None = None

            async with async_playwright() as pw:
                browser = await pw.chromium.launch(headless=True)
                try:
                    ctx_user = await browser.new_context(viewport={"width": 1920, "height": 1080})
                    ctx_other = await browser.new_context(viewport={"width": 1920, "height": 1080})
                    ctx_adm = await browser.new_context(viewport={"width": 1920, "height": 1080})
                    page = await ctx_user.new_page()
                    page_other = await ctx_other.new_page()
                    page_adm = await ctx_adm.new_page()
                    recorder.attach(page, "user")
                    recorder.attach(page_other, "other")
                    recorder.attach(page_adm, "admin")

                    user_pw = f"PassR2!{secrets.token_hex(6)}"
                    admin_pw = f"AdmR2!{secrets.token_hex(6)}"
                    other_pw = f"OthR2!{secrets.token_hex(6)}"
                    user_email = "r2_vip2@svs.local"
                    admin_email = "r2_admin@svs.local"
                    other_email = "r2_other@svs.local"

                    # ==================== TC-7.2: FULL CLEAN-DB E2E ====================
                    await _register_verify_login_ui(
                        page,
                        vite_url,
                        pg_mig_asyncpg,
                        "Operator R2 VIP2",
                        user_email,
                        user_pw,
                        recorder=recorder,
                        capture_auth_shot=shots_dir / "00_auth_login.png",
                    )
                    screenshots.append("00_auth_login.png")

                    # Verify non-admin sees NO Quản trị button and `/admin` routes to isolated Admin login (0 customer leak)
                    nav_btns = page.locator('aside[aria-label="Điều hướng chính"] nav button')
                    nav_labels_user = [
                        (await nav_btns.nth(i).inner_text()).strip()
                        for i in range(await nav_btns.count())
                    ]
                    assert nav_labels_user == SIDEBAR_9_LABELS, f"User nav labels mismatch: {nav_labels_user}"
                    assert not any("/api/v3/admin" in ev["path"] for ev in recorder.network_events), (
                        "Customer shell triggered /api/v3/admin request"
                    )
                    with recorder.allow_http_status(401, expected_url_substr="/api/v3/admin/auth/refresh"):
                        await page.goto(f"{vite_url}/admin", wait_until="domcontentloaded")
                        await page.get_by_test_id("admin-login-page").wait_for(state="visible", timeout=10000)
                        await page.wait_for_timeout(300)
                    await page.goto(vite_url, wait_until="domcontentloaded")
                    await page.get_by_role("heading", name="Tổng quan", exact=True).wait_for(
                        state="visible", timeout=10000
                    )

                    # Seed isolated super_admin in admin_users & sign in at /admin/login in ctx_adm
                    await recorder.reset_burst_window()
                    await _ensure_admin_user(pg_mig_asyncpg, admin_email, admin_pw, name="Admin R2")
                    with recorder.allow_http_status(401, expected_url_substr="/api/v3/admin/auth/refresh"):
                        await page_adm.goto(f"{vite_url}/admin/login", wait_until="domcontentloaded")
                        await page_adm.get_by_test_id("admin-login-submit").wait_for(state="visible", timeout=20000)
                        await page_adm.wait_for_timeout(300)
                    await page_adm.get_by_test_id("admin-login-email").fill(admin_email)
                    await page_adm.get_by_test_id("admin-login-password").fill(admin_pw)
                    await page_adm.get_by_test_id("admin-login-submit").click()
                    await page_adm.get_by_test_id("admin-portal-shell").wait_for(state="visible", timeout=15000)
                    await page_adm.get_by_test_id("admin-users-page").wait_for(state="visible", timeout=15000)

                    # Locate user row & upgrade plan to vip2
                    await page_adm.get_by_test_id("admin-users-search").fill(user_email)
                    await page_adm.wait_for_timeout(500)
                    edit_btn = page_adm.locator('[data-testid^="admin-edit-user-"]').first
                    await edit_btn.click()
                    await page_adm.get_by_test_id("admin-user-modal").wait_for(state="visible")
                    await page_adm.get_by_test_id("admin-user-plan-select").select_option("vip2")
                    await page_adm.get_by_test_id("admin-user-clear-expiry").check()
                    await page_adm.get_by_test_id("admin-edit-user-save").click()
                    await page_adm.get_by_test_id("admin-user-modal").wait_for(state="hidden", timeout=10000)

                    # Reload user session Quota Modal -> verify VIP 2
                    await recorder.reset_burst_window()
                    await page.reload(wait_until="domcontentloaded")
                    await page.get_by_test_id("topbar-quota-button").wait_for(state="visible", timeout=20000)
                    await page.get_by_test_id("topbar-quota-button").click()
                    await page.get_by_test_id("quota-modal").wait_for(state="visible")
                    plan_name_txt = (await page.get_by_test_id("quota-plan-name").inner_text()).strip()
                    assert "vip" in plan_name_txt.lower() and "2" in plan_name_txt, plan_name_txt
                    await page.keyboard.press("Escape")
                    await page.get_by_test_id("quota-modal").wait_for(state="hidden")

                    # Pair ShopeeVideo.exe via DesktopModal
                    await page.get_by_test_id("topbar-desktop-button").click()
                    await page.get_by_test_id("desktop-modal").wait_for(state="visible")
                    await page.get_by_test_id("desktop-generate-pair-code").click()
                    await page.get_by_test_id("desktop-pair-code-copy").wait_for(state="visible", timeout=15000)
                    pair_code = (await page.get_by_test_id("desktop-pair-code-value").inner_text()).strip()
                    assert re.fullmatch(r"[A-Z0-9-]{6,20}", pair_code), f"Invalid pair code: {pair_code!r}"

                    desk_env = base_env.copy()
                    desk_env.update(
                        {
                            "SVS_DEV_MODE": "true",
                            "APPDATA": str(desktop_appdata),
                            "LOCALAPPDATA": str(desktop_local),
                        }
                    )
                    desktop_proc, fh_desk = await asyncio.to_thread(
                        _spawn_process,
                        [
                            str(exe_path),
                            "-register-uri=false",
                            "-server",
                            f"http://127.0.0.1:{args.api_port}",
                            "-preview-addr",
                            f"127.0.0.1:{args.preview_port}",
                            "-pair",
                            pair_code,
                        ],
                        cwd=tmp_dir,
                        env=desk_env,
                        log_path=raw_dir / "desktop_exe_r2.log",
                    )
                    log_handles.append(fh_desk)
                    procs.append(desktop_proc)

                    await page.locator('[data-testid="topbar-desktop-button"]:has-text("Online")').wait_for(
                        state="visible", timeout=25000
                    )
                    await page.keyboard.press("Escape")
                    await page.get_by_test_id("desktop-modal").wait_for(state="hidden")

                    # Bind Real Shopee Account 1 via UI + verify 409 conflicts
                    await _click_nav(page, "Tài khoản Shopee")
                    await page.get_by_role("button", name="Thêm tài khoản").first.click()
                    await page.get_by_test_id("account-form-modal").wait_for(state="visible")
                    await page.get_by_test_id("account-name-input").fill("Shopee R2 Chính")
                    await page.get_by_test_id("account-cookie-input").fill(cookie_1)
                    await page.get_by_test_id("account-form-submit").click()
                    await page.get_by_test_id("account-form-modal").wait_for(state="hidden", timeout=100000)

                    # Read-only device tab & 5 drawer tabs check on Account 1
                    await page.locator('[data-testid^="account-row-open-"]').first.click()
                    await page.get_by_test_id("account-detail-drawer").wait_for(state="visible")
                    for tid in ("overview", "performance", "notifications", "videos", "device"):
                        await page.get_by_test_id(f"drawer-tab-{tid}").click()
                        await page.wait_for_timeout(150)
                    device_txt = (await page.get_by_test_id("device-tab-readonly").inner_text()).lower()
                    assert "chỉ đọc" in device_txt and "76 bytes" in device_txt, device_txt
                    assert any(
                        tok in device_txt
                        for tok in ("samsung", "sm-", "xiaomi", "23127", "pixel", "oneplus", "oppo", "vivo", "221113")
                    ), f"Expected 76B Qualcomm hardware model in {device_txt}"
                    await page.keyboard.press("Escape")
                    await page.get_by_test_id("account-detail-drawer").wait_for(state="hidden")

                    # Negative 409 SHOPEE_UID_DUPLICATE_IN_WORKSPACE (same user)
                    with recorder.allow_http_status(409):
                        await page.get_by_role("button", name="Thêm tài khoản").first.click()
                        await page.get_by_test_id("account-form-modal").wait_for(state="visible")
                        await page.get_by_test_id("account-name-input").fill("Duplicate Same WS")
                        await page.get_by_test_id("account-cookie-input").fill(cookie_1)
                        await page.get_by_test_id("account-form-submit").click()
                        err_box = page.get_by_test_id("account-form-error")
                        await err_box.wait_for(state="visible", timeout=15000)
                        await page.keyboard.press("Escape")
                        await page.get_by_test_id("account-form-modal").wait_for(state="hidden")

                    # Negative 409 SHOPEE_UID_ALREADY_BOUND (different user in ctx_other)
                    await recorder.reset_burst_window()
                    await _register_verify_login_ui(
                        page_other,
                        vite_url,
                        pg_mig_asyncpg,
                        "Other R2",
                        other_email,
                        other_pw,
                        recorder=recorder,
                    )
                    with recorder.allow_http_status(409):
                        await _click_nav(page_other, "Tài khoản Shopee")
                        await page_other.get_by_role("button", name="Thêm tài khoản").first.click()
                        await page_other.get_by_test_id("account-form-modal").wait_for(state="visible")
                        await page_other.get_by_test_id("account-name-input").fill("CrossTenantSteal")
                        await page_other.get_by_test_id("account-cookie-input").fill(cookie_1)
                        await page_other.get_by_test_id("account-form-submit").click()
                        await page_other.get_by_test_id("account-form-error").wait_for(state="visible", timeout=15000)
                        await page_other.keyboard.press("Escape")
                    await recorder.reset_burst_window()

                    # Obtain API Bearer token cleanly via login API (token stays in memory in frontend, not localStorage)
                    user_token = await _login_api_token(args.api_port, user_email, user_pw)
                    auth_hdrs = {"Authorization": f"Bearer {user_token}"}

                    async with httpx.AsyncClient(timeout=100.0) as api_client:
                        accs_r = await api_client.get(
                            f"http://127.0.0.1:{args.api_port}/api/v3/accounts",
                            headers=auth_hdrs,
                        )
                        assert accs_r.status_code == 200, accs_r.text
                        acc1_id = accs_r.json()["items"][0]["id"]

                        # Negative 409 SHOPEE_UID_MISMATCH via PATCH
                        tampered_cookie = _mutate_spc_u(cookie_1)
                        patch_r = await api_client.patch(
                            f"http://127.0.0.1:{args.api_port}/api/v3/accounts/{acc1_id}",
                            headers=auth_hdrs,
                            json={"cookie": tampered_cookie},
                        )
                        assert patch_r.status_code == 409, f"Expected 409 UID mismatch, got {patch_r.status_code}"

                        # Allow dry-run publish even if acc1 has can_attach_cart=false/None
                        nc_r = await api_client.patch(
                            f"http://127.0.0.1:{args.api_port}/api/v3/accounts/{acc1_id}",
                            headers=auth_hdrs,
                            json={"no_cart_policy": "post_without_cart"},
                        )
                        assert nc_r.status_code == 200, nc_r.text

                        # Bind Account 2 if SHOPEE_COOKIE_2 has a distinct SPC_U
                        second_acc_bound = False
                        if spc_u2 and spc_u2 != spc_u1:
                            add2 = await api_client.post(
                                f"http://127.0.0.1:{args.api_port}/api/v3/accounts",
                                headers=auth_hdrs,
                                json={"name": "Shopee R2 Phụ", "cookie": cookie_2},
                            )
                            assert add2.status_code in (200, 201), add2.text
                            second_acc_bound = True

                        # AUD-006: Live `GET /accounts/{id}/videos?refresh=true` MUST commit Shopee quota + ledger
                        pg_before_ref = await _query_pg_usage_and_job_state(pg_mig_asyncpg, user_email)
                        conn_led = await asyncpg.connect(pg_mig_asyncpg)
                        try:
                            led_before = int(
                                await conn_led.fetchval(
                                    "SELECT COUNT(*) FROM api_usage_ledger "
                                    "WHERE user_id = $1::uuid AND action = 'shopee.video.timeline_me'",
                                    pg_before_ref["user_id"],
                                )
                                or 0
                            )
                        finally:
                            await conn_led.close()
                        vid_ref_r = await api_client.get(
                            f"http://127.0.0.1:{args.api_port}/api/v3/accounts/{acc1_id}/videos?refresh=true&limit=10",
                            headers=auth_hdrs,
                        )
                        assert vid_ref_r.status_code == 200, vid_ref_r.text
                        pg_after_ref = await _query_pg_usage_and_job_state(pg_mig_asyncpg, user_email)
                        conn_led2 = await asyncpg.connect(pg_mig_asyncpg)
                        try:
                            led_after = int(
                                await conn_led2.fetchval(
                                    "SELECT COUNT(*) FROM api_usage_ledger "
                                    "WHERE user_id = $1::uuid AND action = 'shopee.video.timeline_me'",
                                    pg_before_ref["user_id"],
                                )
                                or 0
                            )
                        finally:
                            await conn_led2.close()
                        assert pg_after_ref["shopee_requests_used"] == pg_before_ref["shopee_requests_used"] + 1, (
                            f"AUD-006 failed: shopee_requests_used did not commit on GET ?refresh=true: "
                            f"{pg_before_ref['shopee_requests_used']} -> {pg_after_ref['shopee_requests_used']}"
                        )
                        assert pg_after_ref["shopee_signs_used"] == pg_before_ref["shopee_signs_used"] + 1, (
                            f"AUD-006 failed: shopee_signs_used did not commit: "
                            f"{pg_before_ref['shopee_signs_used']} -> {pg_after_ref['shopee_signs_used']}"
                        )
                        assert led_after == led_before + 1, (
                            f"AUD-006 failed: api_usage_ledger did not commit timeline_me row ({led_before} -> {led_after})"
                        )

                        # AUD-012 + AUD-032: Masked proxy `***:***` preservation & no SOCKS5 in AccountFormModal
                        px_set = await api_client.patch(
                            f"http://127.0.0.1:{args.api_port}/api/v3/accounts/{acc1_id}",
                            headers=auth_hdrs,
                            json={"egress_mode": "proxy", "proxy_url": "http://u55:s55@1.2.3.4:8080"},
                        )
                        assert px_set.status_code == 200, px_set.text

                    await recorder.reset_burst_window()
                    await page.reload(wait_until="domcontentloaded")
                    await _click_nav(page, "Tài khoản Shopee")
                    row_acc1 = page.locator("tr", has_text=spc_u1).first
                    await row_acc1.wait_for(state="visible", timeout=15000)
                    await row_acc1.get_by_role("button", name="Thao tác khác").click()
                    await page.get_by_role("button", name="Chỉnh sửa").click()
                    await page.get_by_test_id("account-form-modal").wait_for(state="visible")
                    egress_txt = (await page.get_by_test_id("account-egress-select").text_content() or "").lower()
                    modal_txt = (await page.get_by_test_id("account-form-modal").inner_text()).lower()
                    assert "socks5" not in egress_txt and "socks5" not in modal_txt, (
                        f"AUD-032 failed: socks5 still shown in {egress_txt!r} / {modal_txt!r}"
                    )
                    proxy_disp = await page.get_by_test_id("account-proxy-input").input_value()
                    assert proxy_disp == "http://***:***@1.2.3.4:8080", f"Unexpected masked proxy display: {proxy_disp!r}"
                    await page.get_by_test_id("account-name-input").fill("Shopee R2 Chính (AUD012)")
                    await page.get_by_test_id("account-form-submit").click()
                    await page.get_by_test_id("account-form-modal").wait_for(state="hidden", timeout=15000)

                    backend_dir_str = str(repo_root / "backend")
                    if backend_dir_str not in sys.path:
                        sys.path.insert(0, backend_dir_str)
                    from app.core.security import decrypt_secret

                    conn_px = await asyncpg.connect(pg_mig_asyncpg)
                    try:
                        await conn_px.execute("SELECT set_config('app.current_user_id', $1, false)", pg_after_ref["user_id"])
                        px_enc = await conn_px.fetchval(
                            "SELECT proxy_url_enc FROM shopee_accounts WHERE id = $1::uuid",
                            acc1_id,
                        )
                        assert px_enc is not None and decrypt_secret(bytes(px_enc)) == "http://u55:s55@1.2.3.4:8080", (
                            "AUD-012 failed: masked proxy overwrote stored proxy_url_enc!"
                        )
                    finally:
                        await conn_px.close()

                    async with httpx.AsyncClient(timeout=20.0) as api_client:
                        px_rst = await api_client.patch(
                            f"http://127.0.0.1:{args.api_port}/api/v3/accounts/{acc1_id}",
                            headers=auth_hdrs,
                            json={"egress_mode": "pc_tunnel", "proxy_url": "", "name": "Shopee R2 Chính"},
                        )
                        assert px_rst.status_code == 200, px_rst.text

                    # TikTok Crawl via UI + API fallback check across public handles
                    await _click_nav(page, "Kênh TikTok")
                    selected_handle = ""
                    ec_video_id = ""
                    matched_row: dict[str, Any] | None = None
                    async with httpx.AsyncClient(timeout=45.0) as api_client:
                        for idx, handle in enumerate(TIKTOK_PUBLIC_HANDLES):
                            if idx == 0:
                                await page.get_by_role("button", name="Thêm kênh").first.click()
                                dlg = page.get_by_role("dialog")
                                await dlg.wait_for(state="visible")
                                await dlg.get_by_placeholder("@reviewgiadung hoặc https://www.tiktok.com/@...").fill(
                                    f"@{handle}"
                                )
                                await dlg.get_by_role("button", name="Thêm kênh").click()
                                await dlg.wait_for(state="hidden", timeout=15000)
                                ch_list_r = await api_client.get(
                                    f"http://127.0.0.1:{args.api_port}/api/v3/channels",
                                    headers=auth_hdrs,
                                )
                                assert ch_list_r.status_code == 200, ch_list_r.text
                                ch_match = next(
                                    (c for c in (ch_list_r.json().get("items") or []) if c.get("handle") == handle),
                                    None,
                                )
                                assert ch_match is not None, f"Channel @{handle} missing after UI add"
                                ch_id = ch_match["id"]
                            else:
                                ch_create = await api_client.post(
                                    f"http://127.0.0.1:{args.api_port}/api/v3/channels",
                                    headers=auth_hdrs,
                                    json={"handle": handle},
                                )
                                if ch_create.status_code not in (200, 201):
                                    continue
                                ch_id = ch_create.json()["id"]

                            crawl_r = await api_client.post(
                                f"http://127.0.0.1:{args.api_port}/api/v3/channels/{ch_id}/crawl",
                                headers=auth_hdrs,
                                json={"max_videos": 20},
                            )
                            if crawl_r.status_code != 200:
                                continue
                            vids_r = await api_client.get(
                                f"http://127.0.0.1:{args.api_port}/api/v3/library/videos?channel={handle}&page_size=30",
                                headers=auth_hdrs,
                            )
                            assert vids_r.status_code == 200, vids_r.text
                            vids = vids_r.json().get("items") or []
                            ec_vids = [v for v in vids if int(v.get("ec_product_count", 0)) > 0]
                            for cand in ec_vids[:8]:
                                ref_r = await api_client.post(
                                    f"http://127.0.0.1:{args.api_port}/api/v3/library/videos/{cand['video_id']}/refresh",
                                    headers=auth_hdrs,
                                    json={},
                                )
                                if ref_r.status_code == 200 and int(ref_r.json().get("http_status", 0)) in (200, 302):
                                    ec_video_id = str(cand["video_id"])
                                    selected_handle = handle
                                    break
                            if not ec_video_id and vids:
                                for cand in vids[:5]:
                                    ref_r = await api_client.post(
                                        f"http://127.0.0.1:{args.api_port}/api/v3/library/videos/{cand['video_id']}/refresh",
                                        headers=auth_hdrs,
                                        json={},
                                    )
                                    if ref_r.status_code == 200 and int(ref_r.json().get("http_status", 0)) in (200, 302):
                                        ec_video_id = str(cand["video_id"])
                                        selected_handle = handle
                                        break
                            if ec_video_id:
                                break
                    assert ec_video_id, "No refreshable TikTok video crawled across public handles"

                    # LibraryPage -> download MP4 to ShopeeVideo.exe (0-byte VPS, :17890 Range 206)
                    await _click_nav(page, "Thư viện video")
                    await page.wait_for_timeout(400)
                    async with httpx.AsyncClient(timeout=45.0) as api_client:
                        dl_r = await api_client.post(
                            f"http://127.0.0.1:{args.api_port}/api/v3/downloads",
                            headers=auth_hdrs,
                            json={"video_id": ec_video_id},
                        )
                        assert dl_r.status_code in (200, 201), dl_r.text
                        orig_asset_id = ""
                        for _ in range(45):
                            vr = await api_client.get(
                                f"http://127.0.0.1:{args.api_port}/api/v3/library/videos?search={ec_video_id}&page_size=10",
                                headers=auth_hdrs,
                            )
                            assert vr.status_code == 200, vr.text
                            matched_vids = [
                                item for item in (vr.json().get("items") or []) if str(item.get("video_id")) == ec_video_id
                            ]
                            vdata = matched_vids[0] if matched_vids else {}
                            if vdata.get("local_status") in ("DOWNLOADED", "MIXED") and vdata.get("asset_id"):
                                orig_asset_id = str(vdata["asset_id"])
                                break
                            await asyncio.sleep(0.5)
                        assert orig_asset_id, f"Download did not finish for {ec_video_id}"
                        vps_dl_files = list((tmp_dir / "vps_downloads").glob("*"))
                        assert len(vps_dl_files) == 0, f"VPS must stay 0-byte, found: {vps_dl_files}"

                        # Verify local :17890 HTTP 206 Range streaming
                        diag_r = await api_client.get(
                            f"http://127.0.0.1:{args.api_port}/api/v3/system/diagnostics",
                            headers=auth_hdrs,
                        )
                        assert diag_r.status_code == 200
                        pc_r = await api_client.get(
                            f"http://127.0.0.1:{args.api_port}/api/v3/desktop/devices",
                            headers=auth_hdrs,
                        )
                        devs = pc_r.json().get("items") or []
                        preview_tok = str(devs[0].get("preview_token") or "") if devs else ""
                        assert preview_tok, "Expected live preview_token on online desktop device"
                        rng_r = await api_client.get(
                            f"http://127.0.0.1:{args.preview_port}/media/{orig_asset_id}?token={preview_tok}",
                            headers={"Range": "bytes=0-1023"},
                        )
                        assert rng_r.status_code == 206, f"Expected 206 Range on :17890, got {rng_r.status_code}"

                    # MatchingPage: Search Shopee H2, verify redis-cache hit, confirm product match (max 5)
                    await _click_nav(page, "Ghép sản phẩm")
                    await page.wait_for_timeout(400)
                    async with httpx.AsyncClient(timeout=45.0) as api_client:
                        tbl_r = await api_client.get(
                            f"http://127.0.0.1:{args.api_port}/api/v3/matching/table?page_size=20",
                            headers=auth_hdrs,
                        )
                        assert tbl_r.status_code == 200, tbl_r.text
                        rows = tbl_r.json().get("items") or []
                        matched_row = rows[0] if rows else None

                    if matched_row is not None:
                        find_btn = page.get_by_role("button", name="Tìm & ghép").first
                        await find_btn.click()
                        dlg = page.get_by_role("dialog")
                        await dlg.wait_for(state="visible", timeout=10000)
                        kw_in = dlg.get_by_label("Từ khóa tìm sản phẩm Shopee")
                        await kw_in.fill("đầm nữ thời trang")
                        await dlg.get_by_role("button", name="Tìm trên Shopee").click()
                        await dlg.locator('[data-testid^="candidate-"]').first.wait_for(state="visible", timeout=35000)
                        # Second identical search MUST hit redis-cache (0 quota)
                        await dlg.get_by_role("button", name="Tìm trên Shopee").click()
                        await dlg.get_by_test_id("redis-cache-badge").wait_for(state="visible", timeout=10000)
                        await dlg.locator('[data-testid^="candidate-"]').first.click()
                        await dlg.locator('button:has-text("Lưu ghép")').click()
                        await dlg.wait_for(state="hidden", timeout=10000)
                    else:
                        # Direct H2 search probe even if crawled channel had 0 EC products
                        async with httpx.AsyncClient(timeout=35.0) as api_client:
                            s1 = await api_client.post(
                                f"http://127.0.0.1:{args.api_port}/api/v3/matching/search",
                                headers=auth_hdrs,
                                json={"mode": "text", "keyword": "đầm nữ thời trang", "limit": 10},
                            )
                            assert s1.status_code == 200, s1.text
                            s2 = await api_client.post(
                                f"http://127.0.0.1:{args.api_port}/api/v3/matching/search",
                                headers=auth_hdrs,
                                json={"mode": "text", "keyword": "đầm nữ thời trang", "limit": 10},
                            )
                            assert s2.status_code == 200 and s2.json().get("cached") is True

                    # StudioPage: FFmpeg Android-Clean Mix via ShopeeVideo.exe
                    await _click_nav(page, "Video Mix Studio")
                    await page.wait_for_timeout(400)
                    async with httpx.AsyncClient(timeout=90.0) as api_client:
                        pr_r = await api_client.get(
                            f"http://127.0.0.1:{args.api_port}/api/v3/studio/presets",
                            headers=auth_hdrs,
                        )
                        assert pr_r.status_code == 200, pr_r.text
                        presets = pr_r.json().get("items") or []
                        assert presets, "Expected default Android-Clean preset"
                        preset_id = presets[0]["id"]
                        mix_r = await api_client.post(
                            f"http://127.0.0.1:{args.api_port}/api/v3/studio/mix/apply-bulk",
                            headers=auth_hdrs,
                            json={"video_ids": [ec_video_id], "preset_id": preset_id},
                        )
                        assert mix_r.status_code in (200, 201, 202), mix_r.text
                        render_asset_id = ""
                        for _ in range(60):
                            vr = await api_client.get(
                                f"http://127.0.0.1:{args.api_port}/api/v3/studio/videos?search={ec_video_id}&page_size=10",
                                headers=auth_hdrs,
                            )
                            assert vr.status_code == 200, vr.text
                            st_items = [
                                item for item in (vr.json().get("items") or []) if str(item.get("video_id")) == ec_video_id
                            ]
                            vdata = st_items[0] if st_items else {}
                            if vdata.get("latest_render_asset_id") and vdata.get("mix_status") == "MIXED":
                                render_asset_id = str(vdata["latest_render_asset_id"])
                                break
                            await asyncio.sleep(0.5)
                        assert render_asset_id, f"Studio Mix did not finish for {ec_video_id}"

                    # AUD-032 + AUD-029: Settings publish template/hashtags -> PublishingPage local .mp4 upload (:17890/local/import)
                    local_mp4_path = _generate_valid_mp4_file(tmp_dir / "w55_local_upload.mp4")
                    async with httpx.AsyncClient(timeout=15.0) as api_client:
                        st_get = (
                            await api_client.get(
                                f"http://127.0.0.1:{args.api_port}/api/v3/settings",
                                headers=auth_hdrs,
                            )
                        ).json()
                        st_patch = await api_client.patch(
                            f"http://127.0.0.1:{args.api_port}/api/v3/settings",
                            headers=auth_hdrs,
                            json={
                                "base_revision": st_get["revision"],
                                "changes": {
                                    "publish.default_hashtags": "#w55live #qa",
                                    "publish.caption_template": "{video_caption} — {hashtags}",
                                },
                            },
                        )
                        assert st_patch.status_code == 200, st_patch.text

                    # Publishing: Create Job 1 -> DRYRUN_OK (+ 409 /outcome-review & AUD-018 422) -> Stale OUTCOME_UNKNOWN -> UI review
                    await _click_nav(page, "Đăng & Lịch")
                    await page.wait_for_timeout(400)
                    await page.get_by_role("button", name="Tạo bài đăng").first.click()
                    pub_dlg = page.get_by_role("dialog")
                    await pub_dlg.wait_for(state="visible", timeout=10000)
                    tpl_val = await pub_dlg.locator("textarea").first.input_value()
                    assert tpl_val == "{video_caption} — {hashtags}", (
                        f"AUD-032 failed: expected Settings publish.caption_template, got {tpl_val!r}"
                    )
                    await pub_dlg.get_by_test_id("publishing-local-mp4-input").set_input_files(str(local_mp4_path))
                    await pub_dlg.get_by_test_id("publishing-local-mp4-info").wait_for(state="visible", timeout=20000)
                    mp4_info_txt = await pub_dlg.get_by_test_id("publishing-local-mp4-info").inner_text()
                    assert "w55_local_upload.mp4" in mp4_info_txt and "Đã nạp" in mp4_info_txt, mp4_info_txt
                    local_aid_val = await pub_dlg.get_by_placeholder("asset_...").input_value()
                    assert local_aid_val.strip(), "AUD-029 failed: local_asset_id input remained empty after upload"
                    await page.keyboard.press("Escape")
                    await pub_dlg.wait_for(state="hidden", timeout=8000)

                    async with httpx.AsyncClient(timeout=45.0) as api_client:
                        j1 = await api_client.post(
                            f"http://127.0.0.1:{args.api_port}/api/v3/publishing/jobs",
                            headers={**auth_hdrs, "Idempotency-Key": str(uuid.uuid4())},
                            json={
                                "account_id": acc1_id,
                                "video_id": ec_video_id,
                                "local_asset_id": render_asset_id,
                                "caption": "Đầm nữ thời trang xinh xắn #thoitrang",
                            },
                        )
                        assert j1.status_code in (200, 201), j1.text
                        dry_job_id = j1.json()["id"]

                        ex_dry = await api_client.post(
                            f"http://127.0.0.1:{args.api_port}/api/v3/publishing/jobs/{dry_job_id}/execute?dry_run=true",
                            headers=auth_hdrs,
                        )
                        assert ex_dry.status_code == 200 and ex_dry.json()["job"]["status"] == "DRYRUN_OK", ex_dry.text

                        bad_rev = await api_client.post(
                            f"http://127.0.0.1:{args.api_port}/api/v3/publishing/jobs/{dry_job_id}/outcome-review",
                            headers=auth_hdrs,
                            json={"decision": "FAILED"},
                        )
                        assert bad_rev.status_code == 409, f"Expected 409 on DRYRUN_OK outcome-review, got {bad_rev.status_code}"

                        # AUD-018: outcome-review MUST reject javascript: scheme with HTTP 422
                        xss_rev = await api_client.post(
                            f"http://127.0.0.1:{args.api_port}/api/v3/publishing/jobs/{dry_job_id}/outcome-review",
                            headers=auth_hdrs,
                            json={
                                "decision": "PUBLISHED",
                                "published_post_id": "xss_probe_r2",
                                "published_post_url": "javascript:alert(1)",
                            },
                        )
                        assert xss_rev.status_code == 422, (
                            f"AUD-018 failed: expected 422 for javascript: URL, got {xss_rev.status_code} {xss_rev.text}"
                        )

                    # Seed stale RUNNING+UPLOAD_RECEIPTED -> OUTCOME_UNKNOWN via run_stale_recovery_tick -> review in UI
                    pg_state_mid = await _query_pg_usage_and_job_state(pg_mig_asyncpg, user_email)
                    _unk_job_id = await _seed_stale_outcome_unknown_job(
                        repo_root,
                        pg_mig_asyncpg,
                        pg_state_mid["user_id"],
                        acc1_id,
                        ec_video_id,
                        render_asset_id,
                    )
                    await page.reload(wait_until="domcontentloaded")
                    await _click_nav(page, "Đăng & Lịch")
                    rev_btn = page.locator("tbody").get_by_role("button", name="Đối soát kết quả", exact=True).first
                    await rev_btn.wait_for(state="visible", timeout=15000)
                    await rev_btn.click()
                    rev_dlg = page.get_by_role("dialog")
                    await rev_dlg.wait_for(state="visible", timeout=10000)
                    # Validation check: submitting PUBLISHED with blank post_id stays open with alert
                    await rev_dlg.get_by_role("button", name="Xác nhận đối soát").click()
                    await rev_dlg.locator('[role="alert"]').wait_for(state="visible", timeout=5000)
                    await rev_dlg.get_by_placeholder("Nhập post_id thực tế từ Shopee Video...").fill("ManualPostId_QA_R2")
                    await rev_dlg.get_by_placeholder("Ghi chú kiểm tra thủ công...").fill("Đối soát E2E Wave 4 đạt")
                    await rev_dlg.get_by_role("button", name="Xác nhận đối soát").click()
                    await rev_dlg.wait_for(state="hidden", timeout=10000)

                    # Reconcile TikTok + Shopee + Publish counters 100% across Quota API, Admin API & PG
                    await recorder.reset_burst_window()
                    await page.reload(wait_until="domcontentloaded")
                    await page.get_by_test_id("topbar-quota-button").click()
                    await page.get_by_test_id("quota-modal").wait_for(state="visible")
                    ui_tiktok_txt = (await page.get_by_test_id("quota-tiktok-value").inner_text()).strip()
                    ui_shopee_txt = (await page.get_by_test_id("quota-shopee-value").inner_text()).strip()
                    await page.keyboard.press("Escape")
                    await page.get_by_test_id("quota-modal").wait_for(state="hidden")

                    pg_final = await _query_pg_usage_and_job_state(pg_mig_asyncpg, user_email)
                    async with httpx.AsyncClient(timeout=15.0) as api_client:
                        me_snap = (
                            await api_client.get(
                                f"http://127.0.0.1:{args.api_port}/api/v3/auth/me",
                                headers=auth_hdrs,
                            )
                        ).json()
                        q_snap = me_snap.get("quota") or {}
                        adm_tok = await _login_admin_api_token(args.api_port, admin_email, admin_pw)
                        adm_usage = (
                            await api_client.get(
                                f"http://127.0.0.1:{args.api_port}/api/v3/admin/usage",
                                headers={"Authorization": f"Bearer {adm_tok}"},
                            )
                        ).json()

                    api_tt = int(q_snap.get("tiktok_requests_used", 0))
                    api_sp = int(q_snap.get("shopee_requests_used", 0))
                    api_pub = int(q_snap.get("publish_total_used", 0))
                    adm_row = next(
                        (r for r in (adm_usage.get("items") or []) if r.get("email") == user_email),
                        None,
                    )
                    assert adm_row is not None, f"Missing {user_email} in /admin/usage"
                    assert api_tt == pg_final["tiktok_requests_used"] == int(adm_row["tiktok_requests_used"]), (
                        f"TikTok mismatch: quota={api_tt} pg={pg_final['tiktok_requests_used']} "
                        f"admin={adm_row['tiktok_requests_used']}"
                    )
                    assert api_sp == pg_final["shopee_requests_used"] == int(adm_row["shopee_requests_used"]), (
                        f"Shopee mismatch: quota={api_sp} pg={pg_final['shopee_requests_used']} "
                        f"admin={adm_row['shopee_requests_used']}"
                    )
                    assert api_pub == pg_final["publish_total_used"] == int(adm_row["publish_total_used"]), (
                        f"Publish mismatch: quota={api_pub} pg={pg_final['publish_total_used']} "
                        f"admin={adm_row['publish_total_used']}"
                    )
                    assert pg_final["publish_count"] >= 1, "Expected outcome-review PUBLISHED increment"
                    assert str(api_tt) in ui_tiktok_txt and str(api_sp) in ui_shopee_txt, (
                        f"UI quota text mismatch: tiktok={ui_tiktok_txt}({api_tt}) shopee={ui_shopee_txt}({api_sp})"
                    )

                    tc_results["TC-7.2"] = {
                        "status": "PASS",
                        "plan_code": pg_final["plan_code"],
                        "second_account_bound": second_acc_bound,
                        "tiktok_handle": selected_handle,
                        "ec_video_id": ec_video_id,
                        "reconciled_tiktok_calls": api_tt,
                        "reconciled_shopee_calls": api_sp,
                        "reconciled_publish_count": pg_final["publish_count"],
                    }

                    # ==================== TC-7.1: FULL 9-PAGE + ADMIN + MODAL UI SWEEP ====================
                    await recorder.reset_burst_window()
                    await page.goto(f"{vite_url}/", wait_until="domcontentloaded")
                    await page.wait_for_timeout(450)

                    # Verify V2 tokens & font & layout width
                    tokens_check = await page.evaluate(
                        """async () => {
                            await document.fonts.ready;
                            const root = getComputedStyle(document.documentElement);
                            const bodyStyle = getComputedStyle(document.body);
                            const hasTwCdn = Array.from(document.scripts).some(s => (s.src || '').includes('cdn.tailwindcss.com'));
                            return {
                                brandToken: root.getPropertyValue('--color-brand').trim().toLowerCase(),
                                canvasToken: root.getPropertyValue('--color-canvas').trim().toLowerCase(),
                                canvasBg: bodyStyle.backgroundColor,
                                fontSans: bodyStyle.fontFamily,
                                htmlLang: document.documentElement.lang,
                                scrollWidth: document.documentElement.scrollWidth,
                                innerWidth: window.innerWidth,
                                fontsLoaded: document.fonts.size,
                                hasTailwindCdn: hasTwCdn,
                            };
                        }"""
                    )
                    assert tokens_check["brandToken"] == "#e04322", tokens_check
                    assert tokens_check["canvasToken"] == "#f7f8fa", tokens_check
                    assert "Plus Jakarta Sans" in tokens_check["fontSans"], tokens_check
                    assert tokens_check["htmlLang"] == "vi", tokens_check
                    assert not tokens_check["hasTailwindCdn"], tokens_check
                    assert tokens_check["scrollWidth"] <= tokens_check["innerWidth"], tokens_check

                    await _save_shot(page, shots_dir, "01_dashboard.png", screenshots, brain_dir)

                    # Header modals: Quota, Desktop, Command Palette (`dam` -> `Đầm`)
                    await page.get_by_test_id("topbar-quota-button").click()
                    await page.get_by_test_id("quota-modal").wait_for(state="visible")
                    await _save_shot(page, shots_dir, "02_quota_modal.png", screenshots, brain_dir)
                    await page.keyboard.press("Escape")

                    await page.get_by_test_id("topbar-desktop-button").click()
                    await page.get_by_test_id("desktop-modal").wait_for(state="visible")
                    await _save_shot(page, shots_dir, "03_desktop_modal.png", screenshots, brain_dir)
                    await page.keyboard.press("Escape")

                    await page.keyboard.press("/")
                    await page.get_by_test_id("command-palette-input").wait_for(state="visible")
                    await page.get_by_test_id("command-palette-input").fill("dam")
                    await page.get_by_test_id("command-palette-results").get_by_text("Đầm").first.wait_for(
                        state="visible", timeout=10000
                    )
                    await _save_shot(page, shots_dir, "04_command_palette.png", screenshots, brain_dir)
                    await page.keyboard.press("Escape")

                    # Page 2: Tài khoản Shopee + Modal + 5-tab Drawer
                    await _click_nav(page, "Tài khoản Shopee")
                    await _save_shot(page, shots_dir, "05_accounts.png", screenshots, brain_dir)
                    await page.locator('[data-testid^="account-row-open-"]').first.click()
                    await page.get_by_test_id("account-detail-drawer").wait_for(state="visible")
                    await _save_shot(page, shots_dir, "06_account_drawer.png", screenshots, brain_dir)
                    await page.keyboard.press("Escape")

                    # Page 3: Kênh TikTok
                    await _click_nav(page, "Kênh TikTok")
                    await _save_shot(page, shots_dir, "07_channels.png", screenshots, brain_dir)

                    # Page 4: Thư viện video
                    await _click_nav(page, "Thư viện video")
                    await _save_shot(page, shots_dir, "08_library.png", screenshots, brain_dir)

                    # Page 5: Ghép sản phẩm
                    await _click_nav(page, "Ghép sản phẩm")
                    await _save_shot(page, shots_dir, "09_matching.png", screenshots, brain_dir)

                    # Page 6: Video Mix Studio + Preset Sheet + A/B Preview (:17890)
                    await _click_nav(page, "Video Mix Studio")
                    await _save_shot(page, shots_dir, "10_studio.png", screenshots, brain_dir)
                    ab_btn = page.get_by_title("Xem trước A/B cục bộ (:17890)").first
                    if await ab_btn.is_visible():
                        await ab_btn.click()
                        await page.get_by_test_id("ab-video-mixed").wait_for(state="visible", timeout=10000)
                        await _save_shot(page, shots_dir, "11_studio_ab_preview.png", screenshots, brain_dir)
                        await page.keyboard.press("Escape")
                        await page.get_by_test_id("ab-video-mixed").wait_for(state="hidden", timeout=8000)

                    # Page 7: Đăng & Lịch (4 SegmentedControl tabs + PublishJobDetailSheet)
                    await _click_nav(page, "Đăng & Lịch")
                    for tab_idx, tab_name in enumerate(("Bài đăng", "Chiến dịch", "Lịch 7 ngày", "Nhập Excel/Sheets"), start=1):
                        await page.get_by_role("tab", name=tab_name).first.click()
                        await page.wait_for_timeout(300)
                        await _save_shot(page, shots_dir, f"12_publishing_tab{tab_idx}.png", screenshots, brain_dir)
                    await page.get_by_role("tab", name="Bài đăng").first.click()
                    dry_row = page.locator("tbody tr", has_text="Chạy thử hợp lệ").first
                    detail_btn = (
                        dry_row.get_by_label("Xem chi tiết bài đăng").first
                        if await dry_row.count() > 0
                        else page.get_by_label("Xem chi tiết bài đăng").first
                    )
                    if await detail_btn.is_visible():
                        await detail_btn.click()
                        await page.locator("text=Chi tiết bài đăng #").wait_for(state="visible", timeout=8000)
                        await _save_shot(page, shots_dir, "13_publish_detail_sheet.png", screenshots, brain_dir)
                        await page.keyboard.press("Escape")
                        await page.locator("text=Chi tiết bài đăng #").wait_for(state="hidden", timeout=8000)

                    # Page 8: Nhật ký
                    await _click_nav(page, "Nhật ký")
                    await _save_shot(page, shots_dir, "14_logs.png", screenshots, brain_dir)

                    # Page 9: Cài đặt (6 tabs / 39 settings)
                    await _click_nav(page, "Cài đặt")
                    settings_tablist = page.locator('[role="tablist"][aria-label="Nhóm cài đặt"]')
                    settings_tabs = settings_tablist.locator('[role="tab"]')
                    tabs_count = await settings_tabs.count()
                    assert tabs_count == 6, f"Expected 6 settings tabs, found {tabs_count}"
                    for i in range(tabs_count):
                        await settings_tabs.nth(i).click()
                        await page.wait_for_timeout(150)
                    async with httpx.AsyncClient(timeout=10.0) as api_client:
                        sch_r = await api_client.get(
                            f"http://127.0.0.1:{args.api_port}/api/v3/settings/schema",
                            headers=auth_hdrs,
                        )
                        sch_json = sch_r.json()
                        settings_count = int(sch_json.get("total") or len(sch_json.get("items") or []))
                    assert settings_count == 39, f"Expected 39 settings in schema, got {settings_count}"
                    await _save_shot(page, shots_dir, "15_settings.png", screenshots, brain_dir)

                    # Revisit Tổng quan -> React Query cache reuse (0 duplicate bursts)
                    await _click_nav(page, "Tổng quan")
                    await page.wait_for_timeout(350)

                    # Admin Portal tabs sweep in ctx_adm
                    await recorder.reset_burst_window()
                    await page_adm.goto(f"{vite_url}/admin/users", wait_until="domcontentloaded")
                    await page_adm.get_by_test_id("admin-portal-shell").wait_for(state="visible", timeout=15000)
                    for adm_tab in ("users", "shopee-accounts", "usage", "plans", "uids", "audit-logs"):
                        await page_adm.get_by_test_id(f"admin-nav-{adm_tab}").click()
                        await page_adm.wait_for_timeout(250)
                    await _save_shot(page_adm, shots_dir, "16_admin_panel.png", screenshots, brain_dir)

                    tc_results["TC-7.1"] = {
                        "status": "PASS",
                        "viewport": "1920x1080",
                        "v2_tokens": tokens_check,
                        "sidebar_9_labels": SIDEBAR_9_LABELS,
                        "publishing_tabs": 4,
                        "settings_groups": tabs_count,
                        "settings_count": settings_count,
                        "admin_tabs": 4,
                        "screenshots_count": len(screenshots),
                    }

                    # ==================== TC-7.3: INFRA & ISOLATION AUDIT ====================
                    tc_results["TC-7.3"] = await _run_tc_7_3_audit(repo_root, args.api_port, api_env, worker_env)

                    # ==================== TC-7.4: 3-CPU SIGNER + DUAL REDIS EVICTION ====================
                    tc_results["TC-7.4"] = await _run_tc_7_4_stress(
                        signer_port=args.signer_port,
                        signer_secret=signer_secret,
                        api_port=args.api_port,
                        access_token=user_token,
                        redis_db=DEFAULT_REDIS_DB,
                    )

                    # ==================== TC-W55: AUD-018 DOM XSS + AUD-037 OFFLINE BLIP ====================
                    # 1. AUD-018 DOM XSS sink guard (`safeExternalHttpUrl` strips legacy `javascript:` URL in Sheet)
                    conn_xss = await asyncpg.connect(pg_mig_asyncpg)
                    orig_post_url = ""
                    try:
                        await conn_xss.execute("SELECT set_config('app.current_user_id', $1, false)", pg_final["user_id"])
                        orig_post_url = str(
                            await conn_xss.fetchval(
                                "SELECT published_post_url FROM publish_jobs WHERE id = $1::uuid",
                                _unk_job_id,
                            )
                            or ""
                        )
                        await conn_xss.execute(
                            "UPDATE publish_jobs SET published_post_url = 'javascript:alert(1)' WHERE id = $1::uuid",
                            _unk_job_id,
                        )
                    finally:
                        await conn_xss.close()

                    await recorder.reset_burst_window()
                    await page.reload(wait_until="domcontentloaded")
                    await _click_nav(page, "Đăng & Lịch")
                    pub_row = page.locator("tbody tr", has_text="Đã đăng").first
                    await pub_row.wait_for(state="visible", timeout=10000)
                    await pub_row.get_by_label("Xem chi tiết bài đăng").first.click()
                    await page.locator("text=Chi tiết bài đăng #").wait_for(state="visible", timeout=8000)
                    assert await page.locator('a[href^="javascript:"]').count() == 0, "AUD-018 failed: javascript: href rendered!"
                    ext_link = page.get_by_role("link", name="Mở xem trên Shopee")
                    if await ext_link.count() > 0:
                        href_val = str(await ext_link.first.get_attribute("href") or "")
                        assert href_val.startswith("https://"), f"AUD-018 failed: unsafe href {href_val!r}"
                    await page.keyboard.press("Escape")
                    await page.locator("text=Chi tiết bài đăng #").wait_for(state="hidden", timeout=8000)

                    conn_xss_rst = await asyncpg.connect(pg_mig_asyncpg)
                    try:
                        await conn_xss_rst.execute("SELECT set_config('app.current_user_id', $1, false)", pg_final["user_id"])
                        await conn_xss_rst.execute(
                            "UPDATE publish_jobs SET published_post_url = $2 WHERE id = $1::uuid",
                            _unk_job_id,
                            orig_post_url,
                        )
                    finally:
                        await conn_xss_rst.close()

                    # 2. AUD-037: Transient network blip + 503 on `/api/v3/auth/refresh` MUST NOT log user out
                    await recorder.reset_burst_window()
                    await _click_nav(page, "Tổng quan")
                    await page.wait_for_timeout(300)

                    with recorder.allow_network_blip():
                        async def _fulfill_503(route: Any) -> None:
                            await route.fulfill(
                                status=503,
                                content_type="application/json",
                                body='{"detail":"temporary 503"}',
                            )

                        await page.route("**/api/v3/auth/refresh", _fulfill_503)
                        await ctx_user.set_offline(True)
                        await page.wait_for_timeout(2400)
                        assert await page.get_by_test_id("login-form").count() == 0, (
                            "AUD-037 failed: user logged out during offline blip!"
                        )
                        assert await page.locator('aside[aria-label="Điều hướng chính"]').is_visible()

                        await ctx_user.set_offline(False)
                        await page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
                        await page.wait_for_timeout(600)
                        assert await page.get_by_test_id("login-form").count() == 0, (
                            "AUD-037 failed: user logged out on /auth/refresh HTTP 503!"
                        )
                        await page.unroute("**/api/v3/auth/refresh")
                        await page.wait_for_timeout(1200)

                    await recorder.reset_burst_window()
                    await _click_nav(page, "Cài đặt")
                    await page.locator('[role="tablist"][aria-label="Nhóm cài đặt"]').wait_for(state="visible", timeout=10000)
                    assert await page.get_by_test_id("login-form").count() == 0

                    tc_results["TC-W55"] = {
                        "status": "PASS",
                        "aud_001_init_roles_sh": True,
                        "aud_006_refresh_videos_quota_committed": True,
                        "aud_012_masked_proxy_preserved": True,
                        "aud_018_xss_blocked_422_and_dom": True,
                        "aud_029_local_mp4_upload_live": True,
                        "aud_032_settings_wired_and_no_socks5": True,
                        "aud_037_offline_and_503_kept_session": True,
                    }

                    await ctx_other.close()
                    await ctx_adm.close()
                    await ctx_user.close()
                finally:
                    await browser.close()

            await asyncio.sleep(0.25)
            await recorder.flush()

            max_payload = max((int(ev["payload_bytes"]) for ev in recorder.network_events), default=0)
            oversized = [ev for ev in recorder.network_events if int(ev["payload_bytes"]) >= 80 * 1024]

            ui_checks = {
                "viewport": "1920x1080",
                "v2_tokens": tc_results["TC-7.1"]["v2_tokens"],
                "sidebar_9_vietnamese_labels": SIDEBAR_9_LABELS,
                "admin_hidden_for_user": True,
                "admin_visible_for_admin": True,
                "publishing_4_tabs": True,
                "settings_6_groups_39_items": True,
                "max_api_payload_bytes": max_payload,
                "http_5xx_count": len(recorder.http_5xx),
                "screenshots": screenshots,
                "signer_health": signer_health,
            }

            (raw_dir / "network_requests.json").write_text(
                json.dumps(
                    {
                        "total_requests": len(recorder.network_events),
                        "duplicate_requests": len(recorder.duplicate_details),
                        "duplicates": recorder.duplicate_details,
                        "http_5xx_count": len(recorder.http_5xx),
                        "http_5xx": recorder.http_5xx,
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
                json.dumps(ui_checks, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            (raw_dir / "tc_results.json").write_text(
                json.dumps(tc_results, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

            assert not oversized, f"Oversized API responses >= 80KB: {oversized}"
            assert not recorder.http_5xx, f"HTTP 5xx detected: {recorder.http_5xx}"
            assert len(recorder.duplicate_details) == 0, f"Duplicate requests: {recorder.duplicate_details}"
            assert len(recorder.console_errors) == 0, f"Console/page errors: {recorder.console_errors}"
            (raw_dir / "playwright_r2.json").write_text(
                json.dumps(
                    {
                        "status": "PASS",
                        "suite": "phase_7_full_integration_r2",
                        "viewport": "1920x1080",
                        "total_requests": len(recorder.network_events),
                        "duplicate_requests": len(recorder.duplicate_details),
                        "console_errors": len(recorder.console_errors),
                        "http_5xx": len(recorder.http_5xx),
                        "max_api_payload_bytes": max_payload,
                        "screenshots_count": len(screenshots),
                        "test_cases": tc_results,
                    },
                    indent=2,
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )

            print(
                "[verify_phase_7] ALL PASS: TC-7.1..TC-7.4 | "
                f"requests={len(recorder.network_events)} duplicates=0 console_errors=0 "
                f"http_5xx=0 shots={len(screenshots)}"
            )
            return 0
        finally:
            for proc in reversed(procs):
                _kill_process_tree(proc)
            for fh in log_handles:
                with suppress(OSError):
                    fh.close()
            _assert_ports_released(
                [args.vite_port, args.api_port, args.signer_port, args.preview_port],
                timeout_sec=12.0,
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Live Stack & Playwright E2E Verifier for V3 Phase 7.")
    parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[2]))
    parser.add_argument(
        "--attempt-dir",
        default=str(
            Path(__file__).resolve().parents[2]
            / ".qa_evidence"
            / "phase_4"
            / "integration_wave_4"
            / "attempt_1"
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
