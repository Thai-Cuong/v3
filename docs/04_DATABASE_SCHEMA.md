> **[LEGACY / SUPERSEDED BY DOC 13–15]** Tài liệu đặc tả gốc V3 Baseline — chỉ giữ để tham chiếu lịch sử. Mọi chuẩn kiến trúc, DB schema, phân quyền Admin và kiểm thử hiện hành lấy bộ **Design Lock v2.2 (`docs/13`–`15`)** làm chuẩn cao nhất.

# 04 — Thiết Kế Database PostgreSQL 16 Chuẩn (V3 Schema)

## 1. Nguyên tắc thiết kế DB V3

1. **Khởi tạo mới tinh sạch sẽ từ `001_initial_v3_schema.py` (Alembic):** Gộp gọn 13 migration của V2 thành **1 schema sạch duy nhất gồm đúng 30 bảng vật lý** (**6 bảng Global** + **24 bảng Tenant `FORCE RLS`**) + **10 hàm `SECURITY DEFINER` (7 Core + 3 Admin)** + **1 hàm tìm kiếm tiếng Việt không dấu `unaccent_vi`**.
   - Lưu ý: `desktop_pair_codes` (mã ghép nối 8 ký tự hạn 5 phút) được chuyển sang **`redis-queue` với TTL 5 phút** (gọn hơn, tự hết hạn, không vướng RLS).
2. **Hai nhóm bảng rạch ròi theo phạm vi bảo mật:**
   - **Nhóm A — 6 Bảng Toàn Cục (Global / System — không bật RLS, chỉ Service Layer & Admin truy cập):** `plans`, `users`, `email_tokens`, `email_outbox`, `shopee_uid_registry`, `prewarmed_profiles`.
   - **Nhóm B — 24 Bảng Nghiệp Vụ Cô Lập Theo Người Dùng (`ENABLE` + `FORCE ROW LEVEL SECURITY` theo `user_id`):** Tất cả 24 bảng đều có `user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE`.
3. **Phân tách tuyệt đối Role DB (`infra/postgres/init_roles.sql`) & Container `migrate`:**
   - `svs_migrator`: **chỉ được cấp cho container one-shot `migrate`** (chạy `alembic upgrade head`).
   - `svs_app`: role chạy ứng dụng của container `api` và `worker` — **`NOSUPERUSER NOBYPASSRLS`** → chính sách `FORCE RLS` có hiệu lực cứng ở cấp PostgreSQL.
   - **Ma trận quyền `GRANT` chuẩn cho `svs_app`:**
     - `plans`, `alembic_version`: **CHỈ `SELECT`** (`REVOKE INSERT, UPDATE, DELETE, TRUNCATE`); mọi cập nhật gói cước từ Admin đi qua hàm `SECURITY DEFINER` #10 (`admin_update_plan`).
     - `users`, `email_tokens`, `email_outbox`, `shopee_uid_registry`, `prewarmed_profiles`: `SELECT, INSERT, UPDATE` (kèm `DELETE` có kiểm soát trên `email_tokens`).
     - 24 bảng Nhóm B: `SELECT, INSERT, UPDATE, DELETE` (luôn bị khóa cứng bởi `FORCE RLS` theo `app.current_user_id`).
4. **Cơ chế Transaction Chuẩn:**
   - Mọi truy vấn bảng Nhóm B đi qua `async with with_tenant_tx(session, user_id):` chạy `SELECT set_config('app.current_user_id', :uid, true);`.
   - Các thao tác pre-auth (refresh cookie, xác thực `/ws/desktop`), reset trạng thái online lúc `api` startup, cross-tenant scheduler (`ARQ worker`), và báo cáo/cập nhật gói của Admin gọi **duy nhất 10 hàm `SECURITY DEFINER`** hẹp quyền ở Mục 5.

---

## 2. Sơ đồ quan hệ tổng thể (ERD)

```mermaid
erDiagram
    plans ||--o{ users : "gán gói"
    users ||--o{ user_sessions : "phiên JWT (rotated_at)"
    users ||--o{ email_tokens : "OTP / Reset pass"
    users ||--o{ usage_daily : "đếm TikTok + Shopee/ngày"
    users ||--o{ usage_daily_accounts : "đếm bài đăng/acc/ngày"
    users ||--o{ api_usage_ledger : "sổ cái request"
    users ||--o{ desktop_devices : "máy tính PC"
    users ||--o{ shopee_uid_registry : "sở hữu duy nhất SPC_U"
    prewarmed_profiles ||--o| shopee_uid_registry : "cấp phát 1 lần"
    shopee_uid_registry ||--o| shopee_device_profiles : "gắn cứng 1-1 profile"
    users ||--o{ shopee_accounts : "tài khoản Shopee (UNIQUE spc_u)"
    shopee_device_profiles ||--o{ shopee_accounts : "dùng profile"
    shopee_accounts ||--o{ shopee_account_videos : "video đã đăng"
    users ||--o{ tiktok_channels : "kênh nguồn"
    tiktok_channels ||--o{ tiktok_videos : "video thu thập"
    tiktok_videos ||--o{ tiktok_video_products : "sản phẩm giỏ"
    tiktok_products ||--o{ tiktok_video_products : "liên kết"
    tiktok_products ||--o{ product_matches : "ứng viên khớp"
    shopee_products ||--o{ product_matches : "sản phẩm Shopee"
    product_matches ||--o{ match_audit : "lịch sử duyệt"
    tiktok_videos ||--o{ download_jobs : "tải MP4 về PC"
    tiktok_videos ||--o| media_assets : "MP4 trên PC"
    tiktok_videos ||--o{ render_jobs : "bản Mix FFmpeg"
    mix_presets ||--o{ render_jobs : "cấu hình Mix"
    shopee_accounts ||--o{ publish_campaigns : "chiến dịch"
    shopee_accounts ||--o{ publish_jobs : "bài đăng / hẹn giờ"
    publish_campaigns ||--o{ publish_jobs : "tạo lịch"
    publish_jobs ||--o{ publish_job_transitions : "lịch sử checkpoint"
```

---

## 3. Chi tiết Nhóm A — 6 Bảng Toàn Cục (Global, không bật RLS)

### 3.1. `plans` — Danh mục gói cước (`Free / VIP 1 / VIP 2 / VIP 3`)
| Cột | Kiểu dữ liệu | Ràng buộc | Ý nghĩa |
| :--- | :--- | :--- | :--- |
| `code` | `TEXT` | `PRIMARY KEY` | `free`, `vip1`, `vip2`, `vip3` |
| `display_name` | `TEXT` | `NOT NULL` | `Dùng thử`, `VIP 1`, `VIP 2`, `VIP 3` |
| `max_shopee_accounts` | `INT` | `NOT NULL` | `1`, `2`, `3`, `10` |
| `daily_publish_per_account` | `INT` | `NOT NULL` | `2`, `5`, `50`, `50` *(tính trên MỖI tài khoản Shopee/ngày)* |
| `daily_api_units_limit` | `INT` | `NOT NULL` | `30`, `200`, `1000`, `5000` *(tổng `tiktok_requests_used + shopee_requests_used`/ngày)* |
| `max_tiktok_channels` | `INT` | `NOT NULL` | `3`, `10`, `30`, `100` |
| `max_desktop_devices` | `INT` | `NOT NULL` | `1`, `2`, `3`, `5` |
| `price_vnd_monthly` | `INT` | `NOT NULL DEFAULT 0` | Giá hiển thị (VNĐ/tháng) |
| `is_active` | `BOOLEAN` | `NOT NULL DEFAULT TRUE` | Bật/tắt gói |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

**Seed mặc định trong Migration `001`:**
```sql
INSERT INTO plans (code, display_name, max_shopee_accounts, daily_publish_per_account, daily_api_units_limit, max_tiktok_channels, max_desktop_devices, price_vnd_monthly)
VALUES
  ('free', 'Dùng thử', 1,  2,   30,   3, 1, 0),
  ('vip1', 'VIP 1',    2,  5,  200,  10, 2, 0),
  ('vip2', 'VIP 2',    3, 50, 1000,  30, 3, 0),
  ('vip3', 'VIP 3',   10, 50, 5000, 100, 5, 0)
ON CONFLICT (code) DO NOTHING;
```

### 3.2. `users` — Người dùng (Email + Argon2id, dự phòng Google OAuth)
| Cột | Kiểu dữ liệu | Ràng buộc | Ý nghĩa |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PRIMARY KEY DEFAULT gen_random_uuid()` | Định danh tenant |
| `email` | `TEXT` | `NOT NULL UNIQUE` | Luôn lưu `lower(trim(email))` |
| `password_hash` | `TEXT` | `NOT NULL` | Băm **Argon2id** |
| `google_sub` | `TEXT` | `UNIQUE` *(nullable)* | Dự phòng Google OAuth pha sau |
| `name` | `TEXT` | `NOT NULL DEFAULT ''` | Tên hiển thị |
| `avatar_url` | `TEXT` | `NOT NULL DEFAULT ''` | Ảnh đại diện |
| `role` | `TEXT` | `NOT NULL DEFAULT 'user' CHECK (role IN ('user','admin'))` | Phân quyền |
| `email_verified` | `BOOLEAN` | `NOT NULL DEFAULT FALSE` | Bắt buộc `TRUE` mới được đăng nhập |
| `email_verified_at` | `TIMESTAMPTZ` | | Thời điểm xác nhận Email |
| `plan_code` | `TEXT` | `NOT NULL DEFAULT 'free' REFERENCES plans(code)` | Gói cước đã gán |
| `plan_expires_at` | `TIMESTAMPTZ` | | Hạn gói (`NULL` = không hết hạn; `< NOW()` → hiệu lực tự rơi về `free`) |
| `failed_login_count` | `INT` | `NOT NULL DEFAULT 0` | Chống brute-force đăng nhập |
| `locked_until` | `TIMESTAMPTZ` | | Khóa tạm 15 phút nếu sai > 5 lần |
| `is_suspended` | `BOOLEAN` | `NOT NULL DEFAULT FALSE` | Admin khóa tài khoản |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

### 3.3. `email_tokens` — Mã OTP xác nhận Email & Token đặt lại mật khẩu
- `id UUID PK`, `user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE`, `purpose TEXT NOT NULL CHECK (purpose IN ('verify_email','reset_password'))`, `token_hash TEXT NOT NULL UNIQUE`, **`failed_attempts INT NOT NULL DEFAULT 0`** *(nhập sai ≥ 5 lần tự đặt `consumed_at = NOW()` chống brute-force OTP 6 số)*, `expires_at TIMESTAMPTZ NOT NULL`, `consumed_at TIMESTAMPTZ`, `created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`. Khi phát mã mới cùng `(user_id, purpose)`, tự động đặt `consumed_at = NOW()` cho mọi mã cũ chưa dùng.

### 3.4. `email_outbox` — Hàng đợi & Nhật ký gửi Email (SMTP + Local Dev Inspector)
- `id UUID PK`, `to_email TEXT NOT NULL`, `subject TEXT NOT NULL`, `purpose TEXT NOT NULL`, `body_preview TEXT NOT NULL DEFAULT ''` *(chỉ ghi OTP khi `APP_ENV=local`; ở `production` luôn che mã)*, `status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','SENT','FAILED'))`, `error TEXT NOT NULL DEFAULT ''`, `sent_at TIMESTAMPTZ`, `created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`.

### 3.5. `shopee_uid_registry` — Khóa Duy Nhất `SPC_U` Toàn Hệ Thống (Anti-Ban & Anti-Abuse)
| Cột | Kiểu dữ liệu | Ràng buộc | Ý nghĩa |
| :--- | :--- | :--- | :--- |
| `spc_u` | `TEXT` | `PRIMARY KEY` | UID Shopee (`SPC_U` chuẩn hóa chỉ gồm chữ số) |
| `owner_user_id` | `UUID` | `REFERENCES users(id) ON DELETE SET NULL` | Email đang giữ quyền sở hữu (`NULL` khi đã gỡ và chờ cooldown) |
| `last_owner_user_id` | `UUID` | `REFERENCES users(id) ON DELETE SET NULL` | Chủ gần nhất để chính chủ thêm lại không bị dính cooldown |
| `device_profile_name` | `TEXT` | `NOT NULL UNIQUE` | **Gắn cứng vĩnh viễn 1 Device Profile 3-Layer 76B trong `/opt/svs/native/profiles/`** |
| `hw_model` | `TEXT` | `NOT NULL DEFAULT ''` | Model máy gắn cố định (`SM-S918B`, `SM-S908U1`, `2210132G`, `PGEM10`) |
| `bound_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | Thời điểm liên kết |
| `unbound_at` | `TIMESTAMPTZ` | | Thời điểm gỡ gần nhất |
| `cooldown_until` | `TIMESTAMPTZ` | | Thời điểm hết khóa 24h trước khi Email khác được nhận |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

### 3.6. `prewarmed_profiles` — Kho Device Profile 3-Layer 76B tạo sẵn (100% quản lý trạng thái bằng DB)
- `profile_name TEXT PK` *(trùng tên thư mục duy nhất nằm trong `/opt/svs/native/profiles/<profile_name>`)*, `hw_key TEXT NOT NULL`, `hw_model TEXT NOT NULL`, `android_id TEXT NOT NULL`, `b1_len INT NOT NULL CHECK (b1_len = 76)`, `status TEXT NOT NULL DEFAULT 'READY' CHECK (status IN ('READY','ASSIGNED','CORRUPT'))`, `assigned_spc_u TEXT`, `created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`, `assigned_at TIMESTAMPTZ`.

---

## 4. Chi tiết Nhóm B — 24 Bảng Nghiệp Vụ Cô Lập Theo `user_id` (`ENABLE + FORCE RLS`)

Tất cả **24 bảng vật lý** dưới đây đều mang chính sách chuẩn:
```sql
ALTER TABLE <tbl> ENABLE ROW LEVEL SECURITY;
ALTER TABLE <tbl> FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON <tbl>
  USING (user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid)
  WITH CHECK (user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid);
```

| # | Tên bảng vật lý | Các cột cốt lõi & Ràng buộc chính | Ghi chú thiết kế |
| :-: | :--- | :--- | :--- |
| 1 | `user_sessions` | `id UUID PK`, `user_id`, `refresh_token_hash TEXT UNIQUE`, `user_agent`, `ip_address`, `expires_at`, **`rotated_at TIMESTAMPTZ`**, `revoked_at TIMESTAMPTZ`, `created_at` | **`rotated_at` tách khỏi `revoked_at`**: cho phép 5s multi-tab refresh grace window, chặn tuyệt đối token đã logout (`revoked_at IS NOT NULL AND rotated_at IS NULL`) |
| 2 | `usage_daily` | `PK (user_id, usage_date)`, `tiktok_requests_used INT NOT NULL DEFAULT 0`, **`shopee_requests_used INT NOT NULL DEFAULT 0`**, **`shopee_signs_used INT NOT NULL DEFAULT 0`**, `publish_total_used INT NOT NULL DEFAULT 0`, `updated_at` | Ngày tính theo `Asia/Ho_Chi_Minh`; trần gói tính theo `tiktok_requests_used + shopee_requests_used`; `shopee_signs_used` đo tải Qiling |
| 3 | `usage_daily_accounts` | `PK (user_id, account_id, usage_date)`, `publish_count INT NOT NULL DEFAULT 0`, `updated_at` | Chặn cứng số bài thực đăng/ngày/MỖI tài khoản Shopee |
| 4 | `api_usage_ledger` | `id BIGSERIAL PK`, `user_id`, `usage_date DATE`, `provider TEXT CHECK (provider IN ('tiktok','shopee'))`, `action TEXT`, `is_signed BOOLEAN DEFAULT FALSE`, `account_id UUID`, `units INT DEFAULT 1`, `status_code INT`, `latency_ms INT`, `created_at` | Sổ cái kiểm toán mọi HTTP request rời hệ thống (tự dọn > 90 ngày) |
| 5 | `desktop_devices` | `id UUID PK`, `user_id`, `machine_id TEXT`, `hostname`, `os_label`, `app_version`, `token_hash TEXT UNIQUE`, `preview_addr`, `is_online BOOLEAN`, `last_seen_at`, `created_at`, `UNIQUE(user_id, machine_id)` | `preview_token` ephemeral giữ trong RAM của `tunnel_hub` (không lưu tĩnh DB) |
| 6 | `shopee_device_profiles` | `id UUID PK`, `user_id`, `profile_name`, `spc_u`, `hw_model`, `android_id`, `properties_json JSONB`, `b1_len INT CHECK (b1_len = 76)`, `created_at`, `UNIQUE(user_id, profile_name)` | Ảnh chiếu tenant 1-1 với `shopee_uid_registry` |
| 7 | `shopee_accounts` | `id UUID PK`, `user_id`, `name`, `spc_u TEXT NOT NULL`, `username`, `nickname`, `avatar_url`, `shop_id`, `affiliate_id`, `cookie_raw_enc BYTEA`, `cookie_whitelist_enc BYTEA`, `cookie_preview`, `cookie_keys_json JSONB`, `has_spc_st BOOLEAN`, `cookie_status`, `cookie_error`, `egress_mode TEXT CHECK (egress_mode IN ('pc_tunnel','proxy'))`, `proxy_url_enc BYTEA`, `proxy_meta_json JSONB`, `device_profile_name`, `device_model`, `device_android_id`, `permissions_json JSONB`, `finance_json JSONB`, `perf_30d_json JSONB`, `notifications_json JSONB`, `notifications_read_ids_json JSONB`, `daily_quota INT NULL`, `perf_range TEXT NULL`, `no_cart_policy TEXT NOT NULL DEFAULT 'inherit' CHECK (no_cart_policy IN ('inherit','block','post_without_cart'))`, `enabled BOOLEAN`, `requires_approval BOOLEAN`, `min_interval_sec INT`, `timeline_next_cursor TEXT`, `timeline_has_more BOOLEAN`, `notes`, `last_checked_at`, `last_synced_at`, `archived_at`, `UNIQUE(user_id, name) WHERE archived_at IS NULL`, **`UNIQUE(spc_u) WHERE archived_at IS NULL AND spc_u <> ''`** | **`UNIQUE(spc_u)` chặn tuyệt đối 1 Email thêm cùng 1 UID Shopee 2 lần**; giữ quy ước `NULL = kế thừa user_settings` cho `daily_quota` & `perf_range`; API trả phẳng khớp `types.ts` |
| 8 | `shopee_account_videos` | `id UUID PK`, `user_id`, `account_id`, `post_id TEXT`, `video_id TEXT`, `caption`, `cover_url`, `video_url`, `products_count INT`, `products_json JSONB`, `stats_json JSONB`, `posted_at`, `synced_at`, `UNIQUE(user_id, account_id, post_id)` | Tab "Video trên kênh" trong Account Drawer |
| 9 | `tiktok_channels` | `id UUID PK`, `user_id`, `handle`, `source_url`, `display_name`, `nickname`, `sec_uid`, `tiktok_user_id`, `avatar_url`, `follower_count BIGINT`, `heart_count BIGINT`, `profile_video_count INT`, `max_videos INT`, `only_with_products BOOLEAN NULL`, `min_views INT NULL`, `crawl_status`, `crawl_error`, `last_crawl_count`, `last_new_videos`, `last_updated_videos`, `last_crawled_at`, `notes`, `archived_at`, `UNIQUE(user_id, handle) WHERE archived_at IS NULL` | Giữ `only_with_products` & `min_views` nullable (`NULL = kế thừa user_settings`) |
| 10 | `tiktok_videos` | `id UUID PK`, `user_id`, `channel_id`, `video_id TEXT`, `description`, `duration_sec INT`, `cover_url`, `play_url`, `play_api_url`, `tt_chain_token`, `views BIGINT`, `likes BIGINT`, `comments BIGINT`, `shares BIGINT`, `has_shop_product BOOLEAN`, `is_ec_video BOOLEAN`, `local_status TEXT CHECK (local_status IN ('REMOTE','DOWNLOADED','MIXED'))`, `asset_id TEXT`, `mix_status TEXT`, `latest_render_id UUID`, `latest_render_asset_id TEXT`, `last_preset_name TEXT`, `created_time TIMESTAMPTZ`, `updated_at`, `UNIQUE(user_id, video_id)` | `video_id` lưu `TEXT` tránh mất độ chính xác 64-bit; đồng bộ tự động qua `check_assets` |
| 11 | `tiktok_products` | `id UUID PK`, `user_id`, `product_id TEXT`, `title`, `anchor_keyword`, `category_path`, `cover_url`, `images_json JSONB`, `selected_image_index INT`, `crop_box_json JSONB`, `auto_match_status`, `updated_at`, `UNIQUE(user_id, product_id)` | Lưu danh sách ảnh & tọa độ crop ảnh cho tìm kiếm Shopee |
| 12 | `tiktok_video_products` | `PK (user_id, video_id, product_id)`, `created_at`, Composite FK `(user_id, video_id) REFERENCES tiktok_videos(user_id, video_id) ON DELETE CASCADE`, Composite FK `(user_id, product_id) REFERENCES tiktok_products(user_id, product_id) ON DELETE CASCADE` | Bảng nối N-N video TikTok ↔ sản phẩm giỏ hàng |
| 13 | `shopee_products` | `id UUID PK`, `user_id`, `external_id TEXT`, `item_id TEXT`, `shop_id TEXT`, `shop_name`, `is_mall BOOLEAN`, `title`, `price_vnd BIGINT`, `sold_count INT`, `rating_star NUMERIC(3,2)`, `comm_rate NUMERIC(6,4)`, `offer_link`, `image_url`, `images_json JSONB`, `updated_at`, `UNIQUE(user_id, external_id)` | `item_id`, `shop_id` lưu `TEXT` |
| 14 | `product_matches` | `id UUID PK`, `user_id`, `tiktok_product_id UUID`, `shopee_product_id UUID`, `confidence NUMERIC(5,4)`, `image_score NUMERIC(5,4)`, `text_score NUMERIC(5,4)`, `status TEXT CHECK (status IN ('CONFIRMED','REVIEW','REJECTED','INVALIDATED'))`, `source TEXT`, `image_index INT`, `crop_box_json JSONB`, `created_at`, `updated_at`, `UNIQUE(user_id, tiktok_product_id, shopee_product_id)` | Tối đa 5 SP `CONFIRMED` cho mỗi SP TikTok |
| 15 | `match_audit` | `id BIGSERIAL PK`, `user_id`, `tiktok_product_id UUID`, `shopee_product_id UUID`, `action TEXT`, `old_status TEXT`, `new_status TEXT`, `meta_json JSONB`, `created_at` | Lịch sử duyệt/khóa/hủy ghép SP |
| 16 | `download_jobs` | `id UUID PK`, `user_id`, `video_id TEXT`, `device_machine_id TEXT`, `status TEXT CHECK (status IN ('QUEUED','DOWNLOADING','COMPLETED','FAILED','CANCELLED'))`, `asset_id TEXT`, `byte_size BIGINT`, `error TEXT`, `created_at`, `updated_at`, Composite FK `(user_id, video_id) REFERENCES tiktok_videos(user_id, video_id) ON DELETE CASCADE` | Theo dõi hàng đợi tải MP4 về từng PC |
| 17 | `media_assets` | `id UUID PK`, `user_id`, `asset_id TEXT`, `kind TEXT CHECK (kind IN ('SOURCE','RENDER','THUMB'))`, `device_machine_id TEXT NOT NULL`, `byte_size BIGINT`, `md5 TEXT`, `sha256 TEXT`, `duration_ms BIGINT`, `width INT`, `height INT`, `created_at`, **`UNIQUE(user_id, device_machine_id, asset_id)`** | Hỗ trợ Multi-PC (2–5 máy): cùng `asset_id` có thể tồn tại độc lập trên từng PC, chỉ lưu `asset_id` trừu tượng |
| 18 | `mix_presets` | `id UUID PK`, `user_id`, `name TEXT`, `description TEXT`, `params_json JSONB`, `is_default BOOLEAN`, `created_at`, `updated_at`, `UNIQUE(user_id, name)` | Cấu hình FFmpeg Android-Clean (`signature/05`) |
| 19 | `render_jobs` | `id UUID PK`, `user_id`, `video_id TEXT`, `preset_id UUID`, `device_machine_id TEXT`, `status TEXT CHECK (status IN ('QUEUED','RUNNING','COMPLETED','FAILED','CANCELLED'))`, `output_asset_id TEXT`, `byte_size BIGINT`, `duration_ms BIGINT`, `error TEXT`, `created_at`, `updated_at`, Composite FK `(user_id, video_id) REFERENCES tiktok_videos(user_id, video_id) ON DELETE CASCADE` | Tự dọn kẹt sau restart bằng `recover_stale_background_jobs` |
| 20 | `publish_campaigns` | `id UUID PK`, `user_id`, `name TEXT`, `account_id UUID`, `channel_handles_json JSONB`, `daily_quota INT`, `start_time_hhmm TEXT`, `end_time_hhmm TEXT`, `jitter_minutes INT`, `caption_template TEXT`, `auto_attach_product BOOLEAN`, `enabled BOOLEAN`, `created_at`, `updated_at` | Chiến dịch đăng tự động hằng ngày |
| 21 | `publish_jobs` | `id UUID PK`, `user_id`, `idempotency_key TEXT`, `account_id UUID`, `campaign_id UUID`, `tiktok_video_id TEXT`, `local_asset_id TEXT`, `caption TEXT`, `shopee_products_json JSONB`, `status TEXT CHECK (status IN ('QUEUED','SCHEDULED','PREPARING_MIX','READY','RUNNING','RETRY_WAIT','PUBLISHED','DRYRUN_OK','FAILED','OUTCOME_UNKNOWN','CANCELLED'))`, `checkpoint TEXT`, `attempt_count INT DEFAULT 0`, `next_retry_at TIMESTAMPTZ`, `lease_token UUID`, `lease_expires_at TIMESTAMPTZ`, `target_date DATE NOT NULL`, `scheduled_at TIMESTAMPTZ`, `executed_at TIMESTAMPTZ`, `published_post_id TEXT`, `published_post_url TEXT`, `response_code INT`, `error_code TEXT`, `error_message TEXT`, `created_at`, `updated_at`, Composite FK `(user_id, tiktok_video_id) REFERENCES tiktok_videos(user_id, video_id) ON DELETE SET NULL`, `UNIQUE(user_id, idempotency_key) WHERE idempotency_key <> ''`, `UNIQUE(user_id, account_id) WHERE status = 'RUNNING'` | Khớp 100% `PublishJobStatus` V2 (gồm cả `DRYRUN_OK` & `QUEUED`); cột `target_date` (`Asia/Ho_Chi_Minh`) cho quota ngày `D` |
| 22 | `publish_job_transitions` | `id BIGSERIAL PK`, `user_id`, `job_id UUID REFERENCES publish_jobs(id) ON DELETE CASCADE`, `from_status TEXT`, `to_status TEXT`, `checkpoint TEXT`, `note TEXT`, `created_at` | Dấu vết từng bước checkpoint để đối soát `OUTCOME_UNKNOWN` |
| 23 | `user_settings` | `PK (user_id, key)`, `value_json JSONB NOT NULL`, `revision INT NOT NULL DEFAULT 1`, `updated_at` | Đủ 39 cài đặt chuẩn chia 6 nhóm của V2 |
| 24 | `activity_events` | `id BIGSERIAL PK`, `user_id`, `level TEXT`, `area TEXT`, `action_status TEXT`, `message TEXT`, `account_name TEXT`, `video_id TEXT`, `job_id UUID`, `response_code INT`, `created_at` | Tự dọn log > 90 ngày bởi `cleanup_expired_records()` |

---

## 5. Bộ 10 Hàm PostgreSQL `SECURITY DEFINER` Hẹp Quyền (7 Core + 3 Admin — Bắt Buộc cho `svs_app`)

> Mọi hàm đều thiết lập `SET search_path = public`, thực thi `REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC;` và chỉ cấp `GRANT EXECUTE ... TO svs_app;` (kế thừa trực tiếp chuẩn bảo mật từ V2 migrations `008`–`011`). Riêng 3 hàm Admin (#8–#10) **bắt buộc xác minh lại trong chính SQL**: `IF NOT EXISTS (SELECT 1 FROM users WHERE id = p_admin_user_id AND role = 'admin' AND is_suspended = FALSE) THEN RAISE EXCEPTION 'admin_required'; END IF;`.

| # | Tên hàm & Chữ ký | Mục đích & Lý do cần `SECURITY DEFINER` | Logic cốt lõi bắt buộc |
| :-: | :--- | :--- | :--- |
| 1 | `lookup_user_session_by_hash(p_token_hash TEXT)` → `TABLE(session_id UUID, user_id UUID)` | Phục vụ `POST /api/v3/auth/refresh` & `/logout` trước khi biết `user_id` | Chỉ tra đúng 1 dòng theo `refresh_token_hash = p_token_hash LIMIT 1`; sau khi có `user_id`, Backend mở `with_tenant_tx(user_id)` kiểm tra `rotated_at`/`revoked_at`/`expires_at` dưới RLS đầy đủ |
| 2 | `authenticate_desktop_device(p_token_hash TEXT)` → `TABLE(user_id UUID, machine_id TEXT, hostname TEXT)` | Phục vụ xác thực `WSS /ws/desktop` từ `ShopeeVideo.exe` trước khi biết `user_id` | Join `desktop_devices` với `users`, chỉ trả 1 dòng khi `d.token_hash = p_token_hash AND u.is_suspended = FALSE LIMIT 1` |
| 3 | `get_runnable_publish_jobs(max_rows INT DEFAULT 10)` → `TABLE(id UUID, user_id UUID)` | Phục vụ ARQ Scheduler (`worker`) quét bài đến hạn xuyên nhiều tenant | `JOIN users u ON u.id = p.user_id AND u.is_suspended = FALSE` + `JOIN shopee_accounts a ON a.id = p.account_id AND a.archived_at IS NULL AND a.enabled = TRUE`; lấy bài `SCHEDULED (<= NOW())`, `READY`, hoặc `RETRY_WAIT (checkpoint='CLAIMED' AND attempt_count < 3 AND next_retry_at <= NOW())`, **chống starvation đa tenant** bằng `NOT EXISTS (... status='RUNNING' cùng user_id, account_id)` + `FOR UPDATE SKIP LOCKED` + chuyển `READY` nguyên tử |
| 4 | `recover_stale_running_publish_jobs(stale_minutes INT DEFAULT 15)` → `INT` | Phục vụ ARQ Scheduler phục hồi bài `RUNNING` quá hạn `lease_expires_at` mà **tuyệt đối không đăng trùng** | Chỉ tự retry (`RETRY_WAIT`) khi `checkpoint = 'CLAIMED' AND attempt_count < 3`; mọi checkpoint đã phát sinh side-effect ngoài (`UPLOAD_RECEIPTED`, `PUBLISH_SENT`) **bắt buộc chuyển sang `OUTCOME_UNKNOWN`** chờ đối soát |
| 5 | `recover_stale_background_jobs(stale_minutes INT DEFAULT 30)` → `TABLE(render_recovered INT, preparing_mix_recovered INT)` | Phục vụ lúc khởi động `worker` & cron định kỳ dọn job bị treo do container restart | Đánh dấu `FAILED` cho `render_jobs` (`QUEUED`/`RUNNING` quá hạn) + đồng bộ `tiktok_videos.mix_status = 'FAILED'`, và đánh dấu `FAILED (PREPARE_INTERRUPTED)` cho `publish_jobs` kẹt ở `PREPARING_MIX` quá hạn |
| 6 | `cleanup_expired_records()` → `JSONB` | Phục vụ ARQ Cron hằng đêm (03:30 GMT+7) giữ DB nhẹ dưới 150 GB SSD | Dọn `user_sessions` hết hạn > 1 ngày hoặc revoked > 7 ngày; dọn `email_tokens` quá hạn > 1 ngày; dọn `activity_events` & `api_usage_ledger` cũ hơn 90 ngày; trả JSON số dòng đã xóa |
| 7 | `reset_all_desktop_devices_offline()` → `INT` | Phục vụ `lifespan` startup của container `api` dọn `desktop_devices.is_online = TRUE` bị kẹt sau restart/crash | Chạy `UPDATE desktop_devices SET is_online = FALSE WHERE is_online = TRUE;` (trạng thái thực vẫn đọc từ RAM `tunnel_hub`) |
| 8 | `admin_list_users_overview(p_admin_user_id UUID, p_usage_date DATE, p_search TEXT, p_limit INT, p_offset INT)` → `TABLE(...)` | Phục vụ `GET /api/v3/admin/users` cần đếm `shopee_accounts` và đọc `usage_daily` xuyên tất cả tenant dưới `FORCE RLS` | Kiểm tra cứng `p_admin_user_id` là `admin` active → join `users` + `plans` + đếm `shopee_accounts (archived_at IS NULL)` + `usage_daily(usage_date = p_usage_date)` phân trang |
| 9 | `admin_get_usage_summary(p_admin_user_id UUID, p_date_from DATE, p_date_to DATE, p_target_user_id UUID DEFAULT NULL)` → `TABLE(...)` | Phục vụ `GET /api/v3/admin/usage` thống kê `usage_daily` & `api_usage_ledger` xuyên tất cả tenant dưới `FORCE RLS` | Kiểm tra cứng `p_admin_user_id` là `admin` active → tổng hợp `tiktok_requests_used`, `shopee_requests_used`, `shopee_signs_used`, `publish_total_used` và top actions từ `api_usage_ledger` |
| 10 | `admin_update_plan(p_admin_user_id UUID, p_code TEXT, ...)` → `SETOF plans` | Phục vụ `PATCH /api/v3/admin/plans/{code}` trong khi vẫn giữ cứng `REVOKE WRITE ON TABLE plans FROM svs_app` | Kiểm tra cứng `p_admin_user_id` là `admin` active → cập nhật các thông số gói cước hợp lệ (`> 0`) và trả về dòng `plans` đã cập nhật |

---

## 6. Index hiệu năng & Tìm kiếm tiếng Việt không dấu

- Hàm immutable thuần PostgreSQL `unaccent_vi(text)` (dùng `translate(lower($1), ...)`) phục vụ `command-search` (`dam` khớp `Đầm`, `ao len` khớp `Áo Len`).
- Các index tổ hợp trọng yếu:
  - `idx_publish_jobs_runnable ON publish_jobs (status, scheduled_at, next_retry_at) WHERE status IN ('SCHEDULED','READY','RETRY_WAIT')`
  - `idx_publish_jobs_account_target_date ON publish_jobs (user_id, account_id, target_date) WHERE status IN ('SCHEDULED','PREPARING_MIX','READY','RUNNING','RETRY_WAIT','PUBLISHED')` *(phục vụ kiểm tra nhanh quota ngày tương lai `D` cho Lịch 7 ngày & Excel)*
  - `idx_tiktok_videos_user_filter ON tiktok_videos (user_id, channel_id, local_status, created_time DESC)`
  - `idx_api_usage_ledger_user_date ON api_usage_ledger (user_id, usage_date, provider)`
  - `idx_activity_events_user_created ON activity_events (user_id, created_at DESC)`
