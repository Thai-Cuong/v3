"""Excel (.xlsx) template generator and schedule exporter with formula-injection protection."""

from __future__ import annotations

import io
from collections.abc import Sequence
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

TEMPLATE_HEADERS: tuple[str, ...] = (
    "tai_khoan",
    "nguon_video",
    "san_pham_shopee",
    "caption",
    "preset_mix",
    "thoi_gian_dang",
    "ghi_chu_key",
)

_FORMULA_INJECTION_PREFIXES: tuple[str, ...] = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_excel_cell_value(val: str) -> str:
    """Neutralize Excel formula injection / malformed formula strings by prefixing `'`."""
    if val and val[0] in _FORMULA_INJECTION_PREFIXES:
        return "'" + val
    return val


def generate_sheet_template_xlsx(
    account_names: Sequence[str] | None = None,
    preset_names: Sequence[str] | None = None,
) -> bytes:
    """Generate a standard multi-sheet `.xlsx` template with account/preset dropdown validations."""
    wb = Workbook()
    main_ws = wb.active
    assert main_ws is not None
    main_ws.title = "LichDangVideo"
    guide_ws = wb.create_sheet(title="HuongDan_DanhMuc")

    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(fill_type="solid", start_color="EE4D2D", end_color="EE4D2D")

    col_widths = (24, 30, 28, 44, 28, 22, 20)
    for idx, (hdr, width) in enumerate(zip(TEMPLATE_HEADERS, col_widths, strict=True), start=1):
        cell = main_ws.cell(row=1, column=idx, value=hdr)
        cell.font = header_font
        cell.fill = header_fill
        main_ws.column_dimensions[get_column_letter(idx)].width = width

    accounts = [a.strip() for a in (account_names or []) if a and a.strip()]
    presets = [p.strip() for p in (preset_names or []) if p and p.strip()]

    guide_ws.cell(row=1, column=1, value="Danh sách tài khoản Shopee của bạn").font = Font(bold=True)
    guide_ws.cell(row=1, column=2, value="Danh sách Preset Mix").font = Font(bold=True)
    guide_ws.cell(row=2, column=2, value="KHONG_MIX")
    guide_ws.column_dimensions["A"].width = 30
    guide_ws.column_dimensions["B"].width = 34

    for idx, acc_name in enumerate(accounts, start=2):
        guide_ws.cell(row=idx, column=1, value=acc_name)
    for idx, preset_name in enumerate(presets, start=3):
        guide_ws.cell(row=idx, column=2, value=preset_name)

    if accounts:
        dv_acc = DataValidation(
            type="list",
            formula1=f"=HuongDan_DanhMuc!$A$2:$A${len(accounts) + 1}",
            allow_blank=True,
        )
        main_ws.add_data_validation(dv_acc)
        dv_acc.add("A2:A500")

    dv_preset = DataValidation(
        type="list",
        formula1=f"=HuongDan_DanhMuc!$B$2:$B${len(presets) + 2}",
        allow_blank=True,
    )
    main_ws.add_data_validation(dv_preset)
    dv_preset.add("E2:E500")

    sample_account = accounts[0] if accounts else "Ten_Tai_Khoan_Shopee"
    sample_row = (
        sample_account,
        "7439012345678901234",
        "123456789:9876543210",
        "Review sản phẩm hot hôm nay #shopeevideo #xuhuong",
        "KHONG_MIX",
        "NGAY",
        "sample-key-01",
    )
    for idx, val in enumerate(sample_row, start=1):
        cell = main_ws.cell(row=2, column=idx, value=str(val))
        cell.number_format = "@"

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def export_jobs_to_xlsx(rows: Sequence[dict[str, Any]]) -> bytes:
    """Export publishing schedule rows to `.xlsx` keeping all 64-bit IDs as text strings."""
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "LichDangVideo"

    export_headers = (
        "tai_khoan",
        "nguon_video",
        "san_pham_shopee",
        "caption",
        "preset_mix",
        "thoi_gian_dang",
        "trang_thai",
        "post_id",
        "ghi_chu_key",
    )
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(fill_type="solid", start_color="1E293B", end_color="1E293B")
    for idx, hdr in enumerate(export_headers, start=1):
        c = ws.cell(row=1, column=idx, value=hdr)
        c.font = header_font
        c.fill = header_fill
        ws.column_dimensions[get_column_letter(idx)].width = 24

    for r_idx, row in enumerate(rows, start=2):
        values = (
            str(row.get("account_name", row.get("tai_khoan", "")) or ""),
            str(row.get("video_id", row.get("nguon_video", "")) or ""),
            str(row.get("shopee_product", row.get("san_pham_shopee", "")) or ""),
            str(row.get("caption", "") or ""),
            str(row.get("preset_mix", "KHONG_MIX") or "KHONG_MIX"),
            str(row.get("scheduled_at", row.get("thoi_gian_dang", "")) or ""),
            str(row.get("status", row.get("trang_thai", "")) or ""),
            str(row.get("post_id", row.get("published_post_id", "")) or ""),
            str(row.get("idempotency_key", row.get("ghi_chu_key", "")) or ""),
        )
        for c_idx, val in enumerate(values, start=1):
            safe_val = _sanitize_excel_cell_value(val)
            cell = ws.cell(row=r_idx, column=c_idx)
            cell.number_format = "@"
            cell.value = safe_val
            cell.data_type = "s"

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
