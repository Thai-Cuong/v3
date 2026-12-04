"""Atomic QuotaGuard with Reserve & Refund, plan_expires_at fallback, VN timezone reset, and target_date D checks."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_initialized_session_factory, with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.models.auth import Plan, User
from app.models.desktop import DesktopDevice
from app.models.publishing import PublishJob
from app.models.quota import ApiUsageLedger, UsageDaily, UsageDailyAccount
from app.models.shopee import ShopeeAccount
from app.models.tiktok import TiktokChannel

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
ACTIVE_PUBLISH_STATUSES = ("SCHEDULED", "PREPARING_MIX", "READY", "RUNNING", "RETRY_WAIT")

DEFAULT_EXTRA_LIMITS_BY_PLAN: dict[str, dict[str, int]] = {
    "free": {"max_new_channels_per_day": 3, "tiktok_crawl_cooldown_sec": 180, "tiktok_crawls_per_hour": 10},
    "vip1": {"max_new_channels_per_day": 10, "tiktok_crawl_cooldown_sec": 180, "tiktok_crawls_per_hour": 20},
    "vip2": {"max_new_channels_per_day": 25, "tiktok_crawl_cooldown_sec": 120, "tiktok_crawls_per_hour": 40},
    "vip3": {"max_new_channels_per_day": 50, "tiktok_crawl_cooldown_sec": 60, "tiktok_crawls_per_hour": 60},
}
FALLBACK_EXTRA_LIMITS: dict[str, int] = {
    "max_new_channels_per_day": 3,
    "tiktok_crawl_cooldown_sec": 180,
    "tiktok_crawls_per_hour": 10,
}
CUSTOM_LIMIT_KEYS: tuple[str, ...] = (
    "max_shopee_accounts",
    "daily_publish_per_account",
    "daily_api_units_limit",
    "max_tiktok_channels",
    "max_desktop_devices",
    "max_new_channels_per_day",
    "tiktok_crawls_per_hour",
)


def extract_plan_extra_limits(plan_code: str, raw_extra: Any) -> dict[str, int]:
    defaults = DEFAULT_EXTRA_LIMITS_BY_PLAN.get(plan_code, FALLBACK_EXTRA_LIMITS)
    src = raw_extra if isinstance(raw_extra, dict) else {}

    def _pick(key: str, *, allow_zero: bool = False) -> int:
        val = src.get(key)
        if isinstance(val, bool) or val is None:
            return defaults[key]
        try:
            iv = int(val)
        except (TypeError, ValueError):
            return defaults[key]
        if allow_zero:
            return iv if iv >= 0 else defaults[key]
        return iv if iv > 0 else defaults[key]

    return {
        "max_new_channels_per_day": _pick("max_new_channels_per_day"),
        "tiktok_crawl_cooldown_sec": _pick("tiktok_crawl_cooldown_sec", allow_zero=True),
        "tiktok_crawls_per_hour": _pick("tiktok_crawls_per_hour"),
    }


def extract_plan_duration_days(raw_extra: Any) -> int | None:
    """Return positive duration in days for a plan, or None when unlimited (permanent)."""
    if not isinstance(raw_extra, dict):
        return None
    val = raw_extra.get("duration_days")
    if isinstance(val, bool) or val is None:
        return None
    try:
        iv = int(val)
    except (TypeError, ValueError):
        return None
    return iv if iv > 0 else None


def sanitize_custom_limits(raw_custom: Any) -> dict[str, int]:
    if not isinstance(raw_custom, dict):
        return {}
    clean: dict[str, int] = {}
    for key in CUSTOM_LIMIT_KEYS:
        val = raw_custom.get(key)
        if isinstance(val, bool) or val is None:
            continue
        try:
            iv = int(val)
        except (TypeError, ValueError):
            continue
        if iv > 0:
            clean[key] = iv
    return clean


def vn_now() -> datetime:
    return datetime.now(VN_TZ)


def vn_today() -> date:
    return vn_now().date()


def vn_date_of(dt_or_date: datetime | date) -> date:
    if isinstance(dt_or_date, datetime):
        if dt_or_date.tzinfo is None:
            dt_or_date = dt_or_date.replace(tzinfo=UTC)
        return dt_or_date.astimezone(VN_TZ).date()
    return dt_or_date


def next_vn_midnight_iso(ref_date: date | None = None) -> str:
    base_date = ref_date or vn_today()
    next_day = base_date + timedelta(days=1)
    midnight = datetime.combine(next_day, time.min, tzinfo=VN_TZ)
    return midnight.isoformat()


@dataclass(frozen=True)
class EffectivePlan:
    plan_code: str
    effective_plan_code: str
    display_name: str
    plan_expired: bool
    plan_expires_at: datetime | None
    max_shopee_accounts: int
    daily_publish_per_account: int
    daily_api_units_limit: int
    max_tiktok_channels: int
    max_desktop_devices: int
    max_new_channels_per_day: int = 3
    tiktok_crawl_cooldown_sec: int = 180
    tiktok_crawls_per_hour: int = 10
    duration_days: int | None = None
    hard_expired: bool = False
    custom_limits: dict[str, int] = field(default_factory=dict)


@dataclass
class QuotaReservation:
    user_id: uuid.UUID
    usage_date: date
    provider: Literal["tiktok", "shopee"]
    action: str
    is_signed: bool
    account_id: uuid.UUID | None
    units: int
    committed: bool = False
    refunded: bool = False


@asynccontextmanager
async def _independent_quota_session(
    caller_session: AsyncSession | None,
) -> AsyncIterator[tuple[AsyncSession, bool]]:
    """Open a short independent DB session whenever the app session factory is initialized.

    Guarantees quota reservations, ledger entries, refunds, and publish counts commit
    immediately without holding row locks across outbound I/O and regardless of whether
    the caller's request handler commits its session (e.g. GET endpoints).
    Falls back to `caller_session` only when tests inject a mock/isolated session without
    an initialized factory.
    """
    factory = get_initialized_session_factory()
    if factory is not None and (caller_session is None or isinstance(caller_session, AsyncSession)):
        async with factory() as q_session:
            yield q_session, True
        return
    if caller_session is None:
        raise RuntimeError("No database session or initialized session factory available for QuotaGuard.")
    yield caller_session, False


class QuotaGuard:
    """Enforces atomic daily API request limits, Reserve & Refund, VIP expiry fallback, and target_date publish slots."""

    async def resolve_effective_plan(
        self,
        session: AsyncSession,
        user: User,
        *,
        now_utc: datetime | None = None,
    ) -> EffectivePlan:
        was_in_tx = session.in_transaction()
        try:
            now = now_utc or datetime.now(UTC)

            effective_user = user
            if user not in session.dirty and user not in session.new:
                db_user = await session.get(User, user.id, populate_existing=True)
                if db_user is not None:
                    effective_user = db_user

            has_past_expiry = (
                effective_user.plan_expires_at is not None
                and effective_user.plan_expires_at < now
            )
            is_expired = has_past_expiry
            hard_expired = has_past_expiry and effective_user.plan_code == "free"
            effective_code = "free" if is_expired else effective_user.plan_code

            plan = await session.get(Plan, effective_code, populate_existing=True)
            if plan is None:
                plan = await session.get(Plan, "free", populate_existing=True)
            if plan is None:
                raise AppError(
                    status_code=500,
                    code=ErrorCode.INTERNAL_ERROR,
                    message="Không tìm thấy cấu hình gói dịch vụ trong hệ thống.",
                )

            raw_extra = getattr(plan, "extra_limits_json", None)
            extra = extract_plan_extra_limits(plan.code, raw_extra)
            duration_days = extract_plan_duration_days(raw_extra)
            overrides = (
                {}
                if is_expired
                else sanitize_custom_limits(getattr(effective_user, "custom_limits_json", None))
            )

            result = EffectivePlan(
                plan_code=effective_user.plan_code,
                effective_plan_code=plan.code,
                display_name=plan.display_name,
                plan_expired=is_expired,
                plan_expires_at=effective_user.plan_expires_at,
                max_shopee_accounts=overrides.get("max_shopee_accounts", plan.max_shopee_accounts),
                daily_publish_per_account=overrides.get(
                    "daily_publish_per_account", plan.daily_publish_per_account
                ),
                daily_api_units_limit=overrides.get("daily_api_units_limit", plan.daily_api_units_limit),
                max_tiktok_channels=overrides.get("max_tiktok_channels", plan.max_tiktok_channels),
                max_desktop_devices=overrides.get("max_desktop_devices", plan.max_desktop_devices),
                max_new_channels_per_day=overrides.get(
                    "max_new_channels_per_day", extra["max_new_channels_per_day"]
                ),
                tiktok_crawl_cooldown_sec=extra["tiktok_crawl_cooldown_sec"],
                tiktok_crawls_per_hour=overrides.get(
                    "tiktok_crawls_per_hour", extra["tiktok_crawls_per_hour"]
                ),
                duration_days=duration_days,
                hard_expired=hard_expired,
                custom_limits=overrides,
            )
            if not was_in_tx and session.in_transaction():
                await session.commit()
            return result
        except Exception:
            if not was_in_tx and session.in_transaction():
                await session.rollback()
            raise

    async def reserve_api_unit(
        self,
        session: AsyncSession,
        user: User,
        *,
        provider: Literal["tiktok", "shopee"],
        action: str,
        is_signed: bool = False,
        account_id: uuid.UUID | None = None,
        units: int = 1,
        usage_date: date | None = None,
    ) -> QuotaReservation:
        if units <= 0:
            raise ValueError("units must be positive")
        if provider not in ("tiktok", "shopee"):
            raise ValueError(f"Unsupported provider: {provider}")

        async with _independent_quota_session(session) as (q_session, is_independent):
            was_in_tx = False if is_independent else q_session.in_transaction()
            try:
                effective = await self.resolve_effective_plan(q_session, user)
                if effective.hard_expired:
                    raise AppError(
                        status_code=403,
                        code=ErrorCode.PLAN_EXPIRED,
                        message="Gói dịch vụ của bạn đã hết hạn sử dụng. Vui lòng liên hệ quản trị viên để gia hạn.",
                        details={
                            "plan_code": effective.plan_code,
                            "plan_expired": True,
                        },
                    )
                target_day = usage_date or vn_today()

                async with with_tenant_tx(q_session, user.id):
                    await q_session.execute(
                        text(
                            """
                            INSERT INTO usage_daily (
                                user_id, usage_date, tiktok_requests_used,
                                shopee_requests_used, shopee_signs_used, publish_total_used
                            )
                            VALUES (:uid, :d, 0, 0, 0, 0)
                            ON CONFLICT (user_id, usage_date) DO NOTHING
                            """
                        ),
                        {"uid": user.id, "d": target_day},
                    )
                    row = (
                        await q_session.execute(
                            text(
                                """
                                SELECT tiktok_requests_used, shopee_requests_used, shopee_signs_used
                                FROM usage_daily
                                WHERE user_id = :uid AND usage_date = :d
                                FOR UPDATE
                                """
                            ),
                            {"uid": user.id, "d": target_day},
                        )
                    ).mappings().one()

                    tiktok_used = int(row["tiktok_requests_used"])
                    shopee_used = int(row["shopee_requests_used"])

                    if provider == "tiktok":
                        # Wave 8 Pillar 2: TikTok calls are tracked for Admin analytics ONLY and never deducted
                        # or blocked against `daily_api_units_limit` (protected by 3 Redis Fair-Use gates instead).
                        await q_session.execute(
                            text(
                                """
                                UPDATE usage_daily
                                SET tiktok_requests_used = tiktok_requests_used + :units,
                                    updated_at = NOW()
                                WHERE user_id = :uid AND usage_date = :d
                                """
                            ),
                            {"units": units, "uid": user.id, "d": target_day},
                        )
                    else:
                        if shopee_used + units > effective.daily_api_units_limit:
                            raise AppError(
                                status_code=429,
                                code=ErrorCode.API_QUOTA_EXCEEDED,
                                message="Bạn đã dùng hết hạn mức lượt gọi Shopee trong ngày hôm nay.",
                                details={
                                    "tiktok_used": tiktok_used,
                                    "shopee_used": shopee_used,
                                    "total_used": shopee_used,
                                    "limit": effective.daily_api_units_limit,
                                    "reset_at": next_vn_midnight_iso(target_day),
                                    "plan_expired": effective.plan_expired,
                                },
                            )
                        sign_inc = units if is_signed else 0
                        await q_session.execute(
                            text(
                                """
                                UPDATE usage_daily
                                SET shopee_requests_used = shopee_requests_used + :units,
                                    shopee_signs_used = shopee_signs_used + :sign_inc,
                                    updated_at = NOW()
                                WHERE user_id = :uid AND usage_date = :d
                                """
                            ),
                            {"units": units, "sign_inc": sign_inc, "uid": user.id, "d": target_day},
                        )

                if not was_in_tx and q_session.in_transaction():
                    await q_session.commit()
            except Exception:
                if not was_in_tx and q_session.in_transaction():
                    await q_session.rollback()
                raise

        return QuotaReservation(
            user_id=user.id,
            usage_date=target_day,
            provider=provider,
            action=action,
            is_signed=is_signed if provider == "shopee" else False,
            account_id=account_id,
            units=units,
        )

    async def commit_ledger(
        self,
        session: AsyncSession,
        reservation: QuotaReservation,
        *,
        status_code: int | None = None,
        latency_ms: int | None = None,
    ) -> None:
        if reservation.refunded or reservation.committed:
            return
        async with _independent_quota_session(session) as (q_session, is_independent):
            was_in_tx = False if is_independent else q_session.in_transaction()
            try:
                async with with_tenant_tx(q_session, reservation.user_id):
                    entry = ApiUsageLedger(
                        user_id=reservation.user_id,
                        usage_date=reservation.usage_date,
                        provider=reservation.provider,
                        action=reservation.action,
                        is_signed=reservation.is_signed,
                        account_id=reservation.account_id,
                        units=reservation.units,
                        status_code=status_code,
                        latency_ms=latency_ms,
                    )
                    q_session.add(entry)
                    await q_session.flush()
                if not was_in_tx and q_session.in_transaction():
                    await q_session.commit()
            except Exception:
                if not was_in_tx and q_session.in_transaction():
                    await q_session.rollback()
                raise
        reservation.committed = True

    async def refund(
        self,
        session: AsyncSession,
        reservation: QuotaReservation,
    ) -> None:
        """Atomically refund a reserved API unit when an internal error occurred before egress."""
        if reservation.refunded or reservation.committed:
            return
        async with _independent_quota_session(session) as (q_session, is_independent):
            was_in_tx = False if is_independent else q_session.in_transaction()
            try:
                async with with_tenant_tx(q_session, reservation.user_id):
                    if reservation.provider == "tiktok":
                        await q_session.execute(
                            text(
                                """
                                UPDATE usage_daily
                                SET tiktok_requests_used = GREATEST(tiktok_requests_used - :units, 0),
                                    updated_at = NOW()
                                WHERE user_id = :uid AND usage_date = :d
                                """
                            ),
                            {"units": reservation.units, "uid": reservation.user_id, "d": reservation.usage_date},
                        )
                    else:
                        sign_dec = reservation.units if reservation.is_signed else 0
                        await q_session.execute(
                            text(
                                """
                                UPDATE usage_daily
                                SET shopee_requests_used = GREATEST(shopee_requests_used - :units, 0),
                                    shopee_signs_used = GREATEST(shopee_signs_used - :sign_dec, 0),
                                    updated_at = NOW()
                                WHERE user_id = :uid AND usage_date = :d
                                """
                            ),
                            {
                                "units": reservation.units,
                                "sign_dec": sign_dec,
                                "uid": reservation.user_id,
                                "d": reservation.usage_date,
                            },
                        )
                if not was_in_tx and q_session.in_transaction():
                    await q_session.commit()
            except Exception:
                if not was_in_tx and q_session.in_transaction():
                    await q_session.rollback()
                raise
        reservation.refunded = True

    async def check_publish_quota_for_date(
        self,
        session: AsyncSession,
        user: User,
        account_id: uuid.UUID,
        scheduled_at_or_date: datetime | date,
        *,
        account_daily_quota: int | None = None,
        user_setting_daily_quota: int | None = None,
    ) -> tuple[int, int, date]:
        """Validate publish slot availability for `target_date` D (future-day aware, anti-delete-bypass)."""
        was_in_tx = session.in_transaction()
        try:
            effective = await self.resolve_effective_plan(session, user)
            if effective.hard_expired:
                raise AppError(
                    status_code=403,
                    code=ErrorCode.PLAN_EXPIRED,
                    message="Gói dịch vụ của bạn đã hết hạn sử dụng. Vui lòng liên hệ quản trị viên để gia hạn.",
                    details={
                        "account_id": str(account_id),
                        "plan_code": effective.plan_code,
                        "plan_expired": True,
                    },
                )
            target_day = vn_date_of(scheduled_at_or_date)

            configured = account_daily_quota if account_daily_quota is not None else user_setting_daily_quota
            effective_limit = (
                min(configured, effective.daily_publish_per_account)
                if configured is not None and configured > 0
                else effective.daily_publish_per_account
            )

            async with with_tenant_tx(session, user.id):
                # Serialize concurrent publish scheduling / rescheduling for the same (account_id, target_date)
                # until the caller's transaction commits the PublishJob insert/update (AUD-039).
                lock_key = f"pub_quota:{account_id}:{target_day.isoformat()}"
                await session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
                    {"lock_key": lock_key},
                )

                if effective.plan_expired:
                    first_acc_id = (
                        await session.execute(
                            select(ShopeeAccount.id)
                            .where(
                                ShopeeAccount.user_id == user.id,
                                ShopeeAccount.archived_at.is_(None),
                                ShopeeAccount.enabled.is_(True),
                            )
                            .order_by(ShopeeAccount.created_at.asc())
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    if first_acc_id is not None and first_acc_id != account_id:
                        raise AppError(
                            status_code=403,
                            code=ErrorCode.PLAN_EXPIRED,
                            message="Gói VIP đã hết hạn. Chỉ tài khoản đầu tiên được đăng theo giới hạn gói Dùng thử.",
                            details={
                                "account_id": str(account_id),
                                "allowed_account_id": str(first_acc_id),
                                "plan_expired": True,
                            },
                        )

                published_count = (
                    await session.execute(
                        select(UsageDailyAccount.publish_count).where(
                            UsageDailyAccount.user_id == user.id,
                            UsageDailyAccount.account_id == account_id,
                            UsageDailyAccount.usage_date == target_day,
                        )
                    )
                ).scalar_one_or_none() or 0

                pending_count = (
                    await session.execute(
                        select(func.count(PublishJob.id)).where(
                            PublishJob.user_id == user.id,
                            PublishJob.account_id == account_id,
                            PublishJob.target_date == target_day,
                            PublishJob.status.in_(ACTIVE_PUBLISH_STATUSES),
                        )
                    )
                ).scalar_one() or 0

            used_or_reserved = int(published_count) + int(pending_count)
            if used_or_reserved >= effective_limit:
                raise AppError(
                    status_code=429,
                    code=ErrorCode.PUBLISH_QUOTA_EXCEEDED,
                    message=f"Tài khoản Shopee đã đạt giới hạn đăng bài cho ngày {target_day.isoformat()}.",
                    details={
                        "account_id": str(account_id),
                        "target_date": target_day.isoformat(),
                        "used": used_or_reserved,
                        "limit": effective_limit,
                        "reset_at": next_vn_midnight_iso(target_day),
                        "plan_expired": effective.plan_expired,
                    },
                )
            if not was_in_tx and session.in_transaction():
                await session.commit()
            return (used_or_reserved, effective_limit, target_day)
        except Exception:
            if not was_in_tx and session.in_transaction():
                await session.rollback()
            raise

    async def record_publish_success(
        self,
        session: AsyncSession,
        user_id: uuid.UUID,
        account_id: uuid.UUID,
        target_date: date | None = None,
    ) -> None:
        day = target_date or vn_today()
        async with _independent_quota_session(session) as (q_session, is_independent):
            was_in_tx = False if is_independent else q_session.in_transaction()
            try:
                async with with_tenant_tx(q_session, user_id):
                    await q_session.execute(
                        text(
                            """
                            INSERT INTO usage_daily_accounts (user_id, account_id, usage_date, publish_count)
                            VALUES (:uid, :acc, :d, 1)
                            ON CONFLICT (user_id, account_id, usage_date)
                            DO UPDATE SET publish_count = usage_daily_accounts.publish_count + 1,
                                          updated_at = NOW()
                            """
                        ),
                        {"uid": user_id, "acc": account_id, "d": day},
                    )
                    await q_session.execute(
                        text(
                            """
                            INSERT INTO usage_daily (
                                user_id, usage_date, tiktok_requests_used,
                                shopee_requests_used, shopee_signs_used, publish_total_used
                            )
                            VALUES (:uid, :d, 0, 0, 0, 1)
                            ON CONFLICT (user_id, usage_date)
                            DO UPDATE SET publish_total_used = usage_daily.publish_total_used + 1,
                                          updated_at = NOW()
                            """
                        ),
                        {"uid": user_id, "d": day},
                    )
                if not was_in_tx and q_session.in_transaction():
                    await q_session.commit()
            except Exception:
                if not was_in_tx and q_session.in_transaction():
                    await q_session.rollback()
                raise

    async def get_user_quota_snapshot(self, session: AsyncSession, user: User) -> dict[str, Any]:
        was_in_tx = session.in_transaction()
        try:
            effective = await self.resolve_effective_plan(session, user)
            today = vn_today()

            async with with_tenant_tx(session, user.id):
                usage_row = (
                    await session.execute(
                        select(UsageDaily).where(
                            UsageDaily.user_id == user.id,
                            UsageDaily.usage_date == today,
                        )
                    )
                ).scalar_one_or_none()

                accounts_used = (
                    await session.execute(
                        select(func.count(ShopeeAccount.id)).where(
                            ShopeeAccount.user_id == user.id,
                            ShopeeAccount.archived_at.is_(None),
                        )
                    )
                ).scalar_one() or 0

                channels_used = (
                    await session.execute(
                        select(func.count(TiktokChannel.id)).where(
                            TiktokChannel.user_id == user.id,
                            TiktokChannel.archived_at.is_(None),
                        )
                    )
                ).scalar_one() or 0

                devices_used = (
                    await session.execute(
                        select(func.count(DesktopDevice.id)).where(DesktopDevice.user_id == user.id)
                    )
                ).scalar_one() or 0

            if not was_in_tx and session.in_transaction():
                await session.commit()
        except Exception:
            if not was_in_tx and session.in_transaction():
                await session.rollback()
            raise

        tiktok_used = int(usage_row.tiktok_requests_used) if usage_row else 0
        shopee_used = int(usage_row.shopee_requests_used) if usage_row else 0
        signs_used = int(usage_row.shopee_signs_used) if usage_row else 0
        publish_used = int(usage_row.publish_total_used) if usage_row else 0

        return {
            "plan_code": effective.plan_code,
            "effective_plan_code": effective.effective_plan_code,
            "plan_display_name": effective.display_name,
            "plan_expired": effective.plan_expired,
            "plan_expires_at": effective.plan_expires_at,
            "max_shopee_accounts": effective.max_shopee_accounts,
            "shopee_accounts_used": int(accounts_used),
            "daily_publish_per_account": effective.daily_publish_per_account,
            "max_tiktok_channels": effective.max_tiktok_channels,
            "tiktok_channels_used": int(channels_used),
            "max_desktop_devices": effective.max_desktop_devices,
            "desktop_devices_used": int(devices_used),
            "tiktok_requests_used": tiktok_used,
            "shopee_requests_used": shopee_used,
            "shopee_signs_used": signs_used,
            "total_api_units_used": shopee_used,
            "daily_api_units_limit": effective.daily_api_units_limit,
            "max_new_channels_per_day": effective.max_new_channels_per_day,
            "tiktok_crawl_cooldown_sec": effective.tiktok_crawl_cooldown_sec,
            "tiktok_crawls_per_hour": effective.tiktok_crawls_per_hour,
            "publish_total_used": publish_used,
            "reset_at": next_vn_midnight_iso(today),
        }


quota_guard = QuotaGuard()
