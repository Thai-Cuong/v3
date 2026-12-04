"""Plan fair-use limit extraction, custom limit sanitization, VN timezone helpers, and dataclasses."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from app.core.constants import ACTIVE_PUBLISH_STATUSES

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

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

# Includes `tiktok_crawl_cooldown_sec` (allows 0 to disable per-channel cooldown for specific customers)
CUSTOM_LIMIT_KEYS: tuple[str, ...] = (
    "max_shopee_accounts",
    "daily_publish_per_account",
    "daily_api_units_limit",
    "max_tiktok_channels",
    "max_desktop_devices",
    "max_new_channels_per_day",
    "tiktok_crawl_cooldown_sec",
    "tiktok_crawls_per_hour",
)
ZERO_ALLOWED_CUSTOM_LIMIT_KEYS: frozenset[str] = frozenset({"tiktok_crawl_cooldown_sec"})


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


def extract_plan_duration_days(raw_extra: Any, *, column_value: int | None = None) -> int | None:
    """Return positive duration in days from real `plans.duration_days` column (fallback legacy JSONB)."""
    if column_value is not None and not isinstance(column_value, bool):
        try:
            iv = int(column_value)
            if iv > 0:
                return iv
        except (TypeError, ValueError):
            pass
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
        if key in ZERO_ALLOWED_CUSTOM_LIMIT_KEYS:
            if iv >= 0:
                clean[key] = iv
        elif iv > 0:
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


__all__ = [
    "ACTIVE_PUBLISH_STATUSES",
    "CUSTOM_LIMIT_KEYS",
    "DEFAULT_EXTRA_LIMITS_BY_PLAN",
    "EffectivePlan",
    "FALLBACK_EXTRA_LIMITS",
    "QuotaReservation",
    "VN_TZ",
    "ZERO_ALLOWED_CUSTOM_LIMIT_KEYS",
    "extract_plan_duration_days",
    "extract_plan_extra_limits",
    "next_vn_midnight_iso",
    "sanitize_custom_limits",
    "vn_date_of",
    "vn_now",
    "vn_today",
]
