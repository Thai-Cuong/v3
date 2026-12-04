"""Thin Video Library, Downloads, and Quick-Run Pipeline Router (/api/v3/library, /downloads, /pipeline)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.customer.auth import get_current_user
from app.core.database import get_db_session
from app.models.auth import User
from app.schemas.library import (
    CreateDownloadsRequest,
    CreateDownloadsResponse,
    DownloadJobItem,
    DownloadJobListResponse,
    LibraryVideoListResponse,
    QuickRunRequest,
    QuickRunResponse,
    RefreshVideoUrlRequest,
    RefreshVideoUrlResponse,
)
from app.services.infra.egress_client import TunnelHubProtocol
from app.services.infra.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.infra.tunnel_hub import get_tunnel_hub
from app.services.tiktok.crawler_service import TiktokCrawlerService, get_tiktok_crawler
from app.services.tiktok.download_jobs_service import (
    create_customer_downloads,
    list_customer_downloads,
    retry_customer_download,
)
from app.services.tiktok.library_service import list_customer_library_videos
from app.services.tiktok.quick_run_service import run_customer_quick_pipeline
from app.services.tiktok.url_refresh_service import refresh_customer_library_video_url

router = APIRouter(prefix="/api/v3", tags=["library"])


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


def get_realtime_dep(request: Request) -> RealtimeHub:
    custom = getattr(request.app.state, "realtime_hub", None)
    if isinstance(custom, RealtimeHub):
        return custom
    return get_realtime_hub()


@router.get("/library/videos", response_model=LibraryVideoListResponse)
async def list_library_videos(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    channel: str = Query(default=""),
    downloaded: str = Query(default=""),
    mapping: str = Query(default=""),
    search: str = Query(default=""),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> LibraryVideoListResponse:
    """Server-paginated Video Library (no `> 100K` / `min_views` dropdown filter)."""
    return await list_customer_library_videos(
        session,
        user,
        page=page,
        page_size=page_size,
        channel=channel,
        downloaded=downloaded,
        mapping=mapping,
        search=search,
    )


@router.post("/library/videos/{video_id}/refresh", response_model=RefreshVideoUrlResponse)
@router.post("/library/videos/{video_id}/refresh-url", response_model=RefreshVideoUrlResponse)
async def refresh_library_video_url(
    video_id: str,
    body: RefreshVideoUrlRequest | None = None,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
) -> RefreshVideoUrlResponse:
    return await refresh_customer_library_video_url(session, user, video_id, body, crawler=crawler)


@router.get("/downloads", response_model=DownloadJobListResponse)
async def list_downloads(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    status: str = Query(default=""),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> DownloadJobListResponse:
    return await list_customer_downloads(session, user, page=page, page_size=page_size, status=status)


@router.post("/downloads", response_model=CreateDownloadsResponse, status_code=201)
async def create_downloads(
    body: CreateDownloadsRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
    tunnel: TunnelHubProtocol = Depends(get_tunnel_dep),
    realtime: RealtimeHub = Depends(get_realtime_dep),
) -> CreateDownloadsResponse:
    return await create_customer_downloads(
        session,
        user,
        body,
        crawler=crawler,
        tunnel=tunnel,
        realtime=realtime,
    )


@router.post("/downloads/{download_id}/retry", response_model=DownloadJobItem)
async def retry_download(
    download_id: str,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
    tunnel: TunnelHubProtocol = Depends(get_tunnel_dep),
    realtime: RealtimeHub = Depends(get_realtime_dep),
) -> DownloadJobItem:
    return await retry_customer_download(
        session,
        user,
        download_id,
        crawler=crawler,
        tunnel=tunnel,
        realtime=realtime,
    )


@router.post("/pipeline/quick-run", response_model=QuickRunResponse)
async def pipeline_quick_run(
    body: QuickRunRequest,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    crawler: TiktokCrawlerService = Depends(get_crawler_dep),
    tunnel: TunnelHubProtocol = Depends(get_tunnel_dep),
    realtime: RealtimeHub = Depends(get_realtime_dep),
) -> QuickRunResponse:
    return await run_customer_quick_pipeline(
        session,
        user,
        body,
        arq_pool=getattr(request.app.state, "arq_pool", None),
        crawler=crawler,
        tunnel=tunnel,
        realtime=realtime,
    )
