"""Download Jobs listing, batch creation with concurrency semaphore, and retry."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session_factory, with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.models.auth import User
from app.models.publishing import UserSetting
from app.models.tiktok import DownloadJob, TiktokChannel, TiktokVideo
from app.schemas.library import (
    CreateDownloadsRequest,
    CreateDownloadsResponse,
    DownloadJobItem,
    DownloadJobListResponse,
)
from app.services.infra.activity_log import log_activity, log_activity_batch
from app.services.infra.egress_client import TunnelHubProtocol
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.task_tracker import enqueue_task, finish_task
from app.services.tiktok.crawler_service import TiktokCrawlerService
from app.services.tiktok.download_service import execute_desktop_download, serialize_download_job


def _parse_uuid(raw: str, label: str = "id") -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message=f"Giá trị {label} không hợp lệ.",
            details={"field": label, "value": raw},
        ) from exc


async def load_download_max_concurrency(session: AsyncSession, user_id: uuid.UUID) -> int:
    raw = (
        await session.execute(
            select(UserSetting.value_json).where(
                UserSetting.user_id == user_id,
                UserSetting.key == "download.max_concurrency",
            )
        )
    ).scalar_one_or_none()
    if raw is None or isinstance(raw, bool):
        return 3
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return 3
    return max(1, min(8, val))


async def list_customer_downloads(
    session: AsyncSession,
    user: User,
    *,
    page: int = 1,
    page_size: int = 20,
    status: str = "",
) -> DownloadJobListResponse:
    async with with_tenant_tx(session, user.id):
        stmt = select(DownloadJob).where(DownloadJob.user_id == user.id)
        if status.strip():
            stmt = stmt.where(DownloadJob.status == status.strip().upper())
        total = int((await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one() or 0)
        rows = list(
            (
                await session.execute(
                    stmt.order_by(DownloadJob.created_at.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            )
            .scalars()
            .all()
        )
    await session.commit()
    return DownloadJobListResponse(
        items=[serialize_download_job(j) for j in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


async def create_customer_downloads(
    session: AsyncSession,
    user: User,
    body: CreateDownloadsRequest,
    *,
    crawler: TiktokCrawlerService,
    tunnel: TunnelHubProtocol,
    realtime: RealtimeHub,
) -> CreateDownloadsResponse:
    vid_ids: list[str] = []
    if body.video_id:
        vid_ids.append(body.video_id.strip())
    for v in body.video_ids:
        clean = v.strip()
        if clean and clean not in vid_ids:
            vid_ids.append(clean)
    if not vid_ids:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message="Cần chọn ít nhất 1 video_id để tải về máy tính.",
        )

    async with with_tenant_tx(session, user.id):
        dl_conc = await load_download_max_concurrency(session, user.id)
    await session.commit()

    prepared: list[tuple[uuid.UUID, str, str]] = []
    async with with_tenant_tx(session, user.id):
        for vid_id in vid_ids:
            video = (
                await session.execute(
                    select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == vid_id)
                )
            ).scalar_one_or_none()
            if video is None:
                raise AppError(
                    status_code=404,
                    code=ErrorCode.NOT_FOUND,
                    message=f"Không tìm thấy video {vid_id}.",
                    details={"video_id": vid_id},
                )
            ch_handle = ""
            if video.channel_id is not None:
                ch = await session.get(TiktokChannel, video.channel_id)
                if ch is not None:
                    ch_handle = ch.handle
            job = DownloadJob(
                user_id=user.id,
                video_id=video.video_id,
                device_machine_id=body.target_machine_id or "",
                status="QUEUED",
            )
            session.add(job)
            await session.flush()
            prepared.append((job.id, str(video.video_id), ch_handle))
    await session.commit()

    uid = user.id
    if len(prepared) > 1:
        q_msg = f"Đang xếp hàng chờ luồng tải (tối đa {dl_conc} cùng lúc)..."
        for job_id_val, vid_str, _ in prepared:
            await enqueue_task(
                uid,
                task_id=f"download_{vid_str}",
                kind="download",
                label=f"Tải MP4 #{vid_str[-6:]}",
                detail=q_msg,
                realtime=realtime,
            )
            await realtime.emit(
                uid,
                "download.progress",
                {
                    "job_id": str(job_id_val),
                    "video_id": vid_str,
                    "status": "QUEUED",
                    "progress": 0,
                    "message": q_msg,
                },
            )

    finished_jids: set[uuid.UUID] = set()

    async def _process_one(
        work_session: AsyncSession, job_id_val: uuid.UUID, vid_id: str, ch_handle: str
    ) -> DownloadJobItem:
        async with with_tenant_tx(work_session, uid):
            job = await work_session.get(DownloadJob, job_id_val)
            video = (
                await work_session.execute(
                    select(TiktokVideo).where(TiktokVideo.user_id == uid, TiktokVideo.video_id == vid_id)
                )
            ).scalar_one_or_none()
            if job is None or video is None:
                raise AppError(
                    status_code=404,
                    code=ErrorCode.NOT_FOUND,
                    message=f"Không tìm thấy video {vid_id}.",
                    details={"video_id": vid_id},
                )
        await work_session.commit()

        final_job = await execute_desktop_download(
            work_session,
            user,
            job,
            video,
            channel_handle=ch_handle,
            crawler=crawler,
            tunnel=tunnel,
            realtime=realtime,
            target_machine_id=body.target_machine_id,
            refresh_url=body.refresh_url,
        )
        finished_jids.add(job_id_val)
        return serialize_download_job(final_job)

    try:
        if len(prepared) <= 1 or dl_conc <= 1:
            jobs_out = [await _process_one(session, jid, vid_id, ch_h) for jid, vid_id, ch_h in prepared]
        else:
            sem = asyncio.Semaphore(dl_conc)
            factory = get_session_factory()

            async def _worker(jid: uuid.UUID, vid_id: str, ch_h: str) -> DownloadJobItem:
                async with sem, factory() as worker_session:
                    return await _process_one(worker_session, jid, vid_id, ch_h)

            jobs_out = list(await asyncio.gather(*(_worker(jid, vid_id, ch_h) for jid, vid_id, ch_h in prepared)))
    finally:
        orphans = [(jid, vid_str) for jid, vid_str, _ in prepared if jid not in finished_jids]
        if orphans:
            cleanup_factory = get_session_factory()
            now_abort = datetime.now(UTC)
            with contextlib.suppress(Exception):
                async with cleanup_factory() as cleanup_session:
                    async with with_tenant_tx(cleanup_session, uid):
                        for ojid, _ in orphans:
                            db_orphan = await cleanup_session.get(DownloadJob, ojid)
                            if db_orphan is not None and db_orphan.status in ("QUEUED", "DOWNLOADING"):
                                db_orphan.status = "FAILED"
                                db_orphan.error = "DOWNLOAD_ABORTED"
                                db_orphan.updated_at = now_abort
                        await cleanup_session.flush()
                    if cleanup_session.in_transaction():
                        await cleanup_session.commit()
            for _, ovid in orphans:
                await finish_task(
                    uid,
                    task_id=f"download_{ovid}",
                    kind="download",
                    label=f"Tải MP4 #{ovid[-6:]}",
                    status="error",
                    detail="Tải video MP4 bị gián đoạn trước khi hoàn tất.",
                    realtime=realtime,
                )

    completed = sum(1 for j in jobs_out if j.status == "COMPLETED")
    failed = len(jobs_out) - completed
    is_batch = len(jobs_out) > 1
    if is_batch:
        lvl = "SUCCESS" if failed == 0 else ("ERROR" if completed == 0 else "WARNING")
        item_errs = [
            {
                "action_status": "DOWNLOAD_FAILED",
                "message": f"Tải video MP4 thất bại: {item.error or 'Không xác định.'}",
                "video_id": item.video_id,
                "job_id": item.id,
            }
            for item in jobs_out
            if item.status != "COMPLETED"
        ]
        await log_activity_batch(
            uid,
            area="download",
            summary_level=lvl,
            summary_action_status="DOWNLOADED" if completed > 0 else "DOWNLOAD_FAILED",
            summary_message=f"Tải hàng loạt {len(jobs_out)} video MP4: {completed} thành công, {failed} lỗi.",
            item_errors=item_errs,
            realtime=realtime,
        )
    elif completed == 1:
        await log_activity(
            uid,
            area="download",
            level="SUCCESS",
            action_status="DOWNLOADED",
            message="Đã tải video MP4 về máy tính thành công.",
            video_id=jobs_out[0].video_id,
            job_id=uuid.UUID(jobs_out[0].id),
            realtime=realtime,
        )
    elif len(jobs_out) == 1:
        await log_activity(
            uid,
            area="download",
            level="ERROR",
            action_status="DOWNLOAD_FAILED",
            message=f"Tải video MP4 thất bại: {jobs_out[0].error or 'Không xác định.'}",
            video_id=jobs_out[0].video_id,
            job_id=uuid.UUID(jobs_out[0].id),
            realtime=realtime,
        )
    return CreateDownloadsResponse(jobs=jobs_out, completed=completed, failed=failed)


async def retry_customer_download(
    session: AsyncSession,
    user: User,
    download_id: str,
    *,
    crawler: TiktokCrawlerService,
    tunnel: TunnelHubProtocol,
    realtime: RealtimeHub,
) -> DownloadJobItem:
    did = _parse_uuid(download_id, "download_id")
    async with with_tenant_tx(session, user.id):
        job = (
            await session.execute(
                select(DownloadJob).where(DownloadJob.id == did, DownloadJob.user_id == user.id)
            )
        ).scalar_one_or_none()
        if job is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy tác vụ tải xuống.")
        video = (
            await session.execute(
                select(TiktokVideo).where(TiktokVideo.user_id == user.id, TiktokVideo.video_id == job.video_id)
            )
        ).scalar_one_or_none()
        if video is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy video tương ứng.")
        ch_handle = ""
        if video.channel_id is not None:
            ch = await session.get(TiktokChannel, video.channel_id)
            if ch is not None:
                ch_handle = ch.handle
    await session.commit()

    final_job = await execute_desktop_download(
        session,
        user,
        job,
        video,
        channel_handle=ch_handle,
        crawler=crawler,
        tunnel=tunnel,
        realtime=realtime,
        target_machine_id=job.device_machine_id or None,
        refresh_url=True,
    )
    if final_job.status == "COMPLETED":
        await log_activity(
            user.id,
            area="download",
            level="SUCCESS",
            action_status="DOWNLOADED",
            message="Tải lại video MP4 về máy tính thành công.",
            video_id=str(final_job.video_id),
            job_id=final_job.id,
            realtime=realtime,
        )
    else:
        await log_activity(
            user.id,
            area="download",
            level="ERROR",
            action_status="DOWNLOAD_FAILED",
            message=f"Tải lại video MP4 thất bại: {final_job.error or 'Không xác định.'}",
            video_id=str(final_job.video_id),
            job_id=final_job.id,
            realtime=realtime,
        )
    return serialize_download_job(final_job)
