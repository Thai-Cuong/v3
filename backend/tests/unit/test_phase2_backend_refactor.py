"""Phase 2 Verification Suite (`TC-R2.2` .. `TC-R2.9`) — Real PG16 + Real Redis + Exact-Branch Assertions."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import openpyxl
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session_factory, with_tenant_tx
from app.core.logging import StructuredJsonFormatter
from app.core.quota import vn_today
from app.core.redis_client import clear_desktop_online, get_redis_queue, set_desktop_online
from app.core.security import encrypt_secret
from app.main import app
from app.models.auth import User
from app.models.desktop import DesktopDevice
from app.models.matching import ProductMatch, ShopeeProduct
from app.models.publishing import PublishCampaign, PublishJob, PublishJobTransition
from app.models.shopee import ShopeeAccount
from app.models.studio import MediaAsset, MixPreset
from app.models.tiktok import DownloadJob, TiktokChannel, TiktokProduct, TiktokVideo, TiktokVideoProduct
from app.services.infra.egress_client import EgressClient, EgressResponse
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.tunnel_hub import TunnelHub
from app.services.infra.tunnel_proxy_client import TunnelProxyClient
from app.services.matching.pdp_fetcher import fetch_pdp_item_images, refresh_shopee_commissions
from app.services.publishing.executor import (
    VOD_BIZ_ID,
    PublishExecutor,
    get_wangsu_iv,
)
from app.services.publishing.sheets import generate_sheet_template_xlsx
from app.services.shopee.gateway_timeline import ShopeeGateway
from app.services.shopee.headers import HeaderGroup
from app.services.studio.auto_prepare_runner import run_prepare_single_video
from app.services.tiktok.crawler_service import TiktokCrawlerService
from app.workers.arq_settings import on_worker_shutdown, on_worker_startup
from app.workers.campaigns import run_daily_campaigns_tick
from app.workers.scheduler import (
    _resolve_worker_executor,
    execute_publish_job,
    run_publish_scheduler_tick,
    run_stale_recovery_tick,
)
from tests.conftest import UserFactory


def _encrypt_vod_token(plaintext: str, biz: int = VOD_BIZ_ID) -> str:
    raw = plaintext.encode("utf-8")
    pad_len = 16 - (len(raw) % 16)
    padded = raw + bytes([pad_len] * pad_len)
    key = f"shopee_vod_{biz:05d}".encode()
    enc = Cipher(algorithms.AES(key), modes.CBC(get_wangsu_iv())).encryptor()
    return base64.b64encode(enc.update(padded) + enc.finalize()).decode("ascii")


class _CaptureMixTunnel:
    """Captures all Desktop RPC calls and returns valid mix/download responses."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def is_online(self, user_id: uuid.UUID, machine_id: str) -> bool:
        return True

    def get_online_devices(self, user_id: str | uuid.UUID) -> list[dict[str, Any]]:
        return [{"machine_id": "pc-mix-1", "hostname": "PC-MIX"}]

    async def dispatch(
        self,
        *,
        user_id: uuid.UUID,
        action: str,
        payload: dict[str, Any],
        target_machine_id: str | None = None,
        timeout_sec: float = 30.0,
        **kwargs: Any,
    ) -> dict[str, Any]:
        self.calls.append({"action": action, "payload": payload, "machine": target_machine_id})
        if action == "mix":
            return {
                "ok": True,
                "output_asset_id": f"rnd_{uuid.uuid4().hex[:8]}",
                "output_path": "C:/renders/out.mp4",
                "file_size": 1024000,
                "duration_ms": 12000,
                "width": 576,
                "height": 1024,
                "md5": "abc123",
                "device_machine_id": target_machine_id or "pc-mix-1",
            }
        return {"ok": True}


async def _seed_shopee_account(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    name: str,
    spc_u: str,
    daily_quota: int = 10,
) -> ShopeeAccount:
    acc = ShopeeAccount(
        user_id=user_id,
        name=name,
        spc_u=spc_u,
        username=f"user_{spc_u}",
        cookie_raw_enc=encrypt_secret(f"SPC_U={spc_u}; SPC_ST=st_{spc_u}; SPC_F=f_{spc_u}; csrftoken=cs_{spc_u}"),
        cookie_whitelist_enc=encrypt_secret(f"SPC_U={spc_u}; SPC_ST=st_{spc_u}; SPC_F=f_{spc_u}; csrftoken=cs_{spc_u}"),
        has_spc_st=True,
        cookie_status="LIVE",
        egress_mode="pc_tunnel",
        device_profile_name=f"prof_{spc_u}",
        device_android_id="a1b2c3d4e5f60708",
        device_model="Pixel 8 Pro",
        daily_quota=daily_quota,
        enabled=True,
    )
    session.add(acc)
    await session.flush()
    return acc


# =============================================================================
# TC-R2.2: MixService SSOT merges FFmpeg settings across Studio, QuickRun, AutoPrepare
# =============================================================================


async def test_tc_r2_2_mix_service_ssot_ffmpeg_settings_across_all_3_flows(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, token, _ = await create_verified_user(email="r2_2_mix@test.local", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Save custom global FFmpeg settings via real PATCH /api/v3/settings
    patch_resp = await async_client.patch(
        "/api/v3/settings",
        headers=headers,
        json={
            "changes": {
                "ffmpeg.hw_accel": "nvenc",
                "ffmpeg.crf": 21,
                "ffmpeg.preset": "fast",
            }
        },
    )
    assert patch_resp.status_code == 200, patch_resp.text

    # 2. Seed device, channel, 3 downloaded videos, 1 preset (is_default=True), and MediaAssets
    async with with_tenant_tx(db_session, user.id):
        db_session.add(
            DesktopDevice(
                user_id=user.id,
                machine_id="pc-mix-1",
                hostname="PC-MIX",
                token_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                is_online=True,
            )
        )
        ch = TiktokChannel(user_id=user.id, handle="mix_ssot_ch", display_name="Mix Ch")
        db_session.add(ch)
        await db_session.flush()

        preset = MixPreset(
            user_id=user.id,
            name="DefaultMixV3",
            is_default=True,
            params_json={"speed": 1.05, "mirror": True, "hw_accel": "cpu", "crf": 28, "preset": "ultrafast"},
        )
        db_session.add(preset)
        await db_session.flush()

        vids = []
        for idx in (1, 2, 3):
            vid_id = f"740000000000000000{idx}"
            aid = f"src_mix_{idx}"
            v = TiktokVideo(
                user_id=user.id,
                channel_id=ch.id,
                video_id=vid_id,
                description=f"Video {idx}",
                local_status="DOWNLOADED",
                asset_id=aid,
            )
            db_session.add(v)
            db_session.add(
                MediaAsset(
                    user_id=user.id,
                    asset_id=aid,
                    kind="SOURCE",
                    device_machine_id="pc-mix-1",
                    byte_size=123456,
                )
            )
            vids.append(vid_id)
        await db_session.flush()
        preset_id = preset.id

    tunnel = _CaptureMixTunnel()
    realtime = RealtimeHub()
    app.state.tunnel_hub = tunnel
    app.state.realtime_hub = realtime
    try:
        # Flow 1: Studio (`POST /api/v3/studio/mix/apply-bulk`)
        r_studio = await async_client.post(
            "/api/v3/studio/mix/apply-bulk",
            headers=headers,
            json={
                "video_ids": [vids[0]],
                "preset_id": str(preset_id),
                "target_machine_id": "pc-mix-1",
            },
        )
        assert r_studio.status_code == 200, r_studio.text

        # Flow 2: QuickRun (`POST /api/v3/pipeline/quick-run`)
        r_quick = await async_client.post(
            "/api/v3/pipeline/quick-run",
            headers=headers,
            json={
                "video_id": vids[1],
                "preset_id": str(preset_id),
                "target_machine_id": "pc-mix-1",
            },
        )
        assert r_quick.status_code == 200, r_quick.text

        # Flow 3: AutoPrepare (`run_prepare_single_video`)
        async def _noop_emit(*args: Any, **kwargs: Any) -> None:
            return None

        await run_prepare_single_video(
            user=user,
            video_id=vids[2],
            target_machine_id="pc-mix-1",
            dl_sem=asyncio.Semaphore(2),
            mix_sem=asyncio.Semaphore(2),
            session_factory=get_session_factory(),
            tunnel=tunnel,  # type: ignore[arg-type]
            realtime=realtime,
            crawler=TiktokCrawlerService(),
            emit_progress=_noop_emit,
        )
    finally:
        app.state.tunnel_hub = None
        app.state.realtime_hub = None

    mix_calls = [c for c in tunnel.calls if c["action"] == "mix"]
    assert len(mix_calls) == 3, f"Expected 3 mix RPCs across Studio/QuickRun/AutoPrepare, got {len(mix_calls)}"
    for idx, call in enumerate(mix_calls, start=1):
        opts = call["payload"].get("options", {})
        assert opts.get("hw_accel") == "nvenc", f"Flow #{idx} missing hw_accel=nvenc: {opts}"
        assert opts.get("crf") == 21, f"Flow #{idx} missing crf=21: {opts}"
        assert opts.get("preset") == "fast", f"Flow #{idx} missing preset=fast: {opts}"


# =============================================================================
# TC-R2.3: PublishExecutor 5-Stage + Multi-PC target_machine_id + Redis presence in worker
# =============================================================================


async def test_tc_r2_3_worker_redis_presence_and_multi_pc_routing(
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, _, _ = await create_verified_user(email="r2_3_multipc@test.local", plan_code="vip1")
    redis_q = get_redis_queue()
    await clear_desktop_online(user.id, "pc-A", redis_client=redis_q)
    await set_desktop_online(user.id, "pc-B", hostname="PC-B", redis_client=redis_q)

    try:
        async with with_tenant_tx(db_session, user.id):
            acc = await _seed_shopee_account(db_session, user.id, name="MultiPC Acc", spc_u="920001")
            ch = TiktokChannel(user_id=user.id, handle="multipc_ch", display_name="MultiPC")
            db_session.add(ch)
            await db_session.flush()

            vid = TiktokVideo(
                user_id=user.id,
                channel_id=ch.id,
                video_id="7499000000000000001",
                description="Lib video",
                local_status="DOWNLOADED",
                asset_id="asset_lib_1",
            )
            db_session.add(vid)
            await db_session.flush()
            # Local-upload asset ONLY on pc-A (offline)
            db_session.add(
                MediaAsset(user_id=user.id, asset_id="up_local_only", kind="SOURCE", device_machine_id="pc-A", byte_size=9999)
            )
            # Library asset on BOTH pc-A (offline) and pc-B (online in Redis)
            db_session.add(
                MediaAsset(user_id=user.id, asset_id="asset_lib_1", kind="SOURCE", device_machine_id="pc-A", byte_size=9999)
            )
            db_session.add(
                MediaAsset(user_id=user.id, asset_id="asset_lib_1", kind="SOURCE", device_machine_id="pc-B", byte_size=9999)
            )

            local_job = PublishJob(
                user_id=user.id,
                account_id=acc.id,
                tiktok_video_id=None,
                local_asset_id="up_local_only",
                target_machine_id="pc-A",
                caption="Local upload strict PC",
                status="SCHEDULED",
                checkpoint="QUEUED",
                target_date=vn_today(),
                scheduled_at=datetime.now(UTC),
            )
            lib_job = PublishJob(
                user_id=user.id,
                account_id=acc.id,
                tiktok_video_id="7499000000000000001",
                local_asset_id="asset_lib_1",
                target_machine_id="pc-A",
                caption="Library fallback PC",
                status="SCHEDULED",
                checkpoint="QUEUED",
                target_date=vn_today(),
                scheduled_at=datetime.now(UTC),
            )
            db_session.add(local_job)
            db_session.add(lib_job)
            await db_session.flush()
            local_job_id = local_job.id
            lib_job_id = lib_job.id

        dispatched_rpcs: list[dict[str, Any]] = []

        class _FakeWorkerProxy(TunnelProxyClient):
            async def dispatch_tunnel_rpc(
                self,
                *,
                user_id: str | uuid.UUID,
                action: str,
                payload: dict[str, Any],
                target_machine_id: str | None = None,
                timeout_sec: float | None = None,
                message_id: str | None = None,
                correlation_id: str | None = None,
                job_id: str | None = None,
            ) -> dict[str, Any]:
                dispatched_rpcs.append({"action": action, "machine": target_machine_id})
                if action == "upload_cdn":
                    return {
                        "serviceid": "shopeeuss",
                        "video_url": "https://down-sp-vn.vod.susercontent.com/api/v4/11110124/mms/vid123.mp4",
                        "cover_url": "https://down-vn.img.susercontent.com/file/cov123",
                        "md5": "deadbeef",
                        "file_size": 9999,
                        "duration_ms": 10000,
                        "width": 576,
                        "height": 1024,
                    }
                return {"ok": True}

            async def emit_realtime_event(self, **kwargs: Any) -> bool:
                return True

        class _FakeGateway(ShopeeGateway):
            async def request(self, session: AsyncSession, user: User, **kwargs: Any) -> EgressResponse:  # type: ignore[override]
                url = str(kwargs.get("url", ""))
                if "vod/preupload" in url:
                    enc_ak = _encrypt_vod_token("AK_TEST")
                    body = {
                        "code": 0,
                        "data": {
                            "vid": "vid123",
                            "services": [
                                {
                                    "serviceid": "shopeeuss",
                                    "access_key": enc_ak,
                                    "secret_key": "SK_TEST",
                                    "bucket": "mms",
                                    "uploaddomain": "https://up.shopee.vn",
                                }
                            ],
                        },
                    }
                elif "biz/post/create" in url:
                    body = {"code": 0, "data": {"post_id": "99887766"}}
                else:
                    body = {"code": 0, "data": {"can_post": True, "extra_context": ""}}
                return EgressResponse(
                    status_code=200,
                    final_url=url,
                    headers={},
                    set_cookies=[],
                    body_bytes=json.dumps(body).encode("utf-8"),
                    elapsed_ms=5,
                )

        # Worker mode with EMPTY TunnelHub in RAM (exactly like separate worker container!)
        empty_ram_hub = TunnelHub()
        executor = PublishExecutor(
            execution_mode="worker",
            gateway=_FakeGateway(),
            tunnel_hub=empty_ram_hub,
            tunnel_proxy_client=_FakeWorkerProxy(),
            session_factory=get_session_factory(),
            vod_settle_delay_sec=0.0,
        )

        # (2) Local-upload-only job pinned to offline pc-A -> MUST transition to RETRY_WAIT / DESKTOP_OFFLINE
        res_local = await executor.execute_job(db_session, user_id=user.id, job_id=local_job_id, dry_run=False)
        assert res_local.ok is False
        assert res_local.status == "RETRY_WAIT"
        assert res_local.error_code == "DESKTOP_OFFLINE"
        assert dispatched_rpcs == [], "Local-upload job must NOT dispatch to pc-B!"

        # (3) Library job pinned to offline pc-A -> MUST discover pc-B via Redis, fallback & record transition note
        res_lib = await executor.execute_job(db_session, user_id=user.id, job_id=lib_job_id, dry_run=False)
        assert res_lib.ok is True, res_lib
        assert res_lib.status == "PUBLISHED"
        upload_calls = [c for c in dispatched_rpcs if c["action"] == "upload_cdn"]
        assert len(upload_calls) == 1
        assert upload_calls[0]["machine"] == "pc-B"

        async with with_tenant_tx(db_session, user.id):
            transitions = (
                await db_session.execute(
                    select(PublishJobTransition).where(
                        PublishJobTransition.user_id == user.id,
                        PublishJobTransition.job_id == lib_job_id,
                    )
                )
            ).scalars().all()
            assert any("pc-A" in t.note and "pc-B" in t.note for t in transitions), (
                f"Expected fallback note mentioning pc-A -> pc-B in transitions: {[t.note for t in transitions]}"
            )
    finally:
        await clear_desktop_online(user.id, "pc-B", redis_client=redis_q)


# =============================================================================
# TC-R2.4: Campaign Cron Idempotency & Blocking Suspended / Expired Users
# =============================================================================


async def test_tc_r2_4_daily_campaign_cron_idempotent_and_skips_blocked_users(
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    active_user, _, _ = await create_verified_user(email="r2_4_active@test.local", plan_code="vip1")
    suspended_user, _, _ = await create_verified_user(email="r2_4_susp@test.local", plan_code="vip1")
    expired_user, _, _ = await create_verified_user(email="r2_4_exp@test.local", plan_code="vip1")

    # Mark suspended & hard-expired (trial/free expired > 30d or hard-expired free)
    u_susp = await db_session.get(User, suspended_user.id)
    assert u_susp is not None
    u_susp.is_suspended = True
    u_exp = await db_session.get(User, expired_user.id)
    assert u_exp is not None
    u_exp.plan_code = "free"
    u_exp.plan_expires_at = datetime.now(UTC) - timedelta(days=5)
    await db_session.commit()

    camp_ids: dict[str, uuid.UUID] = {}
    for label, usr, spc in (
        ("active", active_user, "930001"),
        ("susp", suspended_user, "930002"),
        ("exp", expired_user, "930003"),
    ):
        async with with_tenant_tx(db_session, usr.id):
            acc = await _seed_shopee_account(db_session, usr.id, name=f"Acc {label}", spc_u=spc, daily_quota=5)
            ch = TiktokChannel(user_id=usr.id, handle=f"ch_{label}", display_name=label)
            db_session.add(ch)
            await db_session.flush()
            for idx in range(3):
                db_session.add(
                    TiktokVideo(
                        user_id=usr.id,
                        channel_id=ch.id,
                        video_id=f"7410000{spc}{idx}",
                        description=f"Vid {idx}",
                        local_status="MIXED",
                        asset_id=f"as_{label}_{idx}",
                    )
                )
            camp = PublishCampaign(
                user_id=usr.id,
                name=f"Camp {label}",
                account_id=acc.id,
                channel_handles_json=[f"ch_{label}"],
                daily_quota=2,
                start_time_hhmm="08:00",
                end_time_hhmm="22:00",
                jitter_minutes=5,
                enabled=True,
            )
            db_session.add(camp)
            await db_session.flush()
            camp_ids[label] = camp.id

    ctx = {"session_factory": get_session_factory(), "redis_queue": get_redis_queue()}
    today = vn_today()
    res1, res2 = await asyncio.gather(
        run_daily_campaigns_tick(ctx, target_date=today),
        run_daily_campaigns_tick(ctx, target_date=today),
    )

    assert (res1["jobs_created"] + res2["jobs_created"]) == 2

    async with with_tenant_tx(db_session, active_user.id):
        active_jobs = (
            await db_session.execute(
                select(PublishJob).where(PublishJob.user_id == active_user.id)
            )
        ).scalars().all()
        active_camp = await db_session.get(PublishCampaign, camp_ids["active"])
        assert len(active_jobs) == 2
        assert active_camp is not None and active_camp.last_scheduled_date == today

    for blocked_u in (suspended_user, expired_user):
        async with with_tenant_tx(db_session, blocked_u.id):
            cnt = int(
                (
                    await db_session.execute(
                        select(func.count(PublishJob.id)).where(PublishJob.user_id == blocked_u.id)
                    )
                ).scalar_one()
                or 0
            )
            assert cnt == 0


# =============================================================================
# TC-R2.5: Excel Import/Export Preserves `preset_id`
# =============================================================================


async def test_tc_r2_5_excel_import_export_preserves_preset_id(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, token, _ = await create_verified_user(email="r2_5_excel@test.local", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}

    async with with_tenant_tx(db_session, user.id):
        await _seed_shopee_account(db_session, user.id, name="ShopExcel", spc_u="940001")
        preset = MixPreset(user_id=user.id, name="PresetProV3", params_json={"speed": 1.1})
        db_session.add(preset)
        await db_session.flush()
        preset_id = preset.id

    # Build real .xlsx workbook from template and insert a row using PresetProV3
    tpl_bytes = generate_sheet_template_xlsx(account_names=["ShopExcel"], preset_names=["PresetProV3"])
    wb = openpyxl.load_workbook(io.BytesIO(tpl_bytes))
    ws = wb.active
    assert ws is not None
    # Clear example rows (row 2+) and write exact test row
    if ws.max_row >= 2:
        ws.delete_rows(2, ws.max_row - 1)
    sched_str = (datetime.now(UTC) + timedelta(hours=4)).strftime("%Y-%m-%d %H:%M")
    ws.append(
        [
            "ShopExcel",
            "local_excel_asset_1",
            "111222:333444",
            "Excel preset roundtrip",
            "PresetProV3",
            sched_str,
            "excel-idem-preset-1",
        ]
    )
    buf = io.BytesIO()
    wb.save(buf)
    xlsx_payload = buf.getvalue()

    imp_resp = await async_client.post(
        "/api/v3/publishing/sheets/import",
        headers=headers,
        files={
            "file": (
                "schedule.xlsx",
                xlsx_payload,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert imp_resp.status_code == 200, imp_resp.text
    imp_data = imp_resp.json()
    assert imp_data["created_count"] == 1
    created_job_id = uuid.UUID(imp_data["jobs"][0]["id"])
    assert imp_data["jobs"][0]["preset_id"] == str(preset_id)

    async with with_tenant_tx(db_session, user.id):
        job_row = await db_session.get(PublishJob, created_job_id)
        assert job_row is not None
        assert job_row.preset_id == preset_id

    exp_resp = await async_client.post("/api/v3/publishing/sheets/export", headers=headers, json={})
    assert exp_resp.status_code == 200
    exp_wb = openpyxl.load_workbook(io.BytesIO(exp_resp.content))
    exp_ws = exp_wb.active
    assert exp_ws is not None
    rows = list(exp_ws.iter_rows(values_only=True))
    assert len(rows) >= 2
    header_row = [str(c or "").strip().lower() for c in rows[0]]
    preset_col = next(i for i, h in enumerate(header_row) if "preset" in h)
    assert rows[1][preset_col] == "PresetProV3"


# =============================================================================
# TC-R2.6: `GET /api/v3/tasks` Read-Only & `run_stale_recovery_tick` Recovers `download_jobs`
# =============================================================================


async def test_tc_r2_6_tasks_readonly_and_stale_download_recovery(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, token, _ = await create_verified_user(email="r2_6_tasks@test.local", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}

    stale_ts = datetime.now(UTC) - timedelta(minutes=45)
    async with with_tenant_tx(db_session, user.id):
        ch = TiktokChannel(user_id=user.id, handle="stale_dl_ch", display_name="Stale")
        db_session.add(ch)
        await db_session.flush()
        db_session.add(
            TiktokVideo(
                user_id=user.id,
                channel_id=ch.id,
                video_id="7450000000000000001",
                description="Stale video",
                local_status="REMOTE",
            )
        )
        await db_session.flush()
        dl = DownloadJob(
            user_id=user.id,
            video_id="7450000000000000001",
            device_machine_id="pc-stale-1",
            status="DOWNLOADING",
            created_at=stale_ts,
            updated_at=stale_ts,
        )
        db_session.add(dl)
        await db_session.flush()
        dl_id = dl.id

    # 1. GET /api/v3/tasks MUST be strictly read-only (must NOT mutate DB status)
    tasks_resp = await async_client.get("/api/v3/tasks", headers=headers)
    assert tasks_resp.status_code == 200, tasks_resp.text

    async with with_tenant_tx(db_session, user.id):
        dl_after_get = await db_session.get(DownloadJob, dl_id)
        assert dl_after_get is not None
        assert dl_after_get.status == "DOWNLOADING"

    # 2. run_stale_recovery_tick MUST recover the stale download_job to FAILED
    rec = await run_stale_recovery_tick({"session_factory": get_session_factory()}, background_stale_minutes=30)
    assert rec["download_recovered"] >= 1

    db_session.expire_all()
    async with with_tenant_tx(db_session, user.id):
        dl_after_rec = await db_session.get(DownloadJob, dl_id)
        assert dl_after_rec is not None
        assert dl_after_rec.status == "FAILED"


# =============================================================================
# TC-R2.7: Pooled TunnelProxyClient, Dynamic `_job_id`, and Immediate Lease Release on BOTH Deferred Branches
# =============================================================================


async def test_tc_r2_7_worker_pooled_proxy_dynamic_job_id_and_deferred_lease_release(
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    # (1) Pooled TunnelProxyClient lifecycle across startup -> executor -> shutdown
    worker_ctx: dict[str, Any] = {"session_factory": get_session_factory()}
    await on_worker_startup(worker_ctx)
    pooled_proxy = worker_ctx["tunnel_proxy_client"]
    assert isinstance(pooled_proxy, TunnelProxyClient)
    exec_from_ctx = _resolve_worker_executor(worker_ctx)
    assert exec_from_ctx._tunnel_proxy_client is pooled_proxy

    # Force client pool instantiation so aclose() closes a real httpx.AsyncClient
    _ = pooled_proxy._get_client("http://127.0.0.1:8000")
    assert pooled_proxy.is_closed is False
    await on_worker_shutdown(worker_ctx)
    assert pooled_proxy.is_closed is True

    # Re-init DB/Redis after on_worker_shutdown so rest of test runs cleanly
    await on_worker_startup(worker_ctx)
    try:
        user, _, _ = await create_verified_user(email="r2_7_worker@test.local", plan_code="vip1")
        user_conc, _, _ = await create_verified_user(email="r2_7_conc@test.local", plan_code="vip1")
        due_at = datetime.now(UTC) - timedelta(minutes=5)

        # User 1: acc1 has an active RUNNING job + 1 due job (triggers deferred_account_busy);
        # acc2 has a RETRY_WAIT job with attempt_count=2 (tests dynamic _job_id :a2).
        async with with_tenant_tx(db_session, user.id):
            acc1 = await _seed_shopee_account(db_session, user.id, name="WAcc1", spc_u="950001")
            acc2 = await _seed_shopee_account(db_session, user.id, name="WAcc2", spc_u="950002")

            j1_running = PublishJob(
                user_id=user.id,
                account_id=acc1.id,
                local_asset_id="a1_run",
                caption="j1_run",
                status="RUNNING",
                checkpoint="CLAIMED",
                attempt_count=1,
                lease_token=uuid.uuid4(),
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
                target_date=vn_today(),
                scheduled_at=due_at - timedelta(minutes=1),
            )
            j1_busy = PublishJob(
                user_id=user.id,
                account_id=acc1.id,
                local_asset_id="a1b",
                caption="j1b",
                status="SCHEDULED",
                checkpoint="QUEUED",
                attempt_count=0,
                target_date=vn_today(),
                scheduled_at=due_at,
            )
            j2 = PublishJob(
                user_id=user.id,
                account_id=acc2.id,
                local_asset_id="a2",
                caption="j2",
                status="RETRY_WAIT",
                checkpoint="CLAIMED",
                attempt_count=2,
                next_retry_at=due_at + timedelta(seconds=1),
                target_date=vn_today(),
                scheduled_at=due_at + timedelta(seconds=1),
            )
            db_session.add_all([j1_running, j1_busy, j2])
            await db_session.flush()
            j1_busy_id, j2_id = j1_busy.id, j2.id

        # User 2: publish.max_concurrency=1 with 2 due jobs across 2 accounts (tests :a1 & deferred_user_concurrency)
        from app.models.publishing import UserSetting

        async with with_tenant_tx(db_session, user_conc.id):
            db_session.add(
                UserSetting(
                    user_id=user_conc.id,
                    key="publish.max_concurrency",
                    value_json=1,
                )
            )
            u2_acc1 = await _seed_shopee_account(db_session, user_conc.id, name="W2Acc1", spc_u="950003")
            u2_acc2 = await _seed_shopee_account(db_session, user_conc.id, name="W2Acc2", spc_u="950004")
            j1 = PublishJob(
                user_id=user_conc.id,
                account_id=u2_acc1.id,
                local_asset_id="a1",
                caption="j1",
                status="RETRY_WAIT",
                checkpoint="CLAIMED",
                attempt_count=1,
                next_retry_at=due_at,
                target_date=vn_today(),
                scheduled_at=due_at,
            )
            j3_conc = PublishJob(
                user_id=user_conc.id,
                account_id=u2_acc2.id,
                local_asset_id="a3",
                caption="j3",
                status="SCHEDULED",
                checkpoint="QUEUED",
                attempt_count=0,
                target_date=vn_today(),
                scheduled_at=due_at + timedelta(seconds=2),
            )
            db_session.add_all([j1, j3_conc])
            await db_session.flush()
            j1_id, j3_conc_id = j1.id, j3_conc.id

        enqueued_ids: list[str] = []

        class _FakeArqPool:
            async def enqueue_job(self, fn_name: str, *args: Any, _job_id: str = "", **kwargs: Any) -> str:
                enqueued_ids.append(_job_id)
                return _job_id

        tick_ctx = {
            "session_factory": get_session_factory(),
            "redis": _FakeArqPool(),
            "tunnel_proxy_client": worker_ctx["tunnel_proxy_client"],
        }
        summary = await run_publish_scheduler_tick(tick_ctx, max_rows=10)

        # (2) Dynamic _job_id includes attempt_count (`:a1`, `:a2`) + deferred_user_concurrency releases lease
        assert f"pub:{j1_id}:a1" in enqueued_ids
        assert f"pub:{j2_id}:a2" in enqueued_ids
        assert summary["deferred_user_concurrency"] == 1

        db_session.expire_all()
        async with with_tenant_tx(db_session, user_conc.id):
            row_conc = await db_session.get(PublishJob, j3_conc_id)
            assert row_conc is not None
            assert row_conc.lease_token is None and row_conc.lease_expires_at is None

        # (3) Trigger exact `deferred_account_busy` race (job leased by pick, then account becomes RUNNING)
        from unittest.mock import AsyncMock, patch

        async with with_tenant_tx(db_session, user.id):
            row_busy_seed = await db_session.get(PublishJob, j1_busy_id)
            assert row_busy_seed is not None
            row_busy_seed.lease_token = uuid.uuid4()
            row_busy_seed.lease_expires_at = datetime.now(UTC) + timedelta(seconds=120)
            await db_session.flush()

        with patch(
            "app.workers.scheduler.call_get_runnable_publish_jobs",
            new=AsyncMock(return_value=[{"id": j1_busy_id, "user_id": user.id, "attempt_count": 0}]),
        ):
            busy_summary = await run_publish_scheduler_tick(tick_ctx, max_rows=10)
        assert busy_summary["deferred_account_busy"] == 1

        db_session.expire_all()
        async with with_tenant_tx(db_session, user.id):
            row_busy = await db_session.get(PublishJob, j1_busy_id)
            assert row_busy is not None
            assert row_busy.lease_token is None and row_busy.lease_expires_at is None
    finally:
        await worker_ctx["tunnel_proxy_client"].aclose()


# =============================================================================
# TC-R2.8: `matcher_engine` Keeps SIGNED_MOBILE (AUD-010) & Removes Hardcoded device_id
# =============================================================================


async def test_tc_r2_8_matcher_signed_mobile_and_no_hardcoded_pdp_device_id(
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, _, _ = await create_verified_user(email="r2_8_match@test.local", plan_code="vip1")
    async with with_tenant_tx(db_session, user.id):
        acc = await _seed_shopee_account(db_session, user.id, name="MatchAcc", spc_u="960001")
        acc.device_android_id = ""
        acc.device_model = ""
        await db_session.flush()

    captured_comm_headers: list[HeaderGroup] = []

    class _SpyGateway(ShopeeGateway):
        async def request(self, session: AsyncSession, user: User, **kwargs: Any) -> EgressResponse:  # type: ignore[override]
            captured_comm_headers.append(kwargs["header_group"])
            return EgressResponse(
                status_code=200,
                final_url=str(kwargs["url"]),
                headers={},
                set_cookies=[],
                body_bytes=json.dumps({"code": 0, "data": {"items": []}}).encode("utf-8"),
                elapsed_ms=3,
            )

    await refresh_shopee_commissions(
        _SpyGateway(),
        db_session,
        user,
        acc,
        [("123456789", "987654")],
    )
    assert captured_comm_headers == [HeaderGroup.SIGNED_MOBILE]

    captured_pdp_headers: list[tuple[str, str]] = []

    class _SpyEgress(EgressClient):
        async def request(self, **kwargs: Any) -> EgressResponse:  # type: ignore[override]
            captured_pdp_headers.extend(kwargs["headers"])
            return EgressResponse(
                status_code=200,
                final_url=str(kwargs["url"]),
                headers={},
                set_cookies=[],
                body_bytes=json.dumps({"data": {"item": {"images": ["img1"]}}}).encode("utf-8"),
                elapsed_ms=3,
            )

    pdp_gw = ShopeeGateway(egress_client=_SpyEgress())
    imgs = await fetch_pdp_item_images(pdp_gw, user, acc, shop_id="987654", item_id="123456789")
    assert len(imgs) == 1
    serialized_hdrs = " ".join(f"{k}:{v}" for k, v in captured_pdp_headers)
    assert "95352996d50ca3be" not in serialized_hdrs
    assert "SM-S908U1" not in serialized_hdrs
    assert "client-info:" in serialized_hdrs.lower()


# =============================================================================
# TC-R2.9: Matching Advisory Lock (max 5), Side-Effect Rollback Boundary & correlation_id/job_id Propagation
# =============================================================================


async def test_tc_r2_9_matching_advisory_lock_rollback_boundary_and_correlation_propagation(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, token, _ = await create_verified_user(email="r2_9_uow@test.local", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}

    # (1) Matching Advisory Lock across concurrent `confirm` + `save/replace` (exact 5 CONFIRMED, never > 5)
    async with with_tenant_tx(db_session, user.id):
        ch = TiktokChannel(user_id=user.id, handle="lock_ch", display_name="Lock")
        db_session.add(ch)
        await db_session.flush()
        vid = TiktokVideo(
            user_id=user.id,
            channel_id=ch.id,
            video_id="7460000000000000001",
            description="v",
            local_status="DOWNLOADED",
            asset_id="asset_trace_9",
        )
        db_session.add(vid)
        await db_session.flush()
        db_session.add(
            MediaAsset(
                user_id=user.id,
                asset_id="asset_trace_9",
                kind="SOURCE",
                device_machine_id="pc-trace-1",
                byte_size=12345,
            )
        )
        tp = TiktokProduct(user_id=user.id, product_id="tkp_lock_1", title="Lock Prod")
        db_session.add(tp)
        await db_session.flush()
        db_session.add(TiktokVideoProduct(user_id=user.id, video_id=vid.video_id, product_id=tp.product_id))

        match_ids: list[uuid.UUID] = []
        save_items_payload: list[dict[str, Any]] = []
        for idx in range(7):
            sp = ShopeeProduct(
                user_id=user.id,
                external_id=f"660000{idx}:550000{idx}",
                item_id=f"550000{idx}",
                shop_id=f"660000{idx}",
                title=f"Shopee Prod {idx}",
            )
            db_session.add(sp)
            await db_session.flush()
            save_items_payload.append(
                {
                    "item_id": f"550000{idx}",
                    "shop_id": f"660000{idx}",
                    "title": f"Shopee Prod {idx}",
                }
            )
            pm = ProductMatch(
                user_id=user.id,
                tiktok_product_id=tp.id,
                shopee_product_id=sp.id,
                status="CONFIRMED" if idx < 4 else "REVIEW",
                confidence=0.9,
            )
            db_session.add(pm)
            await db_session.flush()
            match_ids.append(pm.id)
        tp_uuid = tp.id
        acc = await _seed_shopee_account(db_session, user.id, name="TraceAcc", spc_u="970001")
        acc_id = acc.id

    # 1a. Saving 6 items via PUT /matches MUST be blocked with exact 409 MATCH_LIMIT_REACHED
    over_limit_resp = await async_client.put(
        f"/api/v3/matching/products/{tp_uuid}/matches",
        headers=headers,
        json={"items": save_items_payload[:6]},
    )
    assert over_limit_resp.status_code == 409, over_limit_resp.text
    assert over_limit_resp.json()["error"]["code"] == "MATCH_LIMIT_REACHED"

    # 1b. Race concurrent confirm (5th & 6th matches) AND save-matches (valid 5 items) under shared advisory lock
    c1, c2, s1 = await asyncio.gather(
        async_client.post("/api/v3/matching/confirm", headers=headers, json={"match_id": str(match_ids[4])}),
        async_client.post("/api/v3/matching/confirm", headers=headers, json={"match_id": str(match_ids[5])}),
        async_client.put(
            f"/api/v3/matching/products/{tp_uuid}/matches",
            headers=headers,
            json={"items": save_items_payload[:5]},
        ),
    )
    assert s1.status_code == 200, s1.text
    assert s1.json()["confirmed_count"] == 5
    for resp in (c1, c2):
        assert resp.status_code in (200, 409), resp.text
        if resp.status_code == 409:
            assert resp.json()["error"]["code"] == "MATCH_LIMIT_REACHED"
    # At least one of the 2 confirms MUST be rejected once 5 are confirmed
    assert 409 in (c1.status_code, c2.status_code)

    async with with_tenant_tx(db_session, user.id):
        confirmed_cnt = int(
            (
                await db_session.execute(
                    select(func.count(ProductMatch.id)).where(
                        ProductMatch.user_id == user.id,
                        ProductMatch.tiktok_product_id == tp_uuid,
                        ProductMatch.status == "CONFIRMED",
                    )
                )
            ).scalar_one()
            or 0
        )
        assert confirmed_cnt == 5, f"Expected exact 5 CONFIRMED after advisory-locked race, got {confirmed_cnt}"

    # (2) Transaction / Side-Effect Boundary: real post-write rollback MUST leave DB unchanged & emit 0 realtime events
    from app.schemas.publishing import OutcomeReviewRequest
    from app.services.publishing.job_service import outcome_review_customer_publish_job

    async with with_tenant_tx(db_session, user.id):
        rollback_job = PublishJob(
            user_id=user.id,
            account_id=acc_id,
            tiktok_video_id="7460000000000000001",
            local_asset_id="asset_trace_9",
            caption="Rollback UoW test",
            status="OUTCOME_UNKNOWN",
            checkpoint="PUBLISH_SENT",
            target_date=vn_today(),
            scheduled_at=datetime.now(UTC),
        )
        db_session.add(rollback_job)
        await db_session.flush()
        rollback_job_id = rollback_job.id

    emitted_events: list[tuple[str, dict[str, Any]]] = []

    class _SpyRealtimeHub(RealtimeHub):
        async def emit(self, user_id: uuid.UUID, event: str, data: dict[str, Any]) -> int:
            emitted_events.append((event, data))
            return 1

    spy_rt = _SpyRealtimeHub()
    orig_flush = db_session.flush
    flush_calls = 0

    async def _fail_after_mutation(*args: Any, **kwargs: Any) -> Any:
        nonlocal flush_calls
        flush_calls += 1
        # Let mutation write execute inside tx, then fail before commit to force genuine rollback
        await orig_flush(*args, **kwargs)
        raise RuntimeError("simulated DB failure right before commit")

    db_session.flush = _fail_after_mutation  # type: ignore[method-assign]
    try:
        try:
            await outcome_review_customer_publish_job(
                db_session,
                current_user=user,
                job_id=str(rollback_job_id),
                payload=OutcomeReviewRequest(decision="PUBLISHED", post_id="post_rollback_1"),
                gc_tunnel=TunnelHub(),
                realtime_hub=spy_rt,
            )
            raise AssertionError("Expected RuntimeError from simulated commit/flush failure")
        except RuntimeError as exc:
            assert "simulated DB failure" in str(exc)
    finally:
        db_session.flush = orig_flush  # type: ignore[method-assign]

    assert flush_calls >= 1
    assert emitted_events == [], f"Side-effect leaked on rolled-back tx: {emitted_events}"
    db_session.expire_all()
    async with with_tenant_tx(db_session, user.id):
        after_rb = await db_session.get(PublishJob, rollback_job_id)
        assert after_rb is not None
        assert after_rb.status == "OUTCOME_UNKNOWN"

    # (3) End-to-end X-Request-Id: req-trace-123 -> API QuickRun -> Worker execute_publish_job -> /internal/tunnel/dispatch -> Desktop WS + JSON log
    enqueued_worker_calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    class _SpyArqPool:
        async def enqueue_job(self, *args: Any, **kwargs: Any) -> str:
            enqueued_worker_calls.append((args, kwargs))
            return str(kwargs.get("_job_id", "ok"))

    app.state.arq_pool = _SpyArqPool()
    try:
        qr_resp = await async_client.post(
            "/api/v3/pipeline/quick-run",
            headers={**headers, "X-Request-Id": "req-trace-123"},
            json={
                "video_id": "7460000000000000001",
                "account_id": str(acc_id),
                "target_machine_id": "pc-trace-1",
            },
        )
        assert qr_resp.status_code == 200, qr_resp.text
        assert qr_resp.headers.get("X-Request-Id") == "req-trace-123"
        traced_job_id = str(qr_resp.json()["publish_job_id"])
    finally:
        app.state.arq_pool = None

    assert len(enqueued_worker_calls) == 1
    assert enqueued_worker_calls[0][1].get("correlation_id") == "req-trace-123"

    sent_frames: list[dict[str, Any]] = []

    class _FakeDesktopWS:
        async def send_json(self, frame: dict[str, Any]) -> None:
            sent_frames.append(frame)
            if frame.get("action") == "upload_cdn":
                hub.handle_message(
                    user.id,
                    "pc-trace-1",
                    {
                        "id": frame["id"],
                        "ok": True,
                        "data": {
                            "serviceid": "shopeeuss",
                            "video_url": "https://down-sp-vn.vod.susercontent.com/api/v4/11110124/mms/trace9.mp4",
                            "cover_url": "https://down-vn.img.susercontent.com/file/cov_trace9",
                            "md5": "abc9",
                            "file_size": 12345,
                            "duration_ms": 10000,
                            "width": 576,
                            "height": 1024,
                        },
                    },
                )
            else:
                hub.handle_message(user.id, "pc-trace-1", {"id": frame["id"], "ok": True, "data": {}})

    class _TraceGateway(ShopeeGateway):
        async def request(self, session: AsyncSession, user: User, **kwargs: Any) -> EgressResponse:  # type: ignore[override]
            url = str(kwargs.get("url", ""))
            if "vod/preupload" in url:
                body: dict[str, Any] = {
                    "code": 0,
                    "data": {
                        "vid": "trace9",
                        "services": [
                            {
                                "serviceid": "shopeeuss",
                                "access_key": _encrypt_vod_token("AK_TRACE"),
                                "secret_key": "SK_TRACE",
                                "bucket": "mms",
                                "uploaddomain": "https://up.shopee.vn",
                            }
                        ],
                    },
                }
            elif "biz/post/create" in url:
                body = {"code": 0, "data": {"post_id": "post_trace_999"}}
            else:
                body = {"code": 0, "data": {"can_post": True, "extra_context": ""}}
            return EgressResponse(
                status_code=200,
                final_url=url,
                headers={},
                set_cookies=[],
                body_bytes=json.dumps(body).encode("utf-8"),
                elapsed_ms=2,
            )

    hub = TunnelHub()
    captured_json_logs: list[dict[str, Any]] = []

    class _JsonLogCapture(logging.Handler):
        def __init__(self) -> None:
            super().__init__(level=logging.INFO)
            self._fmt = StructuredJsonFormatter()

        def emit(self, record: logging.LogRecord) -> None:
            captured_json_logs.append(json.loads(self._fmt.format(record)))

    log_handler = _JsonLogCapture()
    tunnel_logger = logging.getLogger("app.services.infra.tunnel_hub")
    tunnel_logger.addHandler(log_handler)

    await hub.register(user_id=user.id, machine_id="pc-trace-1", hostname="PC-TRACE", websocket=_FakeDesktopWS())  # type: ignore[arg-type]
    app.state.tunnel_hub = hub
    proxy = TunnelProxyClient(
        base_url="http://testserver",
        transport=httpx.ASGITransport(app=app),
    )
    try:
        worker_exec = PublishExecutor(
            execution_mode="worker",
            gateway=_TraceGateway(),
            tunnel_proxy_client=proxy,
            session_factory=get_session_factory(),
            vod_settle_delay_sec=0.0,
        )
        worker_res = await execute_publish_job(
            {
                "session_factory": get_session_factory(),
                "publish_executor": worker_exec,
                "tunnel_proxy_client": proxy,
            },
            traced_job_id,
            str(user.id),
            correlation_id=enqueued_worker_calls[0][1]["correlation_id"],
        )
        assert worker_res["ok"] is True, worker_res
        assert worker_res["status"] == "PUBLISHED"

        upload_frames = [f for f in sent_frames if f.get("action") == "upload_cdn"]
        assert len(upload_frames) == 1
        assert upload_frames[0].get("correlation_id") == "req-trace-123"
        assert upload_frames[0].get("job_id") == traced_job_id

        assert any(
            entry.get("correlation_id") == "req-trace-123" and entry.get("job_id") == traced_job_id
            for entry in captured_json_logs
        ), f"Missing correlation_id/job_id in structured JSON logs: {captured_json_logs}"
    finally:
        tunnel_logger.removeHandler(log_handler)
        await proxy.aclose()
        hub.unregister(user.id, "pc-trace-1")
        app.state.tunnel_hub = None
