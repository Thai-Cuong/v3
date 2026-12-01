"""Admin RBAC endpoints (7 endpoints per docs/06 Section 3.3)."""

from __future__ import annotations

import inspect
import uuid
from datetime import UTC, date, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.database import (
    call_admin_get_usage_summary,
    call_admin_list_users_overview,
    call_admin_update_plan,
    get_db_session,
    with_tenant_tx,
)
from app.core.errors import AppError, ErrorCode
from app.core.quota import vn_today
from app.models.auth import Plan, User, UserSession
from app.models.publishing import PublishJob
from app.models.shopee import ShopeeAccount, ShopeeUidRegistry
from app.routers.auth import require_admin
from app.schemas.admin import (
    AdminPlansListResponse,
    AdminReleaseUidResponse,
    AdminShopeeUidListResponse,
    AdminShopeeUidRow,
    AdminUpdatePlanRequest,
    AdminUpdateUserPlanRequest,
    AdminUpdateUserPlanResponse,
    AdminUsageActionItem,
    AdminUsageSummaryResponse,
    AdminUsageSummaryRow,
    AdminUserOverviewRow,
    AdminUsersListResponse,
    PlanResponse,
)
from app.schemas.auth import UserProfile

router = APIRouter(prefix="/api/v3/admin", tags=["admin"])

CANCELLABLE_PUBLISH_STATUSES = ("QUEUED", "SCHEDULED", "PREPARING_MIX", "READY", "RETRY_WAIT")


async def _disconnect_user_ws_hubs(request: Request, user_id: uuid.UUID) -> bool:
    disconnected = False
    for hub_attr in ("tunnel_hub", "realtime_hub"):
        hub = getattr(request.app.state, hub_attr, None)
        if hub is None:
            continue
        disconnect_fn = getattr(hub, "disconnect_user", None)
        if callable(disconnect_fn):
            res = disconnect_fn(user_id)
            if inspect.isawaitable(res):
                await res
            disconnected = True
    return disconnected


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
    items = [
        AdminUserOverviewRow(
            id=row["id"],
            email=str(row["email"]),
            name=str(row["name"]),
            role=str(row["role"]),
            email_verified=bool(row["email_verified"]),
            plan_code=str(row["plan_code"]),
            plan_display_name=str(row["plan_display_name"]),
            plan_expires_at=row["plan_expires_at"],
            is_suspended=bool(row["is_suspended"]),
            created_at=row["created_at"],
            shopee_accounts_count=int(row["shopee_accounts_count"]),
            tiktok_requests_used=int(row["tiktok_requests_used"]),
            shopee_requests_used=int(row["shopee_requests_used"]),
            shopee_signs_used=int(row["shopee_signs_used"]),
            publish_total_used=int(row["publish_total_used"]),
            daily_api_units_limit=int(row["daily_api_units_limit"]),
        )
        for row in rows
    ]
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
    elif payload.plan_expires_at is not None:
        target_user.plan_expires_at = payload.plan_expires_at

    should_suspend = False
    if payload.is_suspended is not None:
        target_user.is_suspended = payload.is_suspended
        should_suspend = bool(payload.is_suspended)

    now = datetime.now(UTC)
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
        ws_disconnected = await _disconnect_user_ws_hubs(request, target_user.id)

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
    return AdminPlansListResponse(items=[PlanResponse.model_validate(p) for p in plans])


@router.patch("/plans/{code}", response_model=PlanResponse)
async def admin_update_plan_endpoint(
    code: str,
    payload: AdminUpdatePlanRequest,
    admin_user: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db_session),
) -> PlanResponse:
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
    return PlanResponse.model_validate(updated)
