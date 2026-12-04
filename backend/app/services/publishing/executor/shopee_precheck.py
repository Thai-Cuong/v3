"""Stage 4a of PublishExecutor: APIs 01-03 prechecks, optional shop vouchers, and Dry-Run stop point."""

from __future__ import annotations

import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, cast

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.models.auth import User
from app.models.publishing import PublishJob
from app.models.shopee import ShopeeAccount
from app.models.studio import MediaAsset
from app.services.infra.activity_log import emit_event_logged
from app.services.infra.realtime_hub import RealtimeHub
from app.services.infra.tunnel_proxy_client import TunnelProxyClient
from app.services.publishing.executor.retry_policy import (
    PublishExecutionResult,
    log_publish_activity,
    record_transition,
    update_checkpoint,
)
from app.services.publishing.executor.vod_crypto import (
    CONTENT_CHECK_URL,
    POST_PRECHECK_URL,
    SHOP_VOUCHERS_URL,
    TEXT_PRECHECK_URL,
    build_post_create_payload,
    parse_json_dict,
    parse_strict_int64,
)
from app.services.shopee.gateway_timeline import ShopeeGateway
from app.services.shopee.headers import DeviceInfo, HeaderGroup

EmitProgressFn = Callable[..., Awaitable[None]]
MarkTerminalFn = Callable[..., Awaitable[None]]


@dataclass
class PrecheckStageOutcome:
    ok: bool
    extra_context: str = ""
    vouchers_list: list[dict[str, Any]] = field(default_factory=list)
    early_result: PublishExecutionResult | None = None


async def fetch_shop_vouchers(
    session: AsyncSession,
    *,
    gateway: ShopeeGateway,
    user: User,
    account: ShopeeAccount,
    cookie_str: str,
    proxy_url: str,
    dev: DeviceInfo,
    products: list[dict[str, Any]],
    target_machine_id: str | None,
) -> list[dict[str, Any]]:
    """Best-effort `shop/01_get_shop_vouchers` (Unsigned Mobile) for attached cart products."""
    shop_to_items: dict[int, list[int]] = {}
    for p in products:
        sid = int(p.get("shop_id") or 0)
        iid = int(p.get("item_id") or 0)
        if sid > 0 and iid > 0:
            shop_to_items.setdefault(sid, []).append(iid)

    vouchers_out: list[dict[str, Any]] = []
    now_ts = int(time.time())
    egress_mode = cast(Literal["pc_tunnel", "proxy"], account.egress_mode)
    for shop_id_int, item_ids in shop_to_items.items():
        try:
            url = f"{SHOP_VOUCHERS_URL}?shopid={shop_id_int}&with_claiming_status=true"
            resp = await gateway.request(
                session,
                user,
                method="GET",
                url=url,
                action="shopee.shop.vouchers",
                cookie_str=cookie_str,
                egress_mode=egress_mode,
                proxy_url=proxy_url or None,
                account_id=account.id,
                device_profile_name=account.device_profile_name,
                device_info=dev,
                header_group=HeaderGroup.UNSIGNED_MOBILE,
                target_machine_id=target_machine_id,
            )
            body = parse_json_dict(resp)
            if resp.status_code != 200 or int(body.get("error", -1)) != 0:
                continue
            vlist = (body.get("data") or {}).get("voucher_list") or []
            for v in vlist:
                if not isinstance(v, dict):
                    continue
                if v.get("disabled") or v.get("fully_used") or v.get("fully_claimed"):
                    continue
                if int(v.get("percentage_used") or 0) >= 100:
                    continue
                end_time = int(v.get("end_time") or 0)
                if end_time and end_time <= now_ts:
                    continue
                promo_raw = v.get("promotionid")
                code_str = str(v.get("voucher_code") or "").strip()
                if promo_raw is None or not code_str:
                    continue
                promo_id = parse_strict_int64(promo_raw, "promotion_id")
                vouchers_out.append(
                    {
                        "shop_item_ids": item_ids,
                        "promotion_id": promo_id,
                        "voucher_code": code_str,
                    }
                )
                break
        except Exception:
            continue
    return vouchers_out


async def run_shopee_prechecks_stage(
    session: AsyncSession,
    *,
    gateway: ShopeeGateway,
    emit_progress: EmitProgressFn,
    mark_terminal: MarkTerminalFn,
    execution_mode: Literal["api", "worker"],
    realtime_hub: RealtimeHub | None,
    tunnel_proxy_client: TunnelProxyClient,
    enable_shop_vouchers: bool,
    user: User,
    account: ShopeeAccount,
    job_id: uuid.UUID,
    prev_status: str,
    job_video_id: str,
    resolved_asset_id: str,
    media_asset: MediaAsset,
    target_machine_id: str,
    cookie_str: str,
    proxy_url: str,
    egress_mode: Literal["pc_tunnel", "proxy"],
    dev_info: DeviceInfo,
    clean_caption: str,
    wire_products: list[dict[str, Any]],
    dry_run: bool,
    fallback_note: str,
    steps_completed: list[str],
) -> PrecheckStageOutcome:
    """Run APIs 01-03 + optional shop vouchers; stop and return `DRYRUN_OK` if `dry_run=True`."""
    user_id = user.id
    from_status = prev_status if dry_run else "RUNNING"

    # API 01: text/precheck
    resp_01 = await gateway.request(
        session,
        user,
        method="POST",
        url=TEXT_PRECHECK_URL,
        action="shopee.publish.text_precheck",
        cookie_str=cookie_str,
        egress_mode=egress_mode,
        proxy_url=proxy_url or None,
        account_id=account.id,
        device_profile_name=account.device_profile_name,
        device_info=dev_info,
        header_group=HeaderGroup.SIGNED_MOBILE,
        body_json={"text": clean_caption},
        target_machine_id=target_machine_id,
    )
    body_01 = parse_json_dict(resp_01)
    code_01 = int(body_01.get("code", -1)) if body_01 else -1
    if resp_01.status_code != 200 or code_01 != 0:
        err_msg = str(body_01.get("msg") or f"text/precheck thất bại (HTTP {resp_01.status_code}, code={code_01})")
        await mark_terminal(
            session,
            user_id=user_id,
            job_id=job_id,
            from_status=from_status,
            to_status="FAILED",
            checkpoint="CLAIMED",
            error_code="TEXT_PRECHECK_FAILED",
            error_message=err_msg,
            response_code=code_01 if code_01 != -1 else resp_01.status_code,
            account_name=account.name,
            video_id=job_video_id,
        )
        return PrecheckStageOutcome(
            ok=False,
            early_result=PublishExecutionResult(
                ok=False,
                dry_run=dry_run,
                job_id=job_id,
                status="FAILED",
                checkpoint="CLAIMED",
                error_code="TEXT_PRECHECK_FAILED",
                error_message=err_msg,
                steps_completed=steps_completed,
            ),
        )
    steps_completed.append("01_text_precheck")
    await emit_progress(
        user_id=user_id,
        job_id=job_id,
        stage="text_precheck",
        status="RUNNING" if not dry_run else prev_status,
        progress=15,
        message="Kiểm duyệt văn bản & hashtag hợp lệ.",
    )

    # API 02: content_check
    resp_02 = await gateway.request(
        session,
        user,
        method="POST",
        url=CONTENT_CHECK_URL,
        action="shopee.publish.content_check",
        cookie_str=cookie_str,
        egress_mode=egress_mode,
        proxy_url=proxy_url or None,
        account_id=account.id,
        device_profile_name=account.device_profile_name,
        device_info=dev_info,
        header_group=HeaderGroup.SIGNED_MOBILE,
        body_json={"content": clean_caption},
        target_machine_id=target_machine_id,
    )
    body_02 = parse_json_dict(resp_02)
    code_02 = int(body_02.get("code", -1)) if body_02 else -1
    if resp_02.status_code != 200 or code_02 != 0:
        err_msg = str(body_02.get("msg") or f"content_check thất bại (HTTP {resp_02.status_code}, code={code_02})")
        await mark_terminal(
            session,
            user_id=user_id,
            job_id=job_id,
            from_status=from_status,
            to_status="FAILED",
            checkpoint="CLAIMED",
            error_code="CONTENT_CHECK_FAILED",
            error_message=err_msg,
            response_code=code_02 if code_02 != -1 else resp_02.status_code,
            account_name=account.name,
            video_id=job_video_id,
        )
        return PrecheckStageOutcome(
            ok=False,
            early_result=PublishExecutionResult(
                ok=False,
                dry_run=dry_run,
                job_id=job_id,
                status="FAILED",
                checkpoint="CLAIMED",
                error_code="CONTENT_CHECK_FAILED",
                error_message=err_msg,
                steps_completed=steps_completed,
            ),
        )
    steps_completed.append("02_content_check")

    # API 03: post/precheck
    resp_03 = await gateway.request(
        session,
        user,
        method="POST",
        url=POST_PRECHECK_URL,
        action="shopee.publish.post_precheck",
        cookie_str=cookie_str,
        egress_mode=egress_mode,
        proxy_url=proxy_url or None,
        account_id=account.id,
        device_profile_name=account.device_profile_name,
        device_info=dev_info,
        header_group=HeaderGroup.SIGNED_MOBILE,
        body_json={"content_type": 0},
        target_machine_id=target_machine_id,
    )
    body_03 = parse_json_dict(resp_03)
    code_03 = int(body_03.get("code", -1)) if body_03 else -1
    raw_data_03 = body_03.get("data")
    data_03: dict[str, Any] = raw_data_03 if isinstance(raw_data_03, dict) else {}
    if resp_03.status_code != 200 or code_03 != 0 or data_03.get("can_post") is False:
        err_msg = str(body_03.get("msg") or "Tài khoản không đủ điều kiện đăng video (biz/post/precheck).")
        await mark_terminal(
            session,
            user_id=user_id,
            job_id=job_id,
            from_status=from_status,
            to_status="FAILED",
            checkpoint="CLAIMED",
            error_code="POST_PRECHECK_BLOCKED",
            error_message=err_msg,
            response_code=code_03 if code_03 != -1 else resp_03.status_code,
            account_name=account.name,
            video_id=job_video_id,
        )
        return PrecheckStageOutcome(
            ok=False,
            early_result=PublishExecutionResult(
                ok=False,
                dry_run=dry_run,
                job_id=job_id,
                status="FAILED",
                checkpoint="CLAIMED",
                error_code="POST_PRECHECK_BLOCKED",
                error_message=err_msg,
                steps_completed=steps_completed,
            ),
        )
    extra_context = str(data_03.get("extra_context") or "")
    steps_completed.append("03_post_precheck")

    vouchers_list: list[dict[str, Any]] = []
    if wire_products and enable_shop_vouchers:
        vouchers_list = await fetch_shop_vouchers(
            session,
            gateway=gateway,
            user=user,
            account=account,
            cookie_str=cookie_str,
            proxy_url=proxy_url,
            dev=dev_info,
            products=wire_products,
            target_machine_id=target_machine_id,
        )

    if dry_run:
        dry_payload = build_post_create_payload(
            video_url=f"https://down-sp-vn.vod.susercontent.com/api/v4/11110124/mms/dryrun-{resolved_asset_id}.mp4",
            video_id=f"dryrun-{resolved_asset_id}",
            cover_url=f"https://down-vn.img.susercontent.com/file/dryrun-{resolved_asset_id}",
            caption=clean_caption,
            width=int(media_asset.width or 576),
            height=int(media_asset.height or 1024),
            size=int(media_asset.byte_size or 0),
            duration_ms=int(media_asset.duration_ms or 15000),
            products=wire_products,
            vouchers=vouchers_list or None,
            extra_context=extra_context,
            user_id_spc_u=account.spc_u,
            device_model=dev_info.device_model,
            sdk=dev_info.sdk,
        )
        dry_note = "Dry-run passed; stopped prior to CDN upload and biz/post/create"
        if fallback_note:
            dry_note = f"{dry_note} | {fallback_note}"
        async with with_tenant_tx(session, user_id):
            job_row = await session.get(PublishJob, job_id)
            if job_row is not None:
                job_row.status = "DRYRUN_OK"
                job_row.checkpoint = "PRECHECKED"
                job_row.caption = clean_caption
                job_row.local_asset_id = resolved_asset_id
                job_row.error_code = ""
                job_row.error_message = ""
                job_row.lease_token = None
                job_row.lease_expires_at = None
                job_row.updated_at = datetime.now(UTC)
            await record_transition(
                session,
                user_id=user_id,
                job_id=job_id,
                from_status=prev_status,
                to_status="DRYRUN_OK",
                checkpoint="PRECHECKED",
                note=dry_note,
            )
            await log_publish_activity(
                session,
                user_id=user_id,
                level="INFO",
                action_status="DRYRUN_OK",
                message="Chạy thử (Dry-Run) hợp lệ — đã dừng trước khi tải CDN & xuất bản.",
                account_name=account.name,
                video_id=job_video_id,
                job_id=job_id,
                response_code=0,
            )
        steps_completed.append("dry_run_payload_built")
        await emit_progress(
            user_id=user_id,
            job_id=job_id,
            stage="dryrun_ok",
            status="DRYRUN_OK",
            progress=100,
            message="Chạy thử thành công (DRYRUN_OK).",
        )
        await emit_event_logged(
            user_id,
            area="publish",
            level="INFO",
            action_status="DRYRUN_OK",
            realtime=realtime_hub if execution_mode != "worker" else None,
            tunnel_proxy_client=tunnel_proxy_client if execution_mode == "worker" else None,
        )
        return PrecheckStageOutcome(
            ok=True,
            extra_context=extra_context,
            vouchers_list=vouchers_list,
            early_result=PublishExecutionResult(
                ok=True,
                dry_run=True,
                job_id=job_id,
                status="DRYRUN_OK",
                checkpoint="PRECHECKED",
                dry_run_payload=dry_payload,
                steps_completed=steps_completed,
            ),
        )

    await update_checkpoint(
        session,
        user_id=user_id,
        job_id=job_id,
        checkpoint="PRECHECKED",
        note="Completed text/content/post prechecks",
    )
    await emit_progress(
        user_id=user_id,
        job_id=job_id,
        stage="post_precheck",
        status="RUNNING",
        progress=35,
        message="Tiền kiểm thành công, khởi tạo phiên VOD.",
    )
    return PrecheckStageOutcome(ok=True, extra_context=extra_context, vouchers_list=vouchers_list)
