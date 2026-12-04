"""Independent R1 Acceptance Test Suite for Wave 5.5 `FIX_T2_be_domain`.

Verifies 100% of assigned P0/P1 audit issues (`AUD-007, 009, 010, 012, 013, 014, 015, 016, 018, 033, 038, 039`)
against `MASTER_AUDIT_ISSUES.md` and `01_input_contract.md`:
  - 100% parameterized via environment variables (`conftest.py`) for seamless R2 integration execution.
  - 100% mocked external HTTP/TCP/Tunnel boundaries (zero live Shopee/TikTok traffic).
  - Real PostgreSQL 16 (`svs_migrator` + `svs_app` `NOBYPASSRLS`) and real Dual Redis.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from httpx import AsyncClient
from openpyxl import load_workbook
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.customer.accounts_crud import get_egress_dep, get_gateway_dep
from app.core.database import get_session_factory, with_tenant_tx
from app.core.errors import AppError
from app.core.quota import vn_today
from app.core.security import decrypt_secret, encrypt_secret
from app.main import app
from app.models.matching import MatchAudit, ProductMatch, ShopeeProduct
from app.models.publishing import PublishJob, PublishJobTransition, UserSetting
from app.models.quota import UsageDaily, UsageDailyAccount
from app.models.shopee import PrewarmedProfile, ShopeeAccount
from app.models.studio import MediaAsset
from app.models.tiktok import TiktokProduct, TiktokVideo
from app.services.infra.egress_client import EgressClient, EgressResponse
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.tunnel_hub import TunnelHub
from app.services.matching.search_engine import MatchCandidate, MatcherEngine, _normalize_price_vnd
from app.services.publishing.executor import VOD_BIZ_ID, PublishExecutor, get_wangsu_iv
from app.services.shopee.gateway_timeline import ShopeeGateway
from app.services.shopee.headers import TlsProfile
from app.workers.scheduler import execute_publish_job, run_publish_scheduler_tick
from tests.conftest import UserFactory


def _encrypt_vod_aes_token(plaintext: str) -> str:
    raw = plaintext.encode("utf-8")
    pad = 16 - (len(raw) % 16)
    padded = raw + bytes([pad] * pad)
    enc = Cipher(algorithms.AES(f"shopee_vod_{VOD_BIZ_ID:05d}".encode()), modes.CBC(get_wangsu_iv())).encryptor()
    return base64.b64encode(enc.update(padded) + enc.finalize()).decode("ascii")


def _build_jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(180, 70, 50)).save(buf, format="JPEG")
    return buf.getvalue()


class _R1DomainSigner:
    """Mock Qiling 8-header signer recording all `sign_request` and `provision_profile` calls."""

    def __init__(self) -> None:
        self.sign_calls: list[dict[str, str]] = []
        self.provision_calls: list[dict[str, str]] = []

    async def sign_request(self, *, profile_name: str, url: str, body_b64: str = "") -> dict[str, Any]:
        self.sign_calls.append({"profile_name": profile_name, "url": url, "body_b64": body_b64})
        return {
            "ok": True,
            "headers": {
                "x-sap-ri": "0123456789abcdef0123456789abcdef",
                "af-ac-enc-dat": "r1_dom_qiling_dat",
                "af-ac-enc-sz-token": "r1_dom_sz_tok",
                "sfid": "r1_dom_sfid_tok",
                "aa11bb22": "dyn1",
                "cc33dd44": "dyn2",
                "ee55ff66": "dyn3",
                "77889900": "dyn4",
            },
            "device_id": "95352996d50ca3be",
            "device_model": "SM-S908U1",
            "sdk": "34",
        }

    async def provision_profile(
        self,
        *,
        profile_name: str,
        seed_id: int | str,
        hw_key: str = "auto",
        spc_f: str = "",
    ) -> dict[str, Any]:
        _ = (hw_key, spc_f)
        self.provision_calls.append({"profile_name": profile_name, "seed_id": str(seed_id)})
        return {
            "ok": True,
            "profile_name": profile_name,
            "b1_len": 76,
            "device_model": "SM-S918B",
            "android_id": "a1b2c3d4e5f60718",
        }


class _R1DomainTunnelHub(TunnelHub):
    def __init__(self) -> None:
        super().__init__()
        self.online_pairs: set[tuple[str, str]] = set()
        self.dispatches: list[dict[str, Any]] = []
        self.cdn_cover_url: str = "https://down-vn.img.susercontent.com/file/r1_cdn_cover_ok"
        self.frame_b64: str = base64.b64encode(_build_jpeg_bytes()).decode("ascii")
        self.upload_delay_sec: float = 0.0

    def is_online(self, user_id: str | uuid.UUID, machine_id: str | None = None) -> bool:
        uid = str(user_id)
        if machine_id is not None:
            return (uid, machine_id) in self.online_pairs
        return any(u == uid for u, _ in self.online_pairs)

    async def dispatch(
        self,
        *,
        user_id: str | uuid.UUID,
        action: str,
        payload: dict[str, Any] | None = None,
        target_machine_id: str | None = None,
        timeout_sec: float | None = None,
        message_id: str | None = None,
    ) -> dict[str, Any]:
        _ = (timeout_sec, message_id)
        self.dispatches.append(
            {
                "user_id": str(user_id),
                "action": action,
                "target_machine_id": target_machine_id,
                "payload": dict(payload or {}),
            }
        )
        if action == "upload_cdn":
            if self.upload_delay_sec > 0:
                await asyncio.sleep(self.upload_delay_sec)
            return {
                "ok": True,
                "cover_url": self.cdn_cover_url,
                "width": 1080,
                "height": 1920,
                "size": 1_500_000,
                "duration_ms": 15_000,
                "video_url": "https://mms.vod.susercontent.com/api/v4/11110105/mms/r1_dom.mp4",
            }
        if action == "extract_frame":
            return {"ok": True, "image_b64": self.frame_b64}
        return {"ok": True}


class _R1DomainEgress(EgressClient):
    def __init__(self) -> None:
        super().__init__(dns_resolver=lambda _h, _p: ["203.113.148.55"])
        self.calls: list[dict[str, Any]] = []
        self.cover_fallback_empty: bool = False
        self.post_create_timeout: bool = False
        self.mcn_payload: dict[str, Any] = {"data": {"mcnKOLReplyToMCNRequest": {"isSuccess": True}}}
        self.account_info_expired: bool = False

    async def request(
        self,
        *,
        user_id: uuid.UUID,
        egress_mode: Any,
        method: str,
        url: str,
        headers: Sequence[tuple[str, str]],
        body_bytes: bytes | None = None,
        tls_profile: TlsProfile = "okhttp4_h1",
        proxy_url: str | None = None,
        target_machine_id: str | None = None,
        follow_redirects: bool = False,
        timeout_sec: float = 25.0,
        max_response_bytes: int = 8 * 1024 * 1024,
    ) -> EgressResponse:
        _ = (user_id, egress_mode, proxy_url, target_machine_id, follow_redirects, timeout_sec, max_response_bytes)
        hdr_map = {k.lower(): v for k, v in headers}
        self.calls.append(
            {
                "method": method,
                "url": url,
                "tls_profile": tls_profile,
                "headers": hdr_map,
                "body_bytes": body_bytes or b"",
            }
        )

        def _json_resp(obj: dict[str, Any], status: int = 200) -> EgressResponse:
            return EgressResponse(
                status_code=status,
                final_url=url,
                headers={"content-type": ["application/json"]},
                body_bytes=json.dumps(obj).encode("utf-8"),
                elapsed_ms=12,
            )

        if "/api/v4/account/basic/get_account_info" in url:
            if self.account_info_expired:
                return _json_resp({"error": 19, "error_msg": "not_login"}, status=200)
            return _json_resp({"error": 0, "data": {"userid": 77009911, "username": "shop_r1_dom"}})

        if "/api/v3/gql/" in url:
            return _json_resp(self.mcn_payload)

        if "/api/v1/affiliate/item/list" in url:
            req_data = json.loads((body_bytes or b"{}").decode("utf-8"))
            out_items = [
                {
                    "item": {
                        "item_id": int(entry["item_id"]),
                        "shop_id": int(entry["shop_id"]),
                        "name": f"SP {entry['item_id']}",
                        "price": 19900000000,
                        "currency": "VND",
                    },
                    "affiliate": {"comm_rate": 13500},
                }
                for entry in (req_data.get("shop_item_ids") or [])
            ]
            return _json_resp({"code": 0, "msg": "", "data": {"items": out_items}})

        if url.endswith("/api/v2/biz/text/precheck"):
            return _json_resp({"code": 0, "msg": "Success", "data": {}})
        if url.endswith("/api/v2/post/content_check"):
            return _json_resp({"code": 0, "msg": "Success", "data": []})
        if url.endswith("/api/v2/biz/post/precheck"):
            return _json_resp({"code": 0, "msg": "Success", "data": {"can_post": True, "extra_context": "ctx_r1"}})
        if url.endswith("/uploadapi/api/v1/vod/preupload"):
            return _json_resp(
                {
                    "code": 0,
                    "data": {
                        "vid": "vn-11110124-r1domvid",
                        "services": [
                            {
                                "serviceid": "shopeeuss",
                                "access_key": _encrypt_vod_aes_token("AKIA_R1_DOM"),
                                "secret_key": "SEC_R1_DOM",
                                "bucket": "mms",
                                "uploaddomain": "https://up-sp-vn.vod.susercontent.com",
                                "slicesize": 1048576,
                                "urlformat": "https://down-sp-vn.vod.susercontent.com/api/v4/11110124/mms/{vid}.{extend}",
                            }
                        ],
                    },
                }
            )
        if url.endswith("/uploadapi/api/v1/vod/reportupload"):
            return _json_resp({"code": 0, "msg": "ok"})
        if url.endswith("/api/v2/biz/file/image"):
            if self.cover_fallback_empty:
                return _json_resp({"code": 0, "msg": "Success", "data": []})
            return _json_resp(
                {
                    "code": 0,
                    "msg": "Success",
                    "data": [{"file_id": "r1_fb_img", "url": "https://down-vn.img.susercontent.com/file/r1_fb_img"}],
                }
            )
        if url.endswith("/api/v2/biz/post/create"):
            if self.post_create_timeout:
                raise httpx.ReadTimeout("Simulated post/create socket timeout after PUBLISH_SENT")
            return _json_resp({"code": 0, "msg": "Success", "data": {"post_id": "POST_R1_DOM_OK"}})

        return _json_resp({})


async def _seed_dom_account(
    db_session: AsyncSession,
    user_id: uuid.UUID,
    *,
    name: str = "R1 Dom Shop",
    spc_u: str = "8811002201",
    daily_quota: int | None = None,
    can_attach_cart: bool = True,
    no_cart_policy: str = "block",
    proxy_url: str | None = None,
) -> ShopeeAccount:
    ck = f"SPC_U={spc_u}; SPC_ST=st_r1; SPC_F=f_r1"
    async with with_tenant_tx(db_session, user_id):
        acc = ShopeeAccount(
            user_id=user_id,
            name=name,
            spc_u=spc_u,
            cookie_raw_enc=encrypt_secret(ck),
            cookie_whitelist_enc=encrypt_secret(ck),
            has_spc_st=True,
            cookie_status="LIVE",
            egress_mode="proxy" if proxy_url else "pc_tunnel",
            proxy_url_enc=encrypt_secret(proxy_url) if proxy_url else None,
            device_profile_name=f"pw_s23u_{uuid.uuid4().hex[:6]}",
            device_model="SM-S908U1",
            device_android_id="95352996d50ca3be",
            daily_quota=daily_quota,
            no_cart_policy=no_cart_policy,
            permissions_json={"can_post_video": True, "can_attach_cart": can_attach_cart},
            enabled=True,
        )
        db_session.add(acc)
        await db_session.flush()
        await db_session.refresh(acc)
    await db_session.commit()
    return acc


# =============================================================================
# AUD-007 (P0): ARQ Fan-Out Scheduling + Concurrent Multi-Worker Atomic CAS Claim
# =============================================================================


async def test_r1_aud007_arq_fanout_dedup_and_concurrent_worker_cas_claim_race(
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, _, _ = await create_verified_user(email="r1_aud007@test.local", plan_code="vip2")
    acc = await _seed_dom_account(db_session, user.id, spc_u="88007001")

    async with with_tenant_tx(db_session, user.id):
        job = PublishJob(
            user_id=user.id,
            account_id=acc.id,
            local_asset_id="asset_r1_007",
            caption="CAS race test",
            shopee_products_json=[],
            status="SCHEDULED",
            checkpoint="QUEUED",
            target_date=vn_today(),
            scheduled_at=datetime.now(UTC) - timedelta(minutes=3),
        )
        db_session.add(job)
        db_session.add(
            MediaAsset(user_id=user.id, asset_id="asset_r1_007", kind="SOURCE", device_machine_id="pc-007", byte_size=2048)
        )
        await db_session.flush()
        job_id = job.id
    await db_session.commit()

    # 1. Verify ARQ fan-out enqueues `pub:{job_id}` with 0 inline execution, and deduplicates if already queued
    queued_ids: set[str] = set()
    enqueued_records: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    class _DeduplicatingArqPool:
        async def enqueue_job(self, *args: Any, **kwargs: Any) -> str | None:
            jid = str(kwargs.get("_job_id") or "")
            enqueued_records.append((args, kwargs))
            if jid in queued_ids:
                return None
            queued_ids.add(jid)
            return jid

    pool = _DeduplicatingArqPool()
    tick1 = await run_publish_scheduler_tick(
        {"redis": pool, "session_factory": get_session_factory()},
        max_rows=10,
    )
    assert tick1["picked"] == 1
    assert tick1["enqueued"] == 1
    assert tick1["executed"] == 0
    assert enqueued_records[0][0] == ("execute_publish_job", str(job_id), str(user.id))
    assert enqueued_records[0][1]["_job_id"] == f"pub:{job_id}:a0"

    # 2. Race 3 concurrent ARQ workers executing `execute_publish_job` on the EXACT same READY job_id!
    egress = _R1DomainEgress()
    signer = _R1DomainSigner()
    tunnel = _R1DomainTunnelHub()
    tunnel.online_pairs.add((str(user.id), "pc-007"))
    tunnel.upload_delay_sec = 0.08  # Keep winner in RUNNING while rival workers race CAS

    class _SilentWorkerExecutor(PublishExecutor):
        async def _emit_progress(self, *args: Any, **kwargs: Any) -> None:
            _ = (args, kwargs)

    worker_exec = _SilentWorkerExecutor(
        execution_mode="api",
        gateway=ShopeeGateway(egress_client=egress, signer_client=signer),
        tunnel_hub=tunnel,
        realtime_hub=RealtimeHub(),
        vod_settle_delay_sec=0.0,
    )
    ctx = {"session_factory": get_session_factory(), "publish_executor": worker_exec}

    worker_results = await asyncio.gather(
        execute_publish_job(ctx, str(job_id), str(user.id)),
        execute_publish_job(ctx, str(job_id), str(user.id)),
        execute_publish_job(ctx, str(job_id), str(user.id)),
        return_exceptions=True,
    )

    winners = [r for r in worker_results if isinstance(r, dict) and r.get("ok") is True and r.get("status") == "PUBLISHED"]
    blocked_rivals = [
        r
        for r in worker_results
        if (isinstance(r, dict) and r.get("ok") is False and r.get("error_code") == "ALREADY_CLAIMED")
        or (isinstance(r, AppError) and r.status_code == 409)
    ]
    assert len(winners) == 1, f"Expected exactly 1 CAS winner, got {worker_results}"
    assert len(blocked_rivals) == 2, f"Expected 2 blocked rival workers, got {worker_results}"
    post_creates = [c for c in egress.calls if c["url"].endswith("/api/v2/biz/post/create")]
    assert len(post_creates) == 1, f"biz/post/create MUST execute once across racing workers, got {len(post_creates)}"


# =============================================================================
# AUD-009 (P1): CANCELLED 409, Re-Execute vn_today() Quota & Quick-Run Override/SCHEDULED
# =============================================================================


async def test_r1_aud009_http_cancelled_409_stale_date_today_quota_and_quickrun_scheduled_fanout(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, token, _ = await create_verified_user(email="r1_aud009@test.local", plan_code="vip1")
    hdr = {"Authorization": f"Bearer {token}"}
    acc = await _seed_dom_account(db_session, user.id, spc_u="88009001", daily_quota=1)
    acc_uuid = acc.id

    yesterday = vn_today() - timedelta(days=1)
    async with with_tenant_tx(db_session, user.id):
        j_cancel = PublishJob(
            user_id=user.id,
            account_id=acc.id,
            local_asset_id="asset_r1_009",
            caption="Cancelled job",
            status="CANCELLED",
            target_date=yesterday,
        )
        j_stale_fail = PublishJob(
            user_id=user.id,
            account_id=acc.id,
            local_asset_id="asset_r1_009",
            caption="Yesterday failed job",
            status="FAILED",
            target_date=yesterday,
        )
        db_session.add_all([j_cancel, j_stale_fail])
        db_session.add(
            MediaAsset(user_id=user.id, asset_id="asset_r1_009", kind="SOURCE", device_machine_id="pc-009", byte_size=512)
        )
        db_session.add(
            TiktokVideo(
                user_id=user.id,
                video_id="7490009001122334455",
                description="Quick run source",
                local_status="DOWNLOADED",
                mix_status="UNMIXED",
                asset_id="asset_r1_009",
            )
        )
        # Exhaust today's quota (1/1)
        db_session.add(UsageDailyAccount(user_id=user.id, account_id=acc.id, usage_date=vn_today(), publish_count=1))
        await db_session.flush()
        cancel_id = str(j_cancel.id)
        stale_fail_id = str(j_stale_fail.id)
        stale_fail_uuid = j_stale_fail.id
    await db_session.commit()

    egress = _R1DomainEgress()
    tunnel = _R1DomainTunnelHub()
    tunnel.online_pairs.add((str(user.id), "pc-009"))
    app.state.publish_executor = PublishExecutor(
        execution_mode="api",
        gateway=ShopeeGateway(egress_client=egress, signer_client=_R1DomainSigner()),
        tunnel_hub=tunnel,
        realtime_hub=RealtimeHub(),
        vod_settle_delay_sec=0.0,
    )
    try:
        # 1. Executing CANCELLED job via HTTP -> 409 CONFLICT
        r_cancel = await async_client.post(f"/api/v3/publishing/jobs/{cancel_id}/execute", headers=hdr)
        assert r_cancel.status_code == 409

        # 2. Executing yesterday's FAILED job when today is 1/1 -> blocked by vn_today() PUBLISH_QUOTA_EXCEEDED!
        r_stale_blocked = await async_client.post(f"/api/v3/publishing/jobs/{stale_fail_id}/execute", headers=hdr)
        assert r_stale_blocked.status_code == 200
        assert r_stale_blocked.json()["ok"] is False
        assert r_stale_blocked.json()["job"]["error_code"] == "PUBLISH_QUOTA_EXCEEDED"

        # 3. Quick-run also enforces account.daily_quota=1 BEFORE job creation -> 429
        r_qr_429 = await async_client.post(
            "/api/v3/pipeline/quick-run",
            headers=hdr,
            json={"video_id": "7490009001122334455", "account_id": str(acc.id)},
        )
        assert r_qr_429.status_code == 429

        # 4. Raise daily_quota=3 -> re-executing yesterday's FAILED job updates target_date=vn_today() & charges today!
        async with with_tenant_tx(db_session, user.id):
            acc_db = await db_session.get(ShopeeAccount, acc.id)
            assert acc_db is not None
            acc_db.daily_quota = 3
        await db_session.commit()

        r_stale_ok = await async_client.post(f"/api/v3/publishing/jobs/{stale_fail_id}/execute", headers=hdr)
        assert r_stale_ok.status_code == 200 and r_stale_ok.json()["ok"] is True

        db_session.expire_all()
        async with with_tenant_tx(db_session, user.id):
            j_reloaded = await db_session.get(PublishJob, stale_fail_uuid)
            assert j_reloaded is not None and j_reloaded.target_date == vn_today()
            uda_today = (
                await db_session.execute(
                    select(UsageDailyAccount).where(
                        UsageDailyAccount.account_id == acc_uuid,
                        UsageDailyAccount.usage_date == vn_today(),
                    )
                )
            ).scalar_one()
            assert uda_today.publish_count == 2

        # 5. Quick-run without scheduled_at creates status="SCHEDULED" (never orphan QUEUED), transition, & ARQ enqueue
        qr_enqueued: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

        class _QrArqSpy:
            async def enqueue_job(self, *args: Any, **kwargs: Any) -> str:
                qr_enqueued.append((args, kwargs))
                return "ok"

        app.state.arq_pool = _QrArqSpy()
        try:
            r_qr_ok = await async_client.post(
                "/api/v3/pipeline/quick-run",
                headers=hdr,
                json={"video_id": "7490009001122334455", "account_id": str(acc_uuid)},
            )
            assert r_qr_ok.status_code == 200, r_qr_ok.text
            created_pjob_id = uuid.UUID(r_qr_ok.json()["publish_job_id"])
        finally:
            app.state.arq_pool = None

        async with with_tenant_tx(db_session, user.id):
            qr_job = await db_session.get(PublishJob, created_pjob_id)
            assert qr_job is not None
            assert qr_job.status == "SCHEDULED"
            assert qr_job.scheduled_at is not None
            qr_tr = (
                await db_session.execute(
                    select(PublishJobTransition).where(PublishJobTransition.job_id == created_pjob_id)
                )
            ).scalars().all()
            assert len(qr_tr) == 1 and qr_tr[0].to_status == "SCHEDULED"
        assert len(qr_enqueued) == 1
        assert qr_enqueued[0][1]["_job_id"] == f"pub:{created_pjob_id}:a0"
    finally:
        app.state.publish_executor = None


# =============================================================================
# AUD-010 (P1): Shopee 4-Header Wire Alignment (commission/01 SIGNED + cover UNSIGNED)
# =============================================================================


async def test_r1_aud010_http_commission_refresh_signed_8headers_and_cover_fallback_unsigned(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, token, _ = await create_verified_user(email="r1_aud010@test.local", plan_code="vip2")
    hdr = {"Authorization": f"Bearer {token}"}
    acc = await _seed_dom_account(db_session, user.id, spc_u="88010001")
    # Wave 8 Pillar 1: refresh-commissions requires (shop_id, item_id) to exist in user's shopee_products
    async with with_tenant_tx(db_session, user.id):
        db_session.add(
            ShopeeProduct(
                user_id=user.id,
                external_id="900719925474099322_900719925474099311",
                item_id="900719925474099311",
                shop_id="900719925474099322",
                title="AUD-010 Commission Item",
                price_vnd=150000,
                comm_rate=Decimal("0.0500"),
                image_url="",
                images_json=[],
            )
        )
        await db_session.flush()
    await db_session.commit()

    egress = _R1DomainEgress()
    signer = _R1DomainSigner()
    gw = ShopeeGateway(egress_client=egress, signer_client=signer)
    app.state.matcher_engine = MatcherEngine(gateway=gw)
    try:
        r_comm = await async_client.post(
            "/api/v3/matching/refresh-commissions",
            headers=hdr,
            json={"items": [{"item_id": "900719925474099311", "shop_id": "900719925474099322"}]},
        )
        assert r_comm.status_code == 200
        assert r_comm.json()["updated_count"] == 1
        assert len(signer.sign_calls) == 1

        aff_call = next(c for c in egress.calls if "/api/v1/affiliate/item/list" in c["url"])
        for req_hdr in (
            "x-sap-ri",
            "af-ac-enc-dat",
            "af-ac-enc-sz-token",
            "sfid",
            "aa11bb22",
            "cc33dd44",
            "ee55ff66",
            "77889900",
        ):
            assert req_hdr in aff_call["headers"], f"Missing Qiling header {req_hdr} on commission/01"
    finally:
        app.state.matcher_engine = None

    # Cover fallback (`/api/v2/biz/file/image`) MUST use UNSIGNED_MOBILE (0 Qiling sign!)
    tunnel = _R1DomainTunnelHub()
    tunnel.online_pairs.add((str(user.id), "pc-010"))
    tunnel.cdn_cover_url = ""
    async with with_tenant_tx(db_session, user.id):
        job = PublishJob(
            user_id=user.id,
            account_id=acc.id,
            local_asset_id="asset_r1_010",
            caption="Cover unsigned test",
            status="SCHEDULED",
            target_date=vn_today(),
        )
        db_session.add(job)
        db_session.add(MediaAsset(user_id=user.id, asset_id="asset_r1_010", kind="SOURCE", device_machine_id="pc-010"))
        await db_session.flush()
        jid = job.id
    await db_session.commit()

    exec_010 = PublishExecutor(
        execution_mode="api",
        gateway=gw,
        tunnel_hub=tunnel,
        realtime_hub=RealtimeHub(),
        vod_settle_delay_sec=0.0,
    )
    res_pub = await exec_010.execute_job(db_session, user_id=user.id, job_id=jid, dry_run=False)
    assert res_pub.ok is True
    cover_call = next(c for c in egress.calls if c["url"].endswith("/api/v2/biz/file/image"))
    assert "af-ac-enc-dat" not in cover_call["headers"]
    assert not any(c["url"].endswith("/api/v2/biz/file/image") for c in signer.sign_calls)


# =============================================================================
# AUD-012 (P1): Masked `***:***` Proxy Preservation on Account PATCH
# =============================================================================


async def test_r1_aud012_patch_account_masked_proxy_roundtrip_preserves_secret_credentials(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, token, _ = await create_verified_user(email="r1_aud012@test.local", plan_code="vip1")
    hdr = {"Authorization": f"Bearer {token}"}
    original_proxy = "http://vip_user_99:super_secret_pw@203.113.148.88:8080"
    acc = await _seed_dom_account(db_session, user.id, spc_u="88012001", proxy_url=original_proxy)
    acc_uuid = acc.id

    # 1. GET /api/v3/accounts returns clear `ip:port:user:pass` format
    list_res = await async_client.get("/api/v3/accounts", headers=hdr)
    assert list_res.status_code == 200
    displayed_proxy = list_res.json()["items"][0]["proxy_url"]
    assert displayed_proxy == "203.113.148.88:8080:vip_user_99:super_secret_pw"

    # 2. Sending legacy masked `http://***:***@host:port` back on PATCH MUST preserve original encrypted credentials!
    patch_masked = await async_client.patch(
        f"/api/v3/accounts/{acc_uuid}",
        headers=hdr,
        json={"name": "Updated Without Corrupting Proxy", "proxy_url": "http://***:***@203.113.148.88:8080"},
    )
    assert patch_masked.status_code == 200

    db_session.expire_all()
    async with with_tenant_tx(db_session, user.id):
        db_acc = await db_session.get(ShopeeAccount, acc_uuid)
        assert db_acc is not None and db_acc.proxy_url_enc is not None
        assert decrypt_secret(db_acc.proxy_url_enc) == original_proxy

    # 3. Sending a genuine new unmasked proxy updates cleanly
    new_proxy = "http://new_u:new_p@203.113.148.99:3128"
    patch_new = await async_client.patch(
        f"/api/v3/accounts/{acc_uuid}",
        headers=hdr,
        json={"proxy_url": new_proxy},
    )
    assert patch_new.status_code == 200
    db_session.expire_all()
    async with with_tenant_tx(db_session, user.id):
        db_acc2 = await db_session.get(ShopeeAccount, acc_uuid)
        assert db_acc2 is not None and db_acc2.proxy_url_enc is not None
        assert decrypt_secret(db_acc2.proxy_url_enc) == new_proxy


# =============================================================================
# AUD-013 (P1): Online PC Asset Selection, Clean NO_CART_BLOCKED & Hard Cover Guard
# =============================================================================


async def test_r1_aud013_multi_pc_online_asset_selection_nocart_matrix_and_empty_cover_guard(
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, _, _ = await create_verified_user(email="r1_aud013@test.local", plan_code="vip2")
    acc_cart = await _seed_dom_account(db_session, user.id, name="CartOK", spc_u="88013001", can_attach_cart=True, no_cart_policy="block")
    acc_nocart = await _seed_dom_account(db_session, user.id, name="NoCart", spc_u="88013002", can_attach_cart=False, no_cart_policy="block")

    now = datetime.now(UTC)
    async with with_tenant_tx(db_session, user.id):
        db_session.add_all(
            [
                MediaAsset(
                    user_id=user.id,
                    asset_id="asset_r1_013",
                    kind="SOURCE",
                    device_machine_id="pc-online-older",
                    created_at=now - timedelta(hours=3),
                ),
                MediaAsset(
                    user_id=user.id,
                    asset_id="asset_r1_013",
                    kind="SOURCE",
                    device_machine_id="pc-offline-newer",
                    created_at=now,
                ),
            ]
        )
        j_empty_ok = PublishJob(
            user_id=user.id,
            account_id=acc_cart.id,
            local_asset_id="asset_r1_013",
            caption="Intentional no products",
            shopee_products_json=[],
            status="SCHEDULED",
            target_date=vn_today(),
        )
        j_req_cart_block = PublishJob(
            user_id=user.id,
            account_id=acc_cart.id,
            local_asset_id="asset_r1_013",
            caption="Require cart with empty products",
            shopee_products_json=[],
            status="SCHEDULED",
            target_date=vn_today(),
        )
        j_nocart_block = PublishJob(
            user_id=user.id,
            account_id=acc_nocart.id,
            local_asset_id="asset_r1_013",
            caption="Products on no-cart account",
            shopee_products_json=[{"item_id": "12345", "shop_id": "67890", "title": "SP"}],
            status="SCHEDULED",
            target_date=vn_today(),
        )
        j_cover_fail = PublishJob(
            user_id=user.id,
            account_id=acc_cart.id,
            local_asset_id="asset_r1_013",
            caption="Cover fail abort",
            shopee_products_json=[],
            status="SCHEDULED",
            target_date=vn_today(),
        )
        db_session.add_all([j_empty_ok, j_req_cart_block, j_nocart_block, j_cover_fail])
        await db_session.flush()
        id_ok, id_req_blk, id_nc_blk, id_cov_fail = (
            j_empty_ok.id,
            j_req_cart_block.id,
            j_nocart_block.id,
            j_cover_fail.id,
        )
    await db_session.commit()

    tunnel = _R1DomainTunnelHub()
    tunnel.online_pairs.add((str(user.id), "pc-online-older"))
    egress = _R1DomainEgress()
    executor = PublishExecutor(
        execution_mode="api",
        gateway=ShopeeGateway(egress_client=egress, signer_client=_R1DomainSigner()),
        tunnel_hub=tunnel,
        realtime_hub=RealtimeHub(),
        vod_settle_delay_sec=0.0,
    )

    # 1. Picks `pc-online-older` (NOT `pc-offline-newer`) AND publishes `products=[]` cleanly even when policy='block'
    r1 = await executor.execute_job(db_session, user_id=user.id, job_id=id_ok, dry_run=False, require_cart=False)
    assert r1.ok is True
    cdn_rpcs = [d for d in tunnel.dispatches if d["action"] == "upload_cdn"]
    assert cdn_rpcs[0]["target_machine_id"] == "pc-online-older"

    # 2. `require_cart=True` with `products=[]` & policy='block' -> NO_CART_BLOCKED
    r2 = await executor.execute_job(db_session, user_id=user.id, job_id=id_req_blk, dry_run=False, require_cart=True)
    assert r2.ok is False and r2.error_code == "NO_CART_BLOCKED"

    # 3. Non-empty `products` on `can_attach_cart=False` & policy='block' -> NO_CART_BLOCKED
    r3 = await executor.execute_job(db_session, user_id=user.id, job_id=id_nc_blk, dry_run=False)
    assert r3.ok is False and r3.error_code == "NO_CART_BLOCKED"

    # 4. Empty cover after API 07 fallback -> FAILED (`COVER_UPLOAD_FAILED`), zero `biz/post/create`!
    posts_before = sum(1 for c in egress.calls if c["url"].endswith("/api/v2/biz/post/create"))
    tunnel.cdn_cover_url = ""
    egress.cover_fallback_empty = True
    r4 = await executor.execute_job(db_session, user_id=user.id, job_id=id_cov_fail, dry_run=False)
    assert r4.ok is False and r4.status == "FAILED" and r4.error_code == "COVER_UPLOAD_FAILED"
    posts_after = sum(1 for c in egress.calls if c["url"].endswith("/api/v2/biz/post/create"))
    assert posts_after == posts_before


# =============================================================================
# AUD-014 (P1): Matching Price Guard, Cache Order, Cache-HIT Upsert & MatchAudit Commit
# =============================================================================


async def test_r1_aud014_matching_price_threshold_cache_before_fetch_bulk_cache_hit_and_audit_tx(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    # 1. _normalize_price_vnd threshold >= 100_000_000
    assert _normalize_price_vnd(99_999) == 99_999
    assert _normalize_price_vnd(250_000) == 250_000
    assert _normalize_price_vnd(99_999_999) == 99_999_999
    assert _normalize_price_vnd(100_000_000) == 1_000
    assert _normalize_price_vnd(19_900_000_000) == 199_000

    user, token, _ = await create_verified_user(email="r1_aud014@test.local", plan_code="vip2")
    hdr = {"Authorization": f"Bearer {token}"}
    acc = await _seed_dom_account(db_session, user.id, spc_u="88014001")

    fetched_urls: list[str] = []

    class _SpyMatcher(MatcherEngine):
        async def fetch_image_from_url(
            self,
            u: Any,
            a: Any,
            image_url: str,
            *,
            target_machine_id: str | None = None,
        ) -> bytes:
            _ = (u, a, target_machine_id)
            fetched_urls.append(image_url)
            return _build_jpeg_bytes()

        async def upload_search_image(self, *args: Any, **kwargs: Any) -> str:
            _ = (args, kwargs)
            return "cdn_file_r1_014"

        async def detect_image_bounding_box(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            _ = (args, kwargs)
            return [{"left": 0, "top": 0, "width": 64, "height": 64}]

        async def search_by_image(self, *args: Any, **kwargs: Any) -> list[MatchCandidate]:
            _ = (args, kwargs)
            return [
                MatchCandidate(
                    item_id="900719925474099401",
                    shop_id="900719925474099402",
                    external_id="900719925474099402:900719925474099401",
                    title="Áo Thun R1 AUD014",
                    shop_name="Mall R1",
                    is_mall=True,
                    price_vnd=189_000,
                    sold_count=120,
                    rating_star=4.9,
                    comm_rate=11.5,
                    offer_link="https://shope.ee/r1_014",
                    image_url="https://down-vn.img.susercontent.com/file/r1_014",
                    confidence=0.93,
                    image_score=0.93,
                    text_score=0.0,
                    source="image",
                )
            ]

    app.state.matcher_engine = _SpyMatcher()
    try:
        async with with_tenant_tx(db_session, user.id):
            tp1 = TiktokProduct(
                user_id=user.id,
                product_id="tt_prod_014_a",
                title="",
                cover_url="https://p16-va.ibytedtos.com/obj/shared_014.jpg",
                images_json=["https://p16-va.ibytedtos.com/obj/shared_014.jpg"],
                auto_match_status="PENDING",
            )
            tp2 = TiktokProduct(
                user_id=user.id,
                product_id="tt_prod_014_b",
                title="",
                cover_url="https://p16-va.ibytedtos.com/obj/shared_014.jpg",
                images_json=["https://p16-va.ibytedtos.com/obj/shared_014.jpg"],
                auto_match_status="PENDING",
            )
            tp3_low = TiktokProduct(
                user_id=user.id,
                product_id="tt_prod_014_low",
                title="",
                cover_url="https://p16-va.ibytedtos.com/obj/shared_014.jpg",
                images_json=["https://p16-va.ibytedtos.com/obj/shared_014.jpg"],
                auto_match_status="PENDING",
            )
            db_session.add_all([tp1, tp2, tp3_low])
            await db_session.flush()
            tp1_uuid, tp2_uuid, tp3_uuid = tp1.id, tp2.id, tp3_low.id
        await db_session.commit()

        # 2. `/matching/search` (limit=5) MISS fetches image once; HIT returns cached=True BEFORE fetching image!
        s_miss = await async_client.post(
            "/api/v3/matching/search",
            headers=hdr,
            json={
                "product_id": "tt_prod_014_a",
                "mode": "image",
                "account_id": str(acc.id),
                "limit": 30,
            },
        )
        assert s_miss.status_code == 200 and s_miss.json()["cached"] is False
        assert len(fetched_urls) == 1

        s_hit = await async_client.post(
            "/api/v3/matching/search",
            headers=hdr,
            json={
                "product_id": "tt_prod_014_a",
                "mode": "image",
                "account_id": str(acc.id),
                "limit": 30,
            },
        )
        assert s_hit.status_code == 200 and s_hit.json()["cached"] is True
        assert len(fetched_urls) == 1

        # 3. Method A `bulk_auto_match` (`mode="image"`, even with empty title!) hits Redis cache, upserts candidate & moves to REVIEW (no blind auto-confirm)
        b_ok = await async_client.post(
            "/api/v3/matching/bulk-auto",
            headers=hdr,
            json={
                "account_id": str(acc.id),
                "product_ids": ["tt_prod_014_b"],
                "mode": "image",
            },
        )
        assert b_ok.status_code == 200
        assert b_ok.json()["auto_confirmed"] == 0
        assert b_ok.json()["review_needed"] == 1
        assert len(fetched_urls) == 1  # Reused cached image search!

        # Low confidence product also lands in REVIEW cleanly
        b_review = await async_client.post(
            "/api/v3/matching/bulk-auto",
            headers=hdr,
            json={
                "account_id": str(acc.id),
                "product_ids": ["tt_prod_014_low"],
                "mode": "image",
            },
        )
        assert b_review.status_code == 200
        assert b_review.json()["auto_confirmed"] == 0
        assert b_review.json()["review_needed"] == 1

        db_session.expire_all()
        async with with_tenant_tx(db_session, user.id):
            row_tp2 = await db_session.get(TiktokProduct, tp2_uuid)
            row_tp3 = await db_session.get(TiktokProduct, tp3_uuid)
            assert row_tp2 is not None and row_tp2.auto_match_status == "REVIEW"
            assert row_tp3 is not None and row_tp3.auto_match_status == "REVIEW"

        # 4. Confirming 6th match raises 409 AND commits `MatchAudit(CONFIRM_BLOCKED_MAX_5)` in independent session!
        async with with_tenant_tx(db_session, user.id):
            for idx in range(6):
                sp = ShopeeProduct(
                    user_id=user.id,
                    external_id=f"8014:{idx}",
                    item_id=str(9000 + idx),
                    shop_id="8014",
                    title=f"SP #{idx}",
                    price_vnd=120_000,
                    comm_rate=Decimal("9.0"),
                )
                db_session.add(sp)
                await db_session.flush()
                pm = ProductMatch(
                    user_id=user.id,
                    tiktok_product_id=tp1_uuid,
                    shopee_product_id=sp.id,
                    status="CONFIRMED" if idx < 5 else "REVIEW",
                    confidence=Decimal("0.91"),
                )
                db_session.add(pm)
                await db_session.flush()
                sixth_pm_id = pm.id
        await db_session.commit()

        r_conf6 = await async_client.post(
            "/api/v3/matching/confirm",
            headers=hdr,
            json={"match_id": str(sixth_pm_id)},
        )
        assert r_conf6.status_code == 409
        async with with_tenant_tx(db_session, user.id):
            audit_cnt = (
                await db_session.execute(
                    select(func.count(MatchAudit.id)).where(
                        MatchAudit.user_id == user.id,
                        MatchAudit.action == "CONFIRM_BLOCKED_MAX_5",
                    )
                )
            ).scalar_one()
            assert audit_cnt == 1
    finally:
        app.state.matcher_engine = None


# =============================================================================
# AUD-015 (P1): Sheet Upload 10 MB Cap -> HTTP 413 on Both Preview & Import
# =============================================================================


async def test_r1_aud015_sheet_upload_over_10mb_rejected_with_413_on_preview_and_import(
    async_client: AsyncClient,
    create_verified_user: UserFactory,
) -> None:
    _, token, _ = await create_verified_user(email="r1_aud015_sheet@test.local", plan_code="vip1")
    hdr = {"Authorization": f"Bearer {token}"}
    over_limit_payload = b"x" * (10 * 1024 * 1024 + 2048)

    for endpoint in ("/api/v3/publishing/sheets/preview", "/api/v3/publishing/sheets/import"):
        resp = await async_client.post(
            endpoint,
            headers=hdr,
            files={"file": ("oversized.csv", over_limit_payload, "text/csv")},
        )
        assert resp.status_code == 413, f"{endpoint} expected 413, got {resp.status_code}"
        assert resp.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"


# =============================================================================
# AUD-016 (P1): mcn_reply Strict GraphQL Check + Duplicate Name 409 Before Provision
# =============================================================================


async def test_r1_aud016_mcn_reply_graphql_strictness_and_zero_orphan_profile_on_duplicate_name(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, token, _ = await create_verified_user(email="r1_aud016@test.local", plan_code="vip2")
    hdr = {"Authorization": f"Bearer {token}"}
    acc = await _seed_dom_account(db_session, user.id, name="ExistingShopName", spc_u="88016001")

    # Seed 1 READY prewarmed profile to prove duplicate name does NOT claim it either!
    async with db_session.begin():
        db_session.add(
            PrewarmedProfile(
                profile_name="pw_s23u_unclaimed16",
                hw_key="samsung_s23_ultra_SM_S918B",
                hw_model="SM-S918B",
                android_id="1122334455667788",
                b1_len=76,
                status="READY",
            )
        )

    egress = _R1DomainEgress()
    signer = _R1DomainSigner()
    gw = ShopeeGateway(egress_client=egress, signer_client=signer)
    app.dependency_overrides[get_gateway_dep] = lambda: gw
    app.dependency_overrides[get_egress_dep] = lambda: egress
    try:
        # 1. HTTP 200 with GraphQL `errors` & `data: null` -> ok MUST be False!
        egress.mcn_payload = {"data": None, "errors": [{"message": "not authorized"}]}
        r_gql_err = await async_client.post(
            f"/api/v3/accounts/{acc.id}/mcn-reply",
            headers=hdr,
            json={"mcn_id": "100200", "request_id": "300400", "request_type": "INVITE", "is_accept": True},
        )
        assert r_gql_err.status_code == 200 and r_gql_err.json()["ok"] is False

        # 2. HTTP 200 with missing `isSuccess` -> ok MUST be False!
        egress.mcn_payload = {"data": {"mcnKOLReplyToMCNRequest": {}}}
        r_gql_missing = await async_client.post(
            f"/api/v3/accounts/{acc.id}/mcn-reply",
            headers=hdr,
            json={"mcn_id": "100200", "request_id": "300400", "request_type": "INVITE", "is_accept": True},
        )
        assert r_gql_missing.status_code == 200 and r_gql_missing.json()["ok"] is False

        # 3. HTTP 200 with `isSuccess: true` and no `errors` -> ok is True
        egress.mcn_payload = {"data": {"mcnKOLReplyToMCNRequest": {"isSuccess": True}}}
        r_gql_ok = await async_client.post(
            f"/api/v3/accounts/{acc.id}/mcn-reply",
            headers=hdr,
            json={"mcn_id": "100200", "request_id": "300400", "request_type": "INVITE", "is_accept": True},
        )
        assert r_gql_ok.status_code == 200 and r_gql_ok.json()["ok"] is True

        # 4. Duplicate account name -> 409 CONFLICT BEFORE claiming prewarmed profile or calling provision_profile!
        r_dup = await async_client.post(
            "/api/v3/accounts",
            headers=hdr,
            json={
                "name": "ExistingShopName",
                "cookie": "SPC_U=88016999; SPC_ST=st_new; SPC_F=f_new",
                "egress_mode": "pc_tunnel",
            },
        )
        assert r_dup.status_code == 409
        assert signer.provision_calls == []

        db_session.expire_all()
        pw = await db_session.get(PrewarmedProfile, "pw_s23u_unclaimed16")
        assert pw is not None and pw.status == "READY" and pw.assigned_spc_u is None
    finally:
        app.dependency_overrides.pop(get_gateway_dep, None)
        app.dependency_overrides.pop(get_egress_dep, None)


# =============================================================================
# AUD-018 (P1): HTTP `/outcome-review` Rejects `javascript:` / `data:` / `vbscript:` URLs
# =============================================================================


async def test_r1_aud018_http_outcome_review_blocks_dangerous_url_schemes_422(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, token, _ = await create_verified_user(email="r1_aud018@test.local", plan_code="vip1")
    hdr = {"Authorization": f"Bearer {token}"}
    acc = await _seed_dom_account(db_session, user.id, spc_u="88018001")

    async with with_tenant_tx(db_session, user.id):
        job = PublishJob(
            user_id=user.id,
            account_id=acc.id,
            local_asset_id="asset_018",
            caption="Outcome review XSS test",
            status="OUTCOME_UNKNOWN",
            checkpoint="PUBLISH_SENT",
            target_date=vn_today(),
        )
        db_session.add(job)
        await db_session.flush()
        jid = str(job.id)
    await db_session.commit()

    for xss_url in (
        "javascript:alert(document.cookie)",
        "JAVASCRIPT:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:msgbox(1)",
        "https:///missing-host",
    ):
        r_bad = await async_client.post(
            f"/api/v3/publishing/jobs/{jid}/outcome-review",
            headers=hdr,
            json={"decision": "PUBLISHED", "published_post_url": xss_url},
        )
        assert r_bad.status_code == 422, f"Dangerous URL {xss_url!r} was NOT rejected with 422!"

    r_good = await async_client.post(
        f"/api/v3/publishing/jobs/{jid}/outcome-review",
        headers=hdr,
        json={"decision": "PUBLISHED", "published_post_url": "https://sv.shopee.vn/share-video/post_018"},
    )
    assert r_good.status_code == 200
    assert r_good.json()["published_post_url"] == "https://sv.shopee.vn/share-video/post_018"


# =============================================================================
# AUD-033 (P1): HTTP `.xlsx` Formula Neutralization + End-to-End Alert Webhooks
# =============================================================================


async def test_r1_aud033_http_xlsx_export_formula_neutralization_and_live_webhook_triggers(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, token, _ = await create_verified_user(email="r1_aud033@test.local", plan_code="vip2")
    hdr = {"Authorization": f"Bearer {token}"}
    acc = await _seed_dom_account(db_session, user.id, name="=CMD|' /C calc'!A0", spc_u="88033001")

    async with with_tenant_tx(db_session, user.id):
        db_session.add(
            UserSetting(
                user_id=user.id,
                key="alerts.webhook_url",
                value_json="https://hooks.example.org/svs-r1-alerts",
            )
        )
        db_session.add(MediaAsset(user_id=user.id, asset_id="asset_033", kind="SOURCE", device_machine_id="pc-033"))
        j_export = PublishJob(
            user_id=user.id,
            account_id=acc.id,
            local_asset_id="asset_033",
            caption="=== Flash Sale 90% ===",
            idempotency_key="@SUM(A1:A9)",
            status="SCHEDULED",
            target_date=vn_today(),
        )
        j_fail = PublishJob(
            user_id=user.id,
            account_id=acc.id,
            local_asset_id="asset_033",
            caption="+HYPERLINK(\"http://evil\")",
            status="SCHEDULED",
            target_date=vn_today(),
        )
        j_unknown = PublishJob(
            user_id=user.id,
            account_id=acc.id,
            local_asset_id="asset_033",
            caption="-2+3",
            status="SCHEDULED",
            target_date=vn_today(),
        )
        db_session.add_all([j_export, j_fail, j_unknown])
        await db_session.flush()
        fail_jid, unknown_jid = j_fail.id, j_unknown.id
    await db_session.commit()

    # 1. HTTP POST `/api/v3/publishing/sheets/export` neutralizes `=`, `+`, `-`, `@` with `'` and `data_type == "s"`
    exp_res = await async_client.post("/api/v3/publishing/sheets/export", headers=hdr, json={})
    assert exp_res.status_code == 200
    wb = load_workbook(io.BytesIO(exp_res.content), data_only=False)
    ws = wb.active
    assert ws is not None

    cell_values: list[str] = []
    for r in range(2, ws.max_row + 1):
        for c in range(1, ws.max_column + 1):
            cell = ws.cell(row=r, column=c)
            assert cell.data_type in ("s", "inlineStr"), f"Cell ({r},{c}) must be text, got data_type={cell.data_type!r}"
            assert cell.number_format == "@"
            val = str(cell.value or "")
            if val:
                cell_values.append(val)
                assert not val.startswith(("=", "+", "-", "@")), f"Unescaped formula prefix in cell: {val!r}"
    assert any(v == "'=== Flash Sale 90% ===" for v in cell_values)
    assert any(v.startswith("'=CMD") for v in cell_values)

    # 2. Verify end-to-end webhook firing on:
    #    (a) Publish FAILED, (b) Publish OUTCOME_UNKNOWN, (c) Account check-live LIVE -> EXPIRED
    delivered_events: list[dict[str, Any]] = []

    async def _mock_safe_http(method: str, url: str, **kwargs: Any) -> httpx.Response:
        delivered_events.append({"method": method, "url": url, "body": kwargs.get("json_body")})
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr("app.services.infra.webhook_notifier.safe_http_request", _mock_safe_http)

    egress = _R1DomainEgress()
    tunnel = _R1DomainTunnelHub()
    tunnel.online_pairs.add((str(user.id), "pc-033"))
    gw = ShopeeGateway(egress_client=egress, signer_client=_R1DomainSigner())
    exec_033 = PublishExecutor(
        execution_mode="api",
        gateway=gw,
        tunnel_hub=tunnel,
        realtime_hub=RealtimeHub(),
        vod_settle_delay_sec=0.0,
    )

    # (a) Trigger FAILED (`COVER_UPLOAD_FAILED`)
    tunnel.cdn_cover_url = ""
    egress.cover_fallback_empty = True
    res_f = await exec_033.execute_job(db_session, user_id=user.id, job_id=fail_jid, dry_run=False)
    assert res_f.status == "FAILED"

    # (b) Trigger OUTCOME_UNKNOWN (timeout on post/create)
    tunnel.cdn_cover_url = "https://down-vn.img.susercontent.com/file/ok_cov"
    egress.cover_fallback_empty = False
    egress.post_create_timeout = True
    res_u = await exec_033.execute_job(db_session, user_id=user.id, job_id=unknown_jid, dry_run=False)
    assert res_u.status == "OUTCOME_UNKNOWN"

    # (c) Trigger Account `LIVE -> EXPIRED` via HTTP `POST /api/v3/accounts/{id}/check-live`
    egress.account_info_expired = True
    app.dependency_overrides[get_gateway_dep] = lambda: gw
    app.dependency_overrides[get_egress_dep] = lambda: egress
    try:
        chk_res = await async_client.post(f"/api/v3/accounts/{acc.id}/check-live", headers=hdr)
        assert chk_res.status_code == 200
        assert chk_res.json()["cookie_status"] == "EXPIRED"
    finally:
        app.dependency_overrides.pop(get_gateway_dep, None)
        app.dependency_overrides.pop(get_egress_dep, None)

    event_names = [ev["body"]["event"] for ev in delivered_events]
    assert "publish.failed" in event_names
    assert "publish.outcome_unknown" in event_names
    assert "account.cookie_expired" in event_names


# =============================================================================
# AUD-038 (P1): Multi-PC `sync_assets_on_connect` Both Branches + Studio Fallback
# =============================================================================


async def test_r1_aud038_multi_pc_sync_assets_clears_stale_source_both_branches_and_studio_fallback(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, token, _ = await create_verified_user(email="r1_aud038@test.local", plan_code="vip1")
    hdr = {"Authorization": f"Bearer {token}"}

    async with with_tenant_tx(db_session, user.id):
        v_render_kept = TiktokVideo(
            user_id=user.id,
            video_id="7403800000000000001",
            description="Source deleted, render kept",
            local_status="MIXED",
            mix_status="MIXED",
            asset_id="src_38_a",
            latest_render_asset_id="rnd_38_a",
        )
        v_both_gone = TiktokVideo(
            user_id=user.id,
            video_id="7403800000000000002",
            description="Both source and render deleted",
            local_status="DOWNLOADED",
            mix_status="UNMIXED",
            asset_id="src_38_b",
            latest_render_asset_id="",
        )
        db_session.add_all([v_render_kept, v_both_gone])
        db_session.add_all(
            [
                MediaAsset(user_id=user.id, asset_id="src_38_a", kind="SOURCE", device_machine_id="pc-main"),
                MediaAsset(user_id=user.id, asset_id="rnd_38_a", kind="RENDER", device_machine_id="pc-main"),
                MediaAsset(user_id=user.id, asset_id="src_38_b", kind="SOURCE", device_machine_id="pc-main"),
            ]
        )
        await db_session.flush()
        pk_a, pk_b = v_render_kept.id, v_both_gone.id
    await db_session.commit()

    hub = TunnelHub()

    async def _check_assets_only_render(**kwargs: Any) -> dict[str, Any]:
        _ = kwargs
        return {"ok": True, "assets": {"rnd_38_a": 4096}}

    hub.dispatch = _check_assets_only_render  # type: ignore[method-assign]
    sync_out = await hub.sync_assets_on_connect(
        user_id=user.id,
        machine_id="pc-main",
        session_factory=get_session_factory(),
    )
    assert sync_out["removed"] == 2

    db_session.expire_all()
    async with with_tenant_tx(db_session, user.id):
        va = await db_session.get(TiktokVideo, pk_a)
        vb = await db_session.get(TiktokVideo, pk_b)
        assert va is not None and va.asset_id == "" and va.latest_render_asset_id == "rnd_38_a"
        assert vb is not None and vb.asset_id == "" and vb.local_status == "REMOTE" and vb.mix_status == "NOT_DOWNLOADED"

    # Studio `/api/v3/studio/videos` resolves `device_machine_id == "pc-main"` via `latest_render_asset_id` fallback!
    st_resp = await async_client.get("/api/v3/studio/videos", headers=hdr)
    assert st_resp.status_code == 200
    va_item = next(it for it in st_resp.json()["items"] if it["video_id"] == "7403800000000000001")
    assert va_item["asset_id"] == ""
    assert va_item["device_machine_id"] == "pc-main"


# =============================================================================
# AUD-039 (P1): Concurrent Publish Quota Advisory Lock Across Create & Reschedule
# =============================================================================


async def test_r1_aud039_concurrent_create_and_reschedule_publish_jobs_serialized_by_advisory_lock(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, token, _ = await create_verified_user(email="r1_aud039@test.local", plan_code="vip1")
    hdr = {"Authorization": f"Bearer {token}"}
    acc = await _seed_dom_account(db_session, user.id, spc_u="88039001", daily_quota=2)

    day_create = datetime.now(UTC) + timedelta(days=4)
    day_resched_from = datetime.now(UTC) + timedelta(days=5)
    day_resched_to = datetime.now(UTC) + timedelta(days=6)

    # 1. Seed 1 job on `day_create` (1/2 used), then race 6 concurrent POST `/api/v3/publishing/jobs` -> 1 wins (201), 5 get 429!
    seed_c = await async_client.post(
        "/api/v3/publishing/jobs",
        headers=hdr,
        json={"account_id": str(acc.id), "local_asset_id": "a_seed", "caption": "Seed", "scheduled_at": day_create.isoformat()},
    )
    assert seed_c.status_code == 201

    create_race = await asyncio.gather(
        *[
            async_client.post(
                "/api/v3/publishing/jobs",
                headers=hdr,
                json={
                    "account_id": str(acc.id),
                    "local_asset_id": f"a_c_{i}",
                    "caption": f"Race create {i}",
                    "scheduled_at": (day_create + timedelta(minutes=i + 1)).isoformat(),
                },
            )
            for i in range(6)
        ]
    )
    c_codes = [r.status_code for r in create_race]
    assert c_codes.count(201) == 1
    assert c_codes.count(429) == 5

    # 2. Seed 1 job on `day_resched_to` (1/2 used) and 4 jobs across future days, then race 4 concurrent PATCH `/reschedule`
    #    onto `day_resched_to` -> exactly 1 wins (200) and 3 get 429!
    seed_target = await async_client.post(
        "/api/v3/publishing/jobs",
        headers=hdr,
        json={"account_id": str(acc.id), "local_asset_id": "a_t", "caption": "Target seed", "scheduled_at": day_resched_to.isoformat()},
    )
    assert seed_target.status_code == 201

    resched_ids: list[str] = []
    for idx in range(4):
        src_dt = day_resched_from + timedelta(days=idx)
        rj = await async_client.post(
            "/api/v3/publishing/jobs",
            headers=hdr,
            json={"account_id": str(acc.id), "local_asset_id": f"a_r_{idx}", "caption": "Move me", "scheduled_at": src_dt.isoformat()},
        )
        assert rj.status_code == 201
        resched_ids.append(rj.json()["id"])

    resched_race = await asyncio.gather(
        *[
            async_client.patch(
                f"/api/v3/publishing/jobs/{jid}/reschedule",
                headers=hdr,
                json={"scheduled_at": (day_resched_to + timedelta(minutes=idx + 5)).isoformat()},
            )
            for idx, jid in enumerate(resched_ids)
        ]
    )
    r_codes = [r.status_code for r in resched_race]
    assert r_codes.count(200) == 1
    assert r_codes.count(429) == 3

    async with with_tenant_tx(db_session, user.id):
        ud_check = (
            await db_session.execute(select(func.count(UsageDaily.user_id)).where(UsageDaily.user_id == user.id))
        ).scalar_one()
        _ = ud_check
