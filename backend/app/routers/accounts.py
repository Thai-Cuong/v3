"""Shopee Accounts API Router (/api/v3/accounts/*) with SPC_U 409 lock, pg_advisory_xact_lock, and RLS."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast
from urllib.parse import unquote, urlparse

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session, get_session_factory, with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import ACTIVE_PUBLISH_STATUSES, EffectivePlan, quota_guard, vn_today
from app.core.security import decrypt_secret, encrypt_secret, mask_email
from app.models.auth import User
from app.models.publishing import PublishJob, UserSetting
from app.models.quota import UsageDailyAccount
from app.models.shopee import (
    PrewarmedProfile,
    ShopeeAccount,
    ShopeeAccountVideo,
    ShopeeDeviceProfile,
    ShopeeUidRegistry,
)
from app.routers.auth import get_current_user
from app.schemas.accounts import (
    AccountCheckIpResponse,
    AccountCheckResponse,
    AccountCookieResponse,
    AccountCustomOverrides,
    AccountDetailResponse,
    AccountListResponse,
    AccountNotificationItem,
    AccountNotificationsResponse,
    AccountPerformanceResponse,
    AccountPerfRange,
    AccountSummary,
    AccountVideoItem,
    AccountVideosResponse,
    BulkCheckAccountsRequest,
    BulkCheckAccountsResponse,
    BulkCheckItemResult,
    BulkDeleteAccountsRequest,
    BulkDeleteAccountsResponse,
    BulkDeleteAccountVideoFailure,
    BulkDeleteAccountVideosRequest,
    BulkDeleteAccountVideosResponse,
    BulkImportAccountResultItem,
    BulkImportAccountsRequest,
    BulkImportAccountsResponse,
    CreateAccountRequest,
    DeleteAccountResponse,
    DeleteAccountVideoResponse,
    DeviceProfileReadOnly,
    EgressMode,
    MarkNotificationsReadRequest,
    MarkNotificationsReadResponse,
    McnReplyRequest,
    McnReplyResponse,
    ParseCookieRequest,
    ParseCookieResponse,
    ProxyStatus,
    ShopeeAccountRow,
    ShopeeCookieStatus,
    ShopeeNoCartPolicy,
    ShopeePaymentStatus,
    TestProxyRequest,
    TestProxyResponse,
    UpdateAccountRequest,
)
from app.services.activity_log import emit_realtime_safe, log_activity, log_activity_batch
from app.services.egress_client import EgressClient, validate_proxy_url
from app.services.shopee_gateway import ShopeeGateway, get_shopee_gateway, resolve_default_signer_client
from app.services.shopee_headers import parse_shopee_cookie
from app.services.task_tracker import finish_task, track_task
from app.services.webhook_notifier import send_alert_webhook

router = APIRouter(prefix="/api/v3/accounts", tags=["accounts"])

CANCELLABLE_JOB_STATUSES: tuple[str, ...] = ("QUEUED", "SCHEDULED", "READY", "PREPARING_MIX", "RETRY_WAIT")
COOLDOWN_HOURS = 24
_BULK_DELETE_PACE_SEC = 0.2


async def _upsert_account_videos_page1_tx(
    session: AsyncSession,
    user_id: uuid.UUID,
    acc: ShopeeAccount,
    timeline: dict[str, Any],
    now: datetime,
) -> None:
    """Upsert page-1 timeline videos into `shopee_account_videos` and sync account cursors/stats."""
    videos = timeline.get("videos") or []
    perf = dict(acc.perf_30d_json or {})
    perf["channel_video_count"] = len(videos)
    perf["channel_total_views"] = _safe_int(timeline.get("total_views"), 0)
    perf["channel_total_likes"] = _safe_int(timeline.get("total_likes"), 0)
    acc.perf_30d_json = perf
    acc.timeline_has_more = bool(timeline.get("has_more"))
    acc.timeline_next_cursor = str(timeline.get("page_context") or "")

    for vid in videos:
        existing_vid = (
            await session.execute(
                select(ShopeeAccountVideo).where(
                    ShopeeAccountVideo.user_id == user_id,
                    ShopeeAccountVideo.account_id == acc.id,
                    ShopeeAccountVideo.post_id == vid["post_id"],
                )
            )
        ).scalar_one_or_none()
        stats_obj = {
            "views": vid["views"],
            "likes": vid["likes"],
            "comments": vid["comments"],
            "shares": vid["shares"],
            "create_time": vid["create_time"],
        }
        if existing_vid is None:
            session.add(
                ShopeeAccountVideo(
                    user_id=user_id,
                    account_id=acc.id,
                    post_id=vid["post_id"],
                    video_id=vid["video_id"],
                    caption=vid["caption"],
                    cover_url=vid["cover_url"],
                    video_url=vid["video_url"],
                    products_count=vid["products_count"],
                    products_json=vid["products_json"],
                    stats_json=stats_obj,
                    posted_at=vid["posted_at"],
                    synced_at=now,
                )
            )
        else:
            existing_vid.caption = vid["caption"]
            existing_vid.cover_url = vid["cover_url"]
            existing_vid.video_url = vid["video_url"]
            existing_vid.products_count = vid["products_count"]
            existing_vid.products_json = vid["products_json"]
            existing_vid.stats_json = stats_obj
            existing_vid.synced_at = now


def get_gateway_dep(request: Request) -> ShopeeGateway:
    custom = getattr(request.app.state, "shopee_gateway", None)
    if isinstance(custom, ShopeeGateway):
        return custom
    return get_shopee_gateway()


def get_egress_dep(request: Request) -> EgressClient:
    custom = getattr(request.app.state, "egress_client", None)
    if isinstance(custom, EgressClient):
        return custom
    gw = getattr(request.app.state, "shopee_gateway", None)
    if isinstance(gw, ShopeeGateway):
        return gw._egress
    return EgressClient()


def _safe_int(val: Any, default: int = 0) -> int:
    if val is None or val == "" or isinstance(val, bool):
        return default
    if isinstance(val, int):
        return val
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return default
        try:
            return int(s)
        except ValueError:
            try:
                return int(float(s))
            except ValueError:
                return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        if val is None or val == "":
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


def _format_proxy_display(proxy_url_enc: bytes | None) -> str:
    """Format stored proxy as `ip:port:user:pass` (or `ip:port` without auth) with visible password for owner copy."""
    if not proxy_url_enc:
        return ""
    try:
        raw = decrypt_secret(proxy_url_enc).strip()
    except Exception:
        return ""
    if not raw:
        return ""
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "http").lower()
    if scheme != "http":
        return raw
    host = (parsed.hostname or "").strip()
    if not host:
        return raw
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port is None:
        port = 443 if (parsed.scheme or "").lower() == "https" else 80
    user = unquote(parsed.username) if parsed.username is not None else ""
    password = unquote(parsed.password) if parsed.password is not None else ""
    if user or password:
        return f"{host}:{port}:{user}:{password}"
    return f"{host}:{port}"


_mask_proxy_display = _format_proxy_display


def _serialize_account_row(
    acc: ShopeeAccount,
    *,
    effective_plan: EffectivePlan,
    user_default_daily_quota: int | None,
    user_default_perf_range: AccountPerfRange,
    published_today: int = 0,
    scheduled_pending: int = 0,
) -> ShopeeAccountRow:
    perms = acc.permissions_json if isinstance(acc.permissions_json, dict) else {}
    fin = acc.finance_json if isinstance(acc.finance_json, dict) else {}
    perf = acc.perf_30d_json if isinstance(acc.perf_30d_json, dict) else {}
    pmeta = acc.proxy_meta_json if isinstance(acc.proxy_meta_json, dict) else {}

    configured_quota = acc.daily_quota if acc.daily_quota is not None else user_default_daily_quota
    if configured_quota is not None and configured_quota > 0:
        eff_daily_quota = min(configured_quota, effective_plan.daily_publish_per_account)
    else:
        eff_daily_quota = effective_plan.daily_publish_per_account

    eff_perf_range: AccountPerfRange = cast(
        AccountPerfRange,
        acc.perf_range if acc.perf_range in ("2d", "yesterday", "7d", "30d") else user_default_perf_range,
    )

    cookie_status = cast(
        ShopeeCookieStatus,
        acc.cookie_status if acc.cookie_status in ("LIVE", "NO_SPC_ST", "EXPIRED", "UNVERIFIED", "UNKNOWN", "ERROR") else "UNKNOWN",
    )
    egress_mode = cast(EgressMode, acc.egress_mode if acc.egress_mode in ("pc_tunnel", "proxy") else "pc_tunnel")
    no_cart_policy = cast(
        ShopeeNoCartPolicy,
        acc.no_cart_policy if acc.no_cart_policy in ("inherit", "block", "post_without_cart") else "inherit",
    )
    proxy_status_raw = str(pmeta.get("proxy_status") or ("DIRECT" if egress_mode == "pc_tunnel" else "UNCHECKED"))
    proxy_status = cast(
        ProxyStatus,
        proxy_status_raw if proxy_status_raw in ("DIRECT", "OK", "ERROR", "UNCHECKED") else "UNCHECKED",
    )

    pay_status_raw = str(fin.get("payment_status") or "UNKNOWN")
    payment_status = cast(
        ShopeePaymentStatus,
        pay_status_raw if pay_status_raw in ("UNKNOWN", "APPROVED", "PENDING", "UNSUBMITTED", "REJECTED") else "UNKNOWN",
    )
    tax_status_raw = str(fin.get("tax_status") or "UNKNOWN")
    tax_status = cast(
        ShopeePaymentStatus,
        tax_status_raw if tax_status_raw in ("UNKNOWN", "APPROVED", "PENDING", "UNSUBMITTED", "REJECTED") else "UNKNOWN",
    )

    has_st = acc.has_spc_st
    return ShopeeAccountRow(
        id=str(acc.id),
        name=acc.name,
        region="VN",
        notes=acc.notes,
        enabled=acc.enabled,
        requires_approval=acc.requires_approval,
        min_interval_sec=acc.min_interval_sec,
        spc_u=str(acc.spc_u),
        has_spc_st=has_st,
        cookie_status=cookie_status,
        cookie_error=acc.cookie_error,
        cookie_keys=list(acc.cookie_keys_json or []),
        cookie_preview=acc.cookie_preview,
        username=acc.username,
        nickname=acc.nickname,
        avatar_url=acc.avatar_url,
        shop_id=str(acc.shop_id or ""),
        affiliate_id=str(acc.affiliate_id or ""),
        email_masked=str(perms.get("email_masked") or ""),
        phone_masked=str(perms.get("phone_masked") or ""),
        egress_mode=egress_mode,
        proxy_url=_format_proxy_display(acc.proxy_url_enc) if egress_mode == "proxy" else "",
        proxy_status=proxy_status,
        proxy_ip=str(pmeta.get("proxy_ip") or ""),
        proxy_country=str(pmeta.get("proxy_country") or ""),
        proxy_isp=str(pmeta.get("proxy_isp") or ""),
        proxy_latency_ms=pmeta.get("proxy_latency_ms"),
        device_profile=acc.device_profile_name,
        device_model=acc.device_model,
        device_android_id=acc.device_android_id,
        can_post_video=perms.get("can_post_video"),
        video_post_state=perms.get("video_post_state"),
        can_attach_cart=perms.get("can_attach_cart"),
        no_cart_policy=no_cart_policy,
        can_live=perms.get("can_live"),
        live_permission_msg=str(perms.get("live_permission_msg") or ""),
        affiliate_frozen_reason=str(perms.get("affiliate_frozen_reason") or ""),
        payment_lock_status=perms.get("payment_lock_status"),
        affiliate_item_cnt=_safe_int(perms.get("affiliate_item_cnt"), 0),
        max_post_duration=perms.get("max_post_duration"),
        precheck_ready=perms.get("precheck_ready"),
        risk_flag=_safe_int(perms.get("risk_flag"), 0),
        remaining_post_count=perms.get("remaining_post_count"),
        monetization_permission=perms.get("monetization_permission"),
        payment_status=payment_status,
        tax_status=tax_status,
        tax_code_tin=str(fin.get("tax_code_tin") or ""),
        bank_account_name=str(fin.get("bank_account_name") or ""),
        ewt_rate=fin.get("ewt_rate"),
        vat_rate=fin.get("vat_rate"),
        payment_reject_reason=str(fin.get("payment_reject_reason") or ""),
        mcn_status=str(fin.get("mcn_status") or "none"),
        mcn_id=str(fin.get("mcn_id") or ""),
        mcn_name=str(fin.get("mcn_name") or ""),
        mcn_fee_rate=_safe_float(fin.get("mcn_fee_rate"), 0.0),
        mcn_end_at=str(fin.get("mcn_end_at") or ""),
        mcn_left_days=fin.get("mcn_left_days"),
        mcn_pending_count=_safe_int(fin.get("mcn_pending_count"), 0),
        channel_video_count=_safe_int(perf.get("channel_video_count"), 0),
        channel_total_views=_safe_int(perf.get("channel_total_views"), 0),
        channel_total_likes=_safe_int(perf.get("channel_total_likes"), 0),
        timeline_next_cursor=acc.timeline_next_cursor,
        timeline_has_more=acc.timeline_has_more,
        orders_30d=_safe_int(perf.get("orders_30d"), 0),
        clicks_30d=_safe_int(perf.get("clicks_30d"), 0),
        gmv_30d=_safe_float(perf.get("gmv_30d"), 0.0),
        est_commission_30d=_safe_float(perf.get("est_commission_30d"), 0.0),
        net_commission_30d=_safe_float(perf.get("net_commission_30d"), 0.0),
        unread_notifications=_safe_int(perf.get("unread_notifications"), 0),
        last_checked_at=acc.last_checked_at.isoformat() if acc.last_checked_at else None,
        last_synced_at=acc.last_synced_at.isoformat() if acc.last_synced_at else "",
        daily_quota=eff_daily_quota,
        perf_range=eff_perf_range,
        custom_overrides=AccountCustomOverrides(
            daily_quota=acc.daily_quota is not None,
            perf_range=acc.perf_range is not None,
            no_cart_policy=acc.no_cart_policy != "inherit",
        ),
        published_today=published_today,
        scheduled_pending=scheduled_pending,
    )


async def _load_user_account_defaults(
    session: AsyncSession,
    user_id: uuid.UUID,
) -> tuple[int, AccountPerfRange]:
    rows = (
        await session.execute(
            select(UserSetting.key, UserSetting.value_json).where(
                UserSetting.user_id == user_id,
                UserSetting.key.in_(
                    (
                        "publish.default_daily_quota",
                        "accounts.default_perf_range",
                        "publishing.daily_quota",
                        "accounts.perf_range",
                    )
                ),
            )
        )
    ).all()
    kv: dict[str, Any] = {str(k): v for k, v in rows}

    default_quota = 50
    for q_key in ("publish.default_daily_quota", "publishing.daily_quota"):
        if q_key in kv:
            q = _safe_int(kv[q_key], 0)
            if q > 0:
                default_quota = q
                break

    default_range: AccountPerfRange = "7d"
    for r_key in ("accounts.default_perf_range", "accounts.perf_range"):
        if r_key in kv and kv[r_key] in ("2d", "yesterday", "7d", "30d"):
            default_range = cast(AccountPerfRange, kv[r_key])
            break

    return default_quota, default_range


async def _get_owned_account(
    session: AsyncSession,
    user_id: uuid.UUID,
    account_id: uuid.UUID,
) -> ShopeeAccount:
    acc = (
        await session.execute(
            select(ShopeeAccount).where(
                ShopeeAccount.id == account_id,
                ShopeeAccount.user_id == user_id,
                ShopeeAccount.archived_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if acc is None:
        raise AppError(
            status_code=404,
            code=ErrorCode.NOT_FOUND,
            message="Không tìm thấy tài khoản Shopee.",
        )
    return acc


def _derive_signer_seed_id(spc_u: str) -> int:
    """Derive a deterministic positive 32-bit int seed_id in [1, 2_147_483_647] matching pool_server._validate_seed_id."""
    digest = hashlib.sha256(f"spc_u:{spc_u}".encode()).digest()
    val = int.from_bytes(digest[:4], "big") % 2_147_483_647
    return val if val >= 1 else 1


def _parse_uuid(raw_id: str, label: str = "account_id") -> uuid.UUID:
    try:
        return uuid.UUID(raw_id)
    except ValueError as exc:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message=f"{label} không phải UUID hợp lệ.",
        ) from exc


async def _create_single_account(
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
        # 1. Serialize per-user account cap checks AND concurrent additions for the same SPC_U
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('plan_cap:shopee_account:' || :uid, 0))"),
            {"uid": str(user.id)},
        )
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('spc_u:' || :spc_u, 0))"),
            {"spc_u": spc_u},
        )

        # 2. Check expired Free plan & max_shopee_accounts cap under effective plan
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

        # 3. Check duplicate in current workspace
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

        # 3b. Check duplicate active account name BEFORE claiming/provisioning a 76B Device Profile (zero orphan dirs!)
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

        # 4. Check global shopee_uid_registry with FOR UPDATE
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

            # Reuse original immutable device_profile_name!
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
            # Brand-new SPC_U -> atomically claim 1 READY prewarmed profile via FOR UPDATE SKIP LOCKED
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
                # Fallback: provision on demand via signer-pool
                signer = gateway._get_signer() or resolve_default_signer_client()
                if signer is None:
                    raise AppError(
                        status_code=503,
                        code=ErrorCode.INTERNAL_ERROR,
                        message="Kho Device Profile tạo sẵn tạm hết và Signer Pool không khả dụng.",
                    )
                gen_name = f"pw_live_{uuid.uuid4().hex[:12]}"
                seed_int = _derive_signer_seed_id(spc_u)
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

            new_reg = ShopeeUidRegistry(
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
            session.add(new_reg)

        # Ensure tenant device profile record exists for this user + profile_name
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

        has_st = parsed.has_spc_st
        acc = ShopeeAccount(
            user_id=user.id,
            name=acc_name,
            spc_u=spc_u,
            cookie_raw_enc=encrypt_secret(parsed.raw),
            cookie_whitelist_enc=encrypt_secret(parsed.whitelist or parsed.raw),
            cookie_preview=parsed.preview,
            cookie_keys_json=parsed.keys,
            has_spc_st=has_st,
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
        def_quota, def_range = await _load_user_account_defaults(session, user.id)

    await session.commit()
    return acc, def_quota, def_range


# =============================================================================
# REST Endpoints (/api/v3/accounts/*)
# =============================================================================


@router.get("", response_model=AccountListResponse)
async def list_accounts(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> AccountListResponse:
    effective = await quota_guard.resolve_effective_plan(session, current_user)
    today = vn_today()

    async with with_tenant_tx(session, current_user.id):
        accounts = list(
            (
                await session.execute(
                    select(ShopeeAccount)
                    .where(
                        ShopeeAccount.user_id == current_user.id,
                        ShopeeAccount.archived_at.is_(None),
                    )
                    .order_by(ShopeeAccount.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
        def_quota, def_range = await _load_user_account_defaults(session, current_user.id)

        pub_rows = (
            await session.execute(
                select(UsageDailyAccount.account_id, UsageDailyAccount.publish_count).where(
                    UsageDailyAccount.user_id == current_user.id,
                    UsageDailyAccount.usage_date == today,
                )
            )
        ).all()
        published_map: dict[uuid.UUID, int] = {aid: int(cnt) for aid, cnt in pub_rows}

        pend_rows = (
            await session.execute(
                select(PublishJob.account_id, func.count(PublishJob.id))
                .where(
                    PublishJob.user_id == current_user.id,
                    PublishJob.target_date == today,
                    PublishJob.status.in_(ACTIVE_PUBLISH_STATUSES),
                )
                .group_by(PublishJob.account_id)
            )
        ).all()
        pending_map: dict[uuid.UUID, int] = {aid: int(cnt) for aid, cnt in pend_rows}

    items: list[ShopeeAccountRow] = []
    summary = AccountSummary()
    for acc in accounts:
        row = _serialize_account_row(
            acc,
            effective_plan=effective,
            user_default_daily_quota=def_quota,
            user_default_perf_range=def_range,
            published_today=published_map.get(acc.id, 0),
            scheduled_pending=pending_map.get(acc.id, 0),
        )
        items.append(row)
        summary.total += 1
        if row.enabled:
            summary.enabled_count += 1
        if row.cookie_status == "LIVE":
            summary.live += 1
        elif row.cookie_status == "NO_SPC_ST":
            summary.no_spc_st += 1
        elif row.cookie_status == "EXPIRED":
            summary.expired += 1
        else:
            summary.unverified += 1
        if row.can_post_video is True:
            summary.can_post += 1
        if row.can_attach_cart is True:
            summary.can_cart += 1
        if row.tax_status == "APPROVED":
            summary.tax_approved += 1
        summary.total_videos += row.channel_video_count
        summary.total_views += row.channel_total_views
        summary.total_likes += row.channel_total_likes

    return AccountListResponse(items=items, summary=summary)


@router.post("/parse-cookie", response_model=ParseCookieResponse)
async def parse_cookie_endpoint(
    payload: ParseCookieRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ParseCookieResponse:
    parsed = parse_shopee_cookie(payload.cookie)
    uid_status: Literal[
        "AVAILABLE", "DUPLICATE_IN_WORKSPACE", "BOUND_OTHER_USER", "COOLDOWN_OTHER_USER", "REBIND_SELF"
    ] = "AVAILABLE"
    owner_email_masked: str | None = None
    cooldown_until_iso: str | None = None

    if parsed.spc_u:
        now = datetime.now(UTC)
        async with with_tenant_tx(session, current_user.id):
            dup_acc = (
                await session.execute(
                    select(ShopeeAccount.id).where(
                        ShopeeAccount.user_id == current_user.id,
                        ShopeeAccount.spc_u == parsed.spc_u,
                        ShopeeAccount.archived_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            reg = await session.get(ShopeeUidRegistry, parsed.spc_u)

            if dup_acc is not None or (reg is not None and reg.owner_user_id == current_user.id):
                uid_status = "DUPLICATE_IN_WORKSPACE"
            elif reg is not None and reg.owner_user_id is not None and reg.owner_user_id != current_user.id:
                uid_status = "BOUND_OTHER_USER"
                owner_email = (
                    await session.execute(select(User.email).where(User.id == reg.owner_user_id))
                ).scalar_one_or_none() or ""
                owner_email_masked = mask_email(owner_email) if owner_email else "***"
            elif (
                reg is not None
                and reg.owner_user_id is None
                and reg.cooldown_until is not None
                and reg.cooldown_until > now
                and reg.last_owner_user_id != current_user.id
            ):
                uid_status = "COOLDOWN_OTHER_USER"
                cooldown_until_iso = reg.cooldown_until.isoformat()
            elif reg is not None and reg.owner_user_id is None and reg.last_owner_user_id == current_user.id:
                uid_status = "REBIND_SELF"

    has_st = parsed.has_spc_st
    return ParseCookieResponse(
        valid_syntax=parsed.valid_syntax,
        spc_u=parsed.spc_u,
        has_spc_st=has_st,
        cookie_keys=parsed.keys,
        whitelist_keys=parsed.whitelist_keys,
        cookie_preview=parsed.preview,
        warnings=parsed.warnings,
        uid_status=uid_status,
        owner_email_masked=owner_email_masked,
        cooldown_until=cooldown_until_iso,
    )


@router.post("/test-proxy", response_model=TestProxyResponse)
async def test_proxy_endpoint(
    payload: TestProxyRequest,
    current_user: User = Depends(get_current_user),
    egress: EgressClient = Depends(get_egress_dep),
) -> TestProxyResponse:
    _ = current_user
    res = await egress.test_proxy(payload.proxy_url)
    return TestProxyResponse(
        ok=res.ok,
        proxy_status=res.proxy_status,
        proxy_ip=res.proxy_ip,
        proxy_country=res.proxy_country,
        proxy_isp=res.proxy_isp,
        proxy_latency_ms=res.proxy_latency_ms,
        error=res.error,
    )


@router.post("", response_model=ShopeeAccountRow, status_code=201)
async def create_account(
    payload: CreateAccountRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> ShopeeAccountRow:
    uid = current_user.id
    effective = await quota_guard.resolve_effective_plan(session, current_user)
    try:
        acc, def_quota, def_range = await _create_single_account(session, current_user, payload, effective, gateway)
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
    return _serialize_account_row(
        acc,
        effective_plan=effective,
        user_default_daily_quota=def_quota,
        user_default_perf_range=def_range,
    )


@router.post("/bulk-import", response_model=BulkImportAccountsResponse)
async def bulk_import_accounts(
    payload: BulkImportAccountsRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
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
                acc, _, _ = await _create_single_account(session, current_user, item, effective, gateway)
                created += 1
                results.append(
                    BulkImportAccountResultItem(
                        index=idx,
                        spc_u=acc.spc_u,
                        ok=True,
                        account_id=str(acc.id),
                    )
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


@router.patch("/{account_id}", response_model=ShopeeAccountRow)
async def update_account(
    account_id: str,
    payload: UpdateAccountRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ShopeeAccountRow:
    acc_uuid = _parse_uuid(account_id)
    effective = await quota_guard.resolve_effective_plan(session, current_user)

    validated_proxy: str | None = None
    preserve_existing_proxy = False
    if payload.proxy_url is not None and payload.proxy_url.strip():
        if "***:***" in payload.proxy_url:
            preserve_existing_proxy = True
        else:
            validated_proxy = await asyncio.to_thread(validate_proxy_url, payload.proxy_url)

    async with with_tenant_tx(session, current_user.id):
        acc = await _get_owned_account(session, current_user.id, acc_uuid)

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
            has_st = parsed.has_spc_st
            acc.has_spc_st = has_st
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
        def_quota, def_range = await _load_user_account_defaults(session, current_user.id)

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
    return _serialize_account_row(
        acc,
        effective_plan=effective,
        user_default_daily_quota=def_quota,
        user_default_perf_range=def_range,
    )


async def _archive_and_cooldown_account(
    session: AsyncSession,
    user_id: uuid.UUID,
    account_id: uuid.UUID,
) -> DeleteAccountResponse:
    now = datetime.now(UTC)
    cooldown_until = now + timedelta(hours=COOLDOWN_HOURS)

    async with with_tenant_tx(session, user_id):
        acc = await _get_owned_account(session, user_id, account_id)
        spc_u = acc.spc_u

        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('spc_u:' || :spc_u, 0))"),
            {"spc_u": spc_u},
        )

        acc.archived_at = now
        acc.enabled = False
        acc.updated_at = now

        cancelled_rows = (
            await session.execute(
                update(PublishJob)
                .where(
                    PublishJob.user_id == user_id,
                    PublishJob.account_id == acc.id,
                    PublishJob.status.in_(CANCELLABLE_JOB_STATUSES),
                )
                .values(
                    status="CANCELLED",
                    error_code="ACCOUNT_DELETED",
                    error_message="Tài khoản Shopee đã bị xóa.",
                    updated_at=now,
                )
                .returning(PublishJob.id)
            )
        ).all()

        reg = (
            await session.execute(
                select(ShopeeUidRegistry).where(ShopeeUidRegistry.spc_u == spc_u).with_for_update()
            )
        ).scalar_one_or_none()
        if reg is not None:
            reg.owner_user_id = None
            reg.last_owner_user_id = user_id
            reg.unbound_at = now
            reg.cooldown_until = cooldown_until
            reg.updated_at = now

        await session.flush()

    await session.commit()
    for (cjid,) in cancelled_rows:
        await finish_task(
            user_id,
            task_id=f"publish_{cjid}",
            kind="publish",
            label=f"Đăng bài #{str(cjid)[:8]}",
            status="done",
            detail="Đã hủy do xóa tài khoản Shopee",
        )
        await emit_realtime_safe(
            user_id,
            "publish.progress",
            {
                "job_id": str(cjid),
                "stage": "cancelled",
                "status": "CANCELLED",
                "progress": 100,
                "message": "Đã hủy do xóa tài khoản Shopee",
            },
        )
    return DeleteAccountResponse(
        id=str(account_id),
        spc_u=spc_u,
        archived=True,
        jobs_cancelled=len(cancelled_rows),
        cooldown_until=cooldown_until.isoformat(),
    )


@router.delete("/{account_id}", response_model=DeleteAccountResponse)
async def delete_account(
    account_id: str,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> DeleteAccountResponse:
    acc_uuid = _parse_uuid(account_id)
    res = await _archive_and_cooldown_account(session, current_user.id, acc_uuid)
    await log_activity(
        current_user.id,
        area="account",
        level="INFO",
        action_status="DELETED",
        message=f"Đã xóa tài khoản Shopee UID {res.spc_u} (hủy {res.jobs_cancelled} bài đăng chờ).",
    )
    return res


@router.post("/bulk-delete", response_model=BulkDeleteAccountsResponse)
async def bulk_delete_accounts(
    payload: BulkDeleteAccountsRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> BulkDeleteAccountsResponse:
    uid = current_user.id
    results: list[DeleteAccountResponse] = []
    total_cancelled = 0
    for raw_id in payload.account_ids:
        acc_uuid = _parse_uuid(raw_id)
        try:
            res = await _archive_and_cooldown_account(session, uid, acc_uuid)
            results.append(res)
            total_cancelled += res.jobs_cancelled
        except AppError as exc:
            if exc.status_code == 404:
                continue
            raise
    if results:
        await log_activity(
            uid,
            area="account",
            level="INFO",
            action_status="DELETED",
            message=f"Đã xóa hàng loạt {len(results)} tài khoản Shopee (hủy {total_cancelled} bài đăng chờ).",
        )
    return BulkDeleteAccountsResponse(
        deleted_count=len(results),
        jobs_cancelled=total_cancelled,
        results=results,
    )


@router.get("/{account_id}/cookie", response_model=AccountCookieResponse)
async def get_account_cookie(
    account_id: str,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> AccountCookieResponse:
    acc_uuid = _parse_uuid(account_id)
    async with with_tenant_tx(session, current_user.id):
        acc = await _get_owned_account(session, current_user.id, acc_uuid)
        cookie_raw = decrypt_secret(acc.cookie_raw_enc) if acc.cookie_raw_enc else ""
        cookie_whitelist = decrypt_secret(acc.cookie_whitelist_enc) if acc.cookie_whitelist_enc else cookie_raw
    return AccountCookieResponse(
        id=str(acc.id),
        spc_u=acc.spc_u,
        cookie_whitelist=cookie_whitelist,
        cookie_raw=cookie_raw,
        cookie_preview=acc.cookie_preview,
    )


@router.post("/{account_id}/check-ip", response_model=AccountCheckIpResponse)
async def check_account_ip(
    account_id: str,
    target_machine_id: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    egress: EgressClient = Depends(get_egress_dep),
) -> AccountCheckIpResponse:
    acc_uuid = _parse_uuid(account_id)
    async with with_tenant_tx(session, current_user.id):
        acc = await _get_owned_account(session, current_user.id, acc_uuid)
        mode: EgressMode = "proxy" if acc.egress_mode == "proxy" else "pc_tunnel"
        proxy_raw = decrypt_secret(acc.proxy_url_enc) if (mode == "proxy" and acc.proxy_url_enc) else ""

    if mode == "proxy":
        if not proxy_raw:
            return AccountCheckIpResponse(
                ok=False,
                egress_mode="proxy",
                error="Chưa cấu hình Proxy.",
            )
        res = await egress.test_proxy(proxy_raw)
        async with with_tenant_tx(session, current_user.id):
            acc = await _get_owned_account(session, current_user.id, acc_uuid)
            meta = dict(acc.proxy_meta_json or {})
            meta["proxy_status"] = res.proxy_status
            if res.ok and res.proxy_ip:
                meta["proxy_ip"] = res.proxy_ip
                meta["proxy_country"] = res.proxy_country
                meta["proxy_isp"] = res.proxy_isp
                meta["proxy_latency_ms"] = res.proxy_latency_ms
            acc.proxy_meta_json = meta
            acc.updated_at = datetime.now(UTC)
            await session.flush()
        await session.commit()
        if not res.ok:
            await log_activity(
                current_user.id,
                area="account",
                level="ERROR",
                action_status="PROXY_ERROR",
                message=f"Kiểm tra Proxy tài khoản '{acc.name}' thất bại: {res.error or 'Proxy không phản hồi.'}",
                account_name=acc.name,
            )
        return AccountCheckIpResponse(
            ok=res.ok,
            egress_mode="proxy",
            ip=res.proxy_ip,
            country=res.proxy_country,
            isp=res.proxy_isp,
            latency_ms=res.proxy_latency_ms,
            desktop_offline=False,
            error=res.error,
        )

    # No proxy (pc_tunnel): strictly check via ShopeeVideo.exe — never fall back if offline
    res = await egress.check_pc_ip(user_id=current_user.id, target_machine_id=target_machine_id)
    if res.error == "DESKTOP_OFFLINE":
        await log_activity(
            current_user.id,
            area="account",
            level="WARNING",
            action_status="PROXY_ERROR",
            message=f"Không kiểm tra được IP máy tính cho tài khoản '{acc.name}' vì ShopeeVideo.exe đang tắt.",
            account_name=acc.name,
        )
        return AccountCheckIpResponse(
            ok=False,
            egress_mode="pc_tunnel",
            ip="",
            desktop_offline=True,
            error="App máy tính chưa kết nối.",
        )

    if res.ok and res.proxy_ip:
        async with with_tenant_tx(session, current_user.id):
            acc = await _get_owned_account(session, current_user.id, acc_uuid)
            acc.proxy_meta_json = {
                **(acc.proxy_meta_json or {}),
                "proxy_status": "DIRECT",
                "proxy_ip": res.proxy_ip,
                "proxy_country": res.proxy_country,
                "proxy_isp": res.proxy_isp,
                "proxy_latency_ms": res.proxy_latency_ms,
            }
            acc.updated_at = datetime.now(UTC)
            await session.flush()
        await session.commit()

    return AccountCheckIpResponse(
        ok=res.ok,
        egress_mode="pc_tunnel",
        ip=res.proxy_ip,
        country=res.proxy_country,
        isp=res.proxy_isp,
        latency_ms=res.proxy_latency_ms,
        desktop_offline=False,
        error=res.error,
    )


@router.post("/{account_id}/check-live", response_model=AccountCheckResponse)
async def check_account_live(
    account_id: str,
    target_machine_id: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> AccountCheckResponse:
    acc_uuid = _parse_uuid(account_id)
    effective = await quota_guard.resolve_effective_plan(session, current_user)
    async with with_tenant_tx(session, current_user.id):
        acc = await _get_owned_account(session, current_user.id, acc_uuid)

    res = await gateway.check_live(session, current_user, acc, target_machine_id=target_machine_id)
    now = datetime.now(UTC)

    async with with_tenant_tx(session, current_user.id):
        acc = await _get_owned_account(session, current_user.id, acc_uuid)
        prev_cookie_status = acc.cookie_status
        new_cookie_status = str(res.get("cookie_status") or "UNKNOWN")
        acc.cookie_status = new_cookie_status
        acc.cookie_error = str(res.get("cookie_error") or "")
        if res.get("username"):
            acc.username = str(res["username"])
        if res.get("nickname"):
            acc.nickname = str(res["nickname"])
        if res.get("avatar_url"):
            acc.avatar_url = str(res["avatar_url"])
        if res.get("shop_id"):
            acc.shop_id = str(res["shop_id"])
        perms = dict(acc.permissions_json or {})
        for k in (
            "email_masked",
            "phone_masked",
            "can_post_video",
            "can_attach_cart",
            "max_post_duration",
            "affiliate_item_cnt",
            "payment_lock_status",
        ):
            if res.get(k) is not None:
                perms[k] = res[k]
        acc.permissions_json = perms
        acc.last_checked_at = now
        acc.updated_at = now
        await session.flush()
        def_quota, def_range = await _load_user_account_defaults(session, current_user.id)

    await session.commit()
    if new_cookie_status in ("EXPIRED", "ERROR"):
        await log_activity(
            current_user.id,
            area="account",
            level="WARNING" if new_cookie_status == "EXPIRED" else "ERROR",
            action_status="COOKIE_EXPIRED" if new_cookie_status == "EXPIRED" else "FAILED",
            message=acc.cookie_error or f"Tài khoản '{acc.name}' (UID {acc.spc_u}) chuyển sang trạng thái {new_cookie_status}.",
            account_name=acc.name,
        )
    if prev_cookie_status != "EXPIRED" and new_cookie_status == "EXPIRED":
        await send_alert_webhook(
            current_user.id,
            event="account.cookie_expired",
            title=f"Cookie Shopee hết hạn ({acc.name})",
            message=acc.cookie_error or f"Tài khoản '{acc.name}' (UID {acc.spc_u}) đã chuyển sang trạng thái EXPIRED.",
            level="WARNING",
            details={"account_id": str(acc.id), "account_name": acc.name, "spc_u": acc.spc_u},
        )
    row = _serialize_account_row(
        acc,
        effective_plan=effective,
        user_default_daily_quota=def_quota,
        user_default_perf_range=def_range,
    )
    return AccountCheckResponse(
        account=row,
        cookie_status=row.cookie_status,
        cookie_error=row.cookie_error,
        requests_made=int(res.get("requests_made") or 0),
    )


@router.post("/{account_id}/full-precheck", response_model=AccountCheckResponse)
async def full_precheck_account(
    account_id: str,
    target_machine_id: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> AccountCheckResponse:
    acc_uuid = _parse_uuid(account_id)
    effective = await quota_guard.resolve_effective_plan(session, current_user)
    async with with_tenant_tx(session, current_user.id):
        acc = await _get_owned_account(session, current_user.id, acc_uuid)

    res = await gateway.full_precheck(session, current_user, acc, target_machine_id=target_machine_id)
    now = datetime.now(UTC)

    async with with_tenant_tx(session, current_user.id):
        acc = await _get_owned_account(session, current_user.id, acc_uuid)
        prev_cookie_status = acc.cookie_status
        new_cookie_status = str(res.get("cookie_status") or "UNKNOWN")
        acc.cookie_status = new_cookie_status
        acc.cookie_error = str(res.get("cookie_error") or "")
        perms = dict(acc.permissions_json or {})
        perms["precheck_ready"] = bool(res.get("precheck_ready"))
        if res.get("can_post_video") is not None:
            perms["can_post_video"] = res["can_post_video"]
        acc.permissions_json = perms
        acc.last_checked_at = now
        acc.updated_at = now
        await session.flush()
        def_quota, def_range = await _load_user_account_defaults(session, current_user.id)

    await session.commit()
    if new_cookie_status in ("EXPIRED", "ERROR"):
        await log_activity(
            current_user.id,
            area="account",
            level="WARNING" if new_cookie_status == "EXPIRED" else "ERROR",
            action_status="COOKIE_EXPIRED" if new_cookie_status == "EXPIRED" else "FAILED",
            message=acc.cookie_error or f"Kiểm tra điều kiện đăng '{acc.name}' thất bại ({new_cookie_status}).",
            account_name=acc.name,
        )
    if prev_cookie_status != "EXPIRED" and new_cookie_status == "EXPIRED":
        await send_alert_webhook(
            current_user.id,
            event="account.cookie_expired",
            title=f"Cookie Shopee hết hạn ({acc.name})",
            message=acc.cookie_error or f"Tài khoản '{acc.name}' (UID {acc.spc_u}) đã chuyển sang trạng thái EXPIRED.",
            level="WARNING",
            details={"account_id": str(acc.id), "account_name": acc.name, "spc_u": acc.spc_u},
        )
    row = _serialize_account_row(
        acc,
        effective_plan=effective,
        user_default_daily_quota=def_quota,
        user_default_perf_range=def_range,
    )
    return AccountCheckResponse(
        account=row,
        cookie_status=row.cookie_status,
        cookie_error=row.cookie_error,
        precheck_ready=bool(res.get("precheck_ready")),
        requests_made=int(res.get("requests_made") or 0),
    )


@router.post("/{account_id}/sync", response_model=ShopeeAccountRow)
async def sync_account_endpoint(
    account_id: str,
    target_machine_id: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> ShopeeAccountRow:
    acc_uuid = _parse_uuid(account_id)
    effective = await quota_guard.resolve_effective_plan(session, current_user)
    async with with_tenant_tx(session, current_user.id):
        acc = await _get_owned_account(session, current_user.id, acc_uuid)
        def_quota, def_range = await _load_user_account_defaults(session, current_user.id)

    perf_range = acc.perf_range if acc.perf_range in ("2d", "yesterday", "7d", "30d") else def_range
    synced = await gateway.sync_account(
        session,
        current_user,
        acc,
        perf_range=perf_range,
        target_machine_id=target_machine_id,
    )
    now = datetime.now(UTC)

    async with with_tenant_tx(session, current_user.id):
        acc = await _get_owned_account(session, current_user.id, acc_uuid)
        prev_cookie_status = acc.cookie_status
        live = synced.get("live") or {}
        new_cookie_status = str(live.get("cookie_status") or acc.cookie_status)
        acc.cookie_status = new_cookie_status
        acc.cookie_error = str(live.get("cookie_error") or "")
        if live.get("username"):
            acc.username = str(live["username"])
        if live.get("nickname"):
            acc.nickname = str(live["nickname"])
        if live.get("avatar_url"):
            acc.avatar_url = str(live["avatar_url"])
        if live.get("shop_id"):
            acc.shop_id = str(live["shop_id"])
        if synced.get("affiliate_id"):
            acc.affiliate_id = str(synced["affiliate_id"])

        perms = dict(acc.permissions_json or {})
        for k in (
            "email_masked",
            "phone_masked",
            "can_post_video",
            "can_attach_cart",
            "max_post_duration",
            "affiliate_item_cnt",
            "payment_lock_status",
        ):
            if live.get(k) is not None:
                perms[k] = live[k]
        if synced.get("synced"):
            perms["can_live"] = synced.get("can_live")
            perms["live_permission_msg"] = synced.get("live_permission_msg", "")
            perms["affiliate_frozen_reason"] = synced.get("affiliate_frozen_reason", "")
        acc.permissions_json = perms

        if synced.get("synced"):
            fin = dict(acc.finance_json or {})
            fin["payment_status"] = synced.get("payment_status", fin.get("payment_status", "UNKNOWN"))
            fin["tax_status"] = synced.get("tax_status", fin.get("tax_status", "UNKNOWN"))
            acc.finance_json = fin

            perf_in = synced.get("perf") or {}
            timeline = synced.get("timeline") or {}

            perf = dict(acc.perf_30d_json or {})
            perf["orders_30d"] = _safe_int(perf_in.get("orders"), 0)
            perf["clicks_30d"] = _safe_int(perf_in.get("clicks"), 0)
            perf["gmv_30d"] = _safe_float(perf_in.get("gmv"), 0.0)
            perf["est_commission_30d"] = _safe_float(perf_in.get("est_commission"), 0.0)
            perf["net_commission_30d"] = _safe_float(perf_in.get("net_commission"), 0.0)
            perf["latest_data_date"] = str(perf_in.get("latest_data_date") or "")
            perf["perf_range"] = perf_range
            perf["unread_notifications"] = _safe_int(synced.get("unread_notifications"), 0)
            acc.perf_30d_json = perf

            await _upsert_account_videos_page1_tx(session, current_user.id, acc, timeline, now)

        acc.last_checked_at = now
        acc.last_synced_at = now
        acc.updated_at = now
        await session.flush()

    await session.commit()
    if new_cookie_status in ("EXPIRED", "ERROR"):
        await log_activity(
            current_user.id,
            area="account",
            level="WARNING" if new_cookie_status == "EXPIRED" else "ERROR",
            action_status="COOKIE_EXPIRED" if new_cookie_status == "EXPIRED" else "FAILED",
            message=acc.cookie_error or f"Đồng bộ tài khoản '{acc.name}' phát hiện Cookie {new_cookie_status}.",
            account_name=acc.name,
        )
    else:
        await log_activity(
            current_user.id,
            area="account",
            level="SUCCESS",
            action_status="SYNCED",
            message=f"Đã đồng bộ thông tin, hiệu suất và video của tài khoản '{acc.name}'.",
            account_name=acc.name,
        )
    if prev_cookie_status != "EXPIRED" and new_cookie_status == "EXPIRED":
        await send_alert_webhook(
            current_user.id,
            event="account.cookie_expired",
            title=f"Cookie Shopee hết hạn ({acc.name})",
            message=acc.cookie_error or f"Tài khoản '{acc.name}' (UID {acc.spc_u}) đã chuyển sang trạng thái EXPIRED.",
            level="WARNING",
            details={"account_id": str(acc.id), "account_name": acc.name, "spc_u": acc.spc_u},
        )
    return _serialize_account_row(
        acc,
        effective_plan=effective,
        user_default_daily_quota=def_quota,
        user_default_perf_range=def_range,
    )


async def _load_sync_max_concurrency(session: AsyncSession, user_id: uuid.UUID) -> int:
    rows = (
        await session.execute(
            select(UserSetting.key, UserSetting.value_json).where(
                UserSetting.user_id == user_id,
                UserSetting.key.in_(("shopee.sync_max_concurrency", "sync.max_concurrency")),
            )
        )
    ).all()
    kv = {str(k): v for k, v in rows}
    raw = kv.get("shopee.sync_max_concurrency")
    if raw is None:
        raw = kv.get("sync.max_concurrency")
    if raw is None or isinstance(raw, bool):
        return 2
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return 2
    return max(1, min(4, val))


@router.post("/bulk-check", response_model=BulkCheckAccountsResponse)
async def bulk_check_accounts(
    payload: BulkCheckAccountsRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> BulkCheckAccountsResponse:
    uid = current_user.id
    async with with_tenant_tx(session, uid):
        sync_conc = await _load_sync_max_concurrency(session, uid)
    await session.commit()

    total_check = len(payload.account_ids)
    check_task_id = f"acc_bulk_check_{uuid.uuid4().hex[:8]}"
    done_check = 0
    check_errors: list[dict[str, Any]] = []

    async with track_task(
        uid,
        task_id=check_task_id,
        kind="account",
        label=f"Kiểm tra {total_check} tài khoản Shopee",
        detail=f"Đang kiểm tra 0/{total_check} tài khoản...",
        initial_progress=5,
        timeout_sec=600,
        enabled=total_check > 1,
    ) as chk_task:

        async def _check_one(work_session: AsyncSession, raw_id: str) -> BulkCheckItemResult:
            nonlocal done_check
            acc_uuid = _parse_uuid(raw_id)
            try:
                async with with_tenant_tx(work_session, uid):
                    acc = await _get_owned_account(work_session, uid, acc_uuid)
                res = await gateway.check_live(
                    work_session,
                    current_user,
                    acc,
                    target_machine_id=payload.target_machine_id,
                )
                status = cast(ShopeeCookieStatus, str(res.get("cookie_status") or "UNKNOWN"))
                async with with_tenant_tx(work_session, uid):
                    acc = await _get_owned_account(work_session, uid, acc_uuid)
                    prev_cookie_status = acc.cookie_status
                    acc.cookie_status = status
                    acc.cookie_error = str(res.get("cookie_error") or "")
                    acc.last_checked_at = datetime.now(UTC)
                    acc.updated_at = datetime.now(UTC)
                    acc_name_val = acc.name
                    acc_spc_u = acc.spc_u
                    acc_err_val = acc.cookie_error
                    await work_session.flush()
                await work_session.commit()
                if status in ("EXPIRED", "ERROR"):
                    check_errors.append(
                        {
                            "level": "WARNING" if status == "EXPIRED" else "ERROR",
                            "action_status": "COOKIE_EXPIRED" if status == "EXPIRED" else "FAILED",
                            "message": acc_err_val or f"Tài khoản '{acc_name_val}' (UID {acc_spc_u}) trạng thái {status}.",
                            "account_name": acc_name_val,
                        }
                    )
                if prev_cookie_status != "EXPIRED" and status == "EXPIRED":
                    await send_alert_webhook(
                        uid,
                        event="account.cookie_expired",
                        title=f"Cookie Shopee hết hạn ({acc_name_val})",
                        message=acc_err_val
                        or f"Tài khoản '{acc_name_val}' (UID {acc_spc_u}) đã chuyển sang trạng thái EXPIRED.",
                        level="WARNING",
                        details={"account_id": str(acc_uuid), "account_name": acc_name_val, "spc_u": acc_spc_u},
                    )
                item_res = BulkCheckItemResult(
                    account_id=str(acc_uuid),
                    ok=True,
                    cookie_status=status,
                    error=str(res.get("cookie_error") or ""),
                )
            except AppError as exc:
                check_errors.append(
                    {
                        "action_status": "FAILED",
                        "message": f"Kiểm tra tài khoản Shopee thất bại: {exc.message}",
                        "response_code": exc.status_code,
                    }
                )
                item_res = BulkCheckItemResult(
                    account_id=str(acc_uuid),
                    ok=False,
                    cookie_status="ERROR",
                    error=exc.message,
                )
            done_check += 1
            if total_check > 1 and done_check < total_check:
                pct = max(10, min(95, int((done_check / total_check) * 100)))
                await chk_task.update(
                    progress=pct,
                    detail=f"Đã kiểm tra {done_check}/{total_check} tài khoản...",
                )
            return item_res

        if len(payload.account_ids) <= 1 or sync_conc <= 1:
            results = [await _check_one(session, raw_id) for raw_id in payload.account_ids]
        else:
            sem = asyncio.Semaphore(sync_conc)
            factory = get_session_factory()

            async def _worker(raw_id: str) -> BulkCheckItemResult:
                async with sem, factory() as worker_session:
                    return await _check_one(worker_session, raw_id)

            results = list(await asyncio.gather(*(_worker(rid) for rid in payload.account_ids)))

        live_cnt = sum(1 for r in results if r.cookie_status == "LIVE")
        exp_cnt = sum(1 for r in results if r.cookie_status == "EXPIRED")
        err_cnt = sum(1 for r in results if not r.ok or r.cookie_status == "ERROR")
        summary_msg = (
            f"Kiểm tra hàng loạt {len(results)} tài khoản Shopee: "
            f"{live_cnt} hoạt động, {exp_cnt} hết hạn, {err_cnt} lỗi."
        )
        if live_cnt == 0 and err_cnt > 0:
            await chk_task.fail(summary_msg)
        else:
            await chk_task.complete(summary_msg)

    if total_check > 1:
        lvl = "SUCCESS" if (exp_cnt == 0 and err_cnt == 0) else ("ERROR" if live_cnt == 0 and err_cnt > 0 else "WARNING")
        await log_activity_batch(
            uid,
            area="account",
            summary_level=lvl,
            summary_action_status="SYNCED",
            summary_message=summary_msg,
            item_errors=check_errors,
        )
    elif check_errors:
        ce = check_errors[0]
        await log_activity(
            uid,
            area="account",
            level=str(ce.get("level") or "ERROR"),
            action_status=str(ce.get("action_status") or "FAILED"),
            message=str(ce.get("message") or "Kiểm tra tài khoản Shopee thất bại."),
            account_name=str(ce.get("account_name") or ""),
            response_code=ce.get("response_code"),
        )
    return BulkCheckAccountsResponse(checked_count=len(results), results=results)


@router.get("/{account_id}/detail", response_model=AccountDetailResponse)
async def get_account_detail(
    account_id: str,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> AccountDetailResponse:
    """Read-only detail for 5-tab Account Drawer (Device Tab is strictly read-only)."""
    acc_uuid = _parse_uuid(account_id)
    effective = await quota_guard.resolve_effective_plan(session, current_user)
    today = vn_today()

    async with with_tenant_tx(session, current_user.id):
        acc = await _get_owned_account(session, current_user.id, acc_uuid)
        def_quota, def_range = await _load_user_account_defaults(session, current_user.id)
        dp = (
            await session.execute(
                select(ShopeeDeviceProfile).where(
                    ShopeeDeviceProfile.user_id == current_user.id,
                    ShopeeDeviceProfile.profile_name == acc.device_profile_name,
                )
            )
        ).scalar_one_or_none()
        pub_cnt = (
            await session.execute(
                select(UsageDailyAccount.publish_count).where(
                    UsageDailyAccount.user_id == current_user.id,
                    UsageDailyAccount.account_id == acc.id,
                    UsageDailyAccount.usage_date == today,
                )
            )
        ).scalar_one_or_none() or 0
        pend_cnt = (
            await session.execute(
                select(func.count(PublishJob.id)).where(
                    PublishJob.user_id == current_user.id,
                    PublishJob.account_id == acc.id,
                    PublishJob.target_date == today,
                    PublishJob.status.in_(ACTIVE_PUBLISH_STATUSES),
                )
            )
        ).scalar_one() or 0

    row = _serialize_account_row(
        acc,
        effective_plan=effective,
        user_default_daily_quota=def_quota,
        user_default_perf_range=def_range,
        published_today=int(pub_cnt),
        scheduled_pending=int(pend_cnt),
    )
    b1_len = int(dp.b1_len) if dp is not None else 76
    device = DeviceProfileReadOnly(
        profile_name=acc.device_profile_name,
        hw_model=dp.hw_model if dp is not None else acc.device_model,
        android_id=dp.android_id if dp is not None else acc.device_android_id,
        b1_len=b1_len,
        is_3layer_76b=(b1_len == 76),
        read_only=True,
    )
    return AccountDetailResponse(
        account=row,
        device=device,
        permissions=dict(acc.permissions_json or {}),
        finance=dict(acc.finance_json or {}),
        perf_30d=dict(acc.perf_30d_json or {}),
        notifications_count=len(acc.notifications_json or []),
    )


@router.get("/{account_id}/performance", response_model=AccountPerformanceResponse)
async def get_account_performance(
    account_id: str,
    range_param: AccountPerfRange = Query(default="7d", alias="range"),
    refresh: bool = Query(default=False),
    target_machine_id: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> AccountPerformanceResponse:
    acc_uuid = _parse_uuid(account_id)
    async with with_tenant_tx(session, current_user.id):
        acc = await _get_owned_account(session, current_user.id, acc_uuid)

    if refresh:
        perf = await gateway.get_performance(
            session,
            current_user,
            acc,
            perf_range=range_param,
            target_machine_id=target_machine_id,
        )
        if range_param in ("7d", "30d"):
            async with with_tenant_tx(session, current_user.id):
                acc = await _get_owned_account(session, current_user.id, acc_uuid)
                merged = dict(acc.perf_30d_json or {})
                merged["orders_30d"] = perf["orders"]
                merged["clicks_30d"] = perf["clicks"]
                merged["gmv_30d"] = perf["gmv"]
                merged["est_commission_30d"] = perf["est_commission"]
                merged["net_commission_30d"] = perf["net_commission"]
                merged["latest_data_date"] = str(perf.get("latest_data_date") or "")
                merged["perf_range"] = range_param
                acc.perf_30d_json = merged
                acc.updated_at = datetime.now(UTC)
                await session.flush()
            await session.commit()
        return AccountPerformanceResponse(
            account_id=str(acc.id),
            range=range_param,
            orders=_safe_int(perf.get("orders"), 0),
            clicks=_safe_int(perf.get("clicks"), 0),
            gmv=_safe_float(perf.get("gmv"), 0.0),
            est_commission=_safe_float(perf.get("est_commission"), 0.0),
            net_commission=_safe_float(perf.get("net_commission"), 0.0),
            latest_data_date=str(perf.get("latest_data_date") or ""),
        )

    cached = acc.perf_30d_json if isinstance(acc.perf_30d_json, dict) else {}
    return AccountPerformanceResponse(
        account_id=str(acc.id),
        range=range_param,
        orders=_safe_int(cached.get("orders_30d"), 0),
        clicks=_safe_int(cached.get("clicks_30d"), 0),
        gmv=_safe_float(cached.get("gmv_30d"), 0.0),
        est_commission=_safe_float(cached.get("est_commission_30d"), 0.0),
        net_commission=_safe_float(cached.get("net_commission_30d"), 0.0),
        latest_data_date=str(cached.get("latest_data_date") or ""),
    )


@router.post("/{account_id}/mcn-reply", response_model=McnReplyResponse)
async def mcn_reply_endpoint(
    account_id: str,
    payload: McnReplyRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> McnReplyResponse:
    acc_uuid = _parse_uuid(account_id)
    async with with_tenant_tx(session, current_user.id):
        acc = await _get_owned_account(session, current_user.id, acc_uuid)
    res = await gateway.mcn_reply(
        session,
        current_user,
        acc,
        mcn_id=payload.mcn_id,
        request_id=payload.request_id,
        request_type=payload.request_type,
        is_accept=payload.is_accept,
        target_machine_id=payload.target_machine_id,
    )
    ok_reply = bool(res.get("ok"))
    await log_activity(
        current_user.id,
        area="account",
        level="SUCCESS" if ok_reply else "ERROR",
        action_status="UPDATED" if ok_reply else "FAILED",
        message=(
            f"Đã {'chấp nhận' if payload.is_accept else 'từ chối'} lời mời MCN #{payload.mcn_id} cho tài khoản '{acc.name}'."
            if ok_reply
            else f"Phản hồi lời mời MCN #{payload.mcn_id} thất bại cho tài khoản '{acc.name}'."
        ),
        account_name=acc.name,
        response_code=int(res.get("status_code") or 200),
    )
    return McnReplyResponse(
        ok=ok_reply,
        mcn_id=payload.mcn_id,
        request_id=payload.request_id,
        status_code=int(res.get("status_code") or 200),
    )


@router.get("/{account_id}/notifications", response_model=AccountNotificationsResponse)
async def get_account_notifications(
    account_id: str,
    refresh: bool = Query(default=False),
    limit: int = Query(default=10, ge=1, le=50),
    target_machine_id: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> AccountNotificationsResponse:
    acc_uuid = _parse_uuid(account_id)
    async with with_tenant_tx(session, current_user.id):
        acc = await _get_owned_account(session, current_user.id, acc_uuid)

    if refresh:
        res = await gateway.get_notifications(
            session,
            current_user,
            acc,
            limit=limit,
            target_machine_id=target_machine_id,
        )
        items_raw = res.get("items") or []
        unread_count = _safe_int(res.get("unread_count"), 0)
        async with with_tenant_tx(session, current_user.id):
            acc = await _get_owned_account(session, current_user.id, acc_uuid)
            acc.notifications_json = items_raw
            perf = dict(acc.perf_30d_json or {})
            perf["unread_notifications"] = unread_count
            acc.perf_30d_json = perf
            acc.updated_at = datetime.now(UTC)
            await session.flush()
        await session.commit()
    else:
        items_raw = list(acc.notifications_json or [])
        perf = acc.perf_30d_json if isinstance(acc.perf_30d_json, dict) else {}
        unread_count = _safe_int(perf.get("unread_notifications"), 0)

    items = [
        AccountNotificationItem(
            action_id=str(it.get("action_id") or ""),
            action_cate=_safe_int(it.get("action_cate"), 0),
            action_type=_safe_int(it.get("action_type"), 0),
            title=str(it.get("title") or ""),
            content=str(it.get("content") or ""),
            images=[str(x) for x in (it.get("images") or [])],
            createtime=_safe_int(it.get("createtime"), 0),
            is_unread=bool(it.get("is_unread")),
            url=str(it.get("url") or ""),
        )
        for it in items_raw
        if isinstance(it, dict)
    ]
    return AccountNotificationsResponse(account_id=str(acc.id), unread_count=unread_count, items=items)


@router.post("/{account_id}/notifications/mark-read", response_model=MarkNotificationsReadResponse)
async def mark_account_notifications_read(
    account_id: str,
    payload: MarkNotificationsReadRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> MarkNotificationsReadResponse:
    acc_uuid = _parse_uuid(account_id)
    async with with_tenant_tx(session, current_user.id):
        acc = await _get_owned_account(session, current_user.id, acc_uuid)

    res = await gateway.mark_notifications_read(
        session,
        current_user,
        acc,
        action_ids=payload.action_ids or None,
        category_data=payload.category_data or None,
        target_machine_id=payload.target_machine_id,
    )
    if res.get("ok"):
        async with with_tenant_tx(session, current_user.id):
            acc = await _get_owned_account(session, current_user.id, acc_uuid)
            notifs = [dict(n) for n in (acc.notifications_json or []) if isinstance(n, dict)]
            perf = dict(acc.perf_30d_json or {})

            if payload.action_ids:
                id_set = set(payload.action_ids)
                read_set = set(acc.notifications_read_ids_json or [])
                read_set.update(id_set)
                acc.notifications_read_ids_json = sorted(read_set)
                for n in notifs:
                    if str(n.get("action_id") or "") in id_set:
                        n["is_unread"] = False
                acc.notifications_json = notifs
                if notifs:
                    perf["unread_notifications"] = sum(1 for n in notifs if n.get("is_unread"))
            elif res.get("all_read"):
                for n in notifs:
                    n["is_unread"] = False
                acc.notifications_json = notifs
                perf["unread_notifications"] = 0
            else:
                marked_cats = set(res.get("marked_category_ids") or [])
                for n in notifs:
                    if _safe_int(n.get("action_cate"), 0) in marked_cats:
                        n["is_unread"] = False
                acc.notifications_json = notifs
                if notifs:
                    perf["unread_notifications"] = sum(1 for n in notifs if n.get("is_unread"))

            acc.perf_30d_json = perf
            acc.updated_at = datetime.now(UTC)
            await session.flush()
        await session.commit()

    marked = len(payload.action_ids) if payload.action_ids else int(res.get("marked_categories") or 0)
    return MarkNotificationsReadResponse(ok=bool(res.get("ok")), marked_count=marked)


@router.get("/{account_id}/videos", response_model=AccountVideosResponse)
async def list_account_videos_endpoint(
    account_id: str,
    refresh: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=100),
    page_context: str | None = Query(default=None),
    target_machine_id: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> AccountVideosResponse:
    acc_uuid = _parse_uuid(account_id)
    ctx = (page_context or "").strip()
    async with with_tenant_tx(session, current_user.id):
        acc = await _get_owned_account(session, current_user.id, acc_uuid)

    if refresh:
        res = await gateway.list_account_videos(
            session,
            current_user,
            acc,
            limit=min(limit, 50),
            page_context=ctx,
            target_machine_id=target_machine_id,
        )
        # When refreshing page 1 (empty cursor), persist into shopee_account_videos & update account cursors
        if ctx == "" and (res.get("ok") or res.get("videos")):
            now = datetime.now(UTC)
            async with with_tenant_tx(session, current_user.id):
                db_acc = await _get_owned_account(session, current_user.id, acc_uuid)
                await _upsert_account_videos_page1_tx(session, current_user.id, db_acc, res, now)
                db_acc.updated_at = now
                await session.flush()
            await session.commit()

        items = [
            AccountVideoItem(
                post_id=str(v["post_id"]),
                video_id=str(v.get("video_id") or ""),
                caption=str(v.get("caption") or ""),
                cover_url=str(v.get("cover_url") or ""),
                video_url=str(v.get("video_url") or ""),
                create_time=_safe_int(v.get("create_time"), 0),
                views=_safe_int(v.get("views"), 0),
                likes=_safe_int(v.get("likes"), 0),
                comments=_safe_int(v.get("comments"), 0),
                shares=_safe_int(v.get("shares"), 0),
                products_count=_safe_int(v.get("products_count"), 0),
            )
            for v in (res.get("videos") or [])
        ]
        return AccountVideosResponse(
            account_id=str(acc.id),
            items=items,
            has_more=bool(res.get("has_more")),
            page_context=str(res.get("page_context") or ""),
        )

    async with with_tenant_tx(session, current_user.id):
        rows = list(
            (
                await session.execute(
                    select(ShopeeAccountVideo)
                    .where(
                        ShopeeAccountVideo.user_id == current_user.id,
                        ShopeeAccountVideo.account_id == acc.id,
                    )
                    .order_by(ShopeeAccountVideo.posted_at.desc().nullslast(), ShopeeAccountVideo.synced_at.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
    items = [
        AccountVideoItem(
            post_id=str(v.post_id),
            video_id=str(v.video_id),
            caption=v.caption,
            cover_url=v.cover_url,
            video_url=v.video_url,
            create_time=_safe_int((v.stats_json or {}).get("create_time"), 0),
            views=_safe_int((v.stats_json or {}).get("views"), 0),
            likes=_safe_int((v.stats_json or {}).get("likes"), 0),
            comments=_safe_int((v.stats_json or {}).get("comments"), 0),
            shares=_safe_int((v.stats_json or {}).get("shares"), 0),
            products_count=v.products_count,
        )
        for v in rows
    ]
    return AccountVideosResponse(
        account_id=str(acc.id),
        items=items,
        has_more=acc.timeline_has_more,
        page_context=acc.timeline_next_cursor,
    )


@router.post("/{account_id}/videos/bulk-delete", response_model=BulkDeleteAccountVideosResponse)
async def bulk_delete_account_videos_endpoint(
    account_id: str,
    payload: BulkDeleteAccountVideosRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> BulkDeleteAccountVideosResponse:
    """Sequentially delete multiple channel videos on Shopee and remove succeeded rows under FORCE RLS."""
    acc_uuid = _parse_uuid(account_id)
    unique_post_ids: list[str] = []
    seen: set[str] = set()
    for raw_pid in payload.post_ids:
        clean = str(raw_pid).strip()
        if clean and clean not in seen:
            seen.add(clean)
            unique_post_ids.append(clean)
    if not unique_post_ids:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message="Cần chọn ít nhất 1 video hợp lệ để xóa.",
        )

    async with with_tenant_tx(session, current_user.id):
        acc = await _get_owned_account(session, current_user.id, acc_uuid)

    deleted_post_ids: list[str] = []
    failures: list[BulkDeleteAccountVideoFailure] = []
    del_errors: list[dict[str, Any]] = []
    total_req = len(unique_post_ids)
    uid = current_user.id
    acc_name = acc.name
    del_task_id = f"acc_del_vids_{acc_uuid.hex[:8]}"

    async with track_task(
        uid,
        task_id=del_task_id,
        kind="account",
        label=f"Xóa {total_req} video trên kênh {acc_name}",
        detail=f"Đang xóa 0/{total_req} video trên Shopee...",
        initial_progress=5,
        timeout_sec=600,
        enabled=total_req > 1,
    ) as del_task:
        for idx, post_id in enumerate(unique_post_ids):
            try:
                res = await gateway.delete_account_video(
                    session,
                    current_user,
                    acc,
                    post_id=post_id,
                    target_machine_id=payload.target_machine_id,
                )
                if res.get("ok"):
                    deleted_post_ids.append(post_id)
                else:
                    err_txt = str(res.get("error") or "Không thể xóa video trên Shopee.")
                    failures.append(BulkDeleteAccountVideoFailure(post_id=post_id, error=err_txt))
                    del_errors.append(
                        {
                            "action_status": "FAILED",
                            "message": f"Xóa video Shopee #{post_id} thất bại: {err_txt}",
                            "account_name": acc_name,
                            "video_id": post_id,
                        }
                    )
            except AppError as exc:
                failures.append(BulkDeleteAccountVideoFailure(post_id=post_id, error=exc.message))
                del_errors.append(
                    {
                        "action_status": "FAILED",
                        "message": f"Xóa video Shopee #{post_id} thất bại: {exc.message}",
                        "account_name": acc_name,
                        "video_id": post_id,
                        "response_code": exc.status_code,
                    }
                )
            except Exception as exc:
                failures.append(BulkDeleteAccountVideoFailure(post_id=post_id, error=str(exc)))
                del_errors.append(
                    {
                        "action_status": "FAILED",
                        "message": f"Xóa video Shopee #{post_id} thất bại: {exc}",
                        "account_name": acc_name,
                        "video_id": post_id,
                    }
                )

            if total_req > 1 and idx + 1 < total_req:
                pct = max(10, min(95, int(((idx + 1) / total_req) * 100)))
                await del_task.update(
                    progress=pct,
                    detail=f"Đã xử lý {idx + 1}/{total_req} video ({len(deleted_post_ids)} đã xóa, {len(failures)} lỗi)...",
                )

            if idx < total_req - 1 and _BULK_DELETE_PACE_SEC > 0:
                await asyncio.sleep(_BULK_DELETE_PACE_SEC)

        if deleted_post_ids:
            now = datetime.now(UTC)
            async with with_tenant_tx(session, uid):
                await session.execute(
                    delete(ShopeeAccountVideo).where(
                        ShopeeAccountVideo.user_id == uid,
                        ShopeeAccountVideo.account_id == acc_uuid,
                        ShopeeAccountVideo.post_id.in_(deleted_post_ids),
                    )
                )
                db_acc = await _get_owned_account(session, uid, acc_uuid)
                perf = dict(db_acc.perf_30d_json or {})
                prev_cnt = _safe_int(perf.get("channel_video_count"), 0)
                perf["channel_video_count"] = max(0, prev_cnt - len(deleted_post_ids))
                db_acc.perf_30d_json = perf
                db_acc.updated_at = now
                await session.flush()
            await session.commit()

        del_summary = f"Xóa hàng loạt {total_req} video trên kênh '{acc_name}': {len(deleted_post_ids)} thành công, {len(failures)} lỗi."
        if len(deleted_post_ids) == 0 and len(failures) > 0:
            await del_task.fail(del_summary)
        else:
            await del_task.complete(del_summary)

    lvl = "SUCCESS" if not failures else ("ERROR" if not deleted_post_ids else "WARNING")
    await log_activity_batch(
        uid,
        area="account",
        summary_level=lvl,
        summary_action_status="DELETED" if deleted_post_ids else "FAILED",
        summary_message=del_summary,
        item_errors=del_errors,
        account_name=acc_name,
    )
    return BulkDeleteAccountVideosResponse(
        account_id=str(acc_uuid),
        requested=total_req,
        deleted_count=len(deleted_post_ids),
        failed_count=len(failures),
        deleted_post_ids=deleted_post_ids,
        failures=failures,
    )


@router.delete("/{account_id}/videos/{post_id:path}", response_model=DeleteAccountVideoResponse)
async def delete_account_video_endpoint(
    account_id: str,
    post_id: str,
    target_machine_id: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    gateway: ShopeeGateway = Depends(get_gateway_dep),
) -> DeleteAccountVideoResponse:
    acc_uuid = _parse_uuid(account_id)
    async with with_tenant_tx(session, current_user.id):
        acc = await _get_owned_account(session, current_user.id, acc_uuid)
    res = await gateway.delete_account_video(
        session,
        current_user,
        acc,
        post_id=post_id,
        target_machine_id=target_machine_id,
    )
    if res.get("ok"):
        async with with_tenant_tx(session, current_user.id):
            existing = (
                await session.execute(
                    select(ShopeeAccountVideo).where(
                        ShopeeAccountVideo.user_id == current_user.id,
                        ShopeeAccountVideo.account_id == acc.id,
                        ShopeeAccountVideo.post_id == post_id,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                await session.delete(existing)
            db_acc = await _get_owned_account(session, current_user.id, acc_uuid)
            perf = dict(db_acc.perf_30d_json or {})
            prev_cnt = _safe_int(perf.get("channel_video_count"), 0)
            perf["channel_video_count"] = max(0, prev_cnt - 1)
            db_acc.perf_30d_json = perf
            await session.flush()
        await session.commit()
    ok_del = bool(res.get("ok"))
    await log_activity(
        current_user.id,
        area="account",
        level="INFO" if ok_del else "ERROR",
        action_status="DELETED" if ok_del else "FAILED",
        message=(
            f"Đã xóa video Shopee #{post_id} trên kênh '{acc.name}'."
            if ok_del
            else f"Xóa video Shopee #{post_id} trên kênh '{acc.name}' thất bại: {res.get('error') or 'Không xác định.'}"
        ),
        account_name=acc.name,
        video_id=post_id,
    )
    return DeleteAccountVideoResponse(
        ok=ok_del,
        account_id=str(acc.id),
        post_id=post_id,
        error=str(res.get("error") or ""),
    )
