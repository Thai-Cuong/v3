> **[LEGACY / SUPERSEDED BY DOC 13–15]** Tài liệu đặc tả gốc V3 Baseline — chỉ giữ để tham chiếu lịch sử. Mọi chuẩn kiến trúc, DB schema, phân quyền Admin và kiểm thử hiện hành lấy bộ **Design Lock v2.2 (`docs/13`–`15`)** làm chuẩn cao nhất.

# 12 — Wave 8: Kiến Trúc Phòng Thủ 5 Trụ Cột (Chống Biến Web Thành API, Chống Replay, Bỏ Trừ Quota TikTok & Quản Trị Gói Nâng Cao)

> **Mã Wave:** `WAVE-8-SECURITY-FAIRUSE-AND-ADMIN-PLANS`  
> **Tiền đề triển khai:** Chạy sau khi hoàn tất đợt Port Giao Diện Chuẩn 1:1 (`docs/11_UI_TRUE_PORT_AND_FIXES_SPEC.md`).  
> **Tư duy kiến trúc:** Triển khai đồng bộ **5 Trụ cột phòng thủ thống nhất** (không vá rời rạc từng endpoint).  
> **Thay đổi CSDL:** 1 migration gọn duy nhất (`002_plans_fairuse_and_user_overrides.py`) thêm đúng **2 cột JSONB an toàn** (`plans.extra_limits_json` và `users.custom_limits_json`, `DEFAULT '{}'::jsonb`), giữ nguyên 100% 30 bảng, 24 `FORCE RLS`, và 10 hàm `SECURITY DEFINER`.

---

## 1. Mục Tiêu Cốt Lõi

1. **Chống biến web thành API thuê ngoài cho cả TikTok LẪN Shopee** (*Workflow-Bound API*) — bịt kín cả việc rút link MP4 TikTok lẫn việc gửi ảnh/ID Shopee tự do để dùng ké Qiling Signer hoặc cào ảnh/hoa hồng Shopee.
2. **Bỏ hẳn việc trừ hạn mức ngày (`daily_api_units_limit`) vào lượt quét TikTok** (khách thật dùng thoải mái, chỉ trừ quota vào thứ thực sự tốn CPU VPS là **Shopee Search/Sign/Sync/Publish**), thay bằng **3 chốt Fair-Use theo gói trên Redis** bảo vệ CPU & ổ đĩa VPS Oracle.
3. **Khép kín bảo mật phiên & chống Replay Request bằng 1 lớp Middleware duy nhất trên Redis** (`Nonce + Timestamp`, Rate-limit phân tầng, hủy `jti` tức thì khi Đăng xuất/Đổi MK/Khóa tài khoản, thu hồi toàn bộ phiên khi phát hiện replay Refresh Token).
4. **Nâng cấp Quản trị Gói dịch vụ & Cảnh báo lạm dụng trên `AdminPage`:** cho **Tạo gói mới**, chỉnh đầy đủ cả thông số gói lẫn thông số Fair-Use TikTok, **tùy chỉnh/tăng riêng hạn mức cho từng khách hàng cụ thể (`custom_limits`)**, và hiển thị **cờ cảnh báo tài khoản có dấu hiệu lạm dụng API**.

---

## 2. Đặc Tả Chi Tiết 5 Trụ Cột

### Trụ Cột 1 — API Gắn Chặt Luồng Sản Phẩm (*Workflow-Bound API*)

Nguyên tắc cứng: **Mọi endpoint gọi ra TikTok hoặc Shopee chỉ được phục vụ dữ liệu thuộc kho/quy trình của chính user đó trong DB — KHÔNG nhận đầu vào rời rạc từ bên ngoài.**

1. **Luồng TikTok — Ẩn hoàn toàn link MP4 thô & Xem trước bằng trình phát chính chủ:**
   - File: `v3/backend/app/schemas/library.py`, `v3/backend/app/routers/library.py`, `v3/frontend/src/components/ui/layout.tsx`, `v3/frontend/src/pages/LibraryPage.tsx`.
   - Xóa hoàn toàn `play_url` và `play_api_url` khỏi JSON trả về trình duyệt ở `LibraryVideoItem` (`GET /api/v3/library/videos`) và `RefreshVideoUrlResponse` (`POST /api/v3/library/videos/{id}/refresh-url`) — thay bằng cờ `has_playable_url: bool`, giữ `cover_url` và `refreshed_via`.
   - Link tải MP4 chỉ lưu kín trong PostgreSQL và được Backend đẩy trực tiếp qua WebSocket `/ws/desktop` xuống `ShopeeVideo.exe` để tải thẳng vào PC khách.
   - **Xem trước video chưa tải (`REMOTE`) trên `VideoPreviewModal`:** Nhúng trình phát `iframe` chính chủ TikTok (`https://www.tiktok.com/player/v1/{video_id}`) kèm nút mở trang gốc `https://www.tiktok.com/@{handle}/video/{video_id}` (0 tốn băng thông VPS, 0 lộ link tải MP4 không logo). Khi video đã tải/đã Mix (`localAssetId` sẵn trên PC), ưu tiên phát tệp MP4 thật từ `ShopeeVideo.exe`.
   - Giữ khóa cứng `egress_mode = "pc_tunnel"` cho mọi lệnh TikTok (không fallback về IP VPS; không mở API tải theo link video lẻ bất kỳ).
2. **Luồng Shopee (`Matching`, `PDP`, `Commission`) — Chặn biến VPS Qiling thành API ngoài:**
   - File: `v3/backend/app/routers/matching.py`, `v3/backend/app/schemas/matching.py`.
   - `POST /api/v3/matching/detect-boxes` và `POST /api/v3/matching/search`: **BẮT BUỘC phải cung cấp `tiktok_product_id` hoặc `video_id` thuộc quyền sở hữu của user trong PostgreSQL** (xóa quyền truyền `image_url` / `image_b64` rời rạc từ ngoài để tìm ảnh chùa; vẫn giữ `keyword` chỉnh sửa tay khi gắn cùng `tiktok_product_id` hợp lệ đang mở).
   - `GET /api/v3/matching/shopee-item/{shop_id}/{item_id}/images` *(chỉ dùng MD5 thuần Python `if-none-match-`, 0 Qiling)*:
     - **BẮT BUỘC `(shop_id, item_id)` phải đang tồn tại trong bảng `shopee_products` của chính user đó** (tức đã từng xuất hiện trong kết quả ghép của họ — không cho gõ bừa ID bất kỳ để cào Shopee).
     - **Miễn trừ quota Qiling đắt tiền** cho nút *Soi ảnh* (vì không tốn Qiling và ~95% hit DB/cache), chỉ áp dụng **rate-limit nhẹ 30 lượt live/phút trên Redis** + ghi thống kê.
   - `POST /api/v3/matching/refresh-commissions`: chỉ cho làm mới hoa hồng cho các cặp `(shop_id, item_id)` đang tồn tại trong `shopee_products` của chính user đó (bỏ qua hoặc trả 403/422 nếu truyền ID ngoài kho).

---

### Trụ Cột 2 — Bỏ Trừ Quota Request TikTok + 3 Chốt Fair-Use Theo Gói (Trên Redis)

1. **Tách Quota trong `v3/backend/app/core/quota.py`:**
   - Trong `QuotaGuard.reserve_api_unit(...)`:
     - Khi `provider == "tiktok"`: vẫn ghi `tiktok_requests_used` vào `usage_daily` & `api_usage_ledger` (phục vụ thống kê Admin), **KHÔNG kiểm tra và KHÔNG trừ vào `daily_api_units_limit`**!
     - Khi `provider == "shopee"`: kiểm tra `shopee_used + units > effective.daily_api_units_limit` (chỉ tính lượt gọi Shopee, không cộng dồn `tiktok_used`).
   - Cập nhật nhãn UI trên Modal Hạn mức (`ShellModals.tsx`) và `AdminPage.tsx`: đổi *"Lượt gọi TikTok + Shopee / ngày"* → **`Lượt gọi Shopee / ngày`**, kèm dòng chú thích gọn *"Quét TikTok: Không giới hạn theo gói (có bảo vệ chống spam)"*.
2. **3 Chốt Fair-Use TikTok trên `redis-queue` (trong `v3/backend/app/routers/channels.py`):**
   - **Chốt 1 — Trần số kênh TikTok thêm mới mỗi ngày (`max_new_channels_per_day`, xóa kênh KHÔNG hoàn lượt):** đếm tại `tiktok_new_ch:{user_id}:{vn_today}` (TTL 48h) trên `create_channel` & `bulk_import_channels`. Vượt trần trả `429 CHANNEL_DAILY_CREATE_LIMIT` → chặn chết chiêu *"Thêm → Quét → Xóa → Thêm kênh khác"* cho người lạ.
   - **Chốt 2 — Cooldown quét lại cùng 1 kênh (`tiktok_crawl_cooldown_sec`):** key `crawl_cd:{user_id}:{channel_id}` (mặc định 60–180s tùy gói; `user.role == 'admin'` được miễn cooldown).
   - **Chốt 3 — Phanh lượt quét TikTok tối đa mỗi giờ (`tiktok_crawls_per_hour`):** key `crawl_hr:{user_id}:{YYYYMMDDHH}` (mặc định: Free `10`, VIP 1 `20`, VIP 2 `40`, VIP 3 `60`) → bảo vệ CPU `uvloop` & dung lượng PG16 trên VPS Oracle.

---

### Trụ Cột 3 — Lớp `SecurityGuardMiddleware` Thống Nhất: Chống Replay, Rate-Limit Phân Tầng & Thu Hồi Phiên Tức Thì

1. **1 lớp Middleware thống nhất (`v3/backend/app/core/security_guard.py`, gắn vào `main.py`) + `v3/frontend/src/api/client.ts`:**
   - **Chống Replay cho mọi lệnh ghi (`POST`, `PUT`, `PATCH`, `DELETE`):**
     - `frontend/src/api/client.ts` tự gắn 2 header trên mọi lệnh ghi: `X-Request-Id` (`crypto.randomUUID()`) và `X-Request-Timestamp` (UTC Unix giây).
     - Backend kiểm tra khi có header (và bắt buộc chặt khi `ANTI_REPLAY_STRICT=true` ở staging/production; miễn trừ `/api/v3/auth/refresh`, `/api/v3/desktop/pair/exchange`):
       - Lệch giờ `> ±90` giây → `400 REQUEST_TIMESTAMP_EXPIRED`.
       - `Redis SET replay:{scope}:{request_id} 1 NX EX 180`: nếu đã tồn tại → **`409 REPLAY_DETECTED`** (tương thích hoàn toàn với `Idempotency-Key` khi retry hợp lệ bằng `X-Request-Id` mới).
   - **Rate-Limit phân tầng trên `redis-queue`** (áp dụng thống nhất qua Middleware/dependency cho toàn bộ các router nghiệp vụ vốn đang 0 rate-limit):
     - Nhóm Auth & Pair-code: giữ nguyên giới hạn chặt hiện có.
     - Nhóm Shopee nặng (`matching/search`, `matching/detect-boxes`, `matching/bulk-auto`): tối đa `30 req/phút/user`.
     - Nhóm PDP ảnh live (`matching/shopee-item/.../images` khi miss DB/cache): tối đa `30 req/phút/user`.
     - Nhóm Thao tác hàng loạt (`accounts/{id}/videos/bulk-delete`, `publishing/jobs/batch`, `downloads`, `studio/apply-bulk`): tối đa `15 req/phút/user`.
2. **Hủy tức thì `Access Token` (`jti` Blacklist trên `redis-queue`):**
   - Trong `auth.py` (Đăng xuất, Đổi mật khẩu, Đặt lại mật khẩu) và `admin.py` (Admin khóa tài khoản `is_suspended=True`): ghi `revoked_jti:{jti}` (TTL = thời gian còn lại ≤ 15p) và `user_tokens_revoked_before:{user_id} = now_ts` (TTL 20p).
   - `get_current_user` kiểm tra nhanh trên Redis (< 1ms) → từ chối `401` ngay lập tức, đóng sạch cửa sổ 15 phút sống sót của token cũ.
3. **Refresh Token Reuse Detection nâng cao (`auth.py`):**
   - Khi nhận 1 `refresh_token` đã có `rotated_at IS NOT NULL` và quá cửa sổ grace: thu hồi (`revoked_at = NOW()`) **toàn bộ `user_sessions`** của `user_id` đó, ngắt WS Web & Desktop, ghi `ActivityEvent` mức `WARNING` (cảnh báo nghi vấn lộ phiên), trả `401`.

---

### Trụ Cột 4 — Bảo Vệ Đường Ống Desktop (`ShopeeVideo.exe`)

1. **Khóa 1 kết nối WebSocket sống / 1 `machine_id` (`v3/backend/app/services/tunnel_hub.py`):**
   - Khi cùng `(user_id, machine_id)` mở kết nối mới tới `/ws/desktop`, chủ động đóng gọn kết nối WebSocket cũ (`close(code=4009, reason="Replaced by newer session")`) để 1 `device_token` không thể bị nhân bản treo song song nhiều tiến trình.
2. **Ghi chú quy trình đóng gói phát hành Production (`v3/desktop/`):**
   - Bổ sung script build phát hành `v3/infra/scripts/build_desktop_release.ps1` (hỗ trợ `garble` nếu đã cài, fallback `go build -trimpath -ldflags "-s -w -H=windowsgui -X svs/desktop/internal/config.DefaultServerURL=..."`) để chống dịch ngược tên hàm/struct khi phân phối thương mại.

---

### Trụ Cột 5 — Quản Trị Gói Dịch Vụ, Hạn Mức Riêng Từng Khách & Cảnh Báo Lạm Dụng (`AdminPage`)

1. **Migration duy nhất `v3/backend/migrations/versions/002_plans_fairuse_and_user_overrides.py`:**
   - Thêm 2 cột JSONB:
     - `plans.extra_limits_json JSONB NOT NULL DEFAULT '{}'::jsonb`
     - `users.custom_limits_json JSONB NOT NULL DEFAULT '{}'::jsonb`
   - Seed mặc định `plans.extra_limits_json` cho 4 gói hiện có:
     - `free`: `{"max_new_channels_per_day": 3, "tiktok_crawl_cooldown_sec": 180, "tiktok_crawls_per_hour": 10}`
     - `vip1`: `{"max_new_channels_per_day": 10, "tiktok_crawl_cooldown_sec": 180, "tiktok_crawls_per_hour": 20}`
     - `vip2`: `{"max_new_channels_per_day": 25, "tiktok_crawl_cooldown_sec": 120, "tiktok_crawls_per_hour": 40}`
     - `vip3`: `{"max_new_channels_per_day": 50, "tiktok_crawl_cooldown_sec": 60, "tiktok_crawls_per_hour": 60}`
   - `QuotaGuard.resolve_effective_plan(session, user)` tự động hợp nhất `Plan` + `Plan.extra_limits_json` + `User.custom_limits_json` (nếu user có override hợp lệ `> 0` ở trường nào thì áp dụng giá trị override đó; khi VIP hết hạn `plan_expired=True` thì rơi về giới hạn `free`).
2. **Backend Admin APIs (`v3/backend/app/routers/admin.py` & `schemas/admin.py`):**
   - **`POST /api/v3/admin/plans`** (MỚI): Tạo gói dịch vụ mới (`code`, `display_name`, 5 giới hạn chính, giá tháng, `is_active`, và 3 thông số Fair-Use TikTok).
   - **`PATCH /api/v3/admin/plans/{code}`** (MỞ RỘNG): Sửa được toàn bộ các thông số chính + 3 thông số Fair-Use TikTok, áp dụng tức thì.
   - **`PATCH /api/v3/admin/users/{user_id}/plan`** (MỞ RỘNG): Thêm `custom_limits` (cho phép tăng/chỉnh riêng: `max_shopee_accounts`, `daily_publish_per_account`, `daily_api_units_limit`, `max_tiktok_channels`, `max_desktop_devices`, `max_new_channels_per_day`, `tiktok_crawls_per_hour`) và `clear_custom_limits: bool = False`.
   - **Cờ cảnh báo lạm dụng (`abuse_flags[]` trên `GET /api/v3/admin/users`):** tổng hợp nhẹ từ Redis/DB (đánh dấu cảnh báo nếu trong ngày user có: bị chặn `REPLAY_DETECTED` / rate-limit `>= 5` lần, tạo mới kênh chạm trần ngày, hoặc gọi `>= 50` lượt tìm kiếm Shopee nhưng `0` bài đăng trong 7 ngày gần nhất).
3. **Frontend `AdminPage.tsx` (100% đồng bộ phong cách tối giản `shopee-video-studio`):**
   - **Tab `Gói dịch vụ`:** Nút **`+ Tạo gói mới`**, bảng hiện đủ thông số chính + kênh mới/ngày, Modal Tạo/Sửa gói chia 2 nhóm rõ ràng (*Thông số gói* & *Bảo vệ chống lạm dụng TikTok*).
   - **Modal `Thiết lập tài khoản` (Tab `Người dùng`):** Dropdown chọn gói **load động 100% từ `/api/v3/admin/plans`** + khu vực thu gọn **`Tùy chỉnh hạn mức riêng cho khách này`** (để trống = dùng theo gói; có nút *"Đặt lại về mặc định gói"*).
   - **Bảng `Người dùng`:** Hiện nhãn gọn *"Hạn mức riêng"* (nếu có override) và badge cảnh báo vàng/đỏ *"Cần chú ý"* (kèm tooltip lý do) khi `abuse_flags` không rỗng.

---

## 3. Ma Trận Kiểm Thử Nghiệm Thu (`TC-W8.1` → `TC-W8.10`)

| Mã TC | Kịch bản kiểm chứng bắt buộc | Điều kiện ĐẠT |
| :---: | :--- | :--- |
| **TC-W8.1** | `GET /library/videos` & `POST /refresh-url` **không trả** `play_url`/`play_api_url`; lệnh tải MP4 xuống `ShopeeVideo.exe` vẫn hoạt động; `VideoPreviewModal` hiển thị trình phát `iframe` TikTok cho video chưa tải và `<video>` PC cho video đã tải. | Pytest + Vitest + Chrome DevTools PASS. |
| **TC-W8.2** | `POST /matching/search` & `/detect-boxes` từ chối request truyền `image_url`/`image_b64` rời rạc không gắn `tiktok_product_id`/`video_id` của user; `GET /matching/shopee-item/{shop_id}/{item_id}/images` & `POST /refresh-commissions` từ chối ID ngoài `shopee_products` của user; nút *Soi ảnh* không trừ `daily_api_units_limit` nhưng có rate-limit 30/phút. | Pytest PASS 100% (kèm 2-tenant FORCE RLS). |
| **TC-W8.3** | Quét kênh TikTok **không trừ** `daily_api_units_limit` (vẫn ghi `tiktok_requests_used`), trong khi gọi Shopee Search/Sign trừ đúng `daily_api_units_limit` và trả `429` khi vượt hạn mức. | Pytest PASS 100%. |
| **TC-W8.4** | Tạo kênh vượt `max_new_channels_per_day` (kể cả sau khi đã xóa kênh cũ) → `429`; quét lại cùng kênh trong cooldown → bị chặn (Admin được bỏ qua); vượt `tiktok_crawls_per_hour` → `429`. | Pytest PASS 100%. |
| **TC-W8.5** | Gửi lại y nguyên request `POST` có cùng `X-Request-Id` → `409 REPLAY_DETECTED`; gửi `X-Request-Timestamp` lệch > 90s → `400 REQUEST_TIMESTAMP_EXPIRED`; retry có `Idempotency-Key` kèm `X-Request-Id` mới vẫn hoạt động bình thường. | Pytest PASS 100%. |
| **TC-W8.6** | Đăng xuất / Đổi mật khẩu / Admin khóa tài khoản → `access_token` cũ bị từ chối `401` ngay lập tức qua Redis `jti` blacklist. | Pytest PASS 100%. |
| **TC-W8.7** | Replay `refresh_token` cũ sau cửa sổ grace → toàn bộ `user_sessions` của user đó bị `revoked_at` ngay lập tức + ghi `ActivityEvent` cảnh báo. | Pytest PASS 100%. |
| **TC-W8.8** | Cùng `(user_id, machine_id)` nối mới vào `/ws/desktop` tự đóng kết nối cũ (`4009`). | Pytest WS PASS 100%. |
| **TC-W8.9** | Migration `002` chạy sạch bằng `postgresql+psycopg://` (upgrade + downgrade + upgrade); Admin tạo gói mới (`POST /admin/plans`), chỉnh thông số gói + Fair-Use, gán `custom_limits` riêng cho 1 user → `QuotaGuard` áp dụng tức thì cho đúng user đó và không ảnh hưởng user khác cùng gói; `abuse_flags` kích hoạt đúng. | Pytest PG16 RLS PASS 100%. |
| **TC-W8.10** | Xuất lại OpenAPI (`export_openapi.py` + `generate_openapi_ts.ps1`), `pytest -m "not qiling_slow"`, `tsc --noEmit`, `vitest run`, `vite build`, `static_audit.py` xanh 100% + kiểm tra thực tế trên Chrome DevTools (Tab `Gói dịch vụ`, nút `+ Tạo gói mới`, Modal `Tùy chỉnh hạn mức riêng`, `VideoPreviewModal` iframe TikTok, không lỗi console/5xx). | Toàn bộ cổng xanh 100%. |
