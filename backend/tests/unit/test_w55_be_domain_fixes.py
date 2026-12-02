"""Wave 5.5 (`FIX_T2_be_domain`) Comprehensive Unit Tests covering all 12 Audit Items:
AUD-007, AUD-009, AUD-010, AUD-012, AUD-013, AUD-014, AUD-015, AUD-016, AUD-018, AUD-033, AUD-038, AUD-039.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from httpx import AsyncClient
from openpyxl import load_workbook
from PIL import Image
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session_factory, with_tenant_tx
from app.core.errors import AppError
from app.core.quota import vn_today
from app.core.security import decrypt_secret, encrypt_secret
from app.main import app
from app.models.matching import MatchAudit, ProductMatch, ShopeeProduct
from app.models.publishing import PublishJob, PublishJobTransition, UserSetting
from app.models.quota import UsageDailyAccount
from app.models.shopee import PrewarmedProfile, ShopeeAccount
from app.models.studio import MediaAsset
from app.models.tiktok import TiktokProduct, TiktokVideo
from app.schemas.publishing import OutcomeReviewRequest
from app.services.egress_client import EgressClient, EgressResponse
from app.services.matcher_engine import MatchCandidate, MatcherEngine, _normalize_price_vnd
from app.services.publish_executor import VOD_BIZ_ID, PublishExecutor, get_wangsu_iv
from app.services.realtime_hub import RealtimeHub
from app.services.sheet_importer import export_jobs_to_xlsx
from app.services.shopee_gateway import ShopeeGateway
from app.services.tunnel_hub import TunnelHub
from app.services.webhook_notifier import send_alert_webhook
from app.workers.scheduler import run_publish_scheduler_tick

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _enc_vod_token(plaintext: str) -> str:
    data = plaintext.encode("utf-8")
    pad = 16 - (len(data) % 16)
    padded = data + bytes([pad] * pad)
    enc = Cipher(algorithms.AES(f"shopee_vod_{VOD_BIZ_ID:05d}".encode()), modes.CBC(get_wangsu_iv())).encryptor()
    return base64.b64encode(enc.update(padded) + enc.finalize()).decode("ascii")


def _make_tiny_jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(220, 80, 40)).save(buf, format="JPEG")
    return buf.getvalue()


class _FakeSigner:
    def __init__(self) -> None:
        self.sign_calls: list[dict[str, Any]] = []
        self.provision_calls: list[dict[str, Any]] = []

    async def sign_request(self, *, profile_name: str, url: str, body_b64: str = "") -> dict[str, Any]:
        self.sign_calls.append({"profile_name": profile_name, "url": url})
        return {
            "ok": True,
            "headers": {
                "x-sap-ri": "1234567890abcdef",
                "af-ac-enc-dat": "signed_dat_w55",
                "af-ac-enc-sz-token": "sz_w55",
                "sfid": "sfid_w55",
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
        self.provision_calls.append({"profile_name": profile_name, "seed_id": str(seed_id)})
        return {
            "ok": True,
            "profile_name": profile_name,
            "b1_len": 76,
            "device_model": "SM-S918B",
            "android_id": "a1b2c3d4e5f60708",
        }


class _FakeTunnelHub(TunnelHub):
    def __init__(self) -> None:
        super().__init__()
        self.online_set: set[tuple[str, str]] = set()
        self.dispatches: list[dict[str, Any]] = []
        self.return_cover_url: str = "https://down-vn.img.susercontent.com/file/desktop_cover_ok"
        self.extract_frame_b64: str = base64.b64encode(_make_tiny_jpeg()).decode("ascii")

    def is_online(self, user_id: str | uuid.UUID, machine_id: str | None = None) -> bool:
        uid = str(user_id)
        if machine_id is not None:
            return (uid, machine_id) in self.online_set
        return any(u == uid for u, _ in self.online_set)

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
        self.dispatches.append(
            {"user_id": str(user_id), "action": action, "target_machine_id": target_machine_id, "payload": payload or {}}
        )
        if action == "upload_cdn":
            return {
                "ok": True,
                "cover_url": self.return_cover_url,
                "width": 1080,
                "height": 1920,
                "size": 1024000,
                "duration_ms": 12000,
                "video_url": "https://mms.vod.susercontent.com/api/v4/11110105/mms/test.mp4",
            }
        if action == "extract_frame":
            return {"ok": True, "image_b64": self.extract_frame_b64}
        if action == "check_assets":
            return {"ok": True, "present_ids": []}
        return {"ok": True}


class _RecordingEgress(EgressClient):
    def __init__(
        self,
        *,
        cover_upload_returns_empty: bool = False,
        mcn_response_json: dict[str, Any] | None = None,
    ) -> None:
        super().__init__()
        self.calls: list[dict[str, Any]] = []
        self.cover_upload_returns_empty = cover_upload_returns_empty
        self.mcn_response_json = mcn_response_json

    async def request(
        self,
        *,
        method: str,
        url: str,
        headers: list[tuple[str, str]],
        body_bytes: bytes | None = None,
        egress_mode: str = "pc_tunnel",
        user_id: uuid.UUID | None = None,
        proxy_url: str | None = None,
        tls_profile: str = "okhttp4",
        target_machine_id: str | None = None,
        follow_redirects: bool = False,
        timeout_sec: float = 30.0,
    ) -> EgressResponse:
        header_names = {k.lower() for k, _ in headers}
        self.calls.append({"method": method, "url": url, "header_names": header_names, "body": body_bytes or b""})

        def _resp(payload: dict[str, Any]) -> EgressResponse:
            return EgressResponse(
                status_code=200,
                headers={},
                body_bytes=json.dumps(payload).encode("utf-8"),
                final_url=url,
            )

        if "/api/v3/gql/" in url and self.mcn_response_json is not None:
            return _resp(self.mcn_response_json)
        if "/api/v1/affiliate/item/list" in url:
            return _resp({"data": {"items": []}})
        if url.endswith("/api/v2/biz/text/precheck"):
            return _resp({"code": 0, "msg": "Success", "data": {}})
        if url.endswith("/api/v2/post/content_check"):
            return _resp({"code": 0, "msg": "Success", "data": []})
        if url.endswith("/api/v2/biz/post/precheck"):
            return _resp({"code": 0, "msg": "Success", "data": {"can_post": True, "extra_context": "ctx_w55"}})
        if url.endswith("/uploadapi/api/v1/vod/preupload"):
            return _resp(
                {
                    "code": 0,
                    "data": {
                        "vid": "vn-11110124-w55vid",
                        "services": [
                            {
                                "serviceid": "shopeeuss",
                                "access_key": _enc_vod_token("AKIA_W55_KEY"),
                                "secret_key": "SECRET_W55",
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
            return _resp({"code": 0, "msg": "ok"})
        if url.endswith("/api/v2/biz/file/image"):
            if self.cover_upload_returns_empty:
                return _resp({"code": 0, "msg": "Success", "data": []})
            return _resp(
                {
                    "code": 0,
                    "msg": "Success",
                    "data": [{"file_id": "fb_ok", "url": "https://down-vn.img.susercontent.com/file/fb_ok"}],
                }
            )
        if url.endswith("/api/v2/biz/post/create"):
            return _resp({"code": 0, "msg": "Success", "data": {"post_id": "POST_W55_OK"}})
        return _resp({})


async def _seed_account(
    db_session: AsyncSession,
    user_id: uuid.UUID,
    *,
    name: str = "Acc W55",
    spc_u: str = "9900112233",
    daily_quota: int | None = None,
    can_attach_cart: bool = True,
    no_cart_policy: str = "block",
    proxy_url: str | None = None,
) -> ShopeeAccount:
    cookie = f"SPC_U={spc_u}; SPC_ST=.valid_token_w55; SPC_F=spcf123"
    async with with_tenant_tx(db_session, user_id):
        acc = ShopeeAccount(
            user_id=user_id,
            name=name,
            spc_u=spc_u,
            cookie_raw_enc=encrypt_secret(cookie),
            cookie_whitelist_enc=encrypt_secret(cookie),
            cookie_preview="SPC_U=...; SPC_ST=...",
            cookie_keys_json=["SPC_U", "SPC_ST", "SPC_F"],
            has_spc_st=True,
            cookie_status="LIVE",
            egress_mode="proxy" if proxy_url else "pc_tunnel",
            proxy_url_enc=encrypt_secret(proxy_url) if proxy_url else None,
            device_profile_name=f"pw_w55_{uuid.uuid4().hex[:6]}",
            device_model="SM-S908U1",
            device_android_id="95352996d50ca3be",
            daily_quota=daily_quota,
            no_cart_policy=no_cart_policy,
            permissions_json={"can_post_video": True, "can_attach_cart": can_attach_cart},
        )
        db_session.add(acc)
        await db_session.flush()
        await db_session.refresh(acc)
    await db_session.commit()
    return acc


# ---------------------------------------------------------------------------
# AUD-007: ARQ Fan-Out Scheduling + Atomic CAS Claim
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_aud007_scheduler_arq_fanout_and_atomic_cas_claim(
    create_verified_user: Any,
    db_session: AsyncSession,
) -> None:
    user, _, _ = await create_verified_user(email="aud007@example.com", plan_code="vip1")
    acc = await _seed_account(db_session, user.id, spc_u="7001001")

    async with with_tenant_tx(db_session, user.id):
        job = PublishJob(
            user_id=user.id,
            idempotency_key="aud007-due-1",
            account_id=acc.id,
            local_asset_id="asset_007",
            caption="Fanout test",
            shopee_products_json=[],
            status="SCHEDULED",
            checkpoint="QUEUED",
            target_date=vn_today(),
            scheduled_at=datetime.now(UTC) - timedelta(minutes=2),
        )
        db_session.add(job)
        db_session.add(
            MediaAsset(
                user_id=user.id,
                asset_id="asset_007",
                kind="SOURCE",
                device_machine_id="pc-007",
                byte_size=1024,
            )
        )
        await db_session.flush()
        job_id = job.id
    await db_session.commit()

    # 1. Verify ARQ fan-out when ctx["redis"] is present
    enqueued_calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    class _FakeArqRedis:
        async def enqueue_job(self, *args: Any, **kwargs: Any) -> str:
            enqueued_calls.append((args, kwargs))
            return kwargs.get("_job_id", "ok")

    summary = await run_publish_scheduler_tick(
        {"redis": _FakeArqRedis(), "session_factory": get_session_factory()},
        max_rows=10,
    )
    assert summary["picked"] == 1
    assert summary["enqueued"] == 1
    assert summary["executed"] == 0  # NOT executed inline inside cron tick!
    assert enqueued_calls[0][0] == ("execute_publish_job", str(job_id), str(user.id))
    assert enqueued_calls[0][1]["_job_id"] == f"pub:{job_id}"

    # 2. Verify atomic CAS: simulate another worker claiming job to RUNNING between pre-load and CAS UPDATE
    egress = _RecordingEgress()
    tunnel = _FakeTunnelHub()
    tunnel.online_set.add((str(user.id), "pc-007"))

    class _RaceExecutor(PublishExecutor):
        async def _emit_progress(self, *args: Any, **kwargs: Any) -> None:
            pass

    executor = _RaceExecutor(
        execution_mode="api",
        gateway=ShopeeGateway(egress_client=egress, signer_client=_FakeSigner()),
        tunnel_hub=tunnel,
        realtime_hub=RealtimeHub(),
        vod_settle_delay_sec=0.0,
    )

    # Set job back to READY, then race by patching a hook right before CAS claim
    async with with_tenant_tx(db_session, user.id):
        j_row = await db_session.get(PublishJob, job_id)
        assert j_row is not None
        j_row.status = "READY"
    await db_session.commit()

    orig_execute = db_session.execute
    flipped = False

    async def _intercept_execute(stmt: Any, *args: Any, **kwargs: Any) -> Any:
        nonlocal flipped
        sql_str = str(stmt)
        if not flipped and "UPDATE publish_jobs" in sql_str and "RETURNING" in sql_str:
            flipped = True
            # Another worker wins the CAS first in an independent session
            async with get_session_factory()() as other_sess, with_tenant_tx(other_sess, user.id):
                other_job = await other_sess.get(PublishJob, job_id)
                assert other_job is not None
                other_job.status = "RUNNING"
        return await orig_execute(stmt, *args, **kwargs)

    db_session.execute = _intercept_execute  # type: ignore[method-assign]
    try:
        res = await executor.execute_job(db_session, user_id=user.id, job_id=job_id, dry_run=False)
    finally:
        db_session.execute = orig_execute  # type: ignore[method-assign]

    assert res.ok is False
    assert res.error_code == "ALREADY_CLAIMED"
    assert not any("/api/v2/biz/post/create" in c["url"] for c in egress.calls)


# ---------------------------------------------------------------------------
# AUD-009: Re-Execute CANCELLED + vn_today() Quota + Quick-Run Override/SCHEDULED
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_aud009_reexecute_cancelled_past_date_quota_and_quickrun(
    async_client: AsyncClient,
    create_verified_user: Any,
    db_session: AsyncSession,
) -> None:
    user, token, _ = await create_verified_user(email="aud009@example.com", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}
    acc = await _seed_account(db_session, user.id, spc_u="7009001", daily_quota=1)

    yesterday = vn_today() - timedelta(days=1)
    async with with_tenant_tx(db_session, user.id):
        cancelled_job = PublishJob(
            user_id=user.id,
            idempotency_key="aud009-cancel",
            account_id=acc.id,
            local_asset_id="asset_009",
            caption="Cancelled",
            status="CANCELLED",
            target_date=yesterday,
        )
        failed_yesterday = PublishJob(
            user_id=user.id,
            idempotency_key="aud009-fail-yday",
            account_id=acc.id,
            local_asset_id="asset_009",
            caption="Yesterday failed",
            status="FAILED",
            target_date=yesterday,
        )
        db_session.add_all([cancelled_job, failed_yesterday])
        db_session.add(
            MediaAsset(user_id=user.id, asset_id="asset_009", kind="SOURCE", device_machine_id="pc-009", byte_size=100)
        )
        # Today's quota (1/1) is already used!
        db_session.add(
            UsageDailyAccount(user_id=user.id, account_id=acc.id, usage_date=vn_today(), publish_count=1)
        )
        await db_session.flush()
        cancelled_id = cancelled_job.id
        failed_id = failed_yesterday.id
    await db_session.commit()

    executor = PublishExecutor(
        execution_mode="api",
        gateway=ShopeeGateway(egress_client=_RecordingEgress(), signer_client=_FakeSigner()),
        tunnel_hub=_FakeTunnelHub(),
        realtime_hub=RealtimeHub(),
        vod_settle_delay_sec=0.0,
    )

    # 1. CANCELLED -> 409 CONFLICT
    with pytest.raises(AppError) as exc_info:
        await executor.execute_job(db_session, user_id=user.id, job_id=cancelled_id, dry_run=False)
    assert exc_info.value.status_code == 409

    # 2. Yesterday FAILED job MUST be checked against vn_today() (already 1/1 -> PUBLISH_QUOTA_EXCEEDED!)
    res_yday = await executor.execute_job(db_session, user_id=user.id, job_id=failed_id, dry_run=False)
    assert res_yday.ok is False
    assert res_yday.error_code == "PUBLISH_QUOTA_EXCEEDED"

    # 3. Quick-run: respects account.daily_quota=1 (429 when 1/1 used), and when quota available creates SCHEDULED + transition + enqueues ARQ
    async with with_tenant_tx(db_session, user.id):
        db_session.add(
            TiktokVideo(
                user_id=user.id,
                video_id="7400900112233445566",
                description="Quick run video",
                local_status="DOWNLOADED",
                mix_status="UNMIXED",
                asset_id="asset_009",
            )
        )
    await db_session.commit()

    qr_blocked = await async_client.post(
        "/api/v3/pipeline/quick-run",
        headers=headers,
        json={"video_id": "7400900112233445566", "account_id": str(acc.id)},
    )
    assert qr_blocked.status_code == 429

    # Bump account.daily_quota to 2 and attach fake ARQ pool
    enqueued_qr: list[Any] = []

    class _FakeQrPool:
        async def enqueue_job(self, *args: Any, **kwargs: Any) -> str:
            enqueued_qr.append((args, kwargs))
            return "enqueued"

    async with with_tenant_tx(db_session, user.id):
        acc_row = await db_session.get(ShopeeAccount, acc.id)
        assert acc_row is not None
        acc_row.daily_quota = 2
    await db_session.commit()

    app.state.arq_pool = _FakeQrPool()
    try:
        qr_ok = await async_client.post(
            "/api/v3/pipeline/quick-run",
            headers=headers,
            json={"video_id": "7400900112233445566", "account_id": str(acc.id)},
        )
    finally:
        app.state.arq_pool = None

    assert qr_ok.status_code == 200, qr_ok.text
    pjob_id = uuid.UUID(qr_ok.json()["publish_job_id"])
    async with with_tenant_tx(db_session, user.id):
        pjob = await db_session.get(PublishJob, pjob_id)
        assert pjob is not None
        assert pjob.status == "SCHEDULED"
        assert pjob.scheduled_at is not None
        trans = (
            await db_session.execute(select(PublishJobTransition).where(PublishJobTransition.job_id == pjob_id))
        ).scalars().all()
        assert len(trans) == 1
        assert trans[0].to_status == "SCHEDULED"
    assert len(enqueued_qr) == 1
    assert enqueued_qr[0][0] == ("execute_publish_job", str(pjob_id), str(user.id))


# ---------------------------------------------------------------------------
# AUD-010: Shopee 4-Header Wire Alignment (affiliate/item/list SIGNED + cover UNSIGNED)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_aud010_header_groups_affiliate_signed_and_cover_unsigned(
    create_verified_user: Any,
    db_session: AsyncSession,
) -> None:
    user, _, _ = await create_verified_user(email="aud010@example.com", plan_code="vip1")
    acc = await _seed_account(db_session, user.id, spc_u="7010001")

    egress = _RecordingEgress()
    signer = _FakeSigner()
    gw = ShopeeGateway(egress_client=egress, signer_client=signer)
    matcher = MatcherEngine(gateway=gw)

    # 1. affiliate/item/list MUST use SIGNED_MOBILE -> af-ac-enc-dat present!
    await matcher.refresh_commissions(db_session, user, acc, [("123456", "789012")])
    aff_calls = [c for c in egress.calls if "/api/v1/affiliate/item/list" in c["url"]]
    assert len(aff_calls) == 1
    assert "af-ac-enc-dat" in aff_calls[0]["header_names"]

    # 2. Cover upload fallback (/api/v2/biz/file/image) MUST use UNSIGNED_MOBILE -> NO af-ac-enc-dat!
    tunnel = _FakeTunnelHub()
    tunnel.online_set.add((str(user.id), "pc-010"))
    tunnel.return_cover_url = ""  # Force API 07 fallback!
    async with with_tenant_tx(db_session, user.id):
        job = PublishJob(
            user_id=user.id,
            idempotency_key="aud010-cover",
            account_id=acc.id,
            local_asset_id="asset_010",
            caption="Cover fallback header test",
            shopee_products_json=[],
            status="SCHEDULED",
            target_date=vn_today(),
        )
        db_session.add(job)
        db_session.add(MediaAsset(user_id=user.id, asset_id="asset_010", kind="SOURCE", device_machine_id="pc-010"))
        await db_session.flush()
        job_id = job.id
    await db_session.commit()

    executor = PublishExecutor(
        execution_mode="api",
        gateway=gw,
        tunnel_hub=tunnel,
        realtime_hub=RealtimeHub(),
        vod_settle_delay_sec=0.0,
    )
    res = await executor.execute_job(db_session, user_id=user.id, job_id=job_id, dry_run=False)
    assert res.ok is True
    cover_calls = [c for c in egress.calls if "/api/v2/biz/file/image" in c["url"]]
    assert len(cover_calls) == 1
    assert "af-ac-enc-dat" not in cover_calls[0]["header_names"]


# ---------------------------------------------------------------------------
# AUD-012: Backend Guard Against Masked `***:***` Proxy Overwrite
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_aud012_patch_account_preserves_proxy_on_masked_placeholder(
    async_client: AsyncClient,
    create_verified_user: Any,
    db_session: AsyncSession,
) -> None:
    user, token, _ = await create_verified_user(email="aud012@example.com", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}
    real_proxy = "http://secretuser:secretpass@1.2.3.4:8080"
    acc = await _seed_account(db_session, user.id, spc_u="7012001", proxy_url=real_proxy)

    patch_res = await async_client.patch(
        f"/api/v3/accounts/{acc.id}",
        headers=headers,
        json={"name": "Renamed Acc W55", "proxy_url": "http://***:***@1.2.3.4:8080"},
    )
    assert patch_res.status_code == 200, patch_res.text
    assert patch_res.json()["name"] == "Renamed Acc W55"

    async with with_tenant_tx(db_session, user.id):
        refreshed = await db_session.get(ShopeeAccount, acc.id)
        assert refreshed is not None
        assert refreshed.proxy_url_enc is not None
        assert decrypt_secret(refreshed.proxy_url_enc) == real_proxy


# ---------------------------------------------------------------------------
# AUD-013: Online PC Asset Selection, Clean NO_CART_BLOCKED, Hard Cover Guard
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_aud013_online_pc_selection_clean_nocart_and_hard_cover_guard(
    create_verified_user: Any,
    db_session: AsyncSession,
) -> None:
    user, _, _ = await create_verified_user(email="aud013@example.com", plan_code="vip1")
    acc = await _seed_account(db_session, user.id, spc_u="7013001", can_attach_cart=True, no_cart_policy="block")

    now = datetime.now(UTC)
    async with with_tenant_tx(db_session, user.id):
        # Older copy on ONLINE PC, newer copy on OFFLINE PC
        db_session.add(
            MediaAsset(
                user_id=user.id,
                asset_id="asset_013",
                kind="SOURCE",
                device_machine_id="pc-online",
                created_at=now - timedelta(hours=2),
            )
        )
        db_session.add(
            MediaAsset(
                user_id=user.id,
                asset_id="asset_013",
                kind="SOURCE",
                device_machine_id="pc-offline-newer",
                created_at=now,
            )
        )
        job_clean = PublishJob(
            user_id=user.id,
            idempotency_key="aud013-clean",
            account_id=acc.id,
            local_asset_id="asset_013",
            caption="Empty products allowed",
            shopee_products_json=[],
            status="SCHEDULED",
            target_date=vn_today(),
        )
        job_nocover = PublishJob(
            user_id=user.id,
            idempotency_key="aud013-nocover",
            account_id=acc.id,
            local_asset_id="asset_013",
            caption="No cover fails cleanly",
            shopee_products_json=[],
            status="SCHEDULED",
            target_date=vn_today(),
        )
        db_session.add_all([job_clean, job_nocover])
        await db_session.flush()
        clean_id = job_clean.id
        nocover_id = job_nocover.id
    await db_session.commit()

    # 1. Online PC selected + empty products [] succeeds (NOT NO_CART_BLOCKED)
    tunnel = _FakeTunnelHub()
    tunnel.online_set.add((str(user.id), "pc-online"))
    egress_ok = _RecordingEgress()
    executor_ok = PublishExecutor(
        execution_mode="api",
        gateway=ShopeeGateway(egress_client=egress_ok, signer_client=_FakeSigner()),
        tunnel_hub=tunnel,
        realtime_hub=RealtimeHub(),
        vod_settle_delay_sec=0.0,
    )
    res_clean = await executor_ok.execute_job(db_session, user_id=user.id, job_id=clean_id, dry_run=False)
    assert res_clean.ok is True
    upload_dispatches = [d for d in tunnel.dispatches if d["action"] == "upload_cdn"]
    assert upload_dispatches[0]["target_machine_id"] == "pc-online"

    # 2. Hard cover guard: cover_url empty after API 07 fallback -> FAILED COVER_UPLOAD_FAILED, 0 biz/post/create!
    tunnel_nocover = _FakeTunnelHub()
    tunnel_nocover.online_set.add((str(user.id), "pc-online"))
    tunnel_nocover.return_cover_url = ""
    egress_empty_cover = _RecordingEgress(cover_upload_returns_empty=True)
    executor_nc = PublishExecutor(
        execution_mode="api",
        gateway=ShopeeGateway(egress_client=egress_empty_cover, signer_client=_FakeSigner()),
        tunnel_hub=tunnel_nocover,
        realtime_hub=RealtimeHub(),
        vod_settle_delay_sec=0.0,
    )
    res_nc = await executor_nc.execute_job(db_session, user_id=user.id, job_id=nocover_id, dry_run=False)
    assert res_nc.ok is False
    assert res_nc.status == "FAILED"
    assert res_nc.error_code == "COVER_UPLOAD_FAILED"
    assert not any("/api/v2/biz/post/create" in c["url"] for c in egress_empty_cover.calls)


# ---------------------------------------------------------------------------
# AUD-014: Matching Price Guard, Cache Before Image Fetch, Cache HIT Upsert, Audit Persist
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_aud014_matching_price_cache_order_bulk_upsert_and_audit_commit(
    async_client: AsyncClient,
    create_verified_user: Any,
    db_session: AsyncSession,
) -> None:
    # 1. Price guard: plain VND >= 100k NOT divided; Shopee x100_000 (>= 100_000_000) divided
    assert _normalize_price_vnd(150_000) == 150_000
    assert _normalize_price_vnd(15_000_000_000) == 150_000

    user, token, _ = await create_verified_user(email="aud014@example.com", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}
    acc = await _seed_account(db_session, user.id, spc_u="7014001")

    fetch_img_calls: list[str] = []

    class _TestMatcher(MatcherEngine):
        async def fetch_image_from_url(
            self,
            u: Any,
            a: Any,
            image_url: str,
            *,
            target_machine_id: str | None = None,
        ) -> bytes:
            fetch_img_calls.append(image_url)
            return _make_tiny_jpeg()

        async def upload_search_image(self, *args: Any, **kwargs: Any) -> str:
            return "md5_img_1"

        async def detect_image_bounding_box(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            return [{"left": 0, "top": 0, "width": 64, "height": 64}]

        async def search_by_image(self, *args: Any, **kwargs: Any) -> list[MatchCandidate]:
            return [
                MatchCandidate(
                    item_id="1001001",
                    shop_id="2002002",
                    external_id="2002002:1001001",
                    title="Test Image Match",
                    shop_name="Shop A",
                    is_mall=True,
                    price_vnd=150_000,
                    sold_count=50,
                    rating_star=4.9,
                    comm_rate=10.0,
                    offer_link="https://shopee.vn/item/1",
                    image_url="https://img.example.com/1.jpg",
                    confidence=0.92,
                    image_score=0.92,
                    text_score=0.0,
                    source="image",
                )
            ]

    matcher = _TestMatcher()
    app.state.matcher_engine = matcher

    async with with_tenant_tx(db_session, user.id):
        tp1 = TiktokProduct(
            user_id=user.id,
            product_id="tp_014_1",
            title="Product 1",
            cover_url="https://cdn.example.com/shared.jpg",
            images_json=["https://cdn.example.com/shared.jpg"],
            auto_match_status="PENDING",
        )
        tp2 = TiktokProduct(
            user_id=user.id,
            product_id="tp_014_2",
            title="Product 2",
            cover_url="https://cdn.example.com/shared.jpg",
            images_json=["https://cdn.example.com/shared.jpg"],
            auto_match_status="PENDING",
        )
        db_session.add_all([tp1, tp2])
        await db_session.flush()
        tp1_id = tp1.id
        tp2_id = tp2.id
    await db_session.commit()

    try:
        # 2. Search cache MISS downloads image once; 2nd identical search hits cache -> 0 extra image fetches!
        s1 = await async_client.post(
            "/api/v3/matching/search",
            headers=headers,
            json={
                "product_id": "tp_014_1",
                "mode": "image",
                "image_url": "https://cdn.example.com/shared.jpg",
                "account_id": str(acc.id),
            },
        )
        assert s1.status_code == 200
        assert s1.json()["cached"] is False
        assert len(fetch_img_calls) == 1

        s2 = await async_client.post(
            "/api/v3/matching/search",
            headers=headers,
            json={
                "product_id": "tp_014_1",
                "mode": "image",
                "image_url": "https://cdn.example.com/shared.jpg",
                "account_id": str(acc.id),
            },
        )
        assert s2.status_code == 200
        assert s2.json()["cached"] is True
        assert len(fetch_img_calls) == 1  # Cache checked BEFORE fetch_image_from_url!

        # 3. bulk_auto_match with mode="image" on tp2 (cache HIT!) still upserts ShopeeProduct+ProductMatch and confirms!
        bulk_res = await async_client.post(
            "/api/v3/matching/bulk-auto",
            headers=headers,
            json={
                "account_id": str(acc.id),
                "product_ids": ["tp_014_2"],
                "mode": "image",
                "high_confidence_pct": 85,
            },
        )
        assert bulk_res.status_code == 200, bulk_res.text
        assert bulk_res.json()["auto_confirmed"] == 1
        db_session.expire_all()
        async with with_tenant_tx(db_session, user.id):
            db_tp2 = await db_session.get(TiktokProduct, tp2_id)
            assert db_tp2 is not None
            assert db_tp2.auto_match_status == "MATCHED"

        # 4. Confirm 6th match -> 409 AND MatchAudit(CONFIRM_BLOCKED_MAX_5) persisted (not rolled back!)
        async with with_tenant_tx(db_session, user.id):
            sp_ids: list[uuid.UUID] = []
            for idx in range(6):
                sp = ShopeeProduct(
                    user_id=user.id,
                    external_id=f"3000:{idx}",
                    item_id=str(idx),
                    shop_id="3000",
                    title=f"SP {idx}",
                    price_vnd=100_000,
                    comm_rate=Decimal("10.0"),
                )
                db_session.add(sp)
                await db_session.flush()
                sp_ids.append(sp.id)
                pm = ProductMatch(
                    user_id=user.id,
                    tiktok_product_id=tp1_id,
                    shopee_product_id=sp.id,
                    status="CONFIRMED" if idx < 5 else "REVIEW",
                    confidence=Decimal("0.9"),
                )
                db_session.add(pm)
                await db_session.flush()
                sixth_match_id = pm.id
        await db_session.commit()

        c_res = await async_client.post(
            "/api/v3/matching/confirm",
            headers=headers,
            json={"match_id": str(sixth_match_id)},
        )
        assert c_res.status_code == 409
        async with with_tenant_tx(db_session, user.id):
            audits = (
                await db_session.execute(
                    select(MatchAudit).where(
                        MatchAudit.user_id == user.id,
                        MatchAudit.action == "CONFIRM_BLOCKED_MAX_5",
                    )
                )
            ).scalars().all()
            assert len(audits) == 1
    finally:
        app.state.matcher_engine = None


# ---------------------------------------------------------------------------
# AUD-015: Sheet Upload 10 MB Size Cap -> HTTP 413 PAYLOAD_TOO_LARGE
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_aud015_sheet_upload_exceeding_10mb_returns_413(
    async_client: AsyncClient,
    create_verified_user: Any,
) -> None:
    _, token, _ = await create_verified_user(email="aud015@example.com", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}

    oversized = b"a" * (10 * 1024 * 1024 + 1024)
    res = await async_client.post(
        "/api/v3/publishing/sheets/preview",
        headers=headers,
        files={"file": ("huge.csv", oversized, "text/csv")},
    )
    assert res.status_code == 413
    assert res.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"


# ---------------------------------------------------------------------------
# AUD-016: mcn_reply Strict isSuccess Default + Duplicate Name Check Before Profile Provision
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_aud016_mcn_reply_strict_and_duplicate_name_before_provision(
    async_client: AsyncClient,
    create_verified_user: Any,
    db_session: AsyncSession,
) -> None:
    user, token, _ = await create_verified_user(email="aud016@example.com", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}
    acc = await _seed_account(db_session, user.id, name="DupAccName", spc_u="7016001")

    # 1. mcn_reply with GraphQL errors -> ok=False
    gw_err = ShopeeGateway(
        egress_client=_RecordingEgress(mcn_response_json={"data": None, "errors": [{"message": "forbidden"}]}),
        signer_client=_FakeSigner(),
    )
    r_err = await gw_err.mcn_reply(db_session, user, acc, mcn_id="1", request_id="2", request_type=1, is_accept=True)
    assert r_err["ok"] is False

    # 2. mcn_reply missing isSuccess -> ok=False
    gw_missing = ShopeeGateway(
        egress_client=_RecordingEgress(mcn_response_json={"data": {"mcnKOLReplyToMCNRequest": {}}}),
        signer_client=_FakeSigner(),
    )
    r_miss = await gw_missing.mcn_reply(db_session, user, acc, mcn_id="1", request_id="2", request_type=1, is_accept=True)
    assert r_miss["ok"] is False

    # 3. Duplicate active account name -> 409 BEFORE claiming/provisioning profile
    signer = _FakeSigner()
    app.state.shopee_gateway = ShopeeGateway(egress_client=_RecordingEgress(), signer_client=signer)
    try:
        dup_res = await async_client.post(
            "/api/v3/accounts",
            headers=headers,
            json={
                "name": "DupAccName",
                "cookie": "SPC_U=7016002; SPC_ST=.tok2; SPC_F=spcf2",
                "egress_mode": "pc_tunnel",
            },
        )
    finally:
        app.state.shopee_gateway = None

    assert dup_res.status_code == 409
    assert len(signer.provision_calls) == 0  # Zero orphan profile provisioned!
    async with with_tenant_tx(db_session, user.id):
        assigned = (
            await db_session.execute(select(PrewarmedProfile).where(PrewarmedProfile.assigned_spc_u == "7016002"))
        ).scalars().all()
        assert len(assigned) == 0


# ---------------------------------------------------------------------------
# AUD-018: OutcomeReviewRequest.published_post_url Validation
# ---------------------------------------------------------------------------


def test_aud018_outcome_review_url_validator_rejects_xss_schemes() -> None:
    ok_empty = OutcomeReviewRequest(decision="PUBLISHED", published_post_url="")
    assert ok_empty.published_post_url == ""

    ok_https = OutcomeReviewRequest(decision="PUBLISHED", published_post_url="https://sv.shopee.vn/share-video/abc")
    assert ok_https.published_post_url == "https://sv.shopee.vn/share-video/abc"

    for bad_url in ("javascript:alert(1)", "data:text/html,<script>alert(1)</script>", "vbscript:msgbox(1)"):
        with pytest.raises(ValidationError):
            OutcomeReviewRequest(decision="PUBLISHED", published_post_url=bad_url)


# ---------------------------------------------------------------------------
# AUD-033: Excel Formula Injection Neutralization + Real Alert Webhook Wiring
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_aud033_excel_formula_neutralization_and_webhook_alerts(
    create_verified_user: Any,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Excel formula neutralization
    xlsx_bytes = export_jobs_to_xlsx(
        [
            {
                "account_name": "=HYPERLINK(\"http://evil\",\"click\")",
                "video_id": "7412345678901234567",
                "shopee_product": "+1+1",
                "caption": "=== Sale 50% ===",
                "preset_mix": "-cmd",
                "scheduled_at": "@SUM(A1:A2)",
                "status": "SCHEDULED",
                "post_id": "",
                "idempotency_key": "\tkey",
            }
        ]
    )
    wb = load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
    ws = wb.active
    assert ws is not None
    assert ws.cell(row=2, column=1).value == "'=HYPERLINK(\"http://evil\",\"click\")"
    assert ws.cell(row=2, column=1).data_type == "s"
    assert ws.cell(row=2, column=3).value == "'+1+1"
    assert ws.cell(row=2, column=4).value == "'=== Sale 50% ==="
    assert ws.cell(row=2, column=5).value == "'-cmd"
    assert ws.cell(row=2, column=6).value == "'@SUM(A1:A2)"
    assert ws.cell(row=2, column=9).value == "'\tkey"

    # 2. Webhook notifier sends JSON via safe_http_request
    user, _, _ = await create_verified_user(email="aud033@example.com", plan_code="vip1")
    async with with_tenant_tx(db_session, user.id):
        db_session.add(
            UserSetting(
                user_id=user.id,
                key="alerts.webhook_url",
                value_json="https://hooks.example.com/svs-alert",
            )
        )
    await db_session.commit()

    sent_webhooks: list[dict[str, Any]] = []

    async def _fake_safe_http(method: str, url: str, **kwargs: Any) -> httpx.Response:
        sent_webhooks.append({"method": method, "url": url, "json_body": kwargs.get("json_body")})
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr("app.services.webhook_notifier.safe_http_request", _fake_safe_http)

    delivered = await send_alert_webhook(
        user.id,
        event="publish.failed",
        title="Publish Failed",
        message="Cover upload failed",
        level="ERROR",
    )
    assert delivered is True
    assert len(sent_webhooks) == 1
    assert sent_webhooks[0]["url"] == "https://hooks.example.com/svs-alert"
    assert sent_webhooks[0]["json_body"]["event"] == "publish.failed"


# ---------------------------------------------------------------------------
# AUD-038: Multi-PC sync_assets_on_connect Stale vid.asset_id Cleanup + Studio Fallback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_aud038_sync_assets_clears_stale_asset_id_and_studio_fallbacks(
    async_client: AsyncClient,
    create_verified_user: Any,
    db_session: AsyncSession,
) -> None:
    user, token, _ = await create_verified_user(email="aud038@example.com", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}

    async with with_tenant_tx(db_session, user.id):
        vid = TiktokVideo(
            user_id=user.id,
            video_id="7403800112233445566",
            description="Multi-PC video",
            local_status="MIXED",
            mix_status="MIXED",
            asset_id="src_038",
            latest_render_asset_id="rnd_038",
        )
        db_session.add(vid)
        db_session.add_all(
            [
                MediaAsset(user_id=user.id, asset_id="src_038", kind="SOURCE", device_machine_id="pc-A"),
                MediaAsset(user_id=user.id, asset_id="rnd_038", kind="RENDER", device_machine_id="pc-A"),
            ]
        )
        await db_session.flush()
        vid_pk = vid.id
    await db_session.commit()

    # Simulate Desktop pc-A reporting only rnd_038 present (src_038 deleted on disk!)
    hub = TunnelHub()

    async def _fake_dispatch(**kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "assets": {"rnd_038": 1024}}

    hub.dispatch = _fake_dispatch  # type: ignore[method-assign]
    summary = await hub.sync_assets_on_connect(
        user_id=user.id,
        machine_id="pc-A",
        session_factory=get_session_factory(),
    )
    assert summary["removed"] == 1

    db_session.expire_all()
    async with with_tenant_tx(db_session, user.id):
        refreshed = await db_session.get(TiktokVideo, vid_pk)
        assert refreshed is not None
        assert refreshed.asset_id == ""  # Stale source ID cleared!
        assert refreshed.latest_render_asset_id == "rnd_038"

    # Studio video listing falls back to latest_render_asset_id to resolve device_machine_id="pc-A"
    studio_res = await async_client.get("/api/v3/studio/videos", headers=headers)
    assert studio_res.status_code == 200
    items = studio_res.json()["items"]
    target = next(it for it in items if it["video_id"] == "7403800112233445566")
    assert target["asset_id"] == ""
    assert target["device_machine_id"] == "pc-A"


# ---------------------------------------------------------------------------
# AUD-039: Concurrent Publish Job Creation Serialized via pg_advisory_xact_lock
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_aud039_concurrent_create_publish_jobs_respect_daily_quota(
    async_client: AsyncClient,
    create_verified_user: Any,
    db_session: AsyncSession,
) -> None:
    user, token, _ = await create_verified_user(email="aud039@example.com", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}
    acc = await _seed_account(db_session, user.id, spc_u="7039001", daily_quota=1)

    async def _create_one(idx: int) -> int:
        res = await async_client.post(
            "/api/v3/publishing/jobs",
            headers=headers,
            json={
                "account_id": str(acc.id),
                "local_asset_id": f"asset_039_{idx}",
                "caption": f"Concurrent job {idx}",
                "products": [],
            },
        )
        return res.status_code

    statuses = await asyncio.gather(*[_create_one(i) for i in range(5)])
    assert statuses.count(201) == 1
    assert statuses.count(429) == 4
