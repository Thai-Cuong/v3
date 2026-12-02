"""FastAPI application entrypoint for Shopee Video Studio V3 with zero-conflict dynamic router & hub wiring."""

from __future__ import annotations

import importlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import ModuleType

from fastapi import APIRouter, FastAPI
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
from app.routers import admin, auth, health, system

logger = logging.getLogger(__name__)

OPTIONAL_ROUTER_MODULES: tuple[str, ...] = (
    "app.routers.desktop",
    "app.routers.ws",
    "app.routers.internal",
    "app.routers.accounts",
    "app.routers.channels",
    "app.routers.library",
    "app.routers.matching",
    "app.routers.studio",
    "app.routers.publishing",
)

OPTIONAL_HUB_FACTORIES: tuple[tuple[str, str, str], ...] = (
    ("app.services.tunnel_hub", "get_tunnel_hub", "tunnel_hub"),
    ("app.services.realtime_hub", "get_realtime_hub", "realtime_hub"),
    ("app.services.auto_prepare", "get_auto_prepare_manager", "auto_prepare_manager"),
)


def _try_import_optional_module(module_path: str) -> ModuleType | None:
    """Import an optional wave module, ignoring ONLY ModuleNotFoundError for that unmerged module itself."""
    try:
        return importlib.import_module(module_path)
    except ModuleNotFoundError as exc:
        missing = exc.name or ""
        if missing == module_path or module_path.startswith(f"{missing}."):
            logger.debug("Optional module %s not present on this branch yet; skipping.", module_path)
            return None
        raise


def _attach_optional_hubs(application: FastAPI) -> None:
    """Attach optional runtime hub singletons onto `app.state` whenever their service modules exist."""
    for module_path, factory_name, state_attr in OPTIONAL_HUB_FACTORIES:
        existing = getattr(application.state, state_attr, None)
        if existing is not None:
            continue
        mod = _try_import_optional_module(module_path)
        if mod is None:
            setattr(application.state, state_attr, None)
            continue
        factory = getattr(mod, factory_name, None)
        if callable(factory):
            setattr(application.state, state_attr, factory())
            logger.info("Attached optional singleton app.state.%s from %s.%s", state_attr, module_path, factory_name)
        else:
            setattr(application.state, state_attr, None)


def _mount_optional_routers(application: FastAPI) -> list[str]:
    """Mount optional domain/tunnel routers automatically when their modules exist on the integration branch."""
    mounted: list[str] = []
    for module_path in OPTIONAL_ROUTER_MODULES:
        mod = _try_import_optional_module(module_path)
        if mod is None:
            continue
        candidate = getattr(mod, "router", None)
        if isinstance(candidate, APIRouter):
            application.include_router(candidate)
            mounted.append(module_path)
            logger.info("Mounted optional router from %s", module_path)
    return mounted


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    init_db(settings)
    init_redis(settings)
    _attach_optional_hubs(app)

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
        await close_redis()
        await close_db()


def create_app() -> FastAPI:
    settings = get_settings()
    application = FastAPI(
        title="Shopee Video Studio V3 API",
        version=settings.app_version,
        lifespan=lifespan,
    )

    _attach_optional_hubs(application)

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
    application.include_router(system.router)
    _mount_optional_routers(application)

    return application


app = create_app()
