"""Aggregate router mounting all 7 isolated Admin Portal routers."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.admin import admins, analytics, audit, auth, customers, plans, shopee

router = APIRouter()
router.include_router(auth.router)
router.include_router(admins.router)
router.include_router(customers.router)
router.include_router(plans.router)
router.include_router(shopee.router)
router.include_router(analytics.router)
router.include_router(audit.router)

__all__ = ["router"]
