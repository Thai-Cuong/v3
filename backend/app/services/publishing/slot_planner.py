"""Shared publishing helpers: quota locks, serializers, settings loader, spread-slot planner, and confirmed products."""

from __future__ import annotations

import random
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta
from typing import Any, Literal, cast

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import VN_TZ, EffectivePlan, vn_today
from app.models.matching import ProductMatch, ShopeeProduct
from app.models.publishing import PublishCampaign, PublishJob, PublishJobTransition, UserSetting
from app.models.shopee import ShopeeAccount
from app.models.tiktok import TiktokProduct, TiktokVideoProduct
from app.schemas.publishing import (
    PreviewSlotsRequest,
    PreviewSlotsResponse,
    PublishCampaignResponse,
    PublishJobResponse,
    PublishJobStatus,
    PublishJobTransitionItem,
    PublishProductItem,
)
from app.services.publishing.executor import MAX_CART_PRODUCTS

CANCELLABLE_STATUSES: frozenset[str] = frozenset(
    {"QUEUED", "SCHEDULED", "PREPARING_MIX", "READY", "RETRY_WAIT"}
)
RESCHEDULABLE_STATUSES: frozenset[str] = frozenset(
    {"QUEUED", "SCHEDULED", "READY", "RETRY_WAIT", "FAILED"}
)
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_SHEET_UPLOAD_BYTES = 10 * 1024 * 1024
SHEET_READ_CHUNK_BYTES = 64 * 1024


async def acquire_publish_quota_lock(session: AsyncSession, account_id: uuid.UUID, target_day: date) -> None:
    """Serialize concurrent publish quota checks/inserts for the same `(account_id, target_day)`."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
        {"lock_key": f"pub_quota:{account_id}:{target_day.isoformat()}"},
    )


async def read_bounded_upload_bytes(file_item: Any, *, max_bytes: int = MAX_SHEET_UPLOAD_BYTES) -> bytes:
    """Read an uploaded Sheet file in bounded chunks, raising HTTP 413 if `max_bytes` is exceeded."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file_item.read(SHEET_READ_CHUNK_BYTES)
        if not chunk:
            break
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        total += len(chunk)
        if total > max_bytes:
            raise AppError(
                status_code=413,
                code="PAYLOAD_TOO_LARGE",
                message=f"Tệp Sheet vượt quá giới hạn tối đa {max_bytes // (1024 * 1024)} MB.",
                details={"max_bytes": max_bytes},
            )
        chunks.append(chunk)
    return b"".join(chunks)


@asynccontextmanager
async def tenant_commit_tx(session: AsyncSession, user_id: uuid.UUID) -> AsyncIterator[AsyncSession]:
    """Ensure any prior read-only tx (e.g. get_current_user) is closed so `with_tenant_tx` commits cleanly."""
    if session.in_transaction():
        await session.commit()
    async with with_tenant_tx(session, user_id) as tx_session:
        yield tx_session


def parse_publish_uuid(raw: str, label: str = "ID") -> uuid.UUID:
    try:
        return uuid.UUID(str(raw).strip())
    except ValueError as exc:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message=f"{label} không hợp lệ: '{raw}'.",
        ) from exc


def iso_or_none(dt_val: datetime | None) -> str | None:
    return dt_val.isoformat() if dt_val is not None else None


def iso_req(dt_val: datetime) -> str:
    return dt_val.isoformat()


def serialize_publish_products(raw_list: Any) -> list[PublishProductItem]:
    if not isinstance(raw_list, list):
        return []
    out: list[PublishProductItem] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("item_id") or "").strip()
        if not item_id:
            continue
        out.append(
            PublishProductItem(
                item_id=item_id,
                shop_id=str(item.get("shop_id") or "").strip(),
                title=str(item.get("title") or "").strip(),
                custom_name=str(item.get("custom_name") or "").strip(),
                image_url=str(item.get("image_url") or "").strip(),
                price_vnd=int(item.get("price_vnd") or 0),
                comm_rate=float(item.get("comm_rate") or 0.0),
                shop_name=str(item.get("shop_name") or "").strip(),
                offer_link=str(item.get("offer_link") or "").strip(),
                source_tab=int(item.get("source_tab") or 2),
                mcn_campaign_token=str(item.get("mcn_campaign_token") or "").strip(),
            )
        )
    return out


def serialize_publish_job(
    job: PublishJob,
    *,
    account_name: str = "",
    transitions: list[PublishJobTransition] | None = None,
) -> PublishJobResponse:
    trans_items = [
        PublishJobTransitionItem(
            id=t.id,
            from_status=t.from_status,
            to_status=t.to_status,
            checkpoint=t.checkpoint,
            note=t.note,
            created_at=iso_req(t.created_at),
        )
        for t in (transitions or [])
    ]
    return PublishJobResponse(
        id=str(job.id),
        idempotency_key=job.idempotency_key,
        account_id=str(job.account_id),
        account_name=account_name,
        campaign_id=str(job.campaign_id) if job.campaign_id else None,
        video_id=job.tiktok_video_id,
        local_asset_id=job.local_asset_id,
        target_machine_id=job.target_machine_id,
        preset_id=str(job.preset_id) if job.preset_id else None,
        caption=job.caption,
        products=serialize_publish_products(job.shopee_products_json),
        status=cast(PublishJobStatus, job.status),
        checkpoint=job.checkpoint,
        attempt_count=job.attempt_count,
        next_retry_at=iso_or_none(job.next_retry_at),
        target_date=job.target_date.isoformat(),
        scheduled_at=iso_or_none(job.scheduled_at),
        executed_at=iso_or_none(job.executed_at),
        published_post_id=job.published_post_id,
        published_post_url=job.published_post_url,
        response_code=job.response_code,
        error_code=job.error_code,
        error_message=job.error_message,
        created_at=iso_req(job.created_at),
        updated_at=iso_req(job.updated_at),
        transitions=trans_items,
    )


def serialize_publish_campaign(
    camp: PublishCampaign,
    *,
    account: ShopeeAccount | None = None,
    published_today: int = 0,
    scheduled_count: int = 0,
    last_scheduled_count: int = 0,
    last_schedule_notes: list[str] | None = None,
) -> PublishCampaignResponse:
    handles = [str(h) for h in (camp.channel_handles_json or []) if str(h).strip()]
    return PublishCampaignResponse(
        id=str(camp.id),
        name=camp.name,
        account_id=str(camp.account_id),
        account_name=account.name if account else "",
        account_username=account.username if account else "",
        account_cookie_status=account.cookie_status if account else "UNKNOWN",
        channel_handles=handles,
        daily_quota=camp.daily_quota,
        start_time_hhmm=camp.start_time_hhmm,
        end_time_hhmm=camp.end_time_hhmm,
        jitter_minutes=camp.jitter_minutes,
        caption_template=camp.caption_template,
        auto_attach_product=camp.auto_attach_product,
        enabled=camp.enabled,
        published_today=published_today,
        scheduled_count=scheduled_count,
        last_scheduled_count=last_scheduled_count,
        last_schedule_notes=list(last_schedule_notes or []),
        created_at=iso_req(camp.created_at),
        updated_at=iso_req(camp.updated_at),
    )


def compute_effective_account_limit(
    effective_plan: EffectivePlan,
    account_daily_quota: int | None,
    setting_daily_quota: int | None,
) -> int:
    configured = account_daily_quota if account_daily_quota is not None else setting_daily_quota
    if configured is not None and configured > 0:
        return min(configured, effective_plan.daily_publish_per_account)
    return effective_plan.daily_publish_per_account


async def load_publish_settings(session: AsyncSession, user_id: uuid.UUID) -> dict[str, Any]:
    rows = (
        await session.execute(
            select(UserSetting).where(
                UserSetting.user_id == user_id,
                UserSetting.key.in_(
                    (
                        "publish.default_daily_quota",
                        "publish.caption_template",
                        "publish.default_hashtags",
                        "publish.no_cart_policy",
                        "publish.default_no_cart_policy",
                        "publish.default_window_start",
                        "publish.default_window_end",
                        "publish.default_jitter_minutes",
                    )
                ),
            )
        )
    ).scalars().all()
    return {row.key: row.value_json for row in rows}


def extract_setting_int(settings_map: dict[str, Any], key: str) -> int | None:
    raw = settings_map.get(key)
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int) and raw > 0:
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        val = int(raw.strip())
        return val if val > 0 else None
    return None


def _parse_hhmm(hhmm: str, default_hour: int, default_minute: int) -> tuple[int, int]:
    try:
        parts = hhmm.strip().split(":")
        h = int(parts[0])
        m = int(parts[1])
        if 0 <= h <= 23 and 0 <= m <= 59:
            return h, m
    except Exception:
        pass
    return default_hour, default_minute


def compute_spread_plan(
    target_day: date,
    count: int,
    *,
    start_hhmm: str,
    end_hhmm: str,
    jitter_minutes: int,
    seed: int | None = None,
    strict_window: bool = False,
) -> dict[str, Any]:
    """Compute non-colliding spread slots across `[start_hhmm, end_hhmm]` on `target_day` (VN TZ)."""
    sh, sm = _parse_hhmm(start_hhmm, 8, 0)
    eh, em = _parse_hhmm(end_hhmm, 22, 0)
    start_dt = datetime.combine(target_day, time(sh, sm), tzinfo=VN_TZ)
    end_dt = datetime.combine(target_day, time(eh, em), tzinfo=VN_TZ)
    if end_dt <= start_dt:
        if strict_window:
            raise AppError(
                status_code=422,
                code=ErrorCode.VALIDATION_ERROR,
                message="Giờ kết thúc phải lớn hơn giờ bắt đầu.",
            )
        end_dt = start_dt + timedelta(hours=12)

    if target_day == vn_today():
        now_plus_2 = (datetime.now(VN_TZ) + timedelta(minutes=2)).replace(second=0, microsecond=0)
        if start_dt < now_plus_2:
            start_dt = min(end_dt, now_plus_2)

    total_minutes = max(0.0, (end_dt - start_dt).total_seconds() / 60.0)
    requested_jitter = max(0, min(int(jitter_minutes), 60))

    if count <= 0:
        return {
            "slots": [],
            "avg_interval_minutes": 0.0,
            "requested_jitter": requested_jitter,
            "effective_jitter": 0,
            "jitter_clamped": False,
            "too_dense": False,
            "warning_level": "none",
            "summary_text": "",
        }

    avg_interval = (total_minutes / count) if count > 1 else total_minutes
    if count > 1:
        effective_jitter = min(requested_jitter, max(0, int(avg_interval * 0.35)))
    else:
        effective_jitter = min(requested_jitter, max(0, int(total_minutes // 2)))

    jitter_clamped = effective_jitter < requested_jitter
    too_dense = bool(count > 1 and avg_interval < 5.0)
    warning_level: Literal["none", "info", "danger"] = (
        "danger" if too_dense else ("info" if jitter_clamped else "none")
    )

    rng = random.Random(seed) if seed is not None else random.Random()
    total_min_int = int(total_minutes)
    slot_offsets: list[int] = []

    if total_min_int <= 0:
        slot_offsets = [0 for _ in range(count)]
    elif count == 1:
        base_offset = total_min_int // 2
        delta_j = rng.randint(-effective_jitter, effective_jitter) if effective_jitter > 0 else 0
        slot_offsets = [max(0, min(total_min_int, base_offset + delta_j))]
    elif total_min_int >= count:
        prev = -1
        for idx in range(count):
            base_offset = int(round((idx + 0.5) * (total_minutes / count)))
            delta_j = rng.randint(-effective_jitter, effective_jitter) if effective_jitter > 0 else 0
            min_allowed = prev + 1
            max_allowed = total_min_int - (count - 1 - idx)
            chosen = max(min_allowed, min(max_allowed, base_offset + delta_j))
            slot_offsets.append(chosen)
            prev = chosen
    else:
        step_sec = max(0.0, (end_dt - start_dt).total_seconds() / max(1, count))
        slots_sec = [start_dt + timedelta(seconds=int(round((idx + 0.5) * step_sec))) for idx in range(count)]
        slots_sec.sort()
        summary_text = (
            f"Cảnh báo: Mật độ đăng quá dày (~{avg_interval:.1f} phút/video, dưới 5 phút/video). "
            "Hãy giãn khung giờ hoặc giảm số bài."
        )
        return {
            "slots": slots_sec,
            "avg_interval_minutes": round(avg_interval, 2),
            "requested_jitter": requested_jitter,
            "effective_jitter": effective_jitter,
            "jitter_clamped": jitter_clamped,
            "too_dense": too_dense,
            "warning_level": warning_level,
            "summary_text": summary_text,
        }

    slots = [start_dt + timedelta(minutes=off) for off in slot_offsets]
    slots.sort()

    if too_dense:
        summary_text = (
            f"Cảnh báo: Mật độ đăng quá dày (~{avg_interval:.1f} phút/video, dưới 5 phút/video). "
            "Hãy giãn khung giờ hoặc giảm số bài."
        )
    elif jitter_clamped:
        summary_text = (
            f"Trung bình ~{avg_interval:.1f} phút/video. "
            f"Lệch giờ tự co từ ±{requested_jitter} xuống ±{effective_jitter} phút để không trùng mốc."
        )
    else:
        summary_text = (
            f"Phân bố {count} mốc đăng (~{avg_interval:.1f} phút/video, lệch giờ ±{effective_jitter} phút)."
        )

    return {
        "slots": slots,
        "avg_interval_minutes": round(avg_interval, 2),
        "requested_jitter": requested_jitter,
        "effective_jitter": effective_jitter,
        "jitter_clamped": jitter_clamped,
        "too_dense": too_dense,
        "warning_level": warning_level,
        "summary_text": summary_text,
    }


def generate_spread_times(
    target_day: date,
    count: int,
    *,
    start_hhmm: str,
    end_hhmm: str,
    jitter_minutes: int,
    seed: int | None = None,
) -> list[datetime]:
    """Spread `count` timestamps across `[start_hhmm, end_hhmm]` on `target_day` (VN TZ) with safe jitter."""
    plan = compute_spread_plan(
        target_day,
        count,
        start_hhmm=start_hhmm,
        end_hhmm=end_hhmm,
        jitter_minutes=jitter_minutes,
        seed=seed,
    )
    return cast(list[datetime], plan["slots"])


def preview_customer_publish_slots(payload: PreviewSlotsRequest) -> PreviewSlotsResponse:
    """Preview spread timestamps with safe effective_jitter shrinking & < 5 min/video density warning."""
    target_day = payload.target_date or vn_today()
    plan = compute_spread_plan(
        target_day,
        payload.count,
        start_hhmm=payload.start_time_hhmm,
        end_hhmm=payload.end_time_hhmm,
        jitter_minutes=payload.jitter_minutes,
        seed=payload.seed,
        strict_window=True,
    )
    slot_dts = cast(list[datetime], plan["slots"])
    return PreviewSlotsResponse(
        target_date=target_day.isoformat(),
        slots=[dt.isoformat() for dt in slot_dts],
        display_times=[dt.astimezone(VN_TZ).strftime("%H:%M") for dt in slot_dts],
        avg_interval_minutes=float(plan["avg_interval_minutes"]),
        requested_jitter=int(plan["requested_jitter"]),
        effective_jitter=int(plan["effective_jitter"]),
        jitter_clamped=bool(plan["jitter_clamped"]),
        too_dense=bool(plan["too_dense"]),
        warning_level=cast(Literal["none", "info", "danger"], plan["warning_level"]),
        summary_text=str(plan["summary_text"]),
    )


async def load_confirmed_products_for_videos(
    session: AsyncSession,
    user_id: uuid.UUID,
    video_ids: list[str],
) -> dict[str, list[PublishProductItem]]:
    """Batch-load up to 5 CONFIRMED Shopee products per TikTok video_id."""
    if not video_ids:
        return {}
    stmt = (
        select(TiktokVideoProduct.video_id, ShopeeProduct)
        .join(
            TiktokProduct,
            (TiktokProduct.user_id == TiktokVideoProduct.user_id)
            & (TiktokProduct.product_id == TiktokVideoProduct.product_id),
        )
        .join(
            ProductMatch,
            (ProductMatch.user_id == user_id)
            & (ProductMatch.tiktok_product_id == TiktokProduct.id)
            & (ProductMatch.status == "CONFIRMED"),
        )
        .join(
            ShopeeProduct,
            (ShopeeProduct.user_id == user_id) & (ShopeeProduct.id == ProductMatch.shopee_product_id),
        )
        .where(
            TiktokVideoProduct.user_id == user_id,
            TiktokVideoProduct.video_id.in_(video_ids),
        )
        .order_by(ProductMatch.confidence.desc(), ProductMatch.created_at.asc())
    )
    rows = (await session.execute(stmt)).all()
    mapping: dict[str, list[PublishProductItem]] = {}
    seen_per_video: dict[str, set[str]] = {}
    for vid, sp in rows:
        vid_str = str(vid)
        bucket = mapping.setdefault(vid_str, [])
        seen = seen_per_video.setdefault(vid_str, set())
        if len(bucket) >= MAX_CART_PRODUCTS or sp.item_id in seen:
            continue
        seen.add(sp.item_id)
        bucket.append(
            PublishProductItem(
                item_id=str(sp.item_id),
                shop_id=str(sp.shop_id),
                title=sp.title,
                image_url=sp.image_url,
                price_vnd=int(sp.price_vnd or 0),
                comm_rate=float(sp.comm_rate or 0.0),
                shop_name=sp.shop_name,
                offer_link=sp.offer_link,
                source_tab=2,
            )
        )
    return mapping
