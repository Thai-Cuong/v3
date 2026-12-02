"""Reusable Tier-2 Fast-Track Playwright E2E Harness for Shopee Video Studio V3."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import redis.asyncio as aioredis
from playwright.async_api import Browser, BrowserContext, ConsoleMessage, Page, Response, async_playwright

PG_HOST = os.environ.get("SVS_TEST_PG_HOST", "127.0.0.1")
PG_PORT = int(os.environ.get("SVS_TEST_PG_PORT", "5432"))
PG_APP_USER = os.environ.get("SVS_PG_APP_USER", "svs_app")
PG_APP_PASS = os.environ.get("SVS_PG_APP_PASS", "svs_app_local_dev")
PG_MIG_USER = os.environ.get("SVS_PG_MIGRATOR_USER", "svs_migrator")
PG_MIG_PASS = os.environ.get("SVS_PG_MIGRATOR_PASS", "svs_migrator_local_dev")


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def is_port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex((host, port)) == 0


def kill_proc_tree(proc: subprocess.Popen[Any] | None) -> None:
    if proc is None:
        return
    with suppress(Exception):
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], check=False, capture_output=True, timeout=8)
        else:
            proc.terminate()
            proc.wait(timeout=5)
    with suppress(Exception):
        proc.wait(timeout=3)


def wait_for_port(port: int, proc: subprocess.Popen[Any], label: str, log_path: Path, timeout: float = 25.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            tail = log_path.read_text(encoding="utf-8", errors="replace")[-1200:] if log_path.is_file() else ""
            raise RuntimeError(f"{label} exited early (rc={proc.returncode}):\n{tail}")
        if is_port_open(port):
            return
        time.sleep(0.2)
    raise RuntimeError(f"{label} failed to bind 127.0.0.1:{port}")


def _assert_nonempty_file(path: Path) -> None:
    assert path.is_file() and path.stat().st_size > 1000, f"Empty screenshot: {path}"


@dataclass
class PageMonitor:
    fe_port: int
    api_port: int
    console_errors: list[str] = field(default_factory=list)
    page_errors: list[str] = field(default_factory=list)
    http_5xx: list[str] = field(default_factory=list)
    allowed_statuses: set[int] = field(default_factory=set)

    def attach(self, page: Page) -> None:
        local_prefixes = (f"http://127.0.0.1:{self.fe_port}", f"http://127.0.0.1:{self.api_port}")

        def _on_console(msg: ConsoleMessage) -> None:
            if msg.type != "error":
                return
            txt = msg.text
            loc = str((msg.location or {}).get("url") or "")
            if any(f"status of {st}" in txt or f"({st})" in txt for st in self.allowed_statuses):
                return
            if loc and not loc.startswith(local_prefixes):
                return
            self.console_errors.append(f"{txt} ({loc})")

        def _on_resp(resp: Response) -> None:
            if resp.url.startswith(local_prefixes) and resp.status >= 500:
                self.http_5xx.append(f"{resp.status} {resp.url}")

        page.on("console", _on_console)
        page.on("pageerror", lambda exc: self.page_errors.append(str(exc)))
        page.on("response", _on_resp)


@dataclass
class E2EContext:
    repo_root: Path
    evidence_dir: Path
    pg_mig_dsn: str
    api_port: int
    fe_port: int
    internal_secret: str
    browser: Browser
    monitor: PageMonitor
    screenshots: list[str] = field(default_factory=list)

    @property
    def api_url(self) -> str:
        return f"http://127.0.0.1:{self.api_port}"

    @property
    def fe_url(self) -> str:
        return f"http://127.0.0.1:{self.fe_port}"

    async def new_monitored_page(self) -> tuple[BrowserContext, Page]:
        ctx = await self.browser.new_context(viewport={"width": 1920, "height": 1080})
        page = await ctx.new_page()
        self.monitor.attach(page)
        return ctx, page

    async def save_shot(self, page: Page, filename: str) -> Path:
        out = self.evidence_dir / filename
        await page.screenshot(path=str(out), full_page=False)
        await asyncio.to_thread(_assert_nonempty_file, out)
        self.screenshots.append(filename)
        return out


def _bootstrap_db_and_servers_sync(
    repo_root: Path,
    evidence_dir: Path,
    tmp: Path,
    pg_db: str,
    redis_db: int,
    api_port: int,
    fe_port: int,
    internal_secret: str,
) -> tuple[list[subprocess.Popen[Any]], list[Any]]:
    evidence_dir.mkdir(parents=True, exist_ok=True)
    pg_app_dsn = f"postgresql+asyncpg://{PG_APP_USER}:{PG_APP_PASS}@{PG_HOST}:{PG_PORT}/{pg_db}"
    r1 = subprocess.run([sys.executable, str(repo_root / "infra/scripts/setup_local_env.py"), "reset-db", pg_db], cwd=str(repo_root), capture_output=True, text=True)
    if r1.returncode != 0:
        raise RuntimeError(f"reset-db failed: {r1.stdout}\n{r1.stderr}")
    mig_env = {**os.environ, "MIGRATION_DATABASE_URL": f"postgresql+psycopg://{PG_MIG_USER}:{PG_MIG_PASS}@{PG_HOST}:{PG_PORT}/{pg_db}"}
    r2 = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=str(repo_root / "backend"), env=mig_env, capture_output=True, text=True)
    if r2.returncode != 0:
        raise RuntimeError(f"alembic failed: {r2.stdout}\n{r2.stderr}")

    fe_dir = (repo_root / "frontend").resolve()
    vite_cfg = tmp / "vite.preview.mjs"
    vite_cfg.write_text(
        f"export default {{\n  root: {json.dumps(fe_dir.as_posix())},\n  preview: {{\n"
        f"    host: '127.0.0.1', port: {fe_port}, strictPort: true,\n    proxy: {{\n"
        f"      '/api/v3': 'http://127.0.0.1:{api_port}',\n      '/ws': {{ target: 'ws://127.0.0.1:{api_port}', ws: true }},\n"
        f"    }},\n  }},\n}}\n",
        encoding="utf-8",
    )
    procs: list[subprocess.Popen[Any]] = []
    handles: list[Any] = []
    api_log, fe_log = evidence_dir / "e2e_uvicorn.log", evidence_dir / "e2e_vite_preview.log"
    api_env = {
        **os.environ,
        "APP_ENV": "local",
        "DATABASE_URL": pg_app_dsn,
        "REDIS_QUEUE_URL": f"redis://127.0.0.1:6379/{redis_db}",
        "REDIS_CACHE_URL": f"redis://127.0.0.1:6380/{redis_db}",
        "REDIS_KEY_PREFIX": "w7e2e:",
        "SVS_MASTER_KEY": secrets.token_hex(32),
        "JWT_SECRET": secrets.token_hex(32),
        "INTERNAL_SECRET": internal_secret,
        "SIGNER_POOL_SECRET": secrets.token_hex(24),
        "LOCAL_DOWNLOAD_DIR": str(tmp / "dl"),
        "SMTP_HOST": "",
    }
    api_env.pop("MIGRATION_DATABASE_URL", None)
    fh_a = api_log.open("w", encoding="utf-8")
    handles.append(fh_a)
    p_api = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(api_port), "--workers", "1"], cwd=str(repo_root / "backend"), env=api_env, stdout=fh_a, stderr=subprocess.STDOUT)
    procs.append(p_api)
    wait_for_port(api_port, p_api, "uvicorn", api_log)

    fh_f = fe_log.open("w", encoding="utf-8")
    handles.append(fh_f)
    p_fe = subprocess.Popen(["cmd", "/c", "npx", "vite", "preview", "--config", str(vite_cfg), "--port", str(fe_port), "--strictPort"], cwd=str(fe_dir), env=os.environ.copy(), stdout=fh_f, stderr=subprocess.STDOUT)
    procs.append(p_fe)
    wait_for_port(fe_port, p_fe, "vite preview", fe_log)
    return procs, handles


@asynccontextmanager
async def launch_e2e_stack(
    *,
    repo_root: Path,
    evidence_dir: Path,
    pg_db: str = "svs_v3_qa_r1_be",
    redis_db: int = 4,
) -> AsyncIterator[E2EContext]:
    pg_mig_dsn = f"postgresql://{PG_MIG_USER}:{PG_MIG_PASS}@{PG_HOST}:{PG_PORT}/{pg_db}"
    for port in (6379, 6380):
        rc = aioredis.from_url(f"redis://127.0.0.1:{port}/{redis_db}")
        await rc.flushdb()
        await rc.aclose()

    api_port, fe_port = pick_free_port(), pick_free_port()
    internal_secret = secrets.token_hex(24)
    procs: list[subprocess.Popen[Any]] = []
    handles: list[Any] = []

    with tempfile.TemporaryDirectory(prefix="svs_w7_e2e_") as tmp_s:
        try:
            procs, handles = await asyncio.to_thread(
                _bootstrap_db_and_servers_sync, repo_root, evidence_dir, Path(tmp_s), pg_db, redis_db, api_port, fe_port, internal_secret
            )
            monitor = PageMonitor(fe_port=fe_port, api_port=api_port, allowed_statuses={401})
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(headless=True)
                try:
                    yield E2EContext(
                        repo_root=repo_root,
                        evidence_dir=evidence_dir,
                        pg_mig_dsn=pg_mig_dsn,
                        api_port=api_port,
                        fe_port=fe_port,
                        internal_secret=internal_secret,
                        browser=browser,
                        monitor=monitor,
                    )
                finally:
                    await browser.close()
        finally:
            for p in reversed(procs):
                await asyncio.to_thread(kill_proc_tree, p)
            for h in handles:
                with suppress(Exception):
                    h.close()
            for _ in range(30):
                if not is_port_open(api_port) and not is_port_open(fe_port):
                    break
                await asyncio.sleep(0.2)
            assert not is_port_open(api_port) and not is_port_open(fe_port), "Ephemeral E2E ports failed to release!"
