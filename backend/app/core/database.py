"""Async SQLAlchemy/asyncpg engine, `with_tenant_tx` RLS helper, and 17 SECURITY DEFINER wrappers."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings, get_settings

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def init_db(settings: Settings | None = None, *, database_url: str | None = None) -> AsyncEngine:
    global _engine, _session_factory
    cfg = settings or get_settings()
    url = database_url or cfg.database_url
    _engine = create_async_engine(
        url,
        pool_size=cfg.db_pool_size,
        max_overflow=cfg.db_max_overflow,
        pool_pre_ping=True,
        future=True,
    )
    _session_factory = async_sessionmaker(
        bind=_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    return _engine


def get_engine(settings: Settings | None = None) -> AsyncEngine:
    global _engine
    if _engine is None:
        return init_db(settings)
    return _engine


def get_session_factory(settings: Settings | None = None) -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        init_db(settings)
    assert _session_factory is not None
    return _session_factory


def get_initialized_session_factory() -> async_sessionmaker[AsyncSession] | None:
    """Return the active session factory if initialized, without creating a new engine."""
    return _session_factory


async def close_db() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        _engine = None
    _session_factory = None


async def get_db_session() -> AsyncIterator[AsyncSession]:
    factory = get_session_factory()
    async with factory() as session:
        yield session


async def ping_postgres() -> bool:
    try:
        factory = get_session_factory()
        async with factory() as session:
            res = await session.execute(text("SELECT 1"))
            return res.scalar() == 1
    except Exception:
        return False


@asynccontextmanager
async def with_tenant_tx(session: AsyncSession, user_id: uuid.UUID | str) -> AsyncIterator[AsyncSession]:
    """Run tenant-scoped queries with transaction-local `app.current_user_id` for FORCE RLS."""
    uid_str = str(user_id)
    if not session.in_transaction():
        async with session.begin():
            await session.execute(
                text("SELECT set_config('app.current_user_id', :uid, true)"),
                {"uid": uid_str},
            )
            yield session
        return

    prev_res = await session.execute(text("SELECT COALESCE(current_setting('app.current_user_id', true), '')"))
    prev_uid = str(prev_res.scalar() or "")
    try:
        async with session.begin_nested():
            await session.execute(
                text("SELECT set_config('app.current_user_id', :uid, true)"),
                {"uid": uid_str},
            )
            yield session
    finally:
        if session.in_transaction():
            await session.execute(
                text("SELECT set_config('app.current_user_id', :uid, true)"),
                {"uid": prev_uid},
            )


# =============================================================================
# 17 PostgreSQL SECURITY DEFINER Function Helpers (9 Core/Worker + 8 Admin)
# =============================================================================


async def call_lookup_user_session_by_hash(
    session: AsyncSession,
    token_hash: str,
) -> tuple[uuid.UUID, uuid.UUID] | None:
    res = await session.execute(
        text("SELECT session_id, user_id FROM lookup_user_session_by_hash(:token_hash)"),
        {"token_hash": token_hash},
    )
    row = res.mappings().first()
    if row is None:
        return None
    return (uuid.UUID(str(row["session_id"])), uuid.UUID(str(row["user_id"])))


async def call_authenticate_desktop_device(
    session: AsyncSession,
    token_hash: str,
) -> dict[str, Any] | None:
    res = await session.execute(
        text("SELECT user_id, machine_id, hostname FROM authenticate_desktop_device(:token_hash)"),
        {"token_hash": token_hash},
    )
    row = res.mappings().first()
    if row is None:
        return None
    return {
        "user_id": uuid.UUID(str(row["user_id"])),
        "machine_id": str(row["machine_id"]),
        "hostname": str(row["hostname"]),
    }


async def call_get_runnable_publish_jobs(
    session: AsyncSession,
    max_rows: int = 10,
) -> list[dict[str, Any]]:
    res = await session.execute(
        text("SELECT id, user_id, attempt_count FROM get_runnable_publish_jobs(:p_limit)"),
        {"p_limit": max_rows},
    )
    return [
        {
            "id": uuid.UUID(str(row["id"])),
            "user_id": uuid.UUID(str(row["user_id"])),
            "attempt_count": int(row["attempt_count"] or 0),
        }
        for row in res.mappings().all()
    ]


async def call_recover_stale_running_publish_jobs(
    session: AsyncSession,
    stale_minutes: int = 15,
) -> int:
    res = await session.execute(
        text("SELECT recover_stale_running_publish_jobs(:p_stale_minutes)"),
        {"p_stale_minutes": stale_minutes},
    )
    return int(res.scalar() or 0)


async def call_recover_stale_background_jobs(
    session: AsyncSession,
    stale_minutes: int = 30,
) -> tuple[int, int, int]:
    res = await session.execute(
        text(
            """
            SELECT render_recovered, preparing_mix_recovered, download_recovered
            FROM recover_stale_background_jobs(:p_stale_minutes)
            """
        ),
        {"p_stale_minutes": stale_minutes},
    )
    row = res.mappings().first()
    if row is None:
        return (0, 0, 0)
    return (
        int(row["render_recovered"]),
        int(row["preparing_mix_recovered"]),
        int(row["download_recovered"]),
    )


async def call_cleanup_expired_records(session: AsyncSession) -> dict[str, int]:
    res = await session.execute(text("SELECT cleanup_expired_records()"))
    val = res.scalar()
    if isinstance(val, str):
        parsed = json.loads(val)
        return {str(k): int(v) for k, v in parsed.items()}
    if isinstance(val, dict):
        return {str(k): int(v) for k, v in val.items()}
    return {}


async def call_reset_all_desktop_devices_offline(session: AsyncSession) -> int:
    res = await session.execute(text("SELECT reset_all_desktop_devices_offline()"))
    return int(res.scalar() or 0)


async def call_get_due_publish_campaigns(
    session: AsyncSession,
    target_date: date,
) -> list[dict[str, uuid.UUID]]:
    res = await session.execute(
        text("SELECT user_id, campaign_id FROM get_due_publish_campaigns(:p_target_date)"),
        {"p_target_date": target_date},
    )
    return [
        {
            "user_id": uuid.UUID(str(row["user_id"])),
            "campaign_id": uuid.UUID(str(row["campaign_id"])),
        }
        for row in res.mappings().all()
    ]


async def call_get_users_for_disk_gc(session: AsyncSession) -> list[dict[str, Any]]:
    res = await session.execute(
        text("SELECT user_id, retention_days, protected_asset_ids FROM get_users_for_disk_gc()")
    )
    return [
        {
            "user_id": uuid.UUID(str(row["user_id"])),
            "retention_days": int(row["retention_days"]),
            "protected_asset_ids": list(row["protected_asset_ids"] or []),
        }
        for row in res.mappings().all()
    ]


async def call_admin_list_users_overview(
    session: AsyncSession,
    *,
    admin_id: uuid.UUID | None = None,
    admin_user_id: uuid.UUID | None = None,
    usage_date: date,
    search: str = "",
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    resolved_admin_id = admin_id or admin_user_id
    if resolved_admin_id is None:
        raise ValueError("admin_id is required")
    res = await session.execute(
        text(
            """
            SELECT
                id, email, name, email_verified,
                plan_code, plan_display_name, plan_expires_at,
                is_suspended, suspended_reason, created_at,
                shopee_accounts_count, tiktok_requests_used, shopee_requests_used,
                shopee_signs_used, publish_total_used, daily_api_units_limit, total_count
            FROM admin_list_users_overview(
                :p_admin_id, :p_usage_date, :p_search, :p_limit, :p_offset
            )
            """
        ),
        {
            "p_admin_id": resolved_admin_id,
            "p_usage_date": usage_date,
            "p_search": search,
            "p_limit": limit,
            "p_offset": offset,
        },
    )
    return [dict(row) for row in res.mappings().all()]


async def call_admin_get_customer_workspace(
    session: AsyncSession,
    *,
    admin_id: uuid.UUID,
    customer_id: uuid.UUID,
    usage_date: date,
) -> dict[str, Any] | None:
    res = await session.execute(
        text("SELECT admin_get_customer_workspace(:p_admin_id, :p_customer_id, :p_usage_date)"),
        {
            "p_admin_id": admin_id,
            "p_customer_id": customer_id,
            "p_usage_date": usage_date,
        },
    )
    val = res.scalar()
    if val is None:
        return None
    if isinstance(val, str):
        parsed = json.loads(val)
        return dict(parsed) if isinstance(parsed, dict) else None
    return dict(val) if isinstance(val, dict) else None


async def call_admin_list_global_shopee_accounts(
    session: AsyncSession,
    *,
    admin_id: uuid.UUID,
    search: str = "",
    status: str = "",
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    res = await session.execute(
        text(
            """
            SELECT
                id, owner_user_id, owner_email, owner_name, owner_plan_code,
                name, username, nickname, spc_u, shop_id, affiliate_id,
                cookie_status, egress_mode, device_model,
                permissions_json, perf_30d_json, last_synced_at, updated_at, total_count
            FROM admin_list_global_shopee_accounts(
                :p_admin_id, :p_search, :p_status, :p_limit, :p_offset
            )
            """
        ),
        {
            "p_admin_id": admin_id,
            "p_search": search,
            "p_status": status,
            "p_limit": limit,
            "p_offset": offset,
        },
    )
    return [dict(row) for row in res.mappings().all()]


async def call_admin_get_usage_summary(
    session: AsyncSession,
    *,
    admin_id: uuid.UUID | None = None,
    admin_user_id: uuid.UUID | None = None,
    date_from: date,
    date_to: date,
    target_user_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    resolved_admin_id = admin_id or admin_user_id
    if resolved_admin_id is None:
        raise ValueError("admin_id is required")
    res = await session.execute(
        text(
            """
            SELECT
                usage_date, user_id, email, plan_code,
                tiktok_requests_used, shopee_requests_used,
                shopee_signs_used, publish_total_used, top_actions
            FROM admin_get_usage_summary(
                :p_admin_id, :p_date_from, :p_date_to, :p_target_user_id
            )
            """
        ),
        {
            "p_admin_id": resolved_admin_id,
            "p_date_from": date_from,
            "p_date_to": date_to,
            "p_target_user_id": target_user_id,
        },
    )
    return [dict(row) for row in res.mappings().all()]


async def call_admin_manage_plan(
    session: AsyncSession,
    *,
    admin_id: uuid.UUID,
    op: str,
    code: str,
    display_name: str | None = None,
    max_shopee_accounts: int | None = None,
    daily_publish_per_account: int | None = None,
    daily_api_units_limit: int | None = None,
    max_tiktok_channels: int | None = None,
    max_desktop_devices: int | None = None,
    price_vnd_monthly: int | None = None,
    is_active: bool | None = None,
    duration_days: int | None = None,
    clear_duration: bool = False,
    fair_use_json: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    fair_str = json.dumps(fair_use_json) if fair_use_json is not None else None
    res = await session.execute(
        text(
            """
            SELECT
                code, display_name, max_shopee_accounts, daily_publish_per_account,
                daily_api_units_limit, max_tiktok_channels, max_desktop_devices,
                duration_days, price_vnd_monthly, is_active, fair_use_json,
                created_at, updated_at
            FROM admin_manage_plan(
                :p_admin_id, :p_op, :p_code, :p_display_name, :p_max_shopee_accounts,
                :p_daily_publish_per_account, :p_daily_api_units_limit,
                :p_max_tiktok_channels, :p_max_desktop_devices,
                :p_price_vnd_monthly, :p_is_active,
                :p_duration_days, :p_clear_duration,
                CAST(:p_fair_use_json AS jsonb)
            )
            """
        ),
        {
            "p_admin_id": admin_id,
            "p_op": op,
            "p_code": code,
            "p_display_name": display_name,
            "p_max_shopee_accounts": max_shopee_accounts,
            "p_daily_publish_per_account": daily_publish_per_account,
            "p_daily_api_units_limit": daily_api_units_limit,
            "p_max_tiktok_channels": max_tiktok_channels,
            "p_max_desktop_devices": max_desktop_devices,
            "p_price_vnd_monthly": price_vnd_monthly,
            "p_is_active": is_active,
            "p_duration_days": duration_days,
            "p_clear_duration": clear_duration,
            "p_fair_use_json": fair_str,
        },
    )
    row = res.mappings().first()
    return dict(row) if row is not None else None


async def call_admin_revoke_customer_sessions(
    session: AsyncSession,
    *,
    admin_id: uuid.UUID,
    customer_id: uuid.UUID,
) -> int:
    res = await session.execute(
        text("SELECT admin_revoke_customer_sessions(:p_admin_id, :p_customer_id)"),
        {"p_admin_id": admin_id, "p_customer_id": customer_id},
    )
    return int(res.scalar() or 0)


async def call_admin_release_shopee_uid(
    session: AsyncSession,
    *,
    admin_id: uuid.UUID,
    spc_u: str,
    clear_cooldown: bool = True,
) -> dict[str, Any] | None:
    res = await session.execute(
        text(
            """
            SELECT spc_u, device_profile_name, released_from_user_id, accounts_archived, jobs_cancelled
            FROM admin_release_shopee_uid(:p_admin_id, :p_spc_u, :p_clear_cooldown)
            """
        ),
        {
            "p_admin_id": admin_id,
            "p_spc_u": spc_u,
            "p_clear_cooldown": clear_cooldown,
        },
    )
    row = res.mappings().first()
    return dict(row) if row is not None else None


async def call_admin_record_customer_notice(
    session: AsyncSession,
    *,
    admin_id: uuid.UUID,
    customer_id: uuid.UUID,
    area: str,
    action_status: str,
    message: str,
    level: str = "INFO",
) -> int:
    res = await session.execute(
        text(
            """
            SELECT admin_record_customer_notice(
                :p_admin_id, :p_customer_id, :p_area, :p_action_status, :p_message, :p_level
            )
            """
        ),
        {
            "p_admin_id": admin_id,
            "p_customer_id": customer_id,
            "p_area": area,
            "p_action_status": action_status,
            "p_message": message,
            "p_level": level,
        },
    )
    return int(res.scalar() or 0)
