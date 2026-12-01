"""FastAPI application entrypoint for Shopee Video Studio V3."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from app.core.config import get_settings
from app.core.database import (
    call_reset_all_desktop_devices_offline,
    close_db,
    get_session_factory,
    init_db,
)
from app.core.errors import RequestIdMiddleware, register_exception_handlers
from app.core.redis_client import close_redis, init_redis
from app.routers import admin, auth, health

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    init_db(settings)
    init_redis(settings)

    if not hasattr(app.state, "tunnel_hub"):
        app.state.tunnel_hub = None
    if not hasattr(app.state, "realtime_hub"):
        app.state.realtime_hub = None

    try:
        factory = get_session_factory(settings)
        async with factory() as session, session.begin():
            reset_count = await call_reset_all_desktop_devices_offline(session)
        logger.info("Startup desktop offline reset complete: reset_count=%d", reset_count)
    except Exception as exc:
        logger.warning("Startup reset_all_desktop_devices_offline skipped: %s", exc)

    try:
        yield
    finally:
        await close_redis()
        await close_db()


def create_app() -> FastAPI:
    settings = get_settings()
    application = FastAPI(
        title="Shopee Video Studio V3 API",
        version=settings.app_version,
        lifespan=lifespan,
    )

    application.state.tunnel_hub = None
    application.state.realtime_hub = None

    application.add_middleware(RequestIdMiddleware)
    application.add_middleware(GZipMiddleware, minimum_size=1024)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    register_exception_handlers(application)

    application.include_router(health.router)
    application.include_router(auth.router)
    application.include_router(admin.router)

    return application


app = create_app()
