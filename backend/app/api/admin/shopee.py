"""Admin Shopee Accounts & UID Registry Router (`/api/v3/admin/shopee-accounts`, `/shopee-uids/*`)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session
from app.core.deps import get_current_admin
from app.core.security_guard import resolve_client_ip
from app.models.admin import AdminUser
from app.schemas.admin import (
    AdminGlobalShopeeAccountsResponse,
    AdminReleaseUidResponse,
    AdminShopeeAccountFullDetailResponse,
    AdminShopeeUidListResponse,
)
from app.services.admin.admin_shopee_analytics_service import (
    get_admin_shopee_account_detail,
    list_global_shopee_accounts,
    list_shopee_uids,
    release_shopee_uid,
)

router = APIRouter(prefix="/api/v3/admin", tags=["admin-shopee"])


@router.get("/shopee-accounts", response_model=AdminGlobalShopeeAccountsResponse)
async def get_global_shopee_accounts(
    search: str = Query(default="", max_length=120),
    status: str = Query(default="", max_length=32),
    user_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin: AdminUser = Depends(get_current_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminGlobalShopeeAccountsResponse:
    return await list_global_shopee_accounts(
        session,
        admin=admin,
        search=search,
        status=status,
        user_id=user_id,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/users/{user_id}/shopee-accounts/{account_id}",
    response_model=AdminShopeeAccountFullDetailResponse,
)
async def get_customer_shopee_account_detail(
    user_id: uuid.UUID,
    account_id: uuid.UUID,
    admin: AdminUser = Depends(get_current_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminShopeeAccountFullDetailResponse:
    return await get_admin_shopee_account_detail(
        session,
        admin=admin,
        user_id=user_id,
        account_id=account_id,
    )


@router.get("/shopee-uids", response_model=AdminShopeeUidListResponse)
async def get_shopee_uids(
    search: str = Query(default="", max_length=120),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _admin: AdminUser = Depends(get_current_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminShopeeUidListResponse:
    return await list_shopee_uids(session, search=search, limit=limit, offset=offset)


@router.post("/shopee-uids/{spc_u}/release", response_model=AdminReleaseUidResponse)
async def release_uid(
    spc_u: str,
    request: Request,
    clear_cooldown: bool = Query(default=True),
    reason: str = Query(default="", max_length=500),
    admin: AdminUser = Depends(get_current_admin),
    session: AsyncSession = Depends(get_db_session),
) -> AdminReleaseUidResponse:
    return await release_shopee_uid(
        session,
        admin=admin,
        spc_u=spc_u,
        clear_cooldown=clear_cooldown,
        reason=reason,
        ip=resolve_client_ip(request),
    )
