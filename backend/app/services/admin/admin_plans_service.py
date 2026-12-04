"""Admin Plans CRUD service (strictly via `admin_manage_plan` SECURITY DEFINER + audit logs)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import AUDIT_TARGET_PLAN
from app.core.database import call_admin_manage_plan
from app.core.errors import AppError, ErrorCode
from app.core.quota import extract_plan_duration_days, extract_plan_extra_limits
from app.models.admin import AdminUser
from app.models.auth import Plan, User
from app.schemas.admin import (
    AdminCreatePlanRequest,
    AdminDeletePlanResponse,
    AdminPlansListResponse,
    AdminUpdatePlanRequest,
    PlanResponse,
)
from app.services.admin.admin_audit_service import record_admin_audit


def serialize_plan_response(
    plan_obj: Plan | dict[str, Any],
    *,
    users_count: int = 0,
) -> PlanResponse:
    if isinstance(plan_obj, dict):
        code = str(plan_obj["code"])
        raw_fair = plan_obj.get("fair_use_json")
        extra = extract_plan_extra_limits(code, raw_fair)
        duration_days = extract_plan_duration_days(raw_fair, column_value=plan_obj.get("duration_days"))
        return PlanResponse(
            code=code,
            display_name=str(plan_obj["display_name"]),
            max_shopee_accounts=int(plan_obj["max_shopee_accounts"]),
            daily_publish_per_account=int(plan_obj["daily_publish_per_account"]),
            daily_api_units_limit=int(plan_obj["daily_api_units_limit"]),
            max_tiktok_channels=int(plan_obj["max_tiktok_channels"]),
            max_desktop_devices=int(plan_obj["max_desktop_devices"]),
            price_vnd_monthly=int(plan_obj["price_vnd_monthly"]),
            is_active=bool(plan_obj["is_active"]),
            duration_days=duration_days,
            users_count=int(users_count),
            extra_limits_json=extra,
            fair_use_json=extra,
            max_new_channels_per_day=extra["max_new_channels_per_day"],
            tiktok_crawl_cooldown_sec=extra["tiktok_crawl_cooldown_sec"],
            tiktok_crawls_per_hour=extra["tiktok_crawls_per_hour"],
            created_at=plan_obj["created_at"],
            updated_at=plan_obj.get("updated_at"),
        )
    raw_fair = getattr(plan_obj, "fair_use_json", None)
    extra = extract_plan_extra_limits(plan_obj.code, raw_fair)
    duration_days = extract_plan_duration_days(raw_fair, column_value=getattr(plan_obj, "duration_days", None))
    return PlanResponse(
        code=plan_obj.code,
        display_name=plan_obj.display_name,
        max_shopee_accounts=int(plan_obj.max_shopee_accounts),
        daily_publish_per_account=int(plan_obj.daily_publish_per_account),
        daily_api_units_limit=int(plan_obj.daily_api_units_limit),
        max_tiktok_channels=int(plan_obj.max_tiktok_channels),
        max_desktop_devices=int(plan_obj.max_desktop_devices),
        price_vnd_monthly=int(plan_obj.price_vnd_monthly),
        is_active=bool(plan_obj.is_active),
        duration_days=duration_days,
        users_count=int(users_count),
        extra_limits_json=extra,
        fair_use_json=extra,
        max_new_channels_per_day=extra["max_new_channels_per_day"],
        tiktok_crawl_cooldown_sec=extra["tiktok_crawl_cooldown_sec"],
        tiktok_crawls_per_hour=extra["tiktok_crawls_per_hour"],
        created_at=plan_obj.created_at,
        updated_at=getattr(plan_obj, "updated_at", None),
    )


def _map_plan_db_error(exc: DBAPIError, *, code: str) -> AppError | None:
    err_msg = str(exc)
    if "admin_required" in err_msg or "super_admin_required" in err_msg:
        return AppError(
            status_code=403,
            code=ErrorCode.ADMIN_REQUIRED,
            message="Thao tác này yêu cầu quyền Super Admin hợp lệ.",
        )
    if "plan_already_exists" in err_msg:
        return AppError(
            status_code=409,
            code=ErrorCode.CONFLICT,
            message=f"Mã gói dịch vụ '{code}' đã tồn tại.",
        )
    if "cannot_delete_default_plan" in err_msg:
        return AppError(
            status_code=400,
            code=ErrorCode.BAD_REQUEST,
            message="Không thể xóa gói mặc định 'free'.",
        )
    if "invalid_plan_limits" in err_msg:
        return AppError(
            status_code=400,
            code=ErrorCode.BAD_REQUEST,
            message="Thông số giới hạn gói dịch vụ không hợp lệ.",
        )
    return None


async def list_plans(session: AsyncSession) -> AdminPlansListResponse:
    plans = (
        await session.execute(select(Plan).order_by(Plan.max_shopee_accounts.asc(), Plan.code.asc()))
    ).scalars().all()
    count_rows = (
        await session.execute(select(User.plan_code, func.count(User.id)).group_by(User.plan_code))
    ).all()
    counts_by_code = {str(code): int(cnt) for code, cnt in count_rows}
    return AdminPlansListResponse(
        items=[serialize_plan_response(p, users_count=counts_by_code.get(p.code, 0)) for p in plans]
    )


async def create_plan(
    session: AsyncSession,
    *,
    admin: AdminUser,
    payload: AdminCreatePlanRequest,
    ip: str,
) -> PlanResponse:
    clean_code = payload.code.strip().lower()
    fair_use: dict[str, Any] = {
        "max_new_channels_per_day": payload.max_new_channels_per_day,
        "tiktok_crawl_cooldown_sec": payload.tiktok_crawl_cooldown_sec,
        "tiktok_crawls_per_hour": payload.tiktok_crawls_per_hour,
    }
    try:
        created = await call_admin_manage_plan(
            session,
            admin_id=admin.id,
            op="create",
            code=clean_code,
            display_name=payload.display_name.strip(),
            max_shopee_accounts=payload.max_shopee_accounts,
            daily_publish_per_account=payload.daily_publish_per_account,
            daily_api_units_limit=payload.daily_api_units_limit,
            max_tiktok_channels=payload.max_tiktok_channels,
            max_desktop_devices=payload.max_desktop_devices,
            price_vnd_monthly=payload.price_vnd_monthly,
            is_active=payload.is_active,
            duration_days=payload.duration_days,
            fair_use_json=fair_use,
        )
        if created is None:
            raise AppError(status_code=500, code=ErrorCode.INTERNAL_ERROR, message="Không thể tạo gói dịch vụ mới.")

        record_admin_audit(
            session,
            admin_id=admin.id,
            action="plan.create",
            target_type=AUDIT_TARGET_PLAN,
            target_id=clean_code,
            after_json={
                "code": clean_code,
                "display_name": created["display_name"],
                "max_shopee_accounts": created["max_shopee_accounts"],
                "duration_days": created["duration_days"],
            },
            reason=payload.reason,
            ip_address=ip,
        )
        await session.commit()
    except DBAPIError as exc:
        await session.rollback()
        mapped = _map_plan_db_error(exc, code=clean_code)
        if mapped is not None:
            raise mapped from exc
        raise

    return serialize_plan_response(created, users_count=0)


async def update_plan(
    session: AsyncSession,
    *,
    admin: AdminUser,
    code: str,
    payload: AdminUpdatePlanRequest,
    ip: str,
) -> PlanResponse:
    clean_code = code.strip()
    existing = await session.get(Plan, clean_code)
    before_snap = (
        {
            "display_name": existing.display_name,
            "max_shopee_accounts": existing.max_shopee_accounts,
            "daily_publish_per_account": existing.daily_publish_per_account,
            "daily_api_units_limit": existing.daily_api_units_limit,
            "duration_days": existing.duration_days,
            "is_active": existing.is_active,
        }
        if existing is not None
        else None
    )

    fair_patch: dict[str, Any] = {}
    if payload.max_new_channels_per_day is not None:
        fair_patch["max_new_channels_per_day"] = payload.max_new_channels_per_day
    if payload.tiktok_crawl_cooldown_sec is not None:
        fair_patch["tiktok_crawl_cooldown_sec"] = payload.tiktok_crawl_cooldown_sec
    if payload.tiktok_crawls_per_hour is not None:
        fair_patch["tiktok_crawls_per_hour"] = payload.tiktok_crawls_per_hour

    clear_dur = bool(payload.clear_duration) or (payload.duration_days is not None and payload.duration_days == 0)
    try:
        updated = await call_admin_manage_plan(
            session,
            admin_id=admin.id,
            op="update",
            code=clean_code,
            display_name=payload.display_name,
            max_shopee_accounts=payload.max_shopee_accounts,
            daily_publish_per_account=payload.daily_publish_per_account,
            daily_api_units_limit=payload.daily_api_units_limit,
            max_tiktok_channels=payload.max_tiktok_channels,
            max_desktop_devices=payload.max_desktop_devices,
            price_vnd_monthly=payload.price_vnd_monthly,
            is_active=payload.is_active,
            duration_days=payload.duration_days if not clear_dur else None,
            clear_duration=clear_dur,
            fair_use_json=fair_patch if fair_patch else None,
        )
        if updated is None:
            await session.rollback()
            raise AppError(
                status_code=404,
                code=ErrorCode.NOT_FOUND,
                message=f"Không tìm thấy gói dịch vụ '{clean_code}'.",
            )

        record_admin_audit(
            session,
            admin_id=admin.id,
            action="plan.update",
            target_type=AUDIT_TARGET_PLAN,
            target_id=clean_code,
            before_json=before_snap,
            after_json={
                "display_name": updated["display_name"],
                "max_shopee_accounts": updated["max_shopee_accounts"],
                "daily_publish_per_account": updated["daily_publish_per_account"],
                "daily_api_units_limit": updated["daily_api_units_limit"],
                "duration_days": updated["duration_days"],
                "is_active": updated["is_active"],
            },
            reason=payload.reason,
            ip_address=ip,
        )
        await session.commit()
    except DBAPIError as exc:
        await session.rollback()
        mapped = _map_plan_db_error(exc, code=clean_code)
        if mapped is not None:
            raise mapped from exc
        raise

    users_cnt = int(
        (await session.execute(select(func.count(User.id)).where(User.plan_code == str(updated["code"])))).scalar_one()
        or 0
    )
    return serialize_plan_response(updated, users_count=users_cnt)


async def delete_plan(
    session: AsyncSession,
    *,
    admin: AdminUser,
    code: str,
    reason: str = "",
    ip: str = "",
) -> AdminDeletePlanResponse:
    clean_code = code.strip().lower()
    if clean_code == "free":
        raise AppError(
            status_code=400,
            code=ErrorCode.BAD_REQUEST,
            message="Không thể xóa gói mặc định 'free'. Bạn có thể chỉnh sửa tên và các hạn mức của gói này.",
        )

    affected_users = int(
        (await session.execute(select(func.count(User.id)).where(User.plan_code == clean_code))).scalar_one() or 0
    )

    try:
        deleted = await call_admin_manage_plan(
            session,
            admin_id=admin.id,
            op="delete",
            code=clean_code,
        )
        if deleted is None:
            await session.rollback()
            raise AppError(
                status_code=404,
                code=ErrorCode.NOT_FOUND,
                message=f"Không tìm thấy gói dịch vụ '{clean_code}'.",
            )

        record_admin_audit(
            session,
            admin_id=admin.id,
            action="plan.delete",
            target_type=AUDIT_TARGET_PLAN,
            target_id=clean_code,
            before_json={"code": clean_code, "display_name": deleted.get("display_name")},
            after_json={"reassigned_users_count": affected_users, "fallback_plan_code": "free"},
            reason=reason,
            ip_address=ip,
        )
        await session.commit()
    except DBAPIError as exc:
        await session.rollback()
        mapped = _map_plan_db_error(exc, code=clean_code)
        if mapped is not None:
            raise mapped from exc
        raise

    display_name = str(deleted.get("display_name") or clean_code)
    msg = (
        f"Đã xóa gói {display_name} và chuyển {affected_users} tài khoản sang gói Free."
        if affected_users > 0
        else f"Đã xóa gói dịch vụ {display_name}."
    )
    return AdminDeletePlanResponse(
        deleted_code=clean_code,
        reassigned_users_count=affected_users,
        fallback_plan_code="free",
        message=msg,
    )
