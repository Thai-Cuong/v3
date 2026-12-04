"""Unit tests for unified Redis TaskTracker, batch Activity Logs, worker routing, and summary?days."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.customer.library import get_realtime_dep
from app.core.database import with_tenant_tx
from app.core.quota import vn_today
from app.main import app
from app.models.publishing import ActivityEvent, PublishJob
from app.models.shopee import ShopeeAccount
from app.models.studio import RenderJob
from app.models.tiktok import DownloadJob, TiktokChannel, TiktokVideo
from app.services.infra.activity_log import log_activity, log_activity_batch, set_worker_realtime_proxy
from app.services.infra.task_tracker import enqueue_task, track_task, upsert_task
from app.services.publishing.executor import PublishExecutor
from tests.conftest import AdminFactory, UserFactory


class _CaptureRealtimeHub:
    def __init__(self) -> None:
        self.events: list[tuple[uuid.UUID, str, dict[str, Any]]] = []

    async def emit(self, user_id: uuid.UUID | str, event_type: str, payload: dict[str, Any]) -> int:
        uid = user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id))
        self.events.append((uid, event_type, dict(payload)))
        return 1


class _CaptureWorkerProxy:
    def __init__(self) -> None:
        self.events: list[tuple[uuid.UUID, str, dict[str, Any]]] = []

    async def emit_realtime_event(
        self,
        *,
        user_id: uuid.UUID | str,
        event: str,
        data: dict[str, Any],
    ) -> dict[str, Any]:
        uid = user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id))
        self.events.append((uid, event, dict(data)))
        return {"ok": True, "delivered": 1}


@pytest.mark.asyncio
async def test_log_activity_isolated_rls_batch_cap_and_worker_auto_proxy(
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user_a, _, _ = await create_verified_user(email="act_iso_a@test.local")
    user_b, _, _ = await create_verified_user(email="act_iso_b@test.local")
    hub = _CaptureRealtimeHub()

    # 1. Isolated log writes into user_a and emits event.logged
    await log_activity(
        user_a.id,
        area="download",
        level="SUCCESS",
        action_status="DOWNLOADED",
        message="Đã tải video MP4 hoàn tất.",
        video_id="749000111",
        realtime=hub,  # type: ignore[arg-type]
        emit_ws=True,
    )
    assert len(hub.events) == 1
    assert hub.events[0][0] == user_a.id
    assert hub.events[0][1] == "event.logged"
    assert hub.events[0][2]["area"] == "download"

    # 2. log_activity_batch caps 35 item errors to 20 detail rows + 1 summary row in 1 tx & 1 WS event
    hub.events.clear()
    errs = [
        {"action_status": "DOWNLOAD_FAILED", "message": f"Lỗi video #{i}", "video_id": f"740{i:04d}"}
        for i in range(35)
    ]
    await log_activity_batch(
        user_a.id,
        area="download",
        summary_level="ERROR",
        summary_action_status="DOWNLOAD_FAILED",
        summary_message="Tải hàng loạt 35 video MP4: 0 thành công, 35 lỗi.",
        item_errors=errs,
        max_detail_errors=20,
        realtime=hub,  # type: ignore[arg-type]
    )
    assert len(hub.events) == 1
    assert hub.events[0][1] == "event.logged"

    # 3. Tenant isolation under FORCE RLS (1 + 20 + 1 = 22 rows for user_a, 0 for user_b)
    async with with_tenant_tx(db_session, user_a.id):
        rows_a = list((await db_session.execute(select(ActivityEvent))).scalars().all())
    async with with_tenant_tx(db_session, user_b.id):
        rows_b = list((await db_session.execute(select(ActivityEvent))).scalars().all())
    assert len(rows_a) == 22
    assert any("15 lỗi chi tiết khác" in r.message for r in rows_a)
    assert len(rows_b) == 0

    # 4. ARQ worker auto-routing via set_worker_realtime_proxy (without passing tunnel_proxy_client explicitly)
    proxy = _CaptureWorkerProxy()
    set_worker_realtime_proxy(proxy)
    try:
        await log_activity(
            user_b.id,
            area="publish",
            level="ERROR",
            action_status="FAILED",
            message="Worker failed publish.",
        )
        await upsert_task(
            user_b.id,
            task_id="publish_worker_1",
            kind="publish",
            label="Đăng bài #worker01",
            status="error",
            detail="Lỗi từ Worker",
        )
    finally:
        set_worker_realtime_proxy(None)

    assert any(uid == user_b.id and ev == "event.logged" for uid, ev, _ in proxy.events)
    assert any(uid == user_b.id and ev == "task.updated" for uid, ev, _ in proxy.events)


@pytest.mark.asyncio
async def test_unified_tasks_api_track_task_autofail_atomic_clear_and_stale_download_recovery(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, token, _ = await create_verified_user(email="unified_tasks@test.local")
    headers = {"Authorization": f"Bearer {token}"}
    cap_hub = _CaptureRealtimeHub()
    now = datetime.now(UTC)

    # Seed 1 stale DownloadJob (>35 minutes old) to verify auto-recovery on GET /api/v3/tasks
    async with with_tenant_tx(db_session, user.id):
        ch = TiktokChannel(user_id=user.id, handle="stale_dl_ch")
        db_session.add(ch)
        await db_session.flush()
        db_session.add(TiktokVideo(user_id=user.id, channel_id=ch.id, video_id="749000999", description="stale"))
        await db_session.flush()
        stale_dl = DownloadJob(
            user_id=user.id,
            video_id="749000999",
            status="QUEUED",
            updated_at=now - timedelta(minutes=35),
        )
        db_session.add(stale_dl)
        await db_session.flush()
        stale_dl_id = stale_dl.id
    await db_session.commit()

    # 1. Enqueue 1 queued, start 1 running, complete 1 done, and force 1 unexpected error via track_task
    await enqueue_task(
        user.id,
        task_id="download_q1",
        kind="download",
        label="Tải MP4 #q1",
        detail="Đang chờ luồng tải...",
        realtime=cap_hub,  # type: ignore[arg-type]
    )
    await upsert_task(
        user.id,
        task_id="mix_r1",
        kind="mix",
        label="Mix video #r1",
        status="running",
        detail="Đang nén FFmpeg...",
        progress=50,
        realtime=cap_hub,  # type: ignore[arg-type]
    )
    async with track_task(
        user.id,
        task_id="matching_batch",
        kind="matching",
        label="Ghép sản phẩm tự động",
        detail="Đang ghép 10 SP...",
        realtime=cap_hub,  # type: ignore[arg-type]
    ) as ok_task:
        await ok_task.complete("Đã ghép xong 10 sản phẩm.")

    with pytest.raises(RuntimeError, match="boom_unexpected"):
        async with track_task(
            user.id,
            task_id="sched_all_crash",
            kind="publish",
            label="Chạy tất cả Lịch tự động",
            detail="Đang chạy...",
            realtime=cap_hub,  # type: ignore[arg-type]
        ):
            raise RuntimeError("boom_unexpected")

    # 2. GET /api/v3/tasks is strictly read-only (does NOT mutate DB); recovery happens in run_stale_recovery_tick
    list_resp = await async_client.get("/api/v3/tasks", headers=headers)
    assert list_resp.status_code == 200, list_resp.text
    data = list_resp.json()
    by_id = {it["id"]: it for it in data["items"]}
    assert by_id["download_q1"]["status"] == "queued"
    assert by_id["mix_r1"]["status"] == "running"
    assert by_id["matching_batch"]["status"] == "done"
    assert by_id["sched_all_crash"]["status"] == "error"
    assert "boom_unexpected" in by_id["sched_all_crash"]["detail"]
    assert by_id["sched_all_crash"]["updated_ms"] > 0
    # Verify GET /tasks did NOT mutate stale_dl in DB
    db_session.expire_all()
    async with with_tenant_tx(db_session, user.id):
        still_queued = await db_session.get(DownloadJob, stale_dl_id)
        assert still_queued is not None
        assert still_queued.status == "QUEUED"

    # Run stale recovery tick -> recovers stale DownloadJob (>30m) to FAILED in DB
    from app.workers.scheduler import run_stale_recovery_tick

    rec = await run_stale_recovery_tick({})
    assert rec["download_recovered"] >= 1
    db_session.expire_all()
    async with with_tenant_tx(db_session, user.id):
        refreshed_dl = await db_session.get(DownloadJob, stale_dl_id)
        assert refreshed_dl is not None
        assert refreshed_dl.status == "FAILED"
        assert refreshed_dl.error == "DOWNLOAD_TIMEOUT"

    # After recovery, GET /api/v3/tasks returns exact 4 Redis tasks and excludes recovered stale download
    list_resp2 = await async_client.get("/api/v3/tasks", headers=headers)
    assert list_resp2.status_code == 200, list_resp2.text
    data2 = list_resp2.json()
    assert data2["queued_count"] == 1
    assert data2["running_count"] == 1
    assert data2["finished_count"] == 2
    assert data2["error_count"] == 1
    assert "download_749000999" not in {it["id"] for it in data2["items"]}

    # 3. DELETE /api/v3/tasks/finished atomically clears ONLY done & error, leaving queued & running intact
    orig_hub = getattr(app.state, "realtime_hub", None)
    app.state.realtime_hub = cap_hub
    try:
        clr_resp = await async_client.delete("/api/v3/tasks/finished", headers=headers)
    finally:
        app.state.realtime_hub = orig_hub
    assert clr_resp.status_code == 200, clr_resp.text
    assert clr_resp.json()["cleared_count"] == 2
    assert any(ev == "task.cleared" for _, ev, _ in cap_hub.events)

    after_resp = await async_client.get("/api/v3/tasks", headers=headers)
    assert after_resp.status_code == 200
    after_data = after_resp.json()
    assert after_data["queued_count"] == 1
    assert after_data["running_count"] == 1
    assert after_data["finished_count"] == 0
    assert {it["id"] for it in after_data["items"]} == {"download_q1", "mix_r1"}


@pytest.mark.asyncio
async def test_cancel_publish_job_removes_ghost_from_queued_tasks(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, token, _ = await create_verified_user(email="cancel_ghost@test.local")
    headers = {"Authorization": f"Bearer {token}"}
    now = datetime.now(UTC)

    async with with_tenant_tx(db_session, user.id):
        acc = ShopeeAccount(
            user_id=user.id,
            name="Shop Cancel Ghost",
            spc_u="880776655",
            cookie_raw_enc=b"x",
            cookie_whitelist_enc=b"x",
            cookie_preview="SPC_U=880776655",
            cookie_status="LIVE",
        )
        db_session.add(acc)
        ch = TiktokChannel(user_id=user.id, handle="cancel_ghost_ch")
        db_session.add(ch)
        await db_session.flush()
        db_session.add(TiktokVideo(user_id=user.id, channel_id=ch.id, video_id="7488001122", description="v"))
        await db_session.flush()
        job = PublishJob(
            user_id=user.id,
            account_id=acc.id,
            tiktok_video_id="7488001122",
            caption="Queued job to cancel",
            target_date=vn_today(),
            scheduled_at=now - timedelta(minutes=1),
            status="QUEUED",
        )
        db_session.add(job)
        await db_session.flush()
        job_id = job.id
    await db_session.commit()

    await enqueue_task(
        user.id,
        task_id=f"publish_{job_id}",
        kind="publish",
        label=f"Đăng bài #{str(job_id)[:8]}",
        detail="Đang chờ đăng...",
    )

    del_resp = await async_client.delete(f"/api/v3/publishing/jobs/{job_id}", headers=headers)
    assert del_resp.status_code == 200, del_resp.text
    assert del_resp.json()["action"] == "CANCELLED"

    tasks_resp = await async_client.get("/api/v3/tasks", headers=headers)
    assert tasks_resp.status_code == 200
    tasks_data = tasks_resp.json()
    assert tasks_data["queued_count"] == 0
    by_id = {it["id"]: it for it in tasks_data["items"]}
    assert by_id[f"publish_{job_id}"]["status"] == "done"
    assert "hủy" in by_id[f"publish_{job_id}"]["detail"].lower()


@pytest.mark.asyncio
async def test_events_coalesce_empty_area_days_filter_summary_days_and_live_tasks(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, token, _ = await create_verified_user(email="events_live_tasks@test.local")
    headers = {"Authorization": f"Bearer {token}"}
    now = datetime.now(UTC)

    async with with_tenant_tx(db_session, user.id):
        db_session.add_all(
            [
                ActivityEvent(
                    user_id=user.id,
                    level="INFO",
                    area="",
                    action_status="OK",
                    message="Legacy blank area row",
                    created_at=now - timedelta(hours=1),
                ),
                ActivityEvent(
                    user_id=user.id,
                    level="WARNING",
                    area="auth",
                    action_status="REFRESH_TOKEN_REUSE",
                    message="Phát hiện tái sử dụng phiên đăng nhập.",
                    created_at=now - timedelta(hours=2),
                ),
                ActivityEvent(
                    user_id=user.id,
                    level="SUCCESS",
                    area="publish",
                    action_status="PUBLISHED",
                    message="Old publish 10 days ago",
                    created_at=now - timedelta(days=10),
                ),
            ]
        )

        acc = ShopeeAccount(
            user_id=user.id,
            name="Shop Live Tasks",
            spc_u="880112233",
            cookie_raw_enc=b"x",
            cookie_whitelist_enc=b"x",
            cookie_preview="SPC_U=880112233",
            cookie_status="LIVE",
        )
        db_session.add(acc)
        ch = TiktokChannel(user_id=user.id, handle="live_tasks_ch")
        db_session.add(ch)
        await db_session.flush()
        db_session.add_all(
            [
                TiktokVideo(user_id=user.id, channel_id=ch.id, video_id="7400001001", description="v1"),
                TiktokVideo(user_id=user.id, channel_id=ch.id, video_id="7400001002", description="v2"),
                TiktokVideo(user_id=user.id, channel_id=ch.id, video_id="7400002001", description="v3"),
                TiktokVideo(user_id=user.id, channel_id=ch.id, video_id="7400002002", description="v4"),
                TiktokVideo(user_id=user.id, channel_id=ch.id, video_id="7400003001", description="v5"),
                TiktokVideo(user_id=user.id, channel_id=ch.id, video_id="7400003002", description="v6"),
                TiktokVideo(user_id=user.id, channel_id=ch.id, video_id="7400003999", description="v7"),
            ]
        )
        await db_session.flush()

        db_session.add_all(
            [
                DownloadJob(user_id=user.id, video_id="7400001001", status="QUEUED", updated_at=now),
                DownloadJob(user_id=user.id, video_id="7400001002", status="DOWNLOADING", updated_at=now),
                RenderJob(user_id=user.id, video_id="7400002001", status="QUEUED", updated_at=now),
                RenderJob(user_id=user.id, video_id="7400002002", status="RUNNING", updated_at=now),
                PublishJob(
                    user_id=user.id,
                    account_id=acc.id,
                    tiktok_video_id="7400003001",
                    caption="Due now publish",
                    target_date=vn_today(),
                    scheduled_at=now - timedelta(minutes=1),
                    status="QUEUED",
                    updated_at=now,
                ),
                PublishJob(
                    user_id=user.id,
                    account_id=acc.id,
                    tiktok_video_id="7400003002",
                    caption="Retry wait publish",
                    target_date=vn_today(),
                    scheduled_at=now - timedelta(minutes=5),
                    next_retry_at=now - timedelta(seconds=10),
                    status="RETRY_WAIT",
                    updated_at=now,
                ),
                PublishJob(
                    user_id=user.id,
                    account_id=acc.id,
                    tiktok_video_id="7400003999",
                    caption="Future scheduled publish",
                    target_date=vn_today(),
                    scheduled_at=now + timedelta(hours=3),
                    status="SCHEDULED",
                    updated_at=now,
                ),
            ]
        )
    await db_session.commit()

    # 1. All-time summary matches blank-area system count
    sum_resp = await async_client.get("/api/v3/events/summary", headers=headers)
    assert sum_resp.status_code == 200, sum_resp.text
    summary = sum_resp.json()
    assert summary["total"] == 3
    assert summary["area_counts"]["system"] == 1
    assert summary["area_counts"]["auth"] == 1
    assert summary["area_counts"]["publish"] == 1

    # 2. Summary with ?days=7 excludes 10-day-old publish row (matches GET /events?days=7!)
    sum_7d = await async_client.get("/api/v3/events/summary", params={"days": 7}, headers=headers)
    assert sum_7d.status_code == 200
    assert sum_7d.json()["total"] == 2
    assert sum_7d.json()["area_counts"]["publish"] == 0
    assert sum_7d.json()["area_counts"]["auth"] == 1

    sys_list = await async_client.get("/api/v3/events", params={"area": "system"}, headers=headers)
    assert sys_list.status_code == 200
    assert sys_list.json()["total"] == 1
    assert sys_list.json()["items"][0]["message"] == "Legacy blank area row"

    recent_list = await async_client.get("/api/v3/events", params={"days": 7}, headers=headers)
    assert recent_list.status_code == 200
    assert recent_list.json()["total"] == 2

    # 3. active_tasks excludes future SCHEDULED job from live_tasks
    at = summary["active_tasks"]
    assert at["downloads_queued"] == 1
    assert at["downloads_running"] == 1
    assert at["downloads_active"] == 2
    assert at["mix_queued"] == 1
    assert at["mix_running"] == 1
    assert at["publish_queued"] == 2
    assert at["publish_scheduled"] == 2
    assert at["total_queued"] == 4

    live_tasks = at["live_tasks"]
    live_ids = {t["id"] for t in live_tasks}
    assert "download_7400001001" in live_ids
    assert "download_7400001002" in live_ids
    assert "mix_7400002001" in live_ids
    assert "mix_7400002002" in live_ids
    assert not any("7400003999" in t["id"] or "7400003999" in t["detail"] for t in live_tasks)
    assert len([t for t in live_tasks if t["status"] == "queued"]) == 4
    assert len([t for t in live_tasks if t["status"] == "running"]) == 2


@pytest.mark.asyncio
async def test_admin_plan_update_logs_into_target_user_tenant_under_rls(
    async_client: AsyncClient,
    create_verified_user: UserFactory,
    create_admin_user: AdminFactory,
) -> None:
    admin_user, admin_token, _ = await create_admin_user(email="admin_audit_rls@test.local", role="super_admin")
    target_user, target_token, _ = await create_verified_user(email="target_audit_rls@test.local")
    other_user, other_token, _ = await create_verified_user(email="other_audit_rls@test.local")

    resp = await async_client.patch(
        f"/api/v3/admin/users/{target_user.id}/plan",
        json={"plan_code": "vip1", "duration_days": 30},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert resp.status_code == 200, resp.text

    target_events = await async_client.get(
        "/api/v3/events",
        headers={"Authorization": f"Bearer {target_token}"},
    )
    assert target_events.status_code == 200
    assert any(it["action_status"] == "ADMIN_UPDATED" and "vip1" in it["message"] for it in target_events.json()["items"])

    # Other customer cannot see target_user's event (FORCE RLS isolation)
    other_events = await async_client.get(
        "/api/v3/events",
        headers={"Authorization": f"Bearer {other_token}"},
    )
    assert other_events.status_code == 200
    assert not any(it["action_status"] == "ADMIN_UPDATED" for it in other_events.json()["items"])

    # Admin JWT is rejected from customer /api/v3/events (cross-audience 403), while audit log is in admin_audit_logs
    admin_on_customer = await async_client.get(
        "/api/v3/events",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert admin_on_customer.status_code == 403
    audit_resp = await async_client.get(
        "/api/v3/admin/audit-logs",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert audit_resp.status_code == 200
    assert any(it["target_id"] == str(target_user.id) for it in audit_resp.json()["items"])
    _ = (admin_user, other_user)


@pytest.mark.asyncio
async def test_quick_run_failure_emits_pipeline_error_and_records_task_error(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, token, _ = await create_verified_user(email="quickrun_err@test.local")
    headers = {"Authorization": f"Bearer {token}"}

    async with with_tenant_tx(db_session, user.id):
        ch = TiktokChannel(user_id=user.id, handle="qr_err_chan")
        db_session.add(ch)
        await db_session.flush()
        db_session.add(
            TiktokVideo(
                user_id=user.id,
                channel_id=ch.id,
                video_id="7499887766",
                description="Test quick run error",
                local_status="MIXED",
                asset_id="asset_raw_1",
                mix_status="DONE",
                latest_render_asset_id="asset_mix_1",
            )
        )
    await db_session.commit()

    cap_hub = _CaptureRealtimeHub()
    prev_override = app.dependency_overrides.get(get_realtime_dep)
    app.dependency_overrides[get_realtime_dep] = lambda: cap_hub
    try:
        resp = await async_client.post(
            "/api/v3/pipeline/quick-run",
            json={
                "video_id": "7499887766",
                "account_id": str(uuid.uuid4()),
            },
            headers=headers,
        )
        assert resp.status_code in (400, 404, 422), resp.text
    finally:
        if prev_override is None:
            app.dependency_overrides.pop(get_realtime_dep, None)
        else:
            app.dependency_overrides[get_realtime_dep] = prev_override

    pipe_events = [p for uid, etype, p in cap_hub.events if uid == user.id and etype == "pipeline.progress"]
    assert any(p.get("stage") == "error" and p.get("video_id") == "7499887766" for p in pipe_events)

    # Also recorded as error in unified /api/v3/tasks
    tasks_resp = await async_client.get("/api/v3/tasks", headers=headers)
    assert tasks_resp.status_code == 200
    by_id = {it["id"]: it for it in tasks_resp.json()["items"]}
    assert by_id["pipeline_7499887766"]["status"] == "error"

    ev_resp = await async_client.get("/api/v3/events", headers=headers)
    assert ev_resp.status_code == 200
    assert any(
        it["level"] == "ERROR" and it["video_id"] == "7499887766"
        for it in ev_resp.json()["items"]
    )


@pytest.mark.asyncio
async def test_publish_executor_mark_terminal_emits_progress_task_and_event_logged(
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user, _, _ = await create_verified_user(email="pub_mark_term@test.local")
    cap_hub = _CaptureRealtimeHub()

    async with with_tenant_tx(db_session, user.id):
        acc = ShopeeAccount(
            user_id=user.id,
            name="Shop Mark Terminal",
            spc_u="880998877",
            cookie_raw_enc=b"x",
            cookie_whitelist_enc=b"x",
            cookie_preview="SPC_U=880998877",
            cookie_status="LIVE",
        )
        db_session.add(acc)
        ch = TiktokChannel(user_id=user.id, handle="pub_term_ch")
        db_session.add(ch)
        await db_session.flush()
        db_session.add(
            TiktokVideo(user_id=user.id, channel_id=ch.id, video_id="7488776655", description="term vid")
        )
        await db_session.flush()
        job = PublishJob(
            user_id=user.id,
            account_id=acc.id,
            tiktok_video_id="7488776655",
            caption="Test terminal emit",
            target_date=vn_today(),
            status="RUNNING",
        )
        db_session.add(job)
        await db_session.flush()
        job_id = job.id
    await db_session.commit()

    executor = PublishExecutor(realtime_hub=cap_hub)  # type: ignore[arg-type]
    await executor._mark_terminal(
        db_session,
        user_id=user.id,
        job_id=job_id,
        from_status="RUNNING",
        to_status="FAILED",
        checkpoint="PRECHECK",
        error_code="COOKIE_EXPIRED",
        error_message="Cookie Shopee đã hết hạn, vui lòng cập nhật lại.",
        account_name="Shop Mark Terminal",
        video_id="7488776655",
    )

    pub_events = [p for uid, etype, p in cap_hub.events if uid == user.id and etype == "publish.progress"]
    task_events = [p for uid, etype, p in cap_hub.events if uid == user.id and etype == "task.updated"]
    log_events = [p for uid, etype, p in cap_hub.events if uid == user.id and etype == "event.logged"]
    assert len(pub_events) == 1
    assert pub_events[0]["status"] == "FAILED"
    assert len(task_events) == 1
    assert task_events[0]["id"] == f"publish_{job_id}"
    assert task_events[0]["status"] == "error"
    assert len(log_events) == 1
    assert log_events[0]["area"] == "publish"
