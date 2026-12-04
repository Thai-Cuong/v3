"""Excel (.xlsx / .csv) & SSRF-guarded Google Sheets service with full `preset_id` round-trip persistence."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.quota import VN_TZ, quota_guard, vn_date_of
from app.core.ssrf import SSRFBlockedError
from app.models.auth import User
from app.models.publishing import PublishJob, PublishJobTransition
from app.models.shopee import ShopeeAccount
from app.models.studio import MixPreset
from app.models.tiktok import TiktokVideo
from app.schemas.publishing import (
    PublishJobResponse,
    SheetExportRequest,
    SheetImportResponse,
    SheetImportRowResult,
    SheetPreviewResponse,
    SheetPreviewRowResponse,
    SheetRowIssueResponse,
)
from app.services.infra.activity_log import log_activity
from app.services.publishing.caption_builder import DEFAULT_CAPTION_TEMPLATE, DEFAULT_HASHTAGS
from app.services.publishing.sheets import (
    SheetParseReport,
    export_jobs_to_xlsx,
    generate_sheet_template_xlsx,
    import_google_sheets_preview,
    parse_sheet_bytes,
)
from app.services.publishing.slot_planner import (
    acquire_publish_quota_lock,
    extract_setting_int,
    iso_or_none,
    load_publish_settings,
    parse_publish_uuid,
    serialize_publish_job,
    tenant_commit_tx,
)


async def build_customer_sheet_template_xlsx(
    session: AsyncSession,
    *,
    current_user: User,
) -> bytes:
    async with tenant_commit_tx(session, current_user.id):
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
    return generate_sheet_template_xlsx(account_names=account_names, preset_names=preset_names)


async def parse_sheet_input_source(
    *,
    uploaded_bytes: bytes | None,
    uploaded_filename: str,
    google_sheet_url: str,
    known_accounts: set[str],
    known_presets: set[str],
    default_caption_template: str,
    default_hashtags: str,
    custom_transport: Any = None,
) -> SheetParseReport:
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


async def preview_customer_sheet_import(
    session: AsyncSession,
    *,
    current_user: User,
    uploaded_bytes: bytes | None,
    uploaded_filename: str,
    google_sheet_url: str,
    custom_transport: Any = None,
) -> SheetPreviewResponse:
    async with tenant_commit_tx(session, current_user.id):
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
        settings_map = await load_publish_settings(session, current_user.id)

    account_id_by_name = {acc.name.strip().lower(): str(acc.id) for acc in accounts}
    known_accounts = {acc.name for acc in accounts}
    known_presets = set(presets)
    default_template = str(settings_map.get("publish.caption_template") or DEFAULT_CAPTION_TEMPLATE)
    default_hashtags = str(settings_map.get("publish.default_hashtags") or DEFAULT_HASHTAGS)

    report = await parse_sheet_input_source(
        uploaded_bytes=uploaded_bytes,
        uploaded_filename=uploaded_filename,
        google_sheet_url=google_sheet_url,
        known_accounts=known_accounts,
        known_presets=known_presets,
        default_caption_template=default_template,
        default_hashtags=default_hashtags,
        custom_transport=custom_transport,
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
                scheduled_at=iso_or_none(row.scheduled_at),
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


async def import_customer_sheet_jobs(
    session: AsyncSession,
    *,
    current_user: User,
    uploaded_bytes: bytes | None,
    uploaded_filename: str,
    google_sheet_url: str,
    custom_transport: Any = None,
) -> SheetImportResponse:
    async with tenant_commit_tx(session, current_user.id):
        accounts = (
            await session.execute(
                select(ShopeeAccount).where(
                    ShopeeAccount.user_id == current_user.id,
                    ShopeeAccount.archived_at.is_(None),
                )
            )
        ).scalars().all()
        preset_rows = (
            await session.execute(
                select(MixPreset.id, MixPreset.name).where(MixPreset.user_id == current_user.id)
            )
        ).all()
        settings_map = await load_publish_settings(session, current_user.id)

    account_by_name = {acc.name.strip().lower(): acc for acc in accounts}
    known_accounts = {acc.name for acc in accounts}
    known_presets = {str(name) for _, name in preset_rows}
    preset_id_by_name: dict[str, uuid.UUID] = {
        str(name).strip().lower(): pid for pid, name in preset_rows
    }
    setting_daily_quota = extract_setting_int(settings_map, "publish.default_daily_quota")
    default_template = str(settings_map.get("publish.caption_template") or DEFAULT_CAPTION_TEMPLATE)
    default_hashtags = str(settings_map.get("publish.default_hashtags") or DEFAULT_HASHTAGS)

    report = await parse_sheet_input_source(
        uploaded_bytes=uploaded_bytes,
        uploaded_filename=uploaded_filename,
        google_sheet_url=google_sheet_url,
        known_accounts=known_accounts,
        known_presets=known_presets,
        default_caption_template=default_template,
        default_hashtags=default_hashtags,
        custom_transport=custom_transport,
    )

    created_jobs: list[PublishJobResponse] = []
    results: list[SheetImportRowResult] = []
    skipped_count = 0
    quota_blocked_count = 0
    error_count = 0
    last_quota_error: AppError | None = None

    async with tenant_commit_tx(session, current_user.id):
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
                await acquire_publish_quota_lock(session, acc.id, vn_date_of(sched_dt))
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

            preset_key = (row.preset_mix or "").strip().lower()
            resolved_preset_id: uuid.UUID | None = (
                None if (not preset_key or preset_key == "khong_mix") else preset_id_by_name.get(preset_key)
            )

            job = PublishJob(
                user_id=current_user.id,
                idempotency_key=idem_key,
                account_id=acc.id,
                tiktok_video_id=matched_video.video_id if matched_video is not None else None,
                local_asset_id=local_asset_id,
                preset_id=resolved_preset_id,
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

            job_resp = serialize_publish_job(job, account_name=acc.name, transitions=[transition])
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


async def export_customer_sheet_jobs_xlsx(
    session: AsyncSession,
    *,
    current_user: User,
    payload: SheetExportRequest | None = None,
) -> bytes:
    async with tenant_commit_tx(session, current_user.id):
        accounts = (
            await session.execute(
                select(ShopeeAccount).where(ShopeeAccount.user_id == current_user.id)
            )
        ).scalars().all()
        acc_names = {a.id: a.name for a in accounts}

        preset_rows = (
            await session.execute(
                select(MixPreset.id, MixPreset.name).where(MixPreset.user_id == current_user.id)
            )
        ).all()
        preset_names: dict[uuid.UUID, str] = {pid: str(name) for pid, name in preset_rows}

        stmt = select(PublishJob).where(PublishJob.user_id == current_user.id)
        if payload:
            if payload.account_id:
                stmt = stmt.where(PublishJob.account_id == parse_publish_uuid(payload.account_id, "account_id"))
            if payload.status:
                stmt = stmt.where(PublishJob.status == payload.status)
            if payload.target_date_from:
                stmt = stmt.where(PublishJob.target_date >= payload.target_date_from)
            if payload.target_date_to:
                stmt = stmt.where(PublishJob.target_date <= payload.target_date_to)

        jobs = (
            await session.execute(
                stmt.order_by(PublishJob.scheduled_at.asc().nulls_last(), PublishJob.created_at.desc())
            )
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
        preset_label = preset_names.get(j.preset_id, "KHONG_MIX") if j.preset_id else "KHONG_MIX"
        export_rows.append(
            {
                "account_name": acc_names.get(j.account_id, ""),
                "video_id": j.tiktok_video_id or j.local_asset_id or "",
                "shopee_product": prod_ref,
                "caption": j.caption,
                "preset_mix": preset_label,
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
    return export_jobs_to_xlsx(export_rows)
