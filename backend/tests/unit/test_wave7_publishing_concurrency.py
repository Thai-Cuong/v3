"""Wave 7 Unit & Integration Tests: W7-5 Publishing Pro Workflow & W7-6 Settings + Dynamic Concurrency.

Covers TC-W7.7 and TC-W7.10 on real PG16 (FORCE RLS) + Redis DB 1.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.ws import _background_sync_assets
from app.core.database import get_session_factory, with_tenant_tx
from app.core.quota import VN_TZ, vn_today
from app.main import app
from app.models.publishing import PublishJob
from app.models.shopee import ShopeeAccount
from app.models.tiktok import TiktokChannel, TiktokVideo
from app.services.infra.realtime_hub import RealtimeHub
from app.services.publishing.caption_builder import MAX_SHOPEE_CAPTION_LENGTH, build_publish_caption
from app.services.publishing.executor import PublishExecutionResult, PublishExecutor
from app.services.publishing.sheets import parse_csv_bytes
from app.workers.scheduler import execute_publish_job, run_publish_scheduler_tick
from tests.conftest import UserFactory


async def _seed_account_and_mixed_videos(
    db_session: AsyncSession,
    user_id: uuid.UUID,
    *,
    account_name: str,
    spc_u: str,
    channel_handle: str,
    video_count: int = 4,
    daily_quota: int = 3,
) -> tuple[ShopeeAccount, list[TiktokVideo]]:
    async with with_tenant_tx(db_session, user_id):
        acc = ShopeeAccount(
            user_id=user_id,
            name=account_name,
            spc_u=spc_u,
            username=f"u_{spc_u}",
            cookie_status="LIVE",
            daily_quota=daily_quota,
            enabled=True,
        )
        ch = TiktokChannel(user_id=user_id, handle=channel_handle, display_name=f"Channel {channel_handle}")
        db_session.add_all([acc, ch])
        await db_session.flush()

        videos: list[TiktokVideo] = []
        for idx in range(1, video_count + 1):
            vid = TiktokVideo(
                user_id=user_id,
                channel_id=ch.id,
                video_id=f"{spc_u}{idx:04d}",
                description=f"Mô tả gốc video {idx}",
                local_status="MIXED",
                mix_status="MIXED",
                asset_id=f"src_{spc_u}_{idx}",
                latest_render_asset_id=f"rnd_{spc_u}_{idx}",
            )
            db_session.add(vid)
            videos.append(vid)
        await db_session.flush()
    await db_session.commit()
    return acc, videos


# =============================================================================
# TC-W7.7 — Preview Slots, Auto-Schedule Campaign, Reschedule Caption, Batch Jobs, Caption Aliases
# =============================================================================


async def test_w7_7_preview_slots_campaigns_reschedule_caption_batch_and_aliases(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    # 1. Caption variable aliases ({product_name}, {video_desc}, {hashtags})
    rendered = build_publish_caption(
        "{product_name} | {video_desc} {hashtags}",
        product_title="Áo Khoác Dù Unisex",
        video_caption="Review mặc thử siêu đẹp",
        hashtags="#shopeevideo #review",
    )
    assert rendered == "Áo Khoác Dù Unisex | Review mặc thử siêu đẹp #shopeevideo #review"
    assert "{product_name}" not in rendered and "{video_desc}" not in rendered

    csv_raw = (
        b"tai_khoan,nguon_video,san_pham_shopee,caption,preset_mix,thoi_gian_dang\n"
        b"Shop Alias,7439011111111111111,,{product_name} {video_desc} {hashtags},KHONG_MIX,NGAY\n"
    )
    rep = parse_csv_bytes(csv_raw, known_accounts={"Shop Alias"}, default_hashtags="#shopeevideo")
    assert rep.valid_rows == 1
    assert "{product_name}" not in rep.rows[0].caption
    assert "{video_desc}" not in rep.rows[0].caption

    user_a, token_a, _ = await create_verified_user(email="w7_pub_a@test.local", plan_code="vip2")
    headers_a = {"Authorization": f"Bearer {token_a}"}
    acc_a, videos = await _seed_account_and_mixed_videos(
        db_session,
        user_a.id,
        account_name="Shop Pub W7",
        spc_u="750000101",
        channel_handle="kenh_w7_pub",
        video_count=5,
        daily_quota=3,
    )

    tomorrow = vn_today() + timedelta(days=1)

    # 2. Preview-slots: normal spacing -> strictly increasing, effective_jitter clamped safely
    prev_ok = await async_client.post(
        "/api/v3/publishing/preview-slots",
        headers=headers_a,
        json={
            "target_date": tomorrow.isoformat(),
            "count": 10,
            "start_time_hhmm": "08:00",
            "end_time_hhmm": "12:00",
            "jitter_minutes": 45,  # avg_interval=24 -> effective_jitter shrinks to <= 8
            "seed": 42,
        },
    )
    assert prev_ok.status_code == 200, prev_ok.text
    p_ok = prev_ok.json()
    assert p_ok["too_dense"] is False
    assert p_ok["jitter_clamped"] is True
    assert p_ok["effective_jitter"] <= int(p_ok["avg_interval_minutes"] * 0.35)
    parsed_slots = [datetime.fromisoformat(s) for s in p_ok["slots"]]
    assert len(parsed_slots) == 10
    assert all(parsed_slots[i] < parsed_slots[i + 1] for i in range(9))  # strictly increasing, 0 collisions

    # 3. Preview-slots: too dense (< 5 min/video) -> too_dense=True & warning_level="danger"
    prev_dense = await async_client.post(
        "/api/v3/publishing/preview-slots",
        headers=headers_a,
        json={
            "target_date": tomorrow.isoformat(),
            "count": 15,
            "start_time_hhmm": "08:00",
            "end_time_hhmm": "09:00",  # 60 / 15 = 4.0 min/video < 5.0
            "jitter_minutes": 15,
            "seed": 7,
        },
    )
    assert prev_dense.status_code == 200
    p_dense = prev_dense.json()
    assert p_dense["too_dense"] is True
    assert p_dense["warning_level"] == "danger"
    assert "5 phút" in p_dense["summary_text"]

    # 4. Create enabled campaign with auto_schedule_today=True -> auto-schedules today's jobs immediately
    camp_resp = await async_client.post(
        "/api/v3/publishing/campaigns",
        headers=headers_a,
        json={
            "name": "Lịch tự động Sáng",
            "account_id": str(acc_a.id),
            "channel_handles": ["kenh_w7_pub"],
            "daily_quota": 2,
            "start_time_hhmm": "08:00",
            "end_time_hhmm": "22:00",
            "jitter_minutes": 10,
            "caption_template": "{product_name} — {video_desc} {hashtags}",
            "enabled": True,
            "auto_schedule_today": True,
        },
    )
    assert camp_resp.status_code == 201, camp_resp.text
    camp_data = camp_resp.json()
    assert camp_data["last_scheduled_count"] == 2
    camp_id = camp_data["id"]

    # Toggle OFF then ON -> adds remaining 1 slot up to account daily_quota=3 without duplicating first 2!
    t_off = await async_client.patch(
        f"/api/v3/publishing/campaigns/{camp_id}/toggle",
        headers=headers_a,
        json={"enabled": False},
    )
    assert t_off.status_code == 200 and t_off.json()["enabled"] is False

    t_on = await async_client.post(
        f"/api/v3/publishing/campaigns/{camp_id}/toggle",
        headers=headers_a,
        json={"enabled": True, "auto_schedule_today": True},
    )
    assert t_on.status_code == 200, t_on.text
    assert t_on.json()["enabled"] is True
    assert t_on.json()["last_scheduled_count"] == 1  # 2 already used + 1 = daily_quota 3!

    # 404 campaign uses clean Vietnamese copy "Không tìm thấy lịch tự động." (zero "chiến dịch")
    nf_resp = await async_client.delete(f"/api/v3/publishing/campaigns/{uuid.uuid4()}", headers=headers_a)
    assert nf_resp.status_code == 404
    assert "lịch tự động" in nf_resp.json()["error"]["message"].lower()
    assert "chiến dịch" not in nf_resp.json()["error"]["message"].lower()

    # 5. Batch create publish jobs for tomorrow with exact previewed scheduled_slots & quota D=3 enforcement
    day_after = tomorrow + timedelta(days=1)
    exact_slots = [
        datetime(day_after.year, day_after.month, day_after.day, 9, 5, tzinfo=VN_TZ).isoformat(),
        datetime(day_after.year, day_after.month, day_after.day, 12, 20, tzinfo=VN_TZ).isoformat(),
        datetime(day_after.year, day_after.month, day_after.day, 15, 40, tzinfo=VN_TZ).isoformat(),
        datetime(day_after.year, day_after.month, day_after.day, 19, 10, tzinfo=VN_TZ).isoformat(),
    ]
    batch_resp = await async_client.post(
        "/api/v3/publishing/jobs/batch",
        headers=headers_a,
        json={
            "account_id": str(acc_a.id),
            "video_ids": [v.video_id for v in videos[:4]],  # 4 videos, account daily_quota = 3
            "target_date": day_after.isoformat(),
            "scheduled_slots": exact_slots,
            "caption_template": "{video_desc} {hashtags}",
        },
    )
    assert batch_resp.status_code == 201, batch_resp.text
    bd = batch_resp.json()
    assert bd["created_count"] == 3
    assert bd["skipped_count"] == 1
    assert len(bd["errors"]) == 1
    assert datetime.fromisoformat(bd["jobs"][0]["scheduled_at"]) == datetime.fromisoformat(exact_slots[0])

    # 6. Reschedule job updating caption + scheduled_at (capped <= 150 chars)
    target_job_id = bd["jobs"][0]["id"]
    new_time = datetime(day_after.year, day_after.month, day_after.day, 20, 30, tzinfo=VN_TZ).isoformat()
    resched = await async_client.patch(
        f"/api/v3/publishing/jobs/{target_job_id}/reschedule",
        headers=headers_a,
        json={
            "scheduled_at": new_time,
            "caption": "Mô tả mới đã chỉnh tay siêu hấp dẫn #shopeevideo " + ("A" * 160),
        },
    )
    assert resched.status_code == 200, resched.text
    rj = resched.json()
    assert len(rj["caption"]) <= MAX_SHOPEE_CAPTION_LENGTH
    assert rj["caption"].startswith("Mô tả mới đã chỉnh tay")
    assert datetime.fromisoformat(rj["scheduled_at"]) == datetime.fromisoformat(new_time)


# =============================================================================
# TC-W7.10 — 45 Settings, PATCH & /ws/desktop set_concurrency Push, Per-Account Serial + Parallel Publish
# =============================================================================


async def test_w7_10_settings_45_concurrency_push_and_per_account_serial_publish(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user_a, token_a, _ = await create_verified_user(email="w7_conc_a@test.local", plan_code="vip2")
    headers_a = {"Authorization": f"Bearer {token_a}"}

    # 1. Verify 27 canonical settings & per-module concurrency keys with bounds validation
    schema_resp = await async_client.get("/api/v3/settings/schema", headers=headers_a)
    assert schema_resp.status_code == 200
    keys = {it["key"] for it in schema_resp.json()["items"]}
    assert schema_resp.json()["total"] == 27
    assert {
        "ffmpeg.hw_accel",
        "ffmpeg.preset",
        "ffmpeg.threads",
        "download.max_concurrency",
        "mix.max_concurrency",
        "matching.max_concurrency",
        "publish.max_concurrency",
        "tiktok.sync_max_concurrency",
        "shopee.sync_max_concurrency",
        "pipeline.auto_prepare_on_match",
        "pipeline.auto_prepare_no_cart_videos",
    }.issubset(keys)

    # Out-of-bounds concurrency fails 422
    bad_conc = await async_client.patch(
        "/api/v3/settings",
        headers=headers_a,
        json={"changes": {"publish.max_concurrency": 9}},
    )
    assert bad_conc.status_code == 422

    # 2. PATCH settings pushes `set_concurrency` to online Desktop PCs
    pushed_rpcs: list[dict[str, Any]] = []

    class _FakeTunnelHub:
        def get_online_devices(self, user_id: str) -> list[dict[str, Any]]:
            return [{"machine_id": "pc-conc-1", "hostname": "WIN-CONC"}] if str(user_id) == str(user_a.id) else []

        async def dispatch(
            self,
            *,
            user_id: str,
            action: str,
            payload: dict[str, Any],
            target_machine_id: str | None = None,
            timeout_sec: float = 10.0,
        ) -> dict[str, Any]:
            pushed_rpcs.append({"user_id": str(user_id), "action": action, "payload": payload, "machine": target_machine_id})
            return {"ok": True}

        async def sync_assets_on_connect(self, **kwargs: Any) -> dict[str, Any]:
            return {"ok": True}

    fake_hub = _FakeTunnelHub()
    app.state.tunnel_hub = fake_hub
    try:
        patch_resp = await async_client.patch(
            "/api/v3/settings",
            headers=headers_a,
            json={
                "changes": {
                    "download.max_concurrency": 5,
                    "mix.max_concurrency": 3,
                    "matching.max_concurrency": 3,
                    "publish.max_concurrency": 2,
                    "tiktok.sync_max_concurrency": 3,
                    "shopee.sync_max_concurrency": 3,
                    "pipeline.auto_prepare_on_match": True,
                    "pipeline.auto_prepare_no_cart_videos": True,
                }
            },
        )
        assert patch_resp.status_code == 200, patch_resp.text
        assert len(pushed_rpcs) == 1
        assert pushed_rpcs[0]["action"] == "set_concurrency"
        assert pushed_rpcs[0]["payload"] == {"download": 5, "mix": 3, "upload": 2}
        assert pushed_rpcs[0]["machine"] == "pc-conc-1"

        # 3. /ws/desktop connect background task automatically pushes persisted set_concurrency
        pushed_rpcs.clear()
        await _background_sync_assets(
            fake_hub,  # type: ignore[arg-type]
            RealtimeHub(),
            user_id=user_a.id,
            machine_id="pc-conc-1",
        )
        assert len(pushed_rpcs) == 1
        assert pushed_rpcs[0]["action"] == "set_concurrency"
        assert pushed_rpcs[0]["payload"] == {"download": 5, "mix": 3, "upload": 2}
    finally:
        app.state.tunnel_hub = None

    # 4. Scheduler strict 1-job-per-account serial + multi-account parallel up to publish.max_concurrency=2
    acc_1, vids_1 = await _seed_account_and_mixed_videos(
        db_session, user_a.id, account_name="Acc 1", spc_u="7600001", channel_handle="ch_s1", video_count=2, daily_quota=5
    )
    acc_2, vids_2 = await _seed_account_and_mixed_videos(
        db_session, user_a.id, account_name="Acc 2", spc_u="7600002", channel_handle="ch_s2", video_count=1, daily_quota=5
    )
    acc_3, vids_3 = await _seed_account_and_mixed_videos(
        db_session, user_a.id, account_name="Acc 3", spc_u="7600003", channel_handle="ch_s3", video_count=1, daily_quota=5
    )

    due_time = datetime.now(UTC) - timedelta(minutes=5)
    today = vn_today()
    job_account_map: dict[uuid.UUID, uuid.UUID] = {}
    async with with_tenant_tx(db_session, user_a.id):
        # 2 jobs on Acc 1 (MUST run serially!) + 1 on Acc 2 + 1 on Acc 3 (different accounts run in parallel <= 2!)
        specs = (
            (acc_1, vids_1[0], 1),
            (acc_1, vids_1[1], 2),
            (acc_2, vids_2[0], 3),
            (acc_3, vids_3[0], 4),
        )
        for acc_obj, vid_obj, idx in specs:
            j = PublishJob(
                user_id=user_a.id,
                account_id=acc_obj.id,
                tiktok_video_id=vid_obj.video_id,
                local_asset_id=vid_obj.latest_render_asset_id,
                caption=f"Job {idx}",
                status="SCHEDULED",
                checkpoint="QUEUED",
                target_date=today,
                scheduled_at=due_time,
            )
            db_session.add(j)
            await db_session.flush()
            job_account_map[j.id] = acc_obj.id
    await db_session.commit()

    active_total = 0
    peak_total = 0
    active_per_acc: dict[uuid.UUID, int] = {}
    peak_per_acc: dict[uuid.UUID, int] = {}

    class _TrackingExecutor(PublishExecutor):
        async def execute_job(
            self,
            session: AsyncSession,
            *,
            user_id: uuid.UUID,
            job_id: uuid.UUID,
            dry_run: bool = False,
        ) -> PublishExecutionResult:
            nonlocal active_total, peak_total
            aid = job_account_map[job_id]
            active_total += 1
            peak_total = max(peak_total, active_total)
            active_per_acc[aid] = active_per_acc.get(aid, 0) + 1
            peak_per_acc[aid] = max(peak_per_acc.get(aid, 0), active_per_acc[aid])
            try:
                await asyncio.sleep(0.08)
                async with with_tenant_tx(session, user_id):
                    db_job = await session.get(PublishJob, job_id)
                    if db_job is not None:
                        db_job.status = "PUBLISHED"
                        await session.flush()
                await session.commit()
                return PublishExecutionResult(
                    ok=True,
                    job_id=job_id,
                    status="PUBLISHED",
                    dry_run=False,
                    checkpoint="PUBLISH_SENT",
                )
            finally:
                active_total -= 1
                active_per_acc[aid] -= 1

    factory = get_session_factory()
    ctx: dict[str, Any] = {
        "session_factory": factory,
        "publish_executor": _TrackingExecutor(execution_mode="worker", session_factory=factory),
    }
    # Tick 1: picks 1 job per distinct account (acc_1, acc_2, acc_3 = 3 jobs) and runs up to publish.max_concurrency=2 in parallel
    summary_1 = await run_publish_scheduler_tick(ctx, max_rows=10)
    assert summary_1["executed"] == 3
    assert summary_1["published"] == 3
    assert peak_per_acc[acc_1.id] == 1
    assert peak_total == 2  # Multi-account parallel up to publish.max_concurrency=2, never > 2!

    # Tick 2: picks & publishes the 2nd queued job on acc_1
    summary_2 = await run_publish_scheduler_tick(ctx, max_rows=10)
    assert summary_2["executed"] == 1
    assert summary_2["published"] == 1
    assert peak_per_acc[acc_1.id] == 1

    # Direct concurrent execute_publish_job on 2 jobs of the SAME account (acc_1) MUST serialize strictly (peak == 1)!
    acc1_job_ids = [jid for jid, aid in job_account_map.items() if aid == acc_1.id]
    assert len(acc1_job_ids) == 2
    peak_per_acc[acc_1.id] = 0
    await asyncio.gather(
        execute_publish_job(ctx, str(acc1_job_ids[0]), str(user_a.id)),
        execute_publish_job(ctx, str(acc1_job_ids[1]), str(user_a.id)),
    )
    assert peak_per_acc[acc_1.id] == 1
