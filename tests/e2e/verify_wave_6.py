"""Level-2 Independent Integration & Chaos Gate E2E Verifier for Wave 6 (`WAVE-6-MEDIA-CDN-LIFECYCLE`).

Exercises the full isolated R2 stack on PG16 (`svs_v3_qa_r2`, `svs_app` NOBYPASSRLS),
dual Redis DB 5 (`r2:` prefix), Signer Pool (`:9091`), FastAPI (`:8102`), Vite (`:5182`),
freshly built native `ShopeeVideo.exe` (`:17890`), live TikTok (`@tramtramthattha`),
and Playwright Chromium `1920x1080`:

1. Chaos disk deletion while `ShopeeVideo.exe` stays running (NO restart):
   - Delete `src_<vid>.mp4` -> click Mix in Studio UI -> Go `store.Exists` fails ->
     `PruneMissingAsset` cleans `assets.json` -> Backend syncs DB to `REMOTE` (`409 LOCAL_ASSET_MISSING` on quick-run).
   - Multi-PC safety: when another PC still holds `src_<vid>` in `media_assets`, deleting from PC1 keeps `DOWNLOADED`.
   - Delete `rnd_<id>.mp4` -> click `Đăng ngay` in Publishing UI -> `upload_cdn` triggers `store.Exists` +
     `PruneMissingAsset` -> `PublishJob` fails with `error_code=LOCAL_ASSET_MISSING` + DB demotes to `REMOTE`.
2. Consecutive Remix lifecycle (`M1` + `M5`):
   - Mix 2x WITHOUT `PublishJob(SCHEDULED)` -> `rnd_1.mp4` pruned from disk & `media_assets`, `render_jobs` keeps 2 rows.
   - Mix WITH `PublishJob(SCHEDULED)` -> `rnd_2.mp4` protected on disk & DB -> after cancel/delete job, `rnd_2.mp4` auto-pruned.
   - Settings `Dọn tệp tạm & Mix cũ PC` -> protects scheduled render, deletes expired unprotected render, syncs DB (`library.synced`).
3. Two-tier CDN refresh & HTTP 403 simulation (`M2` + `M3`):
   - Live Tier 1 (`play_api_url` -> `302`), Tier 1 fail -> Tier 2 (`video_page`, 0 `crawl_channel`), UI `Làm mới link & ảnh bìa`.
   - Live `ShopeeVideo.exe` `cdn_expired HTTP 403` -> WS `stage=refreshing_url` -> 1-time auto-retry -> `COMPLETED` (0B VPS).
   - Hard HTTP 403 at Tier 1 & Tier 2 -> exact 1 retry (`dl_<id>_1`, `dl_<id>_2`), no infinite loop, `FAILED`, 0 `crawl_channel`.
4. Live 2-tenant `FORCE RLS` (`svs_app`) + live `@tramtramthattha` OEC 800x800 product images (`HTTP 200 image/jpeg`,
   0 `6805474799129724943shopify.png`) + `MatchingSearchModal` `Làm mới ảnh` + M4 auto-rescue + Playwright `1920x1080`
   (`0` console errors, `0` HTTP 5xx, `0` duplicate GET bursts).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import asyncpg
import httpx
import redis.asyncio as aioredis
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
FAKE_SHOPIFY_ICON = "6805474799129724943shopify.png"
LIVE_CHANNEL_HANDLE = "tramtramthattha"


def _load_live_env(env_path: Path) -> dict[str, str]:
    """Load key=value pairs from `.env.live_test.local` without printing values."""
    if not env_path.is_file():
        return {}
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
    return parsed


def _is_port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.35)
        return s.connect_ex((host, port)) == 0


def _assert_ports_released(ports: list[int], timeout_sec: float = 12.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if not [p for p in ports if _is_port_open(p)]:
            return
        time.sleep(0.25)
    still_open = [p for p in ports if _is_port_open(p)]
    if still_open:
        raise RuntimeError(f"Ports still listening after teardown: {still_open}")


def _wait_for_port_sync(
    host: str,
    port: int,
    proc: subprocess.Popen[Any],
    label: str,
    *,
    timeout_sec: float = 30.0,
    log_path: Path | None = None,
) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            tail = log_path.read_text(encoding="utf-8", errors="replace")[-1500:] if log_path and log_path.is_file() else ""
            raise RuntimeError(f"{label} exited early (rc={proc.returncode}):\n{tail}")
        if _is_port_open(port, host):
            return
        time.sleep(0.25)
    raise RuntimeError(f"{label} did not open {host}:{port} within {timeout_sec}s")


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
    fh = log_path.open("w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=env,
        stdout=fh,
        stderr=subprocess.STDOUT,
    )
    return proc, fh


def _build_desktop_exe(repo_root: Path, out_exe: Path) -> None:
    proc = subprocess.run(
        ["go", "build", "-o", str(out_exe), "./cmd/shopeevideo"],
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


def _write_vite_r2_config(cfg_dir: Path, frontend_dir: Path, api_port: int, vite_port: int) -> Path:
    cfg_path = cfg_dir / "vite.r2.config.mjs"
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
        f"  root: {json.dumps(fe_posix)},\n"
        "  plugins: [react(), tailwindcss()],\n"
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
        "}\n"
    )
    cfg_path.write_text(content, encoding="utf-8")
    return cfg_path


@dataclass
class NetworkAndConsoleRecorder:
    """Tracks API calls, duplicate GET bursts, HTTP 5xx, console/page errors, and WS frames."""

    vite_port: int
    api_port: int
    network_events: list[dict[str, Any]] = field(default_factory=list)
    duplicate_details: list[dict[str, Any]] = field(default_factory=list)
    http_5xx: list[dict[str, Any]] = field(default_factory=list)
    console_errors: list[dict[str, Any]] = field(default_factory=list)
    expected_http_notices: list[dict[str, Any]] = field(default_factory=list)
    ws_events: list[dict[str, Any]] = field(default_factory=list)
    _last_seen: dict[tuple[str, str, str, str], float] = field(default_factory=dict)
    _allowed_statuses: dict[int, str | None] = field(default_factory=dict)
    _tasks: set[asyncio.Task[Any]] = field(default_factory=set)

    @property
    def allowed_origins(self) -> tuple[str, ...]:
        return (
            f"http://127.0.0.1:{self.vite_port}/api/v3/",
            f"http://localhost:{self.vite_port}/api/v3/",
            f"http://127.0.0.1:{self.api_port}/api/v3/",
        )

    @property
    def localhost_prefixes(self) -> tuple[str, ...]:
        return (
            f"http://127.0.0.1:{self.vite_port}",
            f"http://localhost:{self.vite_port}",
            f"http://127.0.0.1:{self.api_port}",
            "http://127.0.0.1:17890",
        )

    async def reset_burst_window(self) -> None:
        await self.flush()
        self._last_seen.clear()

    @contextmanager
    def allow_http_status(self, *statuses: int, expected_url_substr: str | None = None):
        prev = dict(self._allowed_statuses)
        for st in statuses:
            self._allowed_statuses[st] = expected_url_substr
        try:
            yield
        finally:
            self._allowed_statuses = prev

    def attach(self, page: Page, context_tag: str = "tenant_a") -> None:
        page.on("response", lambda resp: self._on_response_sync(resp, context_tag))
        page.on("console", self._on_console)
        page.on("pageerror", self._on_pageerror)
        page.on("websocket", lambda ws: self._on_websocket(ws, context_tag))

    def _on_websocket(self, ws: Any, context_tag: str) -> None:
        def _on_frame(payload: Any) -> None:
            if not isinstance(payload, str):
                return
            with suppress(Exception):
                data = json.loads(payload)
                if isinstance(data, dict) and data.get("event"):
                    self.ws_events.append(
                        {
                            "context": context_tag,
                            "event": str(data.get("event")),
                            "data": data.get("data") if isinstance(data.get("data"), dict) else {},
                            "ts": round(time.monotonic(), 3),
                        }
                    )

        ws.on("framereceived", _on_frame)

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

        if method in {"POST", "PUT", "PATCH", "DELETE"} and status < 400 and parsed.path != "/api/v3/auth/refresh":
            for k in [key for key in self._last_seen if key[0] == context_tag]:
                del self._last_seen[k]
            return

        if method == "GET":
            dedup_key = (context_tag, method, parsed.path, parsed.query)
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

        if self._allowed_statuses:
            for st, url_sub in self._allowed_statuses.items():
                if (f"status of {st}" in text or f"({st})" in text) and (
                    url_sub is None or url_sub in loc_url
                ):
                    self.expected_http_notices.append({"text": text, "url": loc_url, "status": st})
                    return

        if loc_url and not any(loc_url.startswith(p) for p in self.localhost_prefixes):
            self.expected_http_notices.append({"text": text, "url": loc_url, "external": True})
            return

        self.console_errors.append({"kind": "console.error", "text": text, "url": loc_url})

    def _on_pageerror(self, exc: Any) -> None:
        self.console_errors.append({"kind": "pageerror", "text": str(exc)})


async def _prepare_clean_db_and_redis(repo_root: Path, pg_db: str, redis_db: int) -> None:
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
        raise RuntimeError(f"reset-db {pg_db} failed:\n{res.stdout}\n{res.stderr}")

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
        raise RuntimeError(f"alembic upgrade head failed:\n{res_mig.stdout}\n{res_mig.stderr}")

    rq = aioredis.from_url(f"redis://127.0.0.1:6379/{redis_db}", decode_responses=True)
    rc = aioredis.from_url(f"redis://127.0.0.1:6380/{redis_db}", decode_responses=True)
    try:
        await rq.flushdb()
        await rc.flushdb()
    finally:
        await rq.aclose()
        await rc.aclose()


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


async def _upgrade_user_plan(pg_dsn_mig: str, email: str, plan_code: str = "vip1") -> str:
    conn = await asyncpg.connect(pg_dsn_mig)
    try:
        uid = await conn.fetchval(
            "UPDATE users SET plan_code = $1, email_verified = true WHERE email = $2 RETURNING id",
            plan_code,
            email,
        )
        if uid is None:
            raise RuntimeError(f"User not found: {email}")
        return str(uid)
    finally:
        await conn.close()


async def _login_api_token(api_port: int, email: str, password: str) -> str:
    async with httpx.AsyncClient(timeout=15.0) as client:
        r = await client.post(
            f"http://127.0.0.1:{api_port}/api/v3/auth/login",
            json={"email": email, "password": password},
        )
        if r.status_code != 200:
            raise RuntimeError(f"API login failed: {r.status_code} {r.text}")
        tok = str(r.json().get("access_token") or "")
        if not tok:
            raise RuntimeError("Empty access_token")
        return tok


async def _register_verify_login_ui(
    page: Page,
    base_url: str,
    pg_dsn_mig: str,
    name: str,
    email: str,
    password: str,
    recorder: NetworkAndConsoleRecorder,
) -> None:
    with recorder.allow_http_status(401, expected_url_substr="/api/v3/auth/refresh"):
        await page.goto(base_url, wait_until="domcontentloaded")
        await page.get_by_test_id("login-submit").wait_for(state="visible", timeout=20000)
        await page.wait_for_timeout(350)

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


async def _click_nav(page: Page, label: str) -> None:
    nav = page.locator('aside[aria-label="Điều hướng chính"]')
    await nav.get_by_role("button", name=label, exact=True).click()
    await page.wait_for_timeout(350)


async def _save_shot(page: Page, shots_dir: Path, name: str, out_list: list[str]) -> None:
    await page.screenshot(path=str(shots_dir / name), full_page=False)
    out_list.append(name)


def _tamper_tiktok_cdn_url_403(orig_url: str) -> str:
    """Return a TikTok CDN URL guaranteed to return HTTP 403/404 from TikTok CDN edge."""
    parsed = urlparse(orig_url)
    host = parsed.netloc or "v16-webapp-prime.tiktok.com"
    if "tiktok" not in host.lower():
        host = "v16-webapp-prime.tiktok.com"
    return f"https://{host}/video/tos/alisg/invalid-wave6-r2-expired-403/?x-expires=1600000000&signature=BAD403SIG"


def _read_assets_json(local_data_dir: Path) -> dict[str, str]:
    p = local_data_dir / "assets.json"
    if not p.is_file():
        return {}
    raw = json.loads(p.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        assets = raw.get("assets")
        if isinstance(assets, dict):
            return {str(k): str(v) for k, v in assets.items()}
        return {str(k): str(v) for k, v in raw.items() if isinstance(v, str)}
    return {}


async def _query_ledger_counts(pg_dsn_mig: str, user_id: str) -> dict[str, int]:
    conn = await asyncpg.connect(pg_dsn_mig)
    try:
        rows = await conn.fetch(
            "SELECT action, COUNT(*)::int AS cnt FROM api_usage_ledger "
            "WHERE user_id = $1::uuid GROUP BY action",
            user_id,
        )
        return {str(r["action"]): int(r["cnt"]) for r in rows}
    finally:
        await conn.close()


async def _run_controlled_http403_tier1_tier2_check(
    *,
    repo_root: Path,
    pg_db: str,
    redis_db: int,
) -> dict[str, Any]:
    """Run deterministic HTTP 403 chaos check for BOTH Tier 1 (`play_api_url`) and Tier 2 (`video_page` + 1-time download retry) on PG16 `svs_app`."""
    backend_dir = str(repo_root / "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)

    from app.core.config import clear_settings_cache, get_settings
    from app.core.database import close_db, get_session_factory, init_db, with_tenant_tx
    from app.core.redis_client import close_redis, init_redis
    from app.core.security import hash_password
    from app.models.auth import User
    from app.models.tiktok import DownloadJob, TiktokChannel, TiktokVideo
    from app.services.infra.egress_client import EgressClient
    from app.services.infra.realtime_hub import RealtimeHub
    from app.services.infra.tunnel_hub import TunnelHub, TunnelRpcError
    from app.services.tiktok.crawler_service import TiktokCrawlerService
    from app.services.tiktok.download_service import execute_desktop_download as _execute_desktop_download
    from app.services.tiktok.url_refresh_service import (
        refresh_video_play_url_detailed as _refresh_video_play_url_detailed,
    )

    prev_env = {
        k: os.environ.get(k)
        for k in ("DATABASE_URL", "REDIS_QUEUE_URL", "REDIS_CACHE_URL", "REDIS_KEY_PREFIX", "APP_ENV")
    }
    os.environ["APP_ENV"] = "local"
    os.environ["DATABASE_URL"] = (
        f"postgresql+asyncpg://{DEFAULT_PG_APP_USER}:{DEFAULT_PG_APP_PASS}@"
        f"{DEFAULT_PG_HOST}:{DEFAULT_PG_PORT}/{pg_db}"
    )
    os.environ["REDIS_QUEUE_URL"] = f"redis://127.0.0.1:6379/{redis_db}"
    os.environ["REDIS_CACHE_URL"] = f"redis://127.0.0.1:6380/{redis_db}"
    os.environ["REDIS_KEY_PREFIX"] = DEFAULT_REDIS_PREFIX

    clear_settings_cache()
    cfg = get_settings()
    init_db(cfg)
    init_redis(cfg)

    class Chaos403Tunnel(TunnelHub):
        def __init__(self, *, realtime_hub: RealtimeHub) -> None:
            super().__init__(realtime_hub=realtime_hub)
            self.play_api_calls = 0
            self.video_page_calls = 0
            self.creator_list_calls = 0
            self.download_dispatches: list[dict[str, Any]] = []
            self.tier1_mode = "403"
            self.tier2_mode = "ok"
            self.download_fail_all = False

        def is_online(self, user_id: str | uuid.UUID, machine_id: str) -> bool:
            _ = (user_id, machine_id)
            return True

        def get_online_devices(self, user_id: str | uuid.UUID) -> list[dict[str, Any]]:
            _ = user_id
            return [{"machine_id": "chaos-pc-r2", "hostname": "CHAOS-R2", "connected_at": "2026-12-03T00:00:00+00:00", "online": True}]

        async def dispatch(
            self,
            *,
            user_id: str | uuid.UUID,
            action: str,
            payload: dict[str, Any],
            target_machine_id: str | None = None,
            timeout_sec: float | None = None,
            message_id: str | None = None,
        ) -> dict[str, Any]:
            _ = (user_id, target_machine_id, timeout_sec)
            if action == "download":
                self.download_dispatches.append({"message_id": message_id, "cdn_url": payload.get("cdn_url")})
                if self.download_fail_all or len(self.download_dispatches) == 1:
                    raise TunnelRpcError("cdn_expired HTTP 403")
                return {
                    "asset_id": payload.get("asset_id"),
                    "machine_id": "chaos-pc-r2",
                    "file_size": 123456,
                    "md5": "d41d8cd98f00b204e9800998ecf8427e",
                    "sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
                    "duration_ms": 5000,
                    "width": 576,
                    "height": 1024,
                }
            if action == "http_proxy":
                url = str(payload.get("url") or "")
                if "/api/creator/item_list/" in url or "/embed/@" in url:
                    self.creator_list_calls += 1
                    raise AssertionError(f"crawl_channel endpoint must NEVER be called during single-video refresh: {url}")
                if "/aweme/v1/play/" in url:
                    self.play_api_calls += 1
                    if self.tier1_mode == "403" and self.play_api_calls == 1:
                        return {"status_code": 403, "final_url": url, "headers": {}, "set_cookies": [], "body_b64": "", "elapsed_ms": 5}
                    if self.tier1_mode == "always_403":
                        return {"status_code": 403, "final_url": url, "headers": {}, "set_cookies": [], "body_b64": "", "elapsed_ms": 5}
                    return {
                        "status_code": 302,
                        "final_url": url,
                        "headers": {"location": ["https://v16-webapp-prime.tiktok.com/video/tos/recovered-302-r2.mp4"]},
                        "set_cookies": [],
                        "body_b64": "",
                        "elapsed_ms": 5,
                    }
                if "/video/" in url:
                    self.video_page_calls += 1
                    if self.tier2_mode == "403":
                        return {"status_code": 403, "final_url": url, "headers": {}, "set_cookies": [], "body_b64": "", "elapsed_ms": 5}
                    html_doc = (
                        '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">'
                        + json.dumps(
                            {
                                "__DEFAULT_SCOPE__": {
                                    "webapp.video-detail": {
                                        "itemInfo": {
                                            "itemStruct": {
                                                "id": "7599000000000000901",
                                                "desc": "Chaos R2 Tier2",
                                                "author": {"secUid": "SEC_CHAOS", "id": "12345"},
                                                "video": {
                                                    "duration": 10,
                                                    "cover": "https://p16-common-sign.tiktokcdn.com/chaos-cover-r2.jpeg",
                                                    "claInfo": {
                                                        "captionInfos": [
                                                            {
                                                                "urlList": [
                                                                    "https://www.tiktok.com/aweme/v1/play/?video_id=vc2&file_id=fc2&item_id=7599000000000000901&signaturev3=TIER2_FRESH"
                                                                ]
                                                            }
                                                        ]
                                                    },
                                                },
                                                "anchors": [],
                                            }
                                        }
                                    }
                                }
                            }
                        )
                        + "</script>"
                    )
                    return {
                        "status_code": 200,
                        "final_url": url,
                        "headers": {"content-type": ["text/html"]},
                        "set_cookies": ["tt_chain_token=CHAOS_CHAIN_R2; Path=/"],
                        "body_b64": base64.b64encode(html_doc.encode("utf-8")).decode("ascii"),
                        "elapsed_ms": 8,
                    }
            raise AssertionError(f"Unexpected action: {action}")

    class RecordingRT(RealtimeHub):
        def __init__(self) -> None:
            super().__init__()
            self.events: list[tuple[str, dict[str, Any]]] = []

        async def emit(self, user_id: str | uuid.UUID, event: str, data: dict[str, Any] | None = None) -> int:
            _ = user_id
            self.events.append((event, dict(data or {})))
            return 1

    try:
        factory = get_session_factory()
        rt = RecordingRT()
        tunnel = Chaos403Tunnel(realtime_hub=rt)
        egress = EgressClient(tunnel_hub=tunnel)
        crawler = TiktokCrawlerService(egress_client=egress)

        async with factory() as session:
            chaos_email = f"r2_chaos_{uuid.uuid4().hex[:8]}@test.local"
            u = User(
                email=chaos_email,
                password_hash=hash_password("ChaosPass123!"),
                name="Chaos 403 Verifier",
                email_verified=True,
                email_verified_at=datetime.now(UTC),
                plan_code="vip1",
            )
            session.add(u)
            await session.flush()
            uid = u.id
            await session.commit()

            async with with_tenant_tx(session, uid):
                ch = TiktokChannel(user_id=uid, handle="chaos_shop_r2", sec_uid="SEC_CHAOS")
                session.add(ch)
                await session.flush()
                vid = TiktokVideo(
                    user_id=uid,
                    channel_id=ch.id,
                    video_id="7599000000000000901",
                    description="Chaos 403 test video",
                    play_url="https://v16-webapp-prime.tiktok.com/video/tos/expired403.mp4",
                    play_api_url="https://www.tiktok.com/aweme/v1/play/?video_id=vc1&file_id=fc1&item_id=7599000000000000901&signaturev3=TIER1_403",
                    cover_url="https://p16-common-sign.tiktokcdn.com/old-cover.jpeg",
                )
                session.add(vid)
                await session.flush()
                dl_job = DownloadJob(user_id=uid, video_id="7599000000000000901", status="QUEUED")
                session.add(dl_job)
                await session.flush()
            await session.commit()

            # Case A: Tier 1 returns literal HTTP 403 -> auto-escalates to Tier 2 -> Download retries ONCE -> COMPLETED
            done_job = await _execute_desktop_download(
                session,
                u,
                dl_job,
                vid,
                channel_handle="chaos_shop_r2",
                crawler=crawler,
                tunnel=tunnel,
                realtime=rt,
                target_machine_id="chaos-pc-r2",
            )
            assert done_job.status == "COMPLETED", f"Expected COMPLETED after Tier1 403->Tier2 rescue, got {done_job.status}: {done_job.error}"
            assert tunnel.play_api_calls == 2, f"Expected 2 play_api calls (Tier1 fail 403 + Tier2 resolve), got {tunnel.play_api_calls}"
            assert tunnel.video_page_calls == 1, f"Expected 1 Tier2 video_page call, got {tunnel.video_page_calls}"
            assert tunnel.creator_list_calls == 0, f"crawl_channel called {tunnel.creator_list_calls} times!"
            assert len(tunnel.download_dispatches) == 2
            assert tunnel.download_dispatches[0]["message_id"] != tunnel.download_dispatches[1]["message_id"]
            assert any(
                ev == "download.progress" and d.get("stage") == "refreshing_url"
                for ev, d in rt.events
            ), "Missing download.progress stage=refreshing_url WS event"

            # Case B: BOTH Tier 1 & Tier 2 return literal HTTP 403 + retry download returns HTTP 403 -> exact 1 retry -> FAILED (no infinite loop)
            tunnel.play_api_calls = 0
            tunnel.video_page_calls = 0
            tunnel.download_dispatches.clear()
            tunnel.tier1_mode = "always_403"
            tunnel.tier2_mode = "403"
            tunnel.download_fail_all = True

            async with with_tenant_tx(session, uid):
                dl_job_2 = DownloadJob(user_id=uid, video_id="7599000000000000901", status="QUEUED")
                session.add(dl_job_2)
                await session.flush()
            await session.commit()

            failed_job = await _execute_desktop_download(
                session,
                u,
                dl_job_2,
                vid,
                channel_handle="chaos_shop_r2",
                crawler=crawler,
                tunnel=tunnel,
                realtime=rt,
                target_machine_id="chaos-pc-r2",
            )
            assert failed_job.status == "FAILED", f"Expected FAILED without infinite loop, got {failed_job.status}"
            assert len(tunnel.download_dispatches) == 2, f"Expected exact 2 download dispatches (1 retry), got {len(tunnel.download_dispatches)}"
            assert tunnel.play_api_calls == 2
            assert tunnel.video_page_calls == 1
            assert tunnel.creator_list_calls == 0

            # Also verify direct `_refresh_video_play_url_detailed` on Tier 1 HTTP 403 -> Tier 2 fallback
            tunnel.play_api_calls = 0
            tunnel.video_page_calls = 0
            tunnel.tier1_mode = "403"
            tunnel.tier2_mode = "ok"
            out = await _refresh_video_play_url_detailed(
                session,
                u,
                vid,
                channel_handle="chaos_shop_r2",
                crawler=crawler,
                target_machine_id="chaos-pc-r2",
                force_page_refetch=False,
            )
            assert out.refreshed_via == "video_page"
            assert out.cover_url == "https://p16-common-sign.tiktokcdn.com/chaos-cover-r2.jpeg"
            assert tunnel.creator_list_calls == 0

        return {
            "status": "PASS",
            "tier1_http_403_escalated_to_tier2": True,
            "tier2_http_403_stopped_after_1_retry": True,
            "crawl_channel_calls": 0,
            "ws_refreshing_url_emitted": True,
            "distinct_retry_message_ids": True,
        }
    finally:
        await close_redis()
        await close_db()
        clear_settings_cache()
        for k, prev in prev_env.items():
            if prev is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = prev


async def run_e2e(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    attempt_dir = Path(args.attempt_dir).resolve()
    raw_dir = attempt_dir / args.log_subdir
    shots_dir = raw_dir / "screenshots"
    raw_dir.mkdir(parents=True, exist_ok=True)
    shots_dir.mkdir(parents=True, exist_ok=True)

    live_env = _load_live_env(Path(args.env_live))
    shopee_cookie = str(live_env.get("SHOPEE_COOKIE_1") or "").strip()

    pg_mig_asyncpg = (
        f"postgresql://{DEFAULT_PG_MIG_USER}:{DEFAULT_PG_MIG_PASS}@"
        f"{DEFAULT_PG_HOST}:{DEFAULT_PG_PORT}/{DEFAULT_PG_DB}"
    )
    pg_app_async = (
        f"postgresql+asyncpg://{DEFAULT_PG_APP_USER}:{DEFAULT_PG_APP_PASS}@"
        f"{DEFAULT_PG_HOST}:{DEFAULT_PG_PORT}/{DEFAULT_PG_DB}"
    )

    await _prepare_clean_db_and_redis(repo_root, DEFAULT_PG_DB, DEFAULT_REDIS_DB)

    # Verify svs_app role privileges strictly
    conn_role = await asyncpg.connect(pg_mig_asyncpg)
    try:
        role_row = await conn_role.fetchrow(
            "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = $1",
            DEFAULT_PG_APP_USER,
        )
        assert role_row is not None and role_row["rolsuper"] is False and role_row["rolbypassrls"] is False, (
            f"svs_app must be NOSUPERUSER NOBYPASSRLS, got {role_row}"
        )
    finally:
        await conn_role.close()

    with tempfile.TemporaryDirectory(prefix="svs_r2_w6_") as tmp_str:
        tmp_dir = Path(tmp_str)
        profiles_dir = tmp_dir / "profiles"
        desktop_appdata = tmp_dir / "appdata_roaming"
        desktop_local = tmp_dir / "appdata_local"
        vps_dl_dir = tmp_dir / "vps_downloads"
        for d in (profiles_dir, desktop_appdata, desktop_local, vps_dl_dir):
            d.mkdir(parents=True, exist_ok=True)

        exe_path = tmp_dir / "ShopeeVideo.exe"
        await asyncio.to_thread(_build_desktop_exe, repo_root, exe_path)

        signer_secret = secrets.token_hex(24)
        jwt_secret = secrets.token_hex(32)
        internal_secret = secrets.token_hex(24)
        master_key = secrets.token_hex(32)
        vite_cfg = _write_vite_r2_config(tmp_dir, repo_root / "frontend", args.api_port, args.vite_port)

        procs: list[subprocess.Popen[Any]] = []
        log_handles: list[Any] = []
        screenshots: list[str] = []
        tc_results: dict[str, Any] = {}

        try:
            signer_env = os.environ.copy()
            signer_env.update(
                {
                    "SVS_SIGNER_HOST": "127.0.0.1",
                    "SVS_SIGNER_PORT": str(args.signer_port),
                    "SIGNER_POOL_SECRET": signer_secret,
                    "SVS_PROFILES_DIR": str(profiles_dir),
                    "SVS_SIGNER_WORKERS": "2",
                    "SVS_PROVISION_WORKERS": "1",
                    "SVS_MAX_SIGNS_PER_WORKER": "100",
                    "SVS_ROOTFS_PATH": DEFAULT_ROOTFS,
                    "SVS_SIGNER_SRC_DIR": DEFAULT_SIGNER_SRC,
                }
            )
            signer_log = raw_dir / "signer_r2_w6.log"
            signer_proc, fh_sgn = _spawn_process(
                [sys.executable, "-u", str(repo_root / "signer-pool" / "pool_server.py")],
                cwd=repo_root / "signer-pool",
                env=signer_env,
                log_path=signer_log,
            )
            log_handles.append(fh_sgn)
            procs.append(signer_proc)
            _wait_for_port_sync("127.0.0.1", args.signer_port, signer_proc, "signer-pool", log_path=signer_log)

            api_env = os.environ.copy()
            api_env.pop("MIGRATION_DATABASE_URL", None)
            api_env.update(
                {
                    "APP_ENV": "local",
                    "DATABASE_URL": pg_app_async,
                    "REDIS_QUEUE_URL": DEFAULT_REDIS_QUEUE_URL,
                    "REDIS_CACHE_URL": DEFAULT_REDIS_CACHE_URL,
                    "REDIS_KEY_PREFIX": DEFAULT_REDIS_PREFIX,
                    "SVS_MASTER_KEY": master_key,
                    "JWT_SECRET": jwt_secret,
                    "INTERNAL_SECRET": internal_secret,
                    "INTERNAL_API_BASE_URL": f"http://127.0.0.1:{args.api_port}",
                    "SIGNER_POOL_HOST": "127.0.0.1",
                    "SIGNER_POOL_PORT": str(args.signer_port),
                    "SIGNER_POOL_SECRET": signer_secret,
                    "LOCAL_DOWNLOAD_DIR": str(vps_dl_dir),
                    "SMTP_HOST": "",
                }
            )
            api_log = raw_dir / "backend_api_r2_w6.log"
            api_proc, fh_api = _spawn_process(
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
                ],
                cwd=repo_root / "backend",
                env=api_env,
                log_path=api_log,
            )
            log_handles.append(fh_api)
            procs.append(api_proc)
            _wait_for_port_sync("127.0.0.1", args.api_port, api_proc, "uvicorn", log_path=api_log)

            vite_log = raw_dir / "vite_r2_w6.log"
            vite_proc, fh_vite = _spawn_process(
                ["cmd", "/c", "npx", "vite", "--config", str(vite_cfg), "--port", str(args.vite_port), "--strictPort"],
                cwd=repo_root / "frontend",
                env=os.environ.copy(),
                log_path=vite_log,
            )
            log_handles.append(fh_vite)
            procs.append(vite_proc)
            _wait_for_port_sync("127.0.0.1", args.vite_port, vite_proc, "vite", log_path=vite_log)

            vite_url = f"http://127.0.0.1:{args.vite_port}"
            api_url = f"http://127.0.0.1:{args.api_port}"
            recorder = NetworkAndConsoleRecorder(vite_port=args.vite_port, api_port=args.api_port)

            email_a = f"r2_w6_a_{uuid.uuid4().hex[:6]}@test.local"
            pw_a = "R2Wave6PassA!123"
            email_b = f"r2_w6_b_{uuid.uuid4().hex[:6]}@test.local"
            pw_b = "R2Wave6PassB!123"

            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                try:
                    ctx_a = await browser.new_context(viewport={"width": 1920, "height": 1080})
                    ctx_b = await browser.new_context(viewport={"width": 1920, "height": 1080})
                    page_a = await ctx_a.new_page()
                    page_b = await ctx_b.new_page()
                    recorder.attach(page_a, "tenant_a")
                    recorder.attach(page_b, "tenant_b")

                    await _register_verify_login_ui(page_a, vite_url, pg_mig_asyncpg, "Tenant A R2", email_a, pw_a, recorder)
                    uid_a = await _upgrade_user_plan(pg_mig_asyncpg, email_a, "vip1")
                    await _register_verify_login_ui(page_b, vite_url, pg_mig_asyncpg, "Tenant B R2", email_b, pw_b, recorder)
                    await _upgrade_user_plan(pg_mig_asyncpg, email_b, "vip1")

                    token_a = await _login_api_token(args.api_port, email_a, pw_a)
                    token_b = await _login_api_token(args.api_port, email_b, pw_b)
                    hdrs_a = {"Authorization": f"Bearer {token_a}"}
                    hdrs_b = {"Authorization": f"Bearer {token_b}"}

                    # Pair live ShopeeVideo.exe for Tenant A
                    await page_a.get_by_test_id("topbar-desktop-button").click()
                    await page_a.get_by_test_id("desktop-modal").wait_for(state="visible", timeout=10000)
                    await page_a.get_by_test_id("desktop-generate-pair-code").click()
                    await page_a.get_by_test_id("desktop-pair-code-copy").wait_for(state="visible", timeout=15000)
                    pair_code = (await page_a.get_by_test_id("desktop-pair-code-value").inner_text()).strip()

                    desk_env = os.environ.copy()
                    desk_env.update(
                        {
                            "SVS_DEV_MODE": "true",
                            "APPDATA": str(desktop_appdata),
                            "LOCALAPPDATA": str(desktop_local),
                        }
                    )
                    desk_log = raw_dir / "desktop_exe_r2_w6.log"
                    desk_proc, fh_desk = _spawn_process(
                        [
                            str(exe_path),
                            "-register-uri=false",
                            "-server",
                            api_url,
                            "-preview-addr",
                            f"127.0.0.1:{args.preview_port}",
                            "-pair",
                            pair_code,
                        ],
                        cwd=tmp_dir,
                        env=desk_env,
                        log_path=desk_log,
                    )
                    log_handles.append(fh_desk)
                    procs.append(desk_proc)
                    _wait_for_port_sync("127.0.0.1", args.preview_port, desk_proc, "ShopeeVideo.exe", log_path=desk_log)

                    await page_a.locator('[data-testid="topbar-desktop-button"]:has-text("Online")').wait_for(
                        state="visible", timeout=25000
                    )
                    await _save_shot(page_a, shots_dir, "01_desktop_paired_online.png", screenshots)
                    await page_a.keyboard.press("Escape")
                    await page_a.get_by_test_id("desktop-modal").wait_for(state="hidden", timeout=8000)

                    local_data_dir = desktop_local / "ShopeeVideoStudio"
                    media_dir = local_data_dir / "media"
                    renders_dir = local_data_dir / "renders"

                    async with httpx.AsyncClient(timeout=120.0) as api_client:
                        devs_r = await api_client.get(f"{api_url}/api/v3/desktop/devices", headers=hdrs_a)
                        assert devs_r.status_code == 200
                        devs = devs_r.json().get("items") or []
                        assert devs and devs[0].get("online") is True
                        machine_id_a = str(devs[0]["machine_id"])

                        # Bind real Shopee account for Tenant A if cookie available
                        acc_id_a = ""
                        if shopee_cookie:
                            acc_r = await api_client.post(
                                f"{api_url}/api/v3/accounts",
                                headers=hdrs_a,
                                json={"name": "Shopee R2 Live", "cookie": shopee_cookie},
                            )
                            if acc_r.status_code in (200, 201):
                                acc_id_a = str(acc_r.json()["id"])
                                await api_client.patch(
                                    f"{api_url}/api/v3/accounts/{acc_id_a}",
                                    headers=hdrs_a,
                                    json={"no_cart_policy": "post_without_cart"},
                                )

                        # ==================== 1. TC-W6.0: Live @tramtramthattha crawl & M0 OEC 800x800 ====================
                        await recorder.reset_burst_window()
                        await _click_nav(page_a, "Kênh TikTok")
                        await page_a.get_by_role("button", name="Thêm kênh").first.click()
                        dlg = page_a.get_by_role("dialog")
                        await dlg.wait_for(state="visible", timeout=10000)
                        await dlg.get_by_placeholder("@reviewgiadung hoặc https://www.tiktok.com/@...").fill(f"@{LIVE_CHANNEL_HANDLE}")
                        await dlg.get_by_role("button", name="Thêm kênh").click()
                        await dlg.wait_for(state="hidden", timeout=15000)

                        ch_row = page_a.locator("tbody tr", has_text=LIVE_CHANNEL_HANDLE).first
                        await ch_row.wait_for(state="visible", timeout=10000)
                        await ch_row.get_by_role("button", name="Quét", exact=True).click()
                        await page_a.locator(f"tbody tr:has-text('{LIVE_CHANNEL_HANDLE}')", has_text=re.compile(r"Đã quét xong|Quét một phần")).wait_for(
                            state="visible", timeout=90000
                        )
                        await page_a.wait_for_timeout(400)
                        await _save_shot(page_a, shots_dir, "02_channels_crawled_tramtramthattha.png", screenshots)

                        mt_r = await api_client.get(f"{api_url}/api/v3/matching/table?page=1&page_size=20", headers=hdrs_a)
                        assert mt_r.status_code == 200
                        mt_items = mt_r.json().get("items") or []
                        assert mt_items, "Expected EC products from @tramtramthattha"

                        sample_prod = next((it for it in mt_items if it.get("images")), mt_items[0])
                        sample_pid = str(sample_prod["product_id"])
                        sample_imgs = list(sample_prod.get("images") or [])
                        assert sample_imgs, f"Product {sample_pid} has no extracted images!"
                        for item in mt_items:
                            for u in item.get("images") or []:
                                assert FAKE_SHOPIFY_ICON not in u.lower(), f"Fake Shopify icon leaked: {u}"
                            assert FAKE_SHOPIFY_ICON not in str(item.get("cover_url") or "").lower()

                        sample_img_url = sample_imgs[0]
                        assert "p16-oec-" in sample_img_url or sample_img_url.startswith("https://"), sample_img_url
                        img_probe = await api_client.get(sample_img_url)
                        assert img_probe.status_code == 200, f"OEC image HTTP {img_probe.status_code}: {sample_img_url}"
                        assert "image/jpeg" in img_probe.headers.get("content-type", "").lower()
                        assert len(img_probe.content) > 1000

                        await recorder.reset_burst_window()
                        await _click_nav(page_a, "Ghép sản phẩm")
                        await page_a.locator("tbody tr").first.wait_for(state="visible", timeout=15000)
                        await page_a.wait_for_timeout(800)
                        assert FAKE_SHOPIFY_ICON not in (await page_a.content()).lower()
                        await _save_shot(page_a, shots_dir, "03_matching_table_real_oec_images.png", screenshots)

                        # M4: MatchingSearchModal "Làm mới ảnh" button + 0 channel crawl
                        ledger_before_m4 = await _query_ledger_counts(pg_mig_asyncpg, uid_a)
                        await page_a.locator("tbody tr").first.click()
                        search_dlg = page_a.get_by_role("dialog")
                        await search_dlg.wait_for(state="visible", timeout=10000)
                        ref_img_btn = search_dlg.get_by_test_id("refresh-product-media-btn")
                        await ref_img_btn.wait_for(state="visible", timeout=8000)
                        await ref_img_btn.click()
                        await page_a.locator("text=/Đã làm mới .* ảnh sản phẩm/i").wait_for(state="visible", timeout=25000)
                        await _save_shot(page_a, shots_dir, "04_matching_modal_refresh_images.png", screenshots)
                        await page_a.keyboard.press("Escape")
                        await search_dlg.wait_for(state="hidden", timeout=8000)

                        ledger_after_m4 = await _query_ledger_counts(pg_mig_asyncpg, uid_a)
                        assert ledger_after_m4.get("tiktok.creator.item_list", 0) == ledger_before_m4.get("tiktok.creator.item_list", 0)
                        assert ledger_after_m4.get("tiktok.video.page_detail", 0) == ledger_before_m4.get("tiktok.video.page_detail", 0) + 1
                        assert not any(vps_dl_dir.rglob("*")), "VPS must stay 0 bytes after refresh-media!"

                        # M4 auto-rescue in matching/search(mode="image") when product has legacy fake Shopify icon or 404 image
                        if acc_id_a:
                            conn_m4 = await asyncpg.connect(pg_mig_asyncpg)
                            try:
                                await conn_m4.execute("SELECT set_config('app.current_user_id', $1, false)", uid_a)
                                fake_icon_url = f"https://p16-oec-va.ibyteimg.com/tos-maliva-i-o3syd03w52-us/{FAKE_SHOPIFY_ICON}"
                                await conn_m4.execute(
                                    "UPDATE tiktok_products SET cover_url = $1, images_json = $2::jsonb "
                                    "WHERE user_id = $3::uuid AND product_id = $4",
                                    fake_icon_url,
                                    json.dumps([fake_icon_url]),
                                    uid_a,
                                    sample_pid,
                                )
                            finally:
                                await conn_m4.close()

                            rescue_r = await api_client.post(
                                f"{api_url}/api/v3/matching/search",
                                headers=hdrs_a,
                                json={"product_id": sample_pid, "account_id": acc_id_a, "mode": "image", "limit": 5},
                            )
                            assert rescue_r.status_code == 200, f"M4 fake-icon rescue failed: {rescue_r.status_code} {rescue_r.text}"
                            assert int(rescue_r.json().get("cropped_width") or 0) > 0

                            # Also test M4 dead 404 URL -> is_image_fetch_recoverable_error auto-rescue
                            conn_m4b = await asyncpg.connect(pg_mig_asyncpg)
                            try:
                                await conn_m4b.execute("SELECT set_config('app.current_user_id', $1, false)", uid_a)
                                dead_404 = "https://p16-oec-sg.ibyteimg.com/tos-alisg-i-aphluv4xwc-sg/00000000000000000000000000000000~tplv-aphluv4xwc-resize-jpeg:800:800.jpeg"
                                await conn_m4b.execute(
                                    "UPDATE tiktok_products SET cover_url = $1, images_json = $2::jsonb "
                                    "WHERE user_id = $3::uuid AND product_id = $4",
                                    dead_404,
                                    json.dumps([dead_404]),
                                    uid_a,
                                    sample_pid,
                                )
                            finally:
                                await conn_m4b.close()

                            rescue_404 = await api_client.post(
                                f"{api_url}/api/v3/matching/search",
                                headers=hdrs_a,
                                json={
                                    "product_id": sample_pid,
                                    "account_id": acc_id_a,
                                    "mode": "image",
                                    "crop_box": {"x": 0.1, "y": 0.1, "w": 0.8, "h": 0.8},
                                    "limit": 5,
                                },
                            )
                            assert rescue_404.status_code == 200, f"M4 404 auto-rescue failed: {rescue_404.status_code} {rescue_404.text}"
                            assert rescue_404.json().get("cached") is False
                            assert int(rescue_404.json().get("cropped_width") or 0) > 0

                        tc_results["TC-W6.0"] = {
                            "status": "PASS",
                            "channel": LIVE_CHANNEL_HANDLE,
                            "ec_products_count": len(mt_items),
                            "sample_product_id": sample_pid,
                            "sample_images_count": len(sample_imgs),
                            "sample_image_url": sample_img_url,
                            "sample_image_http_status": img_probe.status_code,
                            "sample_image_content_type": img_probe.headers.get("content-type"),
                            "sample_image_bytes": len(img_probe.content),
                            "fake_shopify_icon_occurrences": 0,
                        }
                        tc_results["TC-W6.6"] = {
                            "status": "PASS",
                            "product_id": sample_pid,
                            "modal_refresh_media_ok": True,
                            "auto_rescue_fake_icon_and_404_ok": bool(acc_id_a),
                            "vps_bytes": 0,
                        }

                        # ==================== 2. TC-W6.3, TC-W6.4, TC-W6.5: 2-tier refresh & HTTP 403 retry ====================
                        vids_r = await api_client.get(
                            f"{api_url}/api/v3/library/videos?channel={LIVE_CHANNEL_HANDLE}&page_size=30",
                            headers=hdrs_a,
                        )
                        assert vids_r.status_code == 200
                        vids_list = vids_r.json().get("items") or []
                        refreshable_vids: list[str] = []
                        for cand in vids_list:
                            vid_cand = str(cand["video_id"])
                            rr = await api_client.post(
                                f"{api_url}/api/v3/library/videos/{vid_cand}/refresh",
                                headers=hdrs_a,
                                json={"force_page_refetch": True},
                            )
                            if rr.status_code == 200 and rr.json().get("play_api_url") and rr.json().get("play_url"):
                                refreshable_vids.append(vid_cand)
                                if len(refreshable_vids) >= 3:
                                    break
                        assert len(refreshable_vids) >= 2, f"Need at least 2 live refreshable videos, found {refreshable_vids}"
                        vid_1, vid_2 = refreshable_vids[0], refreshable_vids[1]
                        vid_3 = refreshable_vids[2] if len(refreshable_vids) >= 3 else ""

                        # Tier 1 only (`force_page_refetch=False`) -> 0 page_detail, 0 crawl_channel
                        led_t1_before = await _query_ledger_counts(pg_mig_asyncpg, uid_a)
                        t1_r = await api_client.post(
                            f"{api_url}/api/v3/library/videos/{vid_1}/refresh",
                            headers=hdrs_a,
                            json={"force_page_refetch": False},
                        )
                        assert t1_r.status_code == 200, t1_r.text
                        assert t1_r.json()["refreshed_via"] == "play_api"
                        assert t1_r.json()["followed_redirects"] is False
                        led_t1_after = await _query_ledger_counts(pg_mig_asyncpg, uid_a)
                        assert led_t1_after.get("tiktok.video.resolve_play_url", 0) == led_t1_before.get("tiktok.video.resolve_play_url", 0) + 1
                        assert led_t1_after.get("tiktok.video.page_detail", 0) == led_t1_before.get("tiktok.video.page_detail", 0)
                        assert led_t1_after.get("tiktok.creator.item_list", 0) == led_t1_before.get("tiktok.creator.item_list", 0)

                        # Tier 1 fails (tampered play_api_url) -> auto-escalates to Tier 2 (`video_page`), 0 crawl_channel
                        conn_t2 = await asyncpg.connect(pg_mig_asyncpg)
                        try:
                            await conn_t2.execute("SELECT set_config('app.current_user_id', $1, false)", uid_a)
                            await conn_t2.execute(
                                "UPDATE tiktok_videos SET play_api_url = $1 WHERE user_id = $2::uuid AND video_id = $3",
                                "https://www.tiktok.com/aweme/v1/play/?video_id=bad403&file_id=bad403&item_id=0&signaturev3=BAD403SIG",
                                uid_a,
                                vid_1,
                            )
                        finally:
                            await conn_t2.close()

                        led_t2_before = await _query_ledger_counts(pg_mig_asyncpg, uid_a)
                        t2_r = await api_client.post(
                            f"{api_url}/api/v3/library/videos/{vid_1}/refresh",
                            headers=hdrs_a,
                            json={"force_page_refetch": False},
                        )
                        assert t2_r.status_code == 200, t2_r.text
                        assert t2_r.json()["refreshed_via"] == "video_page"
                        assert "BAD403SIG" not in t2_r.json()["play_api_url"]
                        led_t2_after = await _query_ledger_counts(pg_mig_asyncpg, uid_a)
                        assert led_t2_after.get("tiktok.video.page_detail", 0) == led_t2_before.get("tiktok.video.page_detail", 0) + 1
                        assert led_t2_after.get("tiktok.creator.item_list", 0) == led_t2_before.get("tiktok.creator.item_list", 0)

                        # UI LibraryPage `Làm mới link & ảnh bìa`
                        await recorder.reset_burst_window()
                        await _click_nav(page_a, "Thư viện video")
                        async with page_a.expect_response(
                            lambda r: "/api/v3/library/videos" in r.url and f"search={vid_1}" in r.url and r.status == 200
                        ):
                            await page_a.get_by_placeholder("Tìm mô tả, mã video...").fill(vid_1)
                        await page_a.locator("tbody tr").first.wait_for(state="visible", timeout=10000)
                        await page_a.locator("tbody tr").first.click()
                        await page_a.locator(f"text=ID: {vid_1}").wait_for(state="visible", timeout=10000)
                        await page_a.get_by_role("button", name="Làm mới link & ảnh bìa").wait_for(state="visible", timeout=10000)
                        await page_a.get_by_role("button", name="Làm mới link & ảnh bìa").click()
                        await page_a.locator("text=/Đã làm mới link tải/i").wait_for(state="visible", timeout=25000)
                        await _save_shot(page_a, shots_dir, "05_library_refresh_link_and_cover.png", screenshots)
                        await page_a.keyboard.press("Escape")

                        # M3 Live `ShopeeVideo.exe` HTTP 403 CDN on play_url -> auto-refresh & 1-time retry -> COMPLETED
                        conn_m3 = await asyncpg.connect(pg_mig_asyncpg)
                        try:
                            await conn_m3.execute("SELECT set_config('app.current_user_id', $1, false)", uid_a)
                            cur_play_1 = str(
                                await conn_m3.fetchval(
                                    "SELECT play_url FROM tiktok_videos WHERE user_id = $1::uuid AND video_id = $2",
                                    uid_a,
                                    vid_1,
                                )
                                or ""
                            )
                            cur_play_2 = str(
                                await conn_m3.fetchval(
                                    "SELECT play_url FROM tiktok_videos WHERE user_id = $1::uuid AND video_id = $2",
                                    uid_a,
                                    vid_2,
                                )
                                or ""
                            )
                            await conn_m3.execute(
                                "UPDATE tiktok_videos SET play_url = $1 WHERE user_id = $2::uuid AND video_id = $3",
                                _tamper_tiktok_cdn_url_403(cur_play_1),
                                uid_a,
                                vid_1,
                            )
                            # On vid_2, tamper BOTH play_url AND play_api_url so M3 exercises Tier 1 -> Tier 2 rescue
                            await conn_m3.execute(
                                "UPDATE tiktok_videos SET play_url = $1, play_api_url = $2 "
                                "WHERE user_id = $3::uuid AND video_id = $4",
                                _tamper_tiktok_cdn_url_403(cur_play_2),
                                "https://www.tiktok.com/aweme/v1/play/?video_id=bad403&file_id=bad403&item_id=0&signaturev3=BAD403SIG",
                                uid_a,
                                vid_2,
                            )
                        finally:
                            await conn_m3.close()

                        dl1_r = await api_client.post(
                            f"{api_url}/api/v3/downloads",
                            headers=hdrs_a,
                            json={"video_id": vid_1},
                        )
                        assert dl1_r.status_code == 201 and dl1_r.json()["completed"] == 1, dl1_r.text
                        src1_path = media_dir / f"src_{vid_1}.mp4"
                        assert src1_path.is_file() and src1_path.stat().st_size > 10000

                        dl2_r = await api_client.post(
                            f"{api_url}/api/v3/downloads",
                            headers=hdrs_a,
                            json={"video_id": vid_2},
                        )
                        assert dl2_r.status_code == 201 and dl2_r.json()["completed"] == 1, dl2_r.text
                        src2_path = media_dir / f"src_{vid_2}.mp4"
                        assert src2_path.is_file() and src2_path.stat().st_size > 10000

                        if vid_3:
                            dl3_r = await api_client.post(
                                f"{api_url}/api/v3/downloads",
                                headers=hdrs_a,
                                json={"video_id": vid_3},
                            )
                            assert dl3_r.status_code == 201 and dl3_r.json()["completed"] == 1, dl3_r.text

                        assert not any(vps_dl_dir.rglob("*")), "VPS must remain 0 bytes after downloads!"

                        # Verify WS `download.progress(stage="refreshing_url")` reached browser
                        assert any(
                            ev["event"] == "download.progress" and ev["data"].get("stage") == "refreshing_url"
                            for ev in recorder.ws_events
                        ), f"Expected WS download.progress stage=refreshing_url, got {recorder.ws_events}"

                        # Hard 403 loop prevention test on live stack
                        dead_vid = "7599000000000000403"
                        conn_dead = await asyncpg.connect(pg_mig_asyncpg)
                        try:
                            await conn_dead.execute("SELECT set_config('app.current_user_id', $1, false)", uid_a)
                            await conn_dead.execute(
                                "INSERT INTO tiktok_videos (user_id, video_id, description, play_url, play_api_url) "
                                "VALUES ($1::uuid, $2, 'Dead 403 video', $3, $4)",
                                uid_a,
                                dead_vid,
                                _tamper_tiktok_cdn_url_403(cur_play_1),
                                "https://www.tiktok.com/aweme/v1/play/?video_id=dead403&signaturev3=BAD403",
                            )
                        finally:
                            await conn_dead.close()

                        led_dead_before = await _query_ledger_counts(pg_mig_asyncpg, uid_a)
                        dl_dead_r = await api_client.post(
                            f"{api_url}/api/v3/downloads",
                            headers=hdrs_a,
                            json={"video_id": dead_vid},
                        )
                        assert dl_dead_r.status_code == 201 and dl_dead_r.json()["failed"] == 1, dl_dead_r.text
                        assert dl_dead_r.json()["jobs"][0]["status"] == "FAILED"
                        assert "1 lần thử lại" in dl_dead_r.json()["jobs"][0]["error"]
                        led_dead_after = await _query_ledger_counts(pg_mig_asyncpg, uid_a)
                        resolve_delta = led_dead_after.get("tiktok.video.resolve_play_url", 0) - led_dead_before.get("tiktok.video.resolve_play_url", 0)
                        assert resolve_delta in (1, 2), f"Expected 1 or 2 bounded resolve_play_url calls, got {resolve_delta}"
                        assert led_dead_after.get("tiktok.creator.item_list", 0) == led_dead_before.get("tiktok.creator.item_list", 0)

                        # Deterministic literal HTTP 403 check on Tier 1 & Tier 2
                        chaos_403_res = await _run_controlled_http403_tier1_tier2_check(
                            repo_root=repo_root,
                            pg_db=DEFAULT_PG_DB,
                            redis_db=DEFAULT_REDIS_DB,
                        )
                        tc_results["TC-W6.3"] = {"status": "PASS", "tier1_play_api": True, "tier2_video_page": True, "crawl_channel_calls": 0}
                        tc_results["TC-W6.4"] = {"status": "PASS", "live_crawl_and_refresh_preserved_non_empty": True}
                        tc_results["TC-W6.5"] = {
                            "status": "PASS",
                            "live_vid_1_src_bytes": src1_path.stat().st_size,
                            "live_vid_2_tier2_src_bytes": src2_path.stat().st_size,
                            "live_dead_403_single_retry_failed": True,
                            "chaos_literal_403": chaos_403_res,
                            "vps_bytes": 0,
                        }

                        # ==================== 3. TC-W6.1 & TC-W6.2: Mix 2x WITHOUT vs WITH PublishJob(SCHEDULED) ====================
                        await recorder.reset_burst_window()
                        await _click_nav(page_a, "Video Mix Studio")
                        await page_a.get_by_placeholder("Tìm mã video, mô tả...").fill(vid_1)
                        row_mix_1 = page_a.locator("tbody tr", has_text=vid_1).first
                        await row_mix_1.wait_for(state="visible", timeout=10000)

                        # Mix #1
                        await row_mix_1.get_by_role("button", name="Mix", exact=True).click()
                        await page_a.locator("text=/Mix hoàn tất: 1 thành công/i").wait_for(state="visible", timeout=90000)
                        await page_a.wait_for_timeout(400)
                        v_after_m1 = (
                            await api_client.get(f"{api_url}/api/v3/studio/videos?search={vid_1}&page_size=5", headers=hdrs_a)
                        ).json()["items"][0]
                        rnd_1 = str(v_after_m1["latest_render_asset_id"])
                        assert rnd_1 and (renders_dir / f"{rnd_1}.mp4").is_file()
                        await _save_shot(page_a, shots_dir, "06_studio_mixed_1.png", screenshots)

                        # Mix #2 WITHOUT active PublishJob -> rnd_1.mp4 MUST be deleted from disk & media_assets, render_jobs keeps 2 rows
                        await row_mix_1.get_by_role("button", name="Mix", exact=True).click()
                        await page_a.wait_for_timeout(600)
                        rnd_2 = ""
                        for _ in range(90):
                            st_v = (
                                await api_client.get(f"{api_url}/api/v3/studio/videos?search={vid_1}&page_size=5", headers=hdrs_a)
                            ).json()["items"][0]
                            cand_rnd = str(st_v.get("latest_render_asset_id") or "")
                            if cand_rnd and cand_rnd != rnd_1 and not (renders_dir / f"{rnd_1}.mp4").exists():
                                rnd_2 = cand_rnd
                                break
                            await asyncio.sleep(0.5)
                        assert rnd_2 and rnd_2 != rnd_1, "Mix #2 did not prune rnd_1.mp4 on disk"
                        assert not (renders_dir / f"{rnd_1}.mp4").exists(), f"{rnd_1}.mp4 should be pruned on disk!"
                        assert (renders_dir / f"{rnd_2}.mp4").is_file(), f"{rnd_2}.mp4 missing on disk!"

                        conn_m1 = await asyncpg.connect(pg_mig_asyncpg)
                        try:
                            await conn_m1.execute("SELECT set_config('app.current_user_id', $1, false)", uid_a)
                            rj_cnt_2 = int(
                                await conn_m1.fetchval(
                                    "SELECT COUNT(*) FROM render_jobs WHERE user_id = $1::uuid AND video_id = $2",
                                    uid_a,
                                    vid_1,
                                )
                            )
                            ma_rnd1 = await conn_m1.fetchval(
                                "SELECT COUNT(*) FROM media_assets WHERE user_id = $1::uuid AND asset_id = $2",
                                uid_a,
                                rnd_1,
                            )
                            assert rj_cnt_2 == 2, f"Expected 2 render_jobs history rows, got {rj_cnt_2}"
                            assert int(ma_rnd1) == 0, "rnd_1 should be deleted from media_assets"
                        finally:
                            await conn_m1.close()

                        tc_results["TC-W6.1"] = {
                            "status": "PASS",
                            "rnd_1_pruned_on_disk": True,
                            "rnd_2_kept_on_disk": True,
                            "render_jobs_preserved": 2,
                        }

                        # Mix #3 WITH PublishJob(SCHEDULED, local_asset_id=rnd_2) -> rnd_2 MUST be protected!
                        assert acc_id_a, "Need bound Shopee account in .env.live_test.local for PublishJob protection & publish check"
                        sched_dt = (datetime.now(UTC) + timedelta(hours=4)).isoformat()
                        pj_sched_r = await api_client.post(
                            f"{api_url}/api/v3/publishing/jobs",
                            headers={**hdrs_a, "Idempotency-Key": str(uuid.uuid4())},
                            json={
                                "account_id": acc_id_a,
                                "video_id": vid_1,
                                "local_asset_id": rnd_2,
                                "caption": "Bảo vệ bản Mix cũ đang hẹn lịch #wave6",
                                "scheduled_at": sched_dt,
                            },
                        )
                        assert pj_sched_r.status_code in (200, 201), pj_sched_r.text
                        sched_job_id = str(pj_sched_r.json()["id"])

                        await row_mix_1.get_by_role("button", name="Mix", exact=True).click()
                        rnd_3 = ""
                        for _ in range(90):
                            st_v3 = (
                                await api_client.get(f"{api_url}/api/v3/studio/videos?search={vid_1}&page_size=5", headers=hdrs_a)
                            ).json()["items"][0]
                            cand_rnd3 = str(st_v3.get("latest_render_asset_id") or "")
                            if cand_rnd3 and cand_rnd3 != rnd_2:
                                rnd_3 = cand_rnd3
                                break
                            await asyncio.sleep(0.5)
                        assert rnd_3 and rnd_3 != rnd_2
                        assert (renders_dir / f"{rnd_2}.mp4").is_file(), "Scheduled rnd_2.mp4 MUST be protected on disk!"
                        assert (renders_dir / f"{rnd_3}.mp4").is_file(), "New rnd_3.mp4 missing on disk!"

                        # Cancel/Delete scheduled job in UI -> rnd_2.mp4 MUST auto-prune immediately!
                        await recorder.reset_burst_window()
                        await _click_nav(page_a, "Đăng & Lịch")
                        job_row = page_a.locator("tbody tr", has_text="Bảo vệ bản Mix cũ đang hẹn lịch").first
                        await job_row.wait_for(state="visible", timeout=10000)
                        await job_row.get_by_label("Xóa bài đăng").click()
                        del_dlg = page_a.get_by_role("dialog")
                        await del_dlg.wait_for(state="visible", timeout=8000)
                        await del_dlg.get_by_role("button", name="Xác nhận xóa").click()
                        await del_dlg.wait_for(state="hidden", timeout=10000)

                        for _ in range(25):
                            if not (renders_dir / f"{rnd_2}.mp4").exists():
                                break
                            await asyncio.sleep(0.3)
                        assert not (renders_dir / f"{rnd_2}.mp4").exists(), (
                            f"rnd_2.mp4 should be auto-pruned right after cancelling scheduled PublishJob {sched_job_id}!"
                        )
                        assert (renders_dir / f"{rnd_3}.mp4").is_file()

                        conn_m1b = await asyncpg.connect(pg_mig_asyncpg)
                        try:
                            await conn_m1b.execute("SELECT set_config('app.current_user_id', $1, false)", uid_a)
                            rj_cnt_3 = int(
                                await conn_m1b.fetchval(
                                    "SELECT COUNT(*) FROM render_jobs WHERE user_id = $1::uuid AND video_id = $2",
                                    uid_a,
                                    vid_1,
                                )
                            )
                            ma_rnd2 = int(
                                await conn_m1b.fetchval(
                                    "SELECT COUNT(*) FROM media_assets WHERE user_id = $1::uuid AND asset_id = $2",
                                    uid_a,
                                    rnd_2,
                                )
                            )
                            assert rj_cnt_3 == 3, f"Expected 3 render_jobs history rows, got {rj_cnt_3}"
                            assert ma_rnd2 == 0, "rnd_2 should be removed from media_assets after cancel"
                        finally:
                            await conn_m1b.close()

                        tc_results["TC-W6.2"] = {
                            "status": "PASS",
                            "rnd_2_protected_while_scheduled": True,
                            "rnd_2_pruned_immediately_after_cancel": True,
                            "render_jobs_preserved": 3,
                        }

                        # ==================== 4. TC-W6.7 & TC-W6.8: Settings `Dọn tệp tạm & Mix cũ PC` ====================
                        # Mix vid_2 so it has a render asset, backdate its mtime > 15 days, and create a protected render on vid_1
                        await recorder.reset_burst_window()
                        await _click_nav(page_a, "Video Mix Studio")
                        await page_a.get_by_placeholder("Tìm mã video, mô tả...").fill(vid_2)
                        row_mix_2 = page_a.locator("tbody tr", has_text=vid_2).first
                        await row_mix_2.wait_for(state="visible", timeout=10000)
                        await row_mix_2.get_by_role("button", name="Mix", exact=True).click()
                        rnd_v2_unprot = ""
                        for _ in range(90):
                            st_v2 = (
                                await api_client.get(f"{api_url}/api/v3/studio/videos?search={vid_2}&page_size=5", headers=hdrs_a)
                            ).json()["items"][0]
                            if st_v2.get("mix_status") == "MIXED" and st_v2.get("latest_render_asset_id"):
                                rnd_v2_unprot = str(st_v2["latest_render_asset_id"])
                                break
                            await asyncio.sleep(0.5)
                        assert rnd_v2_unprot and (renders_dir / f"{rnd_v2_unprot}.mp4").is_file()

                        # Create scheduled job protecting rnd_3 on vid_1, and backdate both rnd_3.mp4 and rnd_v2_unprot.mp4 by 16 days
                        pj_prot_r = await api_client.post(
                            f"{api_url}/api/v3/publishing/jobs",
                            headers={**hdrs_a, "Idempotency-Key": str(uuid.uuid4())},
                            json={
                                "account_id": acc_id_a,
                                "video_id": vid_1,
                                "local_asset_id": rnd_3,
                                "caption": "Bảo vệ khi Dọn tệp tạm & Mix cũ PC #wave6",
                                "scheduled_at": (datetime.now(UTC) + timedelta(hours=5)).isoformat(),
                            },
                        )
                        assert pj_prot_r.status_code in (200, 201), pj_prot_r.text
                        prot_job_id = str(pj_prot_r.json()["id"])

                        old_ts = time.time() - (16 * 86400)
                        os.utime(renders_dir / f"{rnd_3}.mp4", (old_ts, old_ts))
                        os.utime(renders_dir / f"{rnd_v2_unprot}.mp4", (old_ts, old_ts))

                        await recorder.reset_burst_window()
                        await _click_nav(page_a, "Cài đặt")
                        cleanup_btn = page_a.get_by_role("button", name="Dọn tệp tạm & Mix cũ PC")
                        await cleanup_btn.wait_for(state="visible", timeout=10000)
                        await cleanup_btn.click()
                        confirm_dlg = page_a.get_by_role("dialog")
                        await confirm_dlg.wait_for(state="visible", timeout=8000)
                        dlg_txt = await confirm_dlg.inner_text()
                        assert "lịch hẹn đăng bài" in dlg_txt and "đồng bộ" in dlg_txt, dlg_txt
                        await _save_shot(page_a, shots_dir, "07_settings_cleanup_confirm.png", screenshots)
                        await confirm_dlg.get_by_role("button", name="Dọn ngay").click()
                        await confirm_dlg.wait_for(state="hidden", timeout=20000)
                        await page_a.wait_for_timeout(600)
                        await _save_shot(page_a, shots_dir, "08_settings_cleanup_completed.png", screenshots)

                        assert (renders_dir / f"{rnd_3}.mp4").is_file(), "Protected rnd_3.mp4 MUST NOT be deleted!"
                        assert not (renders_dir / f"{rnd_v2_unprot}.mp4").exists(), "Expired unprotected rnd_v2_unprot.mp4 MUST be deleted!"
                        assert any(ev["event"] == "library.synced" for ev in recorder.ws_events), "Expected WS library.synced event!"

                        # Cancel prot_job_id cleanly before Scenario 1 chaos tests
                        del_prot = await api_client.delete(f"{api_url}/api/v3/publishing/jobs/{prot_job_id}", headers=hdrs_a)
                        assert del_prot.status_code == 200

                        tc_results["TC-W6.7"] = {
                            "status": "PASS",
                            "protected_kept": rnd_3,
                            "expired_removed": rnd_v2_unprot,
                        }
                        tc_results["TC-W6.8"] = {
                            "status": "PASS",
                            "ui_dialog_verified": True,
                            "ws_library_synced_emitted": True,
                        }

                        # ==================== 5. TC-W6.9: Chaos Disk Deletion (NO restart) -> Mix & Publish + Multi-PC ====================
                        # 5a: Delete src_<vid_2>.mp4 from disk while ShopeeVideo.exe stays running -> click Mix in Studio UI -> REMOTE
                        assert src2_path.is_file()
                        assets_before_5a = _read_assets_json(local_data_dir)
                        assert f"src_{vid_2}" in assets_before_5a
                        src2_path.unlink()

                        await recorder.reset_burst_window()
                        await _click_nav(page_a, "Video Mix Studio")
                        await page_a.get_by_placeholder("Tìm mã video, mô tả...").fill(vid_2)
                        row_chaos_mix = page_a.locator("tbody tr", has_text=vid_2).first
                        await row_chaos_mix.wait_for(state="visible", timeout=10000)
                        await row_chaos_mix.get_by_role("button", name="Mix", exact=True).click()
                        await page_a.locator("text=/Mix hoàn tất: 0 thành công, 1 lỗi/i").wait_for(state="visible", timeout=20000)
                        await page_a.wait_for_timeout(500)

                        assets_after_5a = _read_assets_json(local_data_dir)
                        assert f"src_{vid_2}" not in assets_after_5a, "PruneMissingAsset must drop src_vid_2 from assets.json!"

                        conn_5a = await asyncpg.connect(pg_mig_asyncpg)
                        try:
                            await conn_5a.execute("SELECT set_config('app.current_user_id', $1, false)", uid_a)
                            st_5a = await conn_5a.fetchval(
                                "SELECT local_status FROM tiktok_videos WHERE user_id = $1::uuid AND video_id = $2",
                                uid_a,
                                vid_2,
                            )
                            assert st_5a == "REMOTE", f"Expected vid_2 local_status=REMOTE after disk delete + Mix, got {st_5a}"
                        finally:
                            await conn_5a.close()

                        # 5b: Multi-PC safety: vid_3 has MediaAsset on both live machine_id_a AND 'pc-other-alive'
                        if vid_3:
                            src3_path = media_dir / f"src_{vid_3}.mp4"
                            assert src3_path.is_file()
                            conn_5b = await asyncpg.connect(pg_mig_asyncpg)
                            try:
                                await conn_5b.execute("SELECT set_config('app.current_user_id', $1, false)", uid_a)
                                await conn_5b.execute(
                                    "INSERT INTO media_assets (user_id, asset_id, kind, device_machine_id, byte_size) "
                                    "VALUES ($1::uuid, $2, 'SOURCE', 'pc-other-alive', 9999) "
                                    "ON CONFLICT (user_id, device_machine_id, asset_id) DO NOTHING",
                                    uid_a,
                                    f"src_{vid_3}",
                                )
                            finally:
                                await conn_5b.close()
                            src3_path.unlink()
                            presets_r = await api_client.get(f"{api_url}/api/v3/studio/presets", headers=hdrs_a)
                            preset_id_a = str(presets_r.json()["items"][0]["id"])
                            mix_5b = await api_client.post(
                                f"{api_url}/api/v3/studio/mix/apply-bulk",
                                headers=hdrs_a,
                                json={"video_ids": [vid_3], "preset_id": preset_id_a},
                            )
                            assert mix_5b.status_code == 200 and mix_5b.json()["failed"] == 1
                            conn_5b_chk = await asyncpg.connect(pg_mig_asyncpg)
                            try:
                                await conn_5b_chk.execute("SELECT set_config('app.current_user_id', $1, false)", uid_a)
                                st_5b = await conn_5b_chk.fetchval(
                                    "SELECT local_status FROM tiktok_videos WHERE user_id = $1::uuid AND video_id = $2",
                                    uid_a,
                                    vid_3,
                                )
                                assert st_5b == "DOWNLOADED", (
                                    f"Multi-PC safety failed: pc-other-alive still has file, expected DOWNLOADED, got {st_5b}"
                                )
                            finally:
                                await conn_5b_chk.close()

                        # 5c: Delete rnd_3.mp4 & src_<vid_1>.mp4 on disk (NO restart) -> click `Đăng ngay` in Publishing UI -> LOCAL_ASSET_MISSING
                        pub_job_r = await api_client.post(
                            f"{api_url}/api/v3/publishing/jobs",
                            headers={**hdrs_a, "Idempotency-Key": str(uuid.uuid4())},
                            json={
                                "account_id": acc_id_a,
                                "video_id": vid_1,
                                "local_asset_id": rnd_3,
                                "caption": "Video review tiện ích hàng ngày #review",
                                "scheduled_at": (datetime.now(UTC) + timedelta(hours=6)).isoformat(),
                            },
                        )
                        assert pub_job_r.status_code in (200, 201), pub_job_r.text
                        pub_job_id = str(pub_job_r.json()["id"])

                        (renders_dir / f"{rnd_3}.mp4").unlink()
                        if src1_path.is_file():
                            src1_path.unlink()

                        await recorder.reset_burst_window()
                        await _click_nav(page_a, "Đăng & Lịch")
                        pub_row = page_a.locator("tbody tr", has_text="Video review tiện ích hàng ngày #review").first
                        await pub_row.wait_for(state="visible", timeout=10000)
                        await pub_row.get_by_role("button", name="Đăng ngay", exact=True).click()
                        await page_a.locator("text=LOCAL_ASSET_MISSING").first.wait_for(state="visible", timeout=60000)
                        await page_a.wait_for_timeout(500)
                        await _save_shot(page_a, shots_dir, "09_publish_local_asset_missing.png", screenshots)

                        assets_after_5c = _read_assets_json(local_data_dir)
                        assert rnd_3 not in assets_after_5c, "PruneMissingAsset must drop rnd_3 from assets.json on upload_cdn!"

                        conn_5c = await asyncpg.connect(pg_mig_asyncpg)
                        try:
                            await conn_5c.execute("SELECT set_config('app.current_user_id', $1, false)", uid_a)
                            pj_row = await conn_5c.fetchrow(
                                "SELECT status, error_code FROM publish_jobs WHERE id = $1::uuid",
                                pub_job_id,
                            )
                            vid1_st = await conn_5c.fetchval(
                                "SELECT local_status FROM tiktok_videos WHERE user_id = $1::uuid AND video_id = $2",
                                uid_a,
                                vid_1,
                            )
                            assert pj_row is not None and pj_row["status"] == "FAILED", pj_row
                            assert pj_row["error_code"] == "LOCAL_ASSET_MISSING", f"Expected LOCAL_ASSET_MISSING, got {pj_row}"
                            assert vid1_st == "REMOTE", f"Expected vid_1 local_status=REMOTE after missing render sync, got {vid1_st}"
                        finally:
                            await conn_5c.close()

                        await recorder.reset_burst_window()
                        await _click_nav(page_a, "Thư viện video")
                        async with page_a.expect_response(
                            lambda r: "/api/v3/library/videos" in r.url and f"search={vid_1}" in r.url and r.status == 200
                        ):
                            await page_a.get_by_placeholder("Tìm mô tả, mã video...").fill(vid_1)
                        await page_a.locator("tbody tr").first.wait_for(state="visible", timeout=10000)
                        await page_a.wait_for_timeout(300)
                        assert "Chưa tải MP4" in (await page_a.locator("tbody tr").first.inner_text())
                        await _save_shot(page_a, shots_dir, "10_library_demoted_remote_after_delete.png", screenshots)

                        tc_results["TC-W6.9"] = {
                            "status": "PASS",
                            "mix_deleted_disk_demoted_remote": True,
                            "publish_deleted_disk_local_asset_missing": True,
                            "pruned_assets_json_without_restart": True,
                            "multi_pc_preserved_downloaded": bool(vid_3),
                        }

                        # ==================== 6. TC-W6.10: Live 2-Tenant FORCE RLS (Tenant B vs Tenant A) ====================
                        with recorder.allow_http_status(404):
                            rls_vid = await api_client.post(
                                f"{api_url}/api/v3/library/videos/{vid_1}/refresh",
                                headers=hdrs_b,
                                json={},
                            )
                            assert rls_vid.status_code == 404, f"RLS leak on video refresh: {rls_vid.status_code}"

                            rls_prod = await api_client.post(
                                f"{api_url}/api/v3/matching/products/{sample_pid}/refresh-media",
                                headers=hdrs_b,
                                json={},
                            )
                            assert rls_prod.status_code == 404, f"RLS leak on product refresh-media: {rls_prod.status_code}"

                            rls_tbl = await api_client.get(
                                f"{api_url}/api/v3/matching/table?page=1&page_size=20",
                                headers=hdrs_b,
                            )
                            assert rls_tbl.status_code == 200 and rls_tbl.json()["items"] == []

                            rls_cl = await api_client.post(
                                f"{api_url}/api/v3/system/cleanup-storage?target_machine_id={machine_id_a}",
                                headers=hdrs_b,
                            )
                            assert rls_cl.status_code == 200 and rls_cl.json()["desktop_online"] is False

                        # Also confirm Tenant B UI renders empty matching table cleanly
                        await _click_nav(page_b, "Ghép sản phẩm")
                        await page_b.wait_for_timeout(500)
                        assert sample_pid not in (await page_b.content())

                        await recorder.flush()
                        assert not recorder.http_5xx, f"HTTP 5xx detected: {recorder.http_5xx}"
                        assert not recorder.duplicate_details, f"Duplicate GETs detected: {recorder.duplicate_details}"
                        assert not recorder.console_errors, f"Console/page errors detected: {recorder.console_errors}"

                        tc_results["TC-W6.10"] = {
                            "status": "PASS",
                            "two_tenant_force_rls_verified": True,
                            "total_api_requests": len(recorder.network_events),
                            "duplicate_requests": len(recorder.duplicate_details),
                            "http_5xx_count": len(recorder.http_5xx),
                            "console_errors_count": len(recorder.console_errors),
                            "screenshots": screenshots,
                        }

                        (raw_dir / "network_requests.json").write_text(
                            json.dumps(
                                {
                                    "total_requests": len(recorder.network_events),
                                    "duplicate_requests": len(recorder.duplicate_details),
                                    "duplicate_details": recorder.duplicate_details,
                                    "http_5xx_count": len(recorder.http_5xx),
                                    "http_5xx": recorder.http_5xx,
                                    "events": recorder.network_events,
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
                        (raw_dir / "playwright_r2.json").write_text(
                            json.dumps(
                                {
                                    "status": "PASS",
                                    "suite": "wave_6_media_cdn_r2",
                                    "viewport": "1920x1080",
                                    "total_requests": len(recorder.network_events),
                                    "duplicate_requests": len(recorder.duplicate_details),
                                    "console_errors": len(recorder.console_errors),
                                    "http_5xx": len(recorder.http_5xx),
                                    "screenshots_count": len(screenshots),
                                    "tc_matrix": tc_results,
                                },
                                indent=2,
                                ensure_ascii=False,
                            )
                            + "\n",
                            encoding="utf-8",
                        )

                    await ctx_b.close()
                    await ctx_a.close()
                finally:
                    await browser.close()

            print(
                f"[verify_wave_6] PASS requests={len(recorder.network_events)} "
                f"duplicates=0 console_errors=0 http_5xx=0 screenshots={len(screenshots)}"
            )
            return 0
        finally:
            for proc in reversed(procs):
                _kill_process_tree(proc)
            for fh in log_handles:
                with suppress(OSError):
                    fh.close()
            _assert_ports_released([args.vite_port, args.api_port, args.signer_port, args.preview_port], timeout_sec=12.0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Wave 6 R2 Integration & Chaos E2E Verifier.")
    parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[2]))
    parser.add_argument(
        "--attempt-dir",
        default=str(Path(__file__).resolve().parents[2] / ".qa_evidence" / "wave_6_media_cdn" / "attempt_1"),
    )
    parser.add_argument("--log-subdir", default="06_r2_raw_logs")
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
