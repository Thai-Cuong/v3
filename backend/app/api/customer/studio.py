"""Thin Studio Video Mix & Preset Management Router (/api/v3/studio/*)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.customer.auth import get_current_user
from app.core.database import get_db_session
from app.models.auth import User
from app.schemas.studio import (
    ApplyMixBulkRequest,
    ApplyMixBulkResponse,
    CreateMixPresetRequest,
    DeleteMixPresetResponse,
    MixPresetItem,
    MixPresetListResponse,
    RenderJobResultItem,
    StudioVideoListResponse,
    TestPresetRequest,
    UpdateMixPresetRequest,
)
from app.services.infra.egress_client import TunnelHubProtocol
from app.services.infra.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.infra.tunnel_hub import get_tunnel_hub
from app.services.studio.mix_service import test_customer_mix_preset
from app.services.studio.presets import (
    create_customer_preset,
    delete_customer_preset,
    list_customer_presets,
    reset_customer_default_presets,
    update_customer_preset,
)
from app.services.studio.studio_videos_service import (
    apply_customer_mix_bulk,
    list_customer_studio_videos,
)

router = APIRouter(prefix="/api/v3/studio", tags=["studio"])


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


@router.get("/videos", response_model=StudioVideoListResponse)
async def list_studio_videos(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    mix_status: str = Query(default=""),
    search: str = Query(default=""),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> StudioVideoListResponse:
    return await list_customer_studio_videos(
        session,
        user,
        page=page,
        page_size=page_size,
        mix_status=mix_status,
        search=search,
    )


@router.get("/presets", response_model=MixPresetListResponse)
async def list_presets(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MixPresetListResponse:
    return await list_customer_presets(session, user)


@router.post("/presets/reset-defaults", response_model=MixPresetListResponse)
async def reset_default_presets(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MixPresetListResponse:
    return await reset_customer_default_presets(session, user)


@router.post("/presets", response_model=MixPresetItem, status_code=201)
async def create_preset(
    body: CreateMixPresetRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MixPresetItem:
    return await create_customer_preset(session, user, body)


@router.patch("/presets/{preset_id}", response_model=MixPresetItem)
async def update_preset(
    preset_id: str,
    body: UpdateMixPresetRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MixPresetItem:
    return await update_customer_preset(session, user, preset_id, body)


@router.delete("/presets/{preset_id}", response_model=DeleteMixPresetResponse)
async def delete_preset(
    preset_id: str,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> DeleteMixPresetResponse:
    return await delete_customer_preset(session, user, preset_id)


@router.post("/mix/apply-bulk", response_model=ApplyMixBulkResponse)
async def apply_mix_bulk(
    body: ApplyMixBulkRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    tunnel: TunnelHubProtocol = Depends(get_tunnel_dep),
    realtime: RealtimeHub = Depends(get_realtime_dep),
) -> ApplyMixBulkResponse:
    return await apply_customer_mix_bulk(session, user, body, tunnel=tunnel, realtime=realtime)


@router.post("/mix/test-preset", response_model=RenderJobResultItem)
async def test_mix_preset(
    body: TestPresetRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    tunnel: TunnelHubProtocol = Depends(get_tunnel_dep),
    realtime: RealtimeHub = Depends(get_realtime_dep),
) -> RenderJobResultItem:
    return await test_customer_mix_preset(session, user, body, tunnel=tunnel, realtime=realtime)
