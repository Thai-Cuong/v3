"""Excel (.xlsx), CSV, and SSRF-protected Google Sheets importer/exporter for Shopee Video publishing."""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal

import httpx
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from app.core.quota import VN_TZ, vn_date_of, vn_today
from app.core.ssrf import SSRFBlockedError, async_validate_public_url, safe_http_request, validate_public_url
from app.services.caption_builder import MAX_SHOPEE_CAPTION_LENGTH, build_publish_caption

MAX_SHEET_IMPORT_ROWS = 2000
MAX_GOOGLE_SHEETS_BYTES = 5 * 1024 * 1024

GOOGLE_SHEETS_HOST = "docs.google.com"
GOOGLE_SHEETS_PATH_PREFIX = "/spreadsheets/"
GOOGLE_SHEETS_REDIRECT_HOSTS: set[str] = {"docs.google.com"}
GOOGLE_SHEETS_REDIRECT_SUFFIXES: set[str] = {"googleusercontent.com"}

TEMPLATE_HEADERS: tuple[str, ...] = (
    "tai_khoan",
    "nguon_video",
    "san_pham_shopee",
    "caption",
    "preset_mix",
    "thoi_gian_dang",
    "ghi_chu_key",
)

SHEET_COLUMN_ALIASES: dict[str, str] = {
    "tai_khoan": "tai_khoan",
    "taikhoan": "tai_khoan",
    "account": "tai_khoan",
    "account_name": "tai_khoan",
    "kenh": "tai_khoan",
    "shop": "tai_khoan",
    "nguon_video": "nguon_video",
    "video": "nguon_video",
    "video_id": "nguon_video",
    "local_asset_id": "nguon_video",
    "link_video": "nguon_video",
    "duong_dan_video": "nguon_video",
    "san_pham_shopee": "san_pham_shopee",
    "san_pham": "san_pham_shopee",
    "shopee_product": "san_pham_shopee",
    "link_san_pham": "san_pham_shopee",
    "shopee_item_id": "san_pham_shopee",
    "item_id": "san_pham_shopee",
    "caption": "caption",
    "mo_ta": "caption",
    "noi_dung": "caption",
    "tieu_de": "caption",
    "preset_mix": "preset_mix",
    "preset": "preset_mix",
    "mix": "preset_mix",
    "thoi_gian_dang": "thoi_gian_dang",
    "lich_dang": "thoi_gian_dang",
    "gio_dang": "thoi_gian_dang",
    "scheduled_at": "thoi_gian_dang",
    "time": "thoi_gian_dang",
    "ghi_chu_key": "ghi_chu_key",
    "ghi_chu": "ghi_chu_key",
    "note": "ghi_chu_key",
    "key": "ghi_chu_key",
}

_RE_GOOGLE_SHEET_ID = re.compile(r"/spreadsheets/d/([a-zA-Z0-9_-]+)")
_RE_GOOGLE_SHEET_GID = re.compile(r"(?:[?&#])gid=(\d+)")
_RE_SHOPEE_ITEM_URL = re.compile(r"-i\.(\d+)\.(\d+)")
_RE_SHOPEE_PROD_PATH = re.compile(r"/product/(\d+)/(\d+)")
_RE_SHOP_ITEM_PAIR = re.compile(r"^(\d+)[:/.,\s]+(\d+)$")
_RE_DIGITS_ONLY = re.compile(r"^\d{6,20}$")
_RE_TIKTOK_VIDEO_URL = re.compile(r"/video/(\d{6,22})")
_RE_RAW_PLACEHOLDER = re.compile(
    r"\{\s*(?:product_title|product_name|video_caption|video_desc|hashtags)\s*\}",
    re.IGNORECASE,
)

_DATETIME_FORMATS: tuple[str, ...] = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%d-%m-%Y %H:%M:%S",
    "%d-%m-%Y %H:%M",
    "%Y-%m-%d",
    "%d/%m/%Y",
)


@dataclass(frozen=True)
class SheetRowIssue:
    row_number: int
    field: str
    severity: Literal["error", "warning"]
    message: str


@dataclass
class ParsedSheetRow:
    row_number: int
    account_name: str
    video_source: str
    video_id: str
    shopee_product: str
    shop_id: str
    item_id: str
    caption: str
    preset_mix: str
    scheduled_raw: str
    scheduled_at: datetime | None
    target_date: date | None
    idempotency_note: str
    is_valid: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class SheetParseReport:
    source_type: Literal["xlsx", "csv", "google_sheets"]
    total_rows: int
    valid_rows: int
    error_rows: int
    warning_rows: int
    rows: list[ParsedSheetRow]
    issues: list[SheetRowIssue]


def _strip_vi_accents(value: str) -> str:
    lowered = value.strip().lower().replace("đ", "d")
    decomposed = unicodedata.normalize("NFD", lowered)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def normalize_sheet_header(header: str) -> str:
    cleaned = _strip_vi_accents(header)
    cleaned = re.sub(r"[\s\-/]+", "_", cleaned).strip("_")
    return SHEET_COLUMN_ALIASES.get(cleaned, cleaned)


def _extract_video_id(source: str) -> str:
    cleaned = source.strip()
    if not cleaned:
        return ""
    if _RE_DIGITS_ONLY.match(cleaned):
        return cleaned
    match = _RE_TIKTOK_VIDEO_URL.search(cleaned)
    if match:
        return match.group(1)
    return cleaned


def _parse_shopee_product_ref(raw: str) -> tuple[str, str, str | None]:
    """Parse `shop_id:item_id`, Shopee URL, or digits-only `item_id` (all returned as str)."""
    cleaned = raw.strip()
    if not cleaned:
        return "", "", None

    pair = _RE_SHOP_ITEM_PAIR.match(cleaned)
    if pair:
        return pair.group(1), pair.group(2), None

    url_match = _RE_SHOPEE_ITEM_URL.search(cleaned)
    if url_match:
        return url_match.group(1), url_match.group(2), None

    prod_match = _RE_SHOPEE_PROD_PATH.search(cleaned)
    if prod_match:
        return prod_match.group(1), prod_match.group(2), None

    if _RE_DIGITS_ONLY.match(cleaned):
        return "", cleaned, None

    return "", "", "Định dạng sản phẩm Shopee không hợp lệ (dùng shop_id:item_id, item_id, hoặc link Shopee -i.shop.item)."


def _parse_scheduled_datetime(raw: str) -> tuple[datetime | None, date | None, str | None]:
    cleaned = raw.strip()
    if not cleaned or cleaned.upper() in {"NGAY", "NOW", "IMMEDIATE"}:
        return None, vn_today(), None

    # ISO-8601 attempt first
    try:
        iso_candidate = cleaned[:-1] + "+00:00" if cleaned.endswith("Z") else cleaned
        parsed_iso = datetime.fromisoformat(iso_candidate)
        if parsed_iso.tzinfo is None:
            parsed_iso = parsed_iso.replace(tzinfo=VN_TZ)
        return parsed_iso, vn_date_of(parsed_iso), None
    except ValueError:
        pass

    for fmt in _DATETIME_FORMATS:
        try:
            dt_val = datetime.strptime(cleaned, fmt).replace(tzinfo=VN_TZ)
            return dt_val, vn_date_of(dt_val), None
        except ValueError:
            continue

    return None, None, f"Thời gian đăng '{cleaned}' không đúng định dạng (dùng YYYY-MM-DD HH:MM, DD/MM/YYYY HH:MM hoặc NGAY)."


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


_FORMULA_INJECTION_PREFIXES: tuple[str, ...] = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_excel_cell_value(val: str) -> str:
    """Neutralize Excel formula injection / malformed formula strings by prefixing `'`."""
    if val and val[0] in _FORMULA_INJECTION_PREFIXES:
        return "'" + val
    return val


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


def _cell_to_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(val, date):
        return val.strftime("%Y-%m-%d")
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val).strip()


def _parse_tabular_records(
    records: list[list[str]],
    *,
    source_type: Literal["xlsx", "csv", "google_sheets"],
    known_accounts: set[str] | None = None,
    known_presets: set[str] | None = None,
    default_caption_template: str | None = None,
    default_hashtags: str | None = None,
) -> SheetParseReport:
    if not records:
        return SheetParseReport(
            source_type=source_type,
            total_rows=0,
            valid_rows=0,
            error_rows=0,
            warning_rows=0,
            rows=[],
            issues=[],
        )

    header_row = [normalize_sheet_header(cell) for cell in records[0]]
    col_index: dict[str, int] = {}
    for idx, name in enumerate(header_row):
        if name and name not in col_index:
            col_index[name] = idx

    data_rows = records[1:]
    if len(data_rows) > MAX_SHEET_IMPORT_ROWS:
        raise ValueError(f"Tệp nhập vượt quá giới hạn tối đa {MAX_SHEET_IMPORT_ROWS} dòng dữ liệu.")

    norm_accounts = {a.strip().lower() for a in (known_accounts or set()) if a.strip()}
    norm_presets = {p.strip().lower() for p in (known_presets or set()) if p.strip()}
    norm_presets.add("khong_mix")

    parsed_rows: list[ParsedSheetRow] = []
    all_issues: list[SheetRowIssue] = []

    def _get(cells: list[str], key: str) -> str:
        pos = col_index.get(key)
        if pos is None or pos >= len(cells):
            return ""
        return cells[pos].strip()

    for row_num, raw_cells in enumerate(data_rows, start=2):
        if not any(cell.strip() for cell in raw_cells):
            continue

        row_errors: list[str] = []
        row_warnings: list[str] = []

        account_name = _get(raw_cells, "tai_khoan")
        video_source = _get(raw_cells, "nguon_video")
        shopee_product = _get(raw_cells, "san_pham_shopee")
        raw_caption = _get(raw_cells, "caption")
        preset_mix = _get(raw_cells, "preset_mix") or "KHONG_MIX"
        scheduled_raw = _get(raw_cells, "thoi_gian_dang")
        idempotency_note = _get(raw_cells, "ghi_chu_key")

        if not account_name:
            msg = "Thiếu tên tài khoản Shopee (cột tai_khoan)."
            row_errors.append(msg)
            all_issues.append(SheetRowIssue(row_num, "tai_khoan", "error", msg))
        elif known_accounts is not None and account_name.lower() not in norm_accounts:
            msg = f"Không tìm thấy tài khoản Shopee '{account_name}' trong danh sách."
            row_errors.append(msg)
            all_issues.append(SheetRowIssue(row_num, "tai_khoan", "error", msg))

        video_id = _extract_video_id(video_source)
        if not video_source:
            msg = "Thiếu nguồn video (cột nguon_video)."
            row_errors.append(msg)
            all_issues.append(SheetRowIssue(row_num, "nguon_video", "error", msg))

        shop_id, item_id, prod_err = _parse_shopee_product_ref(shopee_product)
        if prod_err:
            row_errors.append(prod_err)
            all_issues.append(SheetRowIssue(row_num, "san_pham_shopee", "error", prod_err))
        elif not shopee_product:
            w_msg = "Chưa gắn sản phẩm Shopee (video sẽ đăng không kèm giỏ hàng nếu tài khoản cho phép)."
            row_warnings.append(w_msg)
            all_issues.append(SheetRowIssue(row_num, "san_pham_shopee", "warning", w_msg))

        if known_presets is not None and preset_mix.lower() not in norm_presets:
            msg = f"Mẫu Mix '{preset_mix}' không tồn tại."
            row_errors.append(msg)
            all_issues.append(SheetRowIssue(row_num, "preset_mix", "error", msg))

        scheduled_at, target_date, sched_err = _parse_scheduled_datetime(scheduled_raw)
        if sched_err:
            row_errors.append(sched_err)
            all_issues.append(SheetRowIssue(row_num, "thoi_gian_dang", "error", sched_err))

        if raw_caption:
            if len(raw_caption) > MAX_SHOPEE_CAPTION_LENGTH:
                w_msg = f"Caption vượt quá {MAX_SHOPEE_CAPTION_LENGTH} ký tự và sẽ được cắt an toàn tự động."
                row_warnings.append(w_msg)
                all_issues.append(SheetRowIssue(row_num, "caption", "warning", w_msg))
            if _RE_RAW_PLACEHOLDER.search(raw_caption):
                w_msg = "Caption chứa biến mẫu chưa thay thế và sẽ được chuẩn hóa tự động."
                row_warnings.append(w_msg)
                all_issues.append(SheetRowIssue(row_num, "caption", "warning", w_msg))
            clean_caption = build_publish_caption(
                raw_caption,
                product_title="",
                video_caption=raw_caption,
                hashtags=default_hashtags or "",
            )
        else:
            clean_caption = build_publish_caption(
                default_caption_template,
                product_title="",
                video_caption="",
                hashtags=default_hashtags or "",
            )
            w_msg = "Caption trống, sẽ áp dụng mẫu mặc định của cài đặt."
            row_warnings.append(w_msg)
            all_issues.append(SheetRowIssue(row_num, "caption", "warning", w_msg))

        parsed_rows.append(
            ParsedSheetRow(
                row_number=row_num,
                account_name=account_name,
                video_source=video_source,
                video_id=video_id,
                shopee_product=shopee_product,
                shop_id=shop_id,
                item_id=item_id,
                caption=clean_caption,
                preset_mix=preset_mix,
                scheduled_raw=scheduled_raw,
                scheduled_at=scheduled_at,
                target_date=target_date,
                idempotency_note=idempotency_note,
                is_valid=len(row_errors) == 0,
                errors=row_errors,
                warnings=row_warnings,
            )
        )

    valid_count = sum(1 for r in parsed_rows if r.is_valid)
    error_count = sum(1 for r in parsed_rows if not r.is_valid)
    warning_count = sum(1 for r in parsed_rows if r.warnings)
    return SheetParseReport(
        source_type=source_type,
        total_rows=len(parsed_rows),
        valid_rows=valid_count,
        error_rows=error_count,
        warning_rows=warning_count,
        rows=parsed_rows,
        issues=all_issues,
    )


def parse_xlsx_bytes(
    data: bytes,
    *,
    known_accounts: set[str] | None = None,
    known_presets: set[str] | None = None,
    default_caption_template: str | None = None,
    default_hashtags: str | None = None,
) -> SheetParseReport:
    """Parse an `.xlsx` workbook bytes payload and validate each schedule row."""
    import xml.etree.ElementTree as ET
    import zipfile
    import zlib

    from openpyxl.utils.exceptions import InvalidFileException

    max_uncompressed = 50 * 1024 * 1024
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            total_uncompressed = 0
            for info in zf.infolist():
                if info.file_size > max_uncompressed:
                    raise ValueError("Tệp Excel giải nén vượt quá giới hạn an toàn 50 MB.")
                # Stream actual decompressed bytes so spoofed ZIP central directory headers cannot bypass the 50 MB cap
                with zf.open(info, "r") as member:
                    while True:
                        chunk = member.read(65536)
                        if not chunk:
                            break
                        total_uncompressed += len(chunk)
                        if total_uncompressed > max_uncompressed:
                            raise ValueError("Tệp Excel giải nén vượt quá giới hạn an toàn 50 MB.")
    except (zipfile.BadZipFile, zlib.error, RuntimeError, OSError) as exc:
        raise ValueError("Tệp Excel (.xlsx) không hợp lệ hoặc bị hỏng.") from exc

    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (zipfile.BadZipFile, InvalidFileException, ET.ParseError, KeyError, zlib.error, OSError) as exc:
        raise ValueError("Tệp Excel (.xlsx) không hợp lệ hoặc bị hỏng.") from exc
    try:
        sheet = wb["LichDangVideo"] if "LichDangVideo" in wb.sheetnames else wb.active
        assert sheet is not None
        records: list[list[str]] = []
        for idx, row in enumerate(sheet.iter_rows(values_only=True)):
            if idx > MAX_SHEET_IMPORT_ROWS + 1:
                raise ValueError(f"Tệp Excel vượt quá giới hạn tối đa {MAX_SHEET_IMPORT_ROWS} dòng dữ liệu.")
            records.append([_cell_to_str(cell) for cell in row])
    except (ET.ParseError, KeyError, zlib.error, OSError, InvalidFileException) as exc:
        raise ValueError("Tệp Excel (.xlsx) bị lỗi cấu trúc XML hoặc không đọc được.") from exc
    finally:
        wb.close()

    return _parse_tabular_records(
        records,
        source_type="xlsx",
        known_accounts=known_accounts,
        known_presets=known_presets,
        default_caption_template=default_caption_template,
        default_hashtags=default_hashtags,
    )


def parse_csv_bytes(
    data: bytes,
    *,
    source_type: Literal["csv", "google_sheets"] = "csv",
    known_accounts: set[str] | None = None,
    known_presets: set[str] | None = None,
    default_caption_template: str | None = None,
    default_hashtags: str | None = None,
) -> SheetParseReport:
    """Parse UTF-8 (with optional BOM) CSV bytes and validate each schedule row."""
    decoded = data.decode("utf-8-sig", errors="replace")
    reader = csv.reader(io.StringIO(decoded))
    records: list[list[str]] = []
    for idx, row in enumerate(reader):
        if idx > MAX_SHEET_IMPORT_ROWS + 1:
            raise ValueError(f"Tệp CSV vượt quá giới hạn tối đa {MAX_SHEET_IMPORT_ROWS} dòng dữ liệu.")
        records.append([cell.strip() for cell in row])

    return _parse_tabular_records(
        records,
        source_type=source_type,
        known_accounts=known_accounts,
        known_presets=known_presets,
        default_caption_template=default_caption_template,
        default_hashtags=default_hashtags,
    )


def parse_sheet_bytes(
    data: bytes,
    filename: str,
    *,
    known_accounts: set[str] | None = None,
    known_presets: set[str] | None = None,
    default_caption_template: str | None = None,
    default_hashtags: str | None = None,
) -> SheetParseReport:
    """Dispatch `.xlsx` or `.csv` parsing based on file extension."""
    lower = filename.strip().lower()
    if lower.endswith(".xlsx"):
        return parse_xlsx_bytes(
            data,
            known_accounts=known_accounts,
            known_presets=known_presets,
            default_caption_template=default_caption_template,
            default_hashtags=default_hashtags,
        )
    if lower.endswith(".csv"):
        return parse_csv_bytes(
            data,
            source_type="csv",
            known_accounts=known_accounts,
            known_presets=known_presets,
            default_caption_template=default_caption_template,
            default_hashtags=default_hashtags,
        )
    raise ValueError("Chỉ hỗ trợ định dạng tệp .xlsx hoặc .csv.")


def build_google_sheets_csv_url(sheet_url: str) -> str:
    """Strictly validate a Google Sheets URL via SSRF guard and normalize to CSV export URL."""
    validated = validate_public_url(
        sheet_url,
        require_https=True,
        allowed_hosts={GOOGLE_SHEETS_HOST},
        allowed_path_prefix=GOOGLE_SHEETS_PATH_PREFIX,
    )
    match = _RE_GOOGLE_SHEET_ID.search(validated)
    if not match:
        raise SSRFBlockedError(
            "URL Google Sheets không đúng cấu trúc https://docs.google.com/spreadsheets/d/<ID>/...",
            reason="invalid_google_sheet_url",
            url=validated,
        )
    sheet_id = match.group(1)
    gid_match = _RE_GOOGLE_SHEET_GID.search(validated)
    gid = gid_match.group(1) if gid_match else "0"
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={gid}"


async def fetch_google_sheets_csv(
    sheet_url: str,
    *,
    timeout_sec: float = 15.0,
    max_bytes: int = MAX_GOOGLE_SHEETS_BYTES,
    transport: httpx.AsyncBaseTransport | None = None,
) -> bytes:
    """Fetch CSV bytes from Google Sheets enforcing HTTPS, host allowlist, post-DNS, and redirect SSRF guards."""
    validated = await async_validate_public_url(
        sheet_url,
        require_https=True,
        allowed_hosts={GOOGLE_SHEETS_HOST},
        allowed_path_prefix=GOOGLE_SHEETS_PATH_PREFIX,
    )
    match = _RE_GOOGLE_SHEET_ID.search(validated)
    if not match:
        raise SSRFBlockedError(
            "URL Google Sheets không đúng cấu trúc https://docs.google.com/spreadsheets/d/<ID>/...",
            reason="invalid_google_sheet_url",
            url=validated,
        )
    sheet_id = match.group(1)
    gid_match = _RE_GOOGLE_SHEET_GID.search(validated)
    gid = gid_match.group(1) if gid_match else "0"
    export_url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={gid}"

    resp = await safe_http_request(
        "GET",
        export_url,
        require_https=True,
        allowed_hosts={GOOGLE_SHEETS_HOST},
        allowed_path_prefix=GOOGLE_SHEETS_PATH_PREFIX,
        redirect_allowed_hosts=GOOGLE_SHEETS_REDIRECT_HOSTS,
        redirect_allowed_host_suffixes=GOOGLE_SHEETS_REDIRECT_SUFFIXES,
        max_redirects=5,
        timeout_sec=timeout_sec,
        max_bytes=max_bytes,
        headers={"Accept": "text/csv,text/plain;q=0.9,*/*;q=0.1"},
        transport=transport,
    )
    if resp.status_code >= 400:
        raise ValueError(f"Không thể tải Google Sheets (HTTP {resp.status_code}). Hãy bật quyền 'Bất kỳ ai có đường liên kết đều xem được'.")
    raw = resp.content
    if len(raw) > max_bytes:
        raise ValueError(f"Dữ liệu Google Sheets vượt quá giới hạn tối đa {max_bytes // (1024 * 1024)} MB.")
    return raw


async def import_google_sheets_preview(
    sheet_url: str,
    *,
    known_accounts: set[str] | None = None,
    known_presets: set[str] | None = None,
    default_caption_template: str | None = None,
    default_hashtags: str | None = None,
    timeout_sec: float = 15.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> SheetParseReport:
    """Fetch and parse a Google Sheets CSV document with full SSRF protection."""
    csv_bytes = await fetch_google_sheets_csv(
        sheet_url,
        timeout_sec=timeout_sec,
        transport=transport,
    )
    return parse_csv_bytes(
        csv_bytes,
        source_type="google_sheets",
        known_accounts=known_accounts,
        known_presets=known_presets,
        default_caption_template=default_caption_template,
        default_hashtags=default_hashtags,
    )
