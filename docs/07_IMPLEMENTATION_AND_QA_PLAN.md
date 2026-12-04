> **[LEGACY / SUPERSEDED BY DOC 13–15]** Tài liệu đặc tả gốc V3 Baseline — chỉ giữ để tham chiếu lịch sử. Mọi chuẩn kiến trúc, DB schema, phân quyền Admin và kiểm thử hiện hành lấy bộ **Design Lock v2.2 (`docs/13`–`15`)** làm chuẩn cao nhất.

# 07 — Kế Hoạch Chia Pha Triển Khai (UI Song Hành Từ Pha 1), Vai Trò Tester & Ma Trận Test Case

## 1. Quy trình làm việc bắt buộc cho MỖI Pha (Coder → Automated Gate → Chrome DevTools Tester)

Dự án `v3/` được chia thành **8 Pha nhỏ, độc lập (Pha 0 → Pha 7)**. **Khung `v3/frontend/` được dựng ngay từ Pha 1** để cứ xong pha nghiệp vụ nào là nối ngay giao diện trang đó và kiểm chứng thực tế trên **Chrome DevTools** ngay cuối pha — tuyệt đối không dồn UI xuống cuối cùng và không chuyển pha khi chưa vượt đủ 3 cổng kiểm chứng:

```text
[1. Coder triển khai đúng phạm vi Backend + Desktop/Signer (nếu có) + Trang Frontend của Pha]
        │
        ▼
[2. Kiểm thử tự động (Automated Gate)]
    • Backend: `pytest` (Functional + Security 401/RLS/SECURITY DEFINER + Quota 429 + UID Lock 409)
    • Desktop Go (khi chạm v3/desktop): `go test ./...` + `go build`
    • Frontend: sinh `schema.d.ts` từ `/openapi.json` + `tsc --noEmit` + `vitest` + `vite build`
        │
        ▼
[3. Tester độc lập kiểm chứng thực tế trên Chrome DevTools (Live QA Gate)]
    • Chạy thực tế trên DB sạch V3, thực thi từng Test Case của Pha trên trình duyệt thật
    • Kiểm tra tab Network (0 request lặp, đúng status 200/401/403/409/429, payload phẳng sạch)
    • Kiểm tra Console (0 lỗi JS, 0 React warning)
    • Đối chiếu UI/UX 1:1 với bản chuẩn `v2/frontend-next/`
        │
        ▼
[4. Báo cáo đủ 4 bằng chứng → Chủ dự án xác nhận → Chuyển pha kế tiếp]
```

---

## 2. Lộ trình chi tiết 8 Pha & Bộ Test Case chuẩn chỉ

### Pha 0 — Thiết kế & Khóa tài liệu (`v3/docs/`) *(Hoàn tất Design Lock v3 — Zero-Gap)*
- **Đầu ra:** 8 file thiết kế đồng bộ tại `v3/docs/` (không code ứng dụng).
- **Nghiệm thu:** Chủ dự án duyệt bản thiết kế Zero-Gap sau 2 vòng thẩm định chéo mã nguồn `v2/` & Red-Team Audit.

---

### Pha 1 — Hạ tầng Lõi, Database Sạch (30 bảng + 10 `SECURITY DEFINER`), Auth Email/Mật khẩu, Quota/Admin & Dựng Khung `v3/frontend/`
- **Phạm vi Backend & Hạ tầng:**
  - `v3/docker-compose.dev.yml` (`postgres:16` có `shm_size: 2g`, `redis-queue` `noeviction`, `redis-cache` `allkeys-lru`), `infra/postgres/init_roles.sql` (`svs_migrator` vs `svs_app` `NOBYPASSRLS`), `Dockerfile` base **`python:3.12-slim-bookworm`** (`glibc`).
  - `v3/backend/` + Alembic `001_initial_v3_schema.py` tạo **30 bảng vật lý** (`6 Global` + `24 FORCE RLS`), `email_tokens.failed_attempts`, `user_sessions.rotated_at`, `UNIQUE(spc_u)`, `UNIQUE(user_id, device_machine_id, asset_id)`, Composite FK `(user_id, video_id)`, **10 hàm `SECURITY DEFINER` (7 Core + 3 Admin)**, hàm `unaccent_vi`, seed 4 gói (`free`, `vip1`, `vip2`, `vip3`).
  - Toàn bộ luồng Auth (`register`, `verify-email`, `resend-verification`, `login`, `refresh` với `rotated_at` 5s grace, `logout`, `me`, `change-password`, `forgot-password`, `reset-password`, `ws-ticket`), chống brute-force OTP 5 lần sai + Rate Limit, `mailer` (SMTP + `email_outbox` local).
  - `QuotaGuard` nguyên tử (`tiktok_requests_used` + `shopee_requests_used` + `shopee_signs_used`, **Reserve & Refund**, xử lý **`plan_expires_at < NOW()`** rơi về `free`, reset 00:00 GMT+7).
  - `routers/admin.py` (danh sách user, gán gói & hạn VIP, `is_suspended` thu hồi ngay session & WS, xem usage TikTok/Shopee, xem/chỉnh plans).
- **Phạm vi Frontend (`v3/frontend/` — Dựng khung ngay từ Pha 1!):**
  - Copy bộ UI Kit, CSS tokens, bố cục Sidebar/Topbar 1:1 từ `v2/frontend-next/`.
  - Thiết lập `TanStack Query` + `api/client.ts` (single-flight 401 refresh) + sinh `api/schema.d.ts` từ `/openapi.json`.
  - Xây dựng màn hình **Đăng nhập / Đăng ký / Xác nhận Email / Quên mật khẩu / Đổi mật khẩu**, **Hộp thoại Quota & Gói dịch vụ** (2 thanh đo TikTok + Shopee + cảnh báo hết hạn VIP), và **Trang Quản trị Admin** (chỉ hiện với `role === 'admin'`).
- **Test Cases bắt buộc (Backend + Chrome DevTools Tester):**
  - `TC-1.1 (Auth 401 cứng)`: Request trần tới 10 endpoint nghiệp vụ → 100% trả `HTTP 401`.
  - `TC-1.2 (Đăng ký, Xác nhận Email & Chống Brute-Force OTP trên Chrome)`: Đăng ký `userA@test.local` → nhập sai OTP 5 lần bị tự hủy mã (`consumed_at IS NOT NULL`) → gửi lại mã mới (hủy mã cũ) → verify thành công → đăng nhập vào App, mặc định gói `free` (`1 acc · 2 bài/acc · 30 lượt`).
  - `TC-1.3 (Multi-tab Refresh `rotated_at`, Brute-force Login & Reset Pass)`: 2 tab gọi `/refresh` trong 5s đều thành công (`lookup_user_session_by_hash`), logout rồi dùng lại cookie cũ bị chặn ngay; sai mật khẩu 6 lần bị khóa 15p; đổi/reset mật khẩu thu hồi phiên cũ và **không mất dữ liệu**.
  - `TC-1.4 (Cô lập RLS 2 người dùng dưới `svs_app`)`: `userA` và `userB` đọc/ghi bảng tenant (kể cả SQL trực tiếp thiếu `WHERE user_id`) → PostgreSQL chặn trả **0 dòng**; `reset_all_desktop_devices_offline()` dọn đúng cờ online treo khi restart.
  - `TC-1.5 (Quota 429, Reserve & Refund, và Hết hạn VIP `plan_expires_at`)`: Tiêu hết 30 lượt (10 TikTok + 20 Shopee) → lượt 31 trả `429 API_QUOTA_EXCEEDED`; giả lập lỗi nội bộ trước khi bắn request → refund về đúng số cũ; đặt `plan_expires_at` ở quá khứ trên `vip2` → hạn mức rơi về `free` (`plan_expired: true`) mà không xóa dữ liệu.
  - `TC-1.6 (Admin RBAC, 3 hàm Admin SECURITY DEFINER, Suspend & UI Chrome DevTools)`: User thường gọi `/admin/*` hoặc gọi trực tiếp hàm Admin SQL bị chặn; Admin đăng nhập trên Chrome xem đúng số acc & usage của cả `userA`/`userB` xuyên RLS, chỉnh tham số gói qua `PATCH /admin/plans/{code}` thành công dưới `svs_app`, khóa thử `is_suspended = true` (thu hồi ngay session & chặn JWT tức thì), rồi mở lại & nâng `userA` lên `vip2` → Quota Modal thấy ngay `3 acc · 50 bài/acc · 1.000 lượt`, 0 lỗi Console, 0 request trùng.

---

### Pha 2 — Signer Pool (1 Thư Mục, `2+1`, `MAX_SIGNS=100`), Pre-warmed Profiles, Desktop Tunnel (`ShopeeVideo.exe` JSON-RPC + `fhttp` H2) & Internal RPC
- **Phạm vi code:**
  - `v3/signer-pool/`: copy `pool_server.py` & `device_gen_3layer.py` (mặc định `2 sign + 1 provision`, `MAX_SIGNS_PER_WORKER=100`, 1 thư mục `PROFILES_DIR`, RPC chuẩn `sign_request`/`provision_profile`).
  - `v3/desktop/`: copy `media/`, `localhttp/`, `uploader/`; **bỏ `hashicorp/yamux`**, bổ sung **`bogdanfinn/fhttp` + `bogdanfinn/utls`**, cài đặt **JSON-RPC multiplexed trên `/ws/desktop`** + lệnh **`http_proxy`** (`okhttp4_h1`, `okhttp4_h2` H2 SETTINGS `16777216`, `setHeaderExact`, `follow_redirects=false`, mảng `set_cookies`, `safeDialAllowedTarget`) + gửi `X-Preview-Token`/`X-Preview-Addr` + `check_assets` trả `{"assets":{...}}`.
  - Backend: chạy `api` với **`uvicorn --workers 1 --loop uvloop`**, `signer_client.py`, `tunnel_hub.py`, `realtime_hub.py`, `routers/desktop.py` (pair code trên `redis-queue` TTL 5p), `routers/ws.py`, **`routers/internal.py`** (`/internal/tunnel/dispatch`, `/internal/realtime/emit`), `tunnel_proxy_client.py`, ARQ `profile_prewarmer.py`.
  - Frontend: Nối hoàn chỉnh **Hộp thoại `Kết nối máy tính`** (tối giản chuẩn V2) + badge trạng thái PC trên Topbar + `localPreview` (`:17890` + `X-Local-Token`).
- **Test Cases bắt buộc (Backend + Go Test + Chrome DevTools):**
  - `TC-2.1 (Signer RPC & Pre-warmed Pool)`: Gọi `provision_profile` và `sign_request` (cấu trúc `input`) → `b1_len == 76`, `< 600 ms` warm; `profile_prewarmer` tự nạp sẵn `READY` trong `prewarmed_profiles` (0 file bị `mv` trên đĩa).
  - `TC-2.2 (Desktop Pairing, Ephemeral Preview & Multi-PC `check_assets`)`: Tạo mã 8 ký tự trên UI (`redis-queue`) → kết nối đồng thời 2 PC (PC A và PC B) → UI báo Online tức thì qua `/ws/web`, xem preview `:17890` bằng `preview_token`; Video X lưu ở PC A không bị hạ `REMOTE` khi PC B kết nối `check_assets`, chỉ hạ `REMOTE` khi xóa file trên PC A và kết nối lại PC A; lệnh `mix`/`upload_cdn` định tuyến đúng `target_machine_id = PC_A`.
  - `TC-2.3 (Lệnh `http_proxy` H1/H2, 302, Multi Set-Cookie, Gzip & SSRF)`: Test `http_proxy` với `okhttp4_h1`, `okhttp4_h2` (xác minh H2 SETTINGS), `follow_redirects=false` trên endpoint trả `302 Location` (không tải body đích), trả đủ 4 `set_cookies` rời nhau, giải nén `gzip`/`br` sạch, và chặn cứng `127.0.0.1` / `192.168.1.1` (SSRF).
  - `TC-2.4 (Internal RPC `worker` → `api` & Timeout phân tầng)`: Container `worker` gọi `/internal/tunnel/dispatch` gửi lệnh xuống đúng `target_machine_id` thành công khi có `X-Internal-Secret` (xác minh timeout 35s cho `http_proxy` và 300s cho `upload_cdn`), bị chặn `401/403` khi sai secret.

---

### Pha 3 — Nghiệp vụ Tài khoản Shopee (4 Nhóm Header Chuẩn), Khóa `SPC_U` Toàn Cục & Trang `Tài khoản Shopee`
- **Phạm vi code:**
  - Backend: `services/shopee_headers.py` (4 nhóm Header chuẩn 1:1 `headers.go`), `services/shopee_gateway.py` (tích hợp `QuotaGuard` Reserve & Refund), `routers/accounts.py` (khóa `shopee_uid_registry`, chặn `UNIQUE(spc_u)` cùng email, chặn `PATCH` sai `SPC_U`, AES-256-GCM cookie, response phẳng khớp `types.ts`).
  - Frontend: Nối hoàn chỉnh trang **`Tài khoản Shopee`** (`/accounts`, nhãn `Giỏ hàng`/`Khóa giỏ`, Drawer 5 tab, thêm/cập nhật/kiểm tra/đồng bộ tài khoản) & tab tra cứu/mở khóa UID trong `AdminPage`.
- **Test Cases bắt buộc (Backend + Chrome DevTools):**
  - `TC-3.1 (4 Nhóm Header — 0 lỗi 400/431)`: `check-live` & `sync` gọi đồng thời `sv.shopee.vn` (Nhóm 1 Signed) và `mall.shopee.vn`/`affiliate.shopee.vn` (Nhóm 2 Unsigned) → không gắn `af-ac-enc-dat` lên nhóm Unsigned, trả `200`, trừ chính xác vào `shopee_requests_used` (và chỉ tính `shopee_signs_used` cho nhóm Signed).
  - `TC-3.2 (Khóa cứng `SPC_U` — Khác Email, Cùng 1 Email & Race Condition Song Song)`:
    - Bắn đồng thời 2 request song song cùng thêm 1 `SPC_U` mới tinh → `pg_advisory_xact_lock` đảm bảo chỉ 1 request thành công, rút đúng 1 `prewarmed_profiles`, cookie mã hóa AES-256-GCM.
    - Chính `userA` thêm lại cùng Cookie đó với tên khác → bị chặn **`409 SHOPEE_UID_DUPLICATE_IN_WORKSPACE`**.
    - `userB` (email khác) thêm Cookie đó → bị chặn **`409 SHOPEE_UID_ALREADY_BOUND`** kèm `use***@test.local`.
  - `TC-3.3 (Chặn `PATCH` tráo UID, Hủy lịch khi Xóa acc & Cooldown 24h)`: `userA` sửa Cookie tài khoản A bằng Cookie chứa `SPC_U` của nick B → bị chặn **`409 SHOPEE_UID_MISMATCH`**. `userA` xóa acc → mọi `publish_jobs` đang chờ của acc đó tự hủy sang `CANCELLED`; `userB` thêm trong 24h bị `409 SHOPEE_UID_COOLDOWN`; `userA` thêm lại được ngay và tái dùng đúng `device_profile_name` cũ; Admin bấm `Release` → `userB` nhận được và vẫn giữ đúng `device_profile_name` cũ.
  - `TC-3.4 (UI Parity `Tài khoản Shopee`, Tab Thiết bị Read-Only & Đủ nút Drawer trên Chrome DevTools)`: Mở `/accounts`, thử `bulk-import`, `cookie` copy, `full-precheck`, `mcn-reply`, và mở đủ 5 tab Drawer → tab Thiết bị ở chế độ chỉ đọc (không có nút tự tạo/đổi profile), hiển thị khớp V2 Next, 0 lỗi Console, 0 request trùng.

---

### Pha 4 — Kênh TikTok, Thư viện Video, Tải MP4 0-Byte VPS & Trang `Kênh TikTok` + `Thư viện video`
- **Phạm vi code:**
  - Backend: `services/tiktok_crawler.py` (bám sát `api_docs_hub/tiktok/01..04`, dùng `follow_redirects=false` + đọc đủ mảng `set_cookies`, `QuotaGuard` ghi `tiktok_requests_used`), `routers/channels.py`, `routers/library.py` (phân trang server, mọi `video_id`/`product_id` kiểu `string`).
  - Frontend: Nối trang **`Kênh TikTok`** (`/tiktok/channels`) và **`Thư viện video`** (`/tiktok/videos`, đã bỏ bộ lọc `> 100K xem` và dropdown `Lượt xem`).
- **Test Cases bắt buộc (Backend + Chrome DevTools):**
  - `TC-4.1 (Quét kênh & 4 Set-Cookie + 302 Location)`: Thêm kênh TikTok thật → quét video & giỏ hàng TikTok Shop → ghi đúng số request vào `tiktok_requests_used` & `api_usage_ledger(provider='tiktok')`; refresh link `aweme/v1/play/` bắt đúng `302 Location` không tải MP4 qua WS; `video_id` 19 chữ số không bị làm tròn trên JS.
  - `TC-4.2 (Tải MP4 0-byte trên VPS)`: Bấm Tải MP4 trên UI → `ShopeeVideo.exe` tải về ổ đĩa PC, cập nhật `media_assets` & `local_status='DOWNLOADED'`, phát được Preview từ `:17890`, ổ đĩa VPS có 0 byte `.mp4`.
  - `TC-4.3 (Giới hạn kênh & UI Parity Chrome DevTools)`: Gói `free` cố thêm kênh thứ 4 bị chặn `429 CHANNEL_LIMIT_REACHED`; kiểm tra 2 trang trên Chrome DevTools 0 lỗi Console, 0 request trùng.

---

### Pha 5 — Ghép Sản Phẩm Shopee (`okhttp4_h2` + `redis-cache`), Video Mix Studio & Trang `Ghép sản phẩm` + `Studio`
- **Phạm vi code:**
  - Backend: `services/matcher_engine.py` (bám sát `api_docs_hub/product_search/01..03` qua **`okhttp4_h2`**, `commission/01..02` Unsigned, Pillow crop ảnh, cache trên **`redis-cache`** 20 phút), `routers/matching.py` (phân trang server 20 SP/trang), `routers/studio.py` (phân trang 20 video/trang, chặn cứng `409 ASSET_NOT_DOWNLOADED`).
  - Frontend: Nối trang **`Ghép sản phẩm`** (`/matching/search` — modal tìm kiếm + khoanh vùng crop ảnh + khóa tối đa 5 SP) và **`Video Mix Studio`** (`/studio` — tách `Chưa tải MP4`, preset CRUD, so sánh A/B `:17890`).
- **Test Cases bắt buộc (Backend + Chrome DevTools):**
  - `TC-5.1 (Phân trang nhẹ, H2 Search & `redis-cache` hit)`: `GET /api/v3/matching/table?page=1&page_size=20` trả `< 80 KB` trong `< 100 ms`; tìm sản phẩm Shopee qua `okhttp4_h2` thành công; tìm lại trong 20 phút trúng `redis-cache` (**0 lượt quota bị trừ**).
  - `TC-5.2 (Crop & Khóa tối đa 5 SP + 64-bit ID)`: Crop vùng ảnh tìm kiếm → chọn 5 SP (ID giữ nguyên string 64-bit) → chọn SP thứ 6 bị chặn sạch; F5 giữ nguyên đúng danh sách.
  - `TC-5.3 (Chặn Mix chưa tải & Mix thành công trên Chrome DevTools)`: Video `REMOTE` bấm Mix bị chặn `409 ASSET_NOT_DOWNLOADED`; video `DOWNLOADED` Mix thành công qua `ShopeeVideo.exe`, phát A/B preview mượt trên `:17890`.

---

### Pha 6 — Đăng & Lịch Shopee (Quota Ngày `D`), Chiến Dịch, Excel/Sheets, Hệ Thống & 4 Trang Cuối
- **Phạm vi code:**
  - Backend: `services/publish_executor.py` (8 API `video_upload/01..08` + `shop/01` + `signature/03`, state machine `CLAIMED → UPLOAD_RECEIPTED → PUBLISH_SENT → PUBLISHED / OUTCOME_UNKNOWN`, gọi PC từ ARQ `worker` qua `/internal/tunnel/dispatch`), `services/caption_builder.py`, `services/sheet_importer.py`, `workers/scheduler.py` (gọi `get_runnable_publish_jobs`, `recover_stale_running_publish_jobs`, `recover_stale_background_jobs`, `cleanup_expired_records`), `routers/publishing.py`, `routers/system.py` (Dashboard, `command-search` `unaccent_vi`, Logs, 39 Settings).
  - Frontend: Nối hoàn chỉnh 4 trang còn lại: **`Đăng & Lịch`** (`/publishing` — 4 tab), **`Tổng quan`** (`/`), **`Nhật ký`** (`/logs`), và **`Cài đặt`** (`/settings` — 6 nhóm 39 cài đặt).
- **Test Cases bắt buộc (Backend + Chrome DevTools):**
  - `TC-6.1 (Caption 0 lỗi `{hashtags}` & Quota theo ngày tương lai `D` chống lách xóa lịch sử)`: Auto-schedule chiến dịch và nhập Excel cho ngày mai `D+1` → kiểm tra trần `daily_publish_per_account` trên ngày `D+1`, **không trừ vào bộ đếm hôm nay**; acc 1 gói `vip1` đạt 5 bài/ngày (kể cả khi xóa bớt job `PUBLISHED` trong lịch sử) thì bài 6 vẫn bị chặn `429 PUBLISH_QUOTA_EXCEEDED`, hủy 1 bài `SCHEDULED` tự trả slot ngay, acc 2 vẫn lên lịch tới 5 bài bình thường; 100% caption sạch `≤ 150` ký tự.
  - `TC-6.2 (ARQ Worker hẹn giờ, Lease Heartbeat, Hết hạn VIP lúc chạy, `DRYRUN_OK` & `OUTCOME_UNKNOWN`)`: Đặt 1 job hẹn giờ → container `worker` tự bốc bằng `get_runnable_publish_jobs` (bỏ qua user bị `is_suspended=true`), gọi `ShopeeVideo.exe` qua `/internal/tunnel/dispatch` (có lease heartbeat) và bắn tiến độ lên Chrome qua `/internal/realtime/emit`; test `execute?dry_run=true` trả `DRYRUN_OK`; test job hẹn trước nhưng gặp hết hạn VIP lúc chạy → chuyển `FAILED (PLAN_EXPIRED)`; giả lập worker chết sau `PUBLISH_SENT` → `recover_stale_running_publish_jobs` chuyển `OUTCOME_UNKNOWN` và test đối soát thủ công qua `/outcome-review`; giả lập worker chết lúc `PREPARING_MIX` → `recover_stale_background_jobs` dọn sạch.
  - `TC-6.3 (Tìm không dấu, Excel/Sheets & Webhook SSRF Guard & 4 trang UI trên Chrome DevTools)`: Tìm `dam` trả về `Đầm`; import `.xlsx` báo đúng dòng lỗi ở preview; dán URL nội bộ (`http://127.0.0.1:8000` / `http://169.254.169.254`) vào Google Sheets import hoặc `test-webhook` bị chặn SSRF tức thì; test `prune-logs`; cả 4 trang mở mượt 0 lỗi Console, 0 request trùng.

---

### Pha 7 — Đóng Gói Production Oracle VPS, Stress Test 3 CPU & Nghiệm Thu Toàn Diện Chrome DevTools
- **Phạm vi code:**
  - Hoàn thiện `v3/docker-compose.yml` (đủ 8 container: `caddy`, `migrate`, `api`, `worker`, `signer-pool`, `postgres` `shm_size: 2g`, `redis-queue` `noeviction`, `redis-cache` `allkeys-lru`), `infra/caddy/Caddyfile` (chặn `/internal/*` 404), `infra/postgres/postgresql.conf` (`shared_buffers=2GB`), `infra/scripts/backup_pg.sh`, `v3/START_V3_LOCAL.bat` (CRLF chuẩn), `v3/README.md`.
- **Test Cases bắt buộc (Tester chạy Full-Screen `1920×1080` trên Chrome DevTools):**
  - `TC-7.1 (Zero Duplicate Requests & UI Parity 1:1 Toàn Bộ 9 Trang + Admin)`: Lướt vòng lặp toàn bộ 9 trang + Admin + mọi Modal/Drawer → tab Network chỉ bắn đúng 1 request/endpoint (dùng chung cache TanStack Query), **0 lỗi Console**, bố cục & từ ngữ thuần Việt chuẩn 1:1 V2 Next.
  - `TC-7.2 (End-to-End Từ DB Trắng)`: Đăng ký → verify OTP → login → Admin nâng `vip2` → ghép `ShopeeVideo.exe` → thêm acc Shopee (test `409` khác email, cùng email, và `PATCH` lệch UID) → thêm kênh TikTok → tải MP4 → ghép SP → Mix → lên lịch bài đăng → kiểm tra số đếm TikTok + Shopee khớp 100% trên Quota Modal & Admin.
  - `TC-7.3 (Bảo mật Hạ tầng & Isolation)`: Quét `/internal/tunnel/dispatch` qua cổng Caddy → trả `404`; xác nhận `postgres`, `redis-queue`, `redis-cache`, `signer-pool` không mở cổng ra host; xác nhận `api` & `worker` không có biến `MIGRATION_DATABASE_URL`.
  - `TC-7.4 (Mô phỏng Tải Oracle 3 CPU & Chống Evict ARQ)`: Chạy đồng thời ký + pre-warm profile (`signer-pool` khóa `cpus: "2.0"`) + đổ đầy `redis-cache` 512 MB trong khi lướt 9 trang Chrome và giữ job hẹn giờ trong `redis-queue` → API Web phản hồi `< 100 ms`, `redis-cache` xả mượt, `redis-queue` không mất 1 job nào.

---

## 3. Tiêu chuẩn Bằng Chứng Nghiệm Thu bắt buộc sau mỗi Pha (từ Pha 1 → Pha 7)

Mỗi pha chỉ được đánh dấu **`DONE`** khi báo cáo nghiệm thu đính kèm đủ **4 loại bằng chứng kiểm chứng được**:
1. **Lệnh & Output Backend / Desktop:** `pytest` (và `go test ./...` với Pha 2/7) ghi rõ số test PASS/FAIL cho từng nhóm Functional, Security 401/RLS/`SECURITY DEFINER`, Quota 429, UID Lock 409.
2. **Lệnh & Output Frontend:** Log sinh `schema.d.ts` khớp 100% `/openapi.json`, kèm `tsc --noEmit`, `vitest`, `vite build` xanh 100%.
3. **Log Chrome DevTools thực tế:** Danh sách Network requests (không trùng lặp, đúng mã HTTP), Console `0 errors`, và xác nhận UI khớp V2 Next.
4. **Bảng đối chiếu Test Case (`TC-x.y`):** Trạng thái `PASS / FAIL` của Tester độc lập trước khi chuyển pha kế tiếp.
