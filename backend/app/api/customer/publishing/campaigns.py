"""Thin customer router: PublishCampaigns CRUD, toggle, and schedule / schedule-all."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.customer.auth import get_current_user
from app.core.database import get_db_session
from app.models.auth import User
from app.schemas.publishing import (
    CreateCampaignRequest,
    DeleteCampaignResponse,
    PublishCampaignResponse,
    ScheduleAllCampaignsRequest,
    ScheduleAllCampaignsResponse,
    ScheduleCampaignRequest,
    ScheduleCampaignResponse,
    ToggleCampaignRequest,
    UpdateCampaignRequest,
)
from app.services.publishing.campaign_service import (
    create_customer_campaign,
    delete_customer_campaign,
    schedule_all_customer_campaigns,
    schedule_customer_campaign,
    toggle_customer_campaign,
    update_customer_campaign,
)

router = APIRouter()


@router.post("/campaigns", response_model=PublishCampaignResponse, status_code=201)
async def create_campaign(
    payload: CreateCampaignRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> PublishCampaignResponse:
    return await create_customer_campaign(session, current_user=current_user, payload=payload)


@router.post("/campaigns/schedule-all", response_model=ScheduleAllCampaignsResponse)
async def schedule_all_campaigns(
    payload: ScheduleAllCampaignsRequest | None = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ScheduleAllCampaignsResponse:
    return await schedule_all_customer_campaigns(session, current_user=current_user, payload=payload)


@router.patch("/campaigns/{campaign_id}", response_model=PublishCampaignResponse)
async def update_campaign(
    campaign_id: str,
    payload: UpdateCampaignRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> PublishCampaignResponse:
    return await update_customer_campaign(
        session,
        current_user=current_user,
        campaign_id=campaign_id,
        payload=payload,
    )


@router.delete("/campaigns/{campaign_id}", response_model=DeleteCampaignResponse)
async def delete_campaign(
    campaign_id: str,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> DeleteCampaignResponse:
    return await delete_customer_campaign(session, current_user=current_user, campaign_id=campaign_id)


@router.patch("/campaigns/{campaign_id}/toggle", response_model=PublishCampaignResponse)
@router.post("/campaigns/{campaign_id}/toggle", response_model=PublishCampaignResponse)
async def toggle_campaign(
    campaign_id: str,
    payload: ToggleCampaignRequest | None = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> PublishCampaignResponse:
    return await toggle_customer_campaign(
        session,
        current_user=current_user,
        campaign_id=campaign_id,
        payload=payload,
    )


@router.post("/campaigns/{campaign_id}/schedule", response_model=ScheduleCampaignResponse)
async def schedule_campaign(
    campaign_id: str,
    payload: ScheduleCampaignRequest | None = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ScheduleCampaignResponse:
    return await schedule_customer_campaign(
        session,
        current_user=current_user,
        campaign_id=campaign_id,
        payload=payload,
    )
