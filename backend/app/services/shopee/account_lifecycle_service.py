"""Shopee account listing, cookie UID pre-check, cooldown archive/delete, cookie reveal, and 5-tab detail."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.errors import AppError
from app.core.quota import ACTIVE_PUBLISH_STATUSES, quota_guard, vn_today
from app.core.security import decrypt_secret, mask_email
from app.models.auth import User
from app.models.publishing import PublishJob
from app.models.quota import UsageDailyAccount
from app.models.shopee import ShopeeAccount, ShopeeDeviceProfile, ShopeeUidRegistry
from app.schemas.accounts import (
    AccountCookieResponse,
    AccountDetailResponse,
    AccountListResponse,
    AccountSummary,
    BulkDeleteAccountsRequest,
    BulkDeleteAccountsResponse,
    DeleteAccountResponse,
    DeviceProfileReadOnly,
    ParseCookieRequest,
    ParseCookieResponse,
    ShopeeAccountRow,
)
from app.services.infra.activity_log import emit_realtime_safe, log_activity
from app.services.infra.task_tracker import finish_task
from app.services.shopee.account_serializer import (
    get_owned_account,
    load_user_account_defaults,
    parse_account_uuid,
    serialize_account_row,
)
from app.services.shopee.cookie_parser import parse_shopee_cookie

CANCELLABLE_JOB_STATUSES: tuple[str, ...] = ("QUEUED", "SCHEDULED", "READY", "PREPARING_MIX", "RETRY_WAIT")
COOLDOWN_HOURS = 24


async def list_customer_accounts(current_user: User, session: AsyncSession) -> AccountListResponse:
    effective = await quota_guard.resolve_effective_plan(session, current_user)
    today = vn_today()

    async with with_tenant_tx(session, current_user.id):
        accounts = list(
            (
                await session.execute(
                    select(ShopeeAccount)
                    .where(
                        ShopeeAccount.user_id == current_user.id,
                        ShopeeAccount.archived_at.is_(None),
                    )
                    .order_by(ShopeeAccount.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
        def_quota, def_range = await load_user_account_defaults(session, current_user.id)

        pub_rows = (
            await session.execute(
                select(UsageDailyAccount.account_id, UsageDailyAccount.publish_count).where(
                    UsageDailyAccount.user_id == current_user.id,
                    UsageDailyAccount.usage_date == today,
                )
            )
        ).all()
        published_map: dict[uuid.UUID, int] = {aid: int(cnt) for aid, cnt in pub_rows}

        pend_rows = (
            await session.execute(
                select(PublishJob.account_id, func.count(PublishJob.id))
                .where(
                    PublishJob.user_id == current_user.id,
                    PublishJob.target_date == today,
                    PublishJob.status.in_(ACTIVE_PUBLISH_STATUSES),
                )
                .group_by(PublishJob.account_id)
            )
        ).all()
        pending_map: dict[uuid.UUID, int] = {aid: int(cnt) for aid, cnt in pend_rows}

    items: list[ShopeeAccountRow] = []
    summary = AccountSummary()
    for acc in accounts:
        row = serialize_account_row(
            acc,
            effective_plan=effective,
            user_default_daily_quota=def_quota,
            user_default_perf_range=def_range,
            published_today=published_map.get(acc.id, 0),
            scheduled_pending=pending_map.get(acc.id, 0),
        )
        items.append(row)
        summary.total += 1
        if row.enabled:
            summary.enabled_count += 1
        if row.cookie_status == "LIVE":
            summary.live += 1
        elif row.cookie_status == "NO_SPC_ST":
            summary.no_spc_st += 1
        elif row.cookie_status == "EXPIRED":
            summary.expired += 1
        else:
            summary.unverified += 1
        if row.can_post_video is True:
            summary.can_post += 1
        if row.can_attach_cart is True:
            summary.can_cart += 1
        if row.tax_status == "APPROVED":
            summary.tax_approved += 1
        summary.total_videos += row.channel_video_count
        summary.total_views += row.channel_total_views
        summary.total_likes += row.channel_total_likes

    return AccountListResponse(items=items, summary=summary)


async def parse_cookie_with_uid_status(
    payload: ParseCookieRequest,
    current_user: User,
    session: AsyncSession,
) -> ParseCookieResponse:
    parsed = parse_shopee_cookie(payload.cookie)
    uid_status: Literal[
        "AVAILABLE", "DUPLICATE_IN_WORKSPACE", "BOUND_OTHER_USER", "COOLDOWN_OTHER_USER", "REBIND_SELF"
    ] = "AVAILABLE"
    owner_email_masked: str | None = None
    cooldown_until_iso: str | None = None

    if parsed.spc_u:
        now = datetime.now(UTC)
        async with with_tenant_tx(session, current_user.id):
            dup_acc = (
                await session.execute(
                    select(ShopeeAccount.id).where(
                        ShopeeAccount.user_id == current_user.id,
                        ShopeeAccount.spc_u == parsed.spc_u,
                        ShopeeAccount.archived_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            reg = await session.get(ShopeeUidRegistry, parsed.spc_u)

            if dup_acc is not None or (reg is not None and reg.owner_user_id == current_user.id):
                uid_status = "DUPLICATE_IN_WORKSPACE"
            elif reg is not None and reg.owner_user_id is not None and reg.owner_user_id != current_user.id:
                uid_status = "BOUND_OTHER_USER"
                owner_email = (
                    await session.execute(select(User.email).where(User.id == reg.owner_user_id))
                ).scalar_one_or_none() or ""
                owner_email_masked = mask_email(owner_email) if owner_email else "***"
            elif (
                reg is not None
                and reg.owner_user_id is None
                and reg.cooldown_until is not None
                and reg.cooldown_until > now
                and reg.last_owner_user_id != current_user.id
            ):
                uid_status = "COOLDOWN_OTHER_USER"
                cooldown_until_iso = reg.cooldown_until.isoformat()
            elif reg is not None and reg.owner_user_id is None and reg.last_owner_user_id == current_user.id:
                uid_status = "REBIND_SELF"

    return ParseCookieResponse(
        valid_syntax=parsed.valid_syntax,
        spc_u=parsed.spc_u,
        has_spc_st=parsed.has_spc_st,
        cookie_keys=parsed.keys,
        whitelist_keys=parsed.whitelist_keys,
        cookie_preview=parsed.preview,
        warnings=parsed.warnings,
        uid_status=uid_status,
        owner_email_masked=owner_email_masked,
        cooldown_until=cooldown_until_iso,
    )


async def archive_and_cooldown_account(
    session: AsyncSession,
    user_id: uuid.UUID,
    account_id: uuid.UUID,
) -> DeleteAccountResponse:
    now = datetime.now(UTC)
    cooldown_until = now + timedelta(hours=COOLDOWN_HOURS)

    async with with_tenant_tx(session, user_id):
        acc = await get_owned_account(session, user_id, account_id)
        spc_u = acc.spc_u

        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('spc_u:' || :spc_u, 0))"),
            {"spc_u": spc_u},
        )

        acc.archived_at = now
        acc.enabled = False
        acc.updated_at = now

        cancelled_rows = (
            await session.execute(
                update(PublishJob)
                .where(
                    PublishJob.user_id == user_id,
                    PublishJob.account_id == acc.id,
                    PublishJob.status.in_(CANCELLABLE_JOB_STATUSES),
                )
                .values(
                    status="CANCELLED",
                    error_code="ACCOUNT_DELETED",
                    error_message="Tài khoản Shopee đã bị xóa.",
                    updated_at=now,
                )
                .returning(PublishJob.id)
            )
        ).all()

        reg = (
            await session.execute(
                select(ShopeeUidRegistry).where(ShopeeUidRegistry.spc_u == spc_u).with_for_update()
            )
        ).scalar_one_or_none()
        if reg is not None:
            reg.owner_user_id = None
            reg.last_owner_user_id = user_id
            reg.unbound_at = now
            reg.cooldown_until = cooldown_until
            reg.updated_at = now

        await session.flush()

    await session.commit()
    for (cjid,) in cancelled_rows:
        await finish_task(
            user_id,
            task_id=f"publish_{cjid}",
            kind="publish",
            label=f"Đăng bài #{str(cjid)[:8]}",
            status="done",
            detail="Đã hủy do xóa tài khoản Shopee",
        )
        await emit_realtime_safe(
            user_id,
            "publish.progress",
            {
                "job_id": str(cjid),
                "stage": "cancelled",
                "status": "CANCELLED",
                "progress": 100,
                "message": "Đã hủy do xóa tài khoản Shopee",
            },
        )
    return DeleteAccountResponse(
        id=str(account_id),
        spc_u=spc_u,
        archived=True,
        jobs_cancelled=len(cancelled_rows),
        cooldown_until=cooldown_until.isoformat(),
    )


async def delete_customer_account(
    account_id: str,
    current_user: User,
    session: AsyncSession,
) -> DeleteAccountResponse:
    acc_uuid = parse_account_uuid(account_id)
    res = await archive_and_cooldown_account(session, current_user.id, acc_uuid)
    await log_activity(
        current_user.id,
        area="account",
        level="INFO",
        action_status="DELETED",
        message=f"Đã xóa tài khoản Shopee UID {res.spc_u} (hủy {res.jobs_cancelled} bài đăng chờ).",
    )
    return res


async def bulk_delete_customer_accounts(
    payload: BulkDeleteAccountsRequest,
    current_user: User,
    session: AsyncSession,
) -> BulkDeleteAccountsResponse:
    uid = current_user.id
    results: list[DeleteAccountResponse] = []
    total_cancelled = 0
    for raw_id in payload.account_ids:
        acc_uuid = parse_account_uuid(raw_id)
        try:
            res = await archive_and_cooldown_account(session, uid, acc_uuid)
            results.append(res)
            total_cancelled += res.jobs_cancelled
        except AppError as exc:
            if exc.status_code == 404:
                continue
            raise
    if results:
        await log_activity(
            uid,
            area="account",
            level="INFO",
            action_status="DELETED",
            message=f"Đã xóa hàng loạt {len(results)} tài khoản Shopee (hủy {total_cancelled} bài đăng chờ).",
        )
    return BulkDeleteAccountsResponse(
        deleted_count=len(results),
        jobs_cancelled=total_cancelled,
        results=results,
    )


async def get_customer_account_cookie(
    account_id: str,
    current_user: User,
    session: AsyncSession,
) -> AccountCookieResponse:
    acc_uuid = parse_account_uuid(account_id)
    async with with_tenant_tx(session, current_user.id):
        acc = await get_owned_account(session, current_user.id, acc_uuid)
        cookie_raw = decrypt_secret(acc.cookie_raw_enc) if acc.cookie_raw_enc else ""
        cookie_whitelist = decrypt_secret(acc.cookie_whitelist_enc) if acc.cookie_whitelist_enc else cookie_raw
    return AccountCookieResponse(
        id=str(acc.id),
        spc_u=acc.spc_u,
        cookie_whitelist=cookie_whitelist,
        cookie_raw=cookie_raw,
        cookie_preview=acc.cookie_preview,
    )


async def get_customer_account_detail(
    account_id: str,
    current_user: User,
    session: AsyncSession,
) -> AccountDetailResponse:
    """Read-only detail for 5-tab Account Drawer (Device Tab is strictly read-only)."""
    acc_uuid = parse_account_uuid(account_id)
    effective = await quota_guard.resolve_effective_plan(session, current_user)
    today = vn_today()

    async with with_tenant_tx(session, current_user.id):
        acc = await get_owned_account(session, current_user.id, acc_uuid)
        def_quota, def_range = await load_user_account_defaults(session, current_user.id)
        dp = (
            await session.execute(
                select(ShopeeDeviceProfile).where(
                    ShopeeDeviceProfile.user_id == current_user.id,
                    ShopeeDeviceProfile.profile_name == acc.device_profile_name,
                )
            )
        ).scalar_one_or_none()
        pub_cnt = (
            await session.execute(
                select(UsageDailyAccount.publish_count).where(
                    UsageDailyAccount.user_id == current_user.id,
                    UsageDailyAccount.account_id == acc.id,
                    UsageDailyAccount.usage_date == today,
                )
            )
        ).scalar_one_or_none() or 0
        pend_cnt = (
            await session.execute(
                select(func.count(PublishJob.id)).where(
                    PublishJob.user_id == current_user.id,
                    PublishJob.account_id == acc.id,
                    PublishJob.target_date == today,
                    PublishJob.status.in_(ACTIVE_PUBLISH_STATUSES),
                )
            )
        ).scalar_one() or 0

    row = serialize_account_row(
        acc,
        effective_plan=effective,
        user_default_daily_quota=def_quota,
        user_default_perf_range=def_range,
        published_today=int(pub_cnt),
        scheduled_pending=int(pend_cnt),
    )
    b1_len = int(dp.b1_len) if dp is not None else 76
    device = DeviceProfileReadOnly(
        profile_name=acc.device_profile_name,
        hw_model=dp.hw_model if dp is not None else acc.device_model,
        android_id=dp.android_id if dp is not None else acc.device_android_id,
        b1_len=b1_len,
        is_3layer_76b=(b1_len == 76),
        read_only=True,
    )
    return AccountDetailResponse(
        account=row,
        device=device,
        permissions=dict(acc.permissions_json or {}),
        finance=dict(acc.finance_json or {}),
        perf_30d=dict(acc.perf_30d_json or {}),
        notifications_count=len(acc.notifications_json or []),
    )
