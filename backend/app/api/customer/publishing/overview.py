"""Thin customer router: publishing overview and spread-slot preview."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.customer.auth import get_current_user
from app.core.database import get_db_session
from app.models.auth import User
from app.schemas.publishing import (
    PreviewSlotsRequest,
    PreviewSlotsResponse,
    PublishingOverviewResponse,
)
from app.services.publishing.overview_service import get_customer_publishing_overview
from app.services.publishing.slot_planner import preview_customer_publish_slots

router = APIRouter()


@router.get("/overview", response_model=PublishingOverviewResponse)
async def get_publishing_overview(
    target_date: date | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> PublishingOverviewResponse:
    return await get_customer_publishing_overview(
        session,
        current_user=current_user,
        target_date=target_date,
        limit=limit,
    )


@router.post("/preview-slots", response_model=PreviewSlotsResponse)
async def preview_publish_slots(
    payload: PreviewSlotsRequest,
    current_user: User = Depends(get_current_user),
) -> PreviewSlotsResponse:
    _ = current_user
    return preview_customer_publish_slots(payload)
