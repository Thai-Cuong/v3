> **[LEGACY / SUPERSEDED BY DOC 13–15]** Tài liệu đặc tả gốc V3 Baseline — chỉ giữ để tham chiếu lịch sử. Mọi chuẩn kiến trúc, DB schema, phân quyền Admin và kiểm thử hiện hành lấy bộ **Design Lock v2.2 (`docs/13`–`15`)** làm chuẩn cao nhất.

# 01 — Phạm Vi Sản Phẩm, Nghiệp Vụ Thương Mại & Khóa Giao Diện

## 1. Phần mềm Shopee Video Studio V3 làm gì?

**Shopee Video Studio V3** là nền tảng **SaaS đa người dùng** tự động hóa trọn gói quy trình kiếm tiền tiếp thị liên kết (Affiliate) trên Shopee Video theo chuẩn **Mobile API Gateway (`sv.shopee.vn`)**:

1. **Quản lý Tài khoản Shopee (`Tài khoản Shopee`):** Nhập Cookie Mobile (`SPC_ST`), tự động phân tích & khóa cứng **1 UID Shopee (`SPC_U`) ↔ 1 Email ↔ 1 Device Profile 3-Layer 76B cố định**; kiểm tra sống/chết Cookie, quyền đăng video, quyền gắn giỏ hàng (`Giỏ hàng` / `Khóa giỏ`), thuế/thanh toán, MCN, hiệu suất hoa hồng 30 ngày, thông báo và danh sách video đã đăng trên kênh.
2. **Thu thập Kênh & Video TikTok (`Kênh TikTok` & `Thư viện video`):** Thêm kênh nguồn TikTok, quét danh sách video kèm sản phẩm giỏ hàng TikTok Shop, lấy link tải MP4 không logo; đẩy lệnh tải file MP4 thật trực tiếp về ổ cứng PC của khách (Server lưu **0 byte MP4**).
3. **Ghép Sản Phẩm Shopee (`Ghép sản phẩm`):** Tìm kiếm sản phẩm Shopee tương ứng bằng hình ảnh (kèm công cụ **khoanh vùng Crop ảnh**), tìm theo từ khóa (Hybrid / Image / Text), tra hoa hồng Affiliate Extra (cache trên `redis-cache`), cho phép chọn và khóa tối đa **5 sản phẩm Shopee** gắn giỏ cho mỗi sản phẩm TikTok.
4. **Biến đổi Video chống trùng lặp (`Video Mix Studio`):** Quản lý Preset FFmpeg Android-Clean (thay đổi fingerprint video, tốc độ, âm thanh, cắt viền, giữ sạch metadata Android), chạy render ngay trên PC khách, so sánh A/B trực tiếp qua Local Preview (`:17890`), chặn cứng không cho Mix video chưa tải MP4.
5. **Đăng bài & Lên lịch tự động (`Đăng & Lịch`):** Hỗ trợ đăng ngay, hẹn giờ thủ công, **Chiến dịch tự động hằng ngày** (rải lịch ngẫu nhiên theo khung giờ + jitter + tự sinh caption chuẩn thay `{product_title}`, `{video_caption}`, `{hashtags}` ≤ 150 ký tự), **Lịch 7 ngày**, và **Nhập/Xuất Excel (`.xlsx`/`.csv`) / Google Sheets**; thực thi an toàn chống đăng trùng bằng state-machine (`CLAIMED → UPLOAD_RECEIPTED → PUBLISH_SENT → PUBLISHED / OUTCOME_UNKNOWN`).
6. **Vận hành & Quản trị (`Tổng quan`, `Nhật ký`, `Cài đặt`, `Kết nối máy tính`, `Quota & Gói dịch vụ`, `Admin`):** Theo dõi tiến độ 5 bước, tìm nhanh toàn cục không dấu tiếng Việt, nhật ký lỗi chi tiết, 39 cài đặt hệ thống (hỗ trợ quy ước `NULL = kế thừa cài đặt chung` cho từng acc/kênh), ghép nối `ShopeeVideo.exe` đơn giản 1 bước, và trang quản trị gói cước/lượt dùng/UID cho chủ hệ thống.

---

## 2. Phân tách ranh giới xử lý: Máy khách PC (`ShopeeVideo.exe`) vs Cloud Server (Oracle VPS)

| Tác vụ | Chạy ở đâu? | Lý do kiến trúc |
| :--- | :---: | :--- |
| Tải video MP4 từ TikTok CDN | **PC Khách (`ShopeeVideo.exe`)** | Server **0-byte MP4**, không tốn băng thông & 150 GB SSD VPS |
| FFmpeg Mix Video & cắt frame/thumbnail | **PC Khách (`ShopeeVideo.exe`)** | Tận dụng CPU/GPU PC khách, VPS 3 CPU không bao giờ nghẽn render |
| Upload file MP4 lên Shopee VOD CDN | **PC Khách (`ShopeeVideo.exe`)** | Băng thông upload đi thẳng từ PC khách tới Shopee CDN |
| Phát Preview video gốc / bản Mix (`:17890`) | **PC Khách (`ShopeeVideo.exe`)** | Trình duyệt xem trực tiếp từ `127.0.0.1:17890` bằng `X-Local-Token` ephemeral (nhận từ `preview_token` trong RAM server) |
| Chuyển tiếp HTTP (`http_proxy`) cho chế độ IP nhà khách | **PC Khách (`ShopeeVideo.exe`)** | Request Shopee/TikTok ra Internet bằng IP dân cư PC khách với vân tay TLS/H2 `okhttp4_android_13` (`bogdanfinn/fhttp`), không cần `yamux` |
| Ký chữ ký số 3-Layer 76B (`libshpssdk.so` Qiling) | **Cloud Server (`signer-pool`)** | Bảo vệ 100% bí mật lõi ký trên server, không lộ ra máy khách |
| Sinh & giữ kho Device Profile (`Pre-warmed Pool`) | **Cloud Server (`signer-pool` + PG)** | Quản lý tập trung `1 SPC_U ↔ 1 Profile` toàn hệ thống |
| Xác thực, Database, Quota, Lịch hẹn giờ, API Web | **Cloud Server (`FastAPI` + `ARQ` + `PG16`)** | 1 nguồn sự thật tập trung, bảo mật RLS đa người dùng |

---

## 3. Nghiệp vụ Xác thực Người dùng (Email + Mật khẩu chuẩn SaaS; Google OAuth để pha mở rộng)

> **Không có `DEV_AUTH_BYPASS`:** Ngay từ môi trường test local trên PC vẫn chạy 100% luồng đăng ký, xác nhận email, đăng nhập JWT + Refresh Cookie để kiểm chứng sạch bảo mật.

1. **Đăng ký tài khoản (`POST /api/v3/auth/register`):**
   - Nhập: `email`, `password` (≥ 8 ký tự, băm bằng **Argon2id**), `name`.
   - Kiểm tra trùng email (không phân biệt hoa/thường: `lower(trim(email))`).
   - Tự động gán gói mặc định **`free` (Dùng thử)** với `email_verified = false`.
   - Sinh mã xác nhận **OTP 6 số** (và/hoặc link token) lưu SHA-256 hash vào `email_tokens` (hạn 15 phút), đẩy qua SMTP thật (khi cấu hình `SMTP_HOST`) và ghi nhận vào `email_outbox` (khi `APP_ENV=local` cho phép xem mã xác nhận phục vụ test local; ở `production` luôn che mã). Rate Limit `/register`: tối đa 5 lần / giờ / IP.
2. **Xác nhận Email (`POST /api/v3/auth/verify-email` & `resend-verification`):**
   - Bắt buộc xác nhận Email mới được phép đăng nhập (nếu chưa xác nhận, `/login` trả **`403 EMAIL_NOT_VERIFIED`**).
   - **Chống brute-force OTP 6 số:** Mỗi bản ghi `email_tokens` có cột `failed_attempts` — nhập sai tối đa **5 lần** sẽ tự đặt `consumed_at = NOW()` (vô hiệu hóa mã ngay, bắt buộc gửi mã mới); phát mã mới tự động hủy mọi mã cũ chưa dùng cùng `(user_id, purpose)`.
   - Rate Limit trên `redis-queue`: `resend-verification` (1 lần / 60s / email), `verify-email` (5 lần / 15 phút / email + IP).
3. **Đăng nhập & Phiên làm việc (`login`, `refresh`, `logout`, `me`):**
   - **Chống brute-force:** Sai mật khẩu > 5 lần liên tiếp → khóa tạm 15 phút (`locked_until`).
   - Cấp **Access Token (JWT HS256, hạn 15 phút)** + **Refresh Token xoay vòng trong Cookie `HttpOnly; SameSite=Lax; Secure` (hạn 14 ngày)**, lưu SHA-256 hash vào `user_sessions`.
   - **An toàn đa tab (`rotated_at`):** Khi 2 tab trình duyệt gọi `/refresh` đồng thời, `user_sessions.rotated_at` cho phép cửa sổ ân hạn 5 giây đối với token vừa xoay hợp lệ (không cấp trùng cookie mới), nhưng phiên đã logout (`revoked_at IS NOT NULL AND rotated_at IS NULL`) tuyệt đối bị chặn vĩnh viễn.
4. **Đổi mật khẩu (`POST /api/v3/auth/change-password`):**
   - Yêu cầu đang đăng nhập + nhập đúng `current_password` + `new_password` (khác mật khẩu cũ).
   - Cập nhật Argon2id hash và **thu hồi toàn bộ các `user_sessions` khác** (giữ phiên hiện tại).
5. **Quên mật khẩu / Reset mật khẩu qua Email (`forgot-password`, `reset-password`):**
   - Người dùng nhập email → gửi mã/link reset hạn 15 phút qua Email (response luôn chung chung chống dò tài khoản tồn tại; Rate Limit 1 lần / 60s / email và 10 lần / giờ / IP).
   - Áp dụng cùng quy tắc **chống brute-force OTP** (`failed_attempts >= 5` → hủy mã ngay; Rate Limit `/reset-password` 5 lần / 15 phút / email + IP).
   - Đặt mật khẩu mới hợp lệ → thu hồi **100% phiên đăng nhập cũ** trên mọi thiết bị.
   - **Quy tắc dữ liệu:** Reset mật khẩu **CHỈ đặt lại mật khẩu**, giữ nguyên 100% dữ liệu tài khoản Shopee, kênh TikTok, video, lịch đăng của khách.
6. **Dự phòng sẵn cho Google OAuth (làm sau):** Bảng `users` giữ cột `google_sub TEXT UNIQUE` (nullable) để bổ sung sau mà không phải phá cấu trúc DB.

---

## 4. Bảng Gói Cước, Hết Hạn VIP & Kiểm Soát Hạn Mức (Plans & Quota Enforcement)

### 4.1. Bảng gói cước chính thức (lưu trong bảng `plans`, Admin chỉnh được linh hoạt)

| Mã gói (`code`) | Tên hiển thị | Tối đa tài khoản Shopee (`max_shopee_accounts`) | Lượt đăng video / ngày / **MỖI acc Shopee** (`daily_publish_per_account`) | Trần tổng bài/ngày tối đa (= acc × bài/acc) | **Giới hạn lượt request TikTok + Shopee / ngày** (`daily_api_units_limit`) | Tối đa kênh TikTok (`max_tiktok_channels`) | Tối đa PC kết nối (`max_desktop_devices`) |
| :--- | :--- | :-: | :-: | :-: | :-: | :-: | :-: |
| `free` | **Dùng thử** *(mặc định sau verify Email)* | **1** | **2** bài/ngày/acc | 2 | **30** lượt/ngày | 3 | 1 |
| `vip1` | **VIP 1** | **2** | **5** bài/ngày/acc | 10 | **200** lượt/ngày | 10 | 2 |
| `vip2` | **VIP 2** | **3** | **50** bài/ngày/acc | 150 | **1.000** lượt/ngày | 30 | 3 |
| `vip3` | **VIP 3** | **10** | **50** bài/ngày/acc | 500 | **5.000** lượt/ngày | 100 | 5 |

- **Chu kỳ reset:** Toàn bộ bộ đếm ngày tự động reset vào **00:00 (GMT+7, `Asia/Ho_Chi_Minh`)** hằng ngày.
- **Ưu tiên hạn mức đăng của từng acc Shopee:** Trần hiệu lực của 1 acc Shopee trong ngày `D` = `MIN(COALESCE(account.daily_quota, user_setting.daily_quota), effective_plan.daily_publish_per_account)`. Người dùng không thể tự đặt `daily_quota` vượt trần gói hiệu lực.

### 4.2. Luật xử lý khi Hết hạn gói VIP (`plan_expires_at < NOW()`)

- Nếu `users.plan_code != 'free'` và `users.plan_expires_at IS NOT NULL` và `users.plan_expires_at < NOW()`:
  1. Hệ thống tự tính **`effective_plan = 'free'`** (`1` acc · `2` bài/ngày/acc · `30` lượt request TikTok+Shopee/ngày · `3` kênh · `1` PC), đồng thời trả cờ `plan_expired: true` trong `/api/v3/auth/me`.
  2. **Tuyệt đối không xóa dữ liệu cũ** (tài khoản Shopee, kênh TikTok, video, sản phẩm ghép, lịch đã lưu được bảo toàn nguyên vẹn).
  3. Chặn thêm mới tài khoản/kênh/PC vượt trần `free` (`429 ACCOUNT_LIMIT_REACHED` kèm `details.plan_expired = true`).
  4. Chặn quét dữ liệu & đăng bài vượt trần `free`; nếu khách đang có > 1 tài khoản Shopee active thì chỉ tài khoản đầu tiên (`ORDER BY created_at ASC LIMIT 1` trong nhóm `enabled = true`) được phép đăng tối đa 2 bài/ngày, các tài khoản còn lại bị chặn `403 PLAN_EXPIRED` cho tới khi gia hạn.
  5. **Kiểm tra lại ngay lúc thực thi hẹn giờ (`publish_executor.py`):** Các bài đã lên lịch trước khi gói VIP hết hạn khi đến giờ chạy trên ARQ `worker` **bắt buộc được kiểm tra lại `plan_expires_at` và quy tắc 1 acc active của gói `free`** ngay lúc `execute`; nếu không đủ điều kiện → đánh dấu `FAILED` (`error_code = 'PLAN_EXPIRED'`), tuyệt đối không đăng vượt gói.

### 4.3. Luật tính Quota theo ngày hẹn giờ `D` (cho Lịch 7 ngày & Nhập Excel/Sheets)

- Phân biệt rạch ròi giữa **lên lịch cho ngày tương lai `D`** và **thực thi đăng hôm nay**:
  1. Khi **tạo hoặc đổi lịch (`POST /publishing/jobs`, `PATCH /reschedule`, `schedule-all`, `sheets/import`)** vào thời điểm `scheduled_at`:
     - Tính `target_date = DATE(scheduled_at AT TIME ZONE 'Asia/Ho_Chi_Minh')`.
     - Tính tổng chiếm chỗ trong `target_date` theo công thức chống lách xóa lịch sử:
       `used_or_reserved(target_date) = COALESCE(usage_daily_accounts.publish_count(target_date), 0) + COUNT(publish_jobs trong target_date có status IN ('SCHEDULED','PREPARING_MIX','READY','RUNNING','RETRY_WAIT'))`.
     - Nếu `used_or_reserved(target_date) >= effective_daily_publish_per_account` → chặn ngay **`HTTP 429 PUBLISH_QUOTA_EXCEEDED`** (ghi rõ `target_date`). Nhờ công thức này: hủy bài `SCHEDULED` tự trả slot ngay, không đếm đúp bài đã `PUBLISHED`, **không trừ vào ngày hôm nay nếu `target_date` là ngày tương lai**, và **chặn hoàn toàn hành vi đăng xong xóa lịch sử job để lách thêm lượt**!
  2. Khi **thực thi đăng thực tế (`publish_executor.execute`)** tại ngày `D`:
     - Kiểm tra và ghi nhận `usage_daily_accounts(user_id, account_id, usage_date = D)` để đối soát cứng số bài thực đăng thành công (tránh race condition khi gọi song song).

### 4.4. Cơ chế đếm & kiểm soát chặt Request TikTok + Request Shopee (`Reserve & Refund`)

Mọi lời gọi HTTP ra ngoài tới **Shopee** (dù có ký Qiling hay **không ký Qiling** như `mall.shopee.vn`, `affiliate.shopee.vn`, `api-quic.mms.shopee.vn`) và **TikTok** đều **BẮT BUỘC đi qua `QuotaGuard`** ngay tại tầng `ShopeeGateway.request()` và `TikTokCrawler.request()`:

| Loại tài nguyên | Hành động tính vào hạn mức (`1 đơn vị / 1 HTTP request đi ra ngoài`) | Cột thống kê tách biệt trong `usage_daily` |
| :--- | :--- | :--- |
| **TikTok Requests** | Quét kênh lấy danh sách video (từng trang), bóc sản phẩm giỏ hàng TikTok Shop, lấy/làm mới link MP4 không logo (`aweme/v1/play/`), resolve embed/SSR | `tiktok_requests_used` |
| **Shopee Requests** | **Mọi** HTTP request ra Shopee (bao gồm cả API **có ký Qiling** lẫn API **không ký** như `get_account_info`, `affiliate/report_30d` từng trang, `notification/*`, `vod/*`, `product_search/*`, `biz/post/create`) — **trừ trường hợp trúng `redis-cache` (0 đơn vị)** | `shopee_requests_used` *(cộng vào trần gói)* |
| **Shopee Qiling Signs** *(chỉ số kỹ thuật nội bộ)* | Đếm riêng các lần gọi `signer-pool` (để Admin theo dõi tải CPU ký Qiling thực tế) | `shopee_signs_used` *(không cộng đúp vào trần gói)* |
| **Tổng tiêu thụ hạn mức ngày** | `total_api_units_used = tiktok_requests_used + shopee_requests_used` | So sánh với `effective_plan.daily_api_units_limit` |

- **Cơ chế `Reserve & Refund` (chống race-condition và không trừ oan khách):**
  1. **Reserve nguyên tử:** Trước khi gửi request ra ngoài, `QuotaGuard` khóa/cộng nguyên tử `+1` vào `usage_daily` (theo `Asia/Ho_Chi_Minh`). Nếu vượt `daily_api_units_limit` → trả ngay **`HTTP 429 API_QUOTA_EXCEEDED`** kèm `details` (`tiktok_used`, `shopee_used`, `limit`, `reset_at`).
  2. **Refund tự động:** Nếu phát sinh **lỗi nội bộ trước khi request thực sự đi ra Internet** (VD: PC khách đang offline không mở tunnel, `signer-pool` timeout/lỗi nội bộ, lỗi validate payload cục bộ) → `QuotaGuard.refund()` hoàn lại `-1` ngay lập tức và không ghi dòng tiêu thụ vào `api_usage_ledger` (khách VIP 1 với 200 lượt không bao giờ bị mất oan lượt).
  3. **Audit sổ cái:** Mọi request thực sự rời khỏi hệ thống đều ghi 1 dòng vào `api_usage_ledger(provider='tiktok'|'shopee', action, is_signed, account_id, units=1, status_code, latency_ms)`.

---

## 5. Quy Tắc Khóa Duy Nhất UID Shopee (`SPC_U`) Toàn Hệ Thống (Anti-Ban & Anti-Abuse)

Để bảo vệ tuyệt đối tài khoản Shopee của khách khỏi nguy cơ bị khóa vì 1 tài khoản bị ký trên nhiều Device Profile giả lập khác nhau, đồng thời chặn cả hành vi **dùng nhiều Email** lẫn **dùng cùng 1 Email tạo 2 dòng acc** để nhân đôi lượt đăng:

1. **Ràng buộc 1-1 toàn hệ thống (`shopee_uid_registry`) + Ràng buộc 1-1 trong bảng `shopee_accounts`:**
   - Bảng toàn cục `shopee_uid_registry(spc_u PRIMARY KEY)` khóa cứng **1 `SPC_U` ↔ 1 `owner_user_id` (Email) ↔ 1 `device_profile_name` duy nhất suốt vòng đời**.
   - Bảng `shopee_accounts` bắt buộc có partial unique index **`UNIQUE(spc_u) WHERE archived_at IS NULL AND spc_u <> ''`** — chặn tuyệt đối cả trường hợp **chính 1 Email thêm cùng 1 Cookie Shopee 2 lần dưới 2 tên khác nhau** để lách trần `5 bài/ngày/acc` thành `10 bài/ngày`! (Trả **`409 SHOPEE_UID_DUPLICATE_IN_WORKSPACE`**).
2. **Xử lý khi Email B cố thêm cookie chứa `SPC_U` đang thuộc Email A:**
   - Chặn cứng ngay trước khi tạo/gán profile, trả **`HTTP 409 SHOPEE_UID_ALREADY_BOUND`** kèm email chủ sở hữu đã che an toàn (`ngu***@gmail.com`):
     > *"Tài khoản Shopee (UID 8003605475) đã được liên kết với email `ngu***@gmail.com`. Mỗi UID Shopee chỉ được gắn 1 tài khoản duy nhất để giữ cố định thiết bị và tránh bị Shopee khóa."*
   - **Admin** tra cứu được `spc_u → email đầy đủ + device_profile_name` và có nút hỗ trợ mở khóa/chuyển chủ khi xác minh chính chủ.
3. **Chặn tráo Cookie khác UID khi cập nhật (`PATCH /api/v3/accounts/{id}`):**
   - Khi người dùng dán Cookie mới để gia hạn phiên cho 1 tài khoản Shopee đã tạo, Backend **bắt buộc trích xuất `new_spc_u`** và đối chiếu `new_spc_u == account.spc_u`.
   - Nếu `new_spc_u != account.spc_u` → chặn cứng **`HTTP 409 SHOPEE_UID_MISMATCH`** (ngăn tuyệt đối việc dán nhầm Cookie của nick Shopee B vào dòng của nick A khiến nick B bị ký bằng Device Profile của nick A!).
4. **Chống lách xóa-rồi-thêm-lại giữa các email (Cooldown 24h, Hủy lịch treo & Tái sử dụng Profile):**
   - Khi Email A xóa tài khoản có `spc_u = X` (hoặc Admin gọi `release`), toàn bộ `publish_jobs` đang ở trạng thái `QUEUED`/`SCHEDULED`/`READY`/`PREPARING_MIX` của tài khoản đó được **tự động hủy sang `CANCELLED`**, đồng thời `shopee_uid_registry` đặt `owner_user_id = NULL`, `last_owner_user_id = Email A`, `cooldown_until = NOW() + INTERVAL '24 hours'`.
   - Trong 24h: Email khác thêm vào bị chặn **`409 SHOPEE_UID_COOLDOWN`**; riêng chính Email A thêm lại thì được phép ngay lập tức.
   - Dù Email A thêm lại hay Email B nhận sau cooldown/Admin `release`, hệ thống **luôn tái sử dụng đúng `device_profile_name` cũ** — tuyệt đối không bao giờ sinh profile thứ 2 cho cùng 1 `SPC_U`.
5. **Khóa chỉ đọc (Read-Only) Tab Thiết bị cho User thường:**
   - Khác với bản V2 nội bộ cho phép bấm nút tự tạo/đổi Device Profile trong `AccountDetailDrawer`, trên V3 SaaS **tab Thiết bị chỉ hiển thị chế độ đọc (read-only)** thông tin hồ sơ 3-Layer 76B cố định của UID đó (`model`, `android_id`, `b1_len=76`, `profile_name`). User thường **không được phép tự tạo hay đổi profile khác** để bảo vệ tuyệt đối khóa cứng `1 SPC_U ↔ 1 Profile` và chống DoS đốt CPU Qiling trên VPS 3 OCPU.

---

## 6. Nguyên Tắc Khóa Giao Diện (UI/UX Lock — Kế Thừa 100% Từ V2 Next)

- Toàn bộ 9 trang trong `v3/frontend/` phải giữ chuẩn thiết kế, bố cục, khoảng cách, bảng màu (`#E04322`, `#F7F8FA`, Plus Jakarta Sans + JetBrains Mono), vị trí nút bấm và từ ngữ thuần Việt như `v2/frontend-next/`:
  1. `Tổng quan` (`/`)
  2. `Tài khoản Shopee` (`/accounts`) — giữ nhãn `Giỏ hàng` / `Khóa giỏ`, Drawer 5 tab
  3. `Kênh TikTok` (`/tiktok/channels`)
  4. `Thư viện video` (`/tiktok/videos`) — bỏ bộ lọc `> 100K xem` và dropdown `Lượt xem`
  5. `Ghép sản phẩm` (`/matching/search`) — phân trang 20 SP/trang, modal tìm kiếm + khoanh vùng crop ảnh + so sánh 2 bên
  6. `Video Mix Studio` (`/studio`) — phân trang 20 video/trang, tách rõ `Chưa tải MP4` (nút `Tải MP4`), chặn Mix video chưa tải
  7. `Đăng & Lịch` (`/publishing`) — 4 tab: Bài đăng, Chiến dịch, Lịch 7 ngày, Nhập Excel/Sheets
  8. `Nhật ký` (`/logs`)
  9. `Cài đặt` (`/settings`) — 6 nhóm cài đặt chuẩn (39 cài đặt)
- **Các bổ sung nhỏ, tinh tế trên UI cho tính năng mới V3 (không phá bố cục V2):**
  - Màn hình tài khoản: **Đăng nhập / Đăng ký / Xác nhận Email / Quên mật khẩu** gọn sạch theo hệ UI Kit V2; thêm **Đổi mật khẩu** trong menu góc trên phải.
  - Hộp thoại **Quota & Gói dịch vụ**: hiển thị rõ trạng thái gói (kèm cảnh báo nếu `plan_expired`), **Lượt gọi TikTok hôm nay**, **Lượt gọi Shopee hôm nay**, tổng `đã dùng / giới hạn ngày` và trần **bài/ngày/acc Shopee**.
  - Mục **Quản trị (`Admin`)**: chỉ hiện trong menu khi `user.role === 'admin'` (tra cứu user, xem lượng dùng TikTok/Shopee, gán gói `Free/VIP 1/2/3` & hạn VIP, tra cứu/mở khóa UID Shopee).
