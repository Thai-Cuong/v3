"""Publishing, Campaigns, Future-Day Quota, Outcome Review, and Excel/Sheets Router (/api/v3/publishing/*)."""

from __future__ import annotations

import asyncio
import random
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal, cast

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import Response
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session, with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.core.quota import (
    ACTIVE_PUBLISH_STATUSES,
    VN_TZ,
    EffectivePlan,
    next_vn_midnight_iso,
    quota_guard,
    vn_date_of,
    vn_today,
)
from app.core.ssrf import SSRFBlockedError
from app.models.auth import User
from app.models.desktop import DesktopDevice
from app.models.matching import ProductMatch, ShopeeProduct
from app.models.publishing import (
    ActivityEvent,
    PublishCampaign,
    PublishJob,
    PublishJobTransition,
    UserSetting,
)
from app.models.quota import UsageDailyAccount
from app.models.shopee import ShopeeAccount
from app.models.studio import MediaAsset, MixPreset
from app.models.tiktok import TiktokChannel, TiktokProduct, TiktokVideo, TiktokVideoProduct
from app.routers.auth import get_current_user
from app.schemas.publishing import (
    AccountDailyQuotaItem,
    BatchCreatePublishJobsRequest,
    BatchCreatePublishJobsResponse,
    CreateCampaignRequest,
    CreatePublishJobRequest,
    DeleteCampaignResponse,
    DeletePublishJobResponse,
    ExecutePublishJobResponse,
    OutcomeReviewRequest,
    PreviewSlotsRequest,
    PreviewSlotsResponse,
    PublishCampaignResponse,
    PublishingAccountSummary,
    PublishingChannelSummary,
    PublishingOverviewResponse,
    PublishingReadyVideo,
    PublishJobResponse,
    PublishJobStatus,
    PublishJobTransitionItem,
    PublishProductItem,
    ReschedulePublishJobRequest,
    ScheduleAllCampaignsRequest,
    ScheduleAllCampaignsResponse,
    ScheduleCampaignRequest,
    ScheduleCampaignResponse,
    SheetExportRequest,
    SheetImportResponse,
    SheetImportRowResult,
    SheetPreviewResponse,
    SheetPreviewRowResponse,
    SheetRowIssueResponse,
    ToggleCampaignRequest,
    UpdateCampaignRequest,
)
from app.services.activity_log import emit_event_logged, emit_realtime_safe, log_activity
from app.services.caption_builder import (
    _KNOWN_PLACEHOLDER_RE,
    DEFAULT_CAPTION_TEMPLATE,
    DEFAULT_HASHTAGS,
    MAX_SHOPEE_CAPTION_LENGTH,
    build_publish_caption,
    truncate_caption_safe,
)
from app.services.egress_client import TunnelHubProtocol
from app.services.media_gc import prune_superseded_renders_for_completed_job
from app.services.publish_executor import MAX_CART_PRODUCTS, PublishExecutor
from app.services.realtime_hub import RealtimeHub, get_realtime_hub
from app.services.sheet_importer import (
    SheetParseReport,
    export_jobs_to_xlsx,
    generate_sheet_template_xlsx,
    import_google_sheets_preview,
    parse_sheet_bytes,
)
from app.services.shopee_gateway import ShopeeGateway, get_shopee_gateway
from app.services.task_tracker import finish_task, track_task
from app.services.tunnel_hub import TunnelHub, get_tunnel_hub

router = APIRouter(prefix="/api/v3/publishing", tags=["publishing"])

CANCELLABLE_STATUSES: frozenset[str] = frozenset(
    {"QUEUED", "SCHEDULED", "PREPARING_MIX", "READY", "RETRY_WAIT"}
)
RESCHEDULABLE_STATUSES: frozenset[str] = frozenset(
    {"QUEUED", "SCHEDULED", "READY", "RETRY_WAIT", "FAILED"}
)
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


MAX_SHEET_UPLOAD_BYTES = 10 * 1024 * 1024
SHEET_READ_CHUNK_BYTES = 64 * 1024


async def _acquire_publish_quota_lock(session: AsyncSession, account_id: uuid.UUID, target_day: date) -> None:
    """Serialize concurrent publish quota checks/inserts for the same `(account_id, target_day)`."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
        {"lock_key": f"pub_quota:{account_id}:{target_day.isoformat()}"},
    )


async def _read_bounded_upload_bytes(file_item: Any, *, max_bytes: int = MAX_SHEET_UPLOAD_BYTES) -> bytes:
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
async def _tenant_commit_tx(session: AsyncSession, user_id: uuid.UUID) -> AsyncIterator[AsyncSession]:
    """Ensure any prior read-only tx (e.g. get_current_user) is closed so `with_tenant_tx` commits cleanly."""
    if session.in_transaction():
        await session.commit()
    async with with_tenant_tx(session, user_id) as tx_session:
        yield tx_session


def _parse_uuid(raw: str, label: str = "ID") -> uuid.UUID:
    try:
        return uuid.UUID(str(raw).strip())
    except ValueError as exc:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message=f"{label} không hợp lệ: '{raw}'.",
        ) from exc


def _iso_or_none(dt_val: datetime | None) -> str | None:
    return dt_val.isoformat() if dt_val is not None else None


def _iso_req(dt_val: datetime) -> str:
    return dt_val.isoformat()


def _serialize_products(raw_list: Any) -> list[PublishProductItem]:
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


def _serialize_job(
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
            created_at=_iso_req(t.created_at),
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
        caption=job.caption,
        products=_serialize_products(job.shopee_products_json),
        status=cast(PublishJobStatus, job.status),
        checkpoint=job.checkpoint,
        attempt_count=job.attempt_count,
        next_retry_at=_iso_or_none(job.next_retry_at),
        target_date=job.target_date.isoformat(),
        scheduled_at=_iso_or_none(job.scheduled_at),
        executed_at=_iso_or_none(job.executed_at),
        published_post_id=job.published_post_id,
        published_post_url=job.published_post_url,
        response_code=job.response_code,
        error_code=job.error_code,
        error_message=job.error_message,
        created_at=_iso_req(job.created_at),
        updated_at=_iso_req(job.updated_at),
        transitions=trans_items,
    )


def _serialize_campaign(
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
        created_at=_iso_req(camp.created_at),
        updated_at=_iso_req(camp.updated_at),
    )


def _compute_effective_account_limit(
    effective_plan: EffectivePlan,
    account_daily_quota: int | None,
    setting_daily_quota: int | None,
) -> int:
    configured = account_daily_quota if account_daily_quota is not None else setting_daily_quota
    if configured is not None and configured > 0:
        return min(configured, effective_plan.daily_publish_per_account)
    return effective_plan.daily_publish_per_account


async def _load_publish_settings(session: AsyncSession, user_id: uuid.UUID) -> dict[str, Any]:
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


def _extract_setting_int(settings_map: dict[str, Any], key: str) -> int | None:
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


def _compute_spread_plan(
    target_day: date,
    count: int,
    *,
    start_hhmm: str,
    end_hhmm: str,
    jitter_minutes: int,
    seed: int | None = None,
    strict_window: bool = False,
) -> dict[str, Any]:
    """Compute non-colliding spread slots across `[start_hhmm, end_hhmm]` on `target_day` (VN TZ).

    Shrinks `effective_jitter` to `min(requested_jitter, int(avg_interval * 0.35))` when `count > 1`
    so slots remain strictly ordered without collisions, and flags `too_dense` when `avg_interval < 5.0`.
    """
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
        # Very dense window (< 1 min per video): distribute across seconds so timestamps stay non-decreasing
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


def _generate_spread_times(
    target_day: date,
    count: int,
    *,
    start_hhmm: str,
    end_hhmm: str,
    jitter_minutes: int,
    seed: int | None = None,
) -> list[datetime]:
    """Spread `count` timestamps across `[start_hhmm, end_hhmm]` on `target_day` (VN TZ) with safe jitter."""
    plan = _compute_spread_plan(
        target_day,
        count,
        start_hhmm=start_hhmm,
        end_hhmm=end_hhmm,
        jitter_minutes=jitter_minutes,
        seed=seed,
    )
    return cast(list[datetime], plan["slots"])


def _resolve_publish_executor(request: Request) -> PublishExecutor:
    custom = getattr(request.app.state, "publish_executor", None)
    if isinstance(custom, PublishExecutor):
        return custom
    gw = getattr(request.app.state, "shopee_gateway", None)
    th = getattr(request.app.state, "tunnel_hub", None)
    rh = getattr(request.app.state, "realtime_hub", None)
    return PublishExecutor(
        execution_mode="api",
        gateway=gw if isinstance(gw, ShopeeGateway) else get_shopee_gateway(),
        tunnel_hub=th if isinstance(th, TunnelHub) else get_tunnel_hub(),
        realtime_hub=rh if isinstance(rh, RealtimeHub) else get_realtime_hub(),
    )


async def _load_confirmed_products_for_videos(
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


# =============================================================================
# 1. Overview
# =============================================================================


@router.get("/overview", response_model=PublishingOverviewResponse)
async def get_publishing_overview(
    target_date: date | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> PublishingOverviewResponse:
    effective_plan = await quota_guard.resolve_effective_plan(session, current_user)
    quota_day = target_date or vn_today()

    async with _tenant_commit_tx(session, current_user.id):
        settings_map = await _load_publish_settings(session, current_user.id)
        setting_daily_quota = _extract_setting_int(settings_map, "publish.default_daily_quota")

        accounts = (
            await session.execute(
                select(ShopeeAccount)
                .where(
                    ShopeeAccount.user_id == current_user.id,
                    ShopeeAccount.archived_at.is_(None),
                )
                .order_by(ShopeeAccount.created_at.asc())
            )
        ).scalars().all()
        account_map = {acc.id: acc for acc in accounts}

        channels = (
            await session.execute(
                select(TiktokChannel)
                .where(
                    TiktokChannel.user_id == current_user.id,
                    TiktokChannel.archived_at.is_(None),
                )
                .order_by(TiktokChannel.created_at.desc())
            )
        ).scalars().all()
        channel_by_id = {ch.id: ch for ch in channels}

        jobs = (
            await session.execute(
                select(PublishJob)
                .where(PublishJob.user_id == current_user.id)
                .order_by(PublishJob.created_at.desc())
                .limit(limit)
            )
        ).scalars().all()

        campaigns = (
            await session.execute(
                select(PublishCampaign)
                .where(PublishCampaign.user_id == current_user.id)
                .order_by(PublishCampaign.created_at.desc())
            )
        ).scalars().all()

        # Published counts per account on `quota_day`
        usage_rows = (
            await session.execute(
                select(UsageDailyAccount.account_id, UsageDailyAccount.publish_count).where(
                    UsageDailyAccount.user_id == current_user.id,
                    UsageDailyAccount.usage_date == quota_day,
                )
            )
        ).all()
        published_by_acc: dict[uuid.UUID, int] = {row[0]: int(row[1]) for row in usage_rows}

        # Pending active jobs per account on `quota_day`
        pending_rows = (
            await session.execute(
                select(PublishJob.account_id, func.count(PublishJob.id))
                .where(
                    PublishJob.user_id == current_user.id,
                    PublishJob.target_date == quota_day,
                    PublishJob.status.in_(ACTIVE_PUBLISH_STATUSES),
                )
                .group_by(PublishJob.account_id)
            )
        ).all()
        pending_by_acc: dict[uuid.UUID, int] = {row[0]: int(row[1]) for row in pending_rows}

        # Scheduled counts per campaign
        camp_sched_rows = (
            await session.execute(
                select(PublishJob.campaign_id, func.count(PublishJob.id))
                .where(
                    PublishJob.user_id == current_user.id,
                    PublishJob.campaign_id.is_not(None),
                    PublishJob.status.in_(ACTIVE_PUBLISH_STATUSES),
                )
                .group_by(PublishJob.campaign_id)
            )
        ).all()
        sched_by_camp: dict[uuid.UUID, int] = {
            row[0]: int(row[1]) for row in camp_sched_rows if row[0] is not None
        }

        ready_vids = (
            await session.execute(
                select(TiktokVideo)
                .where(
                    TiktokVideo.user_id == current_user.id,
                    TiktokVideo.local_status.in_(("DOWNLOADED", "MIXED")),
                )
                .order_by(TiktokVideo.updated_at.desc())
                .limit(100)
            )
        ).scalars().all()
        matched_map = await _load_confirmed_products_for_videos(
            session,
            current_user.id,
            [v.video_id for v in ready_vids],
        )

    job_responses = [
        _serialize_job(
            j,
            account_name=account_map[j.account_id].name if j.account_id in account_map else "",
        )
        for j in jobs
    ]
    campaign_responses = [
        _serialize_campaign(
            c,
            account=account_map.get(c.account_id),
            published_today=published_by_acc.get(c.account_id, 0),
            scheduled_count=sched_by_camp.get(c.id, 0),
        )
        for c in campaigns
    ]

    account_summaries: list[PublishingAccountSummary] = []
    daily_quota_items: list[AccountDailyQuotaItem] = []
    for acc in accounts:
        perms = acc.permissions_json if isinstance(acc.permissions_json, dict) else {}
        eff_limit = _compute_effective_account_limit(effective_plan, acc.daily_quota, setting_daily_quota)
        pub_cnt = published_by_acc.get(acc.id, 0)
        pend_cnt = pending_by_acc.get(acc.id, 0)
        used_total = pub_cnt + pend_cnt
        account_summaries.append(
            PublishingAccountSummary(
                id=str(acc.id),
                name=acc.name,
                spc_u=acc.spc_u,
                username=acc.username,
                nickname=acc.nickname,
                cookie_status=acc.cookie_status,
                enabled=acc.enabled,
                can_post_video=perms.get("can_post_video"),
                can_attach_cart=perms.get("can_attach_cart"),
                no_cart_policy=acc.no_cart_policy,
                daily_quota=eff_limit,
                published_today=pub_cnt,
                scheduled_pending=pend_cnt,
            )
        )
        daily_quota_items.append(
            AccountDailyQuotaItem(
                account_id=str(acc.id),
                account_name=acc.name,
                target_date=quota_day.isoformat(),
                published_count=pub_cnt,
                pending_count=pend_cnt,
                used_or_reserved=used_total,
                effective_limit=eff_limit,
                remaining=max(0, eff_limit - used_total),
            )
        )

    channel_summaries = [
        PublishingChannelSummary(
            id=str(ch.id),
            handle=ch.handle,
            display_name=ch.display_name,
            nickname=ch.nickname,
        )
        for ch in channels
    ]
    ready_video_items = [
        PublishingReadyVideo(
            id=str(v.id),
            video_id=v.video_id,
            channel_handle=channel_by_id[v.channel_id].handle if v.channel_id in channel_by_id else "",
            description=v.description,
            cover_url=v.cover_url,
            duration_sec=v.duration_sec,
            local_status=v.local_status,
            asset_id=v.asset_id,
            latest_render_asset_id=v.latest_render_asset_id,
            mix_status=v.mix_status,
            matched_products=matched_map.get(v.video_id, []),
        )
        for v in ready_vids
    ]

    return PublishingOverviewResponse(
        jobs=job_responses,
        campaigns=campaign_responses,
        accounts=account_summaries,
        channels=channel_summaries,
        ready_videos=ready_video_items,
        daily_quota_by_account=daily_quota_items,
    )


# =============================================================================
# 2. Publish Jobs CRUD + Execute + Outcome Review
# =============================================================================


@router.post("/jobs", response_model=PublishJobResponse, status_code=201)
async def create_publish_job(
    payload: CreatePublishJobRequest,
    idempotency_key_hdr: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> PublishJobResponse:
    account_uuid = _parse_uuid(payload.account_id, "account_id")
    campaign_uuid = _parse_uuid(payload.campaign_id, "campaign_id") if payload.campaign_id else None
    idem_key = (idempotency_key_hdr or payload.idempotency_key or "").strip()[:128]

    async with _tenant_commit_tx(session, current_user.id):
        # Idempotency check first
        if idem_key:
            existing = (
                await session.execute(
                    select(PublishJob).where(
                        PublishJob.user_id == current_user.id,
                        PublishJob.idempotency_key == idem_key,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                acc_existing = await session.get(ShopeeAccount, existing.account_id)
                return _serialize_job(existing, account_name=acc_existing.name if acc_existing else "")

        account = await session.get(ShopeeAccount, account_uuid)
        if account is None or account.archived_at is not None:
            raise AppError(
                status_code=404,
                code=ErrorCode.NOT_FOUND,
                message="Không tìm thấy tài khoản Shopee.",
            )

        if campaign_uuid is not None:
            camp = await session.get(PublishCampaign, campaign_uuid)
            if camp is None:
                raise AppError(
                    status_code=404,
                    code=ErrorCode.NOT_FOUND,
                    message="Không tìm thấy lịch tự động.",
                )

        explicit_local_asset_id = payload.local_asset_id.strip()
        resolved_asset_id = explicit_local_asset_id
        target_machine_id = (payload.target_machine_id or "").strip()
        video_desc = ""
        video_ch_handle = ""
        video_ch_name = ""
        if payload.video_id:
            video = (
                await session.execute(
                    select(TiktokVideo).where(
                        TiktokVideo.user_id == current_user.id,
                        TiktokVideo.video_id == payload.video_id,
                    )
                )
            ).scalar_one_or_none()
            if video is None:
                raise AppError(
                    status_code=404,
                    code=ErrorCode.NOT_FOUND,
                    message=f"Không tìm thấy video '{payload.video_id}' trong thư viện.",
                )
            video_desc = video.description
            if video.channel_id is not None:
                ch_row = (
                    await session.execute(
                        select(TiktokChannel.handle, TiktokChannel.display_name).where(
                            TiktokChannel.user_id == current_user.id,
                            TiktokChannel.id == video.channel_id,
                        )
                    )
                ).first()
                if ch_row is not None:
                    video_ch_handle = str(ch_row[0] or "")
                    video_ch_name = str(ch_row[1] or "")
            if not resolved_asset_id:
                resolved_asset_id = video.latest_render_asset_id or video.asset_id

        if target_machine_id:
            dev_exists = (
                await session.execute(
                    select(DesktopDevice.machine_id).where(
                        DesktopDevice.user_id == current_user.id,
                        DesktopDevice.machine_id == target_machine_id,
                    )
                )
            ).scalar_one_or_none()
            if dev_exists is None:
                raise AppError(
                    status_code=404,
                    code=ErrorCode.NOT_FOUND,
                    message="Không tìm thấy máy tính đích trong danh sách thiết bị đã ghép nối.",
                )
            if resolved_asset_id:
                if explicit_local_asset_id:
                    await session.execute(
                        pg_insert(MediaAsset)
                        .values(
                            user_id=current_user.id,
                            asset_id=resolved_asset_id,
                            kind="SOURCE",
                            device_machine_id=target_machine_id,
                        )
                        .on_conflict_do_update(
                            index_elements=[MediaAsset.user_id, MediaAsset.device_machine_id, MediaAsset.asset_id],
                            set_={"created_at": func.now()},
                        )
                    )
                else:
                    await session.execute(
                        update(MediaAsset)
                        .where(
                            MediaAsset.user_id == current_user.id,
                            MediaAsset.device_machine_id == target_machine_id,
                            MediaAsset.asset_id == resolved_asset_id,
                        )
                        .values(created_at=func.now())
                    )

        settings_map = await _load_publish_settings(session, current_user.id)
        setting_daily_quota = _extract_setting_int(settings_map, "publish.default_daily_quota")
        default_hashtags = str(settings_map.get("publish.default_hashtags") or DEFAULT_HASHTAGS)
        default_template = str(settings_map.get("publish.caption_template") or DEFAULT_CAPTION_TEMPLATE)

        sched_at = payload.scheduled_at or datetime.now(UTC)
        if sched_at.tzinfo is None:
            sched_at = sched_at.replace(tzinfo=VN_TZ)

        # Future-day `target_date` D quota check (anti-delete-bypass, serialized per account/day)
        await _acquire_publish_quota_lock(session, account.id, vn_date_of(sched_at))
        _, _, target_day = await quota_guard.check_publish_quota_for_date(
            session,
            current_user,
            account.id,
            sched_at,
            account_daily_quota=account.daily_quota,
            user_setting_daily_quota=setting_daily_quota,
        )

        products_json = [p.model_dump() for p in payload.products[:MAX_CART_PRODUCTS]]
        first_prod_title = products_json[0].get("title", "") if products_json else ""
        if payload.caption.strip():
            clean_caption = build_publish_caption(
                payload.caption,
                product_title=first_prod_title,
                video_caption=video_desc or payload.caption,
                hashtags=default_hashtags if "{" in payload.caption else "",
                products=products_json,
                channel_handle=video_ch_handle,
                channel_name=video_ch_name,
            )
        else:
            clean_caption = build_publish_caption(
                default_template,
                product_title=first_prod_title,
                video_caption=video_desc,
                hashtags=default_hashtags,
                products=products_json,
                channel_handle=video_ch_handle,
                channel_name=video_ch_name,
            )

        job = PublishJob(
            user_id=current_user.id,
            idempotency_key=idem_key,
            account_id=account.id,
            campaign_id=campaign_uuid,
            tiktok_video_id=payload.video_id,
            local_asset_id=resolved_asset_id,
            caption=clean_caption,
            shopee_products_json=products_json,
            status="SCHEDULED",
            checkpoint="QUEUED",
            target_date=target_day,
            scheduled_at=sched_at,
        )
        session.add(job)
        await session.flush()

        transition = PublishJobTransition(
            user_id=current_user.id,
            job_id=job.id,
            from_status="",
            to_status="SCHEDULED",
            checkpoint="QUEUED",
            note=f"Scheduled for target_date={target_day.isoformat()}",
        )
        session.add(transition)
        await session.flush()

        resp_job = _serialize_job(job, account_name=account.name, transitions=[transition])
    await log_activity(
        current_user.id,
        area="publish",
        level="INFO",
        action_status="SCHEDULED",
        message=f"Đã lên lịch đăng bài mới cho '{account.name}' ngày {target_day.isoformat()}.",
        account_name=account.name,
        video_id=str(payload.video_id or ""),
        job_id=job.id,
    )
    return resp_job


@router.post("/preview-slots", response_model=PreviewSlotsResponse)
async def preview_publish_slots(
    payload: PreviewSlotsRequest,
    current_user: User = Depends(get_current_user),
) -> PreviewSlotsResponse:
    """Preview spread timestamps with safe effective_jitter shrinking & < 5 min/video density warning."""
    _ = current_user
    target_day = payload.target_date or vn_today()
    plan = _compute_spread_plan(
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


@router.post("/jobs/batch", response_model=BatchCreatePublishJobsResponse, status_code=201)
async def batch_create_publish_jobs(
    payload: BatchCreatePublishJobsRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> BatchCreatePublishJobsResponse:
    """Create multiple scheduled PublishJobs in one request matching exact previewed slots & daily quota `D`."""
    account_uuid = _parse_uuid(payload.account_id, "account_id")
    campaign_uuid = _parse_uuid(payload.campaign_id, "campaign_id") if payload.campaign_id else None
    effective_plan = await quota_guard.resolve_effective_plan(session, current_user)

    unique_vid_ids: list[str] = []
    seen_v: set[str] = set()
    for raw_vid in payload.video_ids:
        clean = str(raw_vid).strip()
        if clean and clean not in seen_v:
            seen_v.add(clean)
            unique_vid_ids.append(clean)
    if not unique_vid_ids:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message="Cần chọn ít nhất 1 video hợp lệ để lên lịch đăng.",
        )

    async with _tenant_commit_tx(session, current_user.id):
        account = await session.get(ShopeeAccount, account_uuid)
        if account is None or account.archived_at is not None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy tài khoản Shopee.")

        if campaign_uuid is not None:
            camp = await session.get(PublishCampaign, campaign_uuid)
            if camp is None:
                raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy lịch tự động.")

        if effective_plan.hard_expired:
            raise AppError(
                status_code=403,
                code=ErrorCode.PLAN_EXPIRED,
                message="Gói dịch vụ của bạn đã hết hạn sử dụng. Vui lòng liên hệ quản trị viên để gia hạn.",
                details={"account_id": str(account.id), "plan_expired": True},
            )

        if effective_plan.plan_expired:
            first_acc_id = (
                await session.execute(
                    select(ShopeeAccount.id)
                    .where(
                        ShopeeAccount.user_id == current_user.id,
                        ShopeeAccount.archived_at.is_(None),
                        ShopeeAccount.enabled.is_(True),
                    )
                    .order_by(ShopeeAccount.created_at.asc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if first_acc_id is not None and first_acc_id != account.id:
                raise AppError(
                    status_code=403,
                    code=ErrorCode.PLAN_EXPIRED,
                    message="Gói VIP đã hết hạn. Chỉ tài khoản Shopee đầu tiên được phép tạo bài đăng.",
                    details={"account_id": str(account.id), "allowed_account_id": str(first_acc_id)},
                )

        target_machine_id = (payload.target_machine_id or "").strip()
        if target_machine_id:
            dev_exists = (
                await session.execute(
                    select(DesktopDevice.machine_id).where(
                        DesktopDevice.user_id == current_user.id,
                        DesktopDevice.machine_id == target_machine_id,
                    )
                )
            ).scalar_one_or_none()
            if dev_exists is None:
                raise AppError(
                    status_code=404,
                    code=ErrorCode.NOT_FOUND,
                    message="Không tìm thấy máy tính đích trong danh sách thiết bị đã ghép nối.",
                )

        settings_map = await _load_publish_settings(session, current_user.id)
        setting_daily_quota = _extract_setting_int(settings_map, "publish.default_daily_quota")
        eff_limit = _compute_effective_account_limit(effective_plan, account.daily_quota, setting_daily_quota)
        default_hashtags = str(settings_map.get("publish.default_hashtags") or DEFAULT_HASHTAGS)
        caption_tpl = (
            payload.caption_template.strip()
            or str(settings_map.get("publish.caption_template") or DEFAULT_CAPTION_TEMPLATE)
        )

        # Resolve slots (use caller's previewed scheduled_slots verbatim if provided)
        resolved_slots: list[datetime] = []
        if payload.scheduled_slots:
            for dt in payload.scheduled_slots:
                resolved_slots.append(dt.replace(tzinfo=VN_TZ) if dt.tzinfo is None else dt)
        if len(resolved_slots) < len(unique_vid_ids):
            extra = _generate_spread_times(
                payload.target_date,
                len(unique_vid_ids),
                start_hhmm=payload.start_time_hhmm,
                end_hhmm=payload.end_time_hhmm,
                jitter_minutes=payload.jitter_minutes,
            )
            if not resolved_slots:
                resolved_slots = extra
            else:
                resolved_slots.extend(extra[len(resolved_slots) :])

        # Load videos in one query under FORCE RLS
        vid_rows = (
            await session.execute(
                select(TiktokVideo).where(
                    TiktokVideo.user_id == current_user.id,
                    TiktokVideo.video_id.in_(unique_vid_ids),
                )
            )
        ).scalars().all()
        ch_ids = {v.channel_id for v in vid_rows if v.channel_id is not None}
        ch_info_map: dict[uuid.UUID, tuple[str, str]] = {}
        if ch_ids:
            ch_rows = (
                await session.execute(
                    select(TiktokChannel.id, TiktokChannel.handle, TiktokChannel.display_name).where(
                        TiktokChannel.user_id == current_user.id,
                        TiktokChannel.id.in_(ch_ids),
                    )
                )
            ).all()
            ch_info_map = {cid: (str(h or ""), str(dn or "")) for cid, h, dn in ch_rows}
        vid_by_id = {str(v.video_id): v for v in vid_rows}

        matched_map = (
            await _load_confirmed_products_for_videos(session, current_user.id, list(vid_by_id.keys()))
            if payload.auto_attach_product
            else {}
        )

        # Track remaining quota per target_date under advisory lock
        remaining_by_day: dict[date, int] = {}

        async def _remaining_for_day(day: date) -> int:
            if day in remaining_by_day:
                return remaining_by_day[day]
            await _acquire_publish_quota_lock(session, account.id, day)
            pub_cnt = int(
                (
                    await session.execute(
                        select(UsageDailyAccount.publish_count).where(
                            UsageDailyAccount.user_id == current_user.id,
                            UsageDailyAccount.account_id == account.id,
                            UsageDailyAccount.usage_date == day,
                        )
                    )
                ).scalar_one_or_none()
                or 0
            )
            pend_cnt = int(
                (
                    await session.execute(
                        select(func.count(PublishJob.id)).where(
                            PublishJob.user_id == current_user.id,
                            PublishJob.account_id == account.id,
                            PublishJob.target_date == day,
                            PublishJob.status.in_(ACTIVE_PUBLISH_STATUSES),
                        )
                    )
                ).scalar_one()
                or 0
            )
            rem = max(0, eff_limit - (pub_cnt + pend_cnt))
            remaining_by_day[day] = rem
            return rem

        created_jobs: list[PublishJobResponse] = []
        errors: list[str] = []
        skipped_count = 0

        for idx, vid_id in enumerate(unique_vid_ids):
            vid = vid_by_id.get(vid_id)
            if vid is None:
                skipped_count += 1
                errors.append(f"Không tìm thấy video {vid_id}.")
                continue

            asset_id = (vid.latest_render_asset_id or vid.asset_id or "").strip()
            if not asset_id or vid.local_status == "REMOTE":
                skipped_count += 1
                errors.append(f"Video {vid_id} chưa được tải/Mix về máy tính.")
                continue
            if target_machine_id:
                await session.execute(
                    update(MediaAsset)
                    .where(
                        MediaAsset.user_id == current_user.id,
                        MediaAsset.device_machine_id == target_machine_id,
                        MediaAsset.asset_id == asset_id,
                    )
                    .values(created_at=func.now())
                )

            slot_dt = resolved_slots[idx]
            slot_day = vn_date_of(slot_dt)
            rem = await _remaining_for_day(slot_day)
            if rem <= 0:
                skipped_count += 1
                errors.append(
                    f"Tài khoản '{account.name}' đã hết hạn mức đăng bài ngày {slot_day.isoformat()} (giới hạn {eff_limit})."
                )
                continue

            prods = matched_map.get(vid_id, [])[:MAX_CART_PRODUCTS]
            prods_dicts = [p.model_dump() for p in prods]
            first_title = prods[0].title if prods else ""
            ch_handle, ch_name = ch_info_map.get(vid.channel_id, ("", "")) if vid.channel_id else ("", "")
            caption = build_publish_caption(
                caption_tpl,
                product_title=first_title,
                video_caption=vid.description,
                hashtags=default_hashtags,
                products=prods_dicts,
                channel_handle=ch_handle,
                channel_name=ch_name,
            )

            job = PublishJob(
                user_id=current_user.id,
                idempotency_key="",
                account_id=account.id,
                campaign_id=campaign_uuid,
                tiktok_video_id=vid.video_id,
                local_asset_id=asset_id,
                caption=caption,
                shopee_products_json=[p.model_dump() for p in prods],
                status="SCHEDULED",
                checkpoint="QUEUED",
                target_date=slot_day,
                scheduled_at=slot_dt,
            )
            session.add(job)
            await session.flush()

            transition = PublishJobTransition(
                user_id=current_user.id,
                job_id=job.id,
                from_status="",
                to_status="SCHEDULED",
                checkpoint="QUEUED",
                note=f"Batch scheduled for {slot_day.isoformat()}",
            )
            session.add(transition)
            await session.flush()
            remaining_by_day[slot_day] = rem - 1
            created_jobs.append(_serialize_job(job, account_name=account.name, transitions=[transition]))

        batch_resp = BatchCreatePublishJobsResponse(
            created_count=len(created_jobs),
            skipped_count=skipped_count,
            jobs=created_jobs,
            errors=errors,
        )
    if created_jobs or errors:
        lvl = "SUCCESS" if not errors else ("ERROR" if not created_jobs else "WARNING")
        await log_activity(
            current_user.id,
            area="publish",
            level=lvl,
            action_status="SCHEDULED" if created_jobs else "FAILED",
            message=f"Lên lịch đăng hàng loạt cho '{account.name}': {len(created_jobs)} bài tạo mới, {skipped_count} bỏ qua, {len(errors)} lỗi.",
            account_name=account.name,
        )
    return batch_resp


@router.patch("/jobs/{job_id}/reschedule", response_model=PublishJobResponse)
async def reschedule_publish_job(
    job_id: str,
    payload: ReschedulePublishJobRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> PublishJobResponse:
    job_uuid = _parse_uuid(job_id, "job_id")
    if payload.scheduled_at is None and payload.caption is None:
        raise AppError(
            status_code=422,
            code=ErrorCode.VALIDATION_ERROR,
            message="Cần cung cấp thời gian đăng mới hoặc mô tả mới.",
        )

    effective_plan = await quota_guard.resolve_effective_plan(session, current_user)
    new_sched = payload.scheduled_at
    new_target_day: date | None = None
    if new_sched is not None:
        if new_sched.tzinfo is None:
            new_sched = new_sched.replace(tzinfo=VN_TZ)
        new_target_day = vn_date_of(new_sched)

    async with _tenant_commit_tx(session, current_user.id):
        job = await session.get(PublishJob, job_uuid)
        if job is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy lệnh đăng bài.")
        if job.status not in RESCHEDULABLE_STATUSES:
            raise AppError(
                status_code=409,
                code=ErrorCode.CONFLICT,
                message=f"Không thể cập nhật bài đăng ở trạng thái '{job.status}'.",
            )

        account = await session.get(ShopeeAccount, job.account_id)
        if account is None or account.archived_at is not None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy tài khoản Shopee.")

        settings_map = await _load_publish_settings(session, current_user.id)

        if new_sched is not None and new_target_day is not None:
            setting_daily_quota = _extract_setting_int(settings_map, "publish.default_daily_quota")
            eff_limit = _compute_effective_account_limit(effective_plan, account.daily_quota, setting_daily_quota)

            if effective_plan.hard_expired:
                raise AppError(
                    status_code=403,
                    code=ErrorCode.PLAN_EXPIRED,
                    message="Gói dịch vụ của bạn đã hết hạn sử dụng. Vui lòng liên hệ quản trị viên để gia hạn.",
                    details={"account_id": str(account.id), "plan_expired": True},
                )

            if effective_plan.plan_expired:
                first_acc_id = (
                    await session.execute(
                        select(ShopeeAccount.id)
                        .where(
                            ShopeeAccount.user_id == current_user.id,
                            ShopeeAccount.archived_at.is_(None),
                            ShopeeAccount.enabled.is_(True),
                        )
                        .order_by(ShopeeAccount.created_at.asc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if first_acc_id is not None and first_acc_id != account.id:
                    raise AppError(
                        status_code=403,
                        code=ErrorCode.PLAN_EXPIRED,
                        message="Gói VIP đã hết hạn. Chỉ tài khoản Shopee đầu tiên được phép lên lịch.",
                        details={
                            "account_id": str(account.id),
                            "allowed_account_id": str(first_acc_id),
                            "plan_expired": True,
                        },
                    )

            # Check target_date quota EXCLUDING this job itself to prevent self double-counting!
            await _acquire_publish_quota_lock(session, account.id, new_target_day)
            published_count = int(
                (
                    await session.execute(
                        select(UsageDailyAccount.publish_count).where(
                            UsageDailyAccount.user_id == current_user.id,
                            UsageDailyAccount.account_id == account.id,
                            UsageDailyAccount.usage_date == new_target_day,
                        )
                    )
                ).scalar_one_or_none()
                or 0
            )
            other_pending_count = int(
                (
                    await session.execute(
                        select(func.count(PublishJob.id)).where(
                            PublishJob.user_id == current_user.id,
                            PublishJob.account_id == account.id,
                            PublishJob.target_date == new_target_day,
                            PublishJob.status.in_(ACTIVE_PUBLISH_STATUSES),
                            PublishJob.id != job.id,
                        )
                    )
                ).scalar_one()
                or 0
            )
            used_other = published_count + other_pending_count
            if used_other >= eff_limit:
                raise AppError(
                    status_code=429,
                    code=ErrorCode.PUBLISH_QUOTA_EXCEEDED,
                    message=f"Tài khoản Shopee đã đạt giới hạn đăng bài cho ngày {new_target_day.isoformat()}.",
                    details={
                        "account_id": str(account.id),
                        "target_date": new_target_day.isoformat(),
                        "used": used_other,
                        "limit": eff_limit,
                        "reset_at": next_vn_midnight_iso(new_target_day),
                        "plan_expired": effective_plan.plan_expired,
                    },
                )

        prev_status = job.status
        prev_day = job.target_date
        notes_parts: list[str] = []

        if new_sched is not None and new_target_day is not None:
            job.scheduled_at = new_sched
            job.target_date = new_target_day
            job.status = "SCHEDULED"
            job.next_retry_at = None
            job.error_code = ""
            job.error_message = ""
            notes_parts.append(f"Rescheduled from {prev_day.isoformat()} to {new_target_day.isoformat()}")

        if payload.caption is not None:
            raw_cap = payload.caption.strip()
            if _KNOWN_PLACEHOLDER_RE.search(raw_cap):
                first_prod_title = ""
                if isinstance(job.shopee_products_json, list) and job.shopee_products_json:
                    p0 = job.shopee_products_json[0]
                    if isinstance(p0, dict):
                        first_prod_title = str(p0.get("title") or p0.get("custom_name") or "")
                video_desc = ""
                if job.tiktok_video_id:
                    vid_row = (
                        await session.execute(
                            select(TiktokVideo.description).where(
                                TiktokVideo.user_id == current_user.id,
                                TiktokVideo.video_id == job.tiktok_video_id,
                            )
                        )
                    ).scalar_one_or_none()
                    video_desc = str(vid_row or "")
                default_hashtags = str(settings_map.get("publish.default_hashtags") or DEFAULT_HASHTAGS)
                job.caption = build_publish_caption(
                    raw_cap,
                    product_title=first_prod_title,
                    video_caption=video_desc,
                    hashtags=default_hashtags,
                    products=job.shopee_products_json if isinstance(job.shopee_products_json, list) else None,
                )
            else:
                job.caption = truncate_caption_safe(raw_cap, max_length=MAX_SHOPEE_CAPTION_LENGTH)
            notes_parts.append("Updated caption")

        job.updated_at = datetime.now(UTC)

        transition = PublishJobTransition(
            user_id=current_user.id,
            job_id=job.id,
            from_status=prev_status,
            to_status=job.status,
            checkpoint=job.checkpoint,
            note="; ".join(notes_parts),
        )
        session.add(transition)
        await session.flush()

        resp_resched = _serialize_job(job, account_name=account.name, transitions=[transition])
    await log_activity(
        current_user.id,
        area="publish",
        level="INFO",
        action_status="UPDATED",
        message=f"Đã cập nhật lịch đăng / mô tả cho bài #{str(job.id)[:8]} ({account.name}).",
        account_name=account.name,
        video_id=str(job.tiktok_video_id or ""),
        job_id=job.id,
    )
    return resp_resched


def _resolve_tunnel_for_gc(request: Request) -> TunnelHubProtocol:
    custom = getattr(request.app.state, "tunnel_hub", None)
    if custom is not None and isinstance(custom, TunnelHubProtocol):
        return custom
    return get_tunnel_hub()


@router.delete("/jobs/{job_id}", response_model=DeletePublishJobResponse)
async def delete_or_cancel_publish_job(
    job_id: str,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> DeletePublishJobResponse:
    job_uuid = _parse_uuid(job_id, "job_id")
    job_video_id = ""
    job_asset_id = ""
    resp: DeletePublishJobResponse

    async with _tenant_commit_tx(session, current_user.id):
        job = await session.get(PublishJob, job_uuid)
        if job is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy lệnh đăng bài.")
        if job.status == "RUNNING":
            raise AppError(
                status_code=409,
                code=ErrorCode.CONFLICT,
                message="Không thể xóa hoặc hủy bài đăng đang chạy (RUNNING).",
            )

        job_video_id = str(job.tiktok_video_id or "").strip()
        job_asset_id = str(job.local_asset_id or "").strip()

        if job.status in CANCELLABLE_STATUSES:
            prev_status = job.status
            job.status = "CANCELLED"
            job.updated_at = datetime.now(UTC)
            session.add(
                PublishJobTransition(
                    user_id=current_user.id,
                    job_id=job.id,
                    from_status=prev_status,
                    to_status="CANCELLED",
                    checkpoint=job.checkpoint,
                    note="Cancelled by user; target_date publish slot released",
                )
            )
            await session.flush()
            resp = DeletePublishJobResponse(
                ok=True,
                job_id=str(job.id),
                action="CANCELLED",
                status="CANCELLED",
            )
        else:
            # History deletion (PUBLISHED / FAILED / DRYRUN_OK / CANCELLED / OUTCOME_UNKNOWN):
            # NEVER decrements `usage_daily_accounts.publish_count` (anti-delete-bypass).
            await session.execute(
                delete(PublishJob).where(
                    PublishJob.user_id == current_user.id,
                    PublishJob.id == job.id,
                )
            )
            await session.flush()
            resp = DeletePublishJobResponse(
                ok=True,
                job_id=str(job_uuid),
                action="DELETED",
                status="DELETED",
            )

    if job_video_id:
        await prune_superseded_renders_for_completed_job(
            session,
            current_user.id,
            tiktok_video_id=job_video_id,
            job_local_asset_id=job_asset_id,
            tunnel=_resolve_tunnel_for_gc(request),
        )
    rt_hub = getattr(request.app.state, "realtime_hub", None)
    if resp.action == "CANCELLED":
        await finish_task(
            current_user.id,
            task_id=f"publish_{job_uuid}",
            kind="publish",
            label=f"Đăng bài #{str(job_uuid)[:8]}",
            status="done",
            detail="Bài đăng đã hủy",
            realtime=rt_hub,
        )
        await emit_realtime_safe(
            current_user.id,
            "publish.progress",
            {
                "job_id": str(job_uuid),
                "stage": "cancelled",
                "status": "CANCELLED",
                "progress": 100,
                "message": "Bài đăng đã hủy",
            },
            realtime=rt_hub,
        )
    await log_activity(
        current_user.id,
        area="publish",
        level="INFO",
        action_status=resp.action,
        message=(
            f"Đã hủy bài đăng chờ #{str(job_uuid)[:8]}."
            if resp.action == "CANCELLED"
            else f"Đã xóa lịch sử bài đăng #{str(job_uuid)[:8]}."
        ),
        video_id=job_video_id,
        job_id=job_uuid,
        realtime=rt_hub,
    )
    return resp


@router.post("/jobs/{job_id}/execute", response_model=ExecutePublishJobResponse)
async def execute_publish_job_endpoint(
    job_id: str,
    request: Request,
    dry_run: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ExecutePublishJobResponse:
    job_uuid = _parse_uuid(job_id, "job_id")
    executor = _resolve_publish_executor(request)
    exec_res = await executor.execute_job(
        session,
        user_id=current_user.id,
        job_id=job_uuid,
        dry_run=dry_run,
    )

    async with _tenant_commit_tx(session, current_user.id):
        job = await session.get(PublishJob, job_uuid)
        if job is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy lệnh đăng bài.")
        acc = await session.get(ShopeeAccount, job.account_id)
        transitions = (
            await session.execute(
                select(PublishJobTransition)
                .where(
                    PublishJobTransition.user_id == current_user.id,
                    PublishJobTransition.job_id == job_uuid,
                )
                .order_by(PublishJobTransition.id.asc())
            )
        ).scalars().all()
        job_resp = _serialize_job(job, account_name=acc.name if acc else "", transitions=list(transitions))

    return ExecutePublishJobResponse(
        ok=exec_res.ok,
        dry_run=dry_run,
        job=job_resp,
        dry_run_payload=exec_res.dry_run_payload,
        steps_completed=exec_res.steps_completed,
    )


@router.post("/jobs/{job_id}/outcome-review", response_model=PublishJobResponse)
async def outcome_review_publish_job(
    job_id: str,
    payload: OutcomeReviewRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> PublishJobResponse:
    job_uuid = _parse_uuid(job_id, "job_id")
    target_account_id: uuid.UUID | None = None
    target_day: date | None = None
    job_video_id = ""
    job_asset_id = ""

    async with _tenant_commit_tx(session, current_user.id):
        job = await session.get(PublishJob, job_uuid)
        if job is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy lệnh đăng bài.")
        if job.status != "OUTCOME_UNKNOWN":
            raise AppError(
                status_code=409,
                code=ErrorCode.CONFLICT,
                message="Chỉ cho phép đối soát thủ công bài đăng ở trạng thái OUTCOME_UNKNOWN.",
            )
        job_video_id = str(job.tiktok_video_id or "").strip()
        job_asset_id = str(job.local_asset_id or "").strip()

        acc = await session.get(ShopeeAccount, job.account_id)
        now_utc = datetime.now(UTC)

        if payload.decision == "PUBLISHED":
            post_id = (payload.published_post_id or payload.post_id or "").strip()
            post_url = payload.published_post_url.strip() or (
                f"https://sv.shopee.vn/share-video/{post_id}" if post_id else ""
            )
            job.status = "PUBLISHED"
            job.published_post_id = post_id
            job.published_post_url = post_url
            job.executed_at = job.executed_at or now_utc
            job.error_code = ""
            job.error_message = ""
            job.updated_at = now_utc
            note = payload.note.strip() or f"Manual outcome review confirmed PUBLISHED (post_id={post_id})"
            target_account_id = job.account_id
            target_day = job.target_date
        else:
            job.status = "FAILED"
            job.error_code = "OUTCOME_REVIEW_FAILED"
            job.error_message = payload.note.strip() or "Xác nhận thủ công bài đăng chưa xuất bản (FAILED)."
            job.updated_at = now_utc
            note = job.error_message

        transition = PublishJobTransition(
            user_id=current_user.id,
            job_id=job.id,
            from_status="OUTCOME_UNKNOWN",
            to_status=job.status,
            checkpoint=job.checkpoint,
            note=note[:500],
        )
        session.add(transition)
        session.add(
            ActivityEvent(
                user_id=current_user.id,
                level="SUCCESS" if job.status == "PUBLISHED" else "WARNING",
                area="publish",
                action_status=job.status,
                message=note[:500],
                account_name=acc.name if acc else "",
                video_id=job.tiktok_video_id or "",
                job_id=job.id,
            )
        )
        await session.flush()

        all_transitions = (
            await session.execute(
                select(PublishJobTransition)
                .where(
                    PublishJobTransition.user_id == current_user.id,
                    PublishJobTransition.job_id == job.id,
                )
                .order_by(PublishJobTransition.id.asc())
            )
        ).scalars().all()
        resp = _serialize_job(job, account_name=acc.name if acc else "", transitions=list(all_transitions))

    if payload.decision == "PUBLISHED" and target_account_id is not None:
        await quota_guard.record_publish_success(
            session,
            current_user.id,
            target_account_id,
            target_date=target_day,
        )

    if job_video_id:
        await prune_superseded_renders_for_completed_job(
            session,
            current_user.id,
            tiktok_video_id=job_video_id,
            job_local_asset_id=job_asset_id,
            tunnel=_resolve_tunnel_for_gc(request),
        )

    await emit_event_logged(
        current_user.id,
        area="publish",
        level="SUCCESS" if payload.decision == "PUBLISHED" else "WARNING",
        action_status=payload.decision,
        realtime=getattr(request.app.state, "realtime_hub", None),
    )
    return resp


# =============================================================================
# 3. Campaigns CRUD + Auto-Schedule (Future-Day D Quota + Clean Captions)
# =============================================================================


@router.post("/campaigns", response_model=PublishCampaignResponse, status_code=201)
async def create_campaign(
    payload: CreateCampaignRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> PublishCampaignResponse:
    account_uuid = _parse_uuid(payload.account_id, "account_id")
    handles = [h.strip().lstrip("@").lower() for h in payload.channel_handles if h.strip()]
    effective_plan = await quota_guard.resolve_effective_plan(session, current_user)

    async with _tenant_commit_tx(session, current_user.id):
        account = await session.get(ShopeeAccount, account_uuid)
        if account is None or account.archived_at is not None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy tài khoản Shopee.")

        camp = PublishCampaign(
            user_id=current_user.id,
            name=payload.name.strip(),
            account_id=account.id,
            channel_handles_json=handles,
            daily_quota=payload.daily_quota,
            start_time_hhmm=payload.start_time_hhmm,
            end_time_hhmm=payload.end_time_hhmm,
            jitter_minutes=payload.jitter_minutes,
            caption_template=payload.caption_template.strip() or DEFAULT_CAPTION_TEMPLATE,
            auto_attach_product=payload.auto_attach_product,
            enabled=payload.enabled,
        )
        session.add(camp)
        await session.flush()

        last_sched_count = 0
        last_sched_notes: list[str] = []
        if camp.enabled and payload.auto_schedule_today:
            settings_map = await _load_publish_settings(session, current_user.id)
            sched_res = await _schedule_single_campaign_tx(
                session,
                user=current_user,
                effective_plan=effective_plan,
                campaign=camp,
                target_day=vn_today(),
                max_count=None,
                settings_map=settings_map,
                raise_on_quota_full=False,
            )
            last_sched_count = sched_res.created_count
            last_sched_notes = list(sched_res.notes)

        camp_resp = _serialize_campaign(
            camp,
            account=account,
            scheduled_count=last_sched_count,
            last_scheduled_count=last_sched_count,
            last_schedule_notes=last_sched_notes,
        )
    await log_activity(
        current_user.id,
        area="publish",
        level="SUCCESS",
        action_status="CREATED",
        message=f"Đã tạo Lịch tự động '{camp.name}' cho '{account.name}' (lên lịch ngay {last_sched_count} bài).",
        account_name=account.name,
    )
    return camp_resp


@router.patch("/campaigns/{campaign_id}", response_model=PublishCampaignResponse)
async def update_campaign(
    campaign_id: str,
    payload: UpdateCampaignRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> PublishCampaignResponse:
    camp_uuid = _parse_uuid(campaign_id, "campaign_id")
    effective_plan = await quota_guard.resolve_effective_plan(session, current_user)
    async with _tenant_commit_tx(session, current_user.id):
        camp = await session.get(PublishCampaign, camp_uuid)
        if camp is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy lịch tự động.")

        if payload.account_id is not None:
            new_acc_uuid = _parse_uuid(payload.account_id, "account_id")
            acc = await session.get(ShopeeAccount, new_acc_uuid)
            if acc is None or acc.archived_at is not None:
                raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy tài khoản Shopee.")
            camp.account_id = acc.id
        else:
            acc = await session.get(ShopeeAccount, camp.account_id)

        if payload.name is not None:
            camp.name = payload.name.strip()
        if payload.channel_handles is not None:
            camp.channel_handles_json = [h.strip().lstrip("@").lower() for h in payload.channel_handles if h.strip()]
        if payload.daily_quota is not None:
            camp.daily_quota = payload.daily_quota
        if payload.start_time_hhmm is not None:
            camp.start_time_hhmm = payload.start_time_hhmm
        if payload.end_time_hhmm is not None:
            camp.end_time_hhmm = payload.end_time_hhmm
        if payload.jitter_minutes is not None:
            camp.jitter_minutes = payload.jitter_minutes
        if payload.caption_template is not None:
            camp.caption_template = payload.caption_template.strip() or DEFAULT_CAPTION_TEMPLATE
        if payload.auto_attach_product is not None:
            camp.auto_attach_product = payload.auto_attach_product
        if payload.enabled is not None:
            camp.enabled = payload.enabled
        camp.updated_at = datetime.now(UTC)
        await session.flush()

        last_sched_count = 0
        last_sched_notes: list[str] = []
        if camp.enabled and bool(payload.auto_schedule_today):
            settings_map = await _load_publish_settings(session, current_user.id)
            sched_res = await _schedule_single_campaign_tx(
                session,
                user=current_user,
                effective_plan=effective_plan,
                campaign=camp,
                target_day=vn_today(),
                max_count=None,
                settings_map=settings_map,
                raise_on_quota_full=False,
            )
            last_sched_count = sched_res.created_count
            last_sched_notes = list(sched_res.notes)

        total_sched = int(
            (
                await session.execute(
                    select(func.count(PublishJob.id)).where(
                        PublishJob.user_id == current_user.id,
                        PublishJob.campaign_id == camp.id,
                        PublishJob.status.in_(ACTIVE_PUBLISH_STATUSES),
                    )
                )
            ).scalar_one()
            or 0
        )
        camp_upd_resp = _serialize_campaign(
            camp,
            account=acc,
            scheduled_count=total_sched,
            last_scheduled_count=last_sched_count,
            last_schedule_notes=last_sched_notes,
        )
    await log_activity(
        current_user.id,
        area="publish",
        level="INFO",
        action_status="UPDATED",
        message=f"Đã cập nhật Lịch tự động '{camp.name}'.",
        account_name=acc.name if acc else "",
    )
    return camp_upd_resp


@router.delete("/campaigns/{campaign_id}", response_model=DeleteCampaignResponse)
async def delete_campaign(
    campaign_id: str,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> DeleteCampaignResponse:
    camp_uuid = _parse_uuid(campaign_id, "campaign_id")
    async with _tenant_commit_tx(session, current_user.id):
        camp = await session.get(PublishCampaign, camp_uuid)
        if camp is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy lịch tự động.")
        camp_del_name = camp.name
        await session.execute(
            delete(PublishCampaign).where(
                PublishCampaign.user_id == current_user.id,
                PublishCampaign.id == camp_uuid,
            )
        )
        await session.flush()
    await log_activity(
        current_user.id,
        area="publish",
        level="INFO",
        action_status="DELETED",
        message=f"Đã xóa Lịch tự động '{camp_del_name}'.",
    )
    return DeleteCampaignResponse(ok=True, campaign_id=str(camp_uuid))


@router.patch("/campaigns/{campaign_id}/toggle", response_model=PublishCampaignResponse)
@router.post("/campaigns/{campaign_id}/toggle", response_model=PublishCampaignResponse)
async def toggle_campaign(
    campaign_id: str,
    payload: ToggleCampaignRequest | None = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> PublishCampaignResponse:
    camp_uuid = _parse_uuid(campaign_id, "campaign_id")
    effective_plan = await quota_guard.resolve_effective_plan(session, current_user)
    async with _tenant_commit_tx(session, current_user.id):
        camp = await session.get(PublishCampaign, camp_uuid)
        if camp is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy lịch tự động.")
        camp.enabled = (not camp.enabled) if (payload is None or payload.enabled is None) else payload.enabled
        camp.updated_at = datetime.now(UTC)
        acc = await session.get(ShopeeAccount, camp.account_id)
        await session.flush()

        last_sched_count = 0
        last_sched_notes: list[str] = []
        auto_sched = True if payload is None else payload.auto_schedule_today
        if camp.enabled and auto_sched:
            settings_map = await _load_publish_settings(session, current_user.id)
            sched_res = await _schedule_single_campaign_tx(
                session,
                user=current_user,
                effective_plan=effective_plan,
                campaign=camp,
                target_day=vn_today(),
                max_count=None,
                settings_map=settings_map,
                raise_on_quota_full=False,
            )
            last_sched_count = sched_res.created_count
            last_sched_notes = list(sched_res.notes)

        total_sched = int(
            (
                await session.execute(
                    select(func.count(PublishJob.id)).where(
                        PublishJob.user_id == current_user.id,
                        PublishJob.campaign_id == camp.id,
                        PublishJob.status.in_(ACTIVE_PUBLISH_STATUSES),
                    )
                )
            ).scalar_one()
            or 0
        )
        camp_tog_resp = _serialize_campaign(
            camp,
            account=acc,
            scheduled_count=total_sched,
            last_scheduled_count=last_sched_count,
            last_schedule_notes=last_sched_notes,
        )
    await log_activity(
        current_user.id,
        area="publish",
        level="INFO",
        action_status="UPDATED",
        message=f"Đã {'bật' if camp.enabled else 'tắt'} Lịch tự động '{camp.name}' (lên lịch thêm {last_sched_count} bài).",
        account_name=acc.name if acc else "",
    )
    return camp_tog_resp


async def _schedule_single_campaign_tx(
    session: AsyncSession,
    *,
    user: User,
    effective_plan: EffectivePlan,
    campaign: PublishCampaign,
    target_day: date,
    max_count: int | None,
    settings_map: dict[str, Any],
    raise_on_quota_full: bool,
) -> ScheduleCampaignResponse:
    account = await session.get(ShopeeAccount, campaign.account_id)
    if account is None or account.archived_at is not None or not account.enabled:
        return ScheduleCampaignResponse(
            campaign_id=str(campaign.id),
            account_id=str(campaign.account_id),
            target_date=target_day.isoformat(),
            created_count=0,
            skipped_count=0,
            notes=["Tài khoản Shopee đang tắt hoặc đã lưu trữ."],
        )

    # Plan expired first-account check
    if effective_plan.hard_expired:
        if raise_on_quota_full:
            raise AppError(
                status_code=403,
                code=ErrorCode.PLAN_EXPIRED,
                message="Gói dịch vụ của bạn đã hết hạn sử dụng. Vui lòng liên hệ quản trị viên để gia hạn.",
                details={"account_id": str(account.id), "plan_expired": True},
            )
        return ScheduleCampaignResponse(
            campaign_id=str(campaign.id),
            account_id=str(account.id),
            target_date=target_day.isoformat(),
            created_count=0,
            skipped_count=0,
            notes=["Gói dịch vụ đã hết hạn sử dụng."],
        )
    if effective_plan.plan_expired:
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
        if first_acc_id is not None and first_acc_id != account.id:
            if raise_on_quota_full:
                raise AppError(
                    status_code=403,
                    code=ErrorCode.PLAN_EXPIRED,
                    message="Gói VIP đã hết hạn. Chỉ tài khoản Shopee đầu tiên được phép lên lịch.",
                    details={
                        "account_id": str(account.id),
                        "allowed_account_id": str(first_acc_id),
                        "plan_expired": True,
                    },
                )
            return ScheduleCampaignResponse(
                campaign_id=str(campaign.id),
                account_id=str(account.id),
                target_date=target_day.isoformat(),
                created_count=0,
                skipped_count=0,
                quota_blocked_count=campaign.daily_quota,
                notes=["PLAN_EXPIRED: Chỉ tài khoản Shopee đầu tiên được phép lên lịch."],
            )

    setting_daily_quota = _extract_setting_int(settings_map, "publish.default_daily_quota")
    eff_limit = _compute_effective_account_limit(effective_plan, account.daily_quota, setting_daily_quota)

    await _acquire_publish_quota_lock(session, account.id, target_day)
    published_count = int(
        (
            await session.execute(
                select(UsageDailyAccount.publish_count).where(
                    UsageDailyAccount.user_id == user.id,
                    UsageDailyAccount.account_id == account.id,
                    UsageDailyAccount.usage_date == target_day,
                )
            )
        ).scalar_one_or_none()
        or 0
    )
    pending_count = int(
        (
            await session.execute(
                select(func.count(PublishJob.id)).where(
                    PublishJob.user_id == user.id,
                    PublishJob.account_id == account.id,
                    PublishJob.target_date == target_day,
                    PublishJob.status.in_(ACTIVE_PUBLISH_STATUSES),
                )
            )
        ).scalar_one()
        or 0
    )
    used_or_reserved = published_count + pending_count
    remaining_slots = max(0, eff_limit - used_or_reserved)
    desired = min(campaign.daily_quota, max_count) if max_count is not None else campaign.daily_quota

    if remaining_slots <= 0:
        if raise_on_quota_full:
            raise AppError(
                status_code=429,
                code=ErrorCode.PUBLISH_QUOTA_EXCEEDED,
                message=f"Tài khoản '{account.name}' đã đạt giới hạn đăng bài cho ngày {target_day.isoformat()}.",
                details={
                    "account_id": str(account.id),
                    "target_date": target_day.isoformat(),
                    "used": used_or_reserved,
                    "limit": eff_limit,
                    "reset_at": next_vn_midnight_iso(target_day),
                    "plan_expired": effective_plan.plan_expired,
                },
            )
        return ScheduleCampaignResponse(
            campaign_id=str(campaign.id),
            account_id=str(account.id),
            target_date=target_day.isoformat(),
            created_count=0,
            skipped_count=0,
            quota_blocked_count=desired,
            notes=[f"PUBLISH_QUOTA_EXCEEDED: Đã dùng {used_or_reserved}/{eff_limit} lượt ngày {target_day.isoformat()}."],
        )

    quota_blocked = max(0, desired - remaining_slots)
    to_schedule = min(desired, remaining_slots)

    # Select candidate videos from configured channel handles (or all user videos)
    handles = [str(h).strip().lstrip("@").lower() for h in (campaign.channel_handles_json or []) if str(h).strip()]
    vid_stmt = select(TiktokVideo).where(TiktokVideo.user_id == user.id)
    if handles:
        chan_ids = (
            await session.execute(
                select(TiktokChannel.id).where(
                    TiktokChannel.user_id == user.id,
                    func.lower(TiktokChannel.handle).in_(handles),
                )
            )
        ).scalars().all()
        if not chan_ids:
            return ScheduleCampaignResponse(
                campaign_id=str(campaign.id),
                account_id=str(account.id),
                target_date=target_day.isoformat(),
                created_count=0,
                skipped_count=0,
                quota_blocked_count=quota_blocked,
                notes=["Không tìm thấy kênh TikTok khớp danh sách kênh của lịch tự động."],
            )
        vid_stmt = vid_stmt.where(TiktokVideo.channel_id.in_(chan_ids))

    # Exclude videos already scheduled/published on this account
    already_used_vids = set(
        (
            await session.execute(
                select(PublishJob.tiktok_video_id).where(
                    PublishJob.user_id == user.id,
                    PublishJob.account_id == account.id,
                    PublishJob.tiktok_video_id.is_not(None),
                    PublishJob.status.not_in(("CANCELLED", "FAILED")),
                )
            )
        ).scalars().all()
    )
    candidates = (
        await session.execute(
            vid_stmt.order_by(TiktokVideo.updated_at.desc()).limit(200)
        )
    ).scalars().all()

    # Prefer MIXED > DOWNLOADED > REMOTE
    priority_order = {"MIXED": 0, "DOWNLOADED": 1, "REMOTE": 2}
    eligible_videos = [v for v in candidates if v.video_id not in already_used_vids]
    eligible_videos.sort(key=lambda v: priority_order.get(v.local_status, 3))

    chosen = eligible_videos[:to_schedule]
    if not chosen:
        return ScheduleCampaignResponse(
            campaign_id=str(campaign.id),
            account_id=str(account.id),
            target_date=target_day.isoformat(),
            created_count=0,
            skipped_count=0,
            quota_blocked_count=quota_blocked,
            notes=["Không còn video khả dụng chưa lên lịch cho tài khoản này."],
        )

    matched_map = (
        await _load_confirmed_products_for_videos(session, user.id, [v.video_id for v in chosen])
        if campaign.auto_attach_product
        else {}
    )
    default_hashtags = str(settings_map.get("publish.default_hashtags") or DEFAULT_HASHTAGS)
    spread_times = _generate_spread_times(
        target_day,
        len(chosen),
        start_hhmm=campaign.start_time_hhmm,
        end_hhmm=campaign.end_time_hhmm,
        jitter_minutes=campaign.jitter_minutes,
    )

    camp_ch_ids = {v.channel_id for v in chosen if v.channel_id is not None}
    camp_ch_map: dict[uuid.UUID, tuple[str, str]] = {}
    if camp_ch_ids:
        ch_rows = (
            await session.execute(
                select(TiktokChannel.id, TiktokChannel.handle, TiktokChannel.display_name).where(
                    TiktokChannel.user_id == user.id,
                    TiktokChannel.id.in_(camp_ch_ids),
                )
            )
        ).all()
        camp_ch_map = {cid: (str(h or ""), str(dn or "")) for cid, h, dn in ch_rows}

    created_jobs: list[PublishJobResponse] = []
    for vid, sched_dt in zip(chosen, spread_times, strict=True):
        prods = matched_map.get(vid.video_id, [])[:MAX_CART_PRODUCTS]
        prods_dicts = [p.model_dump() for p in prods]
        first_title = prods[0].title if prods else ""
        ch_handle, ch_name = camp_ch_map.get(vid.channel_id, ("", "")) if vid.channel_id else ("", "")
        caption = build_publish_caption(
            campaign.caption_template,
            product_title=first_title,
            video_caption=vid.description,
            hashtags=default_hashtags,
            products=prods_dicts,
            channel_handle=ch_handle,
            channel_name=ch_name,
        )
        asset_id = vid.latest_render_asset_id or vid.asset_id or ""
        job = PublishJob(
            user_id=user.id,
            idempotency_key="",
            account_id=account.id,
            campaign_id=campaign.id,
            tiktok_video_id=vid.video_id,
            local_asset_id=asset_id,
            caption=caption,
            shopee_products_json=[p.model_dump() for p in prods],
            status="SCHEDULED",
            checkpoint="QUEUED",
            target_date=target_day,
            scheduled_at=sched_dt,
        )
        session.add(job)
        await session.flush()
        transition = PublishJobTransition(
            user_id=user.id,
            job_id=job.id,
            from_status="",
            to_status="SCHEDULED",
            checkpoint="QUEUED",
            note=f"Auto-scheduled by campaign '{campaign.name}' for {target_day.isoformat()}",
        )
        session.add(transition)
        await session.flush()
        created_jobs.append(_serialize_job(job, account_name=account.name, transitions=[transition]))

    notes: list[str] = []
    if quota_blocked > 0:
        notes.append(f"Đã giới hạn theo hạn mức ngày {target_day.isoformat()} ({used_or_reserved + len(created_jobs)}/{eff_limit}).")

    return ScheduleCampaignResponse(
        campaign_id=str(campaign.id),
        account_id=str(account.id),
        target_date=target_day.isoformat(),
        created_count=len(created_jobs),
        skipped_count=max(0, to_schedule - len(created_jobs)),
        quota_blocked_count=quota_blocked,
        jobs=created_jobs,
        notes=notes,
    )


@router.post("/campaigns/{campaign_id}/schedule", response_model=ScheduleCampaignResponse)
async def schedule_campaign(
    campaign_id: str,
    payload: ScheduleCampaignRequest | None = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ScheduleCampaignResponse:
    camp_uuid = _parse_uuid(campaign_id, "campaign_id")
    effective_plan = await quota_guard.resolve_effective_plan(session, current_user)
    target_day = (payload.target_date if payload and payload.target_date else None) or vn_today()
    max_count = payload.max_count if payload else None

    async with _tenant_commit_tx(session, current_user.id):
        camp = await session.get(PublishCampaign, camp_uuid)
        if camp is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy lịch tự động.")
        camp_title = camp.name
        settings_map = await _load_publish_settings(session, current_user.id)
        sched_res = await _schedule_single_campaign_tx(
            session,
            user=current_user,
            effective_plan=effective_plan,
            campaign=camp,
            target_day=target_day,
            max_count=max_count,
            settings_map=settings_map,
            raise_on_quota_full=True,
        )
    if sched_res.created_count > 0 or sched_res.quota_blocked_count > 0:
        await log_activity(
            current_user.id,
            area="publish",
            level="WARNING" if sched_res.quota_blocked_count > 0 else "SUCCESS",
            action_status="SCHEDULED",
            message=(
                f"Chạy Lịch tự động '{camp_title}' ngày {target_day.isoformat()}: "
                f"tạo {sched_res.created_count} bài, bỏ qua {sched_res.skipped_count}, chặn hạn mức {sched_res.quota_blocked_count}."
            ),
        )
    return sched_res


@router.post("/campaigns/schedule-all", response_model=ScheduleAllCampaignsResponse)
async def schedule_all_campaigns(
    payload: ScheduleAllCampaignsRequest | None = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ScheduleAllCampaignsResponse:
    uid = current_user.id
    effective_plan = await quota_guard.resolve_effective_plan(session, current_user)
    target_day = (payload.target_date if payload and payload.target_date else None) or vn_today()
    sched_task_id = f"sched_all_{target_day.isoformat()}"
    results: list[ScheduleCampaignResponse] = []

    async with track_task(
        uid,
        task_id=sched_task_id,
        kind="publish",
        label=f"Chạy tất cả Lịch tự động ({target_day.isoformat()})",
        detail="Đang lên lịch bài đăng cho các chiến dịch đang bật...",
        initial_progress=35,
        timeout_sec=300,
    ) as sched_task:
        async with _tenant_commit_tx(session, uid):
            settings_map = await _load_publish_settings(session, uid)
            campaigns = (
                await session.execute(
                    select(PublishCampaign)
                    .where(
                        PublishCampaign.user_id == uid,
                        PublishCampaign.enabled.is_(True),
                    )
                    .order_by(PublishCampaign.created_at.asc())
                )
            ).scalars().all()

            for camp in campaigns:
                res = await _schedule_single_campaign_tx(
                    session,
                    user=current_user,
                    effective_plan=effective_plan,
                    campaign=camp,
                    target_day=target_day,
                    max_count=None,
                    settings_map=settings_map,
                    raise_on_quota_full=False,
                )
                results.append(res)

        total_created = sum(r.created_count for r in results)
        total_blocked = sum(r.quota_blocked_count for r in results)
        summary_msg = (
            f"Chạy tất cả Lịch tự động ({len(results)} lịch, ngày {target_day.isoformat()}): "
            f"tạo mới {total_created} bài, chặn hạn mức {total_blocked}."
        )
        await sched_task.complete(summary_msg)
        if results:
            await log_activity(
                uid,
                area="publish",
                level="WARNING" if total_blocked > 0 else "SUCCESS",
                action_status="SCHEDULED",
                message=summary_msg,
            )
    return ScheduleAllCampaignsResponse(
        target_date=target_day.isoformat(),
        campaigns_processed=len(results),
        total_created=total_created,
        total_quota_blocked=total_blocked,
        results=results,
    )


# =============================================================================
# 4. Excel (.xlsx / .csv) & SSRF-Guarded Google Sheets Endpoints
# =============================================================================


@router.get("/sheets/template")
async def download_sheet_template(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    async with _tenant_commit_tx(session, current_user.id):
        account_names = list(
            (
                await session.execute(
                    select(ShopeeAccount.name)
                    .where(
                        ShopeeAccount.user_id == current_user.id,
                        ShopeeAccount.archived_at.is_(None),
                    )
                    .order_by(ShopeeAccount.name.asc())
                )
            ).scalars().all()
        )
        preset_names = list(
            (
                await session.execute(
                    select(MixPreset.name)
                    .where(MixPreset.user_id == current_user.id)
                    .order_by(MixPreset.name.asc())
                )
            ).scalars().all()
        )

    xlsx_bytes = generate_sheet_template_xlsx(account_names=account_names, preset_names=preset_names)
    return Response(
        content=xlsx_bytes,
        media_type=XLSX_MEDIA_TYPE,
        headers={
            "Content-Disposition": 'attachment; filename="shopee_video_publish_template.xlsx"',
        },
    )


async def _parse_incoming_sheet_request(
    request: Request,
    *,
    known_accounts: set[str],
    known_presets: set[str],
    default_caption_template: str,
    default_hashtags: str,
) -> SheetParseReport:
    content_type = (request.headers.get("content-type") or "").lower()
    google_sheet_url = ""
    uploaded_bytes: bytes | None = None
    uploaded_filename = ""

    if "multipart/form-data" in content_type:
        form = await request.form()
        raw_url = form.get("google_sheet_url") or form.get("sheet_url") or form.get("url")
        if isinstance(raw_url, str):
            google_sheet_url = raw_url.strip()
        file_item = form.get("file")
        if file_item is not None and hasattr(file_item, "read"):
            uploaded_bytes = await _read_bounded_upload_bytes(file_item)
            uploaded_filename = str(getattr(file_item, "filename", "") or "upload.xlsx")
    elif "application/json" in content_type:
        try:
            body = await request.json()
        except Exception as exc:
            raise AppError(
                status_code=422,
                code=ErrorCode.VALIDATION_ERROR,
                message="JSON đầu vào không hợp lệ.",
            ) from exc
        if isinstance(body, dict):
            google_sheet_url = str(
                body.get("google_sheet_url") or body.get("sheet_url") or body.get("url") or ""
            ).strip()
    else:
        raw_q = request.query_params.get("google_sheet_url") or request.query_params.get("url") or ""
        google_sheet_url = raw_q.strip()

    if uploaded_bytes is not None and uploaded_filename:
        try:
            return await asyncio.to_thread(
                parse_sheet_bytes,
                uploaded_bytes,
                uploaded_filename,
                known_accounts=known_accounts,
                known_presets=known_presets,
                default_caption_template=default_caption_template,
                default_hashtags=default_hashtags,
            )
        except ValueError as exc:
            raise AppError(
                status_code=422,
                code=ErrorCode.VALIDATION_ERROR,
                message=str(exc),
            ) from exc

    if google_sheet_url:
        custom_transport = getattr(request.app.state, "sheets_http_transport", None)
        try:
            return await import_google_sheets_preview(
                google_sheet_url,
                known_accounts=known_accounts,
                known_presets=known_presets,
                default_caption_template=default_caption_template,
                default_hashtags=default_hashtags,
                transport=custom_transport,
            )
        except SSRFBlockedError as exc:
            raise AppError(
                status_code=400,
                code=ErrorCode.BAD_REQUEST,
                message=str(exc),
                details={"reason": exc.reason, "ssrf_blocked": True},
            ) from exc
        except ValueError as exc:
            raise AppError(
                status_code=422,
                code=ErrorCode.VALIDATION_ERROR,
                message=str(exc),
            ) from exc

    raise AppError(
        status_code=422,
        code=ErrorCode.VALIDATION_ERROR,
        message="Vui lòng tải lên tệp .xlsx/.csv hoặc cung cấp google_sheet_url hợp lệ.",
    )


@router.post("/sheets/preview", response_model=SheetPreviewResponse)
async def preview_sheet_import(
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> SheetPreviewResponse:
    async with _tenant_commit_tx(session, current_user.id):
        accounts = (
            await session.execute(
                select(ShopeeAccount).where(
                    ShopeeAccount.user_id == current_user.id,
                    ShopeeAccount.archived_at.is_(None),
                )
            )
        ).scalars().all()
        presets = (
            await session.execute(select(MixPreset.name).where(MixPreset.user_id == current_user.id))
        ).scalars().all()
        settings_map = await _load_publish_settings(session, current_user.id)

    account_id_by_name = {acc.name.strip().lower(): str(acc.id) for acc in accounts}
    known_accounts = {acc.name for acc in accounts}
    known_presets = set(presets)
    default_template = str(settings_map.get("publish.caption_template") or DEFAULT_CAPTION_TEMPLATE)
    default_hashtags = str(settings_map.get("publish.default_hashtags") or DEFAULT_HASHTAGS)

    report = await _parse_incoming_sheet_request(
        request,
        known_accounts=known_accounts,
        known_presets=known_presets,
        default_caption_template=default_template,
        default_hashtags=default_hashtags,
    )

    row_items: list[SheetPreviewRowResponse] = []
    for row in report.rows:
        v_status: Literal["VALID", "WARNING", "ERROR"] = (
            "ERROR" if not row.is_valid else ("WARNING" if row.warnings else "VALID")
        )
        row_items.append(
            SheetPreviewRowResponse(
                row_number=row.row_number,
                account_name=row.account_name,
                account_id=account_id_by_name.get(row.account_name.strip().lower()),
                video_source=row.video_source,
                video_id=row.video_id,
                shop_id=row.shop_id,
                item_id=row.item_id,
                caption=row.caption,
                preset_mix=row.preset_mix,
                scheduled_raw=row.scheduled_raw,
                scheduled_at=_iso_or_none(row.scheduled_at),
                target_date=row.target_date.isoformat() if row.target_date else None,
                idempotency_note=row.idempotency_note,
                validation_status=v_status,
                errors=row.errors,
                warnings=row.warnings,
            )
        )

    issue_items = [
        SheetRowIssueResponse(
            row_number=iss.row_number,
            field=iss.field,
            severity=iss.severity,
            message=iss.message,
        )
        for iss in report.issues
    ]

    return SheetPreviewResponse(
        ok=True,
        source_type=report.source_type,
        total_rows=report.total_rows,
        valid_rows=report.valid_rows,
        warning_rows=report.warning_rows,
        error_rows=report.error_rows,
        rows=row_items,
        issues=issue_items,
    )


@router.post("/sheets/import", response_model=SheetImportResponse)
async def import_sheet_jobs(
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> SheetImportResponse:
    async with _tenant_commit_tx(session, current_user.id):
        accounts = (
            await session.execute(
                select(ShopeeAccount).where(
                    ShopeeAccount.user_id == current_user.id,
                    ShopeeAccount.archived_at.is_(None),
                )
            )
        ).scalars().all()
        presets = (
            await session.execute(select(MixPreset.name).where(MixPreset.user_id == current_user.id))
        ).scalars().all()
        settings_map = await _load_publish_settings(session, current_user.id)

    account_by_name = {acc.name.strip().lower(): acc for acc in accounts}
    known_accounts = {acc.name for acc in accounts}
    known_presets = set(presets)
    setting_daily_quota = _extract_setting_int(settings_map, "publish.default_daily_quota")
    default_template = str(settings_map.get("publish.caption_template") or DEFAULT_CAPTION_TEMPLATE)
    default_hashtags = str(settings_map.get("publish.default_hashtags") or DEFAULT_HASHTAGS)

    report = await _parse_incoming_sheet_request(
        request,
        known_accounts=known_accounts,
        known_presets=known_presets,
        default_caption_template=default_template,
        default_hashtags=default_hashtags,
    )

    created_jobs: list[PublishJobResponse] = []
    results: list[SheetImportRowResult] = []
    skipped_count = 0
    quota_blocked_count = 0
    error_count = 0
    last_quota_error: AppError | None = None

    async with _tenant_commit_tx(session, current_user.id):
        # Preload known video_ids for safe Composite FK resolution
        candidate_vids = [r.video_id for r in report.rows if r.video_id]
        video_map: dict[str, TiktokVideo] = {}
        if candidate_vids:
            vid_rows = (
                await session.execute(
                    select(TiktokVideo).where(
                        TiktokVideo.user_id == current_user.id,
                        TiktokVideo.video_id.in_(candidate_vids),
                    )
                )
            ).scalars().all()
            video_map = {v.video_id: v for v in vid_rows}

        for row in report.rows:
            if not row.is_valid:
                error_count += 1
                results.append(
                    SheetImportRowResult(
                        row_number=row.row_number,
                        ok=False,
                        target_date=row.target_date.isoformat() if row.target_date else None,
                        error_code=ErrorCode.VALIDATION_ERROR,
                        error_message="; ".join(row.errors),
                    )
                )
                continue

            acc = account_by_name.get(row.account_name.strip().lower())
            if acc is None:
                error_count += 1
                results.append(
                    SheetImportRowResult(
                        row_number=row.row_number,
                        ok=False,
                        error_code=ErrorCode.NOT_FOUND,
                        error_message=f"Không tìm thấy tài khoản Shopee '{row.account_name}'.",
                    )
                )
                continue

            idem_key = row.idempotency_note.strip()[:128]
            if idem_key:
                existing = (
                    await session.execute(
                        select(PublishJob).where(
                            PublishJob.user_id == current_user.id,
                            PublishJob.idempotency_key == idem_key,
                        )
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    skipped_count += 1
                    results.append(
                        SheetImportRowResult(
                            row_number=row.row_number,
                            ok=True,
                            job_id=str(existing.id),
                            target_date=existing.target_date.isoformat(),
                            error_code="IDEMPOTENT_SKIP",
                            error_message="Đã tồn tại bài đăng với cùng khóa ghi_chu_key.",
                        )
                    )
                    continue

            sched_dt = row.scheduled_at or datetime.now(UTC)
            try:
                await _acquire_publish_quota_lock(session, acc.id, vn_date_of(sched_dt))
                _, _, target_day = await quota_guard.check_publish_quota_for_date(
                    session,
                    current_user,
                    acc.id,
                    sched_dt,
                    account_daily_quota=acc.daily_quota,
                    user_setting_daily_quota=setting_daily_quota,
                )
            except AppError as exc:
                quota_blocked_count += 1
                last_quota_error = exc
                results.append(
                    SheetImportRowResult(
                        row_number=row.row_number,
                        ok=False,
                        target_date=row.target_date.isoformat() if row.target_date else None,
                        error_code=exc.code,
                        error_message=exc.message,
                    )
                )
                continue

            matched_video = video_map.get(row.video_id)
            local_asset_id = (
                (matched_video.latest_render_asset_id or matched_video.asset_id)
                if matched_video is not None
                else row.video_source
            )
            products_json: list[dict[str, Any]] = []
            if row.item_id:
                products_json.append(
                    {
                        "item_id": row.item_id,
                        "shop_id": row.shop_id,
                        "title": "",
                        "custom_name": "",
                        "source_tab": 2,
                        "mcn_campaign_token": "",
                    }
                )

            job = PublishJob(
                user_id=current_user.id,
                idempotency_key=idem_key,
                account_id=acc.id,
                tiktok_video_id=matched_video.video_id if matched_video is not None else None,
                local_asset_id=local_asset_id,
                caption=row.caption,
                shopee_products_json=products_json,
                status="SCHEDULED",
                checkpoint="QUEUED",
                target_date=target_day,
                scheduled_at=sched_dt,
            )
            session.add(job)
            await session.flush()

            transition = PublishJobTransition(
                user_id=current_user.id,
                job_id=job.id,
                from_status="",
                to_status="SCHEDULED",
                checkpoint="QUEUED",
                note=f"Imported from {report.source_type} row #{row.row_number} (target_date={target_day.isoformat()})",
            )
            session.add(transition)
            await session.flush()

            job_resp = _serialize_job(job, account_name=acc.name, transitions=[transition])
            created_jobs.append(job_resp)
            results.append(
                SheetImportRowResult(
                    row_number=row.row_number,
                    ok=True,
                    job_id=str(job.id),
                    target_date=target_day.isoformat(),
                )
            )

    if len(created_jobs) == 0 and quota_blocked_count > 0 and last_quota_error is not None:
        await log_activity(
            current_user.id,
            area="publish",
            level="WARNING",
            action_status="FAILED",
            message=f"Nhập lịch từ {report.source_type} bị chặn hạn mức đăng ({quota_blocked_count} dòng): {last_quota_error.message}",
            response_code=last_quota_error.status_code,
        )
        raise last_quota_error

    import_msg = (
        f"Nhập lịch từ {report.source_type} ({report.total_rows} dòng): "
        f"{len(created_jobs)} tạo mới, {skipped_count} bỏ qua, {quota_blocked_count} chặn hạn mức, {error_count} lỗi."
    )
    lvl = "SUCCESS" if (error_count == 0 and quota_blocked_count == 0) else ("ERROR" if len(created_jobs) == 0 else "WARNING")
    await log_activity(
        current_user.id,
        area="publish",
        level=lvl,
        action_status="IMPORTED" if len(created_jobs) > 0 else "FAILED",
        message=import_msg,
    )
    return SheetImportResponse(
        ok=True,
        source_type=report.source_type,
        total_rows=report.total_rows,
        created_count=len(created_jobs),
        skipped_count=skipped_count,
        quota_blocked_count=quota_blocked_count,
        error_count=error_count,
        jobs=created_jobs,
        results=results,
    )


@router.post("/sheets/export")
async def export_sheet_jobs(
    payload: SheetExportRequest | None = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    async with _tenant_commit_tx(session, current_user.id):
        accounts = (
            await session.execute(
                select(ShopeeAccount).where(ShopeeAccount.user_id == current_user.id)
            )
        ).scalars().all()
        acc_names = {a.id: a.name for a in accounts}

        stmt = select(PublishJob).where(PublishJob.user_id == current_user.id)
        if payload:
            if payload.account_id:
                stmt = stmt.where(PublishJob.account_id == _parse_uuid(payload.account_id, "account_id"))
            if payload.status:
                stmt = stmt.where(PublishJob.status == payload.status)
            if payload.target_date_from:
                stmt = stmt.where(PublishJob.target_date >= payload.target_date_from)
            if payload.target_date_to:
                stmt = stmt.where(PublishJob.target_date <= payload.target_date_to)

        jobs = (
            await session.execute(stmt.order_by(PublishJob.scheduled_at.asc().nulls_last(), PublishJob.created_at.desc()))
        ).scalars().all()

    export_rows: list[dict[str, Any]] = []
    for j in jobs:
        prod_ref = ""
        if isinstance(j.shopee_products_json, list) and j.shopee_products_json:
            first_p = j.shopee_products_json[0]
            if isinstance(first_p, dict):
                sid = str(first_p.get("shop_id") or "").strip()
                iid = str(first_p.get("item_id") or "").strip()
                prod_ref = f"{sid}:{iid}" if (sid and iid) else iid
        export_rows.append(
            {
                "account_name": acc_names.get(j.account_id, ""),
                "video_id": j.tiktok_video_id or j.local_asset_id or "",
                "shopee_product": prod_ref,
                "caption": j.caption,
                "preset_mix": "KHONG_MIX",
                "scheduled_at": j.scheduled_at.astimezone(VN_TZ).strftime("%Y-%m-%d %H:%M") if j.scheduled_at else "",
                "status": j.status,
                "published_post_id": j.published_post_id,
                "idempotency_key": j.idempotency_key,
            }
        )
    await log_activity(
        current_user.id,
        area="publish",
        level="INFO",
        action_status="EXPORTED",
        message=f"Đã xuất file Excel lịch đăng ({len(export_rows)} bài).",
    )

    xlsx_bytes = export_jobs_to_xlsx(export_rows)
    return Response(
        content=xlsx_bytes,
        media_type=XLSX_MEDIA_TYPE,
        headers={
            "Content-Disposition": 'attachment; filename="shopee_video_publish_export.xlsx"',
        },
    )
