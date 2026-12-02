"""Wave 7 Tier-2 Fast-Track Live Playwright E2E Verification (`TC-W7.3`..`TC-W7.11`)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import asyncpg
import httpx
import redis.asyncio as aioredis
from playwright.async_api import Page, Route

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import E2EContext, launch_e2e_stack  # noqa: E402

FORBIDDEN_DOM_TERMS = ("Đối sánh Shopee", "Chiến dịch", "0-byte VPS", "OUTCOME_UNKNOWN", "Dry-run", ":17890", "Asset gốc", "Asset đã Mix")
NINE_NAV_PAGES = ("Tổng quan", "Tài khoản Shopee", "Kênh TikTok", "Thư viện video", "Ghép sản phẩm", "Video Mix Studio", "Đăng & Lịch", "Nhật ký", "Cài đặt")
RAW_SETTING_KEYS = ("tiktok.default_video_count", "mix.android_clean", "publish.default_jitter_minutes", "download.max_concurrency", "mix.max_concurrency", "publish.max_concurrency", "pipeline.auto_prepare_on_match")
PNG_1X1 = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
TT_IMGS = [f"https://p16-oec-sg.ibyteimg.com/tos-alisg-i-aphluv4xwc-sg/w7_tt_{i}.jpeg" for i in (1, 2, 3)]
SP_IMGS = [f"https://down-vn.img.susercontent.com/file/vn-w7-sp-{i}" for i in (1, 2, 3)]
REPO_ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_DIR = REPO_ROOT.parents[2] / ".qa_evidence" / "wave7" if ".devdata" in str(REPO_ROOT) else REPO_ROOT / ".qa_evidence" / "wave7"


async def register_and_seed(ctx: E2EContext, page: Page, redis_db: int = 4) -> tuple[str, str, str, str]:
    email, pw = f"w7_e2e_{uuid.uuid4().hex[:6]}@svs.local", "Wave7Verify!2026"
    await page.goto(ctx.fe_url, wait_until="domcontentloaded")
    await page.get_by_test_id("login-submit").wait_for(state="visible", timeout=15000)
    await page.get_by_test_id("auth-mode-register").click()
    await page.get_by_test_id("register-name").fill("Kiểm Định Wave 7")
    await page.get_by_test_id("register-email").fill(email)
    await page.get_by_test_id("register-password").fill(pw)
    await page.get_by_test_id("register-submit").click()
    await page.get_by_test_id("verify-submit").wait_for(state="visible", timeout=15000)

    conn = await asyncpg.connect(ctx.pg_mig_dsn)
    try:
        otp = ""
        for _ in range(25):
            row = await conn.fetchrow("SELECT body_preview FROM email_outbox WHERE to_email = $1 ORDER BY created_at DESC LIMIT 1", email)
            if row and (m := re.search(r"OTP=(\d{6})", row["body_preview"] or "")):
                otp = m.group(1)
                break
            await asyncio.sleep(0.2)
        assert otp, "OTP not found"
        await page.get_by_test_id("verify-email").fill(email)
        await page.get_by_test_id("verify-code").fill(otp)
        await page.get_by_test_id("verify-submit").click()
        await page.get_by_test_id("login-submit").wait_for(state="visible", timeout=15000)
        uid = str(await conn.fetchval("UPDATE users SET plan_code = 'vip2', email_verified = true WHERE email = $1 RETURNING id", email))

        await conn.execute("SELECT set_config('app.current_user_id', $1, false)", uid)
        acc_id = str(await conn.fetchval(
            "INSERT INTO shopee_accounts (user_id, name, spc_u, username, cookie_status, daily_quota, permissions_json, perf_30d_json) "
            "VALUES ($1::uuid, 'Shop Gia Dụng Chuẩn', '900881122', 'giadung_chuan', 'LIVE', 10, $2::jsonb, $3::jsonb) RETURNING id",
            uid, json.dumps({"can_post_video": True, "can_attach_cart": True}), json.dumps({"orders_30d": 12, "net_commission_30d": 485000, "gmv_30d": 5200000}),
        ))
        ch_id = await conn.fetchval(
            "INSERT INTO tiktok_channels (user_id, handle, display_name, profile_video_count) VALUES ($1::uuid, 'review_giadung', 'Review Gia Dụng', 1) RETURNING id", uid
        )
        vid_id, tt_pid = "7499888877776666555", "1732888877776666555"
        await conn.execute(
            "INSERT INTO tiktok_videos (user_id, channel_id, video_id, description, views, likes, duration_sec, has_shop_product, is_ec_video, local_status, mix_status) "
            "VALUES ($1::uuid, $2, $3, 'Máy ép chậm mini ép kiệt bã siêu êm', 150000, 4200, 24, true, true, 'MIXED', 'MIXED')",
            uid, ch_id, vid_id,
        )
        tp_uuid = await conn.fetchval(
            "INSERT INTO tiktok_products (user_id, product_id, title, anchor_keyword, cover_url, images_json, auto_match_status) "
            "VALUES ($1::uuid, $2, 'Máy Ép Chậm Mini Cao Cấp', 'máy ép chậm mini', $3, $4::jsonb, 'REVIEW') RETURNING id",
            uid, tt_pid, TT_IMGS[0], json.dumps(TT_IMGS),
        )
        sp_uuid = await conn.fetchval(
            "INSERT INTO shopee_products (user_id, external_id, shop_id, item_id, shop_name, is_mall, title, price_vnd, sold_count, rating_star, comm_rate, image_url, images_json) "
            "VALUES ($1::uuid, '109911:259922', '109911', '259922', 'Gia Dụng Mall', true, 'Máy Ép Chậm Mini Chính Hãng Mall', 459000, 1800, 4.9, 14.5, $2, $3::jsonb) RETURNING id",
            uid, SP_IMGS[0], json.dumps(SP_IMGS),
        )
        await conn.execute("INSERT INTO product_matches (user_id, tiktok_product_id, shopee_product_id, confidence, status) VALUES ($1::uuid, $2, $3, 0.94, 'REVIEW')", uid, tp_uuid, sp_uuid)
        camp_id = await conn.fetchval(
            "INSERT INTO publish_campaigns (user_id, account_id, name, channel_handles_json, daily_quota, start_time_hhmm, end_time_hhmm, jitter_minutes, enabled) "
            "VALUES ($1::uuid, $2::uuid, 'Lịch tự động Gia Dụng Sáng', '[\"review_giadung\"]'::jsonb, 4, '08:00', '20:00', 10, true) RETURNING id",
            uid, acc_id,
        )
        await conn.execute(
            "INSERT INTO publish_jobs (user_id, idempotency_key, account_id, campaign_id, tiktok_video_id, local_asset_id, caption, status, checkpoint, target_date, scheduled_at) "
            "VALUES ($1::uuid, 'idem-w7-1', $2::uuid, $3, $4, 'rnd_w7_demo', 'Máy ép chậm mini #shopeevideo', 'SCHEDULED', 'QUEUED', CURRENT_DATE, $5)",
            uid, acc_id, camp_id, vid_id, datetime.now(UTC) + timedelta(hours=3),
        )
    finally:
        await conn.close()

    img_hash = hashlib.sha256(TT_IMGS[0].encode("utf-8")).hexdigest()
    rc = aioredis.from_url(f"redis://127.0.0.1:6380/{redis_db}", decode_responses=True)
    try:
        await rc.set(f"w7e2e:img_boxes:{img_hash}", json.dumps({
            "image_url": TT_IMGS[0], "img_w": 800, "img_h": 800,
            "boxes": [
                {"index": 0, "left": 0.10, "top": 0.12, "width": 0.45, "height": 0.55, "x": 80, "y": 96, "w": 360, "h": 440, "score": 0.96, "label": "product"},
                {"index": 1, "left": 0.55, "top": 0.48, "width": 0.32, "height": 0.36, "x": 440, "y": 384, "w": 256, "h": 288, "score": 0.88, "label": "product"},
            ],
        }), ex=1200)
    finally:
        await rc.aclose()

    await page.get_by_test_id("login-email").fill(email)
    await page.get_by_test_id("login-password").fill(pw)
    await page.get_by_test_id("login-submit").click()
    await page.locator('aside[aria-label="Điều hướng chính"]').wait_for(state="visible", timeout=15000)
    async with httpx.AsyncClient(timeout=10.0) as hc:
        token = (await hc.post(f"{ctx.api_url}/api/v3/auth/login", json={"email": email, "password": pw})).json()["access_token"]
    return uid, token, acc_id, tt_pid


async def click_nav(page: Page, label: str) -> None:
    await page.locator('aside[aria-label="Điều hướng chính"]').get_by_role("button", name=label, exact=True).click()
    await page.wait_for_timeout(300)


async def assert_clean_dom_copy(page: Page, context_name: str) -> None:
    body_txt = await page.locator("body").inner_text()
    for term in FORBIDDEN_DOM_TERMS:
        assert term not in body_txt, f"Forbidden jargon '{term}' leaked on {context_name}!"


async def run_wave_7_e2e() -> dict[str, object]:
    async with launch_e2e_stack(repo_root=REPO_ROOT, evidence_dir=EVIDENCE_DIR, pg_db="svs_v3_qa_r1_be", redis_db=4) as ctx:
        _, page = await ctx.new_monitored_page()
        await page.route(re.compile(r"https://.*(ibyteimg|susercontent)\.com/.*"), lambda r: r.fulfill(status=200, content_type="image/png", body=PNG_1X1))
        uid, token, acc_id, tt_pid = await register_and_seed(ctx, page, redis_db=4)
        hdrs = {"Authorization": f"Bearer {token}"}

        # 1. All 9 pages render with 0 console/page errors + Full DOM Copy Audit
        for nav_label in NINE_NAV_PAGES:
            await click_nav(page, nav_label)
            await page.locator("h1").first.wait_for(state="visible", timeout=10000)
            await assert_clean_dom_copy(page, nav_label)

        # 2. TC-W7.3: MatchingSearchModal (Tự bắt khung / Full ảnh, Camera #2 lock & switch, keeps boxes) + CompareModal carousel
        async def _delayed_search(route: Route) -> None:
            await asyncio.sleep(0.45)
            await route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "product_id": tt_pid, "mode": "image", "cached": False, "requests_made": 1,
                "candidates": [{"item_id": "259922", "shop_id": "109911", "external_id": "109911:259922", "title": "Máy Ép Chậm Mini Chính Hãng Mall", "shop_name": "Gia Dụng Mall", "is_mall": True, "price_vnd": 459000, "sold_count": 1800, "rating_star": 4.9, "comm_rate": 14.5, "image_url": SP_IMGS[0], "images": SP_IMGS, "confidence": 0.94, "status": "REVIEW"}],
            }))

        await page.route("**/api/v3/matching/search", _delayed_search)
        await click_nav(page, "Ghép sản phẩm")
        await page.get_by_role("button", name=re.compile(r"Tìm\s*&\s*ghép", re.I)).first.click()
        modal = page.get_by_test_id("matching-search-modal")
        await modal.wait_for(state="visible", timeout=10000)
        assert await modal.get_by_test_id("frame-mode-auto").is_visible() and await modal.get_by_test_id("frame-mode-full").is_visible()
        assert await modal.locator("text=/Vị trí 1|Vị trí 2/i").count() == 0
        await modal.get_by_test_id("active-detected-box").wait_for(state="visible", timeout=8000)
        assert await modal.get_by_test_id("active-detected-box").get_attribute("data-box-index") == "0"
        await modal.get_by_test_id("box-camera-btn-1").click()
        await page.locator('[data-testid="matching-image-stage"][data-locked="true"]').wait_for(state="visible", timeout=3000)
        await modal.get_by_test_id("stage-loading-badge").wait_for(state="visible", timeout=3000)
        await page.locator('[data-testid="matching-image-stage"][data-locked="false"]').wait_for(state="visible", timeout=8000)
        assert await modal.get_by_test_id("active-detected-box").get_attribute("data-box-index") == "1"
        assert await modal.get_by_test_id("box-camera-btn-0").is_visible()
        await ctx.save_shot(page, "01_tc_w7_3_matching_camera_boxes.png")
        await page.keyboard.press("Escape")

        await page.get_by_title("Soi so sánh").first.click()
        cmp_dlg = page.get_by_role("dialog")
        await cmp_dlg.get_by_test_id("compare-shopee-counter").wait_for(state="visible", timeout=8000)
        assert (await cmp_dlg.get_by_test_id("compare-shopee-counter").inner_text()).strip() == "1/3"
        await cmp_dlg.get_by_test_id("compare-shopee-next").click()
        assert (await cmp_dlg.get_by_test_id("compare-shopee-counter").inner_text()).strip() == "2/3"
        await ctx.save_shot(page, "02_tc_w7_3_matching_compare_carousel.png")
        await page.keyboard.press("Escape")

        # 3. TC-W7.4: StudioPage (4 controls including float sharpen 0.0..1.5, no SafeZone/Text overlay)
        await click_nav(page, "Video Mix Studio")
        await page.get_by_role("button", name=re.compile(r"Tạo Preset mới", re.I)).click()
        st_dlg = page.get_by_role("dialog")
        await st_dlg.get_by_test_id("studio-trim-start").wait_for(state="visible", timeout=8000)
        assert await st_dlg.get_by_test_id("studio-trim-end").is_visible() and await st_dlg.get_by_test_id("studio-sharpen").is_visible()
        assert await st_dlg.get_by_text("Tắt tiếng gốc").is_visible()
        assert await st_dlg.locator("text=/SafeZone|Vùng an toàn|Chữ phủ|Text Overlay/i").count() == 0
        await st_dlg.get_by_placeholder(re.compile(r"Mix Nhẹ", re.I)).fill("Preset Nét Wave 7")
        await st_dlg.get_by_test_id("studio-sharpen").fill("0.7")
        await assert_clean_dom_copy(page, "Studio Preset Sheet")
        await ctx.save_shot(page, "03_tc_w7_4_studio_4_controls.png")
        await st_dlg.get_by_role("button", name="Tạo Preset", exact=True).click()
        await st_dlg.wait_for(state="hidden", timeout=8000)
        async with httpx.AsyncClient(timeout=10.0) as hc:
            presets = (await hc.get(f"{ctx.api_url}/api/v3/studio/presets", headers=hdrs)).json()["items"]
            created_p = next(p for p in presets if p["name"] == "Preset Nét Wave 7")
            assert isinstance(created_p["params"]["sharpen"], float) and abs(created_p["params"]["sharpen"] - 0.7) < 1e-6

        # 4. TC-W7.6: LibraryPage (Saved Views visible, no Chạy nhanh, no Grid hover checkbox/play)
        await click_nav(page, "Thư viện video")
        await page.get_by_test_id("library-saved-views").wait_for(state="visible", timeout=8000)
        assert await page.locator("text=/Chạy nhanh/i").count() == 0
        await page.get_by_label("Xem dạng lưới").click()
        grid = page.get_by_test_id("library-grid-view")
        await grid.wait_for(state="visible", timeout=8000)
        await grid.locator('[data-testid^="library-grid-card-"]').first.hover()
        assert await grid.locator('input[type="checkbox"]').count() == 0
        assert await grid.locator('button[aria-label*="Phát"], button[title*="Play"]').count() == 0
        await ctx.save_shot(page, "04_tc_w7_6_library_saved_views_grid.png")

        # 5. TC-W7.8: PublishingPage (Lịch tự động, no Lên lịch next to Sửa, no Cookie modal, preview slots + red <5m warning, 7d calendar filter)
        await click_nav(page, "Đăng & Lịch")
        assert await page.locator("text=/Cập nhật Cookie/i").count() == 0
        await page.get_by_role("tab", name=re.compile(r"Lịch tự động", re.I)).click()
        card = page.locator('[data-testid^="auto-schedule-card-"]').first
        await card.wait_for(state="visible", timeout=8000)
        assert await card.get_by_role("button", name="Lên lịch").count() == 0
        await page.get_by_role("button", name="Tạo lịch tự động").first.click()
        camp_dlg = page.get_by_role("dialog")
        await camp_dlg.get_by_test_id("preview-slots-container").wait_for(state="visible", timeout=8000)
        assert await camp_dlg.get_by_test_id("preview-slot-pill").count() >= 1
        await camp_dlg.get_by_test_id("auto-schedule-start-time").fill("08:00")
        await camp_dlg.get_by_test_id("auto-schedule-end-time").fill("09:00")
        await camp_dlg.get_by_test_id("auto-schedule-daily-quota").fill("20")
        await camp_dlg.get_by_test_id("too-dense-warning").wait_for(state="visible", timeout=5000)
        await ctx.save_shot(page, "05_tc_w7_8_publishing_dense_warning.png")
        await page.keyboard.press("Escape")

        await page.get_by_role("tab", name=re.compile(r"Lịch 7 ngày", re.I)).click()
        await page.get_by_test_id("calendar-account-filter").wait_for(state="visible", timeout=8000)
        assert await page.locator("text=/60 phút/i").count() == 0
        await ctx.save_shot(page, "06_tc_w7_8_publishing_calendar_filter.png")

        # 6. TC-W7.11: Privacy Mode (Ctrl+Shift+H), BackgroundJobTray live WS, Ctrl+K Command Palette, Caption Chips, 45 Settings 0 raw keys
        await click_nav(page, "Tài khoản Shopee")
        perf_cell = page.get_by_test_id(f"account-perf-{acc_id}")
        await perf_cell.wait_for(state="visible", timeout=8000)
        assert "12 đơn" in await perf_cell.inner_text()
        await page.keyboard.press("Control+Shift+H")
        await page.wait_for_timeout(200)
        assert "•••" in await perf_cell.inner_text()
        await page.get_by_label("Thao tác khác").first.click()
        await page.get_by_text("Xem chi tiết (5 tab)").click()
        acc_drawer = page.get_by_role("dialog")
        await acc_drawer.wait_for(state="visible", timeout=8000)
        assert await acc_drawer.get_by_role("tab", name=re.compile(r"Hiệu suất|Video trên kênh", re.I)).count() == 0
        await ctx.save_shot(page, "07_tc_w7_11_privacy_mode_masked.png")
        await page.keyboard.press("Escape")
        await page.keyboard.press("Control+Shift+H")

        async with httpx.AsyncClient(timeout=10.0) as hc:
            ws_emit = await hc.post(
                f"{ctx.api_url}/internal/realtime/emit", headers={"X-Internal-Secret": ctx.internal_secret},
                json={"user_id": uid, "event": "pipeline.progress", "data": {"video_id": "7499888877776666555", "stage": "mixing", "progress": 65, "message": "Đang tự động Mix video..."}},
            )
            assert ws_emit.status_code == 200 and ws_emit.json()["delivered"] >= 1
        await page.get_by_test_id("background-job-tray-badge").wait_for(state="visible", timeout=8000)
        await page.get_by_test_id("background-job-tray-trigger").click()
        tray_pop = page.get_by_test_id("background-job-tray-popover")
        await tray_pop.wait_for(state="visible", timeout=5000)
        assert "65%" in await tray_pop.inner_text()
        await ctx.save_shot(page, "08_tc_w7_11_background_job_tray.png")
        await page.keyboard.press("Escape")

        await page.keyboard.press("Control+k")
        palette = page.get_by_test_id("command-palette")
        await palette.wait_for(state="visible", timeout=5000)
        await assert_clean_dom_copy(page, "GlobalCommandPalette")
        await page.keyboard.press("ArrowDown")
        await page.keyboard.press("ArrowUp")
        await page.keyboard.press("Escape")
        await palette.wait_for(state="hidden", timeout=5000)

        await click_nav(page, "Cài đặt")
        await page.get_by_text("(45)").wait_for(state="visible", timeout=8000)
        tablist = page.get_by_role("tablist", name="Nhóm cài đặt")
        assert await tablist.get_by_role("tab", name=re.compile(r"Hiệu năng & Tự động hóa")).is_visible()
        for tab_el in await tablist.get_by_role("tab").all():
            await tab_el.click()
            txt = await page.locator("main").inner_text()
            for raw_k in RAW_SETTING_KEYS:
                assert raw_k not in txt, f"Raw setting key leaked: {raw_k}"
        await tablist.get_by_role("tab", name=re.compile(r"Đăng & Lịch Shopee")).click()
        await page.get_by_test_id("caption-chip-product_name").click()
        await page.get_by_test_id("caption-chip-video_desc").click()
        tpl_val = await page.get_by_label(re.compile(r"Mẫu mô tả", re.I)).input_value()
        assert "{product_name}" in tpl_val and "{video_desc}" in tpl_val
        await ctx.save_shot(page, "09_tc_w7_11_settings_45_no_raw_keys.png")

        assert ctx.monitor.console_errors == [], f"Console errors: {ctx.monitor.console_errors}"
        assert ctx.monitor.page_errors == [], f"Page errors: {ctx.monitor.page_errors}"
        assert ctx.monitor.http_5xx == [], f"HTTP 5xx: {ctx.monitor.http_5xx}"
        return {"status": "PASS", "screenshots": ctx.screenshots, "console_errors": 0, "page_errors": 0, "http_5xx": 0}


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run_wave_7_e2e()), ensure_ascii=False))
