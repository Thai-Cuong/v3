"""R1 Independent Acceptance Suite — P2_T2_signer_desktop (Real PG16 `svs_app` NOBYPASSRLS + Dual Redis).

Covers 100% of `P2_T2_signer_desktop/01_input_contract.md` (`TC-2.1`, `TC-2.2`, `TC-2.4`) plus
cross-module wire & lifecycle contracts with `desktop/` (`ShopeeVideo.exe` Go) and `frontend/` (`realtime.ts`):
- Zero external HTTP requests to real Shopee/TikTok endpoints (100% local ephemeral TCP/HTTP/WS servers).
- Parameterized PostgreSQL 16 (`svs_app` NOBYPASSRLS) & Dual Redis via `tests/conftest.py` env vars (R1 & R2 ready).
- Strict `try...finally` teardown for every ephemeral TCP/Uvicorn/WebSocket resource.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import importlib.util
import json
import os
import random
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import uvicorn
import websockets
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import admin as admin_api
from app.api import internal, ws
from app.api.customer import auth, desktop
from app.core.config import get_settings
from app.core.database import get_session_factory, with_tenant_tx
from app.core.errors import AppError, RequestIdMiddleware, register_exception_handlers
from app.core.redis_client import get_redis_cache, get_redis_queue
from app.core.security import sha256_hex
from app.models.admin import AdminUser
from app.models.auth import User
from app.models.desktop import DesktopDevice
from app.models.shopee import PrewarmedProfile
from app.models.studio import MediaAsset
from app.models.tiktok import TiktokVideo
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.signer_client import (
    SignerClient,
    SignerClientError,
    close_signer_client,
    get_signer_client,
)
from app.services.infra.tunnel_hub import (
    DISK_BOUND_ACTIONS,
    TunnelHub,
    TunnelOfflineError,
)
from app.services.infra.tunnel_proxy_client import (
    FAST_ACTIONS,
    HEAVY_MEDIA_ACTIONS,
    NETWORK_ACTIONS,
    TunnelProxyClient,
    get_action_timeouts,
)
from app.workers.profile_prewarmer import (
    PROFILE_NAME_RE,
    pick_weighted_hw_key,
    reset_template_cache,
    run_profile_prewarmer,
)
from tests.conftest import V3_ROOT, UserFactory


def _pick_bind_port(preferred: int = 8103) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if probe.connect_ex(("127.0.0.1", preferred)) != 0:
            return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as fallback:
        fallback.bind(("127.0.0.1", 0))
        return int(fallback.getsockname()[1])


def _build_r1_p2_app() -> FastAPI:
    application = FastAPI(title="SVS V3 R1 P2_T2 Acceptance App")
    realtime_hub = RealtimeHub()
    tunnel_hub = TunnelHub(realtime_hub=realtime_hub)
    application.state.realtime_hub = realtime_hub
    application.state.tunnel_hub = tunnel_hub
    application.add_middleware(RequestIdMiddleware)
    register_exception_handlers(application)
    application.include_router(auth.router)
    application.include_router(admin_api.router)
    application.include_router(desktop.router)
    application.include_router(ws.router)
    application.include_router(internal.router)
    return application


@asynccontextmanager
async def _run_live_uvicorn(app_instance: FastAPI, preferred_port: int = 8103) -> AsyncIterator[tuple[str, int]]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("127.0.0.1", _pick_bind_port(preferred_port)))
    except OSError:
        sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.listen(128)

    config = uvicorn.Config(
        app=app_instance,
        host="127.0.0.1",
        port=port,
        log_level="error",
        access_log=False,
        lifespan="off",
    )
    server = uvicorn.Server(config)
    serve_task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.02)
        assert server.started, "R1 Uvicorn test server failed to start"
        yield ("127.0.0.1", port)
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(serve_task, timeout=5.0)
        finally:
            sock.close()


@asynccontextmanager
async def _run_mock_signer_pool(
    *,
    secret: str,
    b1_len: int = 76,
    drop_first_sign: bool = False,
    mode: str = "normal",
) -> AsyncIterator[tuple[str, int, list[dict[str, Any]]]]:
    requests_log: list[dict[str, Any]] = []
    dropped = False

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal dropped
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    break
                if mode == "malformed_json":
                    writer.write(b"{not-valid-json\n")
                    await writer.drain()
                    continue
                if mode == "hang":
                    await asyncio.sleep(2.0)
                    continue

                req = json.loads(raw.decode("utf-8"))
                requests_log.append(req)
                got_secret = str(req.get("secret") or "")
                if secret and not hmac.compare_digest(got_secret, secret):
                    resp: dict[str, Any] = {"ok": False, "error": "unauthorized"}
                else:
                    action = req.get("action")
                    if action == "health":
                        resp = {
                            "ok": True,
                            "workers": 2,
                            "sign_workers": 2,
                            "provision_workers": 1,
                            "rootfs_present": True,
                            "signer_src_present": True,
                            "profiles_count": 4,
                            "platform": "Linux/aarch64",
                        }
                    elif action == "list_profiles":
                        resp = {
                            "ok": True,
                            "profiles": [
                                {
                                    "profile_name": "pw_s23u_cafebabe",
                                    "model": "SM-S918B",
                                    "sdk": "36",
                                    "android_id": "1122334455667788",
                                    "b1_len": 76,
                                    "is_3layer_76b": True,
                                }
                            ],
                        }
                    elif action == "list_templates":
                        resp = {
                            "ok": True,
                            "templates": _load_signer_pool_template_summaries(),
                        }
                    elif action == "provision_profile":
                        inp = req.get("input") or {}
                        hw_key = str(inp.get("hw_key") or "samsung_s23_ultra_SM_S918B")
                        by_key = {t["hw_key"]: t for t in _load_signer_pool_template_summaries()}
                        model = str(by_key.get(hw_key, {}).get("model", "SM-S918B"))
                        resp = {
                            "ok": True,
                            "profile_name": str(inp.get("profile_name") or ""),
                            "b1_len": b1_len,
                            "is_3layer_76b": b1_len == 76,
                            "search_ready": True,
                            "device_model": model,
                            "android_id": f"aid_{inp.get('seed_id')}",
                        }
                    elif action == "sign_request":
                        if drop_first_sign and not dropped:
                            dropped = True
                            break
                        inp = req.get("input") or {}
                        resp = {
                            "ok": True,
                            "headers": {
                                "x-sap-ri": "abcdef0123456789",
                                "af-ac-enc-dat": "r1_mock_enc_dat_payload",
                            },
                            "profile_name": str(inp.get("profile_name") or ""),
                            "device_id": "dev_01",
                            "device_model": "SM-S918B",
                            "sdk": "36",
                            "worker_id": 1,
                            "elapsed_ms": 95.4,
                        }
                    else:
                        resp = {"ok": False, "error": f"unknown_action:{action}"}

                writer.write((json.dumps(resp) + "\n").encode("utf-8"))
                await writer.drain()
        finally:
            writer.close()
            with suppress(Exception):
                await writer.wait_closed()

    server = await asyncio.start_server(_handle, "127.0.0.1", 0)
    host, port = server.sockets[0].getsockname()[:2]
    try:
        yield (str(host), int(port), requests_log)
    finally:
        server.close()
        await server.wait_closed()


def _load_signer_pool_template_summaries() -> list[dict[str, Any]]:
    tpl_mod = _load_signer_pool_module("profiles/templates.py")
    fn = getattr(tpl_mod, "list_template_summaries", None)
    assert callable(fn)
    return list(fn())


async def _fetch_templates_via_real_pool_rpc(secret: str) -> list[dict[str, Any]]:
    pool_mod = _load_signer_pool_module("pool_server.py", {"SIGNER_POOL_SECRET": secret})

    class _NoopPool:
        max_workers = 1

        def is_alive(self) -> bool:
            return True

    server = await asyncio.start_server(
        lambda r, w: pool_mod.handle_client(r, w, _NoopPool(), _NoopPool()),
        "127.0.0.1",
        0,
    )
    host, port = server.sockets[0].getsockname()[:2]
    try:
        bad_client = SignerClient(host=str(host), port=int(port), secret="wrong-secret")
        try:
            with pytest.raises(SignerClientError) as bad_exc:
                await bad_client.list_templates()
            assert "unauthorized" in str(bad_exc.value)
        finally:
            await bad_client.close()

        client = SignerClient(host=str(host), port=int(port), secret=secret)
        try:
            return await client.list_templates()
        finally:
            await client.close()
    finally:
        server.close()
        await server.wait_closed()


# =============================================================================
# TC-2.1: SignerClient TCP RPC, Error Handling & 12-Template Pre-warmer on PG16
# =============================================================================


async def test_r1_tc21_signer_client_rpc_reconnect_errors_and_12_hw_parity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rpc_secret = "r1-rpc-tpl-secret-" + uuid.uuid4().hex[:10]
    rpc_templates = await _fetch_templates_via_real_pool_rpc(rpc_secret)
    assert len(rpc_templates) == 12
    assert sum(int(t["weight_pct"]) for t in rpc_templates) == 100
    assert sum(1 for t in rpc_templates if t["live_verified_76b"]) == 8
    for item in rpc_templates:
        assert set(item.keys()) == {"hw_key", "short", "model", "weight_pct", "live_verified_76b"}
        assert item["short"] and item["model"]

    secret = "r1-signer-secret-" + uuid.uuid4().hex[:12]
    async with _run_mock_signer_pool(secret=secret, drop_first_sign=True) as (host, port, requests_log):
        monkeypatch.setenv("SVS_SIGNER_HOST", host)
        monkeypatch.setenv("SVS_SIGNER_PORT", str(port))
        monkeypatch.setenv("SIGNER_POOL_SECRET", secret)
        await close_signer_client()

        singleton = get_signer_client()
        assert singleton is get_signer_client()
        try:
            health = await singleton.health()
            assert health["ok"] is True
            assert health["sign_workers"] == 2
            assert health["provision_workers"] == 1

            listed = await singleton.list_profiles(limit=25)
            assert len(listed) == 1
            assert listed[0]["profile_name"] == "pw_s23u_cafebabe"
            assert listed[0]["b1_len"] == 76

            prov = await singleton.provision_profile(
                profile_name="pw_s23u_11223344",
                seed_id="6638062355",
                hw_key="samsung_s23_ultra_SM_S918B",
                spc_f="spc_f_seed_token",
            )
            assert prov["ok"] is True
            assert prov["b1_len"] == 76
            assert prov["is_3layer_76b"] is True

            # First sign_request triggers server-side socket close; client must auto-reconnect cleanly
            signed = await singleton.sign_request(
                profile_name="pw_s23u_11223344",
                url="https://sv.shopee.vn/api/v2/user/detail",
                body_b64="",
            )
            assert signed["ok"] is True
            assert signed["headers"]["x-sap-ri"] == "abcdef0123456789"
        finally:
            await close_signer_client()

        prov_frames = [r for r in requests_log if r.get("action") == "provision_profile"]
        assert len(prov_frames) == 1
        assert prov_frames[0]["input"] == {
            "profile_name": "pw_s23u_11223344",
            "seed_id": "6638062355",
            "hw_key": "samsung_s23_ultra_SM_S918B",
            "spc_f": "spc_f_seed_token",
        }

        bad_secret_client = SignerClient(host=host, port=port, secret="wrong-secret")
        try:
            with pytest.raises(SignerClientError) as exc_unauth:
                await bad_secret_client.sign_request(
                    profile_name="pw_s23u_11223344",
                    url="https://sv.shopee.vn/api/v2/user/detail",
                )
            assert exc_unauth.value.code == "unauthorized"
        finally:
            await bad_secret_client.close()

    async with _run_mock_signer_pool(secret=secret, mode="malformed_json") as (host, port, _):
        bad_json_client = SignerClient(host=host, port=port, secret=secret)
        try:
            with pytest.raises(SignerClientError) as exc_json:
                await bad_json_client.health()
            assert exc_json.value.code == "signer_invalid_json"
        finally:
            await bad_json_client.close()

    async with _run_mock_signer_pool(secret=secret, mode="hang") as (host, port, _):
        timeout_client = SignerClient(host=host, port=port, secret=secret, read_timeout=0.15)
        try:
            with pytest.raises(SignerClientError) as exc_to:
                await timeout_client.sign_request(
                    profile_name="pw_s23u_11223344",
                    url="https://sv.shopee.vn/api/v2/user/detail",
                )
            assert exc_to.value.code == "signer_timeout"
        finally:
            await timeout_client.close()


async def test_r1_tc21_profile_prewarmer_pg16_ready_pool_and_76b_enforcement(
    db_session: AsyncSession,
) -> None:
    reset_template_cache()
    secret = "r1-prewarm-secret-" + uuid.uuid4().hex[:12]
    async with _run_mock_signer_pool(secret=secret, b1_len=76) as (host, port, _):
        client = SignerClient(host=host, port=port, secret=secret)
        try:
            first = await run_profile_prewarmer(
                min_ready=4,
                target_ready=6,
                max_batch=4,
                signer_client=client,
                session_factory=get_session_factory(),
                pause_sec=0.0,
            )
            assert first["ready_before"] == 0
            assert first["provisioned"] == 4
            assert first["failed"] == 0
            assert first["ready_after"] == 4
            for pname in first["profiles"]:
                assert PROFILE_NAME_RE.fullmatch(pname) is not None
                assert pname.startswith("pw_")

            noop = await run_profile_prewarmer(
                min_ready=4,
                target_ready=6,
                max_batch=4,
                signer_client=client,
                session_factory=get_session_factory(),
                pause_sec=0.0,
            )
            assert noop["provisioned"] == 0
            assert noop["ready_after"] == 4
        finally:
            await client.close()

    rows = (await db_session.execute(select(PrewarmedProfile))).scalars().all()
    assert len(rows) == 4
    assert all(r.status == "READY" and r.b1_len == 76 and r.assigned_spc_u is None for r in rows)

    # Strict 76B gate: legacy 84B or 78B responses must NEVER be inserted into prewarmed_profiles
    async with _run_mock_signer_pool(secret=secret, b1_len=78) as (host, port, _):
        bad_client = SignerClient(host=host, port=port, secret=secret)
        try:
            rejected = await run_profile_prewarmer(
                min_ready=10,
                target_ready=12,
                max_batch=2,
                signer_client=bad_client,
                session_factory=get_session_factory(),
                pause_sec=0.0,
            )
            assert rejected["provisioned"] == 0
            assert rejected["failed"] == 2
            assert rejected["ready_after"] == 4
        finally:
            await bad_client.close()


# =============================================================================
# TC-2.2 (Part A): Auth 401, Go ShopeeVideo.exe Pairing Wire, Redis-Queue, RLS & Quota 429
# =============================================================================


async def test_r1_tc22_desktop_auth_401_rls_isolation_rate_limit_and_go_pair_wire(
    db_session: AsyncSession,
    user_a: tuple[User, str, str],
    user_b: tuple[User, str, str],
) -> None:
    app_p2 = _build_r1_p2_app()
    ua, tok_a, _ = user_a
    _, tok_b, _ = user_b
    headers_a = {"Authorization": f"Bearer {tok_a}"}
    headers_b = {"Authorization": f"Bearer {tok_b}"}

    async with AsyncClient(transport=ASGITransport(app=app_p2), base_url="http://testserver") as client:
        # 1. Protected endpoints must return 401 with unified error envelope when unauthenticated
        for method, path in (
            ("POST", "/api/v3/desktop/pair-code"),
            ("GET", "/api/v3/desktop/devices"),
            ("DELETE", "/api/v3/desktop/devices/pc-alpha"),
        ):
            unauth = await client.request(method, path)
            assert unauth.status_code == 401
            err_body = unauth.json()
            assert "error" in err_body and err_body["error"]["code"] == "UNAUTHORIZED"

        # 2. Public download-info
        dl = await client.get("/api/v3/desktop/download-info")
        assert dl.status_code == 200
        assert dl.json()["filename"] == "ShopeeVideo.exe"
        assert dl.json()["download_url"] == "/downloads/ShopeeVideo.exe"

        # 3. Pair code stored ONLY on redis-queue (never redis-cache) with 300s TTL
        settings = get_settings()
        redis_q = get_redis_queue(settings)
        redis_c = get_redis_cache(settings)

        pair_resp = await client.post("/api/v3/desktop/pair-code", headers=headers_a)
        assert pair_resp.status_code == 200
        pair_json = pair_resp.json()
        pair_code_1 = pair_json["pair_code"]
        assert pair_json["code"] == pair_code_1
        assert len(pair_code_1) == 8
        assert pair_json["expires_in_sec"] == 300
        assert pair_json["deep_link"] == f"shopeevideo://pair?code={pair_code_1}"

        expected_rkey = settings.prefixed_key(f"desktop_pair:{sha256_hex(pair_code_1)}")
        assert await redis_q.get(expected_rkey) == str(ua.id)
        assert await redis_c.get(expected_rkey) is None
        ttl_sec = await redis_q.ttl(expected_rkey)
        assert 240 <= ttl_sec <= 300

        # 4. Real Go `ShopeeVideo.exe` (`desktop/internal/pairing/pair.go`) wire compatibility:
        #    `ExchangeCode` sends `{"code": ..., "machine_id": ..., "hostname": ..., "app_version": ...}`!
        go_wire_resp = await client.post(
            "/api/v3/desktop/pair/exchange",
            json={
                "code": pair_code_1.lower(),  # case-insensitive + Go `code` key
                "machine_id": "pc-go-exe-01",
                "hostname": "WORKSTATION-GO",
                "app_version": "2.0.0",
            },
        )
        assert go_wire_resp.status_code == 200, (
            f"ShopeeVideo.exe `pair.go` sends `code` field, got HTTP {go_wire_resp.status_code}: {go_wire_resp.text}"
        )
        ex_data = go_wire_resp.json()
        assert ex_data["machine_id"] == "pc-go-exe-01"
        assert ex_data["user_id"] == str(ua.id)
        assert len(ex_data["device_token"]) >= 24

        # Atomic GETDEL: second exchange with same code must fail 400 INVALID_TOKEN
        replay_resp = await client.post(
            "/api/v3/desktop/pair/exchange",
            json={"code": pair_code_1, "machine_id": "pc-go-exe-01"},
        )
        assert replay_resp.status_code == 400
        assert replay_resp.json()["error"]["code"] == "INVALID_TOKEN"

        # 5. Standard `pair_code` key re-pair on same machine_id (free plan max=1) succeeds without 429
        pair_code_2 = (await client.post("/api/v3/desktop/pair-code", headers=headers_a)).json()["pair_code"]
        repair_resp = await client.post(
            "/api/v3/desktop/pair/exchange",
            json={
                "pair_code": pair_code_2,
                "machine_id": "pc-go-exe-01",
                "hostname": "WORKSTATION-GO-RENAMED",
                "os_label": "Windows 11 Pro",
            },
        )
        assert repair_resp.status_code == 200

        # 6. Second distinct PC on free plan -> 429 DEVICE_LIMIT_REACHED
        pair_code_3 = (await client.post("/api/v3/desktop/pair-code", headers=headers_a)).json()["pair_code"]
        limit_resp = await client.post(
            "/api/v3/desktop/pair/exchange",
            json={"pair_code": pair_code_3, "machine_id": "pc-second-blocked", "hostname": "PC-2"},
        )
        assert limit_resp.status_code == 429
        assert limit_resp.json()["error"]["code"] == "DEVICE_LIMIT_REACHED"

        # 7. Expired VIP2 falls back to free (max=1) -> 429 with plan_expired=True
        await db_session.execute(
            update(User)
            .where(User.id == ua.id)
            .values(plan_code="vip2", plan_expires_at=datetime.now(UTC) - timedelta(minutes=10))
        )
        await db_session.commit()

        pair_code_4 = (await client.post("/api/v3/desktop/pair-code", headers=headers_a)).json()["pair_code"]
        exp_resp = await client.post(
            "/api/v3/desktop/pair/exchange",
            json={"pair_code": pair_code_4, "machine_id": "pc-second-blocked", "hostname": "PC-2"},
        )
        assert exp_resp.status_code == 429
        assert exp_resp.json()["error"]["details"]["plan_expired"] is True

        # 8. Cross-tenant FORCE RLS isolation: user_b sees 0 devices and cannot delete user_a's PC
        b_list = await client.get("/api/v3/desktop/devices", headers=headers_b)
        assert b_list.status_code == 200
        assert b_list.json()["items"] == []

        b_del = await client.delete("/api/v3/desktop/devices/pc-go-exe-01", headers=headers_b)
        assert b_del.status_code == 404

        a_list = await client.get("/api/v3/desktop/devices", headers=headers_a)
        assert a_list.status_code == 200
        assert len(a_list.json()["items"]) == 1
        assert a_list.json()["items"][0]["hostname"] == "WORKSTATION-GO-RENAMED"
        assert "connected_at" in a_list.json()["items"][0]

        # 9. Rate limit 15/minute on POST /api/v3/desktop/pair-code (4 already consumed above -> 11 more OK, 16th -> 429)
        for _ in range(11):
            ok_rl = await client.post("/api/v3/desktop/pair-code", headers=headers_a)
            assert ok_rl.status_code == 200
        rl_blocked = await client.post("/api/v3/desktop/pair-code", headers=headers_a)
        assert rl_blocked.status_code == 429


# =============================================================================
# TC-2.2 (Part B): Multi-PC WS, Realtime Frame Schema, Routing, Admin Suspend & HTTP 401 Revoke
# =============================================================================


async def test_r1_tc22_multipc_ws_check_assets_and_target_routing(
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    app_p2 = _build_r1_p2_app()
    tunnel_hub: TunnelHub = app_p2.state.tunnel_hub

    user, user_jwt, _ = await create_verified_user(email="r1-multipc@test.local", plan_code="vip2")
    user_headers = {"Authorization": f"Bearer {user_jwt}"}

    # Seed 3 videos to test all Multi-PC check_assets transitions:
    # - vid_only_a: SOURCE only on pc-a -> demoted to REMOTE when deleted on pc-a
    # - vid_both_ab: SOURCE on both pc-a and pc-b -> stays DOWNLOADED when deleted only on pc-a
    # - vid_mixed_a: SOURCE + RENDER on pc-a (`MIXED`) -> demoted to DOWNLOADED/UNMIXED when render deleted on pc-a
    async with with_tenant_tx(db_session, user.id):
        db_session.add_all(
            [
                TiktokVideo(
                    user_id=user.id,
                    video_id="7100000000000000001",
                    description="Only on PC A",
                    local_status="DOWNLOADED",
                    asset_id="src_only_a",
                    mix_status="UNMIXED",
                ),
                TiktokVideo(
                    user_id=user.id,
                    video_id="7100000000000000002",
                    description="Replicated on PC A and PC B",
                    local_status="DOWNLOADED",
                    asset_id="src_both_ab",
                    mix_status="UNMIXED",
                ),
                TiktokVideo(
                    user_id=user.id,
                    video_id="7100000000000000003",
                    description="Mixed on PC A",
                    local_status="MIXED",
                    asset_id="src_mixed_a",
                    mix_status="MIXED",
                    latest_render_asset_id="ren_mixed_a",
                ),
                MediaAsset(
                    user_id=user.id,
                    asset_id="src_only_a",
                    kind="SOURCE",
                    device_machine_id="pc-a",
                    byte_size=12_000_000,
                ),
                MediaAsset(
                    user_id=user.id,
                    asset_id="src_both_ab",
                    kind="SOURCE",
                    device_machine_id="pc-a",
                    byte_size=9_000_000,
                ),
                MediaAsset(
                    user_id=user.id,
                    asset_id="src_both_ab",
                    kind="SOURCE",
                    device_machine_id="pc-b",
                    byte_size=9_000_000,
                ),
                MediaAsset(
                    user_id=user.id,
                    asset_id="src_mixed_a",
                    kind="SOURCE",
                    device_machine_id="pc-a",
                    byte_size=11_000_000,
                ),
                MediaAsset(
                    user_id=user.id,
                    asset_id="ren_mixed_a",
                    kind="RENDER",
                    device_machine_id="pc-a",
                    byte_size=13_500_000,
                ),
            ]
        )

    async with _run_live_uvicorn(app_p2, preferred_port=8103) as (host, port):
        http_base = f"http://{host}:{port}"
        ws_base = f"ws://{host}:{port}"

        async with AsyncClient(base_url=http_base) as client:
            code_a = (await client.post("/api/v3/desktop/pair-code", headers=user_headers)).json()["pair_code"]
            tok_a = (
                await client.post(
                    "/api/v3/desktop/pair/exchange",
                    json={"pair_code": code_a, "machine_id": "pc-a", "hostname": "STUDIO-PC-A"},
                )
            ).json()["device_token"]

            code_b = (await client.post("/api/v3/desktop/pair-code", headers=user_headers)).json()["pair_code"]
            tok_b = (
                await client.post(
                    "/api/v3/desktop/pair/exchange",
                    json={"pair_code": code_b, "machine_id": "pc-b", "hostname": "LAPTOP-PC-B"},
                )
            ).json()["device_token"]

            ws_ticket = (await client.post("/api/v3/auth/ws-ticket", headers=user_headers)).json()["ticket"]
            web_frames: list[dict[str, Any]] = []

            async def _read_web(conn: Any) -> None:
                try:
                    async for raw in conn:
                        web_frames.append(json.loads(raw))
                except Exception:
                    pass

            async with websockets.connect(f"{ws_base}/ws/web?ticket={ws_ticket}") as web_ws:
                web_task = asyncio.create_task(_read_web(web_ws))

                pc_a_checks: list[list[str]] = []
                pc_b_checks: list[list[str]] = []
                pc_a_actions: list[str] = []
                pc_b_actions: list[str] = []

                async def _serve_pc(
                    ws_conn: Any,
                    *,
                    disk_files: dict[str, int],
                    checks_out: list[list[str]],
                    actions_out: list[str],
                ) -> None:
                    try:
                        async for raw in ws_conn:
                            frame = json.loads(raw)
                            rpc_id = frame.get("id")
                            action = str(frame.get("action") or "")
                            payload = frame.get("payload") or {}
                            if action == "check_assets":
                                ids = [str(x) for x in (payload.get("asset_ids") or [])]
                                checks_out.append(ids)
                                found = {aid: disk_files[aid] for aid in ids if aid in disk_files}
                                await ws_conn.send(json.dumps({"id": rpc_id, "ok": True, "data": {"assets": found}}))
                            else:
                                actions_out.append(action)
                                await ws_conn.send(
                                    json.dumps({"id": rpc_id, "ok": True, "data": {"handled_by_action": action}})
                                )
                    except Exception:
                        pass

                async with (
                    websockets.connect(
                        f"{ws_base}/ws/desktop",
                        additional_headers={
                            "Authorization": f"Bearer {tok_a}",
                            "X-Preview-Token": "ptok_pc_a_1",
                            "X-Preview-Addr": "http://127.0.0.1:17890",
                        },
                    ) as ws_a,
                    websockets.connect(
                        f"{ws_base}/ws/desktop",
                        additional_headers={
                            "Authorization": f"Bearer {tok_b}",
                            "X-Preview-Token": "ptok_pc_b_1",
                            "X-Preview-Addr": "http://127.0.0.1:17891",
                        },
                    ) as ws_b,
                ):
                    loop_a = asyncio.create_task(
                        _serve_pc(
                            ws_a,
                            disk_files={
                                "src_only_a": 12_000_000,
                                "src_both_ab": 9_000_000,
                                "src_mixed_a": 11_000_000,
                                "ren_mixed_a": 13_500_000,
                            },
                            checks_out=pc_a_checks,
                            actions_out=pc_a_actions,
                        )
                    )
                    loop_b = asyncio.create_task(
                        _serve_pc(
                            ws_b,
                            disk_files={"src_both_ab": 9_000_000},
                            checks_out=pc_b_checks,
                            actions_out=pc_b_actions,
                        )
                    )

                    for _ in range(60):
                        if pc_a_checks and pc_b_checks and len(web_frames) >= 4:
                            break
                        await asyncio.sleep(0.05)

                    # Multi-PC check_assets query isolation
                    assert set(pc_a_checks[0]) == {"src_only_a", "src_both_ab", "src_mixed_a", "ren_mixed_a"}
                    assert pc_b_checks[0] == ["src_both_ab"]

                    # Route all 5 disk-bound actions strictly to target_machine_id='pc-a'
                    for disk_action in sorted(DISK_BOUND_ACTIONS):
                        res = await tunnel_hub.dispatch(
                            user_id=user.id,
                            action=disk_action,
                            payload={"asset_id": "src_only_a"},
                            target_machine_id="pc-a",
                        )
                        assert res["handled_by_action"] == disk_action
                    assert [a for a in pc_b_actions if a != "set_concurrency"] == []

                    # Disconnect PC A while PC B stays online -> all 5 disk-bound actions targeting PC A MUST fail 503
                    await ws_a.close()
                    loop_a.cancel()
                    for _ in range(40):
                        if not tunnel_hub.is_online(user.id, "pc-a"):
                            break
                        await asyncio.sleep(0.05)

                    for disk_action in sorted(DISK_BOUND_ACTIONS):
                        with pytest.raises(TunnelOfflineError) as off_err:
                            await tunnel_hub.dispatch(
                                user_id=user.id,
                                action=disk_action,
                                payload={"asset_id": "src_only_a"},
                                target_machine_id="pc-a",
                            )
                        assert off_err.value.status_code == 503
                        assert "STUDIO-PC-A" in off_err.value.message
                        assert "offline" in off_err.value.message.lower()
                    assert [a for a in pc_b_actions if a != "set_concurrency"] == []

                    # Reconnect PC A where `src_only_a`, `src_both_ab`, and `ren_mixed_a` were deleted on PC A,
                    # leaving ONLY `src_mixed_a` on PC A (and `src_both_ab` still on PC B):
                    recheck_a: list[list[str]] = []
                    async with websockets.connect(
                        f"{ws_base}/ws/desktop",
                        additional_headers={
                            "Authorization": f"Bearer {tok_a}",
                            "X-Preview-Token": "ptok_pc_a_2",
                            "X-Preview-Addr": "http://127.0.0.1:17890",
                        },
                    ) as ws_a2:
                        loop_a2 = asyncio.create_task(
                            _serve_pc(
                                ws_a2,
                                disk_files={"src_mixed_a": 11_000_000},
                                checks_out=recheck_a,
                                actions_out=[],
                            )
                        )
                        for _ in range(60):
                            if any(
                                (f.get("payload") or f.get("data") or {}).get("machine_id") == "pc-a"
                                and (f.get("payload") or f.get("data") or {}).get("removed") == 3
                                for f in web_frames
                                if (f.get("type") or f.get("event")) == "library.synced"
                            ):
                                break
                            await asyncio.sleep(0.05)

                        db_session.expire_all()
                        async with with_tenant_tx(db_session, user.id):
                            v_only_a = (
                                await db_session.execute(
                                    select(TiktokVideo).where(TiktokVideo.video_id == "7100000000000000001")
                                )
                            ).scalar_one()
                            v_both_ab = (
                                await db_session.execute(
                                    select(TiktokVideo).where(TiktokVideo.video_id == "7100000000000000002")
                                )
                            ).scalar_one()
                            v_mixed_a = (
                                await db_session.execute(
                                    select(TiktokVideo).where(TiktokVideo.video_id == "7100000000000000003")
                                )
                            ).scalar_one()
                            assert v_only_a.local_status == "REMOTE"
                            assert v_only_a.mix_status == "NOT_DOWNLOADED"
                            assert v_both_ab.local_status == "DOWNLOADED"
                            assert v_mixed_a.local_status == "DOWNLOADED"
                            assert v_mixed_a.mix_status == "UNMIXED"
                            assert v_mixed_a.latest_render_asset_id == ""
                        loop_a2.cancel()

                    loop_b.cancel()
                web_task.cancel()


async def test_r1_tc22_ws_realtime_envelope_admin_suspend_db_sync_and_401_revoke(
    db_session: AsyncSession,
    create_verified_user: UserFactory,
    admin_user: tuple[AdminUser, str, str],
) -> None:
    app_p2 = _build_r1_p2_app()
    tunnel_hub: TunnelHub = app_p2.state.tunnel_hub

    user, user_jwt, _ = await create_verified_user(email="r1-suspend-ws@test.local", plan_code="vip1")
    _, admin_jwt, _ = admin_user
    user_headers = {"Authorization": f"Bearer {user_jwt}"}
    admin_headers = {"Authorization": f"Bearer {admin_jwt}"}

    async with _run_live_uvicorn(app_p2, preferred_port=8103) as (host, port):
        http_base = f"http://{host}:{port}"
        ws_base = f"ws://{host}:{port}"

        async with AsyncClient(base_url=http_base) as client:
            code_a = (await client.post("/api/v3/desktop/pair-code", headers=user_headers)).json()["pair_code"]
            tok_a = (
                await client.post(
                    "/api/v3/desktop/pair/exchange",
                    json={"pair_code": code_a, "machine_id": "pc-susp-1", "hostname": "SUSP-PC-1"},
                )
            ).json()["device_token"]

            ws_ticket = (await client.post("/api/v3/auth/ws-ticket", headers=user_headers)).json()["ticket"]
            web_frames: list[dict[str, Any]] = []

            async def _read_web(conn: Any) -> None:
                try:
                    async for raw in conn:
                        web_frames.append(json.loads(raw))
                except Exception:
                    pass

            async with websockets.connect(f"{ws_base}/ws/web?ticket={ws_ticket}") as web_ws:
                web_task = asyncio.create_task(_read_web(web_ws))

                async with websockets.connect(
                    f"{ws_base}/ws/desktop",
                    additional_headers={
                        "Authorization": f"Bearer {tok_a}",
                        "X-Preview-Token": "ptok_susp_1",
                        "X-Preview-Addr": "http://127.0.0.1:17890",
                    },
                ) as ws_a:
                    for _ in range(40):
                        if len(web_frames) >= 2:
                            break
                        await asyncio.sleep(0.05)

                    # Admin suspends user -> MUST disconnect /ws/desktop + /ws/web AND set desktop_devices.is_online=False in PG16!
                    susp_resp = await client.patch(
                        f"/api/v3/admin/users/{user.id}/plan",
                        headers=admin_headers,
                        json={"is_suspended": True},
                    )
                    assert susp_resp.status_code == 200
                    assert susp_resp.json()["ws_disconnected"] is True

                    for _ in range(40):
                        if not tunnel_hub.is_online(user.id, "pc-susp-1"):
                            break
                        await asyncio.sleep(0.05)
                    assert not tunnel_hub.is_online(user.id, "pc-susp-1")
                    _ = ws_a
                web_task.cancel()

            await asyncio.sleep(0.15)
            db_session.expire_all()
            async with with_tenant_tx(db_session, user.id):
                dev_row = (
                    await db_session.execute(select(DesktopDevice).where(DesktopDevice.user_id == user.id))
                ).scalar_one()

            # Collect all lifecycle/wire findings in this test so any failure reports complete context:
            issues: list[str] = []
            if dev_row.is_online is not False:
                issues.append(
                    f"After Admin suspend disconnect_user(), desktop_devices.is_online remained True for {dev_row.machine_id}"
                )

            status_frames = [f for f in web_frames if (f.get("type") or f.get("event")) == "desktop.status"]
            if not status_frames:
                issues.append("No desktop.status frame received on /ws/web")
            else:
                sample = status_frames[0]
                for req_key in ("type", "payload", "timestamp"):
                    if req_key not in sample:
                        issues.append(
                            f"/ws/web frame missing `{req_key}` required by `frontend/src/shared/realtime.ts`: {sample}"
                        )

            with pytest.raises(websockets.exceptions.InvalidStatus) as susp_ws_exc:
                async with websockets.connect(
                    f"{ws_base}/ws/desktop",
                    additional_headers={"Authorization": f"Bearer {tok_a}"},
                ):
                    pass
            if susp_ws_exc.value.response.status_code != 401:
                issues.append(
                    f"Suspended/revoked /ws/desktop handshake returned HTTP {susp_ws_exc.value.response.status_code} "
                    f"instead of HTTP 401 (required by `desktop/internal/tunnel/client.go` `ErrAuthRevoked`)"
                )

            assert not issues, " ; ".join(issues)


# =============================================================================
# TC-2.4: Internal RPC Secret Guard, Tiered Timeouts & Error Mapping
# =============================================================================


async def test_r1_tc24_internal_rpc_auth_tiered_timeouts_and_error_propagation(
    user_a: tuple[User, str, str],
) -> None:
    assert set(FAST_ACTIONS) == {
        "probe",
        "check_assets",
        "extract_frame",
        "disk_stats",
        "cleanup_storage",
        "sync_gc_policy",
        "delete_asset",
        "set_concurrency",
        "check_ip",
        "hardware_profile",
    }
    assert set(NETWORK_ACTIONS) == {"http_proxy"}
    assert set(HEAVY_MEDIA_ACTIONS) == {"download", "mix", "upload_cdn", "install_ffmpeg"}

    for act in FAST_ACTIONS:
        assert get_action_timeouts(act) == (20.0, 35.0)
    for act in NETWORK_ACTIONS:
        assert get_action_timeouts(act) == (30.0, 45.0)
    for act in HEAVY_MEDIA_ACTIONS:
        assert get_action_timeouts(act) == (300.0, 315.0)

    app_p2 = _build_r1_p2_app()
    tunnel_hub: TunnelHub = app_p2.state.tunnel_hub
    realtime_hub: RealtimeHub = app_p2.state.realtime_hub
    ua, _, _ = user_a
    settings = get_settings()

    async with AsyncClient(transport=ASGITransport(app=app_p2), base_url="http://testserver") as client:
        for hdrs in ({}, {"X-Internal-Secret": ""}, {"X-Internal-Secret": "forged-secret"}):
            r1 = await client.post(
                "/internal/tunnel/dispatch",
                headers=hdrs,
                json={"user_id": str(ua.id), "action": "http_proxy", "payload": {"url": "https://sv.shopee.vn"}},
            )
            assert r1.status_code == 401
            r2 = await client.post(
                "/internal/realtime/emit",
                headers=hdrs,
                json={"user_id": str(ua.id), "event": "quota.updated", "data": {}},
            )
            assert r2.status_code == 401

    proxy_client = TunnelProxyClient(
        base_url="http://testserver",
        internal_secret=settings.internal_secret,
        transport=ASGITransport(app=app_p2),
    )

    # 1. Offline target machine -> 503 DESKTOP_OFFLINE via TunnelProxyClient
    with pytest.raises(AppError) as off_exc:
        await proxy_client.dispatch_tunnel_rpc(
            user_id=ua.id,
            action="upload_cdn",
            payload={"local_asset_id": "asset_1"},
            target_machine_id="pc-missing",
        )
    assert off_exc.value.status_code == 503
    assert off_exc.value.code == "DESKTOP_OFFLINE"

    # 2. Online socket testing success, RPC ok=False (502), and RPC timeout (504)
    mode = "ok"
    web_delivered: list[dict[str, Any]] = []

    class _MockDesktopSocket:
        async def send_json(self, frame: dict[str, Any]) -> None:
            if mode == "timeout":
                return
            if mode == "rpc_fail":
                tunnel_hub.handle_message(
                    ua.id,
                    "pc-main",
                    {"id": frame["id"], "ok": False, "error": "source_asset_not_found: bad_id"},
                )
                return
            tunnel_hub.handle_message(
                ua.id,
                "pc-main",
                {
                    "id": frame["id"],
                    "ok": True,
                    "data": {
                        "status_code": 200,
                        "received_msg_id": frame["message_id"],
                        "action": frame["action"],
                    },
                },
            )

        async def close(self, code: int = 1000, reason: str = "") -> None:
            _ = (code, reason)

    class _MockWebSocket:
        async def send_json(self, frame: dict[str, Any]) -> None:
            web_delivered.append(frame)

        async def close(self, code: int = 1000, reason: str = "") -> None:
            _ = (code, reason)

    await tunnel_hub.register(
        user_id=ua.id,
        machine_id="pc-main",
        hostname="PC-MAIN",
        websocket=_MockDesktopSocket(),
        preview_token="tok_main",
        preview_addr="http://127.0.0.1:17890",
    )
    realtime_hub.connect(ua.id, _MockWebSocket())

    ok_res = await proxy_client.dispatch_tunnel_rpc(
        user_id=ua.id,
        action="http_proxy",
        payload={"method": "GET", "url": "https://sv.shopee.vn/api/v2/user/detail"},
        target_machine_id="pc-main",
        message_id="msg_fixed_001",
    )
    assert ok_res["status_code"] == 200
    assert ok_res["received_msg_id"] == "msg_fixed_001"

    emitted = await proxy_client.emit_realtime_event(
        user_id=ua.id,
        event="publish.progress",
        data={"job_id": "j1", "progress": 60},
    )
    assert emitted is True
    assert len(web_delivered) == 1

    mode = "rpc_fail"
    with pytest.raises(AppError) as fail_exc:
        await proxy_client.dispatch_tunnel_rpc(
            user_id=ua.id,
            action="mix",
            payload={"src_asset_id": "bad_id"},
            target_machine_id="pc-main",
        )
    assert fail_exc.value.status_code == 502
    assert fail_exc.value.code == "DESKTOP_RPC_ERROR"

    mode = "timeout"
    with pytest.raises(AppError) as timeout_exc:
        await proxy_client.dispatch_tunnel_rpc(
            user_id=ua.id,
            action="probe",
            payload={"asset_id": "slow_id"},
            target_machine_id="pc-main",
            timeout_sec=0.1,
        )
    assert timeout_exc.value.status_code == 504
    assert timeout_exc.value.code == "DESKTOP_RPC_TIMEOUT"


# =============================================================================
# Wave 2 R2 Remediation Verification (#88):
#   1. `_validate_seed_id` deterministic 64-bit Shopee UID folding & strict guards
#   2. `device_gen_3layer.py` non-Qualcomm GPU/Vulkan cleanup + `LIVE_VERIFIED_76B_HW_KEYS`
#      verified live on real `pool_server.py` subprocess + PG16 `run_profile_prewarmer`
#   3. `desktop` Go V3 CORS origins (`5176..8103`) & `EffectiveWebURL` V3 port mapping
# =============================================================================


def _load_signer_pool_module(
    module_filename: str,
    env_overrides: dict[str, str] | None = None,
) -> Any:
    pool_dir = V3_ROOT / "signer-pool"
    mod_path = pool_dir / module_filename
    saved: dict[str, str | None] = {}
    added_sys_path = False
    if str(pool_dir) not in sys.path:
        sys.path.insert(0, str(pool_dir))
        added_sys_path = True
    if env_overrides:
        for k, v in env_overrides.items():
            saved[k] = os.environ.get(k)
            os.environ[k] = v
    try:
        spec = importlib.util.spec_from_file_location(
            f"_r1_{mod_path.stem}_{time.time_ns()}",
            mod_path,
        )
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        for k, prev in saved.items():
            if prev is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = prev
        if added_sys_path and str(pool_dir) in sys.path:
            sys.path.remove(str(pool_dir))


def _decode_token_b1_len(token_text: str) -> int:
    parts = token_text.strip().split("|")
    assert len(parts) >= 5, f"Malformed riskToken: {token_text!r}"
    p1 = parts[1]
    padded = p1 + ("=" * ((-len(p1)) % 4))
    return len(base64.b64decode(padded))


def test_r1_r2fix_validate_seed_id_and_non_qualcomm_template_metadata(
    tmp_path: Path,
) -> None:
    pool_mod = _load_signer_pool_module(
        "pool_server.py",
        {"SVS_PROFILES_DIR": str(tmp_path / "profiles_seed_check")},
    )
    tpl_mod = _load_signer_pool_module("profiles/templates.py")

    validate_seed = pool_mod._validate_seed_id

    # 1. Empty / None defaults cleanly to 1001
    for empty_val in (None, "", "   "):
        assert validate_seed(empty_val) == (1001, None)

    # 2. Standard 32-bit positive integers & numeric strings stay exact
    assert validate_seed(1) == (1, None)
    assert validate_seed("1") == (1, None)
    assert validate_seed(2026) == (2026, None)
    assert validate_seed("2026") == (2026, None)
    assert validate_seed(2_147_483_647) == (2_147_483_647, None)
    assert validate_seed("2147483647") == (2_147_483_647, None)

    # 3. Real 64-bit Shopee SPC_U UIDs (both str & int) fold deterministically & idempotently
    s1_str, e1_str = validate_seed("6638062355")
    s1_pad, e1_pad = validate_seed("  6638062355  ")
    s1_int, e1_int = validate_seed(6638062355)
    assert e1_str is None and e1_pad is None and e1_int is None
    assert s1_str == s1_int == s1_pad
    assert isinstance(s1_int, int) and 1 <= s1_int <= 2_147_483_647
    # Worker re-validation must be idempotent (never double-folding)
    assert validate_seed(s1_int) == (s1_int, None)

    s2_str, e2_str = validate_seed("15483421273")
    s2_int, e2_int = validate_seed(15483421273)
    assert e2_str is None and e2_int is None
    assert s2_str == s2_int
    assert isinstance(s2_int, int) and 1 <= s2_int <= 2_147_483_647
    assert s2_int != s1_int
    assert validate_seed(s2_int) == (s2_int, None)

    s_max64, e_max64 = validate_seed("9223372036854775807")
    s_max64_i, e_max64_i = validate_seed(9_223_372_036_854_775_807)
    assert e_max64 is None and e_max64_i is None and s_max64 == s_max64_i
    assert isinstance(s_max64, int) and 1 <= s_max64 <= 2_147_483_647

    # 4. Reject bool, <= 0, > int64 max, floats, and garbage strings
    bad_seeds: list[Any] = [
        True,
        False,
        0,
        -1,
        "0",
        "-6638062355",
        "abc",
        "6638062355abc",
        "12.34",
        12.34,
        9_223_372_036_854_775_808,
        "9223372036854775808",
        [],
        {},
    ]
    for bad_seed in bad_seeds:
        got_val, got_err = validate_seed(bad_seed)
        assert got_val is None and got_err == "invalid_seed_id", f"Expected reject for {bad_seed!r}"

    # 5. Non-Qualcomm templates cleaned of Qualcomm Adreno fingerprints + LIVE_VERIFIED_76B_HW_KEYS parity
    dg_templates: dict[str, dict[str, Any]] = tpl_mod.HARDWARE_TEMPLATES
    dg_live_keys: tuple[str, ...] = tuple(tpl_mod.LIVE_VERIFIED_76B_HW_KEYS)
    allocate_hw = tpl_mod.allocate_hw_for_seed
    template_summaries = list(tpl_mod.list_template_summaries())

    assert len(dg_templates) == 12
    assert sum(int(m["weight_pct"]) for m in dg_templates.values()) == 100
    assert len(dg_live_keys) == 8
    assert tuple(t["hw_key"] for t in template_summaries if t["live_verified_76b"]) == dg_live_keys

    non_qualcomm_keys = (
        "samsung_a54_SM_A546E",
        "samsung_a55_SM_A556E",
        "vivo_x100_pro_V2309A",
        "google_pixel_8_pro",
    )
    for nq_key in non_qualcomm_keys:
        meta = dg_templates[nq_key]
        assert meta["gpu_vendor"] != "Qualcomm"
        for qcom_marker in ("GIT@0c393b63cf", "I94e2bd5684", "EV031.36.08.33", "Adreno"):
            assert qcom_marker not in str(meta["gl_version"]), f"{nq_key} gl_version leaked {qcom_marker}"
            assert qcom_marker not in str(meta["vk_driver_info"]), f"{nq_key} vk_driver_info leaked {qcom_marker}"
            assert qcom_marker not in str(meta["gpu_renderer"]), f"{nq_key} gpu_renderer leaked {qcom_marker}"

    for qk in dg_live_keys:
        assert dg_templates[qk]["hardware"] == "qcom"
        assert dg_templates[qk]["gpu_vendor"] == "Qualcomm"

    for probe_seed in (*range(1, 201), s1_int, s2_int):
        assert allocate_hw(probe_seed) in dg_live_keys

    rng = random.Random(20261202)
    for _ in range(200):
        assert pick_weighted_hw_key(template_summaries, rng) in dg_live_keys


@pytest.mark.qiling_slow
async def test_r1_r2fix_real_pool_server_64bit_uid_fallback_and_prewarmer_76b(
    tmp_path: Path,
    db_session: AsyncSession,
) -> None:
    profiles_dir = tmp_path / "r1_live_pool_profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    pool_dir = V3_ROOT / "signer-pool"

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])

    rpc_secret = "r1_pool_ephemeral_" + uuid.uuid4().hex[:12]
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

    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-u",
        str(pool_dir / "pool_server.py"),
        cwd=str(pool_dir),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 15.0
        ready = False
        while time.monotonic() < deadline:
            if proc.returncode is not None:
                out_b, err_b = await proc.communicate()
                pytest.fail(
                    f"pool_server.py exited early ({proc.returncode}): "
                    f"out={out_b.decode('utf-8', errors='replace')!r} "
                    f"err={err_b.decode('utf-8', errors='replace')!r}"
                )
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.25)
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    ready = True
                    break
            await asyncio.sleep(0.15)
        assert ready, f"pool_server.py failed to listen on 127.0.0.1:{port}"

        real_client = SignerClient(host="127.0.0.1", port=port, secret=rpc_secret)
        try:
            # 1. Invalid seed_id values must be rejected eagerly by live pool_server.py
            bad_rpc_seeds: list[str | int] = [0, -9, "not_numeric_uid"]
            for bad_seed in bad_rpc_seeds:
                with pytest.raises(SignerClientError) as bad_exc:
                    await real_client.provision_profile(
                        profile_name="r1_bad_seed_prof",
                        seed_id=bad_seed,
                        hw_key="auto",
                    )
                assert bad_exc.value.code == "invalid_seed_id"

            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            try:
                writer.write(
                    (
                        json.dumps(
                            {
                                "action": "provision_profile",
                                "secret": rpc_secret,
                                "input": {
                                    "profile_name": "r1_bool_seed_prof",
                                    "seed_id": True,
                                    "hw_key": "auto",
                                },
                            }
                        )
                        + "\n"
                    ).encode("utf-8")
                )
                await writer.drain()
                raw_bool_resp = await asyncio.wait_for(reader.readline(), timeout=5.0)
                assert json.loads(raw_bool_resp.decode("utf-8")) == {
                    "ok": False,
                    "error": "invalid_seed_id",
                }
            finally:
                writer.close()
                with suppress(Exception):
                    await writer.wait_closed()

            # 2. Exact cold/empty-pool fallback call shape with real 64-bit Shopee UID > 2_147_483_647 + hw_key="auto"
            reset_template_cache()
            live_templates = await real_client.list_templates()
            live_hw_keys = {t["hw_key"] for t in live_templates if t.get("live_verified_76b")}
            verified_models = {t["model"] for t in live_templates if t.get("live_verified_76b")}
            prov = await real_client.provision_profile(
                profile_name="r1_uid_6638062355",
                seed_id="6638062355",
                hw_key="auto",
                spc_f="",
            )
            assert prov["ok"] is True, f"Real 64-bit UID fallback provision failed: {prov}"
            assert prov["b1_len"] == 76
            assert prov["is_3layer_76b"] is True
            assert prov["search_ready"] is True
            assert prov["device_model"] in verified_models

            tok_file = profiles_dir / "r1_uid_6638062355" / "device_token.txt"
            assert tok_file.is_file()
            assert _decode_token_b1_len(tok_file.read_text(encoding="utf-8")) == 76

            # 3. Real `run_profile_prewarmer` against live `pool_server.py` + real PG16 (`svs_app` NOBYPASSRLS)
            prewarm_res = await run_profile_prewarmer(
                min_ready=1,
                target_ready=1,
                max_batch=1,
                signer_client=real_client,
                session_factory=get_session_factory(),
                pause_sec=0.0,
            )
            assert prewarm_res["provisioned"] == 1
            assert prewarm_res["failed"] == 0
            assert prewarm_res["ready_after"] == 1

            db_session.expire_all()
            pw_row = (await db_session.execute(select(PrewarmedProfile))).scalar_one()
            assert pw_row.status == "READY"
            assert pw_row.b1_len == 76
            assert pw_row.hw_key in live_hw_keys

            # 4. Sign request against the newly provisioned 64-bit UID fallback profile
            signed = await real_client.sign_request(
                profile_name="r1_uid_6638062355",
                url="https://sv.shopee.vn/api/v2/user/detail",
                body_b64="",
            )
            assert signed["ok"] is True
            assert "x-sap-ri" in signed["headers"]
            assert "af-ac-enc-dat" in signed["headers"]
        finally:
            await real_client.close()
    finally:
        with suppress(ProcessLookupError):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        except TimeoutError:
            with suppress(ProcessLookupError):
                proc.kill()
            await asyncio.wait_for(proc.wait(), timeout=5.0)

    for _ in range(25):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as chk:
            chk.settimeout(0.2)
            if chk.connect_ex(("127.0.0.1", port)) != 0:
                break
        await asyncio.sleep(0.1)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as chk_final:
        chk_final.settimeout(0.2)
        assert chk_final.connect_ex(("127.0.0.1", port)) != 0, f"Port {port} still bound after teardown"


def test_r1_r2fix_desktop_go_v3_cors_whitelist_and_effective_web_url(
    tmp_path: Path,
) -> None:
    desktop_dir = V3_ROOT / "desktop"
    cors_go = (desktop_dir / "internal" / "localhttp" / "cors.go").read_text(encoding="utf-8")
    store_go = (desktop_dir / "internal" / "config" / "store.go").read_text(encoding="utf-8")

    # 1. Verify all 8 V3 dev/QA ports on both 127.0.0.1 and localhost in `isAllowedLocalCORSOrigin`
    required_v3_ports = (5176, 5177, 5181, 5182, 8000, 8101, 8102, 8103)
    for v3_port in required_v3_ports:
        for host in ("127.0.0.1", "localhost"):
            origin_literal = f'"http://{host}:{v3_port}"'
            assert origin_literal in cors_go, f"Missing V3 dev CORS origin {origin_literal} in cors.go"

    # 2. Verify V3 API-to-Vite web URL mappings in `EffectiveWebURL`
    for expected_snippet in (
        'case "8000":',
        '"http://127.0.0.1:5176"',
        '"8101"',
        '"8103"',
        '"http://127.0.0.1:5181"',
        'case "8102":',
        '"http://127.0.0.1:5182"',
    ):
        assert expected_snippet in store_go, f"Missing {expected_snippet} in store.go EffectiveWebURL"

    # 3. Execute real Go unit tests for `localhttp` and `config`
    go_test_proc = subprocess.run(
        ["go", "test", "-v", "./internal/localhttp", "./internal/config"],
        cwd=str(desktop_dir),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert go_test_proc.returncode == 0, f"Go localhttp/config tests failed:\n{go_test_proc.stdout}"

    # 4. Compile `-tags dev` binary (used by R2 Live E2E) and verify PE `MZ` header without launching global mutex
    dev_exe = tmp_path / "ShopeeVideo_dev.exe"
    go_build_proc = subprocess.run(
        ["go", "build", "-tags", "dev", "-o", str(dev_exe), "./cmd/shopeevideo"],
        cwd=str(desktop_dir),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert go_build_proc.returncode == 0, f"`go build -tags dev` failed:\n{go_build_proc.stdout}"
    assert dev_exe.is_file() and dev_exe.read_bytes()[:2] == b"MZ"

