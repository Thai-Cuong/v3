"""Thin Shopee Accounts CRUD, UID-lock, cookie parsing, and 5-tab detail router (`/api/v3/accounts/*`)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session
from app.core.deps import get_current_customer
from app.models.auth import User
from app.schemas.accounts import (
    AccountCookieResponse,
    AccountDetailResponse,
    AccountListResponse,
    BulkDeleteAccountsRequest,
    BulkDeleteAccountsResponse,
    BulkImportAccountsRequest,
    BulkImportAccountsResponse,
    CreateAccountRequest,
    DeleteAccountResponse,
    ParseCookieRequest,
    ParseCookieResponse,
    ShopeeAccountRow,
    TestProxyRequest,
    TestProxyResponse,
    UpdateAccountRequest,
)
from app.services.infra.egress_client import EgressClient
from app.services.shopee.account_lifecycle_service import (
    bulk_delete_customer_accounts,
    delete_customer_account,
    get_customer_account_cookie,
    get_customer_account_detail,
    list_customer_accounts,
    parse_cookie_with_uid_status,
)
from app.services.shopee.account_serializer import (
    derive_signer_seed_id as _derive_signer_seed_id,
)
from app.services.shopee.account_serializer import (
    format_proxy_display as _format_proxy_display,
)
from app.services.shopee.account_serializer import (
    mask_proxy_display as _mask_proxy_display,
)
from app.services.shopee.account_service import (
    bulk_import_customer_accounts,
    create_customer_account,
    update_customer_account,
)
from app.services.shopee.gateway_timeline import ShopeeGateway, get_shopee_gateway

router = APIRouter(prefix="/api/v3/accounts", tags=["accounts"])

__all__ = [
    "_derive_signer_seed_id",
    "_format_proxy_display",
    "_mask_proxy_display",
    "get_egress_dep",
    "get_gateway_dep",
    "router",
]


def get_gateway_dep(request: Request) -> ShopeeGateway:
    custom = getattr(request.app.state, "shopee_gateway", None)
    if isinstance(custom, ShopeeGateway):
        return custom
    return get_shopee_gateway()


def get_egress_dep(request: Request) -> EgressClient:
    custom = getattr(request.app.state, "egress_client", None)
    if isinstance(custom, EgressClient):
        return custom
    gw = getattr(request.app.state, "shopee_gateway", None)
    if isinstance(gw, ShopeeGateway):
        return gw._egress
    return EgressClient()


@router.get("", response_model=AccountListResponse)
async def list_accounts(
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> AccountListResponse:
    return await list_customer_accounts(current_user, session)


@router.post("/parse-cookie", response_model=ParseCookieResponse)
async def parse_cookie_endpoint(
    payload: ParseCookieRequest,
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> ParseCookieResponse:
    return await parse_cookie_with_uid_status(payload, current_user, session)


@router.post("/test-proxy", response_model=TestProxyResponse)
async def test_proxy_endpoint(
    payload: TestProxyRequest,
    current_user: User = Depends(get_current_customer),
    egress: EgressClient = Depends(get_egress_dep),
) -> TestProxyResponse:
    _ = current_user
    res = await egress.test_proxy(payload.proxy_url)
    return TestProxyResponse(
        ok=res.ok,
        proxy_status=res.proxy_status,
        proxy_ip=res.proxy_ip,
        proxy_country=res.proxy_country,
        proxy_isp=res.proxy_isp,
        proxy_latency_ms=res.proxy_latency_ms,
        error=res.error,
    )


@router.post("", response_model=ShopeeAccountRow, status_code=201)
async def create_account(
    payload: CreateAccountRequest,
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> ShopeeAccountRow:
    return await create_customer_account(payload, current_user, session, gateway)


@router.post("/bulk-import", response_model=BulkImportAccountsResponse)
async def bulk_import_accounts(
    payload: BulkImportAccountsRequest,
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> BulkImportAccountsResponse:
    return await bulk_import_customer_accounts(payload, current_user, session, gateway)


@router.patch("/{account_id}", response_model=ShopeeAccountRow)
async def update_account(
    account_id: str,
    payload: UpdateAccountRequest,
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> ShopeeAccountRow:
    return await update_customer_account(account_id, payload, current_user, session)


@router.delete("/{account_id}", response_model=DeleteAccountResponse)
async def delete_account(
    account_id: str,
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> DeleteAccountResponse:
    return await delete_customer_account(account_id, current_user, session)


@router.post("/bulk-delete", response_model=BulkDeleteAccountsResponse)
async def bulk_delete_accounts(
    payload: BulkDeleteAccountsRequest,
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> BulkDeleteAccountsResponse:
    return await bulk_delete_customer_accounts(payload, current_user, session)


@router.get("/{account_id}/cookie", response_model=AccountCookieResponse)
async def get_account_cookie(
    account_id: str,
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> AccountCookieResponse:
    return await get_customer_account_cookie(account_id, current_user, session)


@router.get("/{account_id}/detail", response_model=AccountDetailResponse)
async def get_account_detail(
    account_id: str,
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> AccountDetailResponse:
    return await get_customer_account_detail(account_id, current_user, session)
