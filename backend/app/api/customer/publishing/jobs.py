"""Thin customer router: PublishJobs CRUD, batch create, reschedule, execute, and outcome-review."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.customer.auth import get_current_user
from app.core.database import get_db_session
from app.models.auth import User
from app.schemas.publishing import (
    BatchCreatePublishJobsRequest,
    BatchCreatePublishJobsResponse,
    CreatePublishJobRequest,
    DeletePublishJobResponse,
    ExecutePublishJobResponse,
    OutcomeReviewRequest,
    PublishJobResponse,
    ReschedulePublishJobRequest,
)
from app.services.infra.egress_client import TunnelHubProtocol
from app.services.infra.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.infra.tunnel_hub import TunnelHub, get_tunnel_hub
from app.services.publishing.executor import PublishExecutor
from app.services.publishing.job_create_service import (
    batch_create_customer_publish_jobs,
    create_customer_publish_job,
)
from app.services.publishing.job_service import (
    delete_or_cancel_customer_publish_job,
    execute_customer_publish_job,
    outcome_review_customer_publish_job,
    reschedule_customer_publish_job,
)
from app.services.shopee.gateway_timeline import ShopeeGateway, get_shopee_gateway

router = APIRouter()


def _resolve_publish_executor(request: Request) -> PublishExecutor:
    custom = getattr(request.app.state, "publish_executor", None)
    if isinstance(custom, PublishExecutor):
        return custom
    gw = getattr(request.app.state, "shopee_gateway", None)
    th = getattr(request.app.state, "tunnel_hub", None)
    rh = getattr(request.app.state, "realtime_hub", None)
    return PublishExecutor(
        execution_mode="api",
        gateway=gw if isinstance(gw, ShopeeGateway) else get_shopee_gateway(),
        tunnel_hub=th if isinstance(th, TunnelHub) else get_tunnel_hub(),
        realtime_hub=rh if isinstance(rh, RealtimeHub) else get_realtime_hub(),
    )


def _resolve_tunnel_for_gc(request: Request) -> TunnelHubProtocol:
    custom = getattr(request.app.state, "tunnel_hub", None)
    if custom is not None and isinstance(custom, TunnelHubProtocol):
        return custom
    return get_tunnel_hub()


@router.post("/jobs", response_model=PublishJobResponse, status_code=201)
async def create_publish_job(
    payload: CreatePublishJobRequest,
    idempotency_key_hdr: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> PublishJobResponse:
    return await create_customer_publish_job(
        session,
        current_user=current_user,
        payload=payload,
        idempotency_key_hdr=idempotency_key_hdr,
    )


@router.post("/jobs/batch", response_model=BatchCreatePublishJobsResponse, status_code=201)
async def batch_create_publish_jobs(
    payload: BatchCreatePublishJobsRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> BatchCreatePublishJobsResponse:
    return await batch_create_customer_publish_jobs(
        session,
        current_user=current_user,
        payload=payload,
    )


@router.patch("/jobs/{job_id}/reschedule", response_model=PublishJobResponse)
async def reschedule_publish_job(
    job_id: str,
    payload: ReschedulePublishJobRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> PublishJobResponse:
    return await reschedule_customer_publish_job(
        session,
        current_user=current_user,
        job_id=job_id,
        payload=payload,
    )


@router.delete("/jobs/{job_id}", response_model=DeletePublishJobResponse)
async def delete_or_cancel_publish_job(
    job_id: str,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> DeletePublishJobResponse:
    rt_hub = getattr(request.app.state, "realtime_hub", None)
    return await delete_or_cancel_customer_publish_job(
        session,
        current_user=current_user,
        job_id=job_id,
        gc_tunnel=_resolve_tunnel_for_gc(request),
        realtime_hub=rt_hub if isinstance(rt_hub, RealtimeHub) else None,
    )


@router.post("/jobs/{job_id}/execute", response_model=ExecutePublishJobResponse)
async def execute_publish_job_endpoint(
    job_id: str,
    request: Request,
    dry_run: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ExecutePublishJobResponse:
    return await execute_customer_publish_job(
        session,
        current_user=current_user,
        job_id=job_id,
        executor=_resolve_publish_executor(request),
        dry_run=dry_run,
    )


@router.post("/jobs/{job_id}/outcome-review", response_model=PublishJobResponse)
async def outcome_review_publish_job(
    job_id: str,
    payload: OutcomeReviewRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> PublishJobResponse:
    rt_hub = getattr(request.app.state, "realtime_hub", None)
    return await outcome_review_customer_publish_job(
        session,
        current_user=current_user,
        job_id=job_id,
        payload=payload,
        gc_tunnel=_resolve_tunnel_for_gc(request),
        realtime_hub=rt_hub if isinstance(rt_hub, RealtimeHub) else None,
    )
