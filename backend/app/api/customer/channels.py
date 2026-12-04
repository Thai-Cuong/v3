"""Thin TikTok Channels API Router (/api/v3/channels/*)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.customer.auth import get_current_user
from app.core.database import get_db_session
from app.models.auth import User
from app.schemas.channels import (
    BulkArchiveChannelsRequest,
    BulkArchiveChannelsResponse,
    BulkImportChannelsRequest,
    BulkImportChannelsResponse,
    ChannelItem,
    ChannelListResponse,
    CrawlChannelRequest,
    CrawlChannelResponse,
    CreateChannelRequest,
    DeleteChannelResponse,
    FallbackCookieResponse,
    UpdateChannelRequest,
    UpdateFallbackCookieRequest,
)
from app.services.infra.egress_client import TunnelHubProtocol
from app.services.infra.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.infra.tunnel_hub import get_tunnel_hub
from app.services.tiktok.channel_bulk_service import (
    bulk_archive_customer_channels,
    bulk_import_customer_channels,
)
from app.services.tiktok.channel_crawl_service import crawl_customer_channel
from app.services.tiktok.channel_service import (
    create_customer_channel,
    delete_customer_channel,
    get_customer_fallback_cookie,
    list_customer_channels,
    set_customer_fallback_cookie,
    update_customer_channel,
)
from app.services.tiktok.crawler_service import TiktokCrawlerService, get_tiktok_crawler

router = APIRouter(prefix="/api/v3/channels", tags=["channels"])


def get_crawler_dep(request: Request) -> TiktokCrawlerService:
    custom = getattr(request.app.state, "tiktok_crawler", None)
    if isinstance(custom, TiktokCrawlerService):
        return custom
    return get_tiktok_crawler()


def get_realtime_dep(request: Request) -> RealtimeHub:
    custom = getattr(request.app.state, "realtime_hub", None)
    if isinstance(custom, RealtimeHub):
        return custom
    return get_realtime_hub()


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


@router.get("", response_model=ChannelListResponse)
async def list_channels(
    include_archived: bool = Query(default=False),
    search: str = Query(default=""),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ChannelListResponse:
    return await list_customer_channels(session, user, include_archived=include_archived, search=search)


@router.get("/fallback-cookie", response_model=FallbackCookieResponse)
async def get_fallback_cookie(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> FallbackCookieResponse:
    return await get_customer_fallback_cookie(session, user)


@router.put("/fallback-cookie", response_model=FallbackCookieResponse)
async def put_fallback_cookie(
    body: UpdateFallbackCookieRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> FallbackCookieResponse:
    return await set_customer_fallback_cookie(session, user, body)


@router.post("/bulk-import", response_model=BulkImportChannelsResponse)
async def bulk_import_channels(
    body: BulkImportChannelsRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> BulkImportChannelsResponse:
    return await bulk_import_customer_channels(session, user, body)


@router.post("/bulk-archive", response_model=BulkArchiveChannelsResponse)
async def bulk_archive_channels(
    body: BulkArchiveChannelsRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> BulkArchiveChannelsResponse:
    return await bulk_archive_customer_channels(session, user, body)


@router.post("", response_model=ChannelItem, status_code=201)
async def create_channel(
    body: CreateChannelRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ChannelItem:
    return await create_customer_channel(session, user, body)


@router.patch("/{channel_id}", response_model=ChannelItem)
async def update_channel(
    channel_id: str,
    body: UpdateChannelRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ChannelItem:
    return await update_customer_channel(session, user, channel_id, body)


@router.delete("/{channel_id}", response_model=DeleteChannelResponse)
async def delete_channel(
    channel_id: str,
    hard: bool = Query(default=False),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> DeleteChannelResponse:
    return await delete_customer_channel(session, user, channel_id, hard=hard)


@router.post("/{channel_id}/crawl", response_model=CrawlChannelResponse)
async def crawl_channel(
    channel_id: str,
    body: CrawlChannelRequest | None = None,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
    realtime: RealtimeHub = Depends(get_realtime_dep),
    tunnel: TunnelHubProtocol = Depends(get_tunnel_dep),
    auto_prepare: Any = Depends(get_auto_prepare_dep),
) -> CrawlChannelResponse:
    return await crawl_customer_channel(
        session,
        user,
        channel_id,
        body,
        crawler=crawler,
        realtime=realtime,
        tunnel=tunnel,
        auto_prepare=auto_prepare,
    )
