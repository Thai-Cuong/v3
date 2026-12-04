"""Shopee account serialization, defaults, ownership lookup, and timeline page-1 upsert helpers."""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime
from typing import Any, cast
from urllib.parse import unquote, urlparse

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.parsers import safe_float, safe_int
from app.core.quota import EffectivePlan
from app.core.security import decrypt_secret
from app.models.publishing import UserSetting
from app.models.shopee import ShopeeAccount, ShopeeAccountVideo
from app.schemas.accounts import (
    AccountCustomOverrides,
    AccountPerfRange,
    EgressMode,
    ProxyStatus,
    ShopeeAccountRow,
    ShopeeCookieStatus,
    ShopeeNoCartPolicy,
    ShopeePaymentStatus,
)


def parse_account_uuid(raw_id: str, label: str = "account_id") -> uuid.UUID:
    try:
        return uuid.UUID(raw_id)
    except ValueError as exc:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message=f"{label} không phải UUID hợp lệ.",
        ) from exc


def derive_signer_seed_id(spc_u: str) -> int:
    """Derive a deterministic positive 32-bit int seed_id in [1, 2_147_483_647] matching pool_server."""
    digest = hashlib.sha256(f"spc_u:{spc_u}".encode()).digest()
    val = int.from_bytes(digest[:4], "big") % 2_147_483_647
    return val if val >= 1 else 1


def format_proxy_display(proxy_url_enc: bytes | None) -> str:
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


mask_proxy_display = format_proxy_display


async def get_owned_account(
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


async def load_user_account_defaults(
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
            q = safe_int(kv[q_key], 0)
            if q > 0:
                default_quota = q
                break

    default_range: AccountPerfRange = "7d"
    for r_key in ("accounts.default_perf_range", "accounts.perf_range"):
        if r_key in kv and kv[r_key] in ("2d", "yesterday", "7d", "30d"):
            default_range = cast(AccountPerfRange, kv[r_key])
            break

    return default_quota, default_range


async def upsert_account_videos_page1_tx(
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
    perf["channel_total_views"] = safe_int(timeline.get("total_views"), 0)
    perf["channel_total_likes"] = safe_int(timeline.get("total_likes"), 0)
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


def serialize_account_row(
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

    return ShopeeAccountRow(
        id=str(acc.id),
        name=acc.name,
        region="VN",
        notes=acc.notes,
        enabled=acc.enabled,
        requires_approval=acc.requires_approval,
        min_interval_sec=acc.min_interval_sec,
        spc_u=str(acc.spc_u),
        has_spc_st=acc.has_spc_st,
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
        proxy_url=format_proxy_display(acc.proxy_url_enc) if egress_mode == "proxy" else "",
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
        affiliate_item_cnt=safe_int(perms.get("affiliate_item_cnt"), 0),
        max_post_duration=perms.get("max_post_duration"),
        precheck_ready=perms.get("precheck_ready"),
        risk_flag=safe_int(perms.get("risk_flag"), 0),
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
        mcn_fee_rate=safe_float(fin.get("mcn_fee_rate"), 0.0),
        mcn_end_at=str(fin.get("mcn_end_at") or ""),
        mcn_left_days=fin.get("mcn_left_days"),
        mcn_pending_count=safe_int(fin.get("mcn_pending_count"), 0),
        channel_video_count=safe_int(perf.get("channel_video_count"), 0),
        channel_total_views=safe_int(perf.get("channel_total_views"), 0),
        channel_total_likes=safe_int(perf.get("channel_total_likes"), 0),
        timeline_next_cursor=acc.timeline_next_cursor,
        timeline_has_more=acc.timeline_has_more,
        orders_30d=safe_int(perf.get("orders_30d"), 0),
        clicks_30d=safe_int(perf.get("clicks_30d"), 0),
        gmv_30d=safe_float(perf.get("gmv_30d"), 0.0),
        est_commission_30d=safe_float(perf.get("est_commission_30d"), 0.0),
        net_commission_30d=safe_float(perf.get("net_commission_30d"), 0.0),
        unread_notifications=safe_int(perf.get("unread_notifications"), 0),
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
