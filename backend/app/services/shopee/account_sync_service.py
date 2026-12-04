"""Shopee account check-ip, check-live, full-precheck, sync, and bulk-check service."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session_factory, with_tenant_tx
from app.core.errors import AppError
from app.core.parsers import safe_float, safe_int
from app.core.quota import quota_guard
from app.core.security import decrypt_secret
from app.models.auth import User
from app.models.publishing import UserSetting
from app.schemas.accounts import (
    AccountCheckIpResponse,
    AccountCheckResponse,
    BulkCheckAccountsRequest,
    BulkCheckAccountsResponse,
    BulkCheckItemResult,
    EgressMode,
    ShopeeAccountRow,
    ShopeeCookieStatus,
)
from app.services.infra.activity_log import log_activity, log_activity_batch
from app.services.infra.egress_client import EgressClient
from app.services.infra.task_tracker import track_task
from app.services.infra.webhook_notifier import send_alert_webhook
from app.services.shopee.account_serializer import (
    get_owned_account,
    load_user_account_defaults,
    parse_account_uuid,
    serialize_account_row,
    upsert_account_videos_page1_tx,
)
from app.services.shopee.gateway_timeline import ShopeeGateway


async def _load_sync_max_concurrency(session: AsyncSession, user_id: uuid.UUID) -> int:
    rows = (
        await session.execute(
            select(UserSetting.key, UserSetting.value_json).where(
                UserSetting.user_id == user_id,
                UserSetting.key.in_(("shopee.sync_max_concurrency", "sync.max_concurrency")),
            )
        )
    ).all()
    kv = {str(k): v for k, v in rows}
    raw = kv.get("shopee.sync_max_concurrency")
    if raw is None:
        raw = kv.get("sync.max_concurrency")
    if raw is None or isinstance(raw, bool):
        return 2
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return 2
    return max(1, min(4, val))


async def check_customer_account_ip(
    account_id: str,
    *,
    target_machine_id: str | None,
    current_user: User,
    session: AsyncSession,
    egress: EgressClient,
) -> AccountCheckIpResponse:
    acc_uuid = parse_account_uuid(account_id)
    async with with_tenant_tx(session, current_user.id):
        acc = await get_owned_account(session, current_user.id, acc_uuid)
        mode: EgressMode = "proxy" if acc.egress_mode == "proxy" else "pc_tunnel"
        proxy_raw = decrypt_secret(acc.proxy_url_enc) if (mode == "proxy" and acc.proxy_url_enc) else ""

    if mode == "proxy":
        if not proxy_raw:
            return AccountCheckIpResponse(ok=False, egress_mode="proxy", error="Chưa cấu hình Proxy.")
        res = await egress.test_proxy(proxy_raw)
        async with with_tenant_tx(session, current_user.id):
            acc = await get_owned_account(session, current_user.id, acc_uuid)
            meta = dict(acc.proxy_meta_json or {})
            meta["proxy_status"] = res.proxy_status
            if res.ok and res.proxy_ip:
                meta["proxy_ip"] = res.proxy_ip
                meta["proxy_country"] = res.proxy_country
                meta["proxy_isp"] = res.proxy_isp
                meta["proxy_latency_ms"] = res.proxy_latency_ms
            acc.proxy_meta_json = meta
            acc.updated_at = datetime.now(UTC)
            await session.flush()
        await session.commit()
        if not res.ok:
            await log_activity(
                current_user.id,
                area="account",
                level="ERROR",
                action_status="PROXY_ERROR",
                message=f"Kiểm tra Proxy tài khoản '{acc.name}' thất bại: {res.error or 'Proxy không phản hồi.'}",
                account_name=acc.name,
            )
        return AccountCheckIpResponse(
            ok=res.ok,
            egress_mode="proxy",
            ip=res.proxy_ip,
            country=res.proxy_country,
            isp=res.proxy_isp,
            latency_ms=res.proxy_latency_ms,
            desktop_offline=False,
            error=res.error,
        )

    res = await egress.check_pc_ip(user_id=current_user.id, target_machine_id=target_machine_id)
    if res.error == "DESKTOP_OFFLINE":
        await log_activity(
            current_user.id,
            area="account",
            level="WARNING",
            action_status="PROXY_ERROR",
            message=f"Không kiểm tra được IP máy tính cho tài khoản '{acc.name}' vì ShopeeVideo.exe đang tắt.",
            account_name=acc.name,
        )
        return AccountCheckIpResponse(
            ok=False,
            egress_mode="pc_tunnel",
            ip="",
            desktop_offline=True,
            error="App máy tính chưa kết nối.",
        )

    if res.ok and res.proxy_ip:
        async with with_tenant_tx(session, current_user.id):
            acc = await get_owned_account(session, current_user.id, acc_uuid)
            acc.proxy_meta_json = {
                **(acc.proxy_meta_json or {}),
                "proxy_status": "DIRECT",
                "proxy_ip": res.proxy_ip,
                "proxy_country": res.proxy_country,
                "proxy_isp": res.proxy_isp,
                "proxy_latency_ms": res.proxy_latency_ms,
            }
            acc.updated_at = datetime.now(UTC)
            await session.flush()
        await session.commit()

    return AccountCheckIpResponse(
        ok=res.ok,
        egress_mode="pc_tunnel",
        ip=res.proxy_ip,
        country=res.proxy_country,
        isp=res.proxy_isp,
        latency_ms=res.proxy_latency_ms,
        desktop_offline=False,
        error=res.error,
    )


async def check_customer_account_live(
    account_id: str,
    *,
    target_machine_id: str | None,
    current_user: User,
    session: AsyncSession,
    gateway: ShopeeGateway,
) -> AccountCheckResponse:
    acc_uuid = parse_account_uuid(account_id)
    effective = await quota_guard.resolve_effective_plan(session, current_user)
    async with with_tenant_tx(session, current_user.id):
        acc = await get_owned_account(session, current_user.id, acc_uuid)

    res = await gateway.check_live(session, current_user, acc, target_machine_id=target_machine_id)
    now = datetime.now(UTC)

    async with with_tenant_tx(session, current_user.id):
        acc = await get_owned_account(session, current_user.id, acc_uuid)
        prev_cookie_status = acc.cookie_status
        new_cookie_status = str(res.get("cookie_status") or "UNKNOWN")
        acc.cookie_status = new_cookie_status
        acc.cookie_error = str(res.get("cookie_error") or "")
        if res.get("username"):
            acc.username = str(res["username"])
        if res.get("nickname"):
            acc.nickname = str(res["nickname"])
        if res.get("avatar_url"):
            acc.avatar_url = str(res["avatar_url"])
        if res.get("shop_id"):
            acc.shop_id = str(res["shop_id"])
        perms = dict(acc.permissions_json or {})
        for k in (
            "email_masked",
            "phone_masked",
            "can_post_video",
            "can_attach_cart",
            "max_post_duration",
            "affiliate_item_cnt",
            "payment_lock_status",
        ):
            if res.get(k) is not None:
                perms[k] = res[k]
        acc.permissions_json = perms
        acc.last_checked_at = now
        acc.updated_at = now
        await session.flush()
        def_quota, def_range = await load_user_account_defaults(session, current_user.id)

    await session.commit()
    if new_cookie_status in ("EXPIRED", "ERROR"):
        await log_activity(
            current_user.id,
            area="account",
            level="WARNING" if new_cookie_status == "EXPIRED" else "ERROR",
            action_status="COOKIE_EXPIRED" if new_cookie_status == "EXPIRED" else "FAILED",
            message=acc.cookie_error or f"Tài khoản '{acc.name}' (UID {acc.spc_u}) chuyển sang trạng thái {new_cookie_status}.",
            account_name=acc.name,
        )
    if prev_cookie_status != "EXPIRED" and new_cookie_status == "EXPIRED":
        await send_alert_webhook(
            current_user.id,
            event="account.cookie_expired",
            title=f"Cookie Shopee hết hạn ({acc.name})",
            message=acc.cookie_error or f"Tài khoản '{acc.name}' (UID {acc.spc_u}) đã chuyển sang trạng thái EXPIRED.",
            level="WARNING",
            details={"account_id": str(acc.id), "account_name": acc.name, "spc_u": acc.spc_u},
        )
    row = serialize_account_row(
        acc,
        effective_plan=effective,
        user_default_daily_quota=def_quota,
        user_default_perf_range=def_range,
    )
    return AccountCheckResponse(
        account=row,
        cookie_status=row.cookie_status,
        cookie_error=row.cookie_error,
        requests_made=int(res.get("requests_made") or 0),
    )


async def full_precheck_customer_account(
    account_id: str,
    *,
    target_machine_id: str | None,
    current_user: User,
    session: AsyncSession,
    gateway: ShopeeGateway,
) -> AccountCheckResponse:
    acc_uuid = parse_account_uuid(account_id)
    effective = await quota_guard.resolve_effective_plan(session, current_user)
    async with with_tenant_tx(session, current_user.id):
        acc = await get_owned_account(session, current_user.id, acc_uuid)

    res = await gateway.full_precheck(session, current_user, acc, target_machine_id=target_machine_id)
    now = datetime.now(UTC)

    async with with_tenant_tx(session, current_user.id):
        acc = await get_owned_account(session, current_user.id, acc_uuid)
        prev_cookie_status = acc.cookie_status
        new_cookie_status = str(res.get("cookie_status") or "UNKNOWN")
        acc.cookie_status = new_cookie_status
        acc.cookie_error = str(res.get("cookie_error") or "")
        perms = dict(acc.permissions_json or {})
        perms["precheck_ready"] = bool(res.get("precheck_ready"))
        if res.get("can_post_video") is not None:
            perms["can_post_video"] = res["can_post_video"]
        acc.permissions_json = perms
        acc.last_checked_at = now
        acc.updated_at = now
        await session.flush()
        def_quota, def_range = await load_user_account_defaults(session, current_user.id)

    await session.commit()
    if new_cookie_status in ("EXPIRED", "ERROR"):
        await log_activity(
            current_user.id,
            area="account",
            level="WARNING" if new_cookie_status == "EXPIRED" else "ERROR",
            action_status="COOKIE_EXPIRED" if new_cookie_status == "EXPIRED" else "FAILED",
            message=acc.cookie_error or f"Kiểm tra điều kiện đăng '{acc.name}' thất bại ({new_cookie_status}).",
            account_name=acc.name,
        )
    if prev_cookie_status != "EXPIRED" and new_cookie_status == "EXPIRED":
        await send_alert_webhook(
            current_user.id,
            event="account.cookie_expired",
            title=f"Cookie Shopee hết hạn ({acc.name})",
            message=acc.cookie_error or f"Tài khoản '{acc.name}' (UID {acc.spc_u}) đã chuyển sang trạng thái EXPIRED.",
            level="WARNING",
            details={"account_id": str(acc.id), "account_name": acc.name, "spc_u": acc.spc_u},
        )
    row = serialize_account_row(
        acc,
        effective_plan=effective,
        user_default_daily_quota=def_quota,
        user_default_perf_range=def_range,
    )
    return AccountCheckResponse(
        account=row,
        cookie_status=row.cookie_status,
        cookie_error=row.cookie_error,
        precheck_ready=bool(res.get("precheck_ready")),
        requests_made=int(res.get("requests_made") or 0),
    )


async def sync_customer_account(
    account_id: str,
    *,
    target_machine_id: str | None,
    current_user: User,
    session: AsyncSession,
    gateway: ShopeeGateway,
) -> ShopeeAccountRow:
    acc_uuid = parse_account_uuid(account_id)
    effective = await quota_guard.resolve_effective_plan(session, current_user)
    async with with_tenant_tx(session, current_user.id):
        acc = await get_owned_account(session, current_user.id, acc_uuid)
        def_quota, def_range = await load_user_account_defaults(session, current_user.id)

    perf_range = acc.perf_range if acc.perf_range in ("2d", "yesterday", "7d", "30d") else def_range
    synced = await gateway.sync_account(
        session,
        current_user,
        acc,
        perf_range=perf_range,
        target_machine_id=target_machine_id,
    )
    now = datetime.now(UTC)

    async with with_tenant_tx(session, current_user.id):
        acc = await get_owned_account(session, current_user.id, acc_uuid)
        prev_cookie_status = acc.cookie_status
        live = synced.get("live") or {}
        new_cookie_status = str(live.get("cookie_status") or acc.cookie_status)
        acc.cookie_status = new_cookie_status
        acc.cookie_error = str(live.get("cookie_error") or "")
        if live.get("username"):
            acc.username = str(live["username"])
        if live.get("nickname"):
            acc.nickname = str(live["nickname"])
        if live.get("avatar_url"):
            acc.avatar_url = str(live["avatar_url"])
        if live.get("shop_id"):
            acc.shop_id = str(live["shop_id"])
        if synced.get("affiliate_id"):
            acc.affiliate_id = str(synced["affiliate_id"])

        perms = dict(acc.permissions_json or {})
        for k in (
            "email_masked",
            "phone_masked",
            "can_post_video",
            "can_attach_cart",
            "max_post_duration",
            "affiliate_item_cnt",
            "payment_lock_status",
        ):
            if live.get(k) is not None:
                perms[k] = live[k]
        if synced.get("synced"):
            perms["can_live"] = synced.get("can_live")
            perms["live_permission_msg"] = synced.get("live_permission_msg", "")
            perms["affiliate_frozen_reason"] = synced.get("affiliate_frozen_reason", "")
        acc.permissions_json = perms

        if synced.get("synced"):
            fin = dict(acc.finance_json or {})
            fin["payment_status"] = synced.get("payment_status", fin.get("payment_status", "UNKNOWN"))
            fin["tax_status"] = synced.get("tax_status", fin.get("tax_status", "UNKNOWN"))
            acc.finance_json = fin

            perf_in = synced.get("perf") or {}
            timeline = synced.get("timeline") or {}

            perf = dict(acc.perf_30d_json or {})
            perf["orders_30d"] = safe_int(perf_in.get("orders"), 0)
            perf["clicks_30d"] = safe_int(perf_in.get("clicks"), 0)
            perf["gmv_30d"] = safe_float(perf_in.get("gmv"), 0.0)
            perf["est_commission_30d"] = safe_float(perf_in.get("est_commission"), 0.0)
            perf["net_commission_30d"] = safe_float(perf_in.get("net_commission"), 0.0)
            perf["latest_data_date"] = str(perf_in.get("latest_data_date") or "")
            perf["perf_range"] = perf_range
            perf["unread_notifications"] = safe_int(synced.get("unread_notifications"), 0)
            acc.perf_30d_json = perf

            await upsert_account_videos_page1_tx(session, current_user.id, acc, timeline, now)

        acc.last_checked_at = now
        acc.last_synced_at = now
        acc.updated_at = now
        await session.flush()

    await session.commit()
    if new_cookie_status in ("EXPIRED", "ERROR"):
        await log_activity(
            current_user.id,
            area="account",
            level="WARNING" if new_cookie_status == "EXPIRED" else "ERROR",
            action_status="COOKIE_EXPIRED" if new_cookie_status == "EXPIRED" else "FAILED",
            message=acc.cookie_error or f"Đồng bộ tài khoản '{acc.name}' phát hiện Cookie {new_cookie_status}.",
            account_name=acc.name,
        )
    else:
        await log_activity(
            current_user.id,
            area="account",
            level="SUCCESS",
            action_status="SYNCED",
            message=f"Đã đồng bộ thông tin, hiệu suất và video của tài khoản '{acc.name}'.",
            account_name=acc.name,
        )
    if prev_cookie_status != "EXPIRED" and new_cookie_status == "EXPIRED":
        await send_alert_webhook(
            current_user.id,
            event="account.cookie_expired",
            title=f"Cookie Shopee hết hạn ({acc.name})",
            message=acc.cookie_error or f"Tài khoản '{acc.name}' (UID {acc.spc_u}) đã chuyển sang trạng thái EXPIRED.",
            level="WARNING",
            details={"account_id": str(acc.id), "account_name": acc.name, "spc_u": acc.spc_u},
        )
    return serialize_account_row(
        acc,
        effective_plan=effective,
        user_default_daily_quota=def_quota,
        user_default_perf_range=def_range,
    )


async def bulk_check_customer_accounts(
    payload: BulkCheckAccountsRequest,
    current_user: User,
    session: AsyncSession,
    gateway: ShopeeGateway,
) -> BulkCheckAccountsResponse:
    uid = current_user.id
    async with with_tenant_tx(session, uid):
        sync_conc = await _load_sync_max_concurrency(session, uid)
    await session.commit()

    total_check = len(payload.account_ids)
    check_task_id = f"acc_bulk_check_{uuid.uuid4().hex[:8]}"
    done_check = 0
    check_errors: list[dict[str, Any]] = []

    async with track_task(
        uid,
        task_id=check_task_id,
        kind="account",
        label=f"Kiểm tra {total_check} tài khoản Shopee",
        detail=f"Đang kiểm tra 0/{total_check} tài khoản...",
        initial_progress=5,
        timeout_sec=600,
        enabled=total_check > 1,
    ) as chk_task:

        async def _check_one(work_session: AsyncSession, raw_id: str) -> BulkCheckItemResult:
            nonlocal done_check
            acc_uuid = parse_account_uuid(raw_id)
            try:
                async with with_tenant_tx(work_session, uid):
                    acc = await get_owned_account(work_session, uid, acc_uuid)
                res = await gateway.check_live(
                    work_session,
                    current_user,
                    acc,
                    target_machine_id=payload.target_machine_id,
                )
                status = cast(ShopeeCookieStatus, str(res.get("cookie_status") or "UNKNOWN"))
                async with with_tenant_tx(work_session, uid):
                    acc = await get_owned_account(work_session, uid, acc_uuid)
                    prev_cookie_status = acc.cookie_status
                    acc.cookie_status = status
                    acc.cookie_error = str(res.get("cookie_error") or "")
                    acc.last_checked_at = datetime.now(UTC)
                    acc.updated_at = datetime.now(UTC)
                    acc_name_val = acc.name
                    acc_spc_u = acc.spc_u
                    acc_err_val = acc.cookie_error
                    await work_session.flush()
                await work_session.commit()
                if status in ("EXPIRED", "ERROR"):
                    check_errors.append(
                        {
                            "level": "WARNING" if status == "EXPIRED" else "ERROR",
                            "action_status": "COOKIE_EXPIRED" if status == "EXPIRED" else "FAILED",
                            "message": acc_err_val or f"Tài khoản '{acc_name_val}' (UID {acc_spc_u}) trạng thái {status}.",
                            "account_name": acc_name_val,
                        }
                    )
                if prev_cookie_status != "EXPIRED" and status == "EXPIRED":
                    await send_alert_webhook(
                        uid,
                        event="account.cookie_expired",
                        title=f"Cookie Shopee hết hạn ({acc_name_val})",
                        message=acc_err_val or f"Tài khoản '{acc_name_val}' (UID {acc_spc_u}) đã chuyển sang trạng thái EXPIRED.",
                        level="WARNING",
                        details={"account_id": str(acc_uuid), "account_name": acc_name_val, "spc_u": acc_spc_u},
                    )
                item_res = BulkCheckItemResult(
                    account_id=str(acc_uuid),
                    ok=True,
                    cookie_status=status,
                    error=str(res.get("cookie_error") or ""),
                )
            except AppError as exc:
                check_errors.append(
                    {
                        "action_status": "FAILED",
                        "message": f"Kiểm tra tài khoản Shopee thất bại: {exc.message}",
                        "response_code": exc.status_code,
                    }
                )
                item_res = BulkCheckItemResult(
                    account_id=str(acc_uuid),
                    ok=False,
                    cookie_status="ERROR",
                    error=exc.message,
                )
            done_check += 1
            if total_check > 1 and done_check < total_check:
                pct = max(10, min(95, int((done_check / total_check) * 100)))
                await chk_task.update(progress=pct, detail=f"Đã kiểm tra {done_check}/{total_check} tài khoản...")
            return item_res

        if len(payload.account_ids) <= 1 or sync_conc <= 1:
            results = [await _check_one(session, raw_id) for raw_id in payload.account_ids]
        else:
            sem = asyncio.Semaphore(sync_conc)
            factory = get_session_factory()

            async def _worker(raw_id: str) -> BulkCheckItemResult:
                async with sem, factory() as worker_session:
                    return await _check_one(worker_session, raw_id)

            results = list(await asyncio.gather(*(_worker(rid) for rid in payload.account_ids)))

        live_cnt = sum(1 for r in results if r.cookie_status == "LIVE")
        exp_cnt = sum(1 for r in results if r.cookie_status == "EXPIRED")
        err_cnt = sum(1 for r in results if not r.ok or r.cookie_status == "ERROR")
        summary_msg = (
            f"Kiểm tra hàng loạt {len(results)} tài khoản Shopee: "
            f"{live_cnt} hoạt động, {exp_cnt} hết hạn, {err_cnt} lỗi."
        )
        if live_cnt == 0 and err_cnt > 0:
            await chk_task.fail(summary_msg)
        else:
            await chk_task.complete(summary_msg)

    if total_check > 1:
        lvl = "SUCCESS" if (exp_cnt == 0 and err_cnt == 0) else ("ERROR" if live_cnt == 0 and err_cnt > 0 else "WARNING")
        await log_activity_batch(
            uid,
            area="account",
            summary_level=lvl,
            summary_action_status="SYNCED",
            summary_message=summary_msg,
            item_errors=check_errors,
        )
    elif check_errors:
        ce = check_errors[0]
        await log_activity(
            uid,
            area="account",
            level=str(ce.get("level") or "ERROR"),
            action_status=str(ce.get("action_status") or "FAILED"),
            message=str(ce.get("message") or "Kiểm tra tài khoản Shopee thất bại."),
            account_name=str(ce.get("account_name") or ""),
            response_code=ce.get("response_code"),
        )
    return BulkCheckAccountsResponse(checked_count=len(results), results=results)
