"""Unit tests for P2_T1_be_core: SSRF guard, caption_builder, sheet_importer, system.py (PG16 RLS), and dynamic wiring."""

from __future__ import annotations

import io
import socket
import sys
import types
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from httpx import AsyncClient
from openpyxl import load_workbook
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.quota import vn_today
from app.core.ssrf import (
    SSRFBlockedError,
    is_public_ip,
    safe_http_request,
    validate_public_url,
    validate_redirect_chain,
)
from app.main import _attach_optional_hubs, _mount_optional_routers, _try_import_optional_module, app
from app.models.publishing import ActivityEvent, PublishJob
from app.models.shopee import ShopeeAccount
from app.models.tiktok import TiktokChannel, TiktokProduct, TiktokVideo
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
    parse_xlsx_bytes,
)
from app.workers.arq_settings import build_worker_jobs
from tests.conftest import UserFactory


def _mock_public_dns(monkeypatch: pytest.MonkeyPatch, ip: str = "93.184.216.34") -> None:
    def _fake_getaddrinfo(
        host: str,
        port: Any,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[Any]:
        _ = (host, family, type, proto, flags)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, int(port or 443)))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)


# =============================================================================
# 1. Caption Builder (TC-6.1)
# =============================================================================


def test_caption_builder_substitutes_all_placeholders_and_fallbacks() -> None:
    c1 = build_publish_caption(
        "{product_title} — xem ngay giỏ hàng góc trái {hashtags}",
        product_title="Áo Len Cổ Bẻ Hàn Quốc",
        video_caption="Review nhanh",
        hashtags="#shopeevideo #review #review",
    )
    assert "{product_title}" not in c1
    assert "{hashtags}" not in c1
    assert "{video_caption}" not in c1
    assert c1 == "Áo Len Cổ Bẻ Hàn Quốc — xem ngay giỏ hàng góc trái #shopeevideo #review"
    assert len(c1) <= MAX_SHOPEE_CAPTION_LENGTH

    # Empty product_title falls back to video_caption
    c2 = build_publish_caption(
        "{product_title}   {hashtags}",
        product_title="   ",
        video_caption="Đầm dự tiệc dáng dài",
        hashtags="shopeevideo, xuhuong",
    )
    assert c2 == "Đầm dự tiệc dáng dài #shopeevideo #xuhuong"
    assert len(c2) <= MAX_SHOPEE_CAPTION_LENGTH

    # All data empty -> zero literal placeholders or dangling separators
    c3 = build_publish_caption(
        "{product_title} — {video_caption} — {hashtags}",
        product_title="",
        video_caption="",
        hashtags="",
    )
    assert "{product_title}" not in c3
    assert "{video_caption}" not in c3
    assert "{hashtags}" not in c3
    assert c3 == ""


def test_caption_builder_safe_truncation_keeps_whole_words_and_hashtags() -> None:
    long_title = " ".join(["Đầm dự tiệc cao cấp phong cách Hàn Quốc sang trọng"] * 6)
    rendered = build_publish_caption(
        "{product_title} {hashtags}",
        product_title=long_title,
        hashtags="#shopeevideo #thoitrang #sanphamhot",
    )
    assert len(rendered) <= MAX_SHOPEE_CAPTION_LENGTH
    assert "{hashtags}" not in rendered
    assert "#shopeevideo" in rendered
    # Ensure no partial hashtag exists
    for tok in rendered.split():
        if tok.startswith("#"):
            assert tok in {"#shopeevideo", "#thoitrang", "#sanphamhot"}

    # Single token > 150 chars is still safely bounded <= 150
    monolith = "A" * 200
    c_mono = build_publish_caption("{product_title} {hashtags}", product_title=monolith, hashtags="#tag")
    assert len(c_mono) <= MAX_SHOPEE_CAPTION_LENGTH
    assert normalize_hashtags(["#Sale", "sale", "##Hot!"]) == ["#Sale", "#Hot"]
    assert len(truncate_caption_safe("word " * 60, max_length=150)) <= 150


# =============================================================================
# 2. SSRF Guard & Sheet Importer (TC-6.3)
# =============================================================================


def test_ssrf_guard_blocks_private_loopback_imds_and_dns_rebinding(monkeypatch: pytest.MonkeyPatch) -> None:
    assert is_public_ip("93.184.216.34") is True
    for bad_ip in ("127.0.0.1", "::1", "10.0.0.5", "172.16.0.10", "192.168.1.1", "169.254.169.254", "0.0.0.0", "fc00::1", "fe80::1", "224.0.0.1"):
        assert is_public_ip(bad_ip) is False

    blocked_urls = [
        "http://127.0.0.1:8000/secret",
        "https://127.0.0.1/secret",
        "https://localhost/admin",
        "https://api.internal/health",
        "https://printer.local/status",
        "http://169.254.169.254/latest/meta-data/",
        "https://10.0.0.1/internal",
        "https://172.16.1.2/docker",
        "https://192.168.1.50/lan",
        "https://[::1]/loopback",
        "ftp://93.184.216.34/file",
        "https://user:pass@93.184.216.34/hook",
    ]
    for u in blocked_urls:
        with pytest.raises(SSRFBlockedError):
            validate_public_url(u, require_https=False)

    # DNS rebinding: public domain resolves to 169.254.169.254 -> blocked post-DNS
    _mock_public_dns(monkeypatch, ip="169.254.169.254")
    with pytest.raises(SSRFBlockedError) as exc_info:
        validate_public_url("https://rebind.example.com/hook", require_https=True)
    assert exc_info.value.reason == "dns_resolved_non_public_ip"

    # Redirect chain bypass attempt -> blocked on hop 2
    _mock_public_dns(monkeypatch, ip="93.184.216.34")
    with pytest.raises(SSRFBlockedError):
        validate_redirect_chain(
            "https://hooks.example.com/start",
            ["http://169.254.169.254/latest/meta-data/"],
            require_https=True,
        )


def test_sheet_importer_template_parse_errors_and_export() -> None:
    tpl_bytes = generate_sheet_template_xlsx(
        account_names=["Shop Thời Trang A", "Shop Gia Dụng B"],
        preset_names=["Anti-Dup Nhẹ"],
    )
    wb = load_workbook(io.BytesIO(tpl_bytes))
    assert wb.sheetnames == ["LichDangVideo", "HuongDan_DanhMuc"]
    ws = wb["LichDangVideo"]
    headers = [ws.cell(row=1, column=i).value for i in range(1, 8)]
    assert headers == [
        "tai_khoan",
        "nguon_video",
        "san_pham_shopee",
        "caption",
        "preset_mix",
        "thoi_gian_dang",
        "ghi_chu_key",
    ]
    assert ws.cell(row=2, column=1).value == "Shop Thời Trang A"
    assert str(ws.cell(row=2, column=2).value) == "7439012345678901234"
    wb.close()

    # Template itself parses cleanly with 1 valid row
    tpl_report = parse_xlsx_bytes(
        tpl_bytes,
        known_accounts={"Shop Thời Trang A", "Shop Gia Dụng B"},
        known_presets={"Anti-Dup Nhẹ"},
    )
    assert tpl_report.total_rows == 1
    assert tpl_report.valid_rows == 1
    assert tpl_report.error_rows == 0
    assert tpl_report.rows[0].shop_id == "123456789"
    assert tpl_report.rows[0].item_id == "9876543210"

    # CSV with 1 valid row + 2 invalid rows reports exact error row numbers
    csv_payload = (
        "tai_khoan,nguon_video,san_pham_shopee,caption,preset_mix,thoi_gian_dang,ghi_chu_key\n"
        "Shop Thời Trang A,7439012345678901234,111222:333444555,Đầm đẹp #shopeevideo,KHONG_MIX,2026-12-10 09:30,k1\n"
        "Shop Khong Ton Tai,,bad-product-ref,Caption ok,UnknownPreset,not-a-date,k2\n"
        "Shop Thời Trang A,https://www.tiktok.com/@user/video/7439099999999999999,,{product_title} {hashtags},Anti-Dup Nhẹ,NGAY,k3\n"
    ).encode()
    csv_report = parse_csv_bytes(
        csv_payload,
        known_accounts={"Shop Thời Trang A"},
        known_presets={"Anti-Dup Nhẹ"},
        default_hashtags="#shopeevideo",
    )
    assert csv_report.total_rows == 3
    assert csv_report.valid_rows == 2
    assert csv_report.error_rows == 1
    bad_row = csv_report.rows[1]
    assert bad_row.row_number == 3
    assert bad_row.is_valid is False
    assert len(bad_row.errors) >= 4
    # Row 3 had raw placeholders -> auto-cleaned without leaving literal `{hashtags}`
    assert "{hashtags}" not in csv_report.rows[2].caption
    assert csv_report.rows[2].video_id == "7439099999999999999"

    # Export preserves 64-bit IDs as text strings
    exported = export_jobs_to_xlsx(
        [
            {
                "account_name": "Shop Thời Trang A",
                "video_id": "7439012345678901234",
                "shopee_product": "111222:999888777666",
                "caption": "Test export",
                "preset_mix": "KHONG_MIX",
                "scheduled_at": "2026-12-10 09:30",
                "status": "SCHEDULED",
                "post_id": "9007199254740999",
                "idempotency_key": "k1",
            }
        ]
    )
    wb_exp = load_workbook(io.BytesIO(exported))
    ws_exp = wb_exp["LichDangVideo"]
    assert ws_exp.cell(row=2, column=2).value == "7439012345678901234"
    assert ws_exp.cell(row=2, column=8).value == "9007199254740999"
    wb_exp.close()


async def test_google_sheets_importer_ssrf_guard_and_redirect_protection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_public_dns(monkeypatch, ip="93.184.216.34")

    # Reject loopback, IMDS, non-HTTPS, non-allowlisted domain, wrong path
    for bad_url in (
        "http://127.0.0.1:8000/spreadsheets/d/abc123/edit",
        "http://169.254.169.254/latest/meta-data/",
        "https://evil.example.com/spreadsheets/d/abc123/export?format=csv",
        "http://docs.google.com/spreadsheets/d/abc123/edit",
        "https://docs.google.com/document/d/abc123/edit",
    ):
        with pytest.raises(SSRFBlockedError):
            build_google_sheets_csv_url(bad_url)
        with pytest.raises(SSRFBlockedError):
            await fetch_google_sheets_csv(bad_url)

    # Valid Google Sheets URL normalizes to CSV export URL
    export_url = build_google_sheets_csv_url("https://docs.google.com/spreadsheets/d/1AbCdEf_12345/edit#gid=99")
    assert export_url == "https://docs.google.com/spreadsheets/d/1AbCdEf_12345/export?format=csv&gid=99"

    # Malicious 302 redirect from docs.google.com to IMDS or evil domain -> blocked!
    def _evil_redirect_handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "docs.google.com":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
        return httpx.Response(200, text="should never reach")

    with pytest.raises(SSRFBlockedError):
        await fetch_google_sheets_csv(
            "https://docs.google.com/spreadsheets/d/1AbCdEf_12345/edit",
            transport=httpx.MockTransport(_evil_redirect_handler),
        )

    # Legitimate 302 redirect to *.googleusercontent.com -> allowed and parsed!
    csv_body = (
        "tai_khoan,nguon_video,san_pham_shopee,caption,preset_mix,thoi_gian_dang\n"
        "Shop A,7439012345678901234,100:200,Áo Len Đẹp #shopeevideo,KHONG_MIX,NGAY\n"
    )

    def _valid_redirect_handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "docs.google.com":
            return httpx.Response(
                302,
                headers={"Location": "https://doc-00-aa-sheets.googleusercontent.com/export/csv"},
            )
        return httpx.Response(200, content=csv_body.encode("utf-8"))

    report = await import_google_sheets_preview(
        "https://docs.google.com/spreadsheets/d/1AbCdEf_12345/edit#gid=0",
        known_accounts={"Shop A"},
        transport=httpx.MockTransport(_valid_redirect_handler),
    )
    assert report.source_type == "google_sheets"
    assert report.total_rows == 1
    assert report.valid_rows == 1
    assert report.rows[0].video_id == "7439012345678901234"


# =============================================================================
# 3. System Router on REAL PostgreSQL 16 (svs_app NOBYPASSRLS)
# =============================================================================


async def test_all_system_endpoints_require_jwt_401(async_client: AsyncClient) -> None:
    calls: list[tuple[str, str, dict[str, Any] | None]] = [
        ("GET", "/api/v3/dashboard", None),
        ("GET", "/api/v3/command-search?q=dam", None),
        ("GET", "/api/v3/events", None),
        ("GET", "/api/v3/events/summary", None),
        ("GET", "/api/v3/settings", None),
        ("PATCH", "/api/v3/settings", {"changes": {"tiktok.default_video_count": 25}}),
        ("GET", "/api/v3/settings/schema", None),
        ("GET", "/api/v3/system/diagnostics", None),
        ("POST", "/api/v3/system/cleanup-storage", None),
        ("POST", "/api/v3/system/prune-logs?days=30", None),
        ("POST", "/api/v3/system/test-webhook", {"webhook_url": "https://hooks.example.com/test"}),
    ]
    for method, path, body in calls:
        resp = await async_client.request(method, path, json=body)
        assert resp.status_code == 401, f"Expected 401 on {method} {path}, got {resp.status_code}: {resp.text}"
        assert resp.json()["error"]["code"] == "UNAUTHORIZED"


async def test_settings_39_schema_patch_revision_validation_and_rls(
    async_client: AsyncClient,
    create_verified_user: UserFactory,
) -> None:
    _, token_a, _ = await create_verified_user(email="settings_a@test.local", plan_code="vip1")
    _, token_b, _ = await create_verified_user(email="settings_b@test.local", plan_code="free")
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    # 1. Verify exact 27 canonical settings across 6 clean sections
    schema_resp = await async_client.get("/api/v3/settings/schema", headers=headers_a)
    assert schema_resp.status_code == 200, schema_resp.text
    schema_data = schema_resp.json()
    assert schema_data["total"] == 27
    assert len(schema_data["items"]) == 27
    assert len(schema_data["sections"]) == 6
    assert schema_data["sections"] == [
        "Tối ưu FFmpeg",
        "Luồng chạy & Tự động",
        "Quét kênh TikTok",
        "Ghép sản phẩm",
        "Lịch đăng & Tài khoản",
        "Hệ thống & Bộ nhớ",
    ]
    assert len({item["key"] for item in schema_data["items"]}) == 27

    # 2. Initial GET returns defaults + revision 1
    get1 = await async_client.get("/api/v3/settings", headers=headers_a)
    assert get1.status_code == 200
    d1 = get1.json()
    assert d1["revision"] == 1
    assert d1["values"]["tiktok.default_video_count"] == 30
    assert d1["values"]["tiktok.only_with_products"] is True
    assert d1["values"]["matching.default_mode"] == "HYBRID"
    assert d1["values"]["shopee.search_result_limit"] == 30
    assert d1["values"]["publish.default_daily_quota"] == 50
    assert d1["values"]["publish.no_cart_policy"] == "post_without_cart"
    assert d1["values"]["ffmpeg.hw_accel"] == "auto"
    assert d1["values"]["ffmpeg.preset"] == "veryfast"
    assert d1["values"]["storage.retention_days"] == 14

    # 3. Valid PATCH saves & increments revision; User B remains isolated
    patch1 = await async_client.patch(
        "/api/v3/settings",
        headers=headers_a,
        json={
            "base_revision": 1,
            "changes": {
                "tiktok.default_video_count": 120,
                "matching.default_mode": "IMAGE",
                "publish.default_window_start": "09:15",
                "ffmpeg.hw_accel": "nvenc",
                "ffmpeg.threads": 4,
            },
        },
    )
    assert patch1.status_code == 200, patch1.text
    p1_data = patch1.json()
    assert p1_data["revision"] == 2
    assert p1_data["values"]["tiktok.default_video_count"] == 120
    assert p1_data["values"]["matching.default_mode"] == "IMAGE"
    assert p1_data["values"]["publish.default_window_start"] == "09:15"
    assert p1_data["values"]["ffmpeg.hw_accel"] == "nvenc"
    assert p1_data["values"]["ffmpeg.threads"] == 4

    # Read back confirms persistence
    get2 = await async_client.get("/api/v3/settings", headers=headers_a)
    assert get2.json()["revision"] == 2
    assert get2.json()["values"]["tiktok.default_video_count"] == 120

    # User B still sees default values (RLS isolation)
    get_b = await async_client.get("/api/v3/settings", headers=headers_b)
    assert get_b.json()["revision"] == 1
    assert get_b.json()["values"]["tiktok.default_video_count"] == 30

    # 4. Stale base_revision returns 409 CONFLICT
    conflict = await async_client.patch(
        "/api/v3/settings",
        headers=headers_a,
        json={"base_revision": 1, "changes": {"ffmpeg.crf": 22}},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "CONFLICT"

    # 5. Validation errors: out of bounds, bad HH:MM, SSRF webhook URL
    for bad_patch in (
        {"tiktok.default_video_count": 9999},
        {"publish.default_window_start": "25:99"},
        {"alerts.webhook_url": "http://127.0.0.1:8080/hook"},
        {"alerts.webhook_url": "http://169.254.169.254/latest/meta-data"},
        {"unknown.setting.key": 1},
    ):
        bad_resp = await async_client.patch(
            "/api/v3/settings",
            headers=headers_a,
            json={"changes": bad_patch},
        )
        assert bad_resp.status_code == 422, f"Expected 422 for {bad_patch}, got {bad_resp.status_code}"


async def test_command_search_unaccent_vi_and_tenant_isolation(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user_a, token_a, _ = await create_verified_user(email="search_a@test.local", plan_code="vip1")
    user_b, token_b, _ = await create_verified_user(email="search_b@test.local", plan_code="vip1")
    today = vn_today()

    # Seed Vietnamese accented records for User A
    async with with_tenant_tx(db_session, user_a.id):
        acc_a = ShopeeAccount(
            user_id=user_a.id,
            name="Shop Đầm Dự Tiệc Cao Cấp",
            spc_u="8001111111",
            username="dam_shop_a",
            cookie_status="LIVE",
        )
        ch_a = TiktokChannel(
            user_id=user_a.id,
            handle="@thoitrang_dam_a",
            display_name="Kênh Đầm & Áo Len",
        )
        db_session.add_all([acc_a, ch_a])
        await db_session.flush()

        vid_a = TiktokVideo(
            user_id=user_a.id,
            channel_id=ch_a.id,
            video_id="7439000000000000001",
            description="Review Đầm dự tiệc sang trọng và Áo Len cổ bẻ mùa đông",
            has_shop_product=True,
            is_ec_video=True,
            local_status="DOWNLOADED",
            mix_status="UNMIXED",
        )
        prod_a = TiktokProduct(
            user_id=user_a.id,
            product_id="1729000000000000001",
            title="Áo Len Cổ Bẻ Hàn Quốc",
            anchor_keyword="áo len",
        )
        job_a = PublishJob(
            user_id=user_a.id,
            account_id=acc_a.id,
            tiktok_video_id="7439000000000000001",
            caption="Đầm dự tiệc đẹp xuất sắc #shopeevideo",
            status="SCHEDULED",
            target_date=today,
        )
        db_session.add_all([vid_a, prod_a])
        await db_session.flush()
        db_session.add(job_a)

    # Seed accented records for User B (must NEVER leak to User A)
    async with with_tenant_tx(db_session, user_b.id):
        acc_b = ShopeeAccount(
            user_id=user_b.id,
            name="Shop Đầm Bí Mật Của User B",
            spc_u="8002222222",
            username="dam_shop_b",
            cookie_status="LIVE",
        )
        db_session.add(acc_b)
        await db_session.flush()
        job_b = PublishJob(
            user_id=user_b.id,
            account_id=acc_b.id,
            caption="Đầm bí mật của tenant B",
            status="SCHEDULED",
            target_date=today,
        )
        db_session.add(job_b)

    # Search "dam" as User A -> matches Đầm across accounts, channels, videos, publish_jobs (ONLY User A!)
    resp_dam = await async_client.get(
        "/api/v3/command-search",
        params={"q": "dam"},
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert resp_dam.status_code == 200, resp_dam.text
    data_dam = resp_dam.json()
    assert [a["name"] for a in data_dam["accounts"]] == ["Shop Đầm Dự Tiệc Cao Cấp"]
    assert [c["handle"] for c in data_dam["channels"]] == ["@thoitrang_dam_a"]
    assert [v["video_id"] for v in data_dam["videos"]] == ["7439000000000000001"]
    assert len(data_dam["publish_jobs"]) == 1
    assert "Đầm dự tiệc" in data_dam["publish_jobs"][0]["caption"]
    # Zero leak from User B
    assert all("User B" not in a["name"] for a in data_dam["accounts"])
    assert all("tenant B" not in j["caption"] for j in data_dam["publish_jobs"])

    # Search "ao len" as User A -> matches Áo Len in channels, videos, matching_rows
    resp_ao = await async_client.get(
        "/api/v3/command-search",
        params={"q": "ao len"},
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert resp_ao.status_code == 200
    data_ao = resp_ao.json()
    assert len(data_ao["channels"]) == 1
    assert len(data_ao["videos"]) == 1
    assert [m["product_id"] for m in data_ao["matching_rows"]] == ["1729000000000000001"]

    # Search "dam" as User B -> sees ONLY User B
    resp_b = await async_client.get(
        "/api/v3/command-search",
        params={"q": "dam"},
        headers={"Authorization": f"Bearer {token_b}"},
    )
    assert resp_b.status_code == 200
    assert [a["name"] for a in resp_b.json()["accounts"]] == ["Shop Đầm Bí Mật Của User B"]

    # Dashboard KPIs + single-source daily_quota match /auth/me
    dash_resp = await async_client.get("/api/v3/dashboard", headers={"Authorization": f"Bearer {token_a}"})
    me_resp = await async_client.get("/api/v3/auth/me", headers={"Authorization": f"Bearer {token_a}"})
    assert dash_resp.status_code == 200, dash_resp.text
    dash = dash_resp.json()
    assert dash["accounts_total"] == 1
    assert dash["accounts_live"] == 1
    assert dash["channels_total"] == 1
    assert dash["videos_total"] == 1
    assert dash["videos_downloaded"] == 1
    assert dash["scheduled_pending"] == 1
    assert len(dash["pipeline_steps"]) == 5
    assert dash["daily_quota"]["effective_plan_code"] == me_resp.json()["quota"]["effective_plan_code"]
    assert dash["daily_quota"]["daily_api_units_limit"] == me_resp.json()["quota"]["daily_api_units_limit"]


async def test_events_prune_logs_rls_isolation_diagnostics_and_cleanup(
    async_client: AsyncClient,
    db_session: AsyncSession,
    create_verified_user: UserFactory,
) -> None:
    user_a, token_a, _ = await create_verified_user(email="logs_a@test.local", plan_code="vip1")
    user_b, token_b, _ = await create_verified_user(email="logs_b@test.local", plan_code="vip1")
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    now = datetime.now(UTC)
    old_ts = now - timedelta(days=45)
    recent_ts = now - timedelta(days=2)

    async with with_tenant_tx(db_session, user_a.id):
        db_session.add_all(
            [
                ActivityEvent(user_id=user_a.id, level="ERROR", area="publish", action_status="FAILED", message="Lỗi đăng bài Đầm cũ", created_at=old_ts),
                ActivityEvent(user_id=user_a.id, level="INFO", area="system", action_status="SYNCED", message="Đồng bộ cũ", created_at=old_ts),
                ActivityEvent(user_id=user_a.id, level="SUCCESS", area="publish", action_status="PUBLISHED", message="Đăng Áo Len mới thành công", created_at=recent_ts),
            ]
        )

    async with with_tenant_tx(db_session, user_b.id):
        db_session.add(
            ActivityEvent(user_id=user_b.id, level="ERROR", area="publish", action_status="FAILED", message="Log cũ của User B", created_at=old_ts)
        )

    # List events with unaccent search + level filter
    ev_resp = await async_client.get(
        "/api/v3/events",
        params={"page": 1, "page_size": 10, "level": "SUCCESS", "search": "ao len"},
        headers=headers_a,
    )
    assert ev_resp.status_code == 200
    assert ev_resp.json()["total"] == 1
    assert "Áo Len" in ev_resp.json()["items"][0]["message"]

    # Summary endpoint
    sum_resp = await async_client.get("/api/v3/events/summary", headers=headers_a)
    assert sum_resp.status_code == 200
    assert sum_resp.json()["total"] == 3
    assert sum_resp.json()["level_counts"]["ERROR"] == 1
    assert "auth" in sum_resp.json()["area_counts"]

    # Prune logs > 30 days as User A -> deletes ONLY User A's 2 old logs, records 1 PRUNED audit row, leaves User B untouched
    prune_resp = await async_client.post("/api/v3/system/prune-logs", params={"days": 30}, headers=headers_a)
    assert prune_resp.status_code == 200, prune_resp.text
    assert prune_resp.json()["deleted_count"] == 2

    async with with_tenant_tx(db_session, user_a.id):
        rem_a = (await db_session.execute(select(func.count(ActivityEvent.id)))).scalar_one()
    async with with_tenant_tx(db_session, user_b.id):
        rem_b = (await db_session.execute(select(func.count(ActivityEvent.id)))).scalar_one()
    assert rem_a == 2
    assert rem_b == 1

    # Diagnostics does not leak secrets and reports PG + 2 Redis OK
    diag_resp = await async_client.get("/api/v3/system/diagnostics", headers=headers_a)
    assert diag_resp.status_code == 200, diag_resp.text
    diag_data = diag_resp.json()
    assert diag_data["postgres_ok"] is True
    assert diag_data["redis_queue_ok"] is True
    assert diag_data["redis_cache_ok"] is True
    assert diag_data["desktop_online"] is False
    assert diag_data["storage"]["events_count"] == 2
    assert "svs_app_local_dev" not in diag_resp.text
    assert "unit-test-" not in diag_resp.text

    # Cleanup storage when offline returns clear offline status
    off_resp = await async_client.post("/api/v3/system/cleanup-storage", headers=headers_a)
    assert off_resp.status_code == 200
    assert off_resp.json()["ok"] is False
    assert off_resp.json()["status"] == "desktop_offline"

    # Cleanup storage when online dispatches to tunnel_hub
    dispatched: list[dict[str, Any]] = []

    class _FakeTunnelHub:
        def get_online_devices(self, user_id: str) -> list[dict[str, Any]]:
            return [{"machine_id": "pc-01", "hostname": "WIN-TEST"}] if user_id == str(user_a.id) else []

        async def dispatch(
            self,
            *,
            user_id: str,
            action: str,
            payload: dict[str, Any],
            target_machine_id: str | None = None,
            timeout_sec: float | None = None,
        ) -> dict[str, Any]:
            dispatched.append({"user_id": user_id, "action": action, "payload": payload, "target": target_machine_id, "timeout": timeout_sec})
            return {"ok": True, "data": {"parts_removed": 3, "renders_removed": 2, "freed_bytes": 10 * 1024 * 1024}}

    app.state.tunnel_hub = _FakeTunnelHub()
    try:
        on_resp = await async_client.post("/api/v3/system/cleanup-storage?retention_days=7", headers=headers_a)
        assert on_resp.status_code == 200, on_resp.text
        body = on_resp.json()
        assert body["ok"] is True
        assert body["status"] == "cleaned"
        assert body["parts_removed"] == 3
        assert body["renders_removed"] == 2
        assert body["freed_bytes"] == 10 * 1024 * 1024
        assert dispatched[0]["action"] == "cleanup_storage"
        assert dispatched[0]["payload"]["retention_days"] == 7

        # User B still sees offline (per-tenant isolation)
        off_b = await async_client.post("/api/v3/system/cleanup-storage", headers=headers_b)
        assert off_b.json()["desktop_online"] is False
    finally:
        app.state.tunnel_hub = None


async def test_webhook_endpoint_ssrf_guard_blocks_private_and_allows_https_public(
    async_client: AsyncClient,
    create_verified_user: UserFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, token, _ = await create_verified_user(email="webhook@test.local", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}

    # Block HTTP, loopback, IMDS, RFC1918 private IPs
    for bad_hook in (
        "http://127.0.0.1:8000/hook",
        "http://169.254.169.254/latest/meta-data",
        "https://10.0.0.5/hook",
        "https://172.16.0.9/hook",
        "https://192.168.1.20/hook",
        "http://hooks.example.com/plain-http",
        "https://localhost/internal",
    ):
        resp = await async_client.post(
            "/api/v3/system/test-webhook",
            headers=headers,
            json={"webhook_url": bad_hook},
        )
        assert resp.status_code == 422, f"Expected 422 SSRF block for {bad_hook}, got {resp.status_code}: {resp.text}"

    # Valid HTTPS public webhook succeeds (DNS + HTTP mocked so zero live external traffic)
    _mock_public_dns(monkeypatch, ip="93.184.216.34")

    async def _fake_safe_http_request(method: str, url: str, **kwargs: Any) -> httpx.Response:
        assert method == "POST"
        assert url == "https://hooks.example.com/notify"
        assert kwargs.get("require_https") is True
        return httpx.Response(204)

    monkeypatch.setattr("app.routers.system.safe_http_request", _fake_safe_http_request)
    ok_resp = await async_client.post(
        "/api/v3/system/test-webhook",
        headers=headers,
        json={"webhook_url": "https://hooks.example.com/notify"},
    )
    assert ok_resp.status_code == 200, ok_resp.text
    assert ok_resp.json()["ok"] is True
    assert ok_resp.json()["status_code"] == 204


# =============================================================================
# 4. Dynamic Zero-Conflict Multi-Router, Hub & ARQ Wiring
# =============================================================================


async def test_dynamic_wiring_loads_optional_routers_hubs_and_arq_jobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Unmerged optional module returns None cleanly
    assert _try_import_optional_module("app.routers.nonexistent_future_module") is None

    # Fake optional router & hub modules in sys.modules
    fake_router_mod = types.ModuleType("app.routers.desktop")
    dummy_router = APIRouter(prefix="/api/v3/desktop")

    @dummy_router.get("/ping-wire")
    async def _ping_wire() -> dict[str, bool]:
        return {"ok": True}

    fake_router_mod.router = dummy_router  # type: ignore[attr-defined]

    fake_tunnel_mod = types.ModuleType("app.services.tunnel_hub")
    sentinel_tunnel = object()
    fake_tunnel_mod.get_tunnel_hub = lambda: sentinel_tunnel  # type: ignore[attr-defined]

    fake_rt_mod = types.ModuleType("app.services.realtime_hub")
    sentinel_rt = object()
    fake_rt_mod.get_realtime_hub = lambda: sentinel_rt  # type: ignore[attr-defined]

    fake_prewarm_mod = types.ModuleType("app.workers.profile_prewarmer")

    async def _fake_prewarmer(ctx: dict[str, Any] | None = None) -> dict[str, int]:
        _ = ctx
        return {"provisioned": 0}

    fake_prewarm_mod.run_profile_prewarmer = _fake_prewarmer  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "app.routers.desktop", fake_router_mod)
    monkeypatch.setitem(sys.modules, "app.services.tunnel_hub", fake_tunnel_mod)
    monkeypatch.setitem(sys.modules, "app.services.realtime_hub", fake_rt_mod)
    monkeypatch.setitem(sys.modules, "app.workers.profile_prewarmer", fake_prewarm_mod)

    test_app = FastAPI()
    _attach_optional_hubs(test_app)
    mounted = _mount_optional_routers(test_app)

    assert test_app.state.tunnel_hub is sentinel_tunnel
    assert test_app.state.realtime_hub is sentinel_rt
    assert "app.routers.desktop" in mounted

    funcs, crons = build_worker_jobs()
    assert _fake_prewarmer in funcs
    assert len(crons) >= 2


async def test_safe_http_request_blocks_302_to_localhost(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_public_dns(monkeypatch, ip="93.184.216.34")

    def _handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "public.example.com":
            return httpx.Response(302, headers={"Location": "http://127.0.0.1:6379/"})
        return httpx.Response(200, text="bad")

    with pytest.raises(SSRFBlockedError):
        await safe_http_request(
            "GET",
            "https://public.example.com/redirect",
            require_https=True,
            transport=httpx.MockTransport(_handler),
        )
