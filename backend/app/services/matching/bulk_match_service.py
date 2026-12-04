"""Bulk auto-matching orchestration (Method A) and Redis status lookup."""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from datetime import UTC, datetime
from typing import Literal, cast

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_session_factory, with_tenant_tx
from app.core.errors import AppError
from app.core.redis_client import get_redis_cache
from app.models.auth import User
from app.models.matching import ProductMatch
from app.models.publishing import UserSetting
from app.models.tiktok import TiktokProduct
from app.schemas.matching import BulkAutoMatchRequest, BulkAutoMatchStatusResponse
from app.services.infra.activity_log import log_activity
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.task_tracker import track_task
from app.services.matching.image_crop import is_image_fetch_recoverable_error
from app.services.matching.media_service import (
    clean_product_images,
    needs_image_rescue,
    pick_image_at_index,
    refresh_product_media_from_source_video,
    resolve_shopee_account,
)
from app.services.matching.search_engine import MatcherEngine
from app.services.tiktok.crawler_service import TiktokCrawlerService


async def bulk_auto_match_customer_products(
    session: AsyncSession,
    user: User,
    body: BulkAutoMatchRequest,
    *,
    matcher: MatcherEngine,
    crawler: TiktokCrawlerService,
    realtime: RealtimeHub,
) -> BulkAutoMatchStatusResponse:
    """Method A bulk search: reuse always-on product memory or find & rank Shopee candidates for 1-click user review."""
    account = await resolve_shopee_account(session, user, body.account_id)

    eff_mode: Literal["hybrid", "image", "text"] = body.mode
    eff_limit = 30
    match_conc = 2
    async with with_tenant_tx(session, user.id):
        s_rows = (
            await session.execute(
                select(UserSetting).where(
                    UserSetting.user_id == user.id,
                    UserSetting.key.in_(
                        (
                            "matching.default_mode",
                            "matching.max_concurrency",
                            "shopee.search_result_limit",
                        )
                    ),
                )
            )
        ).scalars().all()
        kv = {r.key: r.value_json for r in s_rows}
        if "mode" not in body.model_fields_set and isinstance(kv.get("matching.default_mode"), str):
            cand_mode = str(kv["matching.default_mode"]).strip().lower()
            if cand_mode in ("hybrid", "image", "text"):
                eff_mode = cast(Literal["hybrid", "image", "text"], cand_mode)

        raw_conc = kv.get("matching.max_concurrency")
        if raw_conc is not None and not isinstance(raw_conc, bool):
            with contextlib.suppress(TypeError, ValueError):
                match_conc = max(1, min(4, int(raw_conc)))

        raw_lim = kv.get("shopee.search_result_limit")
        if raw_lim is not None and not isinstance(raw_lim, bool):
            with contextlib.suppress(TypeError, ValueError):
                eff_limit = max(5, min(50, int(raw_lim)))

        stmt = select(TiktokProduct).where(TiktokProduct.user_id == user.id)
        if body.product_ids:
            stmt = stmt.where(TiktokProduct.product_id.in_(body.product_ids))
        else:
            stmt = stmt.where(TiktokProduct.auto_match_status == "PENDING").limit(50)
        targets = list((await session.execute(stmt)).scalars().all())
    await session.commit()

    async def _process_one(work_session: AsyncSession, target_id: uuid.UUID) -> tuple[int, int, int]:
        try:
            async with with_tenant_tx(work_session, user.id):
                tp = await work_session.get(TiktokProduct, target_id)
                if tp is None or tp.user_id != user.id:
                    return 0, 0, 0
                confirmed_now = int(
                    (
                        await work_session.execute(
                            select(func.count(ProductMatch.id)).where(
                                ProductMatch.user_id == user.id,
                                ProductMatch.tiktok_product_id == tp.id,
                                ProductMatch.status == "CONFIRMED",
                            )
                        )
                    ).scalar_one()
                    or 0
                )
                if confirmed_now > 0:
                    tp.auto_match_status = "MATCHED"
                    tp.updated_at = datetime.now(UTC)
                    await work_session.flush()
                    reused = True
                else:
                    reused = False
            await work_session.commit()
            if reused:
                return 1, 0, 0

            kw = (tp.title or tp.anchor_keyword or "").strip()
            clean_cover, clean_imgs = clean_product_images(tp.images_json, tp.cover_url)
            tp_image_url = pick_image_at_index(clean_imgs, clean_cover, 0)
            did_rescue = False
            if eff_mode in ("hybrid", "image") and needs_image_rescue(tp_image_url):
                did_rescue = True
                with contextlib.suppress(AppError):
                    refreshed = await refresh_product_media_from_source_video(
                        work_session,
                        user,
                        tp.product_id,
                        crawler=crawler,
                        target_machine_id=body.target_machine_id,
                    )
                    rescued = pick_image_at_index(refreshed.images, refreshed.cover_url, 0)
                    if rescued:
                        tp_image_url = rescued
            if not kw and not (eff_mode in ("hybrid", "image") and tp_image_url):
                return 0, 0, 0

            try:
                res = await matcher.search_and_rank(
                    work_session,
                    user,
                    account,
                    mode=eff_mode,
                    keyword=kw,
                    image_url=tp_image_url if eff_mode in ("hybrid", "image") else "",
                    limit=eff_limit,
                    tiktok_product=tp,
                    target_machine_id=body.target_machine_id,
                )
            except AppError as exc:
                if (
                    not did_rescue
                    and eff_mode in ("hybrid", "image")
                    and is_image_fetch_recoverable_error(exc)
                ):
                    refreshed = await refresh_product_media_from_source_video(
                        work_session,
                        user,
                        tp.product_id,
                        crawler=crawler,
                        target_machine_id=body.target_machine_id,
                    )
                    rescued = pick_image_at_index(refreshed.images, refreshed.cover_url, 0)
                    if not rescued or needs_image_rescue(rescued):
                        raise
                    res = await matcher.search_and_rank(
                        work_session,
                        user,
                        account,
                        mode=eff_mode,
                        keyword=kw,
                        image_url=rescued,
                        limit=eff_limit,
                        tiktok_product=tp,
                        target_machine_id=body.target_machine_id,
                    )
                else:
                    raise

            missing_comm_pairs = [
                (c.item_id, c.shop_id)
                for c in res.candidates[:10]
                if c.comm_rate <= 0 and c.item_id.isdigit() and c.shop_id.isdigit()
            ]
            if missing_comm_pairs:
                with contextlib.suppress(Exception):
                    await matcher.refresh_commissions(
                        work_session,
                        user,
                        account,
                        missing_comm_pairs,
                        target_machine_id=body.target_machine_id,
                    )

            async with with_tenant_tx(work_session, user.id):
                db_tp = await work_session.get(TiktokProduct, tp.id)
                if db_tp is not None:
                    db_tp.auto_match_status = "REVIEW"
                    db_tp.updated_at = datetime.now(UTC)
                    await work_session.flush()
            await work_session.commit()
            return 0, 1, 0
        except Exception:
            if work_session.in_transaction():
                with contextlib.suppress(Exception):
                    await work_session.rollback()
            return 0, 0, 1

    uid = user.id
    target_ids = [tp.id for tp in targets]
    total_targets = len(target_ids)
    rc = get_redis_cache()
    key = get_settings().prefixed_key(f"match_bulk:{uid}")

    done_counter = 0
    outcomes: list[tuple[int, int, int]] = []
    batch_finished = False

    async with track_task(
        uid,
        task_id="matching_batch",
        kind="matching",
        label="Ghép sản phẩm tự động",
        detail=f"Đang tìm ghép tự động {total_targets} sản phẩm Shopee...",
        initial_progress=5,
        timeout_sec=900,
        enabled=total_targets > 0,
        realtime=realtime,
    ) as match_task:
        try:
            if total_targets > 0:
                start_payload = BulkAutoMatchStatusResponse(
                    running=True,
                    total=total_targets,
                    processed=0,
                    auto_confirmed=0,
                    review_needed=0,
                    errors=0,
                    updated_at=datetime.now(UTC).isoformat(),
                )
                await rc.set(key, start_payload.model_dump_json(), ex=3600)
                await realtime.emit(
                    uid,
                    "matching.updated",
                    {
                        **start_payload.model_dump(),
                        "status": "RUNNING",
                        "progress": 5,
                        "message": f"Đang tìm ghép tự động {total_targets} sản phẩm Shopee...",
                    },
                )

            async def _track_progress(tid: uuid.UUID, work_session: AsyncSession) -> tuple[int, int, int]:
                nonlocal done_counter
                res_tuple = await _process_one(work_session, tid)
                done_counter += 1
                if total_targets > 1 and done_counter < total_targets:
                    pct = max(10, min(95, int((done_counter / total_targets) * 100)))
                    prog_msg = f"Đang tìm ghép sản phẩm ({done_counter}/{total_targets})..."
                    await match_task.update(progress=pct, detail=prog_msg)
                    await realtime.emit(
                        uid,
                        "matching.updated",
                        {
                            "running": True,
                            "status": "RUNNING",
                            "total": total_targets,
                            "processed": done_counter,
                            "progress": pct,
                            "message": prog_msg,
                            "updated_at": datetime.now(UTC).isoformat(),
                        },
                    )
                return res_tuple

            if len(target_ids) <= 1 or match_conc <= 1:
                outcomes = [await _track_progress(tid, session) for tid in target_ids]
            else:
                sem = asyncio.Semaphore(match_conc)
                factory = get_session_factory()

                async def _worker(tid: uuid.UUID) -> tuple[int, int, int]:
                    async with sem, factory() as worker_session:
                        return await _track_progress(tid, worker_session)

                outcomes = list(await asyncio.gather(*(_worker(tid) for tid in target_ids)))

            processed = len(outcomes)
            auto_confirmed = sum(o[0] for o in outcomes)
            review_needed = sum(o[1] for o in outcomes)
            errors = sum(o[2] for o in outcomes)

            summary_msg = (
                f"Tìm ghép tự động {processed} sản phẩm: "
                f"{auto_confirmed} tự khớp, {review_needed} chờ duyệt, {errors} lỗi."
            )
            status_payload = BulkAutoMatchStatusResponse(
                running=False,
                total=len(targets),
                processed=processed,
                auto_confirmed=auto_confirmed,
                review_needed=review_needed,
                errors=errors,
                updated_at=datetime.now(UTC).isoformat(),
            )
            await rc.set(key, status_payload.model_dump_json(), ex=3600)
            batch_finished = True
            if total_targets > 0:
                is_all_failed = errors > 0 and auto_confirmed == 0 and review_needed == 0
                if is_all_failed:
                    await match_task.fail(summary_msg)
                else:
                    await match_task.complete(summary_msg)
                await realtime.emit(
                    uid,
                    "matching.updated",
                    {
                        **status_payload.model_dump(),
                        "status": "FAILED" if is_all_failed else "COMPLETED",
                        "progress": 100,
                        "message": summary_msg,
                    },
                )
                lvl = "SUCCESS" if errors == 0 else ("ERROR" if is_all_failed else "WARNING")
                await log_activity(
                    uid,
                    area="matching",
                    level=lvl,
                    action_status="MATCHED" if lvl != "ERROR" else "FAILED",
                    message=summary_msg,
                    realtime=realtime,
                )
            return status_payload
        finally:
            if not batch_finished and total_targets > 0:
                with contextlib.suppress(Exception):
                    aborted_payload = BulkAutoMatchStatusResponse(
                        running=False,
                        total=total_targets,
                        processed=done_counter,
                        auto_confirmed=0,
                        review_needed=0,
                        errors=max(1, total_targets - done_counter),
                        updated_at=datetime.now(UTC).isoformat(),
                    )
                    await rc.set(key, aborted_payload.model_dump_json(), ex=3600)


async def get_customer_bulk_auto_status(user: User) -> BulkAutoMatchStatusResponse:
    rc = get_redis_cache()
    key = get_settings().prefixed_key(f"match_bulk:{user.id}")
    raw = await rc.get(key)
    if isinstance(raw, str) and raw:
        try:
            return BulkAutoMatchStatusResponse(**json.loads(raw))
        except Exception:
            pass
    return BulkAutoMatchStatusResponse()
