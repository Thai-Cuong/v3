"""Studio MixPreset CRUD, default seeding, and serialization."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.models.auth import User
from app.models.studio import MixPreset
from app.models.tiktok import TiktokVideo
from app.schemas.studio import (
    CreateMixPresetRequest,
    DeleteMixPresetResponse,
    MixPresetItem,
    MixPresetListResponse,
    StudioMixStatus,
    UpdateMixPresetRequest,
)
from app.services.infra.activity_log import log_activity
from app.services.studio.mix_options import DEFAULT_MIX_PRESETS

DEFAULT_ANDROID_CLEAN_PRESETS = DEFAULT_MIX_PRESETS


def parse_studio_uuid(raw: str, label: str = "id") -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message=f"Giá trị {label} không hợp lệ.",
            details={"field": label, "value": raw},
        ) from exc


def compute_studio_mix_status(v: TiktokVideo) -> StudioMixStatus:
    if v.local_status == "REMOTE" or not v.asset_id:
        return "NOT_DOWNLOADED"
    if v.mix_status == "FAILED":
        return "FAILED"
    if v.local_status == "MIXED" or v.mix_status == "MIXED":
        return "MIXED"
    return "UNMIXED"


def serialize_preset(p: MixPreset) -> MixPresetItem:
    return MixPresetItem(
        id=str(p.id),
        name=p.name,
        description=p.description,
        params=p.params_json if isinstance(p.params_json, dict) else {},
        is_default=bool(p.is_default),
        created_at=p.created_at,
        updated_at=p.updated_at,
    )


async def ensure_default_presets(session: AsyncSession, user_id: uuid.UUID) -> list[MixPreset]:
    existing = list(
        (
            await session.execute(
                select(MixPreset)
                .where(MixPreset.user_id == user_id)
                .order_by(MixPreset.is_default.desc(), MixPreset.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    if existing:
        return existing

    now = datetime.now(UTC)
    created: list[MixPreset] = []
    for item in DEFAULT_ANDROID_CLEAN_PRESETS:
        p = MixPreset(
            user_id=user_id,
            name=item["name"],
            description=item["description"],
            params_json=item["params"],
            is_default=bool(item["is_default"]),
            created_at=now,
            updated_at=now,
        )
        session.add(p)
        created.append(p)
    await session.flush()
    return created


async def list_customer_presets(session: AsyncSession, user: User) -> MixPresetListResponse:
    async with with_tenant_tx(session, user.id):
        presets = await ensure_default_presets(session, user.id)
    await session.commit()
    items = [serialize_preset(p) for p in presets]
    return MixPresetListResponse(items=items, total=len(items))


async def reset_customer_default_presets(session: AsyncSession, user: User) -> MixPresetListResponse:
    now = datetime.now(UTC)
    async with with_tenant_tx(session, user.id):
        for item in DEFAULT_ANDROID_CLEAN_PRESETS:
            stmt = (
                pg_insert(MixPreset)
                .values(
                    user_id=user.id,
                    name=item["name"],
                    description=item["description"],
                    params_json=item["params"],
                    is_default=bool(item["is_default"]),
                    created_at=now,
                    updated_at=now,
                )
                .on_conflict_do_update(
                    index_elements=["user_id", "name"],
                    set_={
                        "description": item["description"],
                        "params_json": item["params"],
                        "is_default": bool(item["is_default"]),
                        "updated_at": now,
                    },
                )
            )
            await session.execute(stmt)
        presets = list(
            (
                await session.execute(
                    select(MixPreset)
                    .where(MixPreset.user_id == user.id)
                    .order_by(MixPreset.is_default.desc(), MixPreset.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
    await session.commit()
    await log_activity(
        user.id,
        area="mix",
        level="INFO",
        action_status="UPDATED",
        message="Đã khôi phục bộ Mẫu Mix mặc định.",
    )
    items = [serialize_preset(p) for p in presets]
    return MixPresetListResponse(items=items, total=len(items))


async def create_customer_preset(
    session: AsyncSession,
    user: User,
    body: CreateMixPresetRequest,
) -> MixPresetItem:
    clean_name = body.name.strip()
    async with with_tenant_tx(session, user.id):
        dup = (
            await session.execute(
                select(MixPreset).where(
                    MixPreset.user_id == user.id,
                    func.lower(MixPreset.name) == clean_name.lower(),
                )
            )
        ).scalar_one_or_none()
        if dup is not None:
            raise AppError(
                status_code=409,
                code=ErrorCode.CONFLICT,
                message=f"Preset '{clean_name}' đã tồn tại.",
            )
        if body.is_default:
            other_defaults = (
                await session.execute(
                    select(MixPreset).where(MixPreset.user_id == user.id, MixPreset.is_default.is_(True))
                )
            ).scalars().all()
            for other in other_defaults:
                other.is_default = False
        p = MixPreset(
            user_id=user.id,
            name=clean_name,
            description=body.description.strip(),
            params_json=body.params,
            is_default=body.is_default,
        )
        session.add(p)
        await session.flush()
        await session.refresh(p)
    await session.commit()
    await log_activity(
        user.id,
        area="mix",
        level="SUCCESS",
        action_status="CREATED",
        message=f"Đã tạo Mẫu Mix mới: {p.name}.",
    )
    return serialize_preset(p)


async def update_customer_preset(
    session: AsyncSession,
    user: User,
    preset_id: str,
    body: UpdateMixPresetRequest,
) -> MixPresetItem:
    pid = parse_studio_uuid(preset_id, "preset_id")
    async with with_tenant_tx(session, user.id):
        p = (
            await session.execute(
                select(MixPreset).where(MixPreset.id == pid, MixPreset.user_id == user.id)
            )
        ).scalar_one_or_none()
        if p is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy preset mix.")
        if body.name is not None:
            clean_name = body.name.strip()
            dup = (
                await session.execute(
                    select(MixPreset).where(
                        MixPreset.user_id == user.id,
                        MixPreset.id != pid,
                        func.lower(MixPreset.name) == clean_name.lower(),
                    )
                )
            ).scalar_one_or_none()
            if dup is not None:
                raise AppError(
                    status_code=409,
                    code=ErrorCode.CONFLICT,
                    message=f"Preset '{clean_name}' đã tồn tại.",
                )
            p.name = clean_name
        if body.description is not None:
            p.description = body.description.strip()
        if body.params is not None:
            p.params_json = body.params
        if body.is_default is not None:
            if body.is_default:
                other_defaults = (
                    await session.execute(
                        select(MixPreset).where(
                            MixPreset.user_id == user.id,
                            MixPreset.id != pid,
                            MixPreset.is_default.is_(True),
                        )
                    )
                ).scalars().all()
                for other in other_defaults:
                    other.is_default = False
            p.is_default = body.is_default
        p.updated_at = datetime.now(UTC)
        await session.flush()
        await session.refresh(p)
    await session.commit()
    await log_activity(
        user.id,
        area="mix",
        level="INFO",
        action_status="UPDATED",
        message=f"Đã cập nhật Mẫu Mix: {p.name}.",
    )
    return serialize_preset(p)


async def delete_customer_preset(
    session: AsyncSession,
    user: User,
    preset_id: str,
) -> DeleteMixPresetResponse:
    pid = parse_studio_uuid(preset_id, "preset_id")
    async with with_tenant_tx(session, user.id):
        p = (
            await session.execute(
                select(MixPreset).where(MixPreset.id == pid, MixPreset.user_id == user.id)
            )
        ).scalar_one_or_none()
        if p is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy preset mix.")
        preset_del_name = p.name
        await session.delete(p)
        await session.flush()
    await session.commit()
    await log_activity(
        user.id,
        area="mix",
        level="INFO",
        action_status="DELETED",
        message=f"Đã xóa Mẫu Mix: {preset_del_name}.",
    )
    return DeleteMixPresetResponse(deleted=True, preset_id=str(pid))
