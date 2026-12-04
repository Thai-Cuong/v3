"""Thin customer router: Excel (.xlsx / .csv) & SSRF-guarded Google Sheets endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.customer.auth import get_current_user
from app.core.database import get_db_session
from app.core.errors import AppError, ErrorCode
from app.models.auth import User
from app.schemas.publishing import (
    SheetExportRequest,
    SheetImportResponse,
    SheetPreviewResponse,
)
from app.services.publishing.sheet_service import (
    build_customer_sheet_template_xlsx,
    export_customer_sheet_jobs_xlsx,
    import_customer_sheet_jobs,
    preview_customer_sheet_import,
)
from app.services.publishing.slot_planner import XLSX_MEDIA_TYPE, read_bounded_upload_bytes

router = APIRouter()


async def _extract_sheet_request_inputs(request: Request) -> tuple[bytes | None, str, str]:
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
            uploaded_bytes = await read_bounded_upload_bytes(file_item)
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

    return uploaded_bytes, uploaded_filename, google_sheet_url


@router.get("/sheets/template")
async def download_sheet_template(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    xlsx_bytes = await build_customer_sheet_template_xlsx(session, current_user=current_user)
    return Response(
        content=xlsx_bytes,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": 'attachment; filename="shopee_video_publish_template.xlsx"'},
    )


@router.post("/sheets/preview", response_model=SheetPreviewResponse)
async def preview_sheet_import(
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> SheetPreviewResponse:
    uploaded_bytes, uploaded_filename, google_sheet_url = await _extract_sheet_request_inputs(request)
    return await preview_customer_sheet_import(
        session,
        current_user=current_user,
        uploaded_bytes=uploaded_bytes,
        uploaded_filename=uploaded_filename,
        google_sheet_url=google_sheet_url,
        custom_transport=getattr(request.app.state, "sheets_http_transport", None),
    )


@router.post("/sheets/import", response_model=SheetImportResponse)
async def import_sheet_jobs(
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> SheetImportResponse:
    uploaded_bytes, uploaded_filename, google_sheet_url = await _extract_sheet_request_inputs(request)
    return await import_customer_sheet_jobs(
        session,
        current_user=current_user,
        uploaded_bytes=uploaded_bytes,
        uploaded_filename=uploaded_filename,
        google_sheet_url=google_sheet_url,
        custom_transport=getattr(request.app.state, "sheets_http_transport", None),
    )


@router.post("/sheets/export")
async def export_sheet_jobs(
    payload: SheetExportRequest | None = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    xlsx_bytes = await export_customer_sheet_jobs_xlsx(
        session,
        current_user=current_user,
        payload=payload,
    )
    return Response(
        content=xlsx_bytes,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": 'attachment; filename="shopee_video_publish_export.xlsx"'},
    )
