"""Customer Publishing Router aggregator (`/api/v3/publishing/*`)."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.customer.publishing import campaigns, jobs, overview, sheets

router = APIRouter(prefix="/api/v3/publishing", tags=["publishing"])
router.include_router(overview.router)
router.include_router(jobs.router)
router.include_router(campaigns.router)
router.include_router(sheets.router)
