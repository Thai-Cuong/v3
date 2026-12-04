"""Shopee account performance, MCN reply, notifications, and channel videos service."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.parsers import safe_float, safe_int
from app.models.auth import User
from app.models.shopee import ShopeeAccountVideo
from app.schemas.accounts import (
    AccountNotificationItem,
    AccountNotificationsResponse,
    AccountPerformanceResponse,
    AccountPerfRange,
    AccountVideoItem,
    AccountVideosResponse,
    BulkDeleteAccountVideoFailure,
    BulkDeleteAccountVideosRequest,
    BulkDeleteAccountVideosResponse,
    DeleteAccountVideoResponse,
    MarkNotificationsReadRequest,
    MarkNotificationsReadResponse,
    McnReplyRequest,
    McnReplyResponse,
)
from app.services.infra.activity_log import log_activity, log_activity_batch
from app.services.infra.task_tracker import track_task
from app.services.shopee.account_serializer import (
    get_owned_account,
    parse_account_uuid,
    upsert_account_videos_page1_tx,
)
from app.services.shopee.gateway_timeline import ShopeeGateway

BULK_DELETE_PACE_SEC = 0.2


async def get_customer_account_performance(
    account_id: str,
    *,
    range_param: AccountPerfRange,
    refresh: bool,
    target_machine_id: str | None,
    current_user: User,
    session: AsyncSession,
    gateway: ShopeeGateway,
) -> AccountPerformanceResponse:
    acc_uuid = parse_account_uuid(account_id)
    async with with_tenant_tx(session, current_user.id):
        acc = await get_owned_account(session, current_user.id, acc_uuid)

    if refresh:
        perf = await gateway.get_performance(
            session,
            current_user,
            acc,
            perf_range=range_param,
            target_machine_id=target_machine_id,
        )
        if range_param in ("7d", "30d"):
            async with with_tenant_tx(session, current_user.id):
                acc = await get_owned_account(session, current_user.id, acc_uuid)
                merged = dict(acc.perf_30d_json or {})
                merged["orders_30d"] = perf["orders"]
                merged["clicks_30d"] = perf["clicks"]
                merged["gmv_30d"] = perf["gmv"]
                merged["est_commission_30d"] = perf["est_commission"]
                merged["net_commission_30d"] = perf["net_commission"]
                merged["latest_data_date"] = str(perf.get("latest_data_date") or "")
                merged["perf_range"] = range_param
                acc.perf_30d_json = merged
                acc.updated_at = datetime.now(UTC)
                await session.flush()
            await session.commit()
        return AccountPerformanceResponse(
            account_id=str(acc.id),
            range=range_param,
            orders=safe_int(perf.get("orders"), 0),
            clicks=safe_int(perf.get("clicks"), 0),
            gmv=safe_float(perf.get("gmv"), 0.0),
            est_commission=safe_float(perf.get("est_commission"), 0.0),
            net_commission=safe_float(perf.get("net_commission"), 0.0),
            latest_data_date=str(perf.get("latest_data_date") or ""),
        )

    cached = acc.perf_30d_json if isinstance(acc.perf_30d_json, dict) else {}
    return AccountPerformanceResponse(
        account_id=str(acc.id),
        range=range_param,
        orders=safe_int(cached.get("orders_30d"), 0),
        clicks=safe_int(cached.get("clicks_30d"), 0),
        gmv=safe_float(cached.get("gmv_30d"), 0.0),
        est_commission=safe_float(cached.get("est_commission_30d"), 0.0),
        net_commission=safe_float(cached.get("net_commission_30d"), 0.0),
        latest_data_date=str(cached.get("latest_data_date") or ""),
    )


async def reply_customer_mcn(
    account_id: str,
    payload: McnReplyRequest,
    current_user: User,
    session: AsyncSession,
    gateway: ShopeeGateway,
) -> McnReplyResponse:
    acc_uuid = parse_account_uuid(account_id)
    async with with_tenant_tx(session, current_user.id):
        acc = await get_owned_account(session, current_user.id, acc_uuid)
    res = await gateway.mcn_reply(
        session,
        current_user,
        acc,
        mcn_id=payload.mcn_id,
        request_id=payload.request_id,
        request_type=payload.request_type,
        is_accept=payload.is_accept,
        target_machine_id=payload.target_machine_id,
    )
    ok_reply = bool(res.get("ok"))
    await log_activity(
        current_user.id,
        area="account",
        level="SUCCESS" if ok_reply else "ERROR",
        action_status="UPDATED" if ok_reply else "FAILED",
        message=(
            f"Đã {'chấp nhận' if payload.is_accept else 'từ chối'} lời mời MCN #{payload.mcn_id} cho tài khoản '{acc.name}'."
            if ok_reply
            else f"Phản hồi lời mời MCN #{payload.mcn_id} thất bại cho tài khoản '{acc.name}'."
        ),
        account_name=acc.name,
        response_code=int(res.get("status_code") or 200),
    )
    return McnReplyResponse(
        ok=ok_reply,
        mcn_id=payload.mcn_id,
        request_id=payload.request_id,
        status_code=int(res.get("status_code") or 200),
    )


async def get_customer_account_notifications(
    account_id: str,
    *,
    refresh: bool,
    limit: int,
    target_machine_id: str | None,
    current_user: User,
    session: AsyncSession,
    gateway: ShopeeGateway,
) -> AccountNotificationsResponse:
    acc_uuid = parse_account_uuid(account_id)
    async with with_tenant_tx(session, current_user.id):
        acc = await get_owned_account(session, current_user.id, acc_uuid)

    if refresh:
        res = await gateway.get_notifications(
            session,
            current_user,
            acc,
            limit=limit,
            target_machine_id=target_machine_id,
        )
        items_raw = res.get("items") or []
        unread_count = safe_int(res.get("unread_count"), 0)
        async with with_tenant_tx(session, current_user.id):
            acc = await get_owned_account(session, current_user.id, acc_uuid)
            acc.notifications_json = items_raw
            perf = dict(acc.perf_30d_json or {})
            perf["unread_notifications"] = unread_count
            acc.perf_30d_json = perf
            acc.updated_at = datetime.now(UTC)
            await session.flush()
        await session.commit()
    else:
        items_raw = list(acc.notifications_json or [])
        perf = acc.perf_30d_json if isinstance(acc.perf_30d_json, dict) else {}
        unread_count = safe_int(perf.get("unread_notifications"), 0)

    items = [
        AccountNotificationItem(
            action_id=str(it.get("action_id") or ""),
            action_cate=safe_int(it.get("action_cate"), 0),
            action_type=safe_int(it.get("action_type"), 0),
            title=str(it.get("title") or ""),
            content=str(it.get("content") or ""),
            images=[str(x) for x in (it.get("images") or [])],
            createtime=safe_int(it.get("createtime"), 0),
            is_unread=bool(it.get("is_unread")),
            url=str(it.get("url") or ""),
        )
        for it in items_raw
        if isinstance(it, dict)
    ]
    return AccountNotificationsResponse(account_id=str(acc.id), unread_count=unread_count, items=items)


async def mark_customer_notifications_read(
    account_id: str,
    payload: MarkNotificationsReadRequest,
    current_user: User,
    session: AsyncSession,
    gateway: ShopeeGateway,
) -> MarkNotificationsReadResponse:
    acc_uuid = parse_account_uuid(account_id)
    async with with_tenant_tx(session, current_user.id):
        acc = await get_owned_account(session, current_user.id, acc_uuid)

    res = await gateway.mark_notifications_read(
        session,
        current_user,
        acc,
        action_ids=payload.action_ids or None,
        category_data=payload.category_data or None,
        target_machine_id=payload.target_machine_id,
    )
    if res.get("ok"):
        async with with_tenant_tx(session, current_user.id):
            acc = await get_owned_account(session, current_user.id, acc_uuid)
            notifs = [dict(n) for n in (acc.notifications_json or []) if isinstance(n, dict)]
            perf = dict(acc.perf_30d_json or {})

            if payload.action_ids:
                id_set = set(payload.action_ids)
                read_set = set(acc.notifications_read_ids_json or [])
                read_set.update(id_set)
                acc.notifications_read_ids_json = sorted(read_set)
                for n in notifs:
                    if str(n.get("action_id") or "") in id_set:
                        n["is_unread"] = False
                acc.notifications_json = notifs
                if notifs:
                    perf["unread_notifications"] = sum(1 for n in notifs if n.get("is_unread"))
            elif res.get("all_read"):
                for n in notifs:
                    n["is_unread"] = False
                acc.notifications_json = notifs
                perf["unread_notifications"] = 0
            else:
                marked_cats = set(res.get("marked_category_ids") or [])
                for n in notifs:
                    if safe_int(n.get("action_cate"), 0) in marked_cats:
                        n["is_unread"] = False
                acc.notifications_json = notifs
                if notifs:
                    perf["unread_notifications"] = sum(1 for n in notifs if n.get("is_unread"))

            acc.perf_30d_json = perf
            acc.updated_at = datetime.now(UTC)
            await session.flush()
        await session.commit()

    marked = len(payload.action_ids) if payload.action_ids else int(res.get("marked_categories") or 0)
    return MarkNotificationsReadResponse(ok=bool(res.get("ok")), marked_count=marked)


async def list_customer_account_videos(
    account_id: str,
    *,
    refresh: bool,
    limit: int,
    page_context: str | None,
    target_machine_id: str | None,
    current_user: User,
    session: AsyncSession,
    gateway: ShopeeGateway,
) -> AccountVideosResponse:
    acc_uuid = parse_account_uuid(account_id)
    ctx = (page_context or "").strip()
    async with with_tenant_tx(session, current_user.id):
        acc = await get_owned_account(session, current_user.id, acc_uuid)

    if refresh:
        res = await gateway.list_account_videos(
            session,
            current_user,
            acc,
            limit=min(limit, 50),
            page_context=ctx,
            target_machine_id=target_machine_id,
        )
        if ctx == "" and (res.get("ok") or res.get("videos")):
            now = datetime.now(UTC)
            async with with_tenant_tx(session, current_user.id):
                db_acc = await get_owned_account(session, current_user.id, acc_uuid)
                await upsert_account_videos_page1_tx(session, current_user.id, db_acc, res, now)
                db_acc.updated_at = now
                await session.flush()
            await session.commit()

        items = [
            AccountVideoItem(
                post_id=str(v["post_id"]),
                video_id=str(v.get("video_id") or ""),
                caption=str(v.get("caption") or ""),
                cover_url=str(v.get("cover_url") or ""),
                video_url=str(v.get("video_url") or ""),
                create_time=safe_int(v.get("create_time"), 0),
                views=safe_int(v.get("views"), 0),
                likes=safe_int(v.get("likes"), 0),
                comments=safe_int(v.get("comments"), 0),
                shares=safe_int(v.get("shares"), 0),
                products_count=safe_int(v.get("products_count"), 0),
            )
            for v in (res.get("videos") or [])
        ]
        return AccountVideosResponse(
            account_id=str(acc.id),
            items=items,
            has_more=bool(res.get("has_more")),
            page_context=str(res.get("page_context") or ""),
        )

    async with with_tenant_tx(session, current_user.id):
        rows = list(
            (
                await session.execute(
                    select(ShopeeAccountVideo)
                    .where(
                        ShopeeAccountVideo.user_id == current_user.id,
                        ShopeeAccountVideo.account_id == acc.id,
                    )
                    .order_by(ShopeeAccountVideo.posted_at.desc().nullslast(), ShopeeAccountVideo.synced_at.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
    items = [
        AccountVideoItem(
            post_id=str(v.post_id),
            video_id=str(v.video_id),
            caption=v.caption,
            cover_url=v.cover_url,
            video_url=v.video_url,
            create_time=safe_int((v.stats_json or {}).get("create_time"), 0),
            views=safe_int((v.stats_json or {}).get("views"), 0),
            likes=safe_int((v.stats_json or {}).get("likes"), 0),
            comments=safe_int((v.stats_json or {}).get("comments"), 0),
            shares=safe_int((v.stats_json or {}).get("shares"), 0),
            products_count=v.products_count,
        )
        for v in rows
    ]
    return AccountVideosResponse(
        account_id=str(acc.id),
        items=items,
        has_more=acc.timeline_has_more,
        page_context=acc.timeline_next_cursor,
    )


async def bulk_delete_customer_account_videos(
    account_id: str,
    payload: BulkDeleteAccountVideosRequest,
    current_user: User,
    session: AsyncSession,
    gateway: ShopeeGateway,
    *,
    pace_sec: float = BULK_DELETE_PACE_SEC,
) -> BulkDeleteAccountVideosResponse:
    acc_uuid = parse_account_uuid(account_id)
    unique_post_ids: list[str] = []
    seen: set[str] = set()
    for raw_pid in payload.post_ids:
        clean = str(raw_pid).strip()
        if clean and clean not in seen:
            seen.add(clean)
            unique_post_ids.append(clean)
    if not unique_post_ids:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message="Cần chọn ít nhất 1 video hợp lệ để xóa.",
        )

    async with with_tenant_tx(session, current_user.id):
        acc = await get_owned_account(session, current_user.id, acc_uuid)

    deleted_post_ids: list[str] = []
    failures: list[BulkDeleteAccountVideoFailure] = []
    del_errors: list[dict[str, Any]] = []
    total_req = len(unique_post_ids)
    uid = current_user.id
    acc_name = acc.name
    del_task_id = f"acc_del_vids_{acc_uuid.hex[:8]}"

    async with track_task(
        uid,
        task_id=del_task_id,
        kind="account",
        label=f"Xóa {total_req} video trên kênh {acc_name}",
        detail=f"Đang xóa 0/{total_req} video trên Shopee...",
        initial_progress=5,
        timeout_sec=600,
        enabled=total_req > 1,
    ) as del_task:
        for idx, post_id in enumerate(unique_post_ids):
            try:
                res = await gateway.delete_account_video(
                    session,
                    current_user,
                    acc,
                    post_id=post_id,
                    target_machine_id=payload.target_machine_id,
                )
                if res.get("ok"):
                    deleted_post_ids.append(post_id)
                else:
                    err_txt = str(res.get("error") or "Không thể xóa video trên Shopee.")
                    failures.append(BulkDeleteAccountVideoFailure(post_id=post_id, error=err_txt))
                    del_errors.append(
                        {
                            "action_status": "FAILED",
                            "message": f"Xóa video Shopee #{post_id} thất bại: {err_txt}",
                            "account_name": acc_name,
                            "video_id": post_id,
                        }
                    )
            except AppError as exc:
                failures.append(BulkDeleteAccountVideoFailure(post_id=post_id, error=exc.message))
                del_errors.append(
                    {
                        "action_status": "FAILED",
                        "message": f"Xóa video Shopee #{post_id} thất bại: {exc.message}",
                        "account_name": acc_name,
                        "video_id": post_id,
                        "response_code": exc.status_code,
                    }
                )
            except Exception as exc:
                failures.append(BulkDeleteAccountVideoFailure(post_id=post_id, error=str(exc)))
                del_errors.append(
                    {
                        "action_status": "FAILED",
                        "message": f"Xóa video Shopee #{post_id} thất bại: {exc}",
                        "account_name": acc_name,
                        "video_id": post_id,
                    }
                )

            if total_req > 1 and idx + 1 < total_req:
                pct = max(10, min(95, int(((idx + 1) / total_req) * 100)))
                await del_task.update(
                    progress=pct,
                    detail=f"Đã xử lý {idx + 1}/{total_req} video ({len(deleted_post_ids)} đã xóa, {len(failures)} lỗi)...",
                )

            if idx < total_req - 1 and pace_sec > 0:
                await asyncio.sleep(pace_sec)

        if deleted_post_ids:
            now = datetime.now(UTC)
            async with with_tenant_tx(session, uid):
                await session.execute(
                    delete(ShopeeAccountVideo).where(
                        ShopeeAccountVideo.user_id == uid,
                        ShopeeAccountVideo.account_id == acc_uuid,
                        ShopeeAccountVideo.post_id.in_(deleted_post_ids),
                    )
                )
                db_acc = await get_owned_account(session, uid, acc_uuid)
                perf = dict(db_acc.perf_30d_json or {})
                prev_cnt = safe_int(perf.get("channel_video_count"), 0)
                perf["channel_video_count"] = max(0, prev_cnt - len(deleted_post_ids))
                db_acc.perf_30d_json = perf
                db_acc.updated_at = now
                await session.flush()
            await session.commit()

        del_summary = f"Xóa hàng loạt {total_req} video trên kênh '{acc_name}': {len(deleted_post_ids)} thành công, {len(failures)} lỗi."
        if len(deleted_post_ids) == 0 and len(failures) > 0:
            await del_task.fail(del_summary)
        else:
            await del_task.complete(del_summary)

    lvl = "SUCCESS" if not failures else ("ERROR" if not deleted_post_ids else "WARNING")
    await log_activity_batch(
        uid,
        area="account",
        summary_level=lvl,
        summary_action_status="DELETED" if deleted_post_ids else "FAILED",
        summary_message=del_summary,
        item_errors=del_errors,
        account_name=acc_name,
    )
    return BulkDeleteAccountVideosResponse(
        account_id=str(acc_uuid),
        requested=total_req,
        deleted_count=len(deleted_post_ids),
        failed_count=len(failures),
        deleted_post_ids=deleted_post_ids,
        failures=failures,
    )


async def delete_customer_account_video(
    account_id: str,
    post_id: str,
    *,
    target_machine_id: str | None,
    current_user: User,
    session: AsyncSession,
    gateway: ShopeeGateway,
) -> DeleteAccountVideoResponse:
    acc_uuid = parse_account_uuid(account_id)
    async with with_tenant_tx(session, current_user.id):
        acc = await get_owned_account(session, current_user.id, acc_uuid)
    res = await gateway.delete_account_video(
        session,
        current_user,
        acc,
        post_id=post_id,
        target_machine_id=target_machine_id,
    )
    if res.get("ok"):
        async with with_tenant_tx(session, current_user.id):
            existing = (
                await session.execute(
                    select(ShopeeAccountVideo).where(
                        ShopeeAccountVideo.user_id == current_user.id,
                        ShopeeAccountVideo.account_id == acc.id,
                        ShopeeAccountVideo.post_id == post_id,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                await session.delete(existing)
            db_acc = await get_owned_account(session, current_user.id, acc_uuid)
            perf = dict(db_acc.perf_30d_json or {})
            prev_cnt = safe_int(perf.get("channel_video_count"), 0)
            perf["channel_video_count"] = max(0, prev_cnt - 1)
            db_acc.perf_30d_json = perf
            await session.flush()
        await session.commit()
    ok_del = bool(res.get("ok"))
    await log_activity(
        current_user.id,
        area="account",
        level="INFO" if ok_del else "ERROR",
        action_status="DELETED" if ok_del else "FAILED",
        message=(
            f"Đã xóa video Shopee #{post_id} trên kênh '{acc.name}'."
            if ok_del
            else f"Xóa video Shopee #{post_id} trên kênh '{acc.name}' thất bại: {res.get('error') or 'Không xác định.'}"
        ),
        account_name=acc.name,
        video_id=post_id,
    )
    return DeleteAccountVideoResponse(
        ok=ok_del,
        account_id=str(acc.id),
        post_id=post_id,
        error=str(res.get("error") or ""),
    )
