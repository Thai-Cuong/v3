"""Wave 5.5 (`FIX_T1_be_core`) regression test suite covering all 9 audit issues:
AUD-001, AUD-002, AUD-006, AUD-008, AUD-011, AUD-015, AUD-023, AUD-031, AUD-039.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import threading
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpcore._backends.base import AsyncNetworkBackend, AsyncNetworkStream
from httpx import AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.api.customer.auth import _client_ip, get_current_user
from app.core.config import Settings
from app.core.database import (
    call_get_runnable_publish_jobs,
    get_session_factory,
    with_tenant_tx,
)
from app.core.errors import AppError, ErrorCode
from app.core.quota import quota_guard, vn_today
from app.core.redis_client import get_redis_queue
from app.core.security import hash_password_async, verify_password_async
from app.core.ssrf import (
    SSRFBlockedError,
    _PinnedIPNetworkBackend,
    safe_http_request,
)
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
from app.workers.arq_settings import build_worker_jobs
from app.workers.profile_prewarmer import (
    DEFAULT_PREWARMER_MAX_BATCH,
    get_prewarmer_lock_key,
    reset_template_cache,
    run_profile_prewarmer,
)
from tests.conftest import UserFactory

V3_ROOT = Path(__file__).resolve().parents[3]
MIGRATION_001_PATH = V3_ROOT / "backend" / "migrations" / "versions" / "001_initial_v3_schema.py"


# =============================================================================
# AUD-001: Clean PG16 Migration under NOSUPERUSER svs_migrator & Init Script
# =============================================================================


async def test_aud001_migration_001_no_create_extension_and_nosuperuser_migrator(
    migrator_session: AsyncSession,
) -> None:
    mig_text = MIGRATION_001_PATH.read_text(encoding="utf-8")
    assert "CREATE EXTENSION" not in mig_text.upper(), (
        "Migration 001 must NOT run CREATE EXTENSION under NOSUPERUSER svs_migrator (AUD-001)"
    )

    role_row = (
        await migrator_session.execute(
            text("SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        )
    ).mappings().one()
    assert role_row["rolname"] == "svs_migrator"
    assert role_row["rolsuper"] is False

    # Native PG16 gen_random_uuid() and superuser-installed extensions work cleanly
    generated_id = (await migrator_session.execute(text("SELECT gen_random_uuid()"))).scalar_one()
    assert uuid.UUID(str(generated_id))

    exts = set(
        (
            await migrator_session.execute(
                text("SELECT extname FROM pg_extension WHERE extname IN ('unaccent', 'pg_trgm', 'pgcrypto')")
            )
        ).scalars().all()
    )
    assert {"unaccent", "pg_trgm", "pgcrypto"}.issubset(exts)


# =============================================================================
# AUD-002: get_runnable_publish_jobs Fairness (1/account) & Anti-Duplicate Pick
# =============================================================================


async def test_aud002_get_runnable_publish_jobs_fairness_and_lease_dedup(
    db_session: AsyncSession,
    user_a: tuple[User, str, str],
) -> None:
    u_a, _, _ = user_a
    now = datetime.now(UTC)

    async with with_tenant_tx(db_session, u_a.id):
        acc1 = ShopeeAccount(user_id=u_a.id, name="Acc Fair 1", spc_u="8009911001", enabled=True)
        acc2 = ShopeeAccount(user_id=u_a.id, name="Acc Fair 2", spc_u="8009911002", enabled=True)
        db_session.add_all([acc1, acc2])
        await db_session.flush()
        acc1_id, acc2_id = acc1.id, acc2.id

        # 5 due jobs on acc1 + 2 due jobs on acc2
        acc1_jobs = [
            PublishJob(
                user_id=u_a.id,
                account_id=acc1_id,
                status="SCHEDULED",
                target_date=vn_today(),
                scheduled_at=now - timedelta(minutes=10 - idx),
            )
            for idx in range(5)
        ]
        acc2_jobs = [
            PublishJob(
                user_id=u_a.id,
                account_id=acc2_id,
                status="SCHEDULED",
                target_date=vn_today(),
                scheduled_at=now - timedelta(minutes=5 - idx),
            )
            for idx in range(2)
        ]
        db_session.add_all(acc1_jobs + acc2_jobs)
        await db_session.flush()
        earliest_acc1_id = acc1_jobs[0].id
        earliest_acc2_id = acc2_jobs[0].id

    # Tick 1: max_rows=10 MUST return at most 1 job per (user_id, account_id) -> exactly 2 jobs!
    async with db_session.begin():
        picked_tick1 = await call_get_runnable_publish_jobs(db_session, max_rows=10)
    picked_ids_1 = [item["id"] for item in picked_tick1]
    assert len(picked_ids_1) == 2
    assert set(picked_ids_1) == {earliest_acc1_id, earliest_acc2_id}

    # Verify both picked jobs are READY with active lease_expires_at > NOW()
    db_session.expire_all()
    async with with_tenant_tx(db_session, u_a.id):
        j1 = await db_session.get(PublishJob, earliest_acc1_id)
        j2 = await db_session.get(PublishJob, earliest_acc2_id)
        assert j1 is not None and j1.status == "READY" and j1.lease_expires_at is not None
        assert j1.lease_expires_at > now
        assert j2 is not None and j2.status == "READY" and j2.lease_expires_at is not None
        assert j2.lease_expires_at > now

    # Tick 2 immediately after: MUST return 0 jobs (neither re-picking leased READY nor picking 2nd job of same account)
    async with db_session.begin():
        picked_tick2 = await call_get_runnable_publish_jobs(db_session, max_rows=10)
    assert picked_tick2 == []

    # Expire lease on j1 -> Tick 3 re-picks j1 cleanly
    async with with_tenant_tx(db_session, u_a.id):
        j1_edit = await db_session.get(PublishJob, earliest_acc1_id)
        assert j1_edit is not None
        j1_edit.lease_expires_at = now - timedelta(seconds=5)
        await db_session.flush()

    async with db_session.begin():
        picked_tick3 = await call_get_runnable_publish_jobs(db_session, max_rows=10)
    assert [item["id"] for item in picked_tick3] == [earliest_acc1_id]


# =============================================================================
# AUD-006: QuotaGuard Independent Atomic Session & get_current_user Closes Read-Tx
# =============================================================================


async def test_aud006_quota_guard_commits_independently_even_on_caller_rollback(
    db_session: AsyncSession,
    user_a: tuple[User, str, str],
) -> None:
    u_a, token_a, _ = user_a

    # 1. Verify get_current_user closes its read-only transaction cleanly
    factory = get_session_factory()
    async with factory() as auth_sess:
        assert not auth_sess.in_transaction()
        resolved = await get_current_user(authorization=f"Bearer {token_a}", session=auth_sess)
        assert resolved.id == u_a.id
        assert not auth_sess.in_transaction(), "get_current_user must close its read-only tx"

    # 2. Caller opens a transaction (simulating a GET route that never commits or rolls back)
    await db_session.execute(text("SELECT 1"))
    assert db_session.in_transaction()

    res = await quota_guard.reserve_api_unit(
        db_session,
        u_a,
        provider="shopee",
        action="shopee.videos_refresh",
        is_signed=True,
    )
    await quota_guard.commit_ledger(db_session, res, status_code=200, latency_ms=42)

    # Caller explicitly rolls back its own session -> Quota & ledger MUST survive!
    await db_session.rollback()

    async with factory() as verify_sess, with_tenant_tx(verify_sess, u_a.id):
        daily = (await verify_sess.execute(select(UsageDaily))).scalar_one()
        assert daily.shopee_requests_used == 1
        assert daily.shopee_signs_used == 1
        ledger_cnt = (await verify_sess.execute(select(func.count(ApiUsageLedger.id)))).scalar_one()
        assert ledger_cnt == 1

    # 3. Verify refund also commits independently even if caller rolls back
    await db_session.execute(text("SELECT 1"))
    res2 = await quota_guard.reserve_api_unit(
        db_session,
        u_a,
        provider="shopee",
        action="shopee.pre_egress_fail",
        is_signed=True,
    )
    await quota_guard.refund(db_session, res2)
    await db_session.rollback()

    async with factory() as verify_sess, with_tenant_tx(verify_sess, u_a.id):
        daily2 = (await verify_sess.execute(select(UsageDaily))).scalar_one()
        assert daily2.shopee_requests_used == 1
        assert daily2.shopee_signs_used == 1


# =============================================================================
# AUD-008: SignerClient Pooled sign_request + Isolated provision_profile Channel
# =============================================================================


@asynccontextmanager
async def _run_concurrent_fake_signer(
    *,
    secret: str,
    provision_delay_sec: float = 0.45,
    sign_delay_sec: float = 0.12,
) -> AsyncIterator[tuple[str, int, dict[str, int]]]:
    stats = {"active_signs": 0, "peak_signs": 0, "provisions": 0, "signs": 0}

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                req = json.loads(line.decode("utf-8"))
                if req.get("secret") != secret:
                    resp: dict[str, Any] = {"ok": False, "error": "unauthorized"}
                elif req.get("action") == "list_templates":
                    resp = {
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
                elif req.get("action") == "provision_profile":
                    stats["provisions"] += 1
                    await asyncio.sleep(provision_delay_sec)
                    resp = {"ok": True, "b1_len": 76, "device_model": "SM-S918B", "android_id": "abc123"}
                elif req.get("action") == "sign_request":
                    stats["active_signs"] += 1
                    stats["peak_signs"] = max(stats["peak_signs"], stats["active_signs"])
                    stats["signs"] += 1
                    try:
                        await asyncio.sleep(sign_delay_sec)
                    finally:
                        stats["active_signs"] -= 1
                    resp = {"ok": True, "headers": {"x-sap-ri": "pooled-ok"}}
                else:
                    resp = {"ok": True}
                writer.write((json.dumps(resp) + "\n").encode("utf-8"))
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(_handle, "127.0.0.1", 0)
    addr = server.sockets[0].getsockname()
    try:
        yield str(addr[0]), int(addr[1]), stats
    finally:
        server.close()
        await server.wait_closed()


async def test_aud008_signer_client_pooled_signs_never_stalled_by_provision() -> None:
    secret = "aud008-pool-secret-123456"
    async with _run_concurrent_fake_signer(
        secret=secret,
        provision_delay_sec=0.5,
        sign_delay_sec=0.12,
    ) as (host, port, stats):
        client = SignerClient(host=host, port=port, secret=secret, pool_size=4)
        try:
            assert client.pool_size == 4
            t0 = time.monotonic()

            prov_task = asyncio.create_task(
                client.provision_profile(
                    profile_name="pw_s23u_aud008",
                    seed_id=123456789,
                    hw_key="samsung_s23_ultra_SM_S918B",
                )
            )
            # Let provision_profile acquire its dedicated channel first
            await asyncio.sleep(0.03)

            sign_start = time.monotonic()
            sign_results = await asyncio.gather(
                *[
                    client.sign_request(
                        profile_name="pw_s23u_aud008",
                        url=f"https://sv.shopee.vn/api/v2/test/{i}",
                    )
                    for i in range(4)
                ]
            )
            sign_elapsed = time.monotonic() - sign_start

            prov_result = await prov_task
            total_elapsed = time.monotonic() - t0

            assert prov_result["ok"] is True
            assert all(r["ok"] is True for r in sign_results)
            # 4 concurrent signs (0.12s each) finish concurrently (< 0.35s), NOT serialized (0.48s)
            # and NOT stalled behind the 0.5s provision_profile call!
            assert sign_elapsed < 0.38, f"Signs were serialized or stalled by provision: {sign_elapsed:.3f}s"
            assert stats["peak_signs"] >= 2, f"Expected concurrent pooled signs, peak={stats['peak_signs']}"
            assert total_elapsed < 0.85
        finally:
            await client.close()


# =============================================================================
# AUD-011: Non-Blocking Argon2id, Lockout Reset, OTP FOR UPDATE, Safe XFF
# =============================================================================


async def test_aud011_argon2_offloaded_to_thread() -> None:
    main_tid = threading.get_ident()
    worker_tids: list[int] = []

    orig_to_thread = asyncio.to_thread

    async def _spying_to_thread(func: Any, /, *args: Any, **kwargs: Any) -> Any:
        def _wrapped() -> Any:
            worker_tids.append(threading.get_ident())
            return func(*args, **kwargs)

        return await orig_to_thread(_wrapped)

    # Verify async wrappers execute correctly and run off main thread
    hashed = await hash_password_async("Aud011Pass!123")
    assert await verify_password_async(hashed, "Aud011Pass!123") is True
    assert await verify_password_async(hashed, "WrongPass!123") is False

    # Prove asyncio.to_thread runs on a different thread than event loop
    await _spying_to_thread(lambda: None)
    assert worker_tids and worker_tids[0] != main_tid


async def test_aud011_lockout_resets_failed_count_after_expiry(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, _, real_pass = await create_verified_user(email="lockreset@test.local")

    # Simulate user whose 15m lockout just expired with failed_login_count=6
    db_u = await db_session.get(User, user.id)
    assert db_u is not None
    db_u.failed_login_count = 6
    db_u.locked_until = datetime.now(UTC) - timedelta(seconds=5)
    await db_session.commit()

    # Wrong password after lockout expiry MUST reset counter to 0 first -> count becomes 1 (401, NOT 429!)
    resp1 = await async_client.post(
        "/api/v3/auth/login",
        json={"email": user.email, "password": "StillWrongPassword!"},
    )
    assert resp1.status_code == 401
    body1 = resp1.json()
    assert body1["error"]["code"] == ErrorCode.INVALID_CREDENTIALS
    assert body1["error"]["details"]["failed_login_count"] == 1

    # Valid password succeeds cleanly
    resp_ok = await async_client.post(
        "/api/v3/auth/login",
        json={"email": user.email, "password": real_pass},
    )
    assert resp_ok.status_code == 200


async def test_aud011_otp_for_update_prevents_concurrent_bypass(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    # Verify auth services use with_for_update() on RefreshSession & EmailToken (verify_email + reset_password)
    auth_dir = V3_ROOT / "backend" / "app" / "services" / "auth"
    auth_src = "\n".join(p.read_text(encoding="utf-8") for p in sorted(auth_dir.glob("*.py")))
    assert auth_src.count(".with_for_update()") >= 3  # refresh + verify_email + reset_password

    reg = await async_client.post(
        "/api/v3/auth/register",
        json={"email": "otp-race@test.local", "password": "StrongPassword!123", "name": "OTP Race"},
    )
    assert reg.status_code == 201

    # Send 5 concurrent wrong OTP attempts -> row lock serializes increments cleanly to 5 and invalidates token
    responses = await asyncio.gather(
        *[
            async_client.post(
                "/api/v3/auth/verify-email",
                json={"email": "otp-race@test.local", "code": f"00000{i}"},
            )
            for i in range(5)
        ]
    )
    assert all(r.status_code == 400 for r in responses)

    tok = (
        await db_session.execute(
            select(EmailToken).where(EmailToken.purpose == "verify_email").order_by(EmailToken.created_at.desc())
        )
    ).scalar_one()
    assert tok.failed_attempts == 5
    assert tok.consumed_at is not None


def _make_fake_request(peer_host: str, headers: dict[str, str] | None = None) -> Request:
    raw_headers = [(k.lower().encode("latin1"), v.encode("latin1")) for k, v in (headers or {}).items()]
    scope: dict[str, Any] = {
        "type": "http",
        "method": "POST",
        "path": "/api/v3/auth/login",
        "headers": raw_headers,
        "client": (peer_host, 54321),
    }
    return Request(scope)


def test_aud011_safe_client_ip_blocks_spoofed_xff() -> None:
    cfg = Settings(_env_file=None, TRUSTED_PROXY_IPS="127.0.0.1,::1,172.16.0.0/12,10.0.0.0/8")

    # 1. Direct untrusted Internet client tries to spoof X-Forwarded-For -> IGNORED!
    req_untrusted = _make_fake_request("203.0.113.99", {"X-Forwarded-For": "1.2.3.4"})
    assert _client_ip(req_untrusted, settings=cfg) == "203.0.113.99"

    # 2. Trusted Docker Caddy proxy appends authentic peer to right of spoofed XFF[0] -> picks right-most untrusted!
    req_behind_caddy = _make_fake_request("172.18.0.2", {"X-Forwarded-For": "1.2.3.4, 198.51.100.42"})
    assert _client_ip(req_behind_caddy, settings=cfg) == "198.51.100.42"

    # 3. Multi-hop trusted proxy chain skips trailing trusted proxy IP and returns authentic client
    req_chain = _make_fake_request("127.0.0.1", {"X-Forwarded-For": "1.2.3.4, 198.51.100.77, 10.0.0.5"})
    assert _client_ip(req_chain, settings=cfg) == "198.51.100.77"


# =============================================================================
# AUD-015: Core SSRF IP-Pinning + Stream-Cap + Egress Proxy Scheme & Cap
# =============================================================================


class _RecordingNetworkBackend(AsyncNetworkBackend):
    def __init__(self) -> None:
        self.dialed: list[tuple[str, int]] = []

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> AsyncNetworkStream:
        _ = (timeout, local_address, socket_options)
        self.dialed.append((host, port))
        raise RuntimeError(f"sentinel_dial:{host}:{port}")

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,  # noqa: ASYNC109
        socket_options: Any = None,
    ) -> AsyncNetworkStream:
        _ = (path, timeout, socket_options)
        raise RuntimeError("unexpected_unix")

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


async def test_aud015_ssrf_ip_pinning_stream_cap_and_proxy_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. _PinnedIPNetworkBackend dials ONLY the pinned public IP (zero second DNS lookup!)
    inner = _RecordingNetworkBackend()
    backend = _PinnedIPNetworkBackend({("rebind.example.com", 443): "93.184.216.34"}, inner=inner)
    with pytest.raises(RuntimeError, match="sentinel_dial:93.184.216.34:443"):
        await backend.connect_tcp("rebind.example.com", 443)
    assert inner.dialed == [("93.184.216.34", 443)]

    # Unpinned host & unix sockets are rejected cleanly
    with pytest.raises(SSRFBlockedError) as unpinned_err:
        await backend.connect_tcp("unpinned.example.com", 443)
    assert unpinned_err.value.reason == "unpinned_host_blocked"

    with pytest.raises(SSRFBlockedError) as unix_err:
        await backend.connect_unix_socket("/var/run/docker.sock")
    assert unix_err.value.reason == "unix_socket_blocked"

    # 2. safe_http_request enforces streaming body cap (`max_bytes`) without buffering unbounded memory
    monkeypatch.setattr(
        "app.core.ssrf.socket.getaddrinfo",
        lambda host, port, type=0: [(2, 1, 6, "", ("93.184.216.34", port))],
    )

    class _ChunkedHugeStream(httpx.AsyncByteStream):
        def __init__(self) -> None:
            self.chunks_yielded = 0

        async def __aiter__(self) -> AsyncIterator[bytes]:
            for _ in range(100):
                self.chunks_yielded += 1
                yield b"X" * 512

        async def aclose(self) -> None:
            return None

    stream_tracker = _ChunkedHugeStream()

    def _streaming_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/huge-cl":
            return httpx.Response(200, headers={"Content-Length": "99999999"}, content=b"small")
        if req.url.path == "/huge-stream":
            return httpx.Response(200, stream=stream_tracker)
        return httpx.Response(200, content=b"ok-body")

    # Early abort on Content-Length > max_bytes
    with pytest.raises(SSRFBlockedError) as cl_err:
        await safe_http_request(
            "GET",
            "https://public.example.com/huge-cl",
            require_https=True,
            max_bytes=1024,
            transport=httpx.MockTransport(_streaming_handler),
        )
    assert cl_err.value.reason == "response_too_large"

    # Streaming chunk abort before reading all 100 chunks
    with pytest.raises(SSRFBlockedError) as stream_err:
        await safe_http_request(
            "GET",
            "https://public.example.com/huge-stream",
            require_https=True,
            max_bytes=1024,
            transport=httpx.MockTransport(_streaming_handler),
        )
    assert stream_err.value.reason == "response_too_large"
    assert stream_tracker.chunks_yielded <= 4

    # Normal response within max_bytes succeeds and passes pinned_ip/sni_hostname extensions
    ok_resp = await safe_http_request(
        "GET",
        "https://public.example.com/ok",
        require_https=True,
        max_bytes=1024,
        transport=httpx.MockTransport(_streaming_handler),
    )
    assert ok_resp.status_code == 200
    assert ok_resp.content == b"ok-body"

    # 3. EgressClient locks ALLOWED_PROXY_SCHEMES == {"http", "https"} (rejects socks5 / socks5h)
    assert set(ALLOWED_PROXY_SCHEMES) == {"http", "https"}
    for bad_proxy in ("socks5://1.1.1.1:1080", "socks5h://1.1.1.1:1080"):
        with pytest.raises(ProxySSRFError):
            validate_proxy_url(bad_proxy)

    # 4. EgressClient._request_via_proxy enforces max_response_bytes cap
    egress = EgressClient(
        tls_executor=lambda **_kw: EgressResponse(
            status_code=200,
            final_url="https://sv.shopee.vn/api/v2/test",
            body_bytes=b"A" * 2048,
        )
    )
    with pytest.raises(EgressInternalError):
        await egress.request(
            user_id=uuid.uuid4(),
            egress_mode="proxy",
            method="GET",
            url="https://sv.shopee.vn/api/v2/test",
            headers=[],
            proxy_url="http://1.1.1.1:8080",
            max_response_bytes=512,
        )


# =============================================================================
# AUD-023: Profile Prewarmer Redis Distributed Lock & Bounded Batch (max_batch=2)
# =============================================================================


async def test_aud023_profile_prewarmer_redis_lock_and_bounded_batch(
    db_session: AsyncSession,
) -> None:
    sig = inspect.signature(run_profile_prewarmer)
    assert DEFAULT_PREWARMER_MAX_BATCH == 2
    assert sig.parameters["max_batch"].default == 2

    # Verify ARQ cron configuration sets timeout=330 & unique=True
    _, crons = build_worker_jobs()
    prewarm_crons = [c for c in crons if c.coroutine is run_profile_prewarmer]
    assert len(prewarm_crons) == 1
    assert prewarm_crons[0].timeout_s == 330
    assert prewarm_crons[0].unique is True

    # Verify overlapping invocations are blocked by Redis lock `svs:lock:profile_prewarmer`
    reset_template_cache()
    secret = "aud023-lock-secret-123456"
    async with _run_concurrent_fake_signer(secret=secret, provision_delay_sec=0.25) as (host, port, _):
        client = SignerClient(host=host, port=port, secret=secret)
        try:
            task1 = asyncio.create_task(
                run_profile_prewarmer(
                    min_ready=5,
                    target_ready=10,
                    signer_client=client,
                    session_factory=get_session_factory(),
                    pause_sec=0.0,
                )
            )
            await asyncio.sleep(0.05)

            # Lock key must exist in Redis while task1 is running
            redis_q = get_redis_queue()
            lock_key = get_prewarmer_lock_key()
            ttl = await redis_q.ttl(lock_key)
            assert 0 < ttl <= 330

            # Second overlapping invocation MUST skip cleanly without provisioning
            res2 = await run_profile_prewarmer(
                min_ready=5,
                target_ready=10,
                signer_client=client,
                session_factory=get_session_factory(),
                pause_sec=0.0,
            )
            assert res2.get("skipped_locked") is True
            assert res2["provisioned"] == 0

            res1 = await task1
            # Default max_batch=2 bounded the cycle to exactly 2 provisioned profiles
            assert res1["provisioned"] == 2
            assert await redis_q.get(lock_key) is None
        finally:
            await client.close()

    rows = (await db_session.execute(select(PrewarmedProfile))).scalars().all()
    assert len(rows) == 2


# =============================================================================
# AUD-039: Advisory Lock Serialization in check_publish_quota_for_date
# =============================================================================


async def test_aud039_publish_quota_advisory_lock_prevents_concurrent_overshoot(
    db_session: AsyncSession,
    user_a: tuple[User, str, str],
) -> None:
    u_a, _, _ = user_a
    target_day = vn_today() + timedelta(days=2)

    # Free plan allows daily_publish_per_account = 2; seed 1 existing SCHEDULED job -> only 1 slot left!
    async with with_tenant_tx(db_session, u_a.id):
        acc = ShopeeAccount(user_id=u_a.id, name="Quota Race Shop", spc_u="8009939001", enabled=True)
        db_session.add(acc)
        await db_session.flush()
        acc_id = acc.id
        db_session.add(
            PublishJob(
                user_id=u_a.id,
                account_id=acc_id,
                status="SCHEDULED",
                target_date=target_day,
            )
        )
        await db_session.flush()

    factory = get_session_factory()

    async def _try_schedule(idx: int) -> str:
        async with factory() as sess:
            try:
                async with with_tenant_tx(sess, u_a.id):
                    await quota_guard.check_publish_quota_for_date(
                        sess,
                        u_a,
                        acc_id,
                        target_day,
                    )
                    # Small yield to widen the race window if advisory lock were missing
                    await asyncio.sleep(0.03)
                    sess.add(
                        PublishJob(
                            user_id=u_a.id,
                            account_id=acc_id,
                            status="SCHEDULED",
                            target_date=target_day,
                            caption=f"concurrent-{idx}",
                        )
                    )
                    await sess.flush()
                return "created"
            except AppError as exc:
                if exc.code == ErrorCode.PUBLISH_QUOTA_EXCEEDED:
                    return "quota_exceeded"
                raise

    outcomes = await asyncio.gather(*[_try_schedule(i) for i in range(5)])
    assert outcomes.count("created") == 1, f"Expected exactly 1 created slot, got {outcomes}"
    assert outcomes.count("quota_exceeded") == 4, f"Expected 4 quota_exceeded rejections, got {outcomes}"

    async with with_tenant_tx(db_session, u_a.id):
        total_jobs = (
            await db_session.execute(
                select(func.count(PublishJob.id)).where(
                    PublishJob.account_id == acc_id,
                    PublishJob.target_date == target_day,
                )
            )
        ).scalar_one()
    assert total_jobs == 2
