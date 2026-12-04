"""FastAPI application entrypoint for Shopee Video Studio V3 (explicit fail-fast imports & Admin Portal)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse

from app.api import admin as admin_api
from app.api import health, internal, ws
from app.api.customer import (
    accounts_crud,
    accounts_sync,
    auth,
    channels,
    desktop,
    library,
    matching,
    publishing,
    studio,
    system,
)
from app.cli import bootstrap_admin_if_configured
from app.core.config import get_settings
from app.core.database import (
    call_reset_all_desktop_devices_offline,
    close_db,
    get_session_factory,
    init_db,
)
from app.core.errors import AppError, ErrorCode, RequestIdMiddleware, register_exception_handlers
from app.core.logging import configure_structured_logging
from app.core.redis_client import close_redis, init_redis
from app.core.security_guard import SecurityGuardMiddleware
from app.services.infra.realtime_hub import get_realtime_hub
from app.services.infra.signer_client import close_signer_client
from app.services.infra.tunnel_hub import get_tunnel_hub
from app.services.studio.auto_prepare import get_auto_prepare_manager

logger = logging.getLogger(__name__)
_REPO_ROOT = Path(__file__).resolve().parents[2]


def _attach_runtime_hubs(application: FastAPI) -> None:
    """Attach runtime singleton hubs onto `app.state` explicitly (fail-fast)."""
    if getattr(application.state, "tunnel_hub", None) is None:
        application.state.tunnel_hub = get_tunnel_hub()
    if getattr(application.state, "realtime_hub", None) is None:
        application.state.realtime_hub = get_realtime_hub()
    if getattr(application.state, "auto_prepare_manager", None) is None:
        application.state.auto_prepare_manager = get_auto_prepare_manager()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    if not settings.is_local:
        missing_secrets: list[str] = []
        if len((settings.svs_master_key or "").strip().encode("utf-8")) < 32:
            missing_secrets.append("SVS_MASTER_KEY")
        for name, val in (
            ("JWT_SECRET", settings.jwt_secret),
            ("INTERNAL_SECRET", settings.internal_secret),
            ("SIGNER_POOL_SECRET", settings.signer_pool_secret),
        ):
            if len((val or "").strip()) < 16:
                missing_secrets.append(name)
        if missing_secrets:
            raise RuntimeError(
                f"Production startup blocked: missing or weak required secrets: {', '.join(missing_secrets)}"
            )

    init_db(settings)
    init_redis(settings)
    _attach_runtime_hubs(app)

    try:
        await bootstrap_admin_if_configured(settings)
    except Exception as exc:
        logger.warning("Startup bootstrap_admin_if_configured skipped: %s", exc)

    arq_pool = None
    try:
        from arq.connections import create_pool

        from app.workers.arq_settings import parse_arq_redis_settings

        arq_pool = await create_pool(parse_arq_redis_settings(settings=settings))
        app.state.arq_pool = arq_pool
    except Exception as exc:
        logger.warning("Startup ARQ pool initialization skipped (quick-run will fall back to scheduler tick): %s", exc)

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
        auto_prep = getattr(app.state, "auto_prepare_manager", None)
        if auto_prep is not None and callable(getattr(auto_prep, "shutdown", None)):
            await auto_prep.shutdown()
        if arq_pool is not None:
            with suppress(Exception):
                await arq_pool.aclose()
            app.state.arq_pool = None
        await close_signer_client()
        await close_redis()
        await close_db()


def create_app() -> FastAPI:
    configure_structured_logging()
    settings = get_settings()
    application = FastAPI(
        title="Shopee Video Studio V3 API",
        version=settings.app_version,
        lifespan=lifespan,
    )

    _attach_runtime_hubs(application)

    application.add_middleware(SecurityGuardMiddleware)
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

    for router_obj in (
        health.router,
        auth.router,
        admin_api.router,
        system.router,
        desktop.router,
        ws.router,
        internal.router,
        accounts_crud.router,
        accounts_sync.router,
        channels.router,
        library.router,
        matching.router,
        studio.router,
        publishing.router,
    ):
        application.include_router(router_obj)

    @application.get("/downloads/ShopeeVideo.exe", include_in_schema=False)
    async def download_desktop_companion() -> FileResponse:
        for candidate in (
            _REPO_ROOT / "downloads" / "ShopeeVideo.exe",
            _REPO_ROOT / "desktop" / "ShopeeVideo.exe",
        ):
            if await asyncio.to_thread(candidate.is_file):
                return FileResponse(
                    path=candidate,
                    filename="ShopeeVideo.exe",
                    media_type="application/octet-stream",
                )
        raise AppError(
            status_code=404,
            code=ErrorCode.NOT_FOUND,
            message="Chưa tìm thấy tệp cài đặt ShopeeVideo.exe trên máy chủ.",
        )

    return application


app = create_app()
