"""Shopee account creation, bulk-import, SPC_U 409 lock, 76B device profile claim, and update service."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import EffectivePlan, quota_guard
from app.core.security import encrypt_secret, mask_email
from app.models.auth import User
from app.models.shopee import (
    PrewarmedProfile,
    ShopeeAccount,
    ShopeeDeviceProfile,
    ShopeeUidRegistry,
)
from app.schemas.accounts import (
    AccountPerfRange,
    BulkImportAccountResultItem,
    BulkImportAccountsRequest,
    BulkImportAccountsResponse,
    CreateAccountRequest,
    ShopeeAccountRow,
    UpdateAccountRequest,
)
from app.services.infra.activity_log import log_activity, log_activity_batch
from app.services.infra.egress_client import validate_proxy_url
from app.services.infra.task_tracker import track_task
from app.services.shopee.account_serializer import (
    derive_signer_seed_id,
    get_owned_account,
    load_user_account_defaults,
    parse_account_uuid,
    serialize_account_row,
)
from app.services.shopee.cookie_parser import parse_shopee_cookie
from app.services.shopee.gateway_profile import resolve_default_signer_client
from app.services.shopee.gateway_timeline import ShopeeGateway


async def create_single_account(
    session: AsyncSession,
    user: User,
    payload: CreateAccountRequest,
    effective_plan: EffectivePlan,
    gateway: ShopeeGateway,
) -> tuple[ShopeeAccount, int | None, AccountPerfRange]:
    parsed = parse_shopee_cookie(payload.cookie)
    if not parsed.valid_syntax or not parsed.spc_u:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message="Cookie không hợp lệ hoặc thiếu trường SPC_U.",
            details={"warnings": parsed.warnings},
        )

    validated_proxy: str | None = None
    if payload.egress_mode == "proxy":
        if not payload.proxy_url or not payload.proxy_url.strip():
            raise AppError(
                status_code=422,
                code=ErrorCode.VALIDATION_ERROR,
                message="Vui lòng nhập Proxy hợp lệ.",
            )
        validated_proxy = await asyncio.to_thread(validate_proxy_url, payload.proxy_url)

    spc_u = parsed.spc_u
    now = datetime.now(UTC)

    async with with_tenant_tx(session, user.id):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('plan_cap:shopee_account:' || :uid, 0))"),
            {"uid": str(user.id)},
        )
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('spc_u:' || :spc_u, 0))"),
            {"spc_u": spc_u},
        )

        if effective_plan.hard_expired:
            raise AppError(
                status_code=403,
                code=ErrorCode.PLAN_EXPIRED,
                message="Gói dịch vụ của bạn đã hết hạn sử dụng. Vui lòng liên hệ quản trị viên để gia hạn.",
                details={"plan_code": effective_plan.plan_code, "plan_expired": True},
            )
        active_count = (
            await session.execute(
                select(func.count(ShopeeAccount.id)).where(
                    ShopeeAccount.user_id == user.id,
                    ShopeeAccount.archived_at.is_(None),
                )
            )
        ).scalar_one() or 0
        if int(active_count) >= effective_plan.max_shopee_accounts:
            raise AppError(
                status_code=429,
                code=ErrorCode.ACCOUNT_LIMIT_REACHED,
                message=(
                    f"Bạn đã đạt giới hạn {effective_plan.max_shopee_accounts} tài khoản Shopee "
                    f"của gói {effective_plan.display_name}."
                ),
                details={
                    "used": int(active_count),
                    "limit": effective_plan.max_shopee_accounts,
                    "plan_expired": effective_plan.plan_expired,
                },
            )

        existing_workspace_acc = (
            await session.execute(
                select(ShopeeAccount.id).where(
                    ShopeeAccount.user_id == user.id,
                    ShopeeAccount.spc_u == spc_u,
                    ShopeeAccount.archived_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if existing_workspace_acc is not None:
            raise AppError(
                status_code=409,
                code=ErrorCode.SHOPEE_UID_DUPLICATE_IN_WORKSPACE,
                message=f"Tài khoản Shopee (UID {spc_u}) đã có trong danh sách của bạn.",
                details={"spc_u": spc_u, "existing_account_id": str(existing_workspace_acc)},
            )

        acc_name = payload.name.strip() or f"Shopee {spc_u}"
        dup_name_acc = (
            await session.execute(
                select(ShopeeAccount.id).where(
                    ShopeeAccount.user_id == user.id,
                    ShopeeAccount.name == acc_name,
                    ShopeeAccount.archived_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if dup_name_acc is not None:
            raise AppError(
                status_code=409,
                code=ErrorCode.CONFLICT,
                message=f"Tên tài khoản '{acc_name}' đã có trong danh sách của bạn.",
                details={"name": acc_name},
            )

        reg = (
            await session.execute(
                select(ShopeeUidRegistry).where(ShopeeUidRegistry.spc_u == spc_u).with_for_update()
            )
        ).scalar_one_or_none()

        profile_name = ""
        hw_model = ""
        android_id = ""

        if reg is not None:
            if reg.owner_user_id == user.id:
                raise AppError(
                    status_code=409,
                    code=ErrorCode.SHOPEE_UID_DUPLICATE_IN_WORKSPACE,
                    message=f"Tài khoản Shopee (UID {spc_u}) đã có trong danh sách của bạn.",
                    details={"spc_u": spc_u},
                )
            if reg.owner_user_id is not None and reg.owner_user_id != user.id:
                owner_email = (
                    await session.execute(select(User.email).where(User.id == reg.owner_user_id))
                ).scalar_one_or_none() or ""
                masked = mask_email(owner_email) if owner_email else "***"
                raise AppError(
                    status_code=409,
                    code=ErrorCode.SHOPEE_UID_ALREADY_BOUND,
                    message=f"Tài khoản Shopee (UID {spc_u}) đã được liên kết với email {masked}.",
                    details={"spc_u": spc_u, "owner_email_masked": masked},
                )
            if (
                reg.cooldown_until is not None
                and reg.cooldown_until > now
                and reg.last_owner_user_id != user.id
            ):
                raise AppError(
                    status_code=409,
                    code=ErrorCode.SHOPEE_UID_COOLDOWN,
                    message=(
                        f"Tài khoản Shopee (UID {spc_u}) vừa bị gỡ khỏi tài khoản khác và đang trong "
                        "thời gian chờ 24 giờ."
                    ),
                    details={"spc_u": spc_u, "cooldown_until": reg.cooldown_until.isoformat()},
                )

            profile_name = reg.device_profile_name
            hw_model = reg.hw_model
            pw_existing = await session.get(PrewarmedProfile, profile_name)
            if pw_existing is not None:
                android_id = pw_existing.android_id
                if not hw_model:
                    hw_model = pw_existing.hw_model
            reg.owner_user_id = user.id
            reg.last_owner_user_id = user.id
            reg.bound_at = now
            reg.unbound_at = None
            reg.cooldown_until = None
            reg.updated_at = now
        else:
            pw = (
                await session.execute(
                    select(PrewarmedProfile)
                    .where(PrewarmedProfile.status == "READY")
                    .order_by(PrewarmedProfile.created_at.asc())
                    .limit(1)
                    .with_for_update(skip_locked=True)
                )
            ).scalar_one_or_none()

            if pw is not None:
                pw.status = "ASSIGNED"
                pw.assigned_spc_u = spc_u
                pw.assigned_at = now
                profile_name = pw.profile_name
                hw_model = pw.hw_model
                android_id = pw.android_id
            else:
                signer = gateway._get_signer() or resolve_default_signer_client()
                if signer is None:
                    raise AppError(
                        status_code=503,
                        code=ErrorCode.INTERNAL_ERROR,
                        message="Kho Device Profile tạo sẵn tạm hết và Signer Pool không khả dụng.",
                    )
                gen_name = f"pw_live_{uuid.uuid4().hex[:12]}"
                seed_int = derive_signer_seed_id(spc_u)
                try:
                    prov = await signer.provision_profile(
                        profile_name=gen_name,
                        seed_id=seed_int,
                        hw_key="auto",
                        spc_f=parsed.spc_f,
                    )
                except AppError:
                    raise
                except Exception as exc:
                    raise AppError(
                        status_code=503,
                        code=ErrorCode.INTERNAL_ERROR,
                        message=f"Không thể khởi tạo Device Profile 76B từ Signer Pool: {exc}",
                    ) from exc

                if not isinstance(prov, dict) or not prov.get("ok") or int(prov.get("b1_len") or 0) != 76:
                    raise AppError(
                        status_code=503,
                        code=ErrorCode.INTERNAL_ERROR,
                        message="Không thể khởi tạo Device Profile 76B từ Signer Pool.",
                    )
                profile_name = str(prov.get("profile_name") or gen_name)
                hw_model = str(prov.get("device_model") or "SM-S918B")
                android_id = str(prov.get("android_id") or "")
                session.add(
                    PrewarmedProfile(
                        profile_name=profile_name,
                        hw_key="auto",
                        hw_model=hw_model,
                        android_id=android_id,
                        b1_len=76,
                        status="ASSIGNED",
                        assigned_spc_u=spc_u,
                        assigned_at=now,
                    )
                )

            session.add(
                ShopeeUidRegistry(
                    spc_u=spc_u,
                    owner_user_id=user.id,
                    last_owner_user_id=user.id,
                    device_profile_name=profile_name,
                    hw_model=hw_model,
                    bound_at=now,
                    unbound_at=None,
                    cooldown_until=None,
                    updated_at=now,
                )
            )

        existing_dp = (
            await session.execute(
                select(ShopeeDeviceProfile).where(
                    ShopeeDeviceProfile.user_id == user.id,
                    ShopeeDeviceProfile.profile_name == profile_name,
                )
            )
        ).scalar_one_or_none()
        if existing_dp is None:
            session.add(
                ShopeeDeviceProfile(
                    user_id=user.id,
                    profile_name=profile_name,
                    spc_u=spc_u,
                    hw_model=hw_model,
                    android_id=android_id,
                    properties_json={},
                    b1_len=76,
                )
            )
        else:
            existing_dp.spc_u = spc_u
            if hw_model:
                existing_dp.hw_model = hw_model
            if android_id:
                existing_dp.android_id = android_id

        acc = ShopeeAccount(
            user_id=user.id,
            name=acc_name,
            spc_u=spc_u,
            cookie_raw_enc=encrypt_secret(parsed.raw),
            cookie_whitelist_enc=encrypt_secret(parsed.whitelist or parsed.raw),
            cookie_preview=parsed.preview,
            cookie_keys_json=parsed.keys,
            has_spc_st=parsed.has_spc_st,
            cookie_status="UNVERIFIED" if parsed.has_spc_st else "NO_SPC_ST",
            cookie_error="" if parsed.has_spc_st else "Thiếu SPC_ST",
            egress_mode=payload.egress_mode,
            proxy_url_enc=encrypt_secret(validated_proxy) if validated_proxy else None,
            proxy_meta_json={"proxy_status": "DIRECT" if payload.egress_mode == "pc_tunnel" else "UNCHECKED"},
            device_profile_name=profile_name,
            device_model=hw_model,
            device_android_id=android_id,
            daily_quota=payload.daily_quota,
            perf_range=payload.perf_range,
            no_cart_policy=payload.no_cart_policy,
            enabled=payload.enabled,
            requires_approval=payload.requires_approval,
            min_interval_sec=payload.min_interval_sec,
            notes=payload.notes.strip(),
        )
        session.add(acc)
        await session.flush()
        def_quota, def_range = await load_user_account_defaults(session, user.id)

    await session.commit()
    return acc, def_quota, def_range


async def create_customer_account(
    payload: CreateAccountRequest,
    current_user: User,
    session: AsyncSession,
    gateway: ShopeeGateway,
) -> ShopeeAccountRow:
    uid = current_user.id
    effective = await quota_guard.resolve_effective_plan(session, current_user)
    try:
        acc, def_quota, def_range = await create_single_account(session, current_user, payload, effective, gateway)
    except AppError as exc:
        await log_activity(
            uid,
            area="account",
            level="ERROR",
            action_status="FAILED",
            message=f"Thêm tài khoản Shopee thất bại: {exc.message}",
            account_name=payload.name.strip() if payload.name else "",
            response_code=exc.status_code,
        )
        raise
    await log_activity(
        uid,
        area="account",
        level="SUCCESS",
        action_status="CREATED",
        message=f"Đã thêm tài khoản Shopee '{acc.name}' (UID {acc.spc_u}).",
        account_name=acc.name,
    )
    return serialize_account_row(
        acc,
        effective_plan=effective,
        user_default_daily_quota=def_quota,
        user_default_perf_range=def_range,
    )


async def bulk_import_customer_accounts(
    payload: BulkImportAccountsRequest,
    current_user: User,
    session: AsyncSession,
    gateway: ShopeeGateway,
) -> BulkImportAccountsResponse:
    uid = current_user.id
    effective = await quota_guard.resolve_effective_plan(session, current_user)
    results: list[BulkImportAccountResultItem] = []
    import_errors: list[dict[str, Any]] = []
    created = 0
    failed = 0
    total_items = len(payload.items)
    task_id = f"acc_import_{uuid.uuid4().hex[:8]}"
    async with track_task(
        uid,
        task_id=task_id,
        kind="account",
        label=f"Nhập hàng loạt {total_items} tài khoản Shopee",
        detail=f"Đang xử lý 0/{total_items} tài khoản...",
        initial_progress=5,
        timeout_sec=600,
        enabled=total_items > 1,
    ) as imp_task:
        for idx, item in enumerate(payload.items):
            parsed = parse_shopee_cookie(item.cookie)
            try:
                acc, _, _ = await create_single_account(session, current_user, item, effective, gateway)
                created += 1
                results.append(
                    BulkImportAccountResultItem(index=idx, spc_u=acc.spc_u, ok=True, account_id=str(acc.id))
                )
            except AppError as exc:
                failed += 1
                results.append(
                    BulkImportAccountResultItem(
                        index=idx,
                        spc_u=parsed.spc_u,
                        ok=False,
                        error_code=exc.code,
                        error_message=exc.message,
                    )
                )
                import_errors.append(
                    {
                        "action_status": "FAILED",
                        "message": f"Nhập tài khoản Shopee #{idx + 1} (UID {parsed.spc_u or '?'}) thất bại: {exc.message}",
                        "account_name": (item.name or "").strip(),
                        "response_code": exc.status_code,
                    }
                )
            if total_items > 1 and idx + 1 < total_items:
                pct = max(10, min(95, int(((idx + 1) / total_items) * 100)))
                await imp_task.update(
                    progress=pct,
                    detail=f"Đang xử lý {idx + 1}/{total_items} tài khoản ({created} thành công, {failed} lỗi)...",
                )
        summary_msg = f"Nhập hàng loạt {total_items} tài khoản Shopee: {created} thành công, {failed} lỗi."
        if created == 0 and failed > 0:
            await imp_task.fail(summary_msg)
        else:
            await imp_task.complete(summary_msg)
    if total_items > 0:
        lvl = "SUCCESS" if failed == 0 else ("ERROR" if created == 0 else "WARNING")
        await log_activity_batch(
            uid,
            area="account",
            summary_level=lvl,
            summary_action_status="IMPORTED" if created > 0 else "FAILED",
            summary_message=summary_msg,
            item_errors=import_errors,
        )
    return BulkImportAccountsResponse(created_count=created, failed_count=failed, results=results)


async def update_customer_account(
    account_id: str,
    payload: UpdateAccountRequest,
    current_user: User,
    session: AsyncSession,
) -> ShopeeAccountRow:
    acc_uuid = parse_account_uuid(account_id)
    effective = await quota_guard.resolve_effective_plan(session, current_user)

    validated_proxy: str | None = None
    preserve_existing_proxy = False
    if payload.proxy_url is not None and payload.proxy_url.strip():
        if "***:***" in payload.proxy_url:
            preserve_existing_proxy = True
        else:
            validated_proxy = await asyncio.to_thread(validate_proxy_url, payload.proxy_url)

    async with with_tenant_tx(session, current_user.id):
        acc = await get_owned_account(session, current_user.id, acc_uuid)

        if payload.cookie is not None:
            parsed = parse_shopee_cookie(payload.cookie)
            if not parsed.valid_syntax or not parsed.spc_u:
                raise AppError(
                    status_code=422,
                    code=ErrorCode.VALIDATION_ERROR,
                    message="Cookie mới không hợp lệ hoặc thiếu SPC_U.",
                )
            if parsed.spc_u != acc.spc_u:
                raise AppError(
                    status_code=409,
                    code=ErrorCode.SHOPEE_UID_MISMATCH,
                    message=(
                        f"Không được phép thay Cookie của UID khác ({parsed.spc_u}) "
                        f"vào tài khoản Shopee hiện có (UID {acc.spc_u})."
                    ),
                    details={"expected_spc_u": acc.spc_u, "provided_spc_u": parsed.spc_u},
                )
            acc.cookie_raw_enc = encrypt_secret(parsed.raw)
            acc.cookie_whitelist_enc = encrypt_secret(parsed.whitelist or parsed.raw)
            acc.cookie_preview = parsed.preview
            acc.cookie_keys_json = parsed.keys
            acc.has_spc_st = parsed.has_spc_st
            acc.cookie_status = "UNVERIFIED" if parsed.has_spc_st else "NO_SPC_ST"
            acc.cookie_error = "" if parsed.has_spc_st else "Thiếu SPC_ST"

        if payload.name is not None:
            new_name = payload.name.strip()
            dup_name_id = (
                await session.execute(
                    select(ShopeeAccount.id).where(
                        ShopeeAccount.user_id == current_user.id,
                        ShopeeAccount.name == new_name,
                        ShopeeAccount.id != acc.id,
                        ShopeeAccount.archived_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            if dup_name_id is not None:
                raise AppError(
                    status_code=409,
                    code=ErrorCode.CONFLICT,
                    message=f"Tên tài khoản '{new_name}' đã có trong danh sách của bạn.",
                    details={"name": new_name},
                )
            acc.name = new_name
        if payload.egress_mode is not None:
            prev_mode = acc.egress_mode
            acc.egress_mode = payload.egress_mode
            if payload.egress_mode == "pc_tunnel":
                if prev_mode != "pc_tunnel":
                    acc.proxy_meta_json = {"proxy_status": "DIRECT"}
                else:
                    acc.proxy_meta_json = {**(acc.proxy_meta_json or {}), "proxy_status": "DIRECT"}
        if payload.proxy_url is not None and not preserve_existing_proxy:
            if validated_proxy:
                acc.proxy_url_enc = encrypt_secret(validated_proxy)
                acc.proxy_meta_json = {"proxy_status": "UNCHECKED"}
            else:
                acc.proxy_url_enc = None
                if acc.egress_mode == "pc_tunnel":
                    acc.proxy_meta_json = {"proxy_status": "DIRECT"}
        if acc.egress_mode == "proxy" and not acc.proxy_url_enc:
            raise AppError(
                status_code=422,
                code=ErrorCode.VALIDATION_ERROR,
                message="Vui lòng nhập Proxy hợp lệ.",
            )
        if payload.notes is not None:
            acc.notes = payload.notes.strip()
        if payload.clear_daily_quota:
            acc.daily_quota = None
        elif payload.daily_quota is not None:
            acc.daily_quota = payload.daily_quota
        if payload.clear_perf_range:
            acc.perf_range = None
        elif payload.perf_range is not None:
            acc.perf_range = payload.perf_range
        if payload.no_cart_policy is not None:
            acc.no_cart_policy = payload.no_cart_policy
        if payload.enabled is not None:
            acc.enabled = payload.enabled
        if payload.requires_approval is not None:
            acc.requires_approval = payload.requires_approval
        if payload.min_interval_sec is not None:
            acc.min_interval_sec = payload.min_interval_sec

        acc.updated_at = datetime.now(UTC)
        await session.flush()
        def_quota, def_range = await load_user_account_defaults(session, current_user.id)

    await session.commit()
    changed_notes: list[str] = []
    if payload.cookie:
        changed_notes.append("cập nhật Cookie")
    if payload.proxy_url is not None or payload.egress_mode is not None:
        changed_notes.append("đổi cấu hình Proxy/IP")
    if payload.enabled is not None:
        changed_notes.append("bật tài khoản" if payload.enabled else "tắt tài khoản")
    note_suffix = f" ({', '.join(changed_notes)})" if changed_notes else ""
    await log_activity(
        current_user.id,
        area="account",
        level="INFO",
        action_status="UPDATED",
        message=f"Đã cập nhật tài khoản Shopee '{acc.name}'{note_suffix}.",
        account_name=acc.name,
    )
    return serialize_account_row(
        acc,
        effective_plan=effective,
        user_default_daily_quota=def_quota,
        user_default_perf_range=def_range,
    )
