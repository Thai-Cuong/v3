"""Thin router for Customer Settings, Diagnostics, Storage Cleanup, and Test Webhook."""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session, with_tenant_tx
from app.core.deps import get_current_customer
from app.models.auth import User
from app.models.publishing import ActivityEvent
from app.schemas.system import (
    CleanupStorageResponse,
    SettingsPatchRequest,
    SettingsResponse,
    SettingsSchemaResponse,
    SystemDiagnosticsResponse,
    TestWebhookRequest,
    TestWebhookResponse,
)
from app.services.infra.activity_log import emit_event_logged
from app.services.settings import (
    ACTIVE_SETTINGS_SCHEMA,
    CONCURRENCY_SETTING_KEYS,
    SETTINGS_SCHEMA_INDEX,
    SETTINGS_SECTIONS,
    default_settings_values,
    push_concurrency_to_desktops,
    push_gc_policy_to_desktops,
    settings_service,
    validate_settings_patch,
)
from app.services.system.diagnostics_service import (
    build_system_diagnostics,
    run_cleanup_storage,
    run_test_webhook,
)

router = APIRouter(prefix="/api/v3", tags=["system"])


async def _load_user_settings(session: AsyncSession, user: User) -> SettingsResponse:
    revision, values = await settings_service.load_visible_settings(
        session,
        user.id,
        defaults=default_settings_values(),
    )
    return SettingsResponse(revision=revision, values=values)


@router.get("/settings/schema", response_model=SettingsSchemaResponse)
async def get_settings_schema(
    current_user: User = Depends(get_current_customer),
) -> SettingsSchemaResponse:
    _ = current_user
    return SettingsSchemaResponse(
        total=len(ACTIVE_SETTINGS_SCHEMA),
        sections=list(SETTINGS_SECTIONS),
        items=list(ACTIVE_SETTINGS_SCHEMA),
    )


@router.get("/settings", response_model=SettingsResponse)
async def get_user_settings(
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> SettingsResponse:
    return await _load_user_settings(session, current_user)


@router.patch("/settings", response_model=SettingsResponse)
async def patch_user_settings(
    request: Request,
    payload: SettingsPatchRequest,
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> SettingsResponse:
    """Validate and atomically update tenant settings with optimistic revision locking; side-effects after commit."""
    patch = payload.changes if payload.changes else payload.values
    if patch:
        await validate_settings_patch(patch)

    now = datetime.now(UTC)
    async with with_tenant_tx(session, current_user.id):
        await settings_service.save_visible_settings_tx(
            session,
            current_user.id,
            patch=patch or {},
            base_revision=payload.base_revision,
            now=now,
        )
        if patch:
            changed_labels = [
                SETTINGS_SCHEMA_INDEX[k].label if k in SETTINGS_SCHEMA_INDEX else k
                for k in list(patch.keys())[:4]
            ]
            suffix = f" (+{len(patch) - 4} mục khác)" if len(patch) > 4 else ""
            session.add(
                ActivityEvent(
                    user_id=current_user.id,
                    level="INFO",
                    area="system",
                    action_status="SETTINGS_SAVED",
                    message=f"Đã lưu {len(patch)} mục cài đặt: {', '.join(changed_labels)}{suffix}",
                    created_at=now,
                )
            )

    if session.in_transaction():
        await session.commit()

    # Side-effects strictly AFTER commit() (Unit of Work Rule)
    if patch:
        await emit_event_logged(
            current_user.id,
            area="system",
            level="INFO",
            action_status="SETTINGS_SAVED",
            realtime=getattr(request.app.state, "realtime_hub", None),
        )

    tunnel_hub = getattr(request.app.state, "tunnel_hub", None)
    if patch and tunnel_hub is not None:
        if any(k in CONCURRENCY_SETTING_KEYS for k in patch):
            with contextlib.suppress(Exception):
                await push_concurrency_to_desktops(session, current_user.id, tunnel_hub)
        if "storage.retention_days" in patch:
            with contextlib.suppress(Exception):
                await push_gc_policy_to_desktops(
                    session,
                    current_user.id,
                    tunnel_hub,
                    retention_days=int(patch["storage.retention_days"]),
                )

    return await _load_user_settings(session, current_user)


@router.get("/system/diagnostics", response_model=SystemDiagnosticsResponse)
async def get_system_diagnostics(
    request: Request,
    refresh: bool = Query(default=False),
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> SystemDiagnosticsResponse:
    return await build_system_diagnostics(
        current_user,
        session,
        refresh=refresh,
        tunnel_hub=getattr(request.app.state, "tunnel_hub", None),
    )


@router.post("/system/cleanup-storage", response_model=CleanupStorageResponse)
async def cleanup_storage(
    request: Request,
    retention_days: int | None = Query(default=None, ge=0, le=365),
    target_machine_id: str | None = Query(default=None, max_length=128),
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> CleanupStorageResponse:
    return await run_cleanup_storage(
        current_user,
        session,
        retention_days=retention_days,
        target_machine_id=target_machine_id,
        tunnel_hub=getattr(request.app.state, "tunnel_hub", None),
        realtime_hub=getattr(request.app.state, "realtime_hub", None),
    )


@router.post("/system/test-webhook", response_model=TestWebhookResponse)
async def test_webhook(
    request: Request,
    payload: TestWebhookRequest | None = None,
    current_user: User = Depends(get_current_customer),
    session: AsyncSession = Depends(get_db_session),
) -> TestWebhookResponse:
    return await run_test_webhook(
        current_user,
        session,
        payload=payload,
        realtime_hub=getattr(request.app.state, "realtime_hub", None),
    )
