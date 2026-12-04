> **[LEGACY / SUPERSEDED BY DOC 13–15]** Tài liệu đặc tả gốc V3 Baseline — chỉ giữ để tham chiếu lịch sử. Mọi chuẩn kiến trúc, DB schema, phân quyền Admin và kiểm thử hiện hành lấy bộ **Design Lock v2.2 (`docs/13`–`15`)** làm chuẩn cao nhất.

# 06 — Đặc Tả API Chuẩn Duy Nhất (`/api/v3`), 4 Nhóm Header Shopee, Internal RPC & WebSocket

## 1. Quy chuẩn chung của REST API V3

1. **Một tiền tố công khai duy nhất:** `/api/v3/...` — cấm mọi route alias lặp kiểu `/api/v2/studio/...` song song `/api/v2/...`.
2. **Tương thích phẳng 1:1 với UI `v2/frontend-next/src/shared/types.ts` (không phá 9 trang giao diện):**
   - Trong PostgreSQL lưu gọn bằng JSONB (`permissions_json`, `finance_json`, `perf_30d_json`), nhưng **Pydantic Response Model** (`AccountResponse`, `ChannelResponse`...) xuất **phẳng đúng tên trường chuẩn của `types.ts`** (`can_post_video`, `can_attach_cart`, `orders_30d`, `tax_status`, `mcn_status`, `custom_overrides`...), giữ quy ước `NULL = kế thừa user_settings`, và **chỉ dọn bỏ các tên trùng thừa** (như bỏ `status` trùng `cookie_status`, bỏ `profile_name` trùng `device_profile`, bỏ `shopee_item_id` trùng `item_id`).
3. **Khóa cứng bẫy số nguyên 64-bit trên JavaScript (`Number.MAX_SAFE_INTEGER = 2^53 - 1`):**
   - Mọi ID số nguyên lớn từ hệ thống ngoài (**`video_id`, `product_id`, `item_id`, `shop_id`, `post_id`, `spc_u`, `affiliate_id`**) khi truyền qua JSON REST API và WebSocket **BẮT BUỘC kiểu `string`** (`str` trong Pydantic).
   - Chỉ ép sang số nguyên `int` (64-bit) ở tầng Python nội bộ (`services/publish_executor.py`, `services/shopee_gateway.py`) ngay lúc dựng JSON body gửi sang Shopee (`biz/post/create`...).
4. **Nguồn đặc tả API ngoài bắt buộc tuân thủ 100%:** Mọi lời gọi Shopee & TikTok trong `v3/backend/app/services/` phải bám sát [D:\APP\MinShopee\api_docs_hub\README.md](file:///D:/APP/MinShopee/api_docs_hub/README.md). Cấm tuyệt đối `creator.shopee.vn` hoặc dịch vụ trung gian bên thứ 3.
5. **Chuẩn JSON Lỗi thống nhất (`app/core/errors.py`):**
   ```json
   {
     "error": {
       "code": "SHOPEE_UID_ALREADY_BOUND",
       "message": "Tài khoản Shopee (UID 8003605475) đã được liên kết với email ngu***@gmail.com...",
       "details": {
         "spc_u": "8003605475",
         "owner_email_masked": "ngu***@gmail.com"
       },
       "request_id": "req_01j..."
     }
   }
   ```
   **Bảng mã lỗi nghiệp vụ chuẩn:**
   - `401 UNAUTHORIZED` / `TOKEN_EXPIRED` — Chưa đăng nhập hoặc JWT hết hạn.
   - `403 EMAIL_NOT_VERIFIED` / `ACCOUNT_SUSPENDED` / `ADMIN_REQUIRED` / **`PLAN_EXPIRED`** — Chưa xác nhận email, bị khóa, thiếu quyền Admin, hoặc gói VIP hết hạn vượt trần `free`.
   - `409 SHOPEE_UID_ALREADY_BOUND` — UID Shopee đã thuộc email khác (kèm `owner_email_masked`).
   - `409 SHOPEE_UID_DUPLICATE_IN_WORKSPACE` — Chính người dùng hiện tại đã thêm UID Shopee này rồi (chặn lách nhân đôi lượt đăng trên cùng 1 Email).
   - `409 SHOPEE_UID_MISMATCH` — Dán Cookie của UID khác vào tài khoản Shopee hiện có khi `PATCH /accounts/{id}`.
   - `409 SHOPEE_UID_COOLDOWN` — UID Shopee vừa bị gỡ khỏi email khác, đang trong cooldown 24h (kèm `cooldown_until`).
   - `409 ASSET_NOT_DOWNLOADED` — Cố Mix video có `local_status == 'REMOTE'` chưa tải MP4 về PC.
   - `429 API_QUOTA_EXCEEDED` — Hết hạn mức `tiktok_requests_used + shopee_requests_used` trong ngày (`details`: `tiktok_used`, `shopee_used`, `limit`, `reset_at`, `plan_expired`).
   - `429 PUBLISH_QUOTA_EXCEEDED` — Hết lượt đăng bài của tài khoản Shopee đó trong ngày `target_date` (`details`: `account_id`, `target_date`, `used`, `limit`, `reset_at`).
   - `429 ACCOUNT_LIMIT_REACHED` / `CHANNEL_LIMIT_REACHED` / `DEVICE_LIMIT_REACHED` — Chạm trần số acc/kênh/PC của gói hiệu lực.
   - `422 VALIDATION_ERROR` — Dữ liệu đầu vào sai schema Pydantic.

---

## 2. Bảng Phân Loại 4 Nhóm Header Shopee (Bắt buộc bám sát `v2/server/internal/shopee/headers.go`)

> **CẢNH BÁO NGHIÊM TRỌNG:** Gắn chữ ký Qiling (`af-ac-enc-dat` ~24 KB) lên nhóm **Unsigned Mobile** hoặc **VOD** sẽ bị Nginx Shopee chặn ngay với **`HTTP 400 Request Header Or Cookie Too Large` / `431`**. Tuyệt đối giữ nguyên chữ hoa/thường tên header (raw wire casing) và luôn gửi `x-sap-type: Set-Cookie` (không bao giờ gửi `X-SAP-Type: 1`).

| # | Nhóm Header (`shopee_headers.py`) | Domain / Endpoint áp dụng | Ký Qiling (`signer-pool`)? | Chế độ TLS (`tls_profile`) | Đặc tả chính |
| :-: | :--- | :--- | :-: | :-: | :--- |
| **1** | **Signed Mobile Headers** | `sv.shopee.vn/*` (trừ Search), `live.shopee.vn/*` | **CÓ** (`sign_request`) | `okhttp4_h1` | `User-Agent: okhttp/3.12.4 app_type=1 platform=native_android os_ver={sdk} appver=38527`, `x-sap-type: Set-Cookie`, `client-info`, Cookie Whitelist + `appver=38527`, gắn nguyên bản chữ ký (`x-sap-ri`, `af-ac-enc-dat`, 4 hex 8 ký tự) |
| **2** | **Unsigned Mobile Headers** | `mall.shopee.vn/api/v4/account/basic/get_account_info`, `mall.shopee.vn/api/v4/notification/*`, `affiliate.shopee.vn/api/v3/*` | **KHÔNG** *(CẤM ký!)* | `okhttp4_h1` | Giống Mobile headers nhưng **KHÔNG gắn `af-ac-enc-dat`**, **KHÔNG gắn Web `Origin`/`Referer`**; riêng `affiliate.shopee.vn` dùng `User-Agent: Android app Shopee appver=38527 ...` + `Affiliate-Program-Type: 1` |
| **3** | **VOD Upload Headers** | `api-quic.mms.shopee.vn/uploadapi/api/v1/vod/*` (`preupload`, `reportupload`) | **KHÔNG** | `okhttp4_h1` | Tối giản đúng `video_upload/04` & `06`: `User-Agent: okhttp/3.12.4 app_type=1 os_ver={sdk} appver=38527`, `Content-Type: application/json; charset=utf-8`, `Client-Request-Id`, Cookie gốc tối giản |
| **4** | **Search Headers (H2)** | `product_search/01` (`bbox`), `02` (`image_search`), `03` (`unisearch`) | **CÓ** (`sign_request`) | **`okhttp4_h2`** *(bắt buộc HTTP/2!)* | `User-Agent: okhttp/4.12.0`, `X-API-SOURCE: rn`, Cookie Whitelist + `appver=38338`, `x-csrftoken`, header chuyên biệt (`x-search-entrance: camera` cho `image_search`...), kèm chữ ký Qiling |

> **Quy tắc tính Quota:** Mọi request thuộc **cả 4 nhóm trên** đi qua `ShopeeGateway.request()` đều tính **`+1` vào `shopee_requests_used`** (với cơ chế **Reserve & Refund**; miễn phí nếu trúng `redis-cache`). Các request thuộc Nhóm 1 và Nhóm 4 đồng thời ghi nhận thêm `+1` vào cột giám sát kỹ thuật `shopee_signs_used` (`is_signed = true`).

---

## 3. Danh mục đầy đủ REST API Chuẩn V3

### Nhóm 1 — Hệ thống & Sức khỏe (`health.py`)
| Method & Path | Quyền | Quota | Mô tả |
| :--- | :-: | :-: | :--- |
| `GET /healthz` | Public | 0 | Liveness probe cho Docker/Caddy (không ping DB) |
| `GET /api/v3/health` | Public (cache RAM 5s) | 0 | Trạng thái `ok`, `version`, `postgres_ok`, `redis_queue_ok`, `redis_cache_ok`, `signer_ok` (cache 5s chống DDoS ping DB/Signer, không lộ stack trace) |
| `GET /api/v3/desktop/download-info` | Public | 0 | Phiên bản & URL tải `ShopeeVideo.exe` |

### Nhóm 2 — Xác thực & Tài khoản Người dùng (`auth.py`)
| Method & Path | Quyền | Quota | Mô tả |
| :--- | :-: | :-: | :--- |
| `POST /api/v3/auth/register` | Public (RL 5/h/IP) | 0 | Đăng ký Email + Mật khẩu + Họ tên → gán gói `free`, tạo OTP 6 số (hủy mã cũ) + gửi Email |
| `POST /api/v3/auth/verify-email` | Public (RL 5/15p/email+IP) | 0 | Xác nhận Email bằng `email` + `code`/`token` (sai ≥ 5 lần tự hủy OTP) → bật `email_verified = true` |
| `POST /api/v3/auth/resend-verification` | Public (RL 1/60s/email) | 0 | Gửi lại mã xác nhận Email (tự hủy OTP cũ) |
| `POST /api/v3/auth/login` | Public (RL 5 sai khóa 15p) | 0 | Đăng nhập Email + Mật khẩu → trả `access_token`, `user`, `quota` + set HttpOnly cookie `svs_refresh` |
| `POST /api/v3/auth/refresh` | Cookie `svs_refresh` | 0 | Gọi `lookup_user_session_by_hash`, hỗ trợ 5s grace window qua `rotated_at`, cấp `access_token` mới & xoay cookie |
| `POST /api/v3/auth/logout` | Cookie / JWT | 0 | Đặt `revoked_at = NOW()` (giữ `rotated_at = NULL`), xóa cookie |
| `GET /api/v3/auth/me` | JWT | 0 | Trả `user` + `quota` đầy đủ (`effective_plan`, `plan_expired`, `daily_publish_per_account`, `tiktok_requests_used`, `shopee_requests_used`, `daily_api_units_limit`, số acc/kênh/PC) |
| `POST /api/v3/auth/change-password` | JWT | 0 | Đổi mật khẩu, thu hồi các phiên khác |
| `POST /api/v3/auth/forgot-password` | Public (RL 1/60s/email, 10/h/IP) | 0 | Gửi mã/link reset mật khẩu 15 phút về Email (tự hủy mã cũ, response trung tính chống dò email) |
| `POST /api/v3/auth/reset-password` | Public (RL 5/15p/email+IP) | 0 | Đặt mật khẩu mới (sai ≥ 5 lần tự hủy OTP), thu hồi 100% phiên cũ, **bảo toàn toàn bộ dữ liệu workspace** |
| `POST /api/v3/auth/ws-ticket` | JWT | 0 | Cấp vé dùng 1 lần (lưu trên `redis-queue` TTL 30s) để mở `/ws/web` |

### Nhóm 3 — Quản trị Admin (`admin.py`)
| Method & Path | Quyền | Quota | Mô tả |
| :--- | :-: | :-: | :--- |
| `GET /api/v3/admin/users` | Admin | 0 | Danh sách user kèm gói, hạn VIP, số acc Shopee, `tiktok_requests_used`, `shopee_requests_used`, `shopee_signs_used` *(chạy qua hàm `admin_list_users_overview` `SECURITY DEFINER`)* |
| `PATCH /api/v3/admin/users/{user_id}/plan` | Admin | 0 | Gán gói `free / vip1 / vip2 / vip3`, `plan_expires_at`, hoặc `is_suspended` *(khi `is_suspended = true`: thu hồi ngay mọi `user_sessions` + ngắt tức thì `/ws/desktop` & `/ws/web`)* |
| `GET /api/v3/admin/usage` | Admin | 0 | Thống kê từ `usage_daily` & `api_usage_ledger` theo ngày / user / provider / `is_signed` *(chạy qua hàm `admin_get_usage_summary` `SECURITY DEFINER`)* |
| `GET /api/v3/admin/shopee-uids` | Admin | 0 | Tra cứu `spc_u → email đầy đủ + device_profile_name + cooldown_until` |
| `POST /api/v3/admin/shopee-uids/{spc_u}/release` | Admin | 0 | Mở khóa / gỡ cooldown để chuyển chủ UID (giữ nguyên `device_profile_name`; archive acc cũ & hủy `publish_jobs` đang chờ sang `CANCELLED` dưới `with_tenant_tx(old_owner_id)`) |
| `GET /api/v3/admin/plans` & `PATCH /api/v3/admin/plans/{code}` | Admin | 0 | Xem/chỉnh thông số giới hạn từng gói cước *(cập nhật qua hàm `admin_update_plan` `SECURITY DEFINER`)* |

### Nhóm 4 — Ghép nối & Quản lý Máy tính (`desktop.py`)
| Method & Path | Quyền | Quota | Mô tả |
| :--- | :-: | :-: | :--- |
| `POST /api/v3/desktop/pair-code` | JWT (RL 15/p) | 0 | Tạo mã 8 ký tự lưu vào **`redis-queue` (TTL 5 phút)** + `deep_link` |
| `POST /api/v3/desktop/pair/exchange` | Public (mã hợp lệ) | 0 | `ShopeeVideo.exe` đổi mã 1 lần (`GETDEL`) lấy `device_token` (check `max_desktop_devices`) |
| `GET /api/v3/desktop/devices` | JWT+RLS | 0 | Danh sách PC + trạng thái `online` trực tiếp từ RAM `tunnel_hub` + `preview_addr` & `preview_token` ephemeral |
| `DELETE /api/v3/desktop/devices/{machine_id}` | JWT+RLS | 0 | Ngắt kết nối WS & gỡ PC khỏi tài khoản |

### Nhóm 5 — Tài khoản Shopee (`accounts.py`) — Ánh xạ `api_docs_hub` & 4 Nhóm Header
| Method & Path | Quyền | Quota / Header | Tham chiếu chuẩn `D:\APP\MinShopee\api_docs_hub\` |
| :--- | :-: | :--- | :--- |
| `GET /api/v3/accounts` | JWT+RLS | 0 | Trả danh sách phẳng chuẩn `ShopeeAccountRow` + `published_today`, `daily_quota` hiệu lực, `custom_overrides` |
| `POST /api/v3/accounts/parse-cookie` | JWT | 0 | Phân tích Cookie, trích `SPC_U`, kiểm tra trước `shopee_uid_registry` & trùng trong workspace |
| `POST /api/v3/accounts/test-proxy` | JWT | 0 | Kiểm tra IP/độ trễ Proxy (chặn SSRF private IP) |
| `POST /api/v3/accounts` & `POST /api/v3/accounts/bulk-import` | JWT+RLS | Check `max_shopee_accounts` + `pg_advisory_xact_lock(spc_u)` + `SPC_U` lock (`409` khác email / cùng email / cooldown) | Cấp phát tức thì 1 profile từ `prewarmed_profiles` (hoặc tái dùng profile cũ của `SPC_U`); *không mở API cho user tự tạo/đổi profile* |
| `PATCH /api/v3/accounts/{id}` & `DELETE /api/v3/accounts/{id}` & `POST /api/v3/accounts/bulk-delete` | JWT+RLS | 0 | **Khi cập nhật Cookie bắt buộc `new_spc_u == account.spc_u` (lệch → `409 SHOPEE_UID_MISMATCH`)**; xóa tự hủy `publish_jobs` đang chờ sang `CANCELLED` & đặt `SPC_U` vào cooldown 24h |
| `GET /api/v3/accounts/{id}/cookie` | JWT+RLS | 0 | Giải mã trả Cookie Whitelist/Raw cho nút "Sao chép Cookie" trong Drawer (chỉ chính chủ theo RLS) |
| `POST /api/v3/accounts/{id}/check-live` & `POST /api/v3/accounts/{id}/full-precheck` | JWT+RLS | **Shopee (+2..3 req)** · Nhóm 1 + Nhóm 2 | `auth/01_get_user_detail.md` (Signed), `auth/03_get_account_info.md` (Unsigned), `video_upload/01_text_precheck.md` (Signed) |
| `POST /api/v3/accounts/{id}/sync` | JWT+RLS | **Shopee (+N req thực tế)** · Nhóm 1 + Nhóm 2 | `auth/01`, `auth/03`, `commission/03`, `commission/04` (Unsigned — đếm từng trang), `livestream/03` (Signed), `notification/01` (Unsigned), `video_view_tracking/01` (Signed) |
| `POST /api/v3/accounts/bulk-check` | JWT+RLS | **Shopee (+2 req/acc)** | Kiểm tra hàng loạt Cookie |
| `GET /api/v3/accounts/{id}/detail` | JWT+RLS | 0 | Chi tiết phẳng đầy đủ cho Account Drawer 5 tab (tab Thiết bị ở chế độ chỉ đọc) |
| `GET /api/v3/accounts/{id}/performance?range=yesterday\|7d\|30d` | JWT+RLS | **Shopee (+1 req/trang nếu refresh)** · Nhóm 2 | `commission/04_affiliate_report_30d.md` (Unsigned) |
| `POST /api/v3/accounts/{id}/mcn-reply` | JWT+RLS | **Shopee (+1 req)** · Nhóm 2 | Đồng ý/từ chối lời mời đối tác MCN trên `affiliate.shopee.vn` (Unsigned) |
| `GET /api/v3/accounts/{id}/notifications` & `POST .../notifications/mark-read` | JWT+RLS | **Shopee (+1..2 req)** · Nhóm 2 | `notification/02`, `notification/03` (Unsigned) |
| `GET /api/v3/accounts/{id}/videos` & `DELETE .../videos/{post_id}` | JWT+RLS | **Shopee (+1 req)** · Nhóm 1 | `video_view_tracking/01`, `02` (Signed) |

### Nhóm 6 — Kênh TikTok & Thư viện Video (`channels.py`, `library.py`)
| Method & Path | Quyền | Quota tính | Tham chiếu chuẩn `D:\APP\MinShopee\api_docs_hub\` |
| :--- | :-: | :--- | :--- |
| `GET / POST / PATCH / DELETE /api/v3/channels` & `POST .../bulk-import` & `POST .../bulk-archive` | JWT+RLS | Check `max_tiktok_channels` | Quản lý kênh nguồn đơn lẻ & hàng loạt (`only_with_products`, `min_views` nullable) |
| `GET / PUT /api/v3/channels/fallback-cookie` | JWT+RLS | 0 | Lưu Cookie TikTok dự phòng (mã hóa AES-256-GCM) |
| `POST /api/v3/channels/{id}/crawl` | JWT+RLS | **TikTok (+1 req/trang)** | `tiktok/01..03` (đọc đủ mảng `set_cookies`) |
| `GET /api/v3/library/videos` | JWT+RLS | 0 | Phân trang server (`page`, `page_size`, `channel`, `downloaded`, `mapping`, `search`) — không có bộ lọc `> 100K` |
| `POST /api/v3/library/videos/{video_id}/refresh` | JWT+RLS | **TikTok (+1 req)** | `tiktok/02`, `04_aweme_play_nowm_mp4.md` (**bắt buộc `follow_redirects=false`** lấy `Location` 302) |
| `GET / POST /api/v3/downloads` & `POST /{id}/retry` | JWT+RLS | **TikTok (+1 nếu cần refresh link)** | Gửi lệnh `download` qua `ShopeeVideo.exe` (tải MP4 về PC) |
| `POST /api/v3/pipeline/quick-run` | JWT+RLS | Theo từng bước thực tế | Chuỗi nhanh: Tải MP4 → Mix → Lên lịch / Đăng |

### Nhóm 7 — Ghép sản phẩm Shopee (`matching.py`)
| Method & Path | Quyền | Quota / Header | Tham chiếu chuẩn `D:\APP\MinShopee\api_docs_hub\` |
| :--- | :-: | :--- | :--- |
| `GET /api/v3/matching/table` | JWT+RLS | 0 | Phân trang server (`page`, `page_size=20`, `status`, `sort`, `search`) → `< 60 KB` |
| `POST /api/v3/matching/search` | JWT+RLS | **Shopee (+1..3 req)** *(0 nếu trúng `redis-cache`)* · **Nhóm 4 (`okhttp4_h2`)** + Nhóm 1 | `product_search/01..03` (Signed + H2), `commission/01` (Signed — 8 Security Headers) |
| `POST /api/v3/matching/bulk-auto` & `GET /api/v3/matching/bulk-status` | JWT+RLS | **Shopee (+1..2 req/SP)** | Tự động ghép theo `matching.high_confidence` |
| `POST /api/v3/matching/refresh-commissions` | JWT+RLS | **Shopee (+1 req/batch 20 SP)** · Nhóm 1 | `commission/01_affiliate_item_list.md` (Signed — 8 Security Headers) |
| `POST /api/v3/matching/confirm` & `POST .../bulk-confirm` & `POST .../reject` & `POST /api/v3/matching/{product_id}/save-matches` | JWT+RLS | 0 | Duyệt đơn/hàng loạt, bỏ qua, hoặc lưu danh sách tối đa 5 SP Shopee đã khóa cho 1 SP TikTok |

### Nhóm 8 — Video Mix Studio (`studio.py`)
| Method & Path | Quyền | Quota | Tham chiếu chuẩn |
| :--- | :-: | :-: | :--- |
| `GET /api/v3/studio/videos` | JWT+RLS | 0 | Phân trang (`page`, `page_size=20`, `mix_status`, `search`), tách rõ `NOT_DOWNLOADED` / `UNMIXED` / `MIXED` / `FAILED` |
| `GET / POST / PATCH / DELETE /api/v3/studio/presets` & `POST .../reset-defaults` | JWT+RLS | 0 | Quản lý Preset FFmpeg Android-Clean (`signature/05`) |
| `POST /api/v3/studio/mix/apply-bulk` & `POST /api/v3/studio/mix/test-preset` | JWT+RLS | 0 | **Chặn cứng `409 ASSET_NOT_DOWNLOADED` nếu `local_status == 'REMOTE'`**; định tuyến lệnh `mix` đích danh tới `target_machine_id` giữ file gốc |

### Nhóm 9 — Đăng & Lịch, Chiến dịch, Excel/Sheets (`publishing.py`)
| Method & Path | Quyền | Quota / Header | Tham chiếu chuẩn `D:\APP\MinShopee\api_docs_hub\` |
| :--- | :-: | :--- | :--- |
| `GET /api/v3/publishing/overview` | JWT+RLS | 0 | Trả `jobs`, `campaigns`, `accounts`, `channels`, `ready_videos` chuẩn 1 schema |
| `POST /api/v3/publishing/jobs` & `PATCH /{id}/reschedule` & `DELETE /{id}` | JWT+RLS | **Check trần bài ngày `target_date`** (`usage_daily_accounts + pending`) | Tạo/đổi lịch/xóa bài đăng (`Idempotency-Key` chống trùng) |
| `POST /api/v3/publishing/jobs/{id}/execute?dry_run=false\|true` | JWT+RLS | **Shopee (+6..8 req) + Publish (+1/acc ngày `D` nếu `dry_run=false`)** · Nhóm 1 + Nhóm 3 | Chuỗi 8 API `video_upload/01..08` + `shop/01` + `signature/03`; `dry_run=true` dừng trước `post/create` trả `DRYRUN_OK`; luôn kiểm tra lại `plan_expires_at` ngay lúc chạy |
| `POST /api/v3/publishing/jobs/{id}/outcome-review` | JWT+RLS | 0 | Đối soát thủ công job ở trạng thái `OUTCOME_UNKNOWN` (xác nhận `PUBLISHED` kèm `post_id` hoặc đặt lại `FAILED` để tự tạo job mới) |
| `POST / PATCH / DELETE /api/v3/publishing/campaigns` & `PATCH .../campaigns/{id}/toggle` | JWT+RLS | 0 | Quản lý & bật/tắt nhanh chiến dịch đăng hằng ngày |
| `POST /api/v3/publishing/campaigns/{id}/schedule` & `POST .../schedule-all` | JWT+RLS | Check trần bài ngày `target_date` | Rải lịch thông minh + `caption_builder` (thay `{product_title}`, `{video_caption}`, `{hashtags}`, ≤ 150 ký tự) |
| `GET /api/v3/publishing/sheets/template` & `POST .../preview` & `POST .../import` & `POST .../export` | JWT+RLS | Check trần bài từng `target_date` | Nhập/xuất Excel `.xlsx`/`.csv` & Google Sheets (**chặn SSRF: chỉ cho URL `https://docs.google.com/spreadsheets/...`, cấm redirect IP nội bộ**) |

### Nhóm 10 — Tổng quan, Tìm nhanh, Nhật ký & Cài đặt (`system.py`)
| Method & Path | Quyền | Quota | Mô tả |
| :--- | :-: | :-: | :--- |
| `GET /api/v3/dashboard` | JWT+RLS | 0 | Tổng hợp KPI, tiến độ 5 bước, `daily_quota` 1 nguồn duy nhất |
| `GET /api/v3/command-search?q=...` | JWT+RLS | 0 | Tìm kiếm toàn cục tiếng Việt không dấu (`unaccent_vi`) |
| `GET /api/v3/events` & `GET /api/v3/events/summary` | JWT+RLS | 0 | Nhật ký phân trang & bộ đếm |
| `GET / PATCH /api/v3/settings` & `GET /api/v3/settings/schema` | JWT+RLS | 0 | 39 cài đặt chuẩn chia 6 nhóm |
| `GET /api/v3/system/diagnostics` & `POST .../cleanup-storage` & `POST .../prune-logs?days=30` & `POST .../test-webhook` | JWT+RLS | 0 | Trạng thái Signer/2 Redis/PC, dọn file tạm PC, dọn log cũ, và gửi thử Webhook (**chặn SSRF: bắt buộc HTTPS public + post-DNS chặn IP private/Docker/IMDS**) |

### Nhóm 11 — Internal RPC Nội Bộ (`internal.py` — CHỈ cho container `worker` → `api`)
> Chỉ mở trên mạng nội bộ `svs_internal`, **Caddy chặn 404 tuyệt đối từ Internet**, bắt buộc header `X-Internal-Secret` so sánh bằng `hmac.compare_digest`.

| Method & Path | Quyền | Mô tả |
| :--- | :-: | :--- |
| `POST /internal/tunnel/dispatch` | `X-Internal-Secret` | Cho container `worker` (ARQ) gửi RPC (`http_proxy`, `upload_cdn`, `download`, `mix`...) xuống `ShopeeVideo.exe` trong RAM `api`; hỗ trợ **`target_machine_id`** (Multi-PC routing) và **timeout phân tầng** (`20s` fast / `30s` `http_proxy` / `300s` media) |
| `POST /internal/realtime/emit` | `X-Internal-Secret` | Cho container `worker` đẩy sự kiện (`publish.progress`, `mix.progress`, `quota.updated`...) tới trình duyệt đang mở `/ws/web` trên container `api` |

---

## 4. Giao thức WebSocket (`/ws/web` & `/ws/desktop`) — Bỏ Yamux, Dùng JSON-RPC Multiplexed

### 4.1. WebSocket Trình duyệt (`WSS /ws/web?ticket=<one-time-ticket>`)
- Sự kiện đẩy xuống: `desktop.status`, `library.synced`, `crawl.progress`, `download.progress`, `matching.updated`, `mix.progress`, `pipeline.progress`, `publish.progress`, `account.updated`, `quota.updated`, `event.logged`.
- Frontend nhận sự kiện → `queryClient.invalidateQueries([domain])` có debounce 250ms → 0 request trùng.

### 4.2. WebSocket Desktop Companion (`WSS /ws/desktop`)
- **Headers bắt buộc từ `ShopeeVideo.exe` lúc kết nối:**
  - `Authorization: Bearer <device_token>` (xác thực qua `authenticate_desktop_device`)
  - `X-Preview-Token: <random-ephemeral-token>` (lưu vào RAM `tunnel_hub`, trả qua `GET /api/v3/desktop/devices` để trình duyệt gắn `X-Local-Token` / `?token=` xem video & ảnh từ `127.0.0.1:17890`)
  - `X-Preview-Addr: http://127.0.0.1:17890`
- **Giao thức vận chuyển (KHÔNG dùng `hashicorp/yamux`):**
  - **JSON-RPC Multiplexed trên WebSocket chuẩn** (gửi nhiều lệnh song song phân biệt bằng `id`, dùng `sync.Mutex` khi ghi frame WS, WS read limit 16 MB, giữ `taskJournal` idempotency bằng `message_id` cho các lệnh dài như `download`/`mix`/`upload_cdn`):
  - **Frame Request (Server → PC):**
    ```json
    { "protocol_version": 2, "id": "rpc_01...", "message_id": "msg_...", "action": "http_proxy", "payload": { ... } }
    ```
  - **Frame Response (PC → Server):**
    ```json
    { "id": "rpc_01...", "ok": true, "error": "", "data": { ... } }
    ```
- **Tập lệnh chuẩn của `v3/desktop/` (`ShopeeVideo.exe`):**
  - Lệnh tái sử dụng từ V2 (giữ nguyên hợp đồng `payload` & `data`): `download`, `mix`, `probe`, `extract_frame`, `upload_cdn`, `delete_asset`, `disk_stats`, `install_ffmpeg`, `cleanup_storage`, và **`check_assets`** (Request `{"asset_ids": [...]}` → Response `{"assets": {"<asset_id>": <byte_size>}}`).
  - **Lệnh MỚI bắt buộc: `http_proxy` (thay thế hoàn toàn raw TCP `PROXY` qua Yamux):**
    - `v3/desktop/go.mod` **bổ sung `github.com/bogdanfinn/fhttp` + `github.com/bogdanfinn/utls`**, port trọn bộ `newOkHttp4H2Transport` (`SettingInitialWindowSize=16777216`, `ConnectionFlow=16777216`, `PseudoHeaderOrder: [":method",":path",":scheme",":authority"]`) + `fhttpOkHttp4RoundTripper` + `setHeaderExact` (giữ nguyên chữ thường cho `x-sap-ri`, `af-ac-enc-dat`, 4 mã 8-hex).
    - **Request payload:**
      ```json
      {
        "method": "GET",
        "url": "https://sv.shopee.vn/api/v2/...",
        "headers": [["User-Agent", "okhttp/3.12.4 ..."], ["x-sap-type", "Set-Cookie"], ["x-sap-ri", "..."]],
        "body_b64": "",
        "tls_profile": "okhttp4_h1",
        "follow_redirects": false,
        "timeout_sec": 25,
        "max_response_bytes": 8388608
      }
      ```
      - `tls_profile`: `"okhttp4_h1"` (Mobile API/VOD/Unsigned), `"okhttp4_h2"` (Shopee Search HTTP/2 SETTINGS chuẩn), hoặc `"standard"` (TikTok curl/8.4.0).
      - **`follow_redirects` mặc định `false`:** Ngăn tuyệt đối việc endpoint TikTok `aweme/v1/play/` trả `302 Location: <mp4 20MB>` bị hút vào RAM JSON vượt trần 8 MB! Nếu caller đặt `true`, mỗi hop redirect vẫn phải kiểm tra lại `safeDialAllowedTarget` (allowlist domain + cấm IP private/SSRF).
      - `headers` gửi dạng **mảng cặp `[[name, value], ...]`** để bảo toàn chính xác chữ hoa/thường và thứ tự header; giới hạn `max_request_body_bytes = 8 MB` (đủ cho ảnh JPEG crop `multipart/form-data` của `product_search/01..02`).
      - **Tự giải nén `Content-Encoding` an toàn:** Khi response mang `gzip`/`deflate`/`br`, `http_proxy` tự động giải nén (có kiểm soát chống zip-bomb ở `max_response_bytes = 8 MB`) và xóa header `Content-Encoding`/`Content-Length` cũ trước khi mã hóa `body_b64` trả về Python.
    - **Response data:**
      ```json
      {
        "status_code": 200,
        "final_url": "https://...",
        "headers": { "content-type": ["application/json"], "location": ["..."] },
        "set_cookies": ["tt_chain_token=...; Path=/", "ttwid=...; Path=/", "tt_csrf_token=...", "msToken=..."],
        "body_b64": "...",
        "elapsed_ms": 142
      }
      ```
      - Trả tách rõ **`set_cookies: string[]`** và **`headers: Record<string, string[]>`** để bảo toàn 100% cả 4 cookie rời của trang video TikTok.
- **Chế độ Proxy riêng (`egress_mode = "proxy"`):** Khi tài khoản không đi qua PC, `egress_client.py` trên Python Backend tự gọi trực tiếp qua proxy (đã kiểm tra chống SSRF) bằng **`tls-client`** (`tls_client.Session(client_identifier="okhttp4_android_13")` — khớp 100% bộ script `D:\APP\MinShopee\api_docs_hub\`, chạy trong `asyncio.to_thread` để không block event loop `uvloop`, đặt `allow_redirects=False` mặc định, trả cùng cấu trúc `set_cookies`).

---

## 5. Quy trình tự sinh TypeScript client (`infra/scripts/generate_openapi_ts.ps1`)
- Script `generate_openapi_ts.ps1` hỗ trợ **2 chế độ `-Source`** (mặc định dùng file tĩnh offline khi chạy trong Swarm để không tranh cổng, và hỗ trợ URL live khi dev):
  ```powershell
  # Chế độ Offline (chuẩn trong /swarm, không cần bật uvicorn):
  python infra/scripts/export_openapi.py --out .qa_evidence/openapi_latest.json
  npx openapi-typescript .qa_evidence/openapi_latest.json -o frontend/src/api/schema.d.ts

  # Chế độ Live Server (khi đang chạy local dev :8000):
  npx openapi-typescript http://127.0.0.1:8000/openapi.json -o frontend/src/api/schema.d.ts
  ```
- Chạy `tsc --noEmit` để phát hiện tức thì 100% sai lệch kiểu dữ liệu giữa Backend và Frontend trước khi chạy thử.
