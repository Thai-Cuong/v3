"""Thin Shopee Accounts Sync, Health Check, Performance, MCN, Notifications & Videos router."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.customer.accounts_crud import get_egress_dep, get_gateway_dep
from app.core.database import get_db_session
from app.core.deps import get_current_customer
from app.models.auth import User
from app.schemas.accounts import (
    AccountCheckIpResponse,
    AccountCheckResponse,
    AccountNotificationsResponse,
    AccountPerformanceResponse,
    AccountPerfRange,
    AccountVideosResponse,
    BulkCheckAccountsRequest,
    BulkCheckAccountsResponse,
    BulkDeleteAccountVideosRequest,
    BulkDeleteAccountVideosResponse,
    DeleteAccountVideoResponse,
    MarkNotificationsReadRequest,
    MarkNotificationsReadResponse,
    McnReplyRequest,
    McnReplyResponse,
    ShopeeAccountRow,
)
from app.services.infra.egress_client import EgressClient
from app.services.shopee.account_sync_service import (
    bulk_check_customer_accounts,
    check_customer_account_ip,
    check_customer_account_live,
    full_precheck_customer_account,
    sync_customer_account,
)
from app.services.shopee.account_videos_service import (
    BULK_DELETE_PACE_SEC,
    bulk_delete_customer_account_videos,
    delete_customer_account_video,
    get_customer_account_notifications,
    get_customer_account_performance,
    list_customer_account_videos,
    mark_customer_notifications_read,
    reply_customer_mcn,
)
from app.services.shopee.gateway_timeline import ShopeeGateway

router = APIRouter(prefix="/api/v3/accounts", tags=["accounts"])
_BULK_DELETE_PACE_SEC = BULK_DELETE_PACE_SEC


@router.post("/{account_id}/check-ip", response_model=AccountCheckIpResponse)
async def check_account_ip(
    account_id: str,
    target_machine_id: str | None = Query(default=None),
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
    egress: EgressClient = Depends(get_egress_dep),
) -> AccountCheckIpResponse:
    return await check_customer_account_ip(
        account_id,
        target_machine_id=target_machine_id,
        current_user=current_user,
        session=session,
        egress=egress,
    )


@router.post("/{account_id}/check-live", response_model=AccountCheckResponse)
async def check_account_live(
    account_id: str,
    target_machine_id: str | None = Query(default=None),
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> AccountCheckResponse:
    return await check_customer_account_live(
        account_id,
        target_machine_id=target_machine_id,
        current_user=current_user,
        session=session,
        gateway=gateway,
    )


@router.post("/{account_id}/full-precheck", response_model=AccountCheckResponse)
async def full_precheck_account(
    account_id: str,
    target_machine_id: str | None = Query(default=None),
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> AccountCheckResponse:
    return await full_precheck_customer_account(
        account_id,
        target_machine_id=target_machine_id,
        current_user=current_user,
        session=session,
        gateway=gateway,
    )


@router.post("/{account_id}/sync", response_model=ShopeeAccountRow)
async def sync_account_endpoint(
    account_id: str,
    target_machine_id: str | None = Query(default=None),
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> ShopeeAccountRow:
    return await sync_customer_account(
        account_id,
        target_machine_id=target_machine_id,
        current_user=current_user,
        session=session,
        gateway=gateway,
    )


@router.post("/bulk-check", response_model=BulkCheckAccountsResponse)
async def bulk_check_accounts(
    payload: BulkCheckAccountsRequest,
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> BulkCheckAccountsResponse:
    return await bulk_check_customer_accounts(payload, current_user, session, gateway)


@router.get("/{account_id}/performance", response_model=AccountPerformanceResponse)
async def get_account_performance(
    account_id: str,
    range_param: AccountPerfRange = Query(default="7d", alias="range"),
    refresh: bool = Query(default=False),
    target_machine_id: str | None = Query(default=None),
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> AccountPerformanceResponse:
    return await get_customer_account_performance(
        account_id,
        range_param=range_param,
        refresh=refresh,
        target_machine_id=target_machine_id,
        current_user=current_user,
        session=session,
        gateway=gateway,
    )


@router.post("/{account_id}/mcn-reply", response_model=McnReplyResponse)
async def mcn_reply_endpoint(
    account_id: str,
    payload: McnReplyRequest,
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> McnReplyResponse:
    return await reply_customer_mcn(account_id, payload, current_user, session, gateway)


@router.get("/{account_id}/notifications", response_model=AccountNotificationsResponse)
async def get_account_notifications(
    account_id: str,
    refresh: bool = Query(default=False),
    limit: int = Query(default=10, ge=1, le=50),
    target_machine_id: str | None = Query(default=None),
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> AccountNotificationsResponse:
    return await get_customer_account_notifications(
        account_id,
        refresh=refresh,
        limit=limit,
        target_machine_id=target_machine_id,
        current_user=current_user,
        session=session,
        gateway=gateway,
    )


@router.post("/{account_id}/notifications/mark-read", response_model=MarkNotificationsReadResponse)
async def mark_account_notifications_read(
    account_id: str,
    payload: MarkNotificationsReadRequest,
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> MarkNotificationsReadResponse:
    return await mark_customer_notifications_read(account_id, payload, current_user, session, gateway)


@router.get("/{account_id}/videos", response_model=AccountVideosResponse)
async def list_account_videos_endpoint(
    account_id: str,
    refresh: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=100),
    page_context: str | None = Query(default=None),
    target_machine_id: str | None = Query(default=None),
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> AccountVideosResponse:
    return await list_customer_account_videos(
        account_id,
        refresh=refresh,
        limit=limit,
        page_context=page_context,
        target_machine_id=target_machine_id,
        current_user=current_user,
        session=session,
        gateway=gateway,
    )


@router.post("/{account_id}/videos/bulk-delete", response_model=BulkDeleteAccountVideosResponse)
async def bulk_delete_account_videos_endpoint(
    account_id: str,
    payload: BulkDeleteAccountVideosRequest,
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> BulkDeleteAccountVideosResponse:
    return await bulk_delete_customer_account_videos(
        account_id,
        payload,
        current_user,
        session,
        gateway,
        pace_sec=_BULK_DELETE_PACE_SEC,
    )


@router.delete("/{account_id}/videos/{post_id:path}", response_model=DeleteAccountVideoResponse)
async def delete_account_video_endpoint(
    account_id: str,
    post_id: str,
    target_machine_id: str | None = Query(default=None),
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> DeleteAccountVideoResponse:
    return await delete_customer_account_video(
        account_id,
        post_id,
        target_machine_id=target_machine_id,
        current_user=current_user,
        session=session,
        gateway=gateway,
    )
