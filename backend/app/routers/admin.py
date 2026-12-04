"""Admin RBAC endpoints (7 endpoints per docs/06 Section 3.3)."""

from __future__ import annotations

import inspect
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.config import get_settings
from app.core.database import (
    call_admin_create_plan,
    call_admin_delete_plan,
    call_admin_get_usage_summary,
    call_admin_list_users_overview,
    call_admin_update_plan,
    get_db_session,
    with_tenant_tx,
)
from app.core.errors import AppError, ErrorCode
from app.core.quota import (
    extract_plan_duration_days,
    extract_plan_extra_limits,
    quota_guard,
    sanitize_custom_limits,
    vn_today,
)
from app.core.redis_client import get_redis_queue
from app.core.security_guard import revoke_all_user_tokens
from app.models.auth import Plan, User, UserSession
from app.models.desktop import DesktopDevice
from app.models.publishing import PublishJob
from app.models.quota import UsageDailyAccount
from app.models.shopee import ShopeeAccount, ShopeeAccountVideo, ShopeeUidRegistry
from app.models.tiktok import TiktokChannel, TiktokVideo
from app.routers.auth import require_admin
from app.schemas.admin import (
    AdminCreatePlanRequest,
    AdminDeletePlanResponse,
    AdminGlobalShopeeAccountRow,
    AdminGlobalShopeeAccountsResponse,
    AdminPlansListResponse,
    AdminReleaseUidResponse,
    AdminShopeeRecentVideoItem,
    AdminShopeeUidListResponse,
    AdminShopeeUidRow,
    AdminUpdatePlanRequest,
    AdminUpdateUserPlanRequest,
    AdminUpdateUserPlanResponse,
    AdminUsageActionItem,
    AdminUsageSummaryResponse,
    AdminUsageSummaryRow,
    AdminUserDesktopDeviceItem,
    AdminUserOverviewRow,
    AdminUserShopeeAccountDetail,
    AdminUsersListResponse,
    AdminUserTiktokChannelItem,
    AdminUserWorkspaceResponse,
    AdminWorkspaceSummary,
    AdminWorkspaceUserInfo,
    PlanResponse,
)
from app.schemas.auth import UserProfile
from app.services.activity_log import log_activity
from app.services.realtime_hub import get_realtime_hub
from app.services.tunnel_hub import get_tunnel_hub

router = APIRouter(prefix="/api/v3/admin", tags=["admin"])

CANCELLABLE_PUBLISH_STATUSES = ("QUEUED", "SCHEDULED", "PREPARING_MIX", "READY", "RETRY_WAIT")


async def _disconnect_user_ws_hubs(request: Request, user_id: uuid.UUID) -> bool:
    disconnected = False
    seen: set[int] = set()
    state_hubs = [
        getattr(request.app.state, "tunnel_hub", None),
        getattr(request.app.state, "realtime_hub", None),
    ]
    for hub in state_hubs:
        if hub is None or id(hub) in seen:
            continue
        seen.add(id(hub))
        disconnect_fn = getattr(hub, "disconnect_user", None)
        if callable(disconnect_fn):
            res = disconnect_fn(user_id)
            if inspect.isawaitable(res):
                await res
            disconnected = True
    for singleton in (get_tunnel_hub(), get_realtime_hub()):
        if id(singleton) in seen:
            continue
        seen.add(id(singleton))
        disconnect_fn = getattr(singleton, "disconnect_user", None)
        if callable(disconnect_fn):
            res = disconnect_fn(user_id)
            if inspect.isawaitable(res):
                await res
    return disconnected


def _serialize_plan_response(
    plan_obj: Plan | dict[str, Any],
    *,
    users_count: int = 0,
) -> PlanResponse:
    if isinstance(plan_obj, dict):
        code = str(plan_obj["code"])
        raw_extra = plan_obj.get("extra_limits_json")
        extra = extract_plan_extra_limits(code, raw_extra)
        duration_days = extract_plan_duration_days(raw_extra)
        return PlanResponse(
            code=code,
            display_name=str(plan_obj["display_name"]),
            max_shopee_accounts=int(plan_obj["max_shopee_accounts"]),
            daily_publish_per_account=int(plan_obj["daily_publish_per_account"]),
            daily_api_units_limit=int(plan_obj["daily_api_units_limit"]),
            max_tiktok_channels=int(plan_obj["max_tiktok_channels"]),
            max_desktop_devices=int(plan_obj["max_desktop_devices"]),
            price_vnd_monthly=int(plan_obj["price_vnd_monthly"]),
            is_active=bool(plan_obj["is_active"]),
            duration_days=duration_days,
            users_count=int(users_count),
            extra_limits_json=extra,
            max_new_channels_per_day=extra["max_new_channels_per_day"],
            tiktok_crawl_cooldown_sec=extra["tiktok_crawl_cooldown_sec"],
            tiktok_crawls_per_hour=extra["tiktok_crawls_per_hour"],
            created_at=plan_obj["created_at"],
        )
    raw_extra = getattr(plan_obj, "extra_limits_json", None)
    extra = extract_plan_extra_limits(plan_obj.code, raw_extra)
    duration_days = extract_plan_duration_days(raw_extra)
    return PlanResponse(
        code=plan_obj.code,
        display_name=plan_obj.display_name,
        max_shopee_accounts=int(plan_obj.max_shopee_accounts),
        daily_publish_per_account=int(plan_obj.daily_publish_per_account),
        daily_api_units_limit=int(plan_obj.daily_api_units_limit),
        max_tiktok_channels=int(plan_obj.max_tiktok_channels),
        max_desktop_devices=int(plan_obj.max_desktop_devices),
        price_vnd_monthly=int(plan_obj.price_vnd_monthly),
        is_active=bool(plan_obj.is_active),
        duration_days=duration_days,
        users_count=int(users_count),
        extra_limits_json=extra,
        max_new_channels_per_day=extra["max_new_channels_per_day"],
        tiktok_crawl_cooldown_sec=extra["tiktok_crawl_cooldown_sec"],
        tiktok_crawls_per_hour=extra["tiktok_crawls_per_hour"],
        created_at=plan_obj.created_at,
    )


async def _compute_abuse_flags_batch(
    session: AsyncSession,
    *,
    admin_user_id: uuid.UUID,
    rows: list[dict[str, Any]],
    custom_limits_by_uid: dict[uuid.UUID, dict[str, int]],
    plan_extra_by_code: dict[str, dict[str, int]],
    usage_date: date,
) -> dict[uuid.UUID, list[str]]:
    if not rows:
        return {}

    settings = get_settings()
    redis_q = get_redis_queue(settings)
    day_str = usage_date.isoformat()
    now_utc = datetime.now(UTC)

    uids = [uuid.UUID(str(r["id"])) for r in rows]
    replay_keys = [settings.prefixed_key(f"abuse:replay_or_rl:{uid}:{day_str}") for uid in uids]
    ch_new_keys = [settings.prefixed_key(f"tiktok_new_ch:{uid}:{day_str}") for uid in uids]
    ch_cap_keys = [settings.prefixed_key(f"abuse:channel_cap_hit:{uid}:{day_str}") for uid in uids]

    try:
        redis_vals = await redis_q.mget(replay_keys + ch_new_keys + ch_cap_keys)
    except Exception:
        redis_vals = [None] * (len(uids) * 3)

    n = len(uids)
    replay_vals = redis_vals[0:n]
    ch_new_vals = redis_vals[n : 2 * n]
    ch_cap_vals = redis_vals[2 * n : 3 * n]

    # 7-day usage summary across tenants via SECURITY DEFINER (respects FORCE RLS)
    usage_7d_rows = await call_admin_get_usage_summary(
        session,
        admin_user_id=admin_user_id,
        date_from=usage_date - timedelta(days=6),
        date_to=usage_date,
        target_user_id=None,
    )
    search_7d_by_uid: dict[uuid.UUID, int] = {}
    publish_7d_by_uid: dict[uuid.UUID, int] = {}
    for ur in usage_7d_rows:
        uid = uuid.UUID(str(ur["user_id"]))
        publish_7d_by_uid[uid] = publish_7d_by_uid.get(uid, 0) + int(ur.get("publish_total_used") or 0)
        raw_actions = ur.get("top_actions") or []
        if isinstance(raw_actions, list):
            for act in raw_actions:
                if not isinstance(act, dict):
                    continue
                if str(act.get("provider") or "") == "shopee":
                    act_name = str(act.get("action") or "").lower()
                    if "search" in act_name:
                        search_7d_by_uid[uid] = search_7d_by_uid.get(uid, 0) + int(act.get("units") or 0)

    flags_map: dict[uuid.UUID, list[str]] = {}
    for idx, row in enumerate(rows):
        uid = uids[idx]
        flags: list[str] = []

        replay_cnt = _safe_int(replay_vals[idx], 0)
        if replay_cnt >= 5:
            flags.append(f"Bị chặn replay/rate-limit {replay_cnt} lần trong ngày")

        plan_code = str(row["plan_code"])
        expires_at = row["plan_expires_at"]
        is_expired = expires_at is not None and expires_at < now_utc
        eff_code = "free" if is_expired else plan_code
        eff_extra = plan_extra_by_code.get(eff_code) or extract_plan_extra_limits(eff_code, {})
        overrides = {} if is_expired else custom_limits_by_uid.get(uid, {})
        eff_max_new_ch = overrides.get("max_new_channels_per_day", eff_extra["max_new_channels_per_day"])

        ch_new_cnt = _safe_int(ch_new_vals[idx], 0)
        ch_cap_cnt = _safe_int(ch_cap_vals[idx], 0)
        if ch_cap_cnt >= 1 or (eff_max_new_ch > 0 and ch_new_cnt >= eff_max_new_ch):
            flags.append(f"Tạo mới kênh TikTok chạm trần ngày ({ch_new_cnt}/{eff_max_new_ch})")

        search_7d = search_7d_by_uid.get(uid, 0)
        pub_7d = publish_7d_by_uid.get(uid, 0)
        if search_7d >= 50 and pub_7d == 0:
            flags.append(f"Tìm kiếm Shopee cao ({search_7d} lượt) nhưng 0 bài đăng trong 7 ngày")

        flags_map[uid] = flags

    return flags_map


@router.get("/users", response_model=AdminUsersListResponse)
async def admin_list_users(
    search: str = Query(default="", max_length=120),
    usage_date: date | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin_user: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminUsersListResponse:
    target_day = usage_date or vn_today()
    rows = await call_admin_list_users_overview(
        session,
        admin_user_id=admin_user.id,
        usage_date=target_day,
        search=search,
        limit=limit,
        offset=offset,
    )
    total = int(rows[0]["total_count"]) if rows else 0

    custom_limits_by_uid: dict[uuid.UUID, dict[str, int]] = {}
    plan_extra_by_code: dict[str, dict[str, int]] = {}
    if rows:
        page_uids = [uuid.UUID(str(r["id"])) for r in rows]
        u_rows = (
            await session.execute(
                select(User.id, User.custom_limits_json).where(User.id.in_(page_uids))
            )
        ).all()
        for uid_val, raw_custom in u_rows:
            custom_limits_by_uid[uid_val] = sanitize_custom_limits(raw_custom)

        p_rows = (await session.execute(select(Plan.code, Plan.extra_limits_json))).all()
        for p_code, raw_extra in p_rows:
            plan_extra_by_code[str(p_code)] = extract_plan_extra_limits(str(p_code), raw_extra)

    abuse_flags_map = await _compute_abuse_flags_batch(
        session,
        admin_user_id=admin_user.id,
        rows=rows,
        custom_limits_by_uid=custom_limits_by_uid,
        plan_extra_by_code=plan_extra_by_code,
        usage_date=target_day,
    )

    now_utc = datetime.now(UTC)
    items: list[AdminUserOverviewRow] = []
    for row in rows:
        uid = uuid.UUID(str(row["id"]))
        custom_lims = custom_limits_by_uid.get(uid, {})
        expires_at = row["plan_expires_at"]
        is_expired = expires_at is not None and expires_at < now_utc
        eff_api_limit = (
            int(row["daily_api_units_limit"])
            if is_expired
            else custom_lims.get("daily_api_units_limit", int(row["daily_api_units_limit"]))
        )
        items.append(
            AdminUserOverviewRow(
                id=uid,
                email=str(row["email"]),
                name=str(row["name"]),
                role=str(row["role"]),
                email_verified=bool(row["email_verified"]),
                plan_code=str(row["plan_code"]),
                plan_display_name=str(row["plan_display_name"]),
                plan_expires_at=expires_at,
                is_suspended=bool(row["is_suspended"]),
                created_at=row["created_at"],
                shopee_accounts_count=int(row["shopee_accounts_count"]),
                tiktok_requests_used=int(row["tiktok_requests_used"]),
                shopee_requests_used=int(row["shopee_requests_used"]),
                shopee_signs_used=int(row["shopee_signs_used"]),
                publish_total_used=int(row["publish_total_used"]),
                daily_api_units_limit=eff_api_limit,
                custom_limits=custom_lims,
                abuse_flags=abuse_flags_map.get(uid, []),
            )
        )
    return AdminUsersListResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
        usage_date=target_day,
    )


@router.patch("/users/{user_id}/plan", response_model=AdminUpdateUserPlanResponse)
async def admin_update_user_plan(
    user_id: uuid.UUID,
    payload: AdminUpdateUserPlanRequest,
    request: Request,
    admin_user: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminUpdateUserPlanResponse:
    _ = admin_user
    target_user = await session.get(User, user_id)
    if target_user is None:
        raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy người dùng.")

    now = datetime.now(UTC)

    if payload.plan_code is not None:
        plan = await session.get(Plan, payload.plan_code)
        if plan is None:
            raise AppError(
                status_code=404,
                code=ErrorCode.NOT_FOUND,
                message=f"Không tìm thấy gói dịch vụ '{payload.plan_code}'.",
            )
        target_user.plan_code = plan.code

    if payload.clear_plan_expiry:
        target_user.plan_expires_at = None
    elif payload.duration_days is not None:
        target_user.plan_expires_at = now + timedelta(days=int(payload.duration_days))
    elif payload.apply_plan_default_duration:
        eff_plan = await session.get(Plan, target_user.plan_code)
        default_days = (
            extract_plan_duration_days(getattr(eff_plan, "extra_limits_json", None))
            if eff_plan is not None
            else None
        )
        target_user.plan_expires_at = (
            now + timedelta(days=default_days) if default_days is not None and default_days > 0 else None
        )
    elif payload.plan_expires_at is not None:
        target_user.plan_expires_at = payload.plan_expires_at

    if payload.clear_custom_limits:
        target_user.custom_limits_json = {}
    elif payload.custom_limits is not None:
        merged_custom = sanitize_custom_limits(target_user.custom_limits_json)
        for field_name in payload.custom_limits.model_fields_set:
            val = getattr(payload.custom_limits, field_name)
            if val is None:
                merged_custom.pop(field_name, None)
            elif int(val) > 0:
                merged_custom[field_name] = int(val)
        target_user.custom_limits_json = dict(merged_custom)

    should_suspend = False
    if payload.is_suspended is not None:
        target_user.is_suspended = payload.is_suspended
        should_suspend = bool(payload.is_suspended)

    target_user.updated_at = now
    await session.commit()
    await session.refresh(target_user)

    sessions_revoked = 0
    ws_disconnected = False
    if should_suspend:
        async with with_tenant_tx(session, target_user.id):
            revoked_rows = (
                await session.execute(
                    update(UserSession)
                    .where(
                        UserSession.user_id == target_user.id,
                        or_(UserSession.revoked_at.is_(None), UserSession.rotated_at.is_not(None)),
                    )
                    .values(revoked_at=now, rotated_at=None)
                    .returning(UserSession.id)
                )
            ).all()
            sessions_revoked = len(revoked_rows)
        if session.in_transaction():
            await session.commit()
        await revoke_all_user_tokens(target_user.id)
        ws_disconnected = await _disconnect_user_ws_hubs(request, target_user.id)

    # Record audit in target_user's own tenant scope (isolated with_tenant_tx under FORCE RLS)
    change_notes: list[str] = []
    if payload.plan_code is not None:
        change_notes.append(f"gói {target_user.plan_code}")
    if payload.clear_plan_expiry:
        change_notes.append("bỏ hạn sử dụng")
    elif payload.duration_days is not None or payload.apply_plan_default_duration or payload.plan_expires_at is not None:
        exp_str = target_user.plan_expires_at.strftime("%d/%m/%Y") if target_user.plan_expires_at else "không giới hạn"
        change_notes.append(f"hạn dùng đến {exp_str}")
    if payload.clear_custom_limits or payload.custom_limits is not None:
        change_notes.append("cập nhật hạn mức riêng")
    if payload.is_suspended is not None:
        change_notes.append("tạm khóa tài khoản" if target_user.is_suspended else "mở khóa tài khoản")
    if change_notes:
        await log_activity(
            target_user.id,
            area="system",
            level="WARNING" if target_user.is_suspended else "INFO",
            action_status="ADMIN_UPDATED",
            message=f"Quản trị viên đã cập nhật tài khoản: {', '.join(change_notes)}.",
            realtime=getattr(request.app.state, "realtime_hub", None),
        )

    return AdminUpdateUserPlanResponse(
        user=UserProfile.model_validate(target_user),
        sessions_revoked=sessions_revoked,
        ws_disconnected=ws_disconnected,
    )


@router.get("/usage", response_model=AdminUsageSummaryResponse)
async def admin_get_usage(
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    user_id: uuid.UUID | None = Query(default=None),
    admin_user: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminUsageSummaryResponse:
    today = vn_today()
    d_from = date_from or today
    d_to = date_to or today
    if d_from > d_to:
        raise AppError(
            status_code=400,
            code=ErrorCode.BAD_REQUEST,
            message="date_from không được lớn hơn date_to.",
        )

    rows = await call_admin_get_usage_summary(
        session,
        admin_user_id=admin_user.id,
        date_from=d_from,
        date_to=d_to,
        target_user_id=user_id,
    )
    items: list[AdminUsageSummaryRow] = []
    tot_tiktok = 0
    tot_shopee = 0
    tot_signs = 0
    tot_pub = 0

    for row in rows:
        raw_actions: Any = row.get("top_actions") or []
        actions = [
            AdminUsageActionItem(
                provider=str(a.get("provider", "")),
                action=str(a.get("action", "")),
                is_signed=bool(a.get("is_signed", False)),
                units=int(a.get("units", 0)),
            )
            for a in raw_actions
            if isinstance(a, dict)
        ]
        tt = int(row["tiktok_requests_used"])
        sp = int(row["shopee_requests_used"])
        sg = int(row["shopee_signs_used"])
        pb = int(row["publish_total_used"])
        tot_tiktok += tt
        tot_shopee += sp
        tot_signs += sg
        tot_pub += pb

        items.append(
            AdminUsageSummaryRow(
                usage_date=row["usage_date"],
                user_id=row["user_id"],
                email=str(row["email"]),
                plan_code=str(row["plan_code"]),
                tiktok_requests_used=tt,
                shopee_requests_used=sp,
                shopee_signs_used=sg,
                publish_total_used=pb,
                top_actions=actions,
            )
        )

    return AdminUsageSummaryResponse(
        date_from=d_from,
        date_to=d_to,
        items=items,
        total_tiktok_requests=tot_tiktok,
        total_shopee_requests=tot_shopee,
        total_shopee_signs=tot_signs,
        total_publish_used=tot_pub,
    )


@router.get("/shopee-uids", response_model=AdminShopeeUidListResponse)
async def admin_list_shopee_uids(
    search: str = Query(default="", max_length=120),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin_user: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminShopeeUidListResponse:
    _ = admin_user
    owner_u = aliased(User)
    last_owner_u = aliased(User)

    base_stmt = (
        select(
            ShopeeUidRegistry,
            owner_u.email.label("owner_email"),
            last_owner_u.email.label("last_owner_email"),
        )
        .outerjoin(owner_u, owner_u.id == ShopeeUidRegistry.owner_user_id)
        .outerjoin(last_owner_u, last_owner_u.id == ShopeeUidRegistry.last_owner_user_id)
    )
    count_stmt = (
        select(func.count(ShopeeUidRegistry.spc_u))
        .outerjoin(owner_u, owner_u.id == ShopeeUidRegistry.owner_user_id)
        .outerjoin(last_owner_u, last_owner_u.id == ShopeeUidRegistry.last_owner_user_id)
    )

    q = search.strip()
    if q:
        pattern = f"%{q}%"
        cond = or_(
            ShopeeUidRegistry.spc_u.ilike(pattern),
            ShopeeUidRegistry.device_profile_name.ilike(pattern),
            owner_u.email.ilike(pattern),
            last_owner_u.email.ilike(pattern),
        )
        base_stmt = base_stmt.where(cond)
        count_stmt = count_stmt.where(cond)

    total = int((await session.execute(count_stmt)).scalar_one() or 0)
    rows = (
        await session.execute(
            base_stmt.order_by(ShopeeUidRegistry.updated_at.desc()).limit(limit).offset(offset)
        )
    ).all()

    items = [
        AdminShopeeUidRow(
            spc_u=str(reg.spc_u),
            owner_user_id=reg.owner_user_id,
            owner_email=owner_email,
            last_owner_user_id=reg.last_owner_user_id,
            last_owner_email=last_owner_email,
            device_profile_name=reg.device_profile_name,
            hw_model=reg.hw_model,
            bound_at=reg.bound_at,
            unbound_at=reg.unbound_at,
            cooldown_until=reg.cooldown_until,
        )
        for reg, owner_email, last_owner_email in rows
    ]
    return AdminShopeeUidListResponse(items=items, total=total)


@router.post("/shopee-uids/{spc_u}/release", response_model=AdminReleaseUidResponse)
async def admin_release_shopee_uid(
    spc_u: str,
    admin_user: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminReleaseUidResponse:
    _ = admin_user
    clean_uid = spc_u.strip()
    reg = await session.get(ShopeeUidRegistry, clean_uid)
    if reg is None:
        raise AppError(
            status_code=404,
            code=ErrorCode.NOT_FOUND,
            message=f"Không tìm thấy UID Shopee '{clean_uid}' trong hệ thống.",
        )

    now = datetime.now(UTC)
    old_owner_id = reg.owner_user_id
    accounts_archived = 0
    jobs_cancelled = 0

    if old_owner_id is not None:
        async with with_tenant_tx(session, old_owner_id):
            acc_ids = list(
                (
                    await session.execute(
                        select(ShopeeAccount.id).where(
                            ShopeeAccount.user_id == old_owner_id,
                            ShopeeAccount.spc_u == clean_uid,
                            ShopeeAccount.archived_at.is_(None),
                        )
                    )
                )
                .scalars()
                .all()
            )
            if acc_ids:
                archived = (
                    await session.execute(
                        update(ShopeeAccount)
                        .where(ShopeeAccount.id.in_(acc_ids))
                        .values(archived_at=now, enabled=False, updated_at=now)
                        .returning(ShopeeAccount.id)
                    )
                ).all()
                accounts_archived = len(archived)

                cancelled = (
                    await session.execute(
                        update(PublishJob)
                        .where(
                            PublishJob.user_id == old_owner_id,
                            PublishJob.account_id.in_(acc_ids),
                            PublishJob.status.in_(CANCELLABLE_PUBLISH_STATUSES),
                        )
                        .values(
                            status="CANCELLED",
                            error_code="ADMIN_UID_RELEASED",
                            error_message="Tài khoản Shopee đã được quản trị viên mở khóa UID.",
                            updated_at=now,
                        )
                        .returning(PublishJob.id)
                    )
                ).all()
                jobs_cancelled = len(cancelled)
        if session.in_transaction():
            await session.commit()

    # Reload registry row cleanly and release ownership/cooldown while preserving device_profile_name
    reg = await session.get(ShopeeUidRegistry, clean_uid)
    assert reg is not None
    if old_owner_id is not None:
        reg.last_owner_user_id = old_owner_id
    reg.owner_user_id = None
    reg.unbound_at = now
    reg.cooldown_until = None
    reg.updated_at = now
    await session.commit()

    if old_owner_id is not None:
        await log_activity(
            old_owner_id,
            area="account",
            level="WARNING",
            action_status="ADMIN_UPDATED",
            message=(
                f"Quản trị viên đã mở khóa UID Shopee {reg.spc_u} "
                f"(lưu trữ {accounts_archived} tài khoản, hủy {jobs_cancelled} bài đăng chờ)."
            ),
        )

    return AdminReleaseUidResponse(
        spc_u=reg.spc_u,
        device_profile_name=reg.device_profile_name,
        released_from_user_id=old_owner_id,
        accounts_archived=accounts_archived,
        jobs_cancelled=jobs_cancelled,
        message="Đã mở khóa UID Shopee và giữ nguyên Device Profile cố định.",
    )


@router.get("/plans", response_model=AdminPlansListResponse)
async def admin_list_plans(
    admin_user: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminPlansListResponse:
    _ = admin_user
    plans = (
        await session.execute(
            select(Plan).order_by(Plan.max_shopee_accounts.asc(), Plan.code.asc())
        )
    ).scalars().all()
    count_rows = (
        await session.execute(
            select(User.plan_code, func.count(User.id)).group_by(User.plan_code)
        )
    ).all()
    counts_by_code = {str(code): int(cnt) for code, cnt in count_rows}
    return AdminPlansListResponse(
        items=[_serialize_plan_response(p, users_count=counts_by_code.get(p.code, 0)) for p in plans]
    )


@router.post("/plans", response_model=PlanResponse, status_code=201)
async def admin_create_plan_endpoint(
    payload: AdminCreatePlanRequest,
    admin_user: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> PlanResponse:
    extra_limits: dict[str, Any] = {
        "max_new_channels_per_day": payload.max_new_channels_per_day,
        "tiktok_crawl_cooldown_sec": payload.tiktok_crawl_cooldown_sec,
        "tiktok_crawls_per_hour": payload.tiktok_crawls_per_hour,
    }
    if payload.duration_days is not None and payload.duration_days > 0:
        extra_limits["duration_days"] = int(payload.duration_days)
    try:
        created = await call_admin_create_plan(
            session,
            admin_user_id=admin_user.id,
            code=payload.code.strip().lower(),
            display_name=payload.display_name.strip(),
            max_shopee_accounts=payload.max_shopee_accounts,
            daily_publish_per_account=payload.daily_publish_per_account,
            daily_api_units_limit=payload.daily_api_units_limit,
            max_tiktok_channels=payload.max_tiktok_channels,
            max_desktop_devices=payload.max_desktop_devices,
            price_vnd_monthly=payload.price_vnd_monthly,
            is_active=payload.is_active,
            extra_limits_json=extra_limits,
        )
        await session.commit()
    except DBAPIError as exc:
        await session.rollback()
        err_msg = str(exc)
        if "admin_required" in err_msg:
            raise AppError(
                status_code=403,
                code=ErrorCode.ADMIN_REQUIRED,
                message="Yêu cầu quyền quản trị viên hợp lệ.",
            ) from exc
        if "plan_already_exists" in err_msg:
            raise AppError(
                status_code=409,
                code=ErrorCode.CONFLICT,
                message=f"Mã gói dịch vụ '{payload.code}' đã tồn tại.",
            ) from exc
        if "invalid_plan_limits" in err_msg:
            raise AppError(
                status_code=400,
                code=ErrorCode.BAD_REQUEST,
                message="Thông số giới hạn gói dịch vụ không hợp lệ.",
            ) from exc
        raise

    if created is None:
        raise AppError(
            status_code=500,
            code=ErrorCode.INTERNAL_ERROR,
            message="Không thể tạo gói dịch vụ mới.",
        )
    return _serialize_plan_response(created, users_count=0)


@router.patch("/plans/{code}", response_model=PlanResponse)
async def admin_update_plan_endpoint(
    code: str,
    payload: AdminUpdatePlanRequest,
    admin_user: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> PlanResponse:
    extra_patch: dict[str, Any] = {}
    if payload.max_new_channels_per_day is not None:
        extra_patch["max_new_channels_per_day"] = payload.max_new_channels_per_day
    if payload.tiktok_crawl_cooldown_sec is not None:
        extra_patch["tiktok_crawl_cooldown_sec"] = payload.tiktok_crawl_cooldown_sec
    if payload.tiktok_crawls_per_hour is not None:
        extra_patch["tiktok_crawls_per_hour"] = payload.tiktok_crawls_per_hour
    if payload.clear_duration or (payload.duration_days is not None and payload.duration_days == 0):
        extra_patch["duration_days"] = None
    elif payload.duration_days is not None and payload.duration_days > 0:
        extra_patch["duration_days"] = int(payload.duration_days)

    try:
        updated = await call_admin_update_plan(
            session,
            admin_user_id=admin_user.id,
            code=code.strip(),
            display_name=payload.display_name,
            max_shopee_accounts=payload.max_shopee_accounts,
            daily_publish_per_account=payload.daily_publish_per_account,
            daily_api_units_limit=payload.daily_api_units_limit,
            max_tiktok_channels=payload.max_tiktok_channels,
            max_desktop_devices=payload.max_desktop_devices,
            price_vnd_monthly=payload.price_vnd_monthly,
            is_active=payload.is_active,
            extra_limits_json=extra_patch if extra_patch else None,
        )
        await session.commit()
    except DBAPIError as exc:
        await session.rollback()
        err_msg = str(exc)
        if "admin_required" in err_msg:
            raise AppError(
                status_code=403,
                code=ErrorCode.ADMIN_REQUIRED,
                message="Yêu cầu quyền quản trị viên hợp lệ.",
            ) from exc
        if "invalid_plan_limits" in err_msg:
            raise AppError(
                status_code=400,
                code=ErrorCode.BAD_REQUEST,
                message="Thông số giới hạn gói dịch vụ phải lớn hơn 0.",
            ) from exc
        raise

    if updated is None:
        raise AppError(
            status_code=404,
            code=ErrorCode.NOT_FOUND,
            message=f"Không tìm thấy gói dịch vụ '{code}'.",
        )
    users_cnt = int(
        (
            await session.execute(
                select(func.count(User.id)).where(User.plan_code == str(updated["code"]))
            )
        ).scalar_one()
        or 0
    )
    return _serialize_plan_response(updated, users_count=users_cnt)


@router.delete("/plans/{code}", response_model=AdminDeletePlanResponse)
async def admin_delete_plan_endpoint(
    code: str,
    admin_user: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminDeletePlanResponse:
    clean_code = code.strip().lower()
    if clean_code == "free":
        raise AppError(
            status_code=400,
            code=ErrorCode.BAD_REQUEST,
            message="Không thể xóa gói mặc định 'free'. Bạn có thể chỉnh sửa tên và các hạn mức của gói này.",
        )

    affected_users = int(
        (
            await session.execute(
                select(func.count(User.id)).where(User.plan_code == clean_code)
            )
        ).scalar_one()
        or 0
    )

    try:
        deleted = await call_admin_delete_plan(
            session,
            admin_user_id=admin_user.id,
            code=clean_code,
        )
        await session.commit()
    except DBAPIError as exc:
        await session.rollback()
        err_msg = str(exc)
        if "admin_required" in err_msg:
            raise AppError(
                status_code=403,
                code=ErrorCode.ADMIN_REQUIRED,
                message="Yêu cầu quyền quản trị viên hợp lệ.",
            ) from exc
        if "cannot_delete_default_plan" in err_msg:
            raise AppError(
                status_code=400,
                code=ErrorCode.BAD_REQUEST,
                message="Không thể xóa gói mặc định 'free'.",
            ) from exc
        raise

    if deleted is None:
        raise AppError(
            status_code=404,
            code=ErrorCode.NOT_FOUND,
            message=f"Không tìm thấy gói dịch vụ '{clean_code}'.",
        )

    display_name = str(deleted.get("display_name") or clean_code)
    msg = (
        f"Đã xóa gói {display_name} và chuyển {affected_users} tài khoản sang gói Free."
        if affected_users > 0
        else f"Đã xóa gói dịch vụ {display_name}."
    )
    return AdminDeletePlanResponse(
        deleted_code=clean_code,
        reassigned_users_count=affected_users,
        fallback_plan_code="free",
        message=msg,
    )


def _safe_int(val: Any, default: int = 0) -> int:
    if val is None or val == "" or isinstance(val, bool):
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        try:
            return int(float(str(val).strip()))
        except (TypeError, ValueError):
            return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "" or isinstance(val, bool):
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _opt_bool(val: Any) -> bool | None:
    if isinstance(val, bool):
        return val
    return None


@router.get("/users/{user_id}/workspace", response_model=AdminUserWorkspaceResponse)
async def admin_get_user_workspace(
    user_id: uuid.UUID,
    admin_user: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminUserWorkspaceResponse:
    _ = admin_user
    target_user = await session.get(User, user_id)
    if target_user is None:
        raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy người dùng.")

    eff_plan = await quota_guard.resolve_effective_plan(session, target_user)
    plan_row = await session.get(Plan, target_user.plan_code)
    plan_display_name = plan_row.display_name if plan_row is not None else eff_plan.display_name
    today = vn_today()

    async with with_tenant_tx(session, target_user.id):
        accounts = list(
            (
                await session.execute(
                    select(ShopeeAccount)
                    .where(
                        ShopeeAccount.user_id == target_user.id,
                        ShopeeAccount.archived_at.is_(None),
                    )
                    .order_by(ShopeeAccount.created_at.desc())
                )
            )
            .scalars()
            .all()
        )

        pub_today_map: dict[uuid.UUID, int] = {}
        if accounts:
            usage_rows = (
                await session.execute(
                    select(UsageDailyAccount.account_id, UsageDailyAccount.publish_count).where(
                        UsageDailyAccount.user_id == target_user.id,
                        UsageDailyAccount.usage_date == today,
                    )
                )
            ).all()
            for acc_id_val, pub_cnt in usage_rows:
                pub_today_map[acc_id_val] = int(pub_cnt or 0)

        shopee_details: list[AdminUserShopeeAccountDetail] = []
        sum_orders = 0
        sum_clicks = 0
        sum_gmv = 0.0
        sum_est_comm = 0.0
        sum_net_comm = 0.0

        for acc in accounts:
            perms = acc.permissions_json if isinstance(acc.permissions_json, dict) else {}
            fin = acc.finance_json if isinstance(acc.finance_json, dict) else {}
            perf = acc.perf_30d_json if isinstance(acc.perf_30d_json, dict) else {}

            orders_30d = _safe_int(perf.get("orders_30d"), 0)
            clicks_30d = _safe_int(perf.get("clicks_30d"), 0)
            gmv_30d = _safe_float(perf.get("gmv_30d"), 0.0)
            est_comm = _safe_float(perf.get("est_commission_30d"), 0.0)
            net_comm = _safe_float(perf.get("net_commission_30d"), 0.0)

            sum_orders += orders_30d
            sum_clicks += clicks_30d
            sum_gmv += gmv_30d
            sum_est_comm += est_comm
            sum_net_comm += net_comm

            configured_quota = acc.daily_quota
            eff_daily_quota = (
                min(configured_quota, eff_plan.daily_publish_per_account)
                if configured_quota is not None and configured_quota > 0
                else eff_plan.daily_publish_per_account
            )

            vid_rows = list(
                (
                    await session.execute(
                        select(ShopeeAccountVideo)
                        .where(
                            ShopeeAccountVideo.user_id == target_user.id,
                            ShopeeAccountVideo.account_id == acc.id,
                        )
                        .order_by(
                            ShopeeAccountVideo.posted_at.desc().nullslast(),
                            ShopeeAccountVideo.synced_at.desc(),
                        )
                        .limit(20)
                    )
                )
                .scalars()
                .all()
            )

            recent_videos: list[AdminShopeeRecentVideoItem] = []
            for v in vid_rows:
                st = v.stats_json if isinstance(v.stats_json, dict) else {}
                recent_videos.append(
                    AdminShopeeRecentVideoItem(
                        post_id=str(v.post_id),
                        video_id=str(v.video_id or ""),
                        caption=v.caption or "",
                        cover_url=v.cover_url or "",
                        video_url=v.video_url or "",
                        products_count=int(v.products_count or 0),
                        views=_safe_int(st.get("views"), 0),
                        likes=_safe_int(st.get("likes"), 0),
                        comments=_safe_int(st.get("comments"), 0),
                        shares=_safe_int(st.get("shares"), 0),
                        posted_at=v.posted_at,
                    )
                )

            shopee_details.append(
                AdminUserShopeeAccountDetail(
                    id=acc.id,
                    name=acc.name,
                    username=acc.username or "",
                    nickname=acc.nickname or "",
                    spc_u=str(acc.spc_u),
                    shop_id=str(acc.shop_id or ""),
                    affiliate_id=str(acc.affiliate_id or ""),
                    cookie_status=acc.cookie_status or "UNKNOWN",
                    can_post_video=_opt_bool(perms.get("can_post_video")),
                    can_attach_cart=_opt_bool(perms.get("can_attach_cart")),
                    can_live=_opt_bool(perms.get("can_live")),
                    affiliate_frozen_reason=str(perms.get("affiliate_frozen_reason") or ""),
                    payment_status=str(fin.get("payment_status") or "UNKNOWN"),
                    tax_status=str(fin.get("tax_status") or "UNKNOWN"),
                    egress_mode=acc.egress_mode or "pc_tunnel",
                    device_model=acc.device_model or "",
                    daily_quota=eff_daily_quota,
                    published_today=pub_today_map.get(acc.id, 0),
                    orders_30d=orders_30d,
                    clicks_30d=clicks_30d,
                    gmv_30d=gmv_30d,
                    est_commission_30d=est_comm,
                    net_commission_30d=net_comm,
                    channel_video_count=_safe_int(perf.get("channel_video_count"), len(vid_rows)),
                    channel_total_views=_safe_int(perf.get("channel_total_views"), 0),
                    channel_total_likes=_safe_int(perf.get("channel_total_likes"), 0),
                    unread_notifications=_safe_int(perf.get("unread_notifications"), 0),
                    last_synced_at=acc.last_synced_at,
                    recent_videos=recent_videos,
                )
            )

        channels = list(
            (
                await session.execute(
                    select(TiktokChannel)
                    .where(
                        TiktokChannel.user_id == target_user.id,
                        TiktokChannel.archived_at.is_(None),
                    )
                    .order_by(TiktokChannel.created_at.desc())
                )
            )
            .scalars()
            .all()
        )

        total_videos_count = int(
            (
                await session.execute(
                    select(func.count(TiktokVideo.id)).where(TiktokVideo.user_id == target_user.id)
                )
            ).scalar_one()
            or 0
        )

        ch_counts: dict[uuid.UUID, tuple[int, int, int]] = {}
        if channels:
            ch_ids = [c.id for c in channels]
            agg_rows = (
                await session.execute(
                    select(
                        TiktokVideo.channel_id,
                        func.count(TiktokVideo.id),
                        func.count(TiktokVideo.id).filter(TiktokVideo.local_status.in_(("DOWNLOADED", "MIXED"))),
                        func.count(TiktokVideo.id).filter(TiktokVideo.local_status == "MIXED"),
                    )
                    .where(
                        TiktokVideo.user_id == target_user.id,
                        TiktokVideo.channel_id.in_(ch_ids),
                    )
                    .group_by(TiktokVideo.channel_id)
                )
            ).all()
            for cid, saved_cnt, dl_cnt, mix_cnt in agg_rows:
                if cid is not None:
                    ch_counts[cid] = (int(saved_cnt or 0), int(dl_cnt or 0), int(mix_cnt or 0))

        tiktok_items = [
            AdminUserTiktokChannelItem(
                id=c.id,
                handle=c.handle,
                display_name=c.display_name or c.nickname or "",
                follower_count=int(c.follower_count or 0),
                video_count_saved=ch_counts.get(c.id, (0, 0, 0))[0],
                downloaded_video_count=ch_counts.get(c.id, (0, 0, 0))[1],
                mixed_video_count=ch_counts.get(c.id, (0, 0, 0))[2],
                crawl_status=c.crawl_status or "IDLE",
                crawl_error=c.crawl_error or "",
                last_crawled_at=c.last_crawled_at,
            )
            for c in channels
        ]

        devices = list(
            (
                await session.execute(
                    select(DesktopDevice)
                    .where(DesktopDevice.user_id == target_user.id)
                    .order_by(DesktopDevice.is_online.desc(), DesktopDevice.last_seen_at.desc().nullslast())
                )
            )
            .scalars()
            .all()
        )
        device_items = [
            AdminUserDesktopDeviceItem(
                machine_id=d.machine_id,
                hostname=d.hostname or "",
                os_label=d.os_label or "",
                app_version=d.app_version or "",
                is_online=bool(d.is_online),
                last_seen_at=d.last_seen_at,
            )
            for d in devices
        ]

    return AdminUserWorkspaceResponse(
        user=AdminWorkspaceUserInfo(
            id=target_user.id,
            email=target_user.email,
            name=target_user.name,
            role=target_user.role,
            email_verified=bool(target_user.email_verified),
            plan_code=target_user.plan_code,
            plan_display_name=plan_display_name,
            plan_expires_at=target_user.plan_expires_at,
            custom_limits=sanitize_custom_limits(target_user.custom_limits_json),
            is_suspended=bool(target_user.is_suspended),
            created_at=target_user.created_at,
        ),
        summary=AdminWorkspaceSummary(
            orders_30d=sum_orders,
            clicks_30d=sum_clicks,
            gmv_30d=sum_gmv,
            est_commission_30d=sum_est_comm,
            net_commission_30d=sum_net_comm,
            shopee_accounts_count=len(shopee_details),
            tiktok_channels_count=len(tiktok_items),
            total_videos_count=total_videos_count,
        ),
        shopee_accounts=shopee_details,
        tiktok_channels=tiktok_items,
        desktop_devices=device_items,
    )


@router.get("/shopee-accounts", response_model=AdminGlobalShopeeAccountsResponse)
async def admin_list_shopee_accounts(
    search: str = Query(default="", max_length=120),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin_user: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminGlobalShopeeAccountsResponse:
    today = vn_today()
    owner_meta: dict[uuid.UUID, tuple[str, str, str]] = {}

    batch_offset = 0
    while True:
        overview_rows = await call_admin_list_users_overview(
            session,
            admin_user_id=admin_user.id,
            usage_date=today,
            search="",
            limit=500,
            offset=batch_offset,
        )
        if not overview_rows:
            break
        for r in overview_rows:
            if int(r.get("shopee_accounts_count") or 0) > 0:
                uid = uuid.UUID(str(r["id"]))
                owner_meta[uid] = (
                    str(r.get("email") or ""),
                    str(r.get("name") or ""),
                    str(r.get("plan_code") or "free"),
                )
        total_users = int(overview_rows[0].get("total_count") or 0)
        batch_offset += len(overview_rows)
        if batch_offset >= total_users:
            break

    q_norm = search.strip().lower()
    matched_rows: list[AdminGlobalShopeeAccountRow] = []

    for owner_id, (owner_email, owner_name, owner_plan_code) in owner_meta.items():
        async with with_tenant_tx(session, owner_id):
            accs = list(
                (
                    await session.execute(
                        select(ShopeeAccount).where(
                            ShopeeAccount.user_id == owner_id,
                            ShopeeAccount.archived_at.is_(None),
                        )
                    )
                )
                .scalars()
                .all()
            )
            for acc in accs:
                if q_norm:
                    haystack = " ".join(
                        [
                            owner_email,
                            owner_name,
                            acc.name or "",
                            acc.username or "",
                            acc.nickname or "",
                            str(acc.spc_u or ""),
                            str(acc.shop_id or ""),
                            str(acc.affiliate_id or ""),
                        ]
                    ).lower()
                    if q_norm not in haystack:
                        continue

                perms = acc.permissions_json if isinstance(acc.permissions_json, dict) else {}
                perf = acc.perf_30d_json if isinstance(acc.perf_30d_json, dict) else {}

                matched_rows.append(
                    AdminGlobalShopeeAccountRow(
                        id=acc.id,
                        owner_user_id=owner_id,
                        owner_email=owner_email,
                        owner_name=owner_name,
                        owner_plan_code=owner_plan_code,
                        name=acc.name,
                        username=acc.username or "",
                        nickname=acc.nickname or "",
                        spc_u=str(acc.spc_u),
                        shop_id=str(acc.shop_id or ""),
                        affiliate_id=str(acc.affiliate_id or ""),
                        cookie_status=acc.cookie_status or "UNKNOWN",
                        can_post_video=_opt_bool(perms.get("can_post_video")),
                        can_attach_cart=_opt_bool(perms.get("can_attach_cart")),
                        can_live=_opt_bool(perms.get("can_live")),
                        egress_mode=acc.egress_mode or "pc_tunnel",
                        device_model=acc.device_model or "",
                        channel_video_count=_safe_int(perf.get("channel_video_count"), 0),
                        channel_total_views=_safe_int(perf.get("channel_total_views"), 0),
                        channel_total_likes=_safe_int(perf.get("channel_total_likes"), 0),
                        orders_30d=_safe_int(perf.get("orders_30d"), 0),
                        clicks_30d=_safe_int(perf.get("clicks_30d"), 0),
                        gmv_30d=_safe_float(perf.get("gmv_30d"), 0.0),
                        est_commission_30d=_safe_float(perf.get("est_commission_30d"), 0.0),
                        net_commission_30d=_safe_float(perf.get("net_commission_30d"), 0.0),
                        last_synced_at=acc.last_synced_at,
                        updated_at=acc.updated_at,
                    )
                )

    matched_rows.sort(key=lambda r: r.updated_at, reverse=True)
    total = len(matched_rows)
    sliced = matched_rows[offset : offset + limit]
    return AdminGlobalShopeeAccountsResponse(
        items=sliced,
        total=total,
        limit=limit,
        offset=offset,
    )
