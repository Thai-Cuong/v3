"""Thin Shopee Product Matching API Router (/api/v3/matching/*)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.customer.auth import get_current_user
from app.core.database import get_db_session
from app.models.auth import User
from app.schemas.matching import (
    BulkAutoMatchRequest,
    BulkAutoMatchStatusResponse,
    BulkConfirmMatchesRequest,
    ConfirmMatchRequest,
    DetectImageBoxesRequest,
    DetectImageBoxesResponse,
    MatchActionResponse,
    MatchingSearchRequest,
    MatchingSearchResponse,
    MatchingTableResponse,
    RefreshCommissionsRequest,
    RefreshCommissionsResponse,
    RefreshProductMediaRequest,
    RefreshProductMediaResponse,
    RejectMatchesRequest,
    SaveProductMatchesRequest,
    SaveProductMatchesResponse,
    ShopeeItemImagesResponse,
)
from app.services.infra.egress_client import TunnelHubProtocol
from app.services.infra.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.infra.tunnel_hub import get_tunnel_hub
from app.services.matching.bulk_match_service import (
    bulk_auto_match_customer_products,
    get_customer_bulk_auto_status,
)
from app.services.matching.match_actions_service import (
    bulk_confirm_customer_matches,
    confirm_customer_match,
    reject_customer_matches,
    save_customer_product_matches,
)
from app.services.matching.match_service import (
    detect_customer_image_boxes,
    get_customer_matching_table,
    refresh_customer_commissions,
    search_customer_matching_products,
)
from app.services.matching.media_service import (
    get_customer_shopee_item_images,
    refresh_product_media_from_source_video,
)
from app.services.matching.search_engine import MatcherEngine, get_matcher_engine
from app.services.shopee.gateway_timeline import ShopeeGateway
from app.services.tiktok.crawler_service import TiktokCrawlerService, get_tiktok_crawler

router = APIRouter(prefix="/api/v3/matching", tags=["matching"])


def get_matcher_dep(request: Request) -> MatcherEngine:
    custom = getattr(request.app.state, "matcher_engine", None)
    if isinstance(custom, MatcherEngine):
        return custom
    gw = getattr(request.app.state, "shopee_gateway", None)
    if isinstance(gw, ShopeeGateway):
        return MatcherEngine(gateway=gw)
    return get_matcher_engine()


def get_realtime_dep(request: Request) -> RealtimeHub:
    custom = getattr(request.app.state, "realtime_hub", None)
    if isinstance(custom, RealtimeHub):
        return custom
    return get_realtime_hub()


def get_crawler_dep(request: Request) -> TiktokCrawlerService:
    custom = getattr(request.app.state, "tiktok_crawler", None)
    if isinstance(custom, TiktokCrawlerService):
        return custom
    return get_tiktok_crawler()


def get_tunnel_dep(request: Request) -> TunnelHubProtocol:
    custom = getattr(request.app.state, "tunnel_hub", None)
    if custom is not None and isinstance(custom, TunnelHubProtocol):
        return custom
    return get_tunnel_hub()


def get_auto_prepare_dep(request: Request) -> Any:
    from app.services.studio.auto_prepare import AutoPrepareManager, get_auto_prepare_manager

    custom = getattr(request.app.state, "auto_prepare_manager", None)
    if isinstance(custom, AutoPrepareManager):
        return custom
    return get_auto_prepare_manager()


@router.get("/table", response_model=MatchingTableResponse)
async def get_matching_table(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=50),
    status: str = Query(default=""),
    sort: str = Query(default="updated_desc"),
    search: str = Query(default=""),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MatchingTableResponse:
    return await get_customer_matching_table(
        session,
        user,
        page=page,
        page_size=page_size,
        status=status,
        sort=sort,
        search=search,
    )


@router.post("/products/{product_id}/refresh-media", response_model=RefreshProductMediaResponse)
async def refresh_product_media(
    product_id: str,
    body: RefreshProductMediaRequest | None = None,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
) -> RefreshProductMediaResponse:
    req = body or RefreshProductMediaRequest()
    return await refresh_product_media_from_source_video(
        session,
        user,
        product_id,
        crawler=crawler,
        target_machine_id=req.target_machine_id,
    )


@router.post("/search", response_model=MatchingSearchResponse)
async def search_matching_products(
    body: MatchingSearchRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    matcher: MatcherEngine = Depends(get_matcher_dep),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
) -> MatchingSearchResponse:
    return await search_customer_matching_products(
        session,
        user,
        body,
        matcher=matcher,
        crawler=crawler,
    )


@router.post("/detect-boxes", response_model=DetectImageBoxesResponse)
async def detect_image_boxes(
    body: DetectImageBoxesRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    matcher: MatcherEngine = Depends(get_matcher_dep),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
) -> DetectImageBoxesResponse:
    return await detect_customer_image_boxes(
        session,
        user,
        body,
        matcher=matcher,
        crawler=crawler,
    )


@router.get("/shopee-item/{shop_id}/{item_id}/images", response_model=ShopeeItemImagesResponse)
async def get_shopee_item_images(
    shop_id: str,
    item_id: str,
    account_id: str | None = Query(default=None),
    target_machine_id: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    matcher: MatcherEngine = Depends(get_matcher_dep),
) -> ShopeeItemImagesResponse:
    return await get_customer_shopee_item_images(
        session,
        user,
        shop_id,
        item_id,
        account_id=account_id,
        target_machine_id=target_machine_id,
        matcher=matcher,
    )


@router.post("/bulk-auto", response_model=BulkAutoMatchStatusResponse)
async def bulk_auto_match(
    body: BulkAutoMatchRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    matcher: MatcherEngine = Depends(get_matcher_dep),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
    realtime: RealtimeHub = Depends(get_realtime_dep),
) -> BulkAutoMatchStatusResponse:
    return await bulk_auto_match_customer_products(
        session,
        user,
        body,
        matcher=matcher,
        crawler=crawler,
        realtime=realtime,
    )


@router.get("/bulk-status", response_model=BulkAutoMatchStatusResponse)
async def get_bulk_auto_status(
    user: User = Depends(get_current_user),
) -> BulkAutoMatchStatusResponse:
    return await get_customer_bulk_auto_status(user)


@router.post("/refresh-commissions", response_model=RefreshCommissionsResponse)
async def refresh_commissions(
    body: RefreshCommissionsRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    matcher: MatcherEngine = Depends(get_matcher_dep),
) -> RefreshCommissionsResponse:
    return await refresh_customer_commissions(session, user, body, matcher=matcher)


@router.post("/confirm", response_model=MatchActionResponse)
async def confirm_match(
    body: ConfirmMatchRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    realtime: RealtimeHub = Depends(get_realtime_dep),
    tunnel: TunnelHubProtocol = Depends(get_tunnel_dep),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
    auto_prepare: Any = Depends(get_auto_prepare_dep),
) -> MatchActionResponse:
    return await confirm_customer_match(
        session,
        user,
        body,
        realtime=realtime,
        tunnel=tunnel,
        crawler=crawler,
        auto_prepare=auto_prepare,
    )


@router.post("/bulk-confirm", response_model=MatchActionResponse)
async def bulk_confirm_matches(
    body: BulkConfirmMatchesRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    realtime: RealtimeHub = Depends(get_realtime_dep),
    tunnel: TunnelHubProtocol = Depends(get_tunnel_dep),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
    auto_prepare: Any = Depends(get_auto_prepare_dep),
) -> MatchActionResponse:
    return await bulk_confirm_customer_matches(
        session,
        user,
        body,
        realtime=realtime,
        tunnel=tunnel,
        crawler=crawler,
        auto_prepare=auto_prepare,
    )


@router.post("/reject", response_model=MatchActionResponse)
async def reject_matches(
    body: RejectMatchesRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    realtime: RealtimeHub = Depends(get_realtime_dep),
) -> MatchActionResponse:
    return await reject_customer_matches(session, user, body, realtime=realtime)


@router.post("/{product_id}/save-matches", response_model=SaveProductMatchesResponse)
@router.put("/products/{product_id}/matches", response_model=SaveProductMatchesResponse)
async def save_product_matches(
    product_id: str,
    body: SaveProductMatchesRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    realtime: RealtimeHub = Depends(get_realtime_dep),
    tunnel: TunnelHubProtocol = Depends(get_tunnel_dep),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
    auto_prepare: Any = Depends(get_auto_prepare_dep),
) -> SaveProductMatchesResponse:
    return await save_customer_product_matches(
        session,
        user,
        product_id,
        body,
        realtime=realtime,
        tunnel=tunnel,
        crawler=crawler,
        auto_prepare=auto_prepare,
    )
