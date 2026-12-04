"""Studio video list query and bulk MixPreset batch execution."""

from __future__ import annotations

import asyncio
import contextlib
import math
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session_factory, with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.models.auth import User
from app.models.matching import ProductMatch, ShopeeProduct
from app.models.studio import MediaAsset, MixPreset, RenderJob
from app.models.tiktok import TiktokChannel, TiktokProduct, TiktokVideo, TiktokVideoProduct
from app.schemas.studio import (
    ApplyMixBulkRequest,
    ApplyMixBulkResponse,
    RenderJobResultItem,
    StudioProductMatchStatus,
    StudioVideoItem,
    StudioVideoListResponse,
    StudioVideoProductSummary,
)
from app.services.infra.activity_log import log_activity, log_activity_batch
from app.services.infra.egress_client import TunnelHubProtocol
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.task_tracker import enqueue_task, finish_task
from app.services.studio.mix_options import load_mix_max_concurrency
from app.services.studio.mix_service import resolve_source_asset_machine, run_mix_for_video
from app.services.studio.presets import compute_studio_mix_status, parse_studio_uuid


async def list_customer_studio_videos(
    session: AsyncSession,
    user: User,
    *,
    page: int = 1,
    page_size: int = 20,
    mix_status: str = "",
    search: str = "",
) -> StudioVideoListResponse:
    """Server-paginated Studio videos cleanly separating NOT_DOWNLOADED / UNMIXED / MIXED / FAILED."""
    async with with_tenant_tx(session, user.id):
        base_stmt = select(TiktokVideo).where(TiktokVideo.user_id == user.id)
        if search.strip():
            q = f"%{search.strip().lower()}%"
            matching_ch_ids = select(TiktokChannel.id).where(
                TiktokChannel.user_id == user.id,
                func.lower(TiktokChannel.handle).like(q),
            )
            base_stmt = base_stmt.where(
                func.lower(TiktokVideo.description).like(q)
                | func.lower(TiktokVideo.video_id).like(q)
                | TiktokVideo.channel_id.in_(matching_ch_ids)
            )

        all_for_counts = list((await session.execute(base_stmt)).scalars().all())
        counts = {"NOT_DOWNLOADED": 0, "UNMIXED": 0, "MIXED": 0, "FAILED": 0}
        for v in all_for_counts:
            counts[compute_studio_mix_status(v)] += 1

        ms = mix_status.strip().upper()
        stmt = base_stmt
        if ms == "NOT_DOWNLOADED":
            stmt = stmt.where((TiktokVideo.local_status == "REMOTE") | (TiktokVideo.asset_id == ""))
        elif ms == "UNMIXED":
            stmt = stmt.where(
                TiktokVideo.local_status == "DOWNLOADED",
                TiktokVideo.asset_id != "",
                TiktokVideo.mix_status != "FAILED",
            )
        elif ms == "MIXED":
            stmt = stmt.where(TiktokVideo.local_status == "MIXED")
        elif ms == "FAILED":
            stmt = stmt.where(TiktokVideo.mix_status == "FAILED")

        total = int((await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one() or 0)
        videos = list(
            (
                await session.execute(
                    stmt.order_by(TiktokVideo.updated_at.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            )
            .scalars()
            .all()
        )

        asset_ids = list({aid for v in videos for aid in (v.asset_id, v.latest_render_asset_id) if aid})
        machine_map: dict[str, str] = {}
        if asset_ids:
            a_rows = (
                await session.execute(
                    select(MediaAsset.asset_id, MediaAsset.device_machine_id).where(
                        MediaAsset.user_id == user.id,
                        MediaAsset.asset_id.in_(asset_ids),
                    )
                )
            ).all()
            for aid, mid in a_rows:
                machine_map.setdefault(aid, mid)

        ch_ids = {v.channel_id for v in videos if v.channel_id is not None}
        ch_map: dict[uuid.UUID, str] = {}
        if ch_ids:
            ch_rows = (
                await session.execute(
                    select(TiktokChannel.id, TiktokChannel.handle).where(
                        TiktokChannel.user_id == user.id,
                        TiktokChannel.id.in_(ch_ids),
                    )
                )
            ).all()
            ch_map = {cid: h for cid, h in ch_rows}

        vid_ids = [v.video_id for v in videos]
        first_prod_map: dict[str, StudioVideoProductSummary] = {}
        if vid_ids:
            link_rows = (
                await session.execute(
                    select(TiktokVideoProduct.video_id, TiktokProduct)
                    .join(
                        TiktokProduct,
                        (TiktokProduct.user_id == TiktokVideoProduct.user_id)
                        & (TiktokProduct.product_id == TiktokVideoProduct.product_id),
                    )
                    .where(
                        TiktokVideoProduct.user_id == user.id,
                        TiktokVideoProduct.video_id.in_(vid_ids),
                    )
                    .order_by(TiktokVideoProduct.created_at.asc())
                )
            ).all()
            first_tp_by_vid: dict[str, TiktokProduct] = {}
            for vid_key, tp in link_rows:
                first_tp_by_vid.setdefault(vid_key, tp)

            tp_uuids = list({tp.id for tp in first_tp_by_vid.values()})
            best_match_by_tp: dict[uuid.UUID, tuple[StudioProductMatchStatus, str]] = {}
            if tp_uuids:
                pm_rows = (
                    await session.execute(
                        select(
                            ProductMatch.tiktok_product_id,
                            ProductMatch.status,
                            ShopeeProduct.title,
                            ProductMatch.confidence,
                        )
                        .join(
                            ShopeeProduct,
                            (ShopeeProduct.user_id == ProductMatch.user_id)
                            & (ShopeeProduct.id == ProductMatch.shopee_product_id),
                        )
                        .where(
                            ProductMatch.user_id == user.id,
                            ProductMatch.tiktok_product_id.in_(tp_uuids),
                            ProductMatch.status.in_(("CONFIRMED", "REVIEW")),
                        )
                        .order_by(ProductMatch.confidence.desc())
                    )
                ).all()
                for tp_uid, pm_status, sp_title, _ in pm_rows:
                    cur = best_match_by_tp.get(tp_uid)
                    if pm_status == "CONFIRMED":
                        if cur is None or cur[0] != "CONFIRMED":
                            best_match_by_tp[tp_uid] = ("CONFIRMED", sp_title or "")
                    elif pm_status == "REVIEW" and cur is None:
                        best_match_by_tp[tp_uid] = ("REVIEW", "")

            for vid_key, tp in first_tp_by_vid.items():
                m_status, sp_title = best_match_by_tp.get(tp.id, ("UNMATCHED", ""))
                first_prod_map[vid_key] = StudioVideoProductSummary(
                    title=tp.title or "",
                    shopee_title=sp_title if m_status == "CONFIRMED" else "",
                    match_status=m_status,
                )
    await session.commit()

    items = [
        StudioVideoItem(
            id=str(v.id),
            video_id=str(v.video_id),
            channel_handle=ch_map.get(v.channel_id, "") if v.channel_id else "",
            description=v.description,
            cover_url=v.cover_url,
            duration_sec=int(v.duration_sec),
            local_status=v.local_status,
            mix_status=compute_studio_mix_status(v),
            asset_id=v.asset_id,
            latest_render_id=str(v.latest_render_id) if v.latest_render_id else None,
            latest_render_asset_id=v.latest_render_asset_id,
            last_preset_name=v.last_preset_name,
            device_machine_id=machine_map.get(v.asset_id) or machine_map.get(v.latest_render_asset_id, ""),
            first_product=first_prod_map.get(v.video_id),
            updated_at=v.updated_at,
        )
        for v in videos
    ]
    total_pages = math.ceil(total / page_size) if total > 0 else 0
    return StudioVideoListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
        counts=counts,
    )


async def apply_customer_mix_bulk(
    session: AsyncSession,
    user: User,
    body: ApplyMixBulkRequest,
    *,
    tunnel: TunnelHubProtocol,
    realtime: RealtimeHub,
) -> ApplyMixBulkResponse:
    """Apply MixPreset to 1..N downloaded videos; HARD BLOCK 409 ASSET_NOT_DOWNLOADED if any is REMOTE (TC-5.3)."""
    pid = parse_studio_uuid(body.preset_id, "preset_id")
    async with with_tenant_tx(session, user.id):
        preset = (
            await session.execute(
                select(MixPreset).where(MixPreset.id == pid, MixPreset.user_id == user.id)
            )
        ).scalar_one_or_none()
        if preset is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy preset mix.")
        max_conc = await load_mix_max_concurrency(session, user.id)
        preset_id_val = preset.id
        preset_name_val = preset.name
        preset_params = dict(preset.params_json) if isinstance(preset.params_json, dict) else {}
    await session.commit()

    uid = user.id
    clean_vids = list(dict.fromkeys(v.strip() for v in body.video_ids if v.strip()))
    queued_rjob_map: dict[str, uuid.UUID] = {}
    if len(clean_vids) > 1:
        async with with_tenant_tx(session, uid):
            for vid_id in clean_vids:
                video = (
                    await session.execute(
                        select(TiktokVideo).where(TiktokVideo.user_id == uid, TiktokVideo.video_id == vid_id)
                    )
                ).scalar_one_or_none()
                if video is None:
                    raise AppError(
                        status_code=404,
                        code=ErrorCode.NOT_FOUND,
                        message=f"Không tìm thấy video {vid_id}.",
                        details={"video_id": vid_id},
                    )
                _, target_mid = await resolve_source_asset_machine(session, uid, video, tunnel)
                qjob = RenderJob(
                    user_id=uid,
                    video_id=video.video_id,
                    preset_id=preset_id_val,
                    device_machine_id=target_mid,
                    status="QUEUED",
                )
                session.add(qjob)
                await session.flush()
                queued_rjob_map[vid_id] = qjob.id
        await session.commit()
        q_mix_msg = f"Đang xếp hàng chờ luồng Mix ({preset_name_val}, tối đa {max_conc} cùng lúc)..."
        for vid_id, qjid in queued_rjob_map.items():
            await enqueue_task(
                uid,
                task_id=f"mix_{vid_id}",
                kind="mix",
                label=f"Mix video #{vid_id[-6:]}",
                detail=q_mix_msg,
                realtime=realtime,
            )
            await realtime.emit(
                uid,
                "mix.progress",
                {
                    "render_job_id": str(qjid),
                    "video_id": vid_id,
                    "status": "QUEUED",
                    "progress": 0,
                    "message": q_mix_msg,
                },
            )

    results: list[RenderJobResultItem] = []
    finished_vids: set[str] = set()
    try:
        if len(clean_vids) <= 1 or max_conc <= 1:
            for vid_id in clean_vids:
                res = await run_mix_for_video(
                    session,
                    user,
                    video_id=vid_id,
                    preset_id=preset_id_val,
                    preset_name=preset_name_val,
                    params=preset_params,
                    tunnel=tunnel,
                    realtime=realtime,
                    existing_render_job_id=queued_rjob_map.get(vid_id),
                )
                finished_vids.add(vid_id)
                results.append(res)
        else:
            sem = asyncio.Semaphore(max_conc)
            factory = get_session_factory()

            async def _worker(vid_id: str) -> RenderJobResultItem:
                async with sem, factory() as worker_session:
                    res_item = await run_mix_for_video(
                        worker_session,
                        user,
                        video_id=vid_id,
                        preset_id=preset_id_val,
                        preset_name=preset_name_val,
                        params=preset_params,
                        tunnel=tunnel,
                        realtime=realtime,
                        existing_render_job_id=queued_rjob_map.get(vid_id),
                    )
                    finished_vids.add(vid_id)
                    return res_item

            results = list(await asyncio.gather(*(_worker(v) for v in clean_vids)))
    finally:
        orphans = [(vid_id, qjid) for vid_id, qjid in queued_rjob_map.items() if vid_id not in finished_vids]
        if orphans:
            cleanup_factory = get_session_factory()
            now_abort = datetime.now(UTC)
            with contextlib.suppress(Exception):
                async with cleanup_factory() as cleanup_session:
                    async with with_tenant_tx(cleanup_session, uid):
                        for _ovid, ojid in orphans:
                            db_orj = await cleanup_session.get(RenderJob, ojid)
                            if db_orj is not None and db_orj.status in ("QUEUED", "RUNNING"):
                                db_orj.status = "FAILED"
                                db_orj.error = "MIX_ABORTED"
                                db_orj.updated_at = now_abort
                        await cleanup_session.flush()
                    if cleanup_session.in_transaction():
                        await cleanup_session.commit()
            for ovid, _ojid in orphans:
                await finish_task(
                    uid,
                    task_id=f"mix_{ovid}",
                    kind="mix",
                    label=f"Mix video #{ovid[-6:]}",
                    status="error",
                    detail="Mix video bị gián đoạn trước khi hoàn tất.",
                    realtime=realtime,
                )

    completed = sum(1 for r in results if r.status == "COMPLETED")
    failed = len(results) - completed
    is_batch = len(results) > 1
    if is_batch:
        lvl = "SUCCESS" if failed == 0 else ("ERROR" if completed == 0 else "WARNING")
        item_errs = [
            {
                "action_status": "MIX_FAILED",
                "message": f"Mix video thất bại ({preset_name_val}): {r.error or 'Lỗi xử lý FFmpeg.'}",
                "video_id": r.video_id,
                "job_id": r.render_job_id,
            }
            for r in results
            if r.status != "COMPLETED"
        ]
        await log_activity_batch(
            uid,
            area="mix",
            summary_level=lvl,
            summary_action_status="MIXED" if completed > 0 else "MIX_FAILED",
            summary_message=f"Mix hàng loạt {len(results)} video ({preset_name_val}): {completed} thành công, {failed} lỗi.",
            item_errors=item_errs,
            realtime=realtime,
        )
    elif completed == 1:
        await log_activity(
            uid,
            area="mix",
            level="SUCCESS",
            action_status="MIXED",
            message=f"Đã Mix xong video bằng mẫu {preset_name_val}.",
            video_id=results[0].video_id,
            job_id=uuid.UUID(results[0].render_job_id),
            realtime=realtime,
        )
    elif len(results) == 1:
        await log_activity(
            uid,
            area="mix",
            level="ERROR",
            action_status="MIX_FAILED",
            message=f"Mix video thất bại ({preset_name_val}): {results[0].error or 'Lỗi xử lý FFmpeg.'}",
            video_id=results[0].video_id,
            job_id=uuid.UUID(results[0].render_job_id),
            realtime=realtime,
        )
    return ApplyMixBulkResponse(completed=completed, failed=failed, results=results)
