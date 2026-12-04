"""Stage 1 of PublishExecutor: Load publish job context under FORCE RLS and validate pre-run preconditions."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import QuotaGuard, vn_today
from app.core.security import decrypt_secret
from app.models.auth import User
from app.models.publishing import PublishJob, UserSetting
from app.models.quota import UsageDailyAccount
from app.models.shopee import ShopeeAccount
from app.models.studio import MediaAsset
from app.models.tiktok import TiktokVideo
from app.services.publishing.caption_builder import build_publish_caption
from app.services.publishing.executor.vod_crypto import (
    CONTENT_CHECK_URL,
    COVER_IMAGE_UPLOAD_URL,
    MAX_CART_PRODUCTS,
    POST_CREATE_URL,
    POST_PRECHECK_URL,
    SHOP_VOUCHERS_URL,
    TEXT_PRECHECK_URL,
    VOD_BIZ_ID,
    VOD_PREUPLOAD_URL,
    VOD_REPORTUPLOAD_URL,
    build_multipart_jpeg,
    build_post_create_payload,
    build_shopee_products_wire_list,
    decrypt_vod_token,
    get_wangsu_iv,
    parse_json_dict,
    parse_strict_int64,
    resolve_publish_url_host,
    sign_shopeeuss_s3_headers,
)
from app.services.shopee.headers import DEFAULT_DEVICE_SDK, DeviceInfo

__all__ = [
    "CONTENT_CHECK_URL",
    "COVER_IMAGE_UPLOAD_URL",
    "MAX_CART_PRODUCTS",
    "POST_CREATE_URL",
    "POST_PRECHECK_URL",
    "SHOP_VOUCHERS_URL",
    "TEXT_PRECHECK_URL",
    "VOD_BIZ_ID",
    "VOD_PREUPLOAD_URL",
    "VOD_REPORTUPLOAD_URL",
    "LoadedPublishContext",
    "PrecheckValidationOutcome",
    "build_multipart_jpeg",
    "build_post_create_payload",
    "build_shopee_products_wire_list",
    "decrypt_vod_token",
    "get_wangsu_iv",
    "load_publish_job_context",
    "parse_json_dict",
    "parse_strict_int64",
    "resolve_publish_url_host",
    "sign_shopeeuss_s3_headers",
    "validate_publish_preconditions",
]


@dataclass
class LoadedPublishContext:
    user: User
    account: ShopeeAccount
    prev_status: str
    job_caption_raw: str
    job_products_raw: list[dict[str, Any]]
    job_video_id: str
    job_local_asset_id: str
    job_target_machine_id: str
    job_attempt_count: int
    resolved_asset_id: str
    media_assets: list[MediaAsset]
    user_settings_map: dict[str, Any]
    first_active_acc_id: uuid.UUID | None
    today_vn: date
    quota_day: date
    published_on_day: int


@dataclass
class PrecheckValidationOutcome:
    ok: bool
    error_code: str = ""
    error_message: str = ""
    cookie_str: str = ""
    proxy_url: str = ""
    egress_mode: Literal["pc_tunnel", "proxy"] = "pc_tunnel"
    dev_info: DeviceInfo | None = None
    wire_products: list[dict[str, Any]] | None = None
    clean_caption: str = ""


async def load_publish_job_context(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    job_id: uuid.UUID,
    dry_run: bool,
) -> LoadedPublishContext:
    """Stage 1a: Load user, job, account, settings, video, candidate MediaAssets, and quota counts under FORCE RLS."""
    if session.in_transaction():
        await session.commit()

    user = await session.get(User, user_id)
    if user is None:
        raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy người dùng.")

    if session.in_transaction():
        await session.commit()

    async with with_tenant_tx(session, user_id):
        job = await session.get(PublishJob, job_id)
        if job is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy lệnh đăng bài.")
        if job.status == "RUNNING":
            raise AppError(status_code=409, code=ErrorCode.CONFLICT, message="Bài đăng này đang được thực thi.")
        if job.status == "CANCELLED":
            raise AppError(
                status_code=409,
                code=ErrorCode.CONFLICT,
                message="Bài đăng đã bị hủy (CANCELLED) và không thể thực thi lại.",
            )
        if job.status == "PUBLISHED" and not dry_run:
            raise AppError(status_code=409, code=ErrorCode.CONFLICT, message="Bài đăng này đã xuất bản thành công.")
        if job.status == "OUTCOME_UNKNOWN" and not dry_run:
            raise AppError(
                status_code=409,
                code=ErrorCode.CONFLICT,
                message="Bài đăng đang ở trạng thái OUTCOME_UNKNOWN — cần đối soát thủ công qua /outcome-review.",
            )

        account = await session.get(ShopeeAccount, job.account_id)
        if account is None or account.archived_at is not None:
            raise AppError(
                status_code=404,
                code=ErrorCode.NOT_FOUND,
                message="Tài khoản Shopee của bài đăng không tồn tại hoặc đã bị lưu trữ.",
            )

        settings_rows = (
            await session.execute(
                select(UserSetting).where(
                    UserSetting.user_id == user_id,
                    UserSetting.key.in_(
                        (
                            "publish.no_cart_policy",
                            "publish.default_no_cart_policy",
                            "publish.default_daily_quota",
                            "publish.caption_template",
                            "publish.default_hashtags",
                        )
                    ),
                )
            )
        ).scalars().all()
        user_settings_map: dict[str, Any] = {row.key: row.value_json for row in settings_rows}

        video_row: TiktokVideo | None = None
        if job.tiktok_video_id:
            video_row = (
                await session.execute(
                    select(TiktokVideo).where(
                        TiktokVideo.user_id == user_id,
                        TiktokVideo.video_id == job.tiktok_video_id,
                    )
                )
            ).scalar_one_or_none()

        resolved_asset_id = (
            job.local_asset_id.strip()
            or (video_row.latest_render_asset_id.strip() if video_row and video_row.latest_render_asset_id else "")
            or (video_row.asset_id.strip() if video_row and video_row.asset_id else "")
        )
        media_assets: list[MediaAsset] = []
        if resolved_asset_id:
            media_assets = list(
                (
                    await session.execute(
                        select(MediaAsset)
                        .where(
                            MediaAsset.user_id == user_id,
                            MediaAsset.asset_id == resolved_asset_id,
                        )
                        .order_by(MediaAsset.created_at.desc())
                    )
                )
                .scalars()
                .all()
            )

        first_active_acc_id = (
            await session.execute(
                select(ShopeeAccount.id)
                .where(
                    ShopeeAccount.user_id == user_id,
                    ShopeeAccount.archived_at.is_(None),
                    ShopeeAccount.enabled.is_(True),
                )
                .order_by(ShopeeAccount.created_at.asc())
                .limit(1)
            )
        ).scalar_one_or_none()

        today_vn = vn_today()
        quota_day: date = (job.target_date or today_vn) if dry_run else today_vn
        published_on_day = int(
            (
                await session.execute(
                    select(UsageDailyAccount.publish_count).where(
                        UsageDailyAccount.user_id == user_id,
                        UsageDailyAccount.account_id == account.id,
                        UsageDailyAccount.usage_date == quota_day,
                    )
                )
            ).scalar_one_or_none()
            or 0
        )

        return LoadedPublishContext(
            user=user,
            account=account,
            prev_status=job.status,
            job_caption_raw=job.caption,
            job_products_raw=list(job.shopee_products_json or []),
            job_video_id=job.tiktok_video_id or "",
            job_local_asset_id=job.local_asset_id or "",
            job_target_machine_id=(job.target_machine_id or "").strip(),
            job_attempt_count=int(job.attempt_count or 0),
            resolved_asset_id=resolved_asset_id,
            media_assets=media_assets,
            user_settings_map=user_settings_map,
            first_active_acc_id=first_active_acc_id,
            today_vn=today_vn,
            quota_day=quota_day,
            published_on_day=published_on_day,
        )


async def validate_publish_preconditions(
    session: AsyncSession,
    ctx: LoadedPublishContext,
    *,
    quota_service: QuotaGuard,
    dry_run: bool,
    require_cart: bool,
    steps_completed: list[str],
) -> PrecheckValidationOutcome:
    """Stage 1b: Validate suspension, plan expiry, daily quota, SPC_ST cookie, no_cart_policy, and caption."""
    user = ctx.user
    account = ctx.account

    if user.is_suspended:
        return PrecheckValidationOutcome(
            ok=False,
            error_code=ErrorCode.ACCOUNT_SUSPENDED,
            error_message="Tài khoản người dùng đang bị tạm khóa.",
        )

    effective_plan = await quota_service.resolve_effective_plan(session, user)
    if effective_plan.hard_expired:
        return PrecheckValidationOutcome(
            ok=False,
            error_code=ErrorCode.PLAN_EXPIRED,
            error_message="Gói dịch vụ đã hết hạn lúc thực thi. Vui lòng gia hạn để tiếp tục đăng video.",
        )
    if effective_plan.plan_expired:
        if ctx.first_active_acc_id is not None and ctx.first_active_acc_id != account.id:
            return PrecheckValidationOutcome(
                ok=False,
                error_code=ErrorCode.PLAN_EXPIRED,
                error_message=(
                    "Gói VIP đã hết hạn lúc thực thi. Chỉ tài khoản Shopee đầu tiên được phép đăng "
                    "theo giới hạn gói Dùng thử."
                ),
            )
        if ctx.published_on_day >= effective_plan.daily_publish_per_account:
            return PrecheckValidationOutcome(
                ok=False,
                error_code=ErrorCode.PLAN_EXPIRED,
                error_message=(
                    f"Gói VIP đã hết hạn lúc thực thi và tài khoản đã đạt trần "
                    f"{effective_plan.daily_publish_per_account} bài/ngày của gói Dùng thử."
                ),
            )
    steps_completed.append("plan_check")

    setting_quota_raw = ctx.user_settings_map.get("publish.default_daily_quota")
    setting_quota = int(setting_quota_raw) if isinstance(setting_quota_raw, int) and setting_quota_raw > 0 else None
    configured_quota = account.daily_quota if account.daily_quota is not None else setting_quota
    effective_daily_limit = (
        min(configured_quota, effective_plan.daily_publish_per_account)
        if configured_quota is not None and configured_quota > 0
        else effective_plan.daily_publish_per_account
    )
    if not dry_run and ctx.published_on_day >= effective_daily_limit:
        return PrecheckValidationOutcome(
            ok=False,
            error_code=ErrorCode.PUBLISH_QUOTA_EXCEEDED,
            error_message=(
                f"Tài khoản '{account.name}' đã đạt giới hạn {effective_daily_limit} "
                f"bài đăng trong ngày {ctx.quota_day.isoformat()}."
            ),
        )

    cookie_str = ""
    if account.cookie_whitelist_enc:
        cookie_str = decrypt_secret(account.cookie_whitelist_enc)
    elif account.cookie_raw_enc:
        cookie_str = decrypt_secret(account.cookie_raw_enc)
    proxy_url = decrypt_secret(account.proxy_url_enc) if account.proxy_url_enc else ""

    if not account.has_spc_st or not cookie_str.strip():
        return PrecheckValidationOutcome(
            ok=False,
            error_code="NO_SPC_ST",
            error_message="Tài khoản Shopee thiếu cookie di động SPC_ST hợp lệ.",
        )
    steps_completed.append("account_check")

    perms = account.permissions_json if isinstance(account.permissions_json, dict) else {}
    can_attach_cart_raw = perms.get("can_attach_cart")
    can_attach_cart: bool = True if can_attach_cart_raw is None else bool(can_attach_cart_raw)

    default_no_cart_policy = str(
        ctx.user_settings_map.get("publish.no_cart_policy")
        or ctx.user_settings_map.get("publish.default_no_cart_policy")
        or "post_without_cart"
    ).strip()
    if default_no_cart_policy not in ("block", "post_without_cart"):
        default_no_cart_policy = "post_without_cart"
    effective_no_cart_policy = (
        account.no_cart_policy
        if account.no_cart_policy in ("block", "post_without_cart")
        else default_no_cart_policy
    )

    raw_products = list(ctx.job_products_raw)
    wire_products: list[dict[str, Any]] = []
    if not raw_products:
        if require_cart and effective_no_cart_policy == "block":
            return PrecheckValidationOutcome(
                ok=False,
                error_code="NO_CART_BLOCKED",
                error_message="Bài đăng chưa gắn sản phẩm Shopee và chính sách đang đặt là 'block' (NO_CART_BLOCKED).",
            )
    elif not can_attach_cart:
        if effective_no_cart_policy == "block":
            return PrecheckValidationOutcome(
                ok=False,
                error_code="NO_CART_BLOCKED",
                error_message="Tài khoản không có quyền gắn giỏ hàng và chính sách đang đặt là 'block' (NO_CART_BLOCKED).",
            )
    else:
        if len(raw_products) > MAX_CART_PRODUCTS:
            raw_products = raw_products[:MAX_CART_PRODUCTS]
        try:
            wire_products = build_shopee_products_wire_list(raw_products)
        except ValueError as exc:
            return PrecheckValidationOutcome(
                ok=False,
                error_code="INVALID_PRODUCT_ID",
                error_message=str(exc),
            )
    steps_completed.append("no_cart_policy_check")

    default_hashtags = str(ctx.user_settings_map.get("publish.default_hashtags") or "")
    clean_caption = build_publish_caption(
        ctx.job_caption_raw,
        product_title="",
        video_caption=ctx.job_caption_raw,
        hashtags=default_hashtags if "{" in ctx.job_caption_raw else "",
    )
    dev_info = DeviceInfo(
        device_id=account.device_android_id or "",
        device_model=account.device_model or "",
        sdk=DEFAULT_DEVICE_SDK,
    ).normalized()
    egress_mode = cast(Literal["pc_tunnel", "proxy"], account.egress_mode)

    return PrecheckValidationOutcome(
        ok=True,
        cookie_str=cookie_str,
        proxy_url=proxy_url,
        egress_mode=egress_mode,
        dev_info=dev_info,
        wire_products=wire_products,
        clean_caption=clean_caption,
    )
