"""Customer system sub-routers aggregate (`/api/v3/{dashboard,command-search,events,tasks,settings,system/*}`)."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.customer.system.dashboard import router as dashboard_router
from app.api.customer.system.events_tasks import router as events_tasks_router
from app.api.customer.system.settings import router as settings_router

router = APIRouter()
router.include_router(dashboard_router)
router.include_router(events_tasks_router)
router.include_router(settings_router)
