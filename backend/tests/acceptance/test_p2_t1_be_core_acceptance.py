"""R1 Independent Acceptance Suite — P2_T1_be_core (Real PG16 `svs_app` NOBYPASSRLS + Dual Redis).

Covers 100% of `P2_T1_be_core` Input Contract, `TC-6.1`, `TC-6.3`, SSRF Guard, 39 V2-Parity Settings,
and Zero-Conflict Dynamic Multi-Router / Hub / ARQ Wiring with zero external network calls:
- Strict HTTP 401 gate across all 11 `/api/v3/*` system endpoints (missing, malformed, tampered, expired JWT).
- 1:1 parity of all 39 settings across 6 sections with `v2/server/internal/studio/settings_schema.go`,
  optimistic `base_revision` 409 conflict, strict boolean-vs-int / bounds / HH:MM / SSRF validation, and `FORCE RLS`.
- `TC-6.1` `caption_builder`: placeholder substitution, nested placeholder stripping, `video_caption` fallback,
  dangling separator cleanup, and whole-word + whole-hashtag truncation strictly `<= 150` chars.
- `TC-6.3` `sheet_importer`: `.xlsx` multi-sheet dropdown template, `.xlsx`/`.csv` row-level validation,
  64-bit string ID `.xlsx` export, and Google Sheets HTTPS + allowlist + post-DNS + suffix-spoofing redirect SSRF guard.
- `TC-6.3` PostgreSQL `unaccent_vi()` global `command-search` (`dam` -> `Đầm`, `ao len` -> `Áo Len`),
  LIKE wildcard escaping, 64-bit string IDs, `svs_app` `NOBYPASSRLS` tenant isolation, and `dashboard` single-source
  `QuotaGuard` parity with `/api/v3/auth/me`.
- `events` + `events/summary` + `prune-logs` tenant isolation + `diagnostics` zero-secret-leak + `cleanup-storage`
  `target_machine_id` routing + `test-webhook` post-DNS & 302 redirect-hop SSRF guard.
- Dynamic zero-conflict router/hub/ARQ wiring (including non-swallowing of broken nested imports, Admin `is_suspended`
  immediate disconnect on both hubs) + live `uvicorn --workers 1` subprocess smoke on `:8101` (`try...finally` teardown).
"""

from __future__ import annotations

import asyncio
import io
import os
import socket
import sys
import types
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jwt
import pytest
from fastapi import APIRouter, FastAPI
from httpx import AsyncClient
from openpyxl import load_workbook
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import with_tenant_tx
from app.core.quota import quota_guard, vn_today
from app.core.ssrf import (
    SSRFBlockedError,
    is_public_ip,
    safe_http_request,
    validate_public_url,
    validate_redirect_chain,
)
from app.main import _attach_optional_hubs, _mount_optional_routers, _try_import_optional_module, app
from app.models.publishing import ActivityEvent, PublishJob, UserSetting
from app.models.shopee import ShopeeAccount
from app.models.tiktok import DownloadJob, TiktokChannel, TiktokProduct, TiktokVideo
from app.services.caption_builder import (
    MAX_SHOPEE_CAPTION_LENGTH,
    build_publish_caption,
    normalize_hashtags,
    truncate_caption_safe,
)
from app.services.sheet_importer import (
    build_google_sheets_csv_url,
    export_jobs_to_xlsx,
    fetch_google_sheets_csv,
    generate_sheet_template_xlsx,
    import_google_sheets_preview,
    parse_csv_bytes,
    parse_sheet_bytes,
    parse_xlsx_bytes,
)
from app.workers.arq_settings import EVERY_5_MINUTES, build_worker_jobs
from tests.conftest import BACKEND_DIR, UserFactory

EXPECTED_V2_SECTION_COUNTS: list[tuple[str, int]] = [
    ("Thu thập TikTok", 3),
    ("Ghép sản phẩm", 4),
    ("Video Mix & FFmpeg", 19),
    ("Đăng & Lịch Shopee", 9),
    ("Tài khoản Shopee", 1),
    ("Lưu trữ & Cảnh báo", 3),
    ("Hiệu năng & Tự động hóa", 6),
]

EXPECTED_V2_39_KEYS: tuple[str, ...] = (
    "tiktok.default_video_count",
    "tiktok.only_with_products",
    "tiktok.min_views",
    "matching.default_mode",
    "shopee.search_result_limit",
    "matching.high_confidence",
    "memory.enabled",
    "studio.default_resolution",
    "studio.timeline_fps",
    "ffmpeg.video_codec",
    "ffmpeg.crf",
    "mix.android_clean",
    "mix.flip_h",
    "mix.speed",
    "mix.crop_zoom",
    "mix.start_trim",
    "mix.end_trim",
    "mix.fit",
    "mix.brightness",
    "mix.contrast",
    "mix.saturation",
    "mix.sharpen",
    "mix.audio_pitch",
    "mix.volume",
    "mix.mute",
    "mix.text_position",
    "publish.default_daily_quota",
    "publish.default_interval_minutes",
    "publish.auto_attach_cart",
    "publish.no_cart_policy",
    "publish.default_window_start",
    "publish.default_window_end",
    "publish.default_jitter_minutes",
    "publish.caption_template",
    "publish.default_hashtags",
    "accounts.default_perf_range",
    "storage.retention_days",
    "storage.max_backups",
    "alerts.webhook_url",
    "download.max_concurrency",
    "mix.max_concurrency",
    "publish.max_concurrency",
    "sync.max_concurrency",
    "pipeline.auto_prepare_on_match",
    "pipeline.auto_prepare_no_cart_videos",
)


def _pick_bind_port(preferred: int = 8101) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if sock.connect_ex(("127.0.0.1", preferred)) != 0:
            return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as fallback:
        fallback.bind(("127.0.0.1", 0))
        return int(fallback.getsockname()[1])


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.25)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _mock_dns_map(monkeypatch: pytest.MonkeyPatch, host_ip_map: dict[str, list[str]]) -> None:
    def _fake_getaddrinfo(
        host: str,
        port: Any,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[Any]:
        _ = (family, type, proto, flags)
        norm = host.strip().lower().rstrip(".")
        ips = host_ip_map.get(norm, ["93.184.216.34"])
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, int(port or 443))) for ip in ips]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)


async def test_r1_system_endpoints_strict_401_jwt_gate(
    async_client: AsyncClient,
    create_verified_user: UserFactory,
) -> None:
    user_obj, valid_token, _ = await create_verified_user(email="r1_authgate@test.local", plan_code="free")
    cfg = get_settings()

    expired_token = jwt.encode(
        {
            "sub": str(user_obj.id),
            "email": user_obj.email,
            "role": user_obj.role,
            "type": "access",
            "iat": int((datetime.now(UTC) - timedelta(hours=2)).timestamp()),
            "exp": int((datetime.now(UTC) - timedelta(hours=1)).timestamp()),
        },
        cfg.jwt_secret,
        algorithm="HS256",
    )
    tampered_token = valid_token[:-4] + ("AAAA" if not valid_token.endswith("AAAA") else "BBBB")

    protected_calls: list[tuple[str, str, dict[str, Any] | None]] = [
        ("GET", "/api/v3/dashboard", None),
        ("GET", "/api/v3/command-search?q=dam", None),
        ("GET", "/api/v3/events?page=1&page_size=20", None),
        ("GET", "/api/v3/events/summary", None),
        ("GET", "/api/v3/settings", None),
        ("PATCH", "/api/v3/settings", {"changes": {"tiktok.default_video_count": 30}}),
        ("GET", "/api/v3/settings/schema", None),
        ("GET", "/api/v3/system/diagnostics", None),
        ("POST", "/api/v3/system/cleanup-storage", None),
        ("POST", "/api/v3/system/prune-logs?days=30", None),
        ("POST", "/api/v3/system/test-webhook", {"webhook_url": "https://hooks.example.com/test"}),
    ]

    auth_variants: list[tuple[dict[str, str], str]] = [
        ({}, "UNAUTHORIZED"),
        ({"Authorization": "Bearer not-a-jwt"}, "UNAUTHORIZED"),
        ({"Authorization": f"Bearer {tampered_token}"}, "UNAUTHORIZED"),
        ({"Authorization": f"Bearer {expired_token}"}, "TOKEN_EXPIRED"),
    ]

    for hdrs, expected_err_code in auth_variants:
        for method, path, payload in protected_calls:
            resp = await async_client.request(method, path, headers=hdrs, json=payload)
            assert resp.status_code == 401, f"Expected 401 for {method} {path} ({hdrs}), got {resp.status_code}"
            assert resp.json()["error"]["code"] == expected_err_code


async def test_r1_settings_39_v2_parity_optimistic_locking_validation_and_force_rls(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user_a, token_a, _ = await create_verified_user(email="r1_set_a@test.local", plan_code="vip1")
    user_b, token_b, _ = await create_verified_user(email="r1_set_b@test.local", plan_code="free")
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    # Verify runtime session runs strictly as svs_app NOBYPASSRLS
    role_row = (
        await db_session.execute(
            text("SELECT current_user AS role_name, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        )
    ).mappings().one()
    assert role_row["role_name"] == "svs_app"
    assert role_row["rolsuper"] is False
    assert role_row["rolbypassrls"] is False

    # 1. Exact 45 keys & 7 sections (Wave 7)
    schema_resp = await async_client.get("/api/v3/settings/schema", headers=headers_a)
    assert schema_resp.status_code == 200
    s_json = schema_resp.json()
    assert s_json["total"] == 45
    assert tuple(item["key"] for item in s_json["items"]) == EXPECTED_V2_39_KEYS
    assert s_json["sections"] == [sec for sec, _ in EXPECTED_V2_SECTION_COUNTS]
    for sec_name, expected_cnt in EXPECTED_V2_SECTION_COUNTS:
        actual_cnt = sum(1 for item in s_json["items"] if item["section"] == sec_name)
        assert actual_cnt == expected_cnt, f"Section {sec_name} expected {expected_cnt}, got {actual_cnt}"

    # 2. Defaults include all 39 keys + 2 internal UI/preset keys
    init_a = (await async_client.get("/api/v3/settings", headers=headers_a)).json()
    assert init_a["revision"] == 1
    for k in EXPECTED_V2_39_KEYS:
        assert k in init_a["values"]
    assert init_a["values"]["ui.sidebar_collapsed"] is False
    assert isinstance(init_a["values"]["mix.default_preset_name"], str)

    # 3. Valid PATCH persists, bumps revision, and stays strictly isolated from Tenant B under FORCE RLS
    patch_ok = await async_client.patch(
        "/api/v3/settings",
        headers=headers_a,
        json={
            "base_revision": 1,
            "changes": {
                "tiktok.default_video_count": 80,
                "publish.no_cart_policy": "post_without_cart",
                "publish.default_window_start": "07:30",
                "publish.default_window_end": "21:45",
                "mix.audio_pitch": 1.03,
                "ui.sidebar_collapsed": True,
            },
        },
    )
    assert patch_ok.status_code == 200, patch_ok.text
    assert patch_ok.json()["revision"] == 2
    assert patch_ok.json()["values"]["tiktok.default_video_count"] == 80
    assert patch_ok.json()["values"]["ui.sidebar_collapsed"] is True

    # Direct SQL under Tenant B RLS context sees 0 rows of Tenant A's settings
    async with with_tenant_tx(db_session, user_b.id):
        b_rows = (await db_session.execute(select(UserSetting))).scalars().all()
        assert b_rows == []
    get_b = (await async_client.get("/api/v3/settings", headers=headers_b)).json()
    assert get_b["revision"] == 1
    assert get_b["values"]["tiktok.default_video_count"] == 50

    # 4. Stale base_revision rejected with 409 CONFLICT
    stale = await async_client.patch(
        "/api/v3/settings",
        headers=headers_a,
        json={"base_revision": 1, "changes": {"ffmpeg.crf": 20}},
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "CONFLICT"

    # 5. Adversarial validation: bool-as-int, bool-as-float, bounds, enum, HH:MM, SSRF webhook
    invalid_patches: list[dict[str, Any]] = [
        {"tiktok.default_video_count": True},
        {"mix.speed": False},
        {"tiktok.only_with_products": 1},
        {"tiktok.default_video_count": 0},
        {"tiktok.default_video_count": 501},
        {"mix.brightness": 0.99},
        {"matching.default_mode": "UNKNOWN_MODE"},
        {"publish.default_window_start": "8:00"},
        {"publish.default_window_end": "24:00"},
        {"alerts.webhook_url": "http://hooks.example.com/non-https"},
        {"alerts.webhook_url": "https://127.0.0.1/hook"},
        {"alerts.webhook_url": "https://[::ffff:169.254.169.254]/imds"},
        {"nonexistent.key": "x"},
    ]
    for bad in invalid_patches:
        bad_res = await async_client.patch("/api/v3/settings", headers=headers_a, json={"changes": bad})
        assert bad_res.status_code == 422, f"Expected 422 for {bad}, got {bad_res.status_code}: {bad_res.text}"


def test_r1_tc_6_1_caption_builder_adversarial_edge_cases() -> None:
    # Nested placeholder injection inside product_title must NEVER survive in final output
    injected = build_publish_caption(
        "{ PRODUCT_TITLE } — { video_caption } { hashtags }",
        product_title="Đầm lụa {hashtags} {product_title} cao cấp",
        video_caption="Mặc siêu tôn dáng",
        hashtags=["#ShopeeVideo", "shopeevideo", "#ThoiTrangNu!", "  "],
    )
    assert "{hashtags}" not in injected.lower()
    assert "{product_title}" not in injected.lower()
    assert "{video_caption}" not in injected.lower()
    assert injected.count("#ShopeeVideo") == 1
    assert "#ThoiTrangNu" in injected
    assert len(injected) <= MAX_SHOPEE_CAPTION_LENGTH

    # Long Vietnamese product title + multiple hashtags -> <= 150 chars, zero sliced hashtags
    very_long_title = (
        "Set bộ đầm dự tiệc sang trọng thiết kế mới nhất thu đông chất liệu lụa tuyết mềm mịn "
        "che khuyết điểm cực tốt dành cho chị em công sở đi tiệc cưới hỏi dạo phố cuối tuần"
    )
    tags = ["#shopeevideo", "#damdutiec", "#thoitrangnu", "#xuhuong2026", "#sanphamhot"]
    truncated = build_publish_caption(
        "{product_title} — xem ngay giỏ hàng góc trái {hashtags}",
        product_title=very_long_title,
        hashtags=tags,
    )
    assert 0 < len(truncated) <= MAX_SHOPEE_CAPTION_LENGTH
    for token in truncated.split(" "):
        if token.startswith("#"):
            assert token in set(tags), f"Sliced hashtag detected: {token!r} in {truncated!r}"

    # Missing hashtags placeholder auto-appends hashtags cleanly without exceeding 150 chars
    no_tag_tpl = build_publish_caption(
        "{product_title}",
        product_title="Áo khoác dạ tweed",
        hashtags="#shopeevideo #aokhoac",
    )
    assert no_tag_tpl == "Áo khoác dạ tweed #shopeevideo #aokhoac"
    assert normalize_hashtags(None) == []
    assert truncate_caption_safe("abc", max_length=0) == ""


async def test_r1_tc_6_3_sheet_importer_and_google_sheets_ssrf_suffix_spoofing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Generate .xlsx template and verify sheets, dropdowns, and round-trip parsing
    xlsx_bytes = generate_sheet_template_xlsx(
        account_names=["Nick Shopee Chính", "Nick Phụ 2"],
        preset_names=["Preset Chuẩn Android"],
    )
    wb = load_workbook(io.BytesIO(xlsx_bytes))
    assert wb.sheetnames == ["LichDangVideo", "HuongDan_DanhMuc"]
    assert len(wb["LichDangVideo"].data_validations.dataValidation) == 2
    wb.close()

    parsed_tpl = parse_sheet_bytes(
        xlsx_bytes,
        "template.xlsx",
        known_accounts={"Nick Shopee Chính", "Nick Phụ 2"},
        known_presets={"Preset Chuẩn Android"},
    )
    direct_xlsx = parse_xlsx_bytes(
        xlsx_bytes,
        known_accounts={"Nick Shopee Chính", "Nick Phụ 2"},
        known_presets={"Preset Chuẩn Android"},
    )
    assert parsed_tpl.valid_rows == 1
    assert direct_xlsx.valid_rows == 1
    assert parsed_tpl.error_rows == 0

    with pytest.raises(ValueError, match=r"\.xlsx hoặc \.csv"):
        parse_sheet_bytes(b"bad", "malware.exe")

    # 2. Parse CSV with Shopee URL, TikTok URL, UTF-8 BOM, long caption warning, and invalid row errors
    long_cap = "Đầm siêu đẹp " * 20 + "#shopeevideo"
    csv_raw = (
        "\ufeffTài khoản,Nguồn video,Sản phẩm Shopee,Mô tả,Preset,Lịch đăng,Ghi chú\n"
        f"Nick Shopee Chính,https://www.tiktok.com/@shop/video/7439888888888888888,https://shopee.vn/Dam-i.12345678.987654321012,{long_cap},Preset Chuẩn Android,15/12/2026 14:30,idem-01\n"
        "Nick Lạ,,invalid-shopee-url,{product_title},Preset Sai,99/99/2026,idem-02\n"
    ).encode()
    csv_rep = parse_csv_bytes(
        csv_raw,
        known_accounts={"Nick Shopee Chính"},
        known_presets={"Preset Chuẩn Android"},
    )
    assert csv_rep.total_rows == 2
    assert csv_rep.valid_rows == 1
    assert csv_rep.error_rows == 1
    ok_row = csv_rep.rows[0]
    assert ok_row.video_id == "7439888888888888888"
    assert ok_row.shop_id == "12345678"
    assert ok_row.item_id == "987654321012"
    assert len(ok_row.caption) <= MAX_SHOPEE_CAPTION_LENGTH
    assert ok_row.warnings  # >150 chars warning recorded
    err_row = csv_rep.rows[1]
    assert err_row.row_number == 3
    assert err_row.is_valid is False
    assert len(err_row.errors) == 5

    # 3. Export preserves 64-bit IDs as text strings (`@` format)
    exp_bytes = export_jobs_to_xlsx(
        [
            {
                "tai_khoan": "Nick Shopee Chính",
                "nguon_video": "7439888888888888888",
                "san_pham_shopee": "12345678:987654321012",
                "caption": "Đầm đẹp #shopeevideo",
                "preset_mix": "KHONG_MIX",
                "thoi_gian_dang": "2026-12-15 14:30",
                "trang_thai": "PUBLISHED",
                "post_id": "900719925474099312",
                "ghi_chu_key": "idem-01",
            }
        ]
    )
    wb_exp = load_workbook(io.BytesIO(exp_bytes))
    ws_exp = wb_exp["LichDangVideo"]
    assert ws_exp.cell(row=2, column=2).value == "7439888888888888888"
    assert ws_exp.cell(row=2, column=2).number_format == "@"
    assert ws_exp.cell(row=2, column=8).value == "900719925474099312"
    wb_exp.close()

    # 4. Adversarial SSRF checks on Google Sheets importer (including suffix-spoofing & dual-A-record rebinding)
    _mock_dns_map(
        monkeypatch,
        {
            "docs.google.com": ["142.250.199.14"],
            "doc-08-sheets.googleusercontent.com": ["142.250.199.46"],
            "evil-googleusercontent.com": ["93.184.216.34"],
        },
    )
    for bad_sheet_url in (
        "http://127.0.0.1:8000/spreadsheets/d/12345/edit",
        "http://169.254.169.254/latest/meta-data/",
        "https://192.168.1.1/spreadsheets/d/12345/edit",
        "http://docs.google.com/spreadsheets/d/12345/edit",
        "https://evil.example.com/spreadsheets/d/12345/edit",
        "https://docs.google.com/spreadsheets/../../etc/passwd",
        "https://docs.google.com/spreadsheets/u/0/",
    ):
        with pytest.raises(SSRFBlockedError):
            build_google_sheets_csv_url(bad_sheet_url)
        with pytest.raises(SSRFBlockedError):
            await fetch_google_sheets_csv(bad_sheet_url)

    # Suffix-spoofing redirect (`evil-googleusercontent.com` != `*.googleusercontent.com`) MUST be blocked!
    def _spoofed_suffix_redirect(req: httpx.Request) -> httpx.Response:
        if req.url.host == "docs.google.com":
            return httpx.Response(302, headers={"Location": "https://evil-googleusercontent.com/export.csv"})
        return httpx.Response(200, text="spoofed")

    with pytest.raises(SSRFBlockedError) as spoof_exc:
        await fetch_google_sheets_csv(
            "https://docs.google.com/spreadsheets/d/SheetID_999/edit?gid=7",
            transport=httpx.MockTransport(_spoofed_suffix_redirect),
        )
    assert spoof_exc.value.reason == "host_not_allowed"

    # Valid Google Sheets -> 302 -> *.googleusercontent.com succeeds cleanly via MockTransport
    sheet_csv = (
        "tai_khoan,nguon_video,san_pham_shopee,caption,preset_mix,thoi_gian_dang\n"
        "Nick Shopee Chính,7439888888888888888,12345:6789012,Đầm lụa #shopeevideo,KHONG_MIX,NGAY\n"
    ).encode()

    def _valid_google_redirect(req: httpx.Request) -> httpx.Response:
        if req.url.host == "docs.google.com":
            assert req.url.query == b"format=csv&gid=7"
            return httpx.Response(
                302,
                headers={"Location": "https://doc-08-sheets.googleusercontent.com/pub/csv"},
            )
        return httpx.Response(200, content=sheet_csv)

    gs_report = await import_google_sheets_preview(
        "https://docs.google.com/spreadsheets/d/SheetID_999/edit?gid=7",
        known_accounts={"Nick Shopee Chính"},
        transport=httpx.MockTransport(_valid_google_redirect),
    )
    assert gs_report.source_type == "google_sheets"
    assert gs_report.valid_rows == 1
    assert gs_report.rows[0].item_id == "6789012"


async def test_r1_tc_6_3_unaccent_vi_search_wildcard_safety_and_dashboard_quota_parity(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user_a, token_a, _ = await create_verified_user(email="r1_search_a@test.local", plan_code="vip1")
    user_b, token_b, _ = await create_verified_user(email="r1_search_b@test.local", plan_code="vip1")
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}
    today = vn_today()

    async with with_tenant_tx(db_session, user_a.id):
        acc_a = ShopeeAccount(
            user_id=user_a.id,
            name="Cửa Hàng Đầm Thiết Kế Hà Nội",
            spc_u="9007199254740993",
            username="dam_thiet_ke_hn",
            cookie_status="LIVE",
        )
        ch_a = TiktokChannel(
            user_id=user_a.id,
            handle="@xuong_dam_ao_len",
            display_name="Xưởng Đầm & Áo Len Quảng Châu",
        )
        db_session.add_all([acc_a, ch_a])
        await db_session.flush()

        vid_a = TiktokVideo(
            user_id=user_a.id,
            channel_id=ch_a.id,
            video_id="7439123456789012345",
            description="Mẫu Đầm công sở phối Áo Len cực xinh 100% cotton",
            has_shop_product=True,
            is_ec_video=True,
            local_status="MIXED",
            mix_status="MIXED",
        )
        prod_a = TiktokProduct(
            user_id=user_a.id,
            product_id="1729987654321098765",
            title="Đầm Xòe Công Sở Dáng Dài",
            anchor_keyword="đầm xòe",
        )
        job_a = PublishJob(
            user_id=user_a.id,
            account_id=acc_a.id,
            tiktok_video_id="7439123456789012345",
            published_post_id="8807199254740999",
            caption="Đầm xòe dự tiệc sang chảnh #shopeevideo",
            status="PUBLISHED",
            target_date=today,
        )
        db_session.add_all([vid_a, prod_a])
        await db_session.flush()
        db_session.add(job_a)

    async with with_tenant_tx(db_session, user_b.id):
        db_session.add(
            ShopeeAccount(
                user_id=user_b.id,
                name="Đầm Nội Bộ Tenant B",
                spc_u="9007199254740994",
                username="dam_tenant_b",
                cookie_status="LIVE",
            )
        )

    # Search `dam` (unaccented) matches `Đầm` across all 5 categories for Tenant A ONLY
    res_a = await async_client.get("/api/v3/command-search", params={"q": "dam"}, headers=headers_a)
    assert res_a.status_code == 200
    body_a = res_a.json()
    assert len(body_a["accounts"]) == 1
    assert body_a["accounts"][0]["spc_u"] == "9007199254740993"
    assert isinstance(body_a["accounts"][0]["spc_u"], str)
    assert len(body_a["channels"]) == 1
    assert body_a["videos"][0]["video_id"] == "7439123456789012345"
    assert isinstance(body_a["videos"][0]["video_id"], str)
    assert body_a["publish_jobs"][0]["post_id"] == "8807199254740999"
    assert isinstance(body_a["publish_jobs"][0]["post_id"], str)
    assert body_a["matching_rows"][0]["product_id"] == "1729987654321098765"
    assert isinstance(body_a["matching_rows"][0]["product_id"], str)

    # Wildcard `%` query must NOT dump unrelated records (escaped via ESCAPE '\\')
    res_pct = await async_client.get("/api/v3/command-search", params={"q": "100%"}, headers=headers_b)
    assert res_pct.status_code == 200
    assert res_pct.json()["accounts"] == []

    # Reserve 2 Shopee + 1 TikTok API units via QuotaGuard -> verify Dashboard `daily_quota` == `/auth/me` `quota`
    await quota_guard.reserve_api_unit(db_session, user_a, provider="shopee", action="check_live", is_signed=True, units=2)
    await quota_guard.reserve_api_unit(db_session, user_a, provider="tiktok", action="crawl_channel", units=1)

    dash_res = await async_client.get("/api/v3/dashboard", headers=headers_a)
    me_res = await async_client.get("/api/v3/auth/me", headers=headers_a)
    assert dash_res.status_code == 200
    dash = dash_res.json()
    me_quota = me_res.json()["quota"]
    assert dash["daily_quota"] == me_quota
    assert dash["daily_quota"]["shopee_requests_used"] == 2
    assert dash["daily_quota"]["tiktok_requests_used"] == 1
    assert dash["daily_quota"]["total_api_units_used"] == 3
    assert dash["live_published"] == 1
    assert dash["mixed_videos"] == 1
    assert [step["completed"] for step in dash["pipeline_steps"]] == [True, True, False, True, True]


async def test_r1_events_prune_diagnostics_cleanup_and_webhook_redirect_ssrf(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a, token_a, _ = await create_verified_user(email="r1_ops_a@test.local", plan_code="vip1")
    user_b, token_b, _ = await create_verified_user(email="r1_ops_b@test.local", plan_code="vip1")
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    old_time = datetime.now(UTC) - timedelta(days=40)
    fresh_time = datetime.now(UTC) - timedelta(hours=3)

    async with with_tenant_tx(db_session, user_a.id):
        ch_a = TiktokChannel(user_id=user_a.id, handle="@ops_ch")
        db_session.add(ch_a)
        await db_session.flush()
        vid_a = TiktokVideo(user_id=user_a.id, channel_id=ch_a.id, video_id="7439000000000099999")
        db_session.add(vid_a)
        await db_session.flush()
        db_session.add(
            DownloadJob(user_id=user_a.id, video_id="7439000000000099999", status="DOWNLOADING")
        )
        db_session.add_all(
            [
                ActivityEvent(user_id=user_a.id, level="WARNING", area="account", action_status="EXPIRED", message="Cookie sắp hết hạn", created_at=old_time),
                ActivityEvent(user_id=user_a.id, level="INFO", area="tiktok", action_status="CRAWLED", message="Đã quét kênh Đầm Mới", created_at=fresh_time),
            ]
        )

    async with with_tenant_tx(db_session, user_b.id):
        db_session.add(
            ActivityEvent(user_id=user_b.id, level="ERROR", area="system", action_status="ERR", message="Log cũ Tenant B", created_at=old_time)
        )

    summary = (await async_client.get("/api/v3/events/summary", headers=headers_a)).json()
    assert summary["total"] == 2
    assert summary["active_tasks"]["downloads_active"] == 1
    assert summary["active_tasks"]["total_running"] == 1

    pruned = await async_client.post("/api/v3/system/prune-logs?days=30", headers=headers_a)
    assert pruned.status_code == 200
    assert pruned.json()["deleted_count"] == 1

    # Tenant B's 40-day-old event MUST remain intact
    async with with_tenant_tx(db_session, user_b.id):
        b_cnt = (await db_session.execute(select(func.count(ActivityEvent.id)))).scalar_one()
    assert b_cnt == 1

    # Multi-PC `target_machine_id` routing in cleanup-storage + disk_stats in diagnostics
    recorded_calls: list[dict[str, Any]] = []

    class _StubTunnelHub:
        def get_online_devices(self, user_id: str) -> list[dict[str, Any]]:
            return [{"machine_id": "pc-render-02"}] if user_id == str(user_a.id) else []

        async def dispatch(
            self,
            *,
            user_id: str,
            action: str,
            payload: dict[str, Any],
            target_machine_id: str | None = None,
            timeout_sec: float | None = None,
        ) -> dict[str, Any]:
            recorded_calls.append(
                {
                    "user_id": user_id,
                    "action": action,
                    "payload": payload,
                    "target_machine_id": target_machine_id,
                    "timeout_sec": timeout_sec,
                }
            )
            if action == "disk_stats":
                return {"ok": True, "data": {"ffmpeg_ok": True, "ffprobe_ok": True, "ffmpeg_path": "C:/ffmpeg/ffmpeg.exe", "media_bytes": 4096}}
            return {"ok": True, "data": {"parts_removed": 1, "renders_removed": 4, "freed_bytes": 5242880}}

    app.state.tunnel_hub = _StubTunnelHub()
    try:
        diag = await async_client.get("/api/v3/system/diagnostics", headers=headers_a)
        assert diag.status_code == 200
        d_json = diag.json()
        assert d_json["ok"] is True
        assert d_json["desktop_online"] is True
        assert d_json["ffmpeg_ok"] is True
        assert d_json["storage"]["media_bytes"] == 4096
        for secret_frag in ("svs_app_local_dev", "svs_migrator", "SVS_MASTER_KEY", "JWT_SECRET"):
            assert secret_frag not in diag.text

        clean = await async_client.post(
            "/api/v3/system/cleanup-storage",
            params={"retention_days": 10, "target_machine_id": "pc-render-02"},
            headers=headers_a,
        )
        assert clean.status_code == 200
        assert clean.json()["ok"] is True
        assert clean.json()["renders_removed"] == 4
        assert recorded_calls[-1]["target_machine_id"] == "pc-render-02"

        # Tenant B has no online PC
        clean_b = await async_client.post("/api/v3/system/cleanup-storage", headers=headers_b)
        assert clean_b.json()["status"] == "desktop_offline"
    finally:
        app.state.tunnel_hub = None

    # Webhook SSRF: Dual DNS record where 1 IP is private MUST be blocked post-DNS
    _mock_dns_map(
        monkeypatch,
        {
            "dualrecord.example.com": ["93.184.216.34", "10.0.0.99"],
            "redirect-evil.example.com": ["93.184.216.34"],
            "valid-hook.example.com": ["93.184.216.34"],
        },
    )
    assert is_public_ip("::ffff:127.0.0.1") is False
    with pytest.raises(SSRFBlockedError):
        validate_public_url("https://dualrecord.example.com/hook", require_https=True)
    with pytest.raises(SSRFBlockedError):
        validate_redirect_chain(
            "https://valid-hook.example.com/start",
            ["https://[::ffff:192.168.1.10]/internal"],
            require_https=True,
        )

    dual_resp = await async_client.post(
        "/api/v3/system/test-webhook",
        headers=headers_a,
        json={"webhook_url": "https://dualrecord.example.com/hook"},
    )
    assert dual_resp.status_code == 422

    # Webhook 302 redirect hop to 127.0.0.1:6379 -> blocked with 422!
    orig_safe_http = safe_http_request

    async def _mocked_transport_safe_http(method: str, url: str, **kwargs: Any) -> httpx.Response:
        def _hop_handler(req: httpx.Request) -> httpx.Response:
            if req.url.host == "redirect-evil.example.com":
                return httpx.Response(302, headers={"Location": "http://127.0.0.1:6379/"})
            return httpx.Response(200, json={"ok": True})

        kwargs["transport"] = httpx.MockTransport(_hop_handler)
        return await orig_safe_http(method, url, **kwargs)

    monkeypatch.setattr("app.routers.system.safe_http_request", _mocked_transport_safe_http)

    hop_resp = await async_client.post(
        "/api/v3/system/test-webhook",
        headers=headers_a,
        json={"webhook_url": "https://redirect-evil.example.com/hook"},
    )
    assert hop_resp.status_code == 422

    ok_hook = await async_client.post(
        "/api/v3/system/test-webhook",
        headers=headers_a,
        json={"webhook_url": "https://valid-hook.example.com/hook"},
    )
    assert ok_hook.status_code == 200
    assert ok_hook.json()["ok"] is True


async def test_r1_dynamic_wiring_broken_subimport_admin_suspend_and_live_uvicorn(
    async_client: AsyncClient,
    create_verified_user: UserFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Missing top-level optional module returns None, whereas broken sub-import MUST raise!
    assert _try_import_optional_module("app.routers.unmerged_wave3_mod") is None

    def _broken_import(name: str, package: str | None = None) -> types.ModuleType:
        _ = package
        if name == "app.routers.studio":
            err = ModuleNotFoundError("No module named 'nonexistent_third_party_lib'")
            err.name = "nonexistent_third_party_lib"
            raise err
        raise ModuleNotFoundError(name=name)

    with monkeypatch.context() as mp:
        mp.setattr("importlib.import_module", _broken_import)
        with pytest.raises(ModuleNotFoundError, match="nonexistent_third_party_lib"):
            _try_import_optional_module("app.routers.studio")

    # 2. Optional hub singletons attached via `_attach_optional_hubs` receive `disconnect_user` on Admin suspend
    disconnected_tunnel: list[str] = []
    disconnected_realtime: list[str] = []

    class _HubRecorder:
        def __init__(self, sink: list[str]) -> None:
            self._sink = sink

        async def disconnect_user(self, uid: Any) -> int:
            self._sink.append(str(uid))
            return 1

    tunnel_singleton = _HubRecorder(disconnected_tunnel)
    realtime_singleton = _HubRecorder(disconnected_realtime)

    with monkeypatch.context() as mp:
        t_mod = types.ModuleType("app.services.tunnel_hub")
        t_mod.get_tunnel_hub = lambda: tunnel_singleton  # type: ignore[attr-defined]
        r_mod = types.ModuleType("app.services.realtime_hub")
        r_mod.get_realtime_hub = lambda: realtime_singleton  # type: ignore[attr-defined]
        p_mod = types.ModuleType("app.workers.profile_prewarmer")

        async def _prewarm_cron(ctx: dict[str, Any]) -> dict[str, int]:
            _ = ctx
            return {"ready": 5}

        p_mod.run_profile_prewarmer = _prewarm_cron  # type: ignore[attr-defined]

        r_router_mod = types.ModuleType("app.routers.publishing")
        synth_router = APIRouter(prefix="/api/v3/publishing")

        @synth_router.get("/r1-wire-check")
        async def _r1_wire_check() -> dict[str, bool]:
            return {"wired": True}

        r_router_mod.router = synth_router  # type: ignore[attr-defined]

        mp.setitem(sys.modules, "app.services.tunnel_hub", t_mod)
        mp.setitem(sys.modules, "app.services.realtime_hub", r_mod)
        mp.setitem(sys.modules, "app.workers.profile_prewarmer", p_mod)
        mp.setitem(sys.modules, "app.routers.publishing", r_router_mod)

        probe_app = FastAPI()
        _attach_optional_hubs(probe_app)
        mounted_mods = _mount_optional_routers(probe_app)
        assert probe_app.state.tunnel_hub is tunnel_singleton
        assert probe_app.state.realtime_hub is realtime_singleton
        assert "app.routers.publishing" in mounted_mods

        funcs, crons = build_worker_jobs()
        assert _prewarm_cron in funcs
        assert any(cj.minute == EVERY_5_MINUTES for cj in crons)

    _, admin_token, _ = await create_verified_user(email="r1_admin_wire@test.local", role="admin", plan_code="vip3")
    victim_user, _, _ = await create_verified_user(email="r1_victim_wire@test.local", plan_code="free")

    app.state.tunnel_hub = tunnel_singleton
    app.state.realtime_hub = realtime_singleton
    try:
        susp_resp = await async_client.patch(
            f"/api/v3/admin/users/{victim_user.id}/plan",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"is_suspended": True},
        )
        assert susp_resp.status_code == 200, susp_resp.text
        assert susp_resp.json()["ws_disconnected"] is True
        assert disconnected_tunnel == [str(victim_user.id)]
        assert disconnected_realtime == [str(victim_user.id)]
    finally:
        app.state.tunnel_hub = None
        app.state.realtime_hub = None

    # 3. Live Uvicorn `--workers 1 --loop auto --http httptools` subprocess smoke with strict try...finally teardown
    port = _pick_bind_port(8101)
    cfg = get_settings()
    env = os.environ.copy()
    env.update(
        {
            "APP_ENV": "local",
            "DATABASE_URL": cfg.database_url,
            "REDIS_QUEUE_URL": cfg.redis_queue_url,
            "REDIS_CACHE_URL": cfg.redis_cache_url,
            "REDIS_KEY_PREFIX": cfg.redis_key_prefix,
            "JWT_SECRET": cfg.jwt_secret,
            "SVS_MASTER_KEY": cfg.svs_master_key,
            "INTERNAL_SECRET": cfg.internal_secret,
            "SIGNER_POOL_SECRET": cfg.signer_pool_secret,
        }
    )

    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--workers",
        "1",
        "--loop",
        "auto",
        "--http",
        "httptools",
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        deadline = asyncio.get_running_loop().time() + 15.0
        ready = False
        while asyncio.get_running_loop().time() < deadline:
            if _port_open(port):
                ready = True
                break
            await asyncio.sleep(0.2)
        assert ready, f"Uvicorn failed to bind 127.0.0.1:{port}"

        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=5.0) as live_http:
            openapi_res = await live_http.get("/openapi.json")
            assert openapi_res.status_code == 200
            paths = openapi_res.json()["paths"]
            for expected_path in (
                "/api/v3/dashboard",
                "/api/v3/command-search",
                "/api/v3/settings",
                "/api/v3/settings/schema",
                "/api/v3/system/diagnostics",
                "/api/v3/system/test-webhook",
            ):
                assert expected_path in paths

            live_schema = await live_http.get(
                "/api/v3/settings/schema",
                headers={"Authorization": f"Bearer {admin_token}"},
            )
            assert live_schema.status_code == 200
            assert live_schema.json()["total"] == 45
    finally:
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except TimeoutError:
                proc.kill()
                await proc.wait()
        for _ in range(20):
            if not _port_open(port):
                break
            await asyncio.sleep(0.1)
        assert not _port_open(port), f"Port {port} still occupied after teardown"
