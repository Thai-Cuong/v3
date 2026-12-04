"""Unit & integration tests for Phase 2 Signer Client, Pre-warmer, Multi-PC Tunnel Hub, WS & Internal RPC.

Covers:
  - TC-2.1: SignerClient TCP RPC (health, list_profiles, provision_profile, sign_request, reconnect)
            & profile_prewarmer inserting READY 76B rows into PostgreSQL 16 (zero `mv`).
  - TC-2.2: Pair code on redis-queue (TTL 300s, atomic GETDEL, 429 DEVICE_LIMIT_REACHED + plan_expires_at,
            re-pair same machine_id), simultaneous 2-PC `/ws/desktop` with ephemeral X-Preview-Token/Addr,
            Multi-PC `check_assets` isolation, strict `target_machine_id` routing, `/ws/web?ticket=...` events.
  - TC-2.4: `/internal/tunnel/dispatch` & `/internal/realtime/emit` X-Internal-Secret guard (401 on bad/missing),
            TunnelProxyClient end-to-end dispatch, and tiered timeout matrix (20/35s, 30/45s, 300/315s).
"""

from __future__ import annotations

import asyncio
import hmac
import json
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import uvicorn
import websockets
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import internal, ws
from app.api.customer import auth, desktop
from app.core.config import get_settings
from app.core.database import get_session_factory, with_tenant_tx
from app.core.errors import AppError, RequestIdMiddleware, register_exception_handlers
from app.core.redis_client import get_redis_queue
from app.core.security import sha256_hex
from app.models.auth import User
from app.models.desktop import DesktopDevice
from app.models.shopee import PrewarmedProfile
from app.models.studio import MediaAsset
from app.models.tiktok import TiktokVideo
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.signer_client import SignerClient, SignerClientError
from app.services.infra.tunnel_hub import TunnelHub, TunnelOfflineError
from app.services.infra.tunnel_proxy_client import (
    FAST_ACTIONS,
    HEAVY_MEDIA_ACTIONS,
    NETWORK_ACTIONS,
    TunnelProxyClient,
    get_action_timeouts,
)
from app.workers.profile_prewarmer import reset_template_cache, run_profile_prewarmer

_FAKE_SIGNER_TEMPLATES: list[dict[str, Any]] = [
    {"hw_key": "samsung_s23_ultra_SM_S918B", "short": "s23u", "model": "SM-S918B", "weight_pct": 12, "live_verified_76b": True},
    {"hw_key": "samsung_s22_ultra_SM_S908U1", "short": "s22u", "model": "SM-S908U1", "weight_pct": 10, "live_verified_76b": True},
    {"hw_key": "samsung_s24_ultra_SM_S928B", "short": "s24u", "model": "SM-S928B", "weight_pct": 8, "live_verified_76b": True},
    {"hw_key": "samsung_a54_SM_A546E", "short": "a54", "model": "SM-A546E", "weight_pct": 7, "live_verified_76b": False},
    {"hw_key": "samsung_a55_SM_A556E", "short": "a55", "model": "SM-A556E", "weight_pct": 5, "live_verified_76b": False},
    {"hw_key": "xiaomi_13_pro_2210132G", "short": "x13p", "model": "2210132G", "weight_pct": 10, "live_verified_76b": True},
    {"hw_key": "xiaomi_14_23127PN0CG", "short": "x14", "model": "23127PN0CG", "weight_pct": 8, "live_verified_76b": True},
    {"hw_key": "redmi_note13_pro_2312DRA50G", "short": "rn13p", "model": "2312DRA50G", "weight_pct": 12, "live_verified_76b": True},
    {"hw_key": "oppo_find_x6_pro_PGEM10", "short": "fx6p", "model": "PGEM10", "weight_pct": 8, "live_verified_76b": True},
    {"hw_key": "oppo_reno10_pro_CPH2525", "short": "r10p", "model": "CPH2525", "weight_pct": 8, "live_verified_76b": True},
    {"hw_key": "vivo_x100_pro_V2309A", "short": "vx100", "model": "V2309A", "weight_pct": 6, "live_verified_76b": False},
    {"hw_key": "google_pixel_8_pro", "short": "px8p", "model": "Pixel 8 Pro", "weight_pct": 6, "live_verified_76b": False},
]


def _build_p2_test_app() -> FastAPI:
    test_app = FastAPI(title="SVS V3 P2 Signer/Desktop Test App")
    test_app.state.tunnel_hub = TunnelHub()
    test_app.state.realtime_hub = RealtimeHub()
    test_app.add_middleware(RequestIdMiddleware)
    register_exception_handlers(test_app)
    test_app.include_router(auth.router)
    test_app.include_router(desktop.router)
    test_app.include_router(ws.router)
    test_app.include_router(internal.router)
    return test_app


@asynccontextmanager
async def _run_ephemeral_uvicorn(app_instance: FastAPI) -> AsyncIterator[tuple[str, int]]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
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
        assert server.started, "Ephemeral uvicorn test server failed to start"
        yield ("127.0.0.1", port)
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(serve_task, timeout=5.0)
        finally:
            sock.close()


@asynccontextmanager
async def _run_fake_signer_tcp_server(
    *,
    secret: str,
    b1_len_override: int = 76,
    drop_once_on_sign: bool = False,
) -> AsyncIterator[tuple[str, int, list[dict[str, Any]]]]:
    received: list[dict[str, Any]] = []
    dropped_once = False

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal dropped_once
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                req = json.loads(line.decode("utf-8"))
                received.append(req)
                provided = str(req.get("secret") or "")
                if secret and not hmac.compare_digest(provided, secret):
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
                            "profiles_count": 3,
                            "platform": "Linux/aarch64",
                        }
                    elif action == "list_profiles":
                        resp = {
                            "ok": True,
                            "profiles": [
                                {
                                    "profile_name": "pw_s23u_deadbeef",
                                    "model": "SM-S918B",
                                    "sdk": "36",
                                    "android_id": "a1b2c3d4e5f60708",
                                    "b1_len": 76,
                                    "is_3layer_76b": True,
                                }
                            ],
                        }
                    elif action == "list_templates":
                        resp = {"ok": True, "templates": list(_FAKE_SIGNER_TEMPLATES)}
                    elif action == "provision_profile":
                        inp = req.get("input") or {}
                        hw_key = str(inp.get("hw_key") or "samsung_s23_ultra_SM_S918B")
                        by_key = {t["hw_key"]: t for t in _FAKE_SIGNER_TEMPLATES}
                        model = str(by_key.get(hw_key, {}).get("model", "SM-S918B"))
                        resp = {
                            "ok": True,
                            "profile_name": str(inp.get("profile_name") or ""),
                            "b1_len": b1_len_override,
                            "is_3layer_76b": b1_len_override == 76,
                            "search_ready": True,
                            "device_model": model,
                            "android_id": f"aid_{inp.get('seed_id')}",
                        }
                    elif action == "sign_request":
                        if drop_once_on_sign and not dropped_once:
                            dropped_once = True
                            break
                        inp = req.get("input") or {}
                        resp = {
                            "ok": True,
                            "headers": {
                                "x-sap-ri": "1234567890abcdef",
                                "af-ac-enc-dat": "mock_76b_signature_blob",
                            },
                            "profile_name": str(inp.get("profile_name") or ""),
                            "device_model": "SM-S918B",
                            "sdk": "36",
                            "elapsed_ms": 120.5,
                        }
                    else:
                        resp = {"ok": False, "error": f"unknown_action: {action}"}

                writer.write((json.dumps(resp) + "\n").encode("utf-8"))
                await writer.drain()
        finally:
            writer.close()
            with suppress(Exception):
                await writer.wait_closed()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    addr = server.sockets[0].getsockname()
    host, port = str(addr[0]), int(addr[1])
    try:
        yield (host, port, received)
    finally:
        server.close()
        await server.wait_closed()


# =============================================================================
# TC-2.1: SignerClient TCP RPC & Profile Prewarmer
# =============================================================================


async def test_tc21_signer_client_tcp_rpc_and_reconnect() -> None:
    secret = "test-signer-rpc-secret-123456"
    async with _run_fake_signer_tcp_server(secret=secret, drop_once_on_sign=True) as (host, port, received):
        client = SignerClient(host=host, port=port, secret=secret)
        try:
            health = await client.health()
            assert health["ok"] is True
            assert health["sign_workers"] == 2
            assert health["provision_workers"] == 1

            templates = await client.list_templates()
            assert len(templates) == 12
            assert sum(int(t["weight_pct"]) for t in templates) == 100

            profiles = await client.list_profiles(limit=50)
            assert len(profiles) == 1
            assert profiles[0]["b1_len"] == 76

            prov = await client.provision_profile(
                profile_name="pw_s23u_a1b2c3d4",
                seed_id=987654321,
                hw_key="samsung_s23_ultra_SM_S918B",
            )
            assert prov["ok"] is True
            assert prov["b1_len"] == 76
            assert prov["device_model"] == "SM-S918B"

            # First sign_request drops TCP connection; SignerClient must transparently reconnect and succeed.
            signed = await client.sign_request(
                profile_name="pw_s23u_a1b2c3d4",
                url="https://sv.shopee.vn/api/v2/user/detail",
                body_b64="",
            )
            assert signed["ok"] is True
            assert signed["headers"]["x-sap-ri"] == "1234567890abcdef"
        finally:
            await client.close()

        # Verify unauthorized rejection with wrong secret
        bad_client = SignerClient(host=host, port=port, secret="wrong-secret-value")
        try:
            with pytest.raises(SignerClientError) as exc_info:
                await bad_client.list_profiles()
            assert "unauthorized" in str(exc_info.value)
        finally:
            await bad_client.close()

        assert any(r.get("action") == "provision_profile" for r in received)


async def test_tc21_profile_prewarmer_fills_ready_pool_in_pg16(db_session: AsyncSession) -> None:
    reset_template_cache()
    secret = "test-prewarmer-secret-123456"

    async with _run_fake_signer_tcp_server(secret=secret, b1_len_override=76) as (host, port, _):
        client = SignerClient(host=host, port=port, secret=secret)
        try:
            res = await run_profile_prewarmer(
                min_ready=3,
                target_ready=5,
                max_batch=3,
                signer_client=client,
                session_factory=get_session_factory(),
                pause_sec=0.0,
            )
            assert res["ready_before"] == 0
            assert res["provisioned"] == 3
            assert res["failed"] == 0
            assert res["ready_after"] == 3
            assert len(res["profiles"]) == 3
            for pname in res["profiles"]:
                assert pname.startswith("pw_")

            # Second run when ready_before == 3 >= min_ready(3) must do nothing
            res2 = await run_profile_prewarmer(
                min_ready=3,
                target_ready=5,
                max_batch=3,
                signer_client=client,
                session_factory=get_session_factory(),
                pause_sec=0.0,
            )
            assert res2["provisioned"] == 0
            assert res2["ready_after"] == 3
        finally:
            await client.close()

    rows = (await db_session.execute(select(PrewarmedProfile))).scalars().all()
    assert len(rows) == 3
    assert all(r.status == "READY" and r.b1_len == 76 for r in rows)

    # Reject non-76B profile (e.g. legacy 84B)
    async with _run_fake_signer_tcp_server(secret=secret, b1_len_override=84) as (host, port, _):
        bad_b1_client = SignerClient(host=host, port=port, secret=secret)
        try:
            res_bad = await run_profile_prewarmer(
                min_ready=10,
                target_ready=12,
                max_batch=2,
                signer_client=bad_b1_client,
                session_factory=get_session_factory(),
                pause_sec=0.0,
            )
            assert res_bad["provisioned"] == 0
            assert res_bad["failed"] == 2
            assert res_bad["ready_after"] == 3
        finally:
            await bad_b1_client.close()


# =============================================================================
# TC-2.2: Pairing, Quota 429, Multi-PC WS, Ephemeral Preview, check_assets & Routing
# =============================================================================


async def test_tc22_download_info_pair_code_limits_and_repair(
    db_session: AsyncSession,
    create_verified_user: Any,
) -> None:
    p2_app = _build_p2_test_app()
    user, access_token, _ = await create_verified_user(email="pair-user@test.local", plan_code="free")
    auth_headers = {"Authorization": f"Bearer {access_token}"}

    async with AsyncClient(transport=ASGITransport(app=p2_app), base_url="http://testserver") as client:
        # Public download info
        info_resp = await client.get("/api/v3/desktop/download-info")
        assert info_resp.status_code == 200
        info = info_resp.json()
        assert info["download_url"] == "/downloads/ShopeeVideo.exe"
        assert info["platform"] == "windows"

        # Generate pair code on redis-queue (TTL 300s)
        code_resp = await client.post("/api/v3/desktop/pair-code", headers=auth_headers)
        assert code_resp.status_code == 200
        pair_data = code_resp.json()
        pair_code = pair_data["pair_code"]
        assert len(pair_code) == 8
        assert pair_data["expires_in_sec"] == 300
        assert pair_data["deep_link"] == f"shopeevideo://pair?code={pair_code}"

        # Verify TTL on redis-queue
        settings = get_settings()
        redis_q = get_redis_queue(settings)
        ttl = await redis_q.ttl(settings.prefixed_key(f"desktop_pair:{sha256_hex(pair_code)}"))
        assert 250 <= ttl <= 300

        # Exchange pair code (atomic GETDEL)
        ex_resp = await client.post(
            "/api/v3/desktop/pair/exchange",
            json={
                "pair_code": pair_code,
                "machine_id": "pc-alpha",
                "hostname": "DESKTOP-ALPHA",
                "os_label": "Windows 11",
                "app_version": "3.0.0",
                "preview_addr": "http://127.0.0.1:17890",
            },
        )
        assert ex_resp.status_code == 200
        assert ex_resp.json()["machine_id"] == "pc-alpha"
        assert len(ex_resp.json()["device_token"]) >= 20

        # Reusing the same pair code must fail (atomic GETDEL)
        reuse_resp = await client.post(
            "/api/v3/desktop/pair/exchange",
            json={"pair_code": pair_code, "machine_id": "pc-alpha"},
        )
        assert reuse_resp.status_code == 400
        assert reuse_resp.json()["error"]["code"] == "INVALID_TOKEN"

        # Re-pair same machine_id on free plan (max=1) must succeed without hitting 429
        code2 = (await client.post("/api/v3/desktop/pair-code", headers=auth_headers)).json()["pair_code"]
        repair_resp = await client.post(
            "/api/v3/desktop/pair/exchange",
            json={"pair_code": code2, "machine_id": "pc-alpha", "hostname": "DESKTOP-ALPHA-NEW"},
        )
        assert repair_resp.status_code == 200

        # Pairing a 2nd PC on free plan (max=1) must fail with 429 DEVICE_LIMIT_REACHED
        code3 = (await client.post("/api/v3/desktop/pair-code", headers=auth_headers)).json()["pair_code"]
        limit_resp = await client.post(
            "/api/v3/desktop/pair/exchange",
            json={"pair_code": code3, "machine_id": "pc-beta", "hostname": "DESKTOP-BETA"},
        )
        assert limit_resp.status_code == 429
        assert limit_resp.json()["error"]["code"] == "DEVICE_LIMIT_REACHED"

        # Expired VIP2 falls back to free (max=1) -> still 429 DEVICE_LIMIT_REACHED with plan_expired=True
        await db_session.execute(
            update(User)
            .where(User.id == user.id)
            .values(plan_code="vip2", plan_expires_at=datetime.now(UTC) - timedelta(hours=1))
        )
        await db_session.commit()

        code4 = (await client.post("/api/v3/desktop/pair-code", headers=auth_headers)).json()["pair_code"]
        expired_resp = await client.post(
            "/api/v3/desktop/pair/exchange",
            json={"pair_code": code4, "machine_id": "pc-beta", "hostname": "DESKTOP-BETA"},
        )
        assert expired_resp.status_code == 429
        assert expired_resp.json()["error"]["code"] == "DEVICE_LIMIT_REACHED"
        assert expired_resp.json()["error"]["details"]["plan_expired"] is True

        # Active VIP2 (max=3) allows pairing PC B
        await db_session.execute(
            update(User)
            .where(User.id == user.id)
            .values(plan_expires_at=datetime.now(UTC) + timedelta(days=30))
        )
        await db_session.commit()

        code5 = (await client.post("/api/v3/desktop/pair-code", headers=auth_headers)).json()["pair_code"]
        ok_b = await client.post(
            "/api/v3/desktop/pair/exchange",
            json={"pair_code": code5, "machine_id": "pc-beta", "hostname": "DESKTOP-BETA"},
        )
        assert ok_b.status_code == 200

        # List devices
        list_resp = await client.get("/api/v3/desktop/devices", headers=auth_headers)
        assert list_resp.status_code == 200
        assert len(list_resp.json()["items"]) == 2
        assert list_resp.json()["max_desktop_devices"] == 3

        # Delete PC B
        del_resp = await client.delete("/api/v3/desktop/devices/pc-beta", headers=auth_headers)
        assert del_resp.status_code == 200
        assert del_resp.json()["ok"] is True


async def test_tc22_multi_pc_ws_preview_check_assets_and_target_routing(
    db_session: AsyncSession,
    create_verified_user: Any,
) -> None:
    p2_app = _build_p2_test_app()
    tunnel_hub: TunnelHub = p2_app.state.tunnel_hub

    user, access_token, _ = await create_verified_user(email="multipc@test.local", plan_code="vip2")
    auth_headers = {"Authorization": f"Bearer {access_token}"}

    # Seed 2 videos:
    # - video_x: stored ONLY on pc-a (asset_x)
    # - video_y: stored on BOTH pc-a and pc-b (asset_y)
    async with with_tenant_tx(db_session, user.id):
        db_session.add(
            TiktokVideo(
                user_id=user.id,
                video_id="7000000000000000001",
                description="Video X on PC A",
                local_status="DOWNLOADED",
                asset_id="asset_x",
                mix_status="UNMIXED",
            )
        )
        db_session.add(
            TiktokVideo(
                user_id=user.id,
                video_id="7000000000000000002",
                description="Video Y on PC A and PC B",
                local_status="DOWNLOADED",
                asset_id="asset_y",
                mix_status="UNMIXED",
            )
        )
        db_session.add(
            MediaAsset(
                user_id=user.id,
                asset_id="asset_x",
                kind="SOURCE",
                device_machine_id="pc-a",
                byte_size=10_000_000,
            )
        )
        db_session.add(
            MediaAsset(
                user_id=user.id,
                asset_id="asset_y",
                kind="SOURCE",
                device_machine_id="pc-a",
                byte_size=8_000_000,
            )
        )
        db_session.add(
            MediaAsset(
                user_id=user.id,
                asset_id="asset_y",
                kind="SOURCE",
                device_machine_id="pc-b",
                byte_size=8_000_000,
            )
        )

    async with _run_ephemeral_uvicorn(p2_app) as (host, port):
        base_http = f"http://{host}:{port}"
        base_ws = f"ws://{host}:{port}"

        async with AsyncClient(base_url=base_http) as client:
            # Pair PC A & PC B
            code_a = (await client.post("/api/v3/desktop/pair-code", headers=auth_headers)).json()["pair_code"]
            tok_a = (
                await client.post(
                    "/api/v3/desktop/pair/exchange",
                    json={
                        "pair_code": code_a,
                        "machine_id": "pc-a",
                        "hostname": "PC-OFFICE-A",
                        "app_version": "2.0.0",
                    },
                )
            ).json()["device_token"]

            code_b = (await client.post("/api/v3/desktop/pair-code", headers=auth_headers)).json()["pair_code"]
            tok_b = (
                await client.post(
                    "/api/v3/desktop/pair/exchange",
                    json={
                        "pair_code": code_b,
                        "machine_id": "pc-b",
                        "hostname": "PC-HOME-B",
                        "app_version": "3.0.0",
                    },
                )
            ).json()["device_token"]

            # Issue one-time /ws/web ticket
            ws_ticket = (await client.post("/api/v3/auth/ws-ticket", headers=auth_headers)).json()["ticket"]

            web_events: list[dict[str, Any]] = []

            async def _collect_web_events(ws_conn: Any) -> None:
                try:
                    async for raw in ws_conn:
                        web_events.append(json.loads(raw))
                except Exception:
                    pass

            async with websockets.connect(f"{base_ws}/ws/web?ticket={ws_ticket}") as web_ws:
                web_reader = asyncio.create_task(_collect_web_events(web_ws))

                # Reusing the same one-time ticket must fail (403 rejected handshake before accept)
                with pytest.raises((websockets.exceptions.InvalidStatus, websockets.exceptions.ConnectionClosed)):
                    async with websockets.connect(f"{base_ws}/ws/web?ticket={ws_ticket}") as bad_ws:
                        await bad_ws.recv()

                pc_a_seen_check: list[list[str]] = []
                pc_b_seen_check: list[list[str]] = []
                pc_a_mix_calls: list[dict[str, Any]] = []

                async def _pc_loop(
                    ws_conn: Any,
                    *,
                    assets_present: dict[str, int],
                    seen_checks: list[list[str]],
                    mix_log: list[dict[str, Any]],
                ) -> None:
                    try:
                        async for raw in ws_conn:
                            frame = json.loads(raw)
                            action = frame.get("action")
                            rpc_id = frame.get("id")
                            payload = frame.get("payload") or {}
                            if action == "check_assets":
                                req_ids = list(payload.get("asset_ids") or [])
                                seen_checks.append(req_ids)
                                present = {aid: assets_present[aid] for aid in req_ids if aid in assets_present}
                                await ws_conn.send(json.dumps({"id": rpc_id, "ok": True, "data": {"assets": present}}))
                            elif action == "mix":
                                mix_log.append(payload)
                                await ws_conn.send(
                                    json.dumps({"id": rpc_id, "ok": True, "data": {"output_asset_id": "render_x_1"}})
                                )
                            else:
                                await ws_conn.send(json.dumps({"id": rpc_id, "ok": True, "data": {"echo": action}}))
                    except Exception:
                        pass

                # Connect PC A & PC B simultaneously
                async with (
                    websockets.connect(
                        f"{base_ws}/ws/desktop",
                        additional_headers={
                            "Authorization": f"Bearer {tok_a}",
                            "X-Preview-Token": "ephemeral_preview_tok_a",
                            "X-Preview-Addr": "http://127.0.0.1:17890",
                            "X-App-Version": "3.0.0",
                        },
                    ) as ws_a,
                    websockets.connect(
                        f"{base_ws}/ws/desktop",
                        additional_headers={
                            "Authorization": f"Bearer {tok_b}",
                            "X-Preview-Token": "ephemeral_preview_tok_b",
                            "X-Preview-Addr": "http://127.0.0.1:17891",
                        },
                    ) as ws_b,
                ):
                    task_a = asyncio.create_task(
                        _pc_loop(
                            ws_a,
                            assets_present={"asset_x": 10_000_000, "asset_y": 8_000_000},
                            seen_checks=pc_a_seen_check,
                            mix_log=pc_a_mix_calls,
                        )
                    )
                    task_b = asyncio.create_task(
                        _pc_loop(
                            ws_b,
                            assets_present={"asset_y": 8_000_000},
                            seen_checks=pc_b_seen_check,
                            mix_log=[],
                        )
                    )

                    # Wait until both check_assets complete
                    for _ in range(50):
                        if pc_a_seen_check and pc_b_seen_check:
                            break
                        await asyncio.sleep(0.05)

                    # PC A was asked about asset_x & asset_y; PC B was ONLY asked about asset_y!
                    assert set(pc_a_seen_check[0]) == {"asset_x", "asset_y"}
                    assert pc_b_seen_check[0] == ["asset_y"]

                    # Verify GET /api/v3/desktop/devices reflects RAM online + ephemeral preview tokens
                    devs = (await client.get("/api/v3/desktop/devices", headers=auth_headers)).json()["items"]
                    by_id = {d["machine_id"]: d for d in devs}
                    assert by_id["pc-a"]["online"] is True
                    assert by_id["pc-a"]["app_version"] == "3.0.0"
                    assert by_id["pc-a"]["preview_token"] == "ephemeral_preview_tok_a"
                    assert by_id["pc-a"]["preview_addr"] == "http://127.0.0.1:17890"
                    assert by_id["pc-b"]["online"] is True
                    assert by_id["pc-b"]["app_version"] == "3.0.0"
                    assert by_id["pc-b"]["preview_token"] == "ephemeral_preview_tok_b"

                    # Targeted dispatch to pc-a succeeds
                    mix_res = await tunnel_hub.dispatch(
                        user_id=str(user.id),
                        action="mix",
                        payload={"asset_id": "asset_x"},
                        target_machine_id="pc-a",
                    )
                    assert mix_res["output_asset_id"] == "render_x_1"
                    assert len(pc_a_mix_calls) == 1

                    # Video X is still DOWNLOADED even after PC B ran check_assets
                    async with with_tenant_tx(db_session, user.id):
                        vx = (
                            await db_session.execute(
                                select(TiktokVideo).where(TiktokVideo.video_id == "7000000000000000001")
                            )
                        ).scalar_one()
                        assert vx.local_status == "DOWNLOADED"

                    # Close PC A while keeping PC B online
                    await ws_a.close()
                    task_a.cancel()
                    for _ in range(40):
                        if not tunnel_hub.is_online(str(user.id), "pc-a"):
                            break
                        await asyncio.sleep(0.05)
                    assert not tunnel_hub.is_online(str(user.id), "pc-a")
                    assert tunnel_hub.is_online(str(user.id), "pc-b")

                    # Dispatching disk-bound mix to offline pc-a MUST NOT fallback to pc-b!
                    with pytest.raises(TunnelOfflineError) as off_exc:
                        await tunnel_hub.dispatch(
                            user_id=str(user.id),
                            action="mix",
                            payload={"asset_id": "asset_x"},
                            target_machine_id="pc-a",
                        )
                    assert "PC-OFFICE-A" in off_exc.value.message
                    assert "offline" in off_exc.value.message.lower()

                    # Reconnect PC A reporting BOTH asset_x and asset_y missing on PC A's disk
                    pc_a_recheck: list[list[str]] = []
                    async with websockets.connect(
                        f"{base_ws}/ws/desktop",
                        additional_headers={
                            "Authorization": f"Bearer {tok_a}",
                            "X-Preview-Token": "ephemeral_preview_tok_a2",
                            "X-Preview-Addr": "http://127.0.0.1:17890",
                        },
                    ) as ws_a2:
                        task_a2 = asyncio.create_task(
                            _pc_loop(
                                ws_a2,
                                assets_present={},  # both files deleted on PC A!
                                seen_checks=pc_a_recheck,
                                mix_log=[],
                            )
                        )
                        for _ in range(50):
                            if any(
                                e.get("event") == "library.synced"
                                and e.get("data", {}).get("machine_id") == "pc-a"
                                and e.get("data", {}).get("removed") == 2
                                for e in web_events
                            ):
                                break
                            await asyncio.sleep(0.05)
                        task_a2.cancel()

                    task_b.cancel()

                web_reader.cancel()

            # Verify DB after PC A deleted both files while PC B still holds asset_y:
            # - video_x (asset_x only on PC A) -> demoted to REMOTE
            # - video_y (asset_y still on PC B) -> stays DOWNLOADED!
            db_session.expire_all()
            async with with_tenant_tx(db_session, user.id):
                vx_after = (
                    await db_session.execute(
                        select(TiktokVideo).where(TiktokVideo.video_id == "7000000000000000001")
                    )
                ).scalar_one()
                vy_after = (
                    await db_session.execute(
                        select(TiktokVideo).where(TiktokVideo.video_id == "7000000000000000002")
                    )
                ).scalar_one()
                assert vx_after.local_status == "REMOTE"
                assert vy_after.local_status == "DOWNLOADED"

            event_names = {e.get("event") for e in web_events}
            assert "desktop.status" in event_names
            assert "library.synced" in event_names


# =============================================================================
# TC-2.4: Internal RPC Secret Guard, Dispatch, Realtime Emit & Tiered Timeouts
# =============================================================================


async def test_tc24_internal_rpc_secret_guard_dispatch_and_tiered_timeouts(
    create_verified_user: Any,
) -> None:
    # 1. Verify tiered timeout matrix per docs/02 Section 1
    for action in FAST_ACTIONS:
        assert get_action_timeouts(action) == (20.0, 35.0)
    for action in NETWORK_ACTIONS:
        assert get_action_timeouts(action) == (30.0, 45.0)
    for action in HEAVY_MEDIA_ACTIONS:
        assert get_action_timeouts(action) == (300.0, 315.0)

    p2_app = _build_p2_test_app()
    tunnel_hub: TunnelHub = p2_app.state.tunnel_hub
    realtime_hub: RealtimeHub = p2_app.state.realtime_hub

    user, _, _ = await create_verified_user(email="internal-rpc@test.local", plan_code="vip1")
    settings = get_settings()

    # 2. Missing / wrong X-Internal-Secret must return 401
    async with AsyncClient(transport=ASGITransport(app=p2_app), base_url="http://testserver") as client:
        r_missing = await client.post(
            "/internal/tunnel/dispatch",
            json={"user_id": str(user.id), "action": "probe", "payload": {}},
        )
        assert r_missing.status_code == 401

        r_wrong = await client.post(
            "/internal/tunnel/dispatch",
            headers={"X-Internal-Secret": "totally-wrong-secret"},
            json={"user_id": str(user.id), "action": "probe", "payload": {}},
        )
        assert r_wrong.status_code == 401

        r_emit_wrong = await client.post(
            "/internal/realtime/emit",
            headers={"X-Internal-Secret": "totally-wrong-secret"},
            json={"user_id": str(user.id), "event": "publish.progress", "data": {}},
        )
        assert r_emit_wrong.status_code == 401

    # 3. Register an in-memory fake desktop socket & fake browser socket to test TunnelProxyClient end-to-end
    received_frames: list[dict[str, Any]] = []
    received_web: list[dict[str, Any]] = []

    class _FakeDesktopWS:
        async def send_json(self, frame: dict[str, Any]) -> None:
            received_frames.append(frame)
            tunnel_hub.handle_message(
                str(user.id),
                "pc-worker-target",
                {
                    "id": frame["id"],
                    "ok": True,
                    "data": {"uploaded_vid": "vid_999", "action_echo": frame["action"]},
                },
            )

        async def close(self, code: int = 1000, reason: str = "") -> None:
            _ = (code, reason)

    class _FakeWebWS:
        async def send_json(self, frame: dict[str, Any]) -> None:
            received_web.append(frame)

        async def close(self, code: int = 1000, reason: str = "") -> None:
            _ = (code, reason)

    await tunnel_hub.register(
        user_id=str(user.id),
        machine_id="pc-worker-target",
        hostname="PC-WORKER-TARGET",
        websocket=_FakeDesktopWS(),
        preview_token="tok_w",
        preview_addr="http://127.0.0.1:17890",
    )
    realtime_hub.connect(str(user.id), _FakeWebWS())

    proxy_client = TunnelProxyClient(
        base_url="http://testserver",
        internal_secret=settings.internal_secret,
        transport=ASGITransport(app=p2_app),
    )

    # Dispatch heavy media upload_cdn to specific target_machine_id
    data = await proxy_client.dispatch_tunnel_rpc(
        user_id=str(user.id),
        action="upload_cdn",
        payload={"asset_id": "asset_heavy"},
        target_machine_id="pc-worker-target",
    )
    assert data["uploaded_vid"] == "vid_999"
    assert data["action_echo"] == "upload_cdn"
    assert received_frames[0]["action"] == "upload_cdn"

    # Emit realtime event via /internal/realtime/emit
    emitted = await proxy_client.emit_realtime_event(
        user_id=str(user.id),
        event="publish.progress",
        data={"job_id": "job_123", "step": "UPLOAD_RECEIPTED"},
    )
    assert emitted is True
    assert len(received_web) == 1
    assert received_web[0]["event"] == "publish.progress"
    assert received_web[0]["data"]["step"] == "UPLOAD_RECEIPTED"

    # Bad secret via TunnelProxyClient raises AppError(401)
    bad_proxy = TunnelProxyClient(
        base_url="http://testserver",
        internal_secret="wrong-secret",
        transport=ASGITransport(app=p2_app),
    )
    with pytest.raises(AppError) as err_exc:
        await bad_proxy.dispatch_tunnel_rpc(
            user_id=str(user.id),
            action="probe",
            payload={},
            target_machine_id="pc-worker-target",
        )
    assert err_exc.value.status_code == 401


# =============================================================================
# Regression Tests for R1 Findings (BUG-INFRA-01 .. BUG-INFRA-04)
# =============================================================================


async def test_bug_infra_01_signer_client_timeout_no_retry_and_exact_code() -> None:
    attempts = 0

    async def slow_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal attempts
        try:
            line = await reader.readline()
            if line:
                attempts += 1
                await asyncio.sleep(2.0)
        finally:
            writer.close()
            with suppress(Exception):
                await writer.wait_closed()

    server = await asyncio.start_server(slow_handler, "127.0.0.1", 0)
    host, port = str(server.sockets[0].getsockname()[0]), int(server.sockets[0].getsockname()[1])
    try:
        client = SignerClient(host=host, port=port, secret="sec", read_timeout=0.15)
        try:
            with pytest.raises(SignerClientError) as exc_info:
                await client.sign_request(
                    profile_name="pw_s23u_timeout",
                    url="https://sv.shopee.vn/api/v2/user/detail",
                )
            assert exc_info.value.code == "signer_timeout"
            assert attempts == 1
        finally:
            await client.close()
    finally:
        server.close()
        await server.wait_closed()


async def test_bug_infra_02_03_04_alias_code_realtime_keys_401_and_suspend_db_offline(
    db_session: AsyncSession,
    create_verified_user: Any,
) -> None:
    p2_app = _build_p2_test_app()
    tunnel_hub: TunnelHub = p2_app.state.tunnel_hub

    user, access_token, _ = await create_verified_user(email="regress-r1@test.local", plan_code="vip1")
    auth_headers = {"Authorization": f"Bearer {access_token}"}

    async with _run_ephemeral_uvicorn(p2_app) as (host, port):
        base_http = f"http://{host}:{port}"
        base_ws = f"ws://{host}:{port}"

        async with AsyncClient(base_url=base_http) as client:
            # BUG-INFRA-02: pair-code returns both pair_code & code; exchange accepts `code` alias
            pair_resp = (await client.post("/api/v3/desktop/pair-code", headers=auth_headers)).json()
            assert pair_resp["code"] == pair_resp["pair_code"]

            ex_resp = await client.post(
                "/api/v3/desktop/pair/exchange",
                json={
                    "code": pair_resp["code"],
                    "machine_id": "pc-susp-1",
                    "hostname": "PC-SUSP-1",
                    "app_version": "3.0.0",
                },
            )
            assert ex_resp.status_code == 200
            device_token = ex_resp.json()["device_token"]

            # BUG-INFRA-04: invalid token on /ws/desktop must return HTTP 401 (not 403)
            with pytest.raises(websockets.exceptions.InvalidStatus) as bad_tok_exc:
                async with websockets.connect(
                    f"{base_ws}/ws/desktop",
                    additional_headers={"Authorization": "Bearer invalid-revoked-token"},
                ):
                    pass
            assert bad_tok_exc.value.response.status_code == 401

            # Connect /ws/web and verify BUG-INFRA-03 keys (type, event, payload, data, timestamp, ts)
            ws_ticket = (await client.post("/api/v3/auth/ws-ticket", headers=auth_headers)).json()["ticket"]
            web_events: list[dict[str, Any]] = []

            async def _read_web(ws_conn: Any) -> None:
                try:
                    async for raw in ws_conn:
                        web_events.append(json.loads(raw))
                except Exception:
                    pass

            async with websockets.connect(f"{base_ws}/ws/web?ticket={ws_ticket}") as web_ws:
                web_task = asyncio.create_task(_read_web(web_ws))

                async with websockets.connect(
                    f"{base_ws}/ws/desktop",
                    additional_headers={
                        "Authorization": f"Bearer {device_token}",
                        "X-Preview-Token": "ephem_tok_susp",
                        "X-Preview-Addr": "http://127.0.0.1:17890",
                    },
                ) as desk_ws:
                    for _ in range(40):
                        if tunnel_hub.is_online(str(user.id), "pc-susp-1") and web_events:
                            break
                        await asyncio.sleep(0.05)

                    # BUG-INFRA-02: GET /devices includes connected_at
                    devs = (await client.get("/api/v3/desktop/devices", headers=auth_headers)).json()["items"]
                    assert devs[0]["connected_at"] is not None

                    # BUG-INFRA-03: verify dual keys on /ws/web frame
                    ev0 = web_events[0]
                    assert ev0["type"] == "desktop.status"
                    assert ev0["event"] == "desktop.status"
                    assert isinstance(ev0["payload"], dict)
                    assert ev0["payload"] == ev0["data"]
                    assert isinstance(ev0["timestamp"], str) and ev0["timestamp"] == ev0["ts"]

                    # BUG-INFRA-04: Admin suspend calls tunnel_hub.disconnect_user -> DB must flip is_online=False
                    closed = await tunnel_hub.disconnect_user(str(user.id))
                    assert closed == 1
                    with suppress(Exception):
                        await asyncio.wait_for(desk_ws.recv(), timeout=2.0)

                for _ in range(40):
                    db_session.expire_all()
                    async with with_tenant_tx(db_session, user.id):
                        dev_row = (
                            await db_session.execute(
                                select(DesktopDevice).where(DesktopDevice.machine_id == "pc-susp-1")
                            )
                        ).scalar_one()
                        if dev_row.is_online is False:
                            break
                    await asyncio.sleep(0.05)

                web_task.cancel()

            db_session.expire_all()
            async with with_tenant_tx(db_session, user.id):
                dev_row = (
                    await db_session.execute(
                        select(DesktopDevice).where(DesktopDevice.machine_id == "pc-susp-1")
                    )
                ).scalar_one()
                assert dev_row.is_online is False

