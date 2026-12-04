"""Admin Shopee global accounts, UID registry, usage analytics & system health service (0 `with_tenant_tx`)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, date, datetime

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.config import get_settings
from app.core.constants import AUDIT_TARGET_SHOPEE_UID
from app.core.database import (
    call_admin_get_usage_summary,
    call_admin_list_global_shopee_accounts,
    call_admin_record_customer_notice,
    call_admin_release_shopee_uid,
    ping_postgres,
)
from app.core.errors import AppError, ErrorCode
from app.core.parsers import as_dict, opt_bool, safe_float, safe_int
from app.core.quota import vn_today
from app.core.redis_client import ping_redis_cache, ping_redis_queue
from app.models.admin import AdminUser
from app.models.auth import User
from app.models.shopee import ShopeeUidRegistry
from app.schemas.admin import (
    AdminGlobalShopeeAccountRow,
    AdminGlobalShopeeAccountsResponse,
    AdminReleaseUidResponse,
    AdminShopeeUidListResponse,
    AdminShopeeUidRow,
    AdminSystemHealthResponse,
    AdminUsageActionItem,
    AdminUsageSummaryResponse,
    AdminUsageSummaryRow,
)
from app.services.admin.admin_audit_service import record_admin_audit
from app.services.infra.tunnel_hub import get_tunnel_hub


async def list_global_shopee_accounts(
    session: AsyncSession,
    *,
    admin: AdminUser,
    search: str,
    status: str,
    limit: int,
    offset: int,
) -> AdminGlobalShopeeAccountsResponse:
    rows = await call_admin_list_global_shopee_accounts(
        session,
        admin_id=admin.id,
        search=search,
        status=status,
        limit=limit,
        offset=offset,
    )
    total = int(rows[0]["total_count"]) if rows else 0
    items: list[AdminGlobalShopeeAccountRow] = []
    for r in rows:
        perms = as_dict(r.get("permissions_json"))
        perf = as_dict(r.get("perf_30d_json"))
        items.append(
            AdminGlobalShopeeAccountRow(
                id=uuid.UUID(str(r["id"])),
                owner_user_id=uuid.UUID(str(r["owner_user_id"])),
                owner_email=str(r["owner_email"]),
                owner_name=str(r["owner_name"]),
                owner_plan_code=str(r["owner_plan_code"]),
                name=str(r["name"]),
                username=str(r["username"]),
                nickname=str(r["nickname"]),
                spc_u=str(r["spc_u"]),
                shop_id=str(r["shop_id"]),
                affiliate_id=str(r["affiliate_id"]),
                cookie_status=str(r["cookie_status"]),
                can_post_video=opt_bool(perms.get("can_post_video")),
                can_attach_cart=opt_bool(perms.get("can_attach_cart")),
                can_live=opt_bool(perms.get("can_live")),
                egress_mode=str(r["egress_mode"]),
                device_model=str(r["device_model"]),
                channel_video_count=safe_int(perf.get("channel_video_count"), 0),
                channel_total_views=safe_int(perf.get("channel_total_views"), 0),
                channel_total_likes=safe_int(perf.get("channel_total_likes"), 0),
                orders_30d=safe_int(perf.get("orders_30d"), 0),
                clicks_30d=safe_int(perf.get("clicks_30d"), 0),
                gmv_30d=safe_float(perf.get("gmv_30d"), 0.0),
                est_commission_30d=safe_float(perf.get("est_commission_30d"), 0.0),
                net_commission_30d=safe_float(perf.get("net_commission_30d"), 0.0),
                last_synced_at=r.get("last_synced_at"),
                updated_at=r["updated_at"],
            )
        )
    return AdminGlobalShopeeAccountsResponse(items=items, total=total, limit=limit, offset=offset)


async def list_shopee_uids(
    session: AsyncSession,
    *,
    search: str,
    limit: int,
    offset: int,
) -> AdminShopeeUidListResponse:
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
        await session.execute(base_stmt.order_by(ShopeeUidRegistry.updated_at.desc()).limit(limit).offset(offset))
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


async def release_shopee_uid(
    session: AsyncSession,
    *,
    admin: AdminUser,
    spc_u: str,
    clear_cooldown: bool,
    reason: str,
    ip: str,
) -> AdminReleaseUidResponse:
    clean_uid = spc_u.strip()
    res = await call_admin_release_shopee_uid(
        session,
        admin_id=admin.id,
        spc_u=clean_uid,
        clear_cooldown=clear_cooldown,
    )
    if res is None:
        await session.rollback()
        raise AppError(
            status_code=404,
            code=ErrorCode.NOT_FOUND,
            message=f"Không tìm thấy UID Shopee '{clean_uid}' trong hệ thống.",
        )

    old_owner_id: uuid.UUID | None = (
        uuid.UUID(str(res["released_from_user_id"])) if res.get("released_from_user_id") else None
    )
    accounts_archived = int(res["accounts_archived"] or 0)
    jobs_cancelled = int(res["jobs_cancelled"] or 0)

    if old_owner_id is not None:
        await call_admin_record_customer_notice(
            session,
            admin_id=admin.id,
            customer_id=old_owner_id,
            area="account",
            action_status="ADMIN_UPDATED",
            message=(
                f"Quản trị viên đã mở khóa UID Shopee {res['spc_u']} "
                f"(lưu trữ {accounts_archived} tài khoản, hủy {jobs_cancelled} bài đăng chờ)."
            ),
            level="WARNING",
        )

    record_admin_audit(
        session,
        admin_id=admin.id,
        action="shopee_uid.release",
        target_type=AUDIT_TARGET_SHOPEE_UID,
        target_id=str(res["spc_u"]),
        before_json={"owner_user_id": str(old_owner_id) if old_owner_id else None},
        after_json={
            "owner_user_id": None,
            "accounts_archived": accounts_archived,
            "jobs_cancelled": jobs_cancelled,
            "clear_cooldown": clear_cooldown,
        },
        reason=reason,
        ip_address=ip,
    )
    await session.commit()

    return AdminReleaseUidResponse(
        spc_u=str(res["spc_u"]),
        device_profile_name=str(res["device_profile_name"]),
        released_from_user_id=old_owner_id,
        accounts_archived=accounts_archived,
        jobs_cancelled=jobs_cancelled,
        message="Đã mở khóa UID Shopee và giữ nguyên Device Profile cố định.",
    )


async def get_usage_summary(
    session: AsyncSession,
    *,
    admin: AdminUser,
    date_from: date | None,
    date_to: date | None,
    user_id: uuid.UUID | None,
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
        admin_id=admin.id,
        date_from=d_from,
        date_to=d_to,
        target_user_id=user_id,
    )
    items: list[AdminUsageSummaryRow] = []
    tot_tiktok = tot_shopee = tot_signs = tot_pub = 0
    for row in rows:
        actions = [
            AdminUsageActionItem(
                provider=str(a.get("provider", "")),
                action=str(a.get("action", "")),
                is_signed=bool(a.get("is_signed", False)),
                units=int(a.get("units", 0)),
            )
            for a in (row.get("top_actions") or [])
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


async def _ping_signer_tcp(host: str, port: int) -> bool:
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=1.5)
        writer.close()
        await writer.wait_closed()
        _ = reader
        return True
    except Exception:
        return False


async def get_system_health(session: AsyncSession) -> AdminSystemHealthResponse:
    settings = get_settings()
    pg_ok, rq_ok, rc_ok, signer_ok = await asyncio.gather(
        ping_postgres(),
        ping_redis_queue(),
        ping_redis_cache(),
        _ping_signer_tcp(settings.signer_pool_host, settings.signer_pool_port),
    )
    active_admins = int(
        (await session.execute(select(func.count(AdminUser.id)).where(AdminUser.is_active.is_(True)))).scalar_one()
        or 0
    )
    total_customers = int((await session.execute(select(func.count(User.id)))).scalar_one() or 0)
    tunnel_hub = get_tunnel_hub()
    online_desktops = len(getattr(tunnel_hub, "_connections", {}) or {})
    overall = "ok" if (pg_ok and rq_ok and rc_ok and signer_ok) else "degraded"
    return AdminSystemHealthResponse(
        status=overall,
        postgres_ok=pg_ok,
        redis_queue_ok=rq_ok,
        redis_cache_ok=rc_ok,
        signer_pool_ok=signer_ok,
        active_admins=active_admins,
        total_customers=total_customers,
        online_desktops=online_desktops,
        checked_at=datetime.now(UTC),
        details={"signer_host": settings.signer_pool_host, "signer_port": settings.signer_pool_port},
    )
