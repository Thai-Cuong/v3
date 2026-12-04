"""Admin customer oversight & workspace inspection service (0 `with_tenant_tx`)."""

from __future__ import annotations

import inspect
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.constants import AUDIT_TARGET_USER
from app.core.database import (
    call_admin_get_customer_workspace,
    call_admin_get_usage_summary,
    call_admin_list_users_overview,
    call_admin_record_customer_notice,
    call_admin_revoke_customer_sessions,
)
from app.core.errors import AppError, ErrorCode
from app.core.parsers import as_dict, opt_bool, safe_float, safe_int
from app.core.quota import (
    ZERO_ALLOWED_CUSTOM_LIMIT_KEYS,
    extract_plan_duration_days,
    extract_plan_extra_limits,
    quota_guard,
    sanitize_custom_limits,
    vn_today,
)
from app.core.redis_client import get_redis_queue
from app.core.security_guard import revoke_all_user_tokens
from app.models.admin import AdminUser
from app.models.auth import Plan, User
from app.schemas.admin import (
    AdminShopeeRecentVideoItem,
    AdminUpdateUserPlanRequest,
    AdminUpdateUserPlanResponse,
    AdminUserDesktopDeviceItem,
    AdminUserOverviewRow,
    AdminUserShopeeAccountDetail,
    AdminUsersListResponse,
    AdminUserTiktokChannelItem,
    AdminUserWorkspaceResponse,
    AdminWorkspaceSummary,
    AdminWorkspaceUsageOverview,
    AdminWorkspaceUserInfo,
)
from app.schemas.auth import UserProfile
from app.services.admin.admin_audit_service import record_admin_audit
from app.services.infra.activity_log import emit_event_logged
from app.services.infra.realtime_hub import get_realtime_hub
from app.services.infra.tunnel_hub import get_tunnel_hub


async def disconnect_user_ws_hubs(request: Request, user_id: uuid.UUID) -> bool:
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
        fn = getattr(hub, "disconnect_user", None)
        if callable(fn):
            res = fn(user_id)
            if inspect.isawaitable(res):
                await res
            disconnected = True
    for singleton in (get_tunnel_hub(), get_realtime_hub()):
        if id(singleton) in seen:
            continue
        seen.add(id(singleton))
        fn = getattr(singleton, "disconnect_user", None)
        if callable(fn):
            res = fn(user_id)
            if inspect.isawaitable(res):
                await res
    return disconnected


async def _compute_abuse_flags_batch(
    session: AsyncSession,
    *,
    admin_id: uuid.UUID,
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
    replay_vals, ch_new_vals, ch_cap_vals = redis_vals[0:n], redis_vals[n : 2 * n], redis_vals[2 * n : 3 * n]

    usage_7d_rows = await call_admin_get_usage_summary(
        session,
        admin_id=admin_id,
        date_from=usage_date - timedelta(days=6),
        date_to=usage_date,
        target_user_id=None,
    )
    search_7d_by_uid: dict[uuid.UUID, int] = {}
    publish_7d_by_uid: dict[uuid.UUID, int] = {}
    for ur in usage_7d_rows:
        uid = uuid.UUID(str(ur["user_id"]))
        publish_7d_by_uid[uid] = publish_7d_by_uid.get(uid, 0) + int(ur.get("publish_total_used") or 0)
        for act in ur.get("top_actions") or []:
            if (
                isinstance(act, dict)
                and str(act.get("provider") or "") == "shopee"
                and "search" in str(act.get("action") or "").lower()
            ):
                search_7d_by_uid[uid] = search_7d_by_uid.get(uid, 0) + int(act.get("units") or 0)

    flags_map: dict[uuid.UUID, list[str]] = {}
    for idx, row in enumerate(rows):
        uid = uids[idx]
        flags: list[str] = []
        replay_cnt = safe_int(replay_vals[idx], 0)
        if replay_cnt >= 5:
            flags.append(f"Bị chặn replay/rate-limit {replay_cnt} lần trong ngày")

        plan_code = str(row["plan_code"])
        expires_at = row["plan_expires_at"]
        is_expired = expires_at is not None and expires_at < now_utc
        eff_code = "free" if is_expired else plan_code
        eff_extra = plan_extra_by_code.get(eff_code) or extract_plan_extra_limits(eff_code, {})
        overrides = {} if is_expired else custom_limits_by_uid.get(uid, {})
        eff_max_new_ch = overrides.get("max_new_channels_per_day", eff_extra["max_new_channels_per_day"])

        ch_new_cnt = safe_int(ch_new_vals[idx], 0)
        ch_cap_cnt = safe_int(ch_cap_vals[idx], 0)
        if ch_cap_cnt >= 1 or (eff_max_new_ch > 0 and ch_new_cnt >= eff_max_new_ch):
            flags.append(f"Tạo mới kênh TikTok chạm trần ngày ({ch_new_cnt}/{eff_max_new_ch})")

        search_7d = search_7d_by_uid.get(uid, 0)
        pub_7d = publish_7d_by_uid.get(uid, 0)
        if search_7d >= 50 and pub_7d == 0:
            flags.append(f"Tìm kiếm Shopee cao ({search_7d} lượt) nhưng 0 bài đăng trong 7 ngày")

        flags_map[uid] = flags
    return flags_map


async def list_users_overview(
    session: AsyncSession,
    *,
    admin: AdminUser,
    search: str,
    usage_date: date | None,
    limit: int,
    offset: int,
) -> AdminUsersListResponse:
    target_day = usage_date or vn_today()
    rows = await call_admin_list_users_overview(
        session,
        admin_id=admin.id,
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
            await session.execute(select(User.id, User.custom_limits_json).where(User.id.in_(page_uids)))
        ).all()
        for uid_val, raw_custom in u_rows:
            custom_limits_by_uid[uid_val] = sanitize_custom_limits(raw_custom)

        p_rows = (await session.execute(select(Plan.code, Plan.fair_use_json))).all()
        for p_code, raw_fair in p_rows:
            plan_extra_by_code[str(p_code)] = extract_plan_extra_limits(str(p_code), raw_fair)

    abuse_flags_map = await _compute_abuse_flags_batch(
        session,
        admin_id=admin.id,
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
                email_verified=bool(row["email_verified"]),
                plan_code=str(row["plan_code"]),
                plan_display_name=str(row["plan_display_name"]),
                plan_expires_at=expires_at,
                is_suspended=bool(row["is_suspended"]),
                suspended_reason=str(row.get("suspended_reason") or ""),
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
    return AdminUsersListResponse(items=items, total=total, limit=limit, offset=offset, usage_date=target_day)


async def update_user_plan_and_status(
    session: AsyncSession,
    *,
    request: Request,
    admin: AdminUser,
    user_id: uuid.UUID,
    payload: AdminUpdateUserPlanRequest,
    ip: str,
) -> AdminUpdateUserPlanResponse:
    target_user = await session.get(User, user_id)
    if target_user is None:
        raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy người dùng.")

    before = {
        "plan_code": target_user.plan_code,
        "plan_expires_at": target_user.plan_expires_at.isoformat() if target_user.plan_expires_at else None,
        "is_suspended": target_user.is_suspended,
        "suspended_reason": target_user.suspended_reason,
        "custom_limits_json": dict(target_user.custom_limits_json or {}),
    }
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
            extract_plan_duration_days(
                getattr(eff_plan, "fair_use_json", None),
                column_value=getattr(eff_plan, "duration_days", None),
            )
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
            elif field_name in ZERO_ALLOWED_CUSTOM_LIMIT_KEYS:
                if int(val) >= 0:
                    merged_custom[field_name] = int(val)
            elif int(val) > 0:
                merged_custom[field_name] = int(val)
        target_user.custom_limits_json = dict(merged_custom)

    should_suspend = False
    if payload.is_suspended is not None:
        target_user.is_suspended = payload.is_suspended
        should_suspend = bool(payload.is_suspended)
        if not payload.is_suspended:
            target_user.suspended_reason = ""
        elif payload.suspended_reason is not None:
            target_user.suspended_reason = payload.suspended_reason.strip()
    elif payload.suspended_reason is not None and target_user.is_suspended:
        target_user.suspended_reason = payload.suspended_reason.strip()

    target_user.updated_at = now
    await session.flush()

    sessions_revoked = 0
    if should_suspend:
        sessions_revoked = await call_admin_revoke_customer_sessions(
            session,
            admin_id=admin.id,
            customer_id=target_user.id,
        )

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
        await call_admin_record_customer_notice(
            session,
            admin_id=admin.id,
            customer_id=target_user.id,
            area="system",
            action_status="ADMIN_UPDATED",
            message=f"Quản trị viên đã cập nhật tài khoản: {', '.join(change_notes)}.",
            level="WARNING" if target_user.is_suspended else "INFO",
        )

    after = {
        "plan_code": target_user.plan_code,
        "plan_expires_at": target_user.plan_expires_at.isoformat() if target_user.plan_expires_at else None,
        "is_suspended": target_user.is_suspended,
        "suspended_reason": target_user.suspended_reason,
        "custom_limits_json": dict(target_user.custom_limits_json or {}),
    }
    audit_reason = payload.reason.strip() or (payload.suspended_reason or "").strip()
    record_admin_audit(
        session,
        admin_id=admin.id,
        action="user.suspend" if should_suspend else "user.update_plan",
        target_type=AUDIT_TARGET_USER,
        target_id=str(target_user.id),
        before_json=before,
        after_json=after,
        reason=audit_reason,
        ip_address=ip,
    )
    await session.commit()
    await session.refresh(target_user)

    # Side effects strictly AFTER commit() (Law #5: Unit of Work Rule)
    ws_disconnected = False
    if should_suspend:
        await revoke_all_user_tokens(target_user.id)
        ws_disconnected = await disconnect_user_ws_hubs(request, target_user.id)
    if change_notes:
        await emit_event_logged(
            target_user.id,
            area="system",
            level="WARNING" if target_user.is_suspended else "INFO",
            action_status="ADMIN_UPDATED",
            realtime=getattr(request.app.state, "realtime_hub", None),
        )

    return AdminUpdateUserPlanResponse(
        user=UserProfile.model_validate(target_user),
        sessions_revoked=sessions_revoked,
        ws_disconnected=ws_disconnected,
    )


async def get_customer_workspace(
    session: AsyncSession,
    *,
    admin: AdminUser,
    user_id: uuid.UUID,
) -> AdminUserWorkspaceResponse:
    today = vn_today()
    raw = await call_admin_get_customer_workspace(
        session,
        admin_id=admin.id,
        customer_id=user_id,
        usage_date=today,
    )
    if raw is None:
        raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy người dùng.")

    target_user = await session.get(User, user_id)
    assert target_user is not None
    eff_plan = await quota_guard.resolve_effective_plan(session, target_user)

    u_raw = as_dict(raw.get("user"))
    sum_orders = sum_clicks = 0
    sum_gmv = sum_est_comm = sum_net_comm = 0.0
    shopee_details: list[AdminUserShopeeAccountDetail] = []

    for acc in raw.get("shopee_accounts") or []:
        if not isinstance(acc, dict):
            continue
        perms = as_dict(acc.get("permissions_json"))
        fin = as_dict(acc.get("finance_json"))
        perf = as_dict(acc.get("perf_30d_json"))

        orders_30d = safe_int(perf.get("orders_30d"), 0)
        clicks_30d = safe_int(perf.get("clicks_30d"), 0)
        gmv_30d = safe_float(perf.get("gmv_30d"), 0.0)
        est_comm = safe_float(perf.get("est_commission_30d"), 0.0)
        net_comm = safe_float(perf.get("net_commission_30d"), 0.0)
        sum_orders += orders_30d
        sum_clicks += clicks_30d
        sum_gmv += gmv_30d
        sum_est_comm += est_comm
        sum_net_comm += net_comm

        configured_quota = acc.get("daily_quota")
        eff_daily_quota = (
            min(int(configured_quota), eff_plan.daily_publish_per_account)
            if configured_quota is not None and int(configured_quota) > 0
            else eff_plan.daily_publish_per_account
        )

        recent_videos: list[AdminShopeeRecentVideoItem] = []
        for v in acc.get("recent_videos") or []:
            if not isinstance(v, dict):
                continue
            st = as_dict(v.get("stats_json"))
            recent_videos.append(
                AdminShopeeRecentVideoItem(
                    post_id=str(v.get("post_id") or ""),
                    video_id=str(v.get("video_id") or ""),
                    caption=str(v.get("caption") or ""),
                    cover_url=str(v.get("cover_url") or ""),
                    video_url=str(v.get("video_url") or ""),
                    products_count=safe_int(v.get("products_count"), 0),
                    views=safe_int(st.get("views"), 0),
                    likes=safe_int(st.get("likes"), 0),
                    comments=safe_int(st.get("comments"), 0),
                    shares=safe_int(st.get("shares"), 0),
                    create_time=safe_int(st.get("create_time"), 0),
                    posted_at=v.get("posted_at"),
                )
            )

        shopee_details.append(
            AdminUserShopeeAccountDetail(
                id=uuid.UUID(str(acc["id"])),
                name=str(acc.get("name") or ""),
                username=str(acc.get("username") or ""),
                nickname=str(acc.get("nickname") or ""),
                spc_u=str(acc.get("spc_u") or ""),
                shop_id=str(acc.get("shop_id") or ""),
                affiliate_id=str(acc.get("affiliate_id") or ""),
                cookie_status=str(acc.get("cookie_status") or "UNKNOWN"),
                can_post_video=opt_bool(perms.get("can_post_video")),
                can_attach_cart=opt_bool(perms.get("can_attach_cart")),
                can_live=opt_bool(perms.get("can_live")),
                affiliate_frozen_reason=str(perms.get("affiliate_frozen_reason") or ""),
                payment_status=str(fin.get("payment_status") or "UNKNOWN"),
                tax_status=str(fin.get("tax_status") or "UNKNOWN"),
                egress_mode=str(acc.get("egress_mode") or "pc_tunnel"),
                device_model=str(acc.get("device_model") or ""),
                daily_quota=eff_daily_quota,
                published_today=safe_int(acc.get("published_today"), 0),
                orders_30d=orders_30d,
                clicks_30d=clicks_30d,
                gmv_30d=gmv_30d,
                est_commission_30d=est_comm,
                net_commission_30d=net_comm,
                channel_video_count=safe_int(perf.get("channel_video_count"), len(recent_videos)),
                channel_total_views=safe_int(perf.get("channel_total_views"), 0),
                channel_total_likes=safe_int(perf.get("channel_total_likes"), 0),
                unread_notifications=safe_int(perf.get("unread_notifications"), 0),
                last_synced_at=acc.get("last_synced_at"),
                recent_videos=recent_videos,
            )
        )

    tiktok_items = [
        AdminUserTiktokChannelItem(
            id=uuid.UUID(str(c["id"])),
            handle=str(c.get("handle") or ""),
            display_name=str(c.get("display_name") or ""),
            follower_count=safe_int(c.get("follower_count"), 0),
            video_count_saved=safe_int(c.get("video_count_saved"), 0),
            downloaded_video_count=safe_int(c.get("downloaded_video_count"), 0),
            mixed_video_count=safe_int(c.get("mixed_video_count"), 0),
            crawl_status=str(c.get("crawl_status") or "IDLE"),
            crawl_error=str(c.get("crawl_error") or ""),
            last_crawled_at=c.get("last_crawled_at"),
        )
        for c in (raw.get("tiktok_channels") or [])
        if isinstance(c, dict)
    ]

    device_items = [
        AdminUserDesktopDeviceItem(
            machine_id=str(d.get("machine_id") or ""),
            hostname=str(d.get("hostname") or ""),
            os_label=str(d.get("os_label") or ""),
            app_version=str(d.get("app_version") or ""),
            is_online=bool(d.get("is_online")),
            last_seen_at=d.get("last_seen_at"),
        )
        for d in (raw.get("desktop_devices") or [])
        if isinstance(d, dict)
    ]

    usage_raw = as_dict(raw.get("usage_today"))
    usage_overview = AdminWorkspaceUsageOverview(
        usage_date=today,
        tiktok_requests_used=safe_int(usage_raw.get("tiktok_requests_used"), 0),
        shopee_requests_used=safe_int(usage_raw.get("shopee_requests_used"), 0),
        shopee_signs_used=safe_int(usage_raw.get("shopee_signs_used"), 0),
        publish_total_used=safe_int(usage_raw.get("publish_total_used"), 0),
        daily_api_units_limit=eff_plan.daily_api_units_limit,
        max_shopee_accounts=eff_plan.max_shopee_accounts,
        max_tiktok_channels=eff_plan.max_tiktok_channels,
        max_desktop_devices=eff_plan.max_desktop_devices,
        daily_publish_per_account=eff_plan.daily_publish_per_account,
        max_new_channels_per_day=eff_plan.max_new_channels_per_day,
        tiktok_crawls_per_hour=eff_plan.tiktok_crawls_per_hour,
    )

    return AdminUserWorkspaceResponse(
        user=AdminWorkspaceUserInfo(
            id=uuid.UUID(str(u_raw["id"])),
            email=str(u_raw["email"]),
            name=str(u_raw.get("name") or ""),
            email_verified=bool(u_raw.get("email_verified")),
            plan_code=str(u_raw["plan_code"]),
            plan_display_name=str(u_raw.get("plan_display_name") or eff_plan.display_name),
            plan_expires_at=u_raw.get("plan_expires_at"),
            custom_limits=sanitize_custom_limits(u_raw.get("custom_limits_json")),
            is_suspended=bool(u_raw.get("is_suspended")),
            suspended_reason=str(u_raw.get("suspended_reason") or ""),
            created_at=u_raw["created_at"],
        ),
        summary=AdminWorkspaceSummary(
            orders_30d=sum_orders,
            clicks_30d=sum_clicks,
            gmv_30d=sum_gmv,
            est_commission_30d=sum_est_comm,
            net_commission_30d=sum_net_comm,
            shopee_accounts_count=len(shopee_details),
            tiktok_channels_count=len(tiktok_items),
            total_videos_count=safe_int(raw.get("total_videos_count"), 0),
        ),
        usage=usage_overview,
        shopee_accounts=shopee_details,
        tiktok_channels=tiktok_items,
        desktop_devices=device_items,
    )
