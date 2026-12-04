"""Wave 1 P0 regression tests: SignerClient TCP desync/cancellation, NaN/inf Anti-Replay,
tls_client session cleanup, ErrorCode.DESKTOP_OFFLINE, hard_expired ScheduleCampaignResponse,
and hidden tiktok.fallback_cookie_enc settings filter.
"""

from __future__ import annotations

import asyncio
import json
import sys
import types
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.errors import ErrorCode
from app.models.auth import User
from app.models.publishing import UserSetting
from app.models.shopee import ShopeeAccount
from app.services.infra.egress_client import EgressClient, EgressInternalError, _sync_tls_client_request
from app.services.infra.signer_client import SignerClient, SignerClientError
from app.services.infra.tunnel_hub import TunnelOfflineError


async def test_c1_signer_client_discards_socket_on_cancel_and_detects_req_id_mismatch() -> None:
    """Cancelled in-flight sign RPC MUST close & discard its TCP socket so the next caller never reads stale data."""
    req_counter = 0
    release_first = asyncio.Event()

    async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal req_counter
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    break
                req = json.loads(raw.decode("utf-8"))
                req_counter += 1
                idx = req_counter
                req_id = req.get("req_id")
                if idx == 1:
                    # Delay first request so caller cancels mid-flight
                    await release_first.wait()
                resp: dict[str, Any] = {
                    "ok": True,
                    "headers": {"x-sap-ri": f"sig-for-{req['input']['profile_name']}"},
                }
                if req_id is not None:
                    resp["req_id"] = req_id
                writer.write((json.dumps(resp) + "\n").encode("utf-8"))
                await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    client = SignerClient(host="127.0.0.1", port=port, secret="test-sec", pool_size=1, read_timeout=5.0)
    try:
        task1 = asyncio.create_task(
            client.sign_request(profile_name="tenant_A", url="https://sv.shopee.vn/api/a")
        )
        await asyncio.sleep(0.08)
        task1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task1

        release_first.set()
        # Next request MUST open a clean socket and receive tenant_B's own response
        res_b = await client.sign_request(profile_name="tenant_B", url="https://sv.shopee.vn/api/b")
        assert res_b["headers"]["x-sap-ri"] == "sig-for-tenant_B"
    finally:
        await client.close()
        server.close()
        await server.wait_closed()


async def test_c1_signer_client_rejects_req_id_mismatch() -> None:
    async def handle_bad_server(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await reader.readline()
            if raw:
                writer.write((json.dumps({"ok": True, "req_id": "wrong-req-id"}) + "\n").encode("utf-8"))
                await writer.drain()
        finally:
            writer.close()

    server = await asyncio.start_server(handle_bad_server, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    client = SignerClient(host="127.0.0.1", port=port, secret="test-sec", pool_size=1, read_timeout=5.0)
    try:
        with pytest.raises(SignerClientError) as exc_info:
            await client.health()
        assert exc_info.value.code == "signer_desync"
        assert client._sign_pool.empty()
    finally:
        await client.close()
        server.close()
        await server.wait_closed()


async def test_c2_anti_replay_rejects_nan_and_inf_timestamps(
    async_client: AsyncClient,
    create_verified_user: Any,
) -> None:
    _, access_token, _ = await create_verified_user(email="c2-nan@test.local", plan_code="vip1")
    for bad_ts in ("NaN", "nan", "inf", "-inf", "Infinity"):
        resp = await async_client.patch(
            "/api/v3/settings",
            json={"values": {}},
            headers={
                "Authorization": f"Bearer {access_token}",
                "X-Request-Id": f"req-{uuid.uuid4().hex}",
                "X-Request-Timestamp": bad_ts,
            },
        )
        assert resp.status_code == 400, f"Expected 400 for X-Request-Timestamp={bad_ts!r}, got {resp.status_code}: {resp.text}"
        assert resp.json()["error"]["code"] == ErrorCode.REQUEST_TIMESTAMP_EXPIRED


def test_c3_tls_client_session_always_closed_on_success_and_error(monkeypatch: pytest.MonkeyPatch) -> None:
    closed_count = 0

    class _FakeResp:
        status_code = 200
        url = "https://example.com"
        content = b"ok"
        headers = {"Content-Type": "text/plain"}

    class _FakeSession:
        def __init__(self, **kwargs: Any) -> None:
            self.proxies: dict[str, str] = {}

        def execute_request(self, **kwargs: Any) -> Any:
            if kwargs.get("url") == "https://boom.example.com":
                raise RuntimeError("upstream boom")
            return _FakeResp()

        def close(self) -> None:
            nonlocal closed_count
            closed_count += 1

    fake_mod = types.SimpleNamespace(Session=_FakeSession)
    monkeypatch.setitem(sys.modules, "tls_client", fake_mod)

    res = _sync_tls_client_request(
        method="GET",
        url="https://ok.example.com",
        headers=[],
        body_bytes=None,
        proxy_url="http://1.2.3.4:8080",
        tls_profile="standard",
        follow_redirects=False,
        timeout_sec=5.0,
    )
    assert res.status_code == 200
    assert closed_count == 1

    with pytest.raises(RuntimeError, match="upstream boom"):
        _sync_tls_client_request(
            method="GET",
            url="https://boom.example.com",
            headers=[],
            body_bytes=None,
            proxy_url="http://1.2.3.4:8080",
            tls_profile="standard",
            follow_redirects=False,
            timeout_sec=5.0,
        )
    assert closed_count == 2


async def test_c3_pc_tunnel_rejects_oversized_and_invalid_base64() -> None:
    class _FakeHub:
        def __init__(self, body_b64: str) -> None:
            self.body_b64 = body_b64

        async def dispatch(self, **kwargs: Any) -> dict[str, Any]:
            return {"ok": True, "data": {"status_code": 200, "body_b64": self.body_b64}}

    egress_oversize = EgressClient(tunnel_hub=_FakeHub("A" * 5000))
    with pytest.raises(EgressInternalError) as exc1:
        await egress_oversize.request(
            egress_mode="pc_tunnel",
            user_id=uuid.uuid4(),
            method="GET",
            url="https://sv.shopee.vn/api/test",
            headers=[],
            max_response_bytes=128,
        )
    assert exc1.value.status_code == 502

    egress_bad_b64 = EgressClient(tunnel_hub=_FakeHub("!!!not-valid-base64!!!"))
    with pytest.raises(EgressInternalError) as exc2:
        await egress_bad_b64.request(
            egress_mode="pc_tunnel",
            user_id=uuid.uuid4(),
            method="GET",
            url="https://sv.shopee.vn/api/test",
            headers=[],
            max_response_bytes=1024,
        )
    assert exc2.value.status_code == 502


async def test_c4_check_pc_ip_handles_desktop_offline_without_attribute_error() -> None:
    class _OfflineHub:
        async def dispatch(self, **kwargs: Any) -> dict[str, Any]:
            raise TunnelOfflineError("App máy tính chưa kết nối.")

    egress = EgressClient(tunnel_hub=_OfflineHub())
    result = await egress.check_pc_ip(user_id=uuid.uuid4())
    assert result.ok is False
    assert result.error == ErrorCode.DESKTOP_OFFLINE


async def test_c5_hard_expired_user_campaign_schedule_all_returns_valid_response(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: Any,
) -> None:
    user, access_token, _ = await create_verified_user(email="c5-expired@test.local", plan_code="free")
    auth_headers = {"Authorization": f"Bearer {access_token}"}

    # Create a Shopee account while active, then create a campaign, then expire free plan
    async with with_tenant_tx(db_session, user.id):
        acc = ShopeeAccount(
            user_id=user.id,
            name="Shop Expired Test",
            spc_u="88001122",
            enabled=True,
        )
        db_session.add(acc)
        await db_session.flush()
        acc_id = str(acc.id)
    await db_session.commit()

    camp_resp = await async_client.post(
        "/api/v3/publishing/campaigns",
        headers=auth_headers,
        json={
            "account_id": acc_id,
            "name": "Expired Campaign",
            "daily_quota": 2,
            "start_time_hhmm": "09:00",
            "end_time_hhmm": "21:00",
            "jitter_minutes": 10,
            "enabled": True,
            "auto_schedule_today": False,
        },
    )
    assert camp_resp.status_code == 201, camp_resp.text

    # Force plan_expires_at into the past so effective_plan.hard_expired is True for free plan
    await db_session.execute(
        update(User)
        .where(User.id == user.id)
        .values(plan_expires_at=datetime.now(UTC) - timedelta(days=2))
    )
    await db_session.commit()

    sched_resp = await async_client.post("/api/v3/publishing/campaigns/schedule-all", headers=auth_headers)
    assert sched_resp.status_code == 200, sched_resp.text
    body = sched_resp.json()
    assert body["total_created"] == 0
    assert len(body["results"]) == 1
    assert body["results"][0]["created_count"] == 0
    assert body["results"][0]["account_id"] == acc_id


async def test_m3_p1_settings_hides_fallback_cookie_enc_and_avoids_409(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: Any,
) -> None:
    user, access_token, _ = await create_verified_user(email="m3-settings@test.local", plan_code="vip1")
    auth_headers = {"Authorization": f"Bearer {access_token}"}

    s0 = await async_client.get("/api/v3/settings", headers=auth_headers)
    assert s0.status_code == 200
    base_rev = s0.json()["revision"]
    assert "tiktok.fallback_cookie_enc" not in s0.json()["values"]

    # Simulate Channels router persisting tiktok.fallback_cookie_enc with high revision
    async with with_tenant_tx(db_session, user.id):
        await db_session.execute(
            pg_insert(UserSetting).values(
                user_id=user.id,
                key="tiktok.fallback_cookie_enc",
                value_json={"ciphertext_b64": "secret-blob-must-not-leak"},
                revision=base_rev + 5,
            )
        )
    await db_session.commit()

    # GET /settings must still hide internal key and keep revision unaffected
    s1 = await async_client.get("/api/v3/settings", headers=auth_headers)
    assert s1.status_code == 200
    assert "tiktok.fallback_cookie_enc" not in s1.json()["values"]
    assert s1.json()["revision"] == base_rev

    # PATCH /settings with old base_revision must succeed (no spurious 409)
    p1 = await async_client.patch(
        "/api/v3/settings",
        headers=auth_headers,
        json={"base_revision": base_rev, "values": {"ffmpeg.preset": "fast"}},
    )
    assert p1.status_code == 200, p1.text
    assert "tiktok.fallback_cookie_enc" not in p1.json()["values"]


async def test_hotfix_proxy_credentials_no_double_encoding_and_error_wrapping() -> None:
    from app.services.infra.egress_client import (
        EgressInternalError,
        _validate_and_resolve_proxy,
        normalize_proxy_input,
    )

    shorthand = normalize_proxy_input("proxy.example.com:8080:myuser:p@ss#1:abc")
    assert shorthand == "http://myuser:p%40ss%231%3Aabc@proxy.example.com:8080"

    cleaned, pinned = _validate_and_resolve_proxy(
        shorthand,
        dns_resolver=lambda _host, _port: ["93.184.216.34"],
    )
    assert cleaned == shorthand
    assert pinned == "http://myuser:p%40ss%231%3Aabc@93.184.216.34:8080"
    assert "%25" not in pinned

    # Dead/failing proxy executor must wrap into EgressInternalError(502), never raw 500
    def _boom(**_kwargs: Any) -> Any:
        raise RuntimeError("proxy refused")

    client = EgressClient(
        tunnel_hub=None,
        tls_executor=_boom,
        dns_resolver=lambda _host, _port: ["93.184.216.34"],
    )
    with pytest.raises(EgressInternalError) as exc_info:
        await client.request(
            user_id=uuid.uuid4(),
            egress_mode="proxy",
            method="GET",
            url="https://shopee.vn/api/test",
            headers=[],
            proxy_url=shorthand,
        )
    assert exc_info.value.status_code == 502


async def test_hotfix_auth_client_ip_filters_garbage_and_change_password_keeps_desktop_ws(
    async_client: AsyncClient,
    create_verified_user: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from starlette.requests import Request

    from app.api.customer.auth import _client_ip
    from app.core.config import Settings
    from app.main import app as fastapi_app

    cfg = Settings(trusted_proxy_ips="10.0.0.1")
    req = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/v3/auth/login",
            "headers": [(b"x-forwarded-for", b"198.51.100.22, not-an-ip-garbage")],
            "client": ("10.0.0.1", 12345),
        }
    )
    assert _client_ip(req, settings=cfg) == "198.51.100.22"

    # change-password must close web WS with code=4001 and NEVER disconnect Desktop Companion (4003)
    user, access_token, _ = await create_verified_user(email="hotfix-chpw@test.local", password="OldPassword123!")
    desktop_calls: list[Any] = []
    web_calls: list[tuple[Any, int, str]] = []

    class _FakeTunnelHub:
        async def disconnect_user(self, uid: Any) -> int:
            desktop_calls.append(uid)
            return 1

    class _FakeRealtimeHub:
        async def disconnect_user(self, uid: Any, *, code: int = 4003, reason: str = "") -> int:
            web_calls.append((uid, code, reason))
            return 1

        async def emit(self, *_args: Any, **_kwargs: Any) -> int:
            return 0

    monkeypatch.setattr(fastapi_app.state, "tunnel_hub", _FakeTunnelHub(), raising=False)
    monkeypatch.setattr(fastapi_app.state, "realtime_hub", _FakeRealtimeHub(), raising=False)
    monkeypatch.setattr("app.services.auth.customer_auth_service.get_tunnel_hub", lambda: fastapi_app.state.tunnel_hub)
    monkeypatch.setattr("app.services.auth.customer_auth_service.get_realtime_hub", lambda: fastapi_app.state.realtime_hub)

    resp = await async_client.post(
        "/api/v3/auth/change-password",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"current_password": "OldPassword123!", "new_password": "NewPassword456!"},
    )
    assert resp.status_code == 200, resp.text
    assert desktop_calls == [], f"change_password must not kill Desktop Companion WS: {desktop_calls}"
    assert len(web_calls) == 1 and web_calls[0][1] == 4001


def test_hotfix_arq_unquotes_password_and_corrupt_xlsx_raises_value_error() -> None:
    import io
    import zipfile

    from app.services.publishing.sheets import parse_xlsx_bytes
    from app.workers.arq_settings import parse_arq_redis_settings

    rs = parse_arq_redis_settings("redis://usr%3A1:p%40ss%231@redis-queue:6379/2")
    assert rs.username == "usr:1"
    assert rs.password == "p@ss#1"
    assert rs.database == 2

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<broken-xml")
        zf.writestr("xl/workbook.xml", "<not-closed")
    with pytest.raises(ValueError):
        parse_xlsx_bytes(buf.getvalue())
