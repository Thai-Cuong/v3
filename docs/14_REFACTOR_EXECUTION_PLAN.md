# 14 — Kế Hoạch Triển Khai Tái Cấu Trúc Chi Tiết v2.2 (Bước 0 + 5 Pha)

> **Căn cứ thiết kế:** [13_ARCHITECTURE_BLUEPRINT_V3.md](./13_ARCHITECTURE_BLUEPRINT_V3.md) *(Master Blueprint v2.2 — Design Lock `1A – 2B – 3A`)*  
> **Căn cứ kiểm thử:** [15_REFACTOR_TEST_PLAN_AND_AUDIT.md](./15_REFACTOR_TEST_PLAN_AND_AUDIT.md) *(39 Test Case mới + AST Fitness Tests)*  
> **Quy tắc kỷ luật:** Không nhảy pha; giữ nguyên các tên file/alias không cần churn (`frontend/src/api/schema.d.ts`, `models/auth.py`, `models/quota.py`, `core/quota`, alias env); kết thúc mỗi pha phải **100% test xanh** và có 1 commit sạch trên nhánh `refactor/clean-v3`.

---

## 0. Bước 0 — Chuẩn bị Mốc Git An Toàn (Trước Khi Chạm Code)

| Thứ tự | Thao tác cụ thể | Tiêu chí đạt |
| :-: | :--- | :--- |
| 0.1 | Chạy `git status --short` xác nhận toàn bộ các file đã chỉnh thuộc phạm vi audit + bộ tài liệu `docs/13..15` & `docs/README.md` (không lọt file tạm/secret `.env`). | Không có file rác hoặc bí mật lọt stage. |
| 0.2 | Commit mốc ổn định trên `main`: `chore: verified audit waves 1-3 + hotfix baseline & design lock v2.2`. | `git status` sạch trên `main`. |
| 0.3 | Tạo nhánh tái cấu trúc độc lập: `git checkout -b refactor/clean-v3`. | Đứng trên `refactor/clean-v3`; nhánh `main` giữ nguyên mốc xanh làm điểm rollback. |

---

## 1. Pha 1 — Nền Móng DB, SSOT & Tách Riêng Admin Portal (`1A` + `2B`)

### 1.1. Tầng Database — Migration `005_admin_separation_and_clean_schema.py` *(revision `005_admin_separation_schema`)*
Thực thi nguyên tử dưới `svs_migrator` theo đúng 6 bước (đầy đủ `upgrade()` và `downgrade()`):
1. **Tạo 3 bảng Global mới (KHÔNG bật RLS):**
   - `admin_users` (`id`, `email UNIQUE`, `password_hash`, `full_name`, `role CHECK IN ('super_admin','operator')`, `is_active`, `totp_secret_enc`, `failed_login_count`, `locked_until`, `last_login_at`, `created_at`, `updated_at`).
   - `admin_sessions` (`id`, `admin_id FK CASCADE`, `refresh_token_hash UNIQUE`, `user_agent`, `ip_address`, `expires_at`, `rotated_at`, `revoked_at`, `created_at`).
   - `admin_audit_logs` (`id BIGSERIAL`, `admin_id FK SET NULL`, `action`, `target_type`, `target_id`, `before_json`, `after_json`, `reason`, `ip_address`, `created_at`) + index `(created_at DESC)` và `(target_type, target_id)`.
2. **Nâng cấp các bảng hiện hữu (Additive & Non-Destructive):**
   - `plans`: `ADD COLUMN duration_days INT NULL`, `ADD COLUMN updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`, backfill `duration_days = NULLIF((extra_limits_json->>'duration_days')::INT, 0)`, xóa key `'duration_days'` khỏi JSONB rồi `RENAME COLUMN extra_limits_json TO fair_use_json`.
   - `users`: `ADD COLUMN suspended_reason TEXT NOT NULL DEFAULT ''`.
   - `mix_presets`: `ALTER TABLE mix_presets ADD CONSTRAINT uq_mix_presets_user_id UNIQUE (user_id, id)`.
   - `publish_campaigns`: `ADD COLUMN last_scheduled_date DATE NULL`.
   - `publish_jobs`: `ADD COLUMN target_machine_id TEXT NULL`, `ADD COLUMN preset_id UUID NULL`, kèm **PG16 composite FK chống rò cross-tenant**:
     `ALTER TABLE publish_jobs ADD CONSTRAINT fk_publish_jobs_preset FOREIGN KEY (user_id, preset_id) REFERENCES mix_presets (user_id, id) ON DELETE SET NULL (preset_id);`
   - `tiktok_videos`: `CREATE INDEX IF NOT EXISTS ix_tiktok_videos_user_mix_status ON tiktok_videos (user_id, mix_status)`.
   - *(Không thêm cột retry cho `email_outbox` — OTP sống 15p không retry qua worker.)*
3. **Cập nhật & Bổ sung đủ 17 hàm SQL `SECURITY DEFINER` (bắt buộc `DROP FUNCTION IF EXISTS` trước khi đổi chữ ký):**
   - `DROP FUNCTION IF EXISTS` rồi tạo lại các hàm đổi `RETURNS TABLE` / tên tham số: `get_runnable_publish_jobs(INT)` *(trả thêm `attempt_count`)*, `recover_stale_running_publish_jobs(INT)`, `recover_stale_background_jobs(INT)` *(thêm `download_jobs` >30m)*, `admin_list_users_overview(...)` *(bỏ `role`, thêm `suspended_reason`)*, `admin_get_usage_summary(...)`, và `DROP FUNCTION IF EXISTS admin_update_plan(...)`.
   - Cập nhật `cleanup_expired_records()` (dọn thêm `admin_sessions` hết hạn & `email_outbox` >90 ngày).
   - Tạo mới: `get_due_publish_campaigns(DATE)`, `get_users_for_disk_gc()`, `admin_get_customer_workspace(UUID, UUID, DATE)`, `admin_list_global_shopee_accounts(UUID, TEXT, TEXT, INT, INT)`, `admin_manage_plan(...)` *(chỉ `super_admin`)*, `admin_revoke_customer_sessions(UUID, UUID)`, `admin_release_shopee_uid(UUID, TEXT, BOOLEAN)` *(mở khóa `shopee_uid_registry` + archive `shopee_accounts` + **hủy toàn bộ `publish_jobs` thuộc `CANCELLABLE_PUBLISH_STATUSES`** trả `accounts_archived`, `jobs_cancelled`)*, và `admin_record_customer_notice(...)`.
4. **Gỡ cột `users.role` (Quyết định `2B` — Tuyệt đối KHÔNG `DELETE FROM users`):**
   - `ALTER TABLE users DROP CONSTRAINT IF EXISTS users_role_check;` *(tên constraint thực PG sinh ở `001`)*
   - `ALTER TABLE users DROP CONSTRAINT IF EXISTS ck_users_role;`
   - `ALTER TABLE users DROP COLUMN IF EXISTS role;`
   - Bảo toàn 100% dữ liệu trên cả **25 bảng `ON DELETE CASCADE`** (24 bảng Tenant + `email_tokens`).
5. **Áp ma trận `GRANT` / `REVOKE` tối thiểu cho `svs_app`:**
   - `admin_audit_logs`: **chỉ `SELECT, INSERT`** (cấm `UPDATE, DELETE`); `GRANT USAGE, SELECT ON SEQUENCE admin_audit_logs_id_seq TO svs_app`.
   - `admin_users`: `SELECT, INSERT, UPDATE` (cấm `DELETE`).
   - `admin_sessions`: `SELECT, INSERT, UPDATE, DELETE`.
   - `REVOKE EXECUTE FROM PUBLIC` + `GRANT EXECUTE ... TO svs_app` cho toàn bộ 17 hàm.
6. **Viết đầy đủ `downgrade()`** đảo ngược sạch các bước 1–5 (vượt qua `alembic downgrade 001_initial_v3_schema → upgrade head`).

### 1.2. Tầng Backend — Tách Auth/Admin, CLI & SSOT Lõi
| Nhóm file | Hành động | Nội dung chi tiết |
| :--- | :--- | :--- |
| `backend/app/models/admin.py` | **Tạo mới** | ORM `AdminUser`, `AdminSession`, `AdminAuditLog`. *(Giữ nguyên tên file `models/auth.py` và `models/quota.py` để giảm churn.)* |
| `backend/app/models/{auth,studio,publishing}.py` | **Cập nhật** | `Plan` (`duration_days`, `fair_use_json`, `updated_at`), `User` (bỏ `role`, thêm `suspended_reason`), `MixPreset` (`UNIQUE(user_id, id)`), `PublishCampaign` (`last_scheduled_date`), `PublishJob` (`target_machine_id`, composite FK `preset_id`). |
| `backend/app/core/config.py`, `.env.example`, `docker-compose.yml` | **Cập nhật** | Thêm `SVS_BOOTSTRAP_ADMIN_EMAIL`, `SVS_BOOTSTRAP_ADMIN_PASSWORD`, `SVS_BOOTSTRAP_ADMIN_NAME` (mật khẩu rỗng trong `.env.example` để đạt `test_p4_t2_infra_prod_acceptance.py`). **Giữ nguyên** các alias env tương thích ngược. |
| `START_V3_LOCAL.bat` (`L136–149`) | **Cập nhật** | Xóa `SVS_BOOTSTRAP_ADMIN_PASSWORD` khỏi sub-shell Frontend/Desktop (giống các secret khác), giữ strict CRLF. |
| `backend/app/main.py` | **Cập nhật** | Bỏ `_try_import_optional_module` sang import tường minh (fail-fast); gọi `bootstrap_admin_if_configured()` (idempotent) trong `lifespan`. |
| `backend/app/cli.py` | **Tạo mới** | CLI `create-admin`, `reset-admin-password`, `disable-admin` chạy trên `DATABASE_URL`. |
| `backend/app/core/{constants,parsers,deps,logging}.py` | **Tạo mới** | `constants.py` (SSOT trạng thái/mã lỗi), `parsers.py`, `deps.py` (`get_current_customer`, `get_current_admin`, `require_super_admin`, `require_active_plan`), `logging.py` (structured JSON + `correlation_id`/`job_id` contextvars). |
| `backend/app/core/quota/` *(chuyển `core/quota.py` 707L thành package)* | **Tái cấu trúc** | `core/quota/{__init__.py,plan_limits.py,guard.py}` re-export 100% symbol cũ (0 vỡ 20 file test); đổi `extra_limits_json` → `fair_use_json`; đọc `plan.duration_days`; thêm `tiktok_crawl_cooldown_sec` (cho phép `>= 0`) vào `CUSTOM_LIMIT_KEYS`, `sanitize_custom_limits`, `resolve_effective_plan`. |
| `backend/app/core/security.py` & `security_guard.py` | **Cập nhật** | JWT bắt buộc `aud="customer" \| "admin"`; cookie thứ 2 `svs_admin_refresh` (`Path=/api/v3/admin/auth`); thêm `"/api/v3/admin/auth/refresh"` vào `ANTI_REPLAY_EXEMPT_PATHS`; xóa alias chết `"/api/v3/studio/apply-bulk"`; giải mã `expected_audience` theo prefix; thêm `revoke_all_admin_tokens`. |
| `backend/app/core/database.py` | **Cập nhật** | Wrapper đủ 17 hàm SQL `SECURITY DEFINER`. |
| `backend/app/services/settings/settings_service.py` | **Tạo mới** | SSOT đọc/ghi 27 cài đặt UI + 2 khóa UI nội bộ + `tiktok.fallback_cookie_enc` (ẩn tuyệt đối khỏi GET). |
| `backend/app/services/admin/{admin_auth_service,admin_audit_service,admin_users_service,admin_plans_service,admin_shopee_analytics_service}.py` | **Tạo mới** | Tách gọn 5 service (tránh God File), 0 lần gọi `with_tenant_tx`, tự ghi `admin_audit_logs` (`before_json`/`after_json`/`ip`/`reason`), giữ đủ side-effect khi khóa user (`_disconnect_user_ws_hubs` + `revoke_all_user_tokens` + `admin_revoke_customer_sessions` sau `commit()`). |
| `backend/app/api/admin/{auth,admins,customers,plans,shopee,analytics,audit}.py` + `schemas/admin/*` | **Tạo mới** *(thay `routers/admin.py` 1.313L)* | - `auth.py`: `/api/v3/admin/auth/{login,refresh,logout,me,change-password}` *(MỚI)*<br>- `admins.py`: `GET/POST/PATCH /api/v3/admin/admins` *(MỚI — chỉ `super_admin`, Pha 1 dùng API + CLI)*<br>- `analytics.py`: `GET /api/v3/admin/usage` + `GET /api/v3/admin/system/health` *(MỚI — hiển thị trên `AdminShell`)*<br>- `audit.py`: `GET /api/v3/admin/audit-logs` *(MỚI)*<br>- Giữ nguyên **11 route hiện có**: `/users`, `/users/{id}/plan`, `/users/{id}/workspace`, `/usage`, `/shopee-accounts`, `/shopee-uids`, `/shopee-uids/{spc_u}/release`, `/plans` (CRUD). |
| `backend/app/routers/auth.py` & `ws.py` | **Cập nhật** | JWT `aud="customer"`, bỏ `role` khỏi `UserProfile`/`MeResponse`, giữ ngưỡng khóa `> 5` trả **HTTP `429` `ACCOUNT_LOCKED`**; chuẩn hóa `forgot-password`/`resend-verification` trả HTTP `200` chung; `/ws/web` chỉ nhận Customer ticket. |
| `backend/app/routers/channels.py` | **Cập nhật** | Xóa đủ **4 chỗ** tham chiếu `user.role` (`L813, L864, L889, L912`). |
| `infra/caddy/Caddyfile` | **Cập nhật** | Thêm khối comment mẫu đặt **trước `@api`** dùng `not remote_ip` (chưa bật mặc định, không thêm biến chết vào `docker-compose.yml`). |
| `infra/scripts/static_audit.py` | **Cập nhật** | Mở rộng Rule 4 (`L369`) quét thêm `backend/app/api/`; giữ kiểm tra `001` lịch sử và bổ sung kiểm tra `005_admin_separation_and_clean_schema.py`. |

### 1.3. Tầng Frontend — Tách Riêng Admin Portal (`/admin/*`)
| Nhóm file | Hành động | Nội dung chi tiết |
| :--- | :--- | :--- |
| `frontend/src/App.tsx` | **Cập nhật** | Rẽ nhánh `React.lazy`: `pathname.startsWith('/admin')` → `AdminApp`; chuyển hướng `#/admin` → `/admin`; còn lại → `CustomerApp`. |
| `frontend/src/apps/admin/*` | **Tạo mới** *(thay `pages/AdminPage.tsx` 2.285L)* | `AdminApp`, `AdminAuthProvider`, `AdminLoginPage`, `AdminShell` *(kèm thanh trạng thái `/api/v3/admin/system/health`)*, `api/{adminHttpClient,adminQueries}.ts`, 6 trang + 1 drawer (`UsersPage`, `CustomerWorkspaceDrawer`, `GlobalShopeeAccountsPage`, `UsageAnalyticsPage`, `PlansPage`, `ShopeeUidsPage`, `AuditLogsPage`). |
| `frontend/src/shared/{router,types}.ts`, `AppShell.tsx`, `ShellModals.tsx` | **Cập nhật** | Gỡ hoàn toàn `admin` khỏi `NavRoute`, `ROUTE_PATHS`, `NAV_ITEMS`, `GlobalCommandPalette`, `QuotaPlanModal`, và bỏ `AuthUser.role`. Cập nhật đồng bộ **18/21 file test FE** bị ảnh hưởng bởi việc xóa `AuthUser.role` + thêm bài test AST khóa biên giới import `apps/customer` ↔ `apps/admin`. |

**Cổng Nghiệm Thu Pha 1:** Vượt qua `TC-R1.1` → `TC-R1.15` + toàn bộ test BE/FE/Infra → Commit `refactor(phase-1): separate admin portal, migration 005 & core ssot`.

---

## 2. Pha 2 — Tái Cấu Trúc Backend (Tách Đủ Toàn Bộ File >650L) & Nâng Cấp Worker

> **Chiến lược thực thi cuốn chiếu theo từng domain** (để dễ review `git diff` từng bước: `publishing` → `accounts/shopee` → `channels/tiktok` → `matching` → `studio/library` → `system/infra/workers`).

### 2.1. Ma trận tách ĐẦY ĐỦ toàn bộ siêu file Backend (bao gồm cả 11 file >600L từng bị sót)
| File cũ (Số dòng thật) | Cấu trúc mới (mọi file <=650L, mục tiêu 150–450L) | Lưu ý kỹ thuật |
| :--- | :--- | :--- |
| `routers/publishing.py` (2.918L) + `services/sheet_importer.py` (725L) | `api/customer/publishing/{jobs,campaigns,sheets,overview}.py` + `services/publishing/{caption_builder,slot_planner,job_service,campaign_service}.py` + `services/publishing/sheets/{importer,exporter}.py` | Lưu & xuất `preset_id`, định tuyến `target_machine_id`. |
| **`services/publish_executor.py` (2.375L)** | **`services/publishing/executor/{pipeline,asset_resolver,desktop_router,media_uploader,shopee_publisher,retry_policy}.py`** | Chia đúng 5 stage pipeline; `desktop_router` đọc Redis `desktop:online:*` ở `worker`; truyền `correlation_id`/`job_id` xuống Desktop RPC. |
| `routers/accounts.py` (2.472L) + **`services/shopee_gateway.py` (1.105L)** | `api/customer/{accounts_crud,accounts_sync}.py` + `services/shopee/{headers,cookie_parser,account_service,gateway_profile,gateway_timeline,gateway_analytics}.py` | Tách CRUD/UID-lock khỏi sync timeline/perf/notif. |
| `routers/system.py` (2.192L) + **`services/task_tracker.py` (753L)** | `api/customer/system/{dashboard,settings,events_tasks}.py` + `services/infra/task_tracker/{store,aggregator}.py` + `services/infra/{activity_log,webhook_notifier}.py` | `GET /tasks` chỉ đọc; gọi `sync_gc_policy` khi đổi `storage.retention_days`; tránh biến `system.py` thành God File mới. |
| `routers/matching.py` (1.925L) + **`services/matcher_engine.py` (1.312L)** | `api/customer/matching.py` + `services/matching/{image_crop,search_engine,pdp_fetcher,match_service}.py` | Giữ `refresh_commissions` dùng `SIGNED_MOBILE` theo `AUD-010` (đồng bộ docstring); bỏ hardcoded `device_id`; **1 hàm advisory lock duy nhất cho cả `confirm`, `bulk-confirm` và `save/replace` (`L1729`)**. |
| `routers/library.py` (1.844L) + **`routers/channels.py` (1.010L)** + **`services/tiktok_crawler.py` (1.284L)** | `api/customer/{library,channels}.py` + `services/tiktok/{channel_service,crawler_service,parser,product_extractor,download_service}.py` | `download_service` dùng chung cho `library` & `auto_prepare`. |
| `routers/studio.py` (1.303L) + **`services/auto_prepare.py` (735L)** | `api/customer/studio.py` + `services/studio/{presets,mix_service,media_gc,auto_prepare}.py` | `MixService` SSOT merge đủ cài đặt FFmpeg; `auto_prepare.py` rút gọn <450L, 0 import ngược lên `api/`. |
| **`services/egress_client.py` (710L)** | `services/infra/egress_client.py` (<500L) | Xóa ~170L SSRF copy-paste (`L95–265`), gọi thẳng `core/ssrf.py` (613L, dưới trần 650L). |
| `routers/auth.py` (1.074L) + `desktop.py`, `health.py`, `ws.py`, `internal.py` | `api/customer/{auth,desktop}.py` + `api/{health,ws,internal}.py` + `services/auth/customer_auth_service.py` | Tách nghiệp vụ auth ra service; xóa sạch thư mục `app/routers/` cũ sau khi chuyển xong. |

### 2.2. Nâng cấp Cụm Worker, Observability & Ranh giới Transaction
- `services/infra/tunnel_hub.py` + `core/redis_client.py`: Ghi/gia hạn/xóa `desktop:online:{uid}:{machine_id}` (TTL 45s) trên Redis Queue; truyền `correlation_id` từ HTTP `X-Request-Id` vào payload JSON-RPC.
- `services/infra/tunnel_proxy_client.py` + `workers/arq_settings.py`: Bỏ `_try_import_optional_worker_module`; truyền `tunnel_proxy_client=ctx.get("tunnel_proxy_client")` vào `PublishExecutor` tại `_resolve_worker_executor(ctx)`; đóng sạch `await proxy.aclose()` khi shutdown.
- `workers/scheduler.py`: Thêm cron 15p `run_daily_campaigns_tick`; dùng `attempt_count` trả về từ `get_runnable_publish_jobs` cho `_job_id = f"pub:{job_id}:a{attempt_count}"`; nhả `lease_token`/`lease_expires_at` trên **cả `deferred_account_busy` và `deferred_user_concurrency`**.
- `workers/{recovery,prewarmer,maintenance}.py`: Cron 6h `run_desktop_disk_gc_tick`; tuân thủ nguyên tắc chỉ bắn `realtime.emit` / webhook sau `session.commit()`.
- **Đồng bộ OpenAPI:** Chạy `python infra/scripts/export_openapi.py` + `npm run gen:api` cập nhật **`frontend/src/api/schema.d.ts`** (giữ nguyên đường dẫn!).

**Cổng Nghiệm Thu Pha 2:** Vượt qua `TC-R2.1` → `TC-R2.9` + toàn bộ 219+ BE tests → Commit `refactor(phase-2): clean backend domain services, 5-stage executor & worker fixes`.

---

## 3. Pha 3 — Tái Cấu Trúc Frontend (Tách Đủ Toàn Bộ 13 File >650L — Giữ 100% UI/UX)

| File cũ (Số dòng thật) | Cấu trúc mới (mọi file <=650L, mục tiêu 150–400L) | Ghi chú |
| :--- | :--- | :--- |
| `shared/authContext.tsx` (955L) | `apps/customer/shell/{CustomerAuthProvider,ShellUIProvider,JobTrayProvider}.tsx` | Tách độc lập 3 state domain. |
| `api/client.ts` + fetch Blob rời rạc | `shared/api/httpClient.ts` (JSON + Blob) + `shared/constants/status.ts` | Giữ nguyên `src/api/schema.d.ts` tại chỗ. |
| `components/ShellModals.tsx` (1.100L) | `apps/customer/shell/modals/{GlobalCommandPalette,DesktopManagerModal,QuotaPlanModal,ChangePasswordModal}.tsx` | Giữ đúng tên export quen thuộc (`GlobalCommandPalette`, `DesktopManagerModal`). |
| `pages/PublishingPage.tsx` (2.607L) + **`PublishJobDetailSheet.tsx` (676L)** | `apps/customer/features/publishing/{PublishingPage,JobsTab,CampaignsTab,CalendarTab,SheetImportTab,CreateJobModal,CampaignModal,JobDetailSheet,JobTimelineSection}.tsx` | Tách gọn `PublishJobDetailSheet` (đã có sẵn) thành `JobDetailSheet` + `JobTimelineSection`. |
| `pages/LibraryPage.tsx` (1.711L) | `apps/customer/features/library/{LibraryPage,SavedViewsBar,QuickRunModal,VideoDetailSheet,DownloadQueueDrawer}.tsx` | Dùng chung `shared/utils/video.ts`. |
| `pages/StudioPage.tsx` (1.600L) | `apps/customer/features/studio/{StudioPage,PresetRibbon,PresetEditorSheet,ABPreviewModal}.tsx` | Tách editor & A/B preview. |
| **`pages/accounts/AccountDetailDrawer.tsx` (1.242L)** + **`AccountFormModal.tsx` (814L)** | `apps/customer/features/accounts/{AccountsPage,AccountFormModal,CookieProxySection,BulkImportModal}.tsx` + `drawer/{AccountDetailDrawer,OverviewTab,TimelineTab,FinanceTab,PermissionsTab,NotificationsTab}.tsx` | Tách đủ 5 tab drawer & khu vực cookie/proxy. |
| **`pages/SettingsPage.tsx` (1.090L)** | `apps/customer/features/settings/{SettingsPage,SettingsFormSections,DiagnosticsPanel}.tsx` | Gọn dưới 400L/file. |
| **`pages/MatchingPage.tsx` (1.001L)** + **`MatchingSearchModal.tsx` (902L)** | `apps/customer/features/matching/{MatchingPage,MatchRowCard,SearchModal,CropBoxEditor,CompareModal,useMatchHelpers}.tsx` | Bỏ lặp helper 3 chỗ. |
| **`pages/ChannelsPage.tsx` (857L)** | `apps/customer/features/channels/{ChannelsPage,ChannelFormModal,ChannelVideosDrawer}.tsx` | Tách drawer video kênh. |
| **`components/AuthViews.tsx` (698L)** | `apps/customer/features/auth/{LoginView,RegisterView,VerifyEmailView,ResetPasswordView}.tsx` | Tách 4 màn hình auth riêng. |

**Cổng Nghiệm Thu Pha 3:** Vượt qua `TC-R3.1` → `TC-R3.4` + bài test AST khóa biên giới FE (`TC-R1.15`) + `tsc --noEmit` + `vite build` + 100% Vitest (cập nhật sạch toàn bộ 21/21 file test FE) → Commit `refactor(phase-3): modularize customer frontend & shared ssot`.

---

## 4. Pha 4 — Chuẩn Hóa Desktop Companion (Go 1.24) & Unified `DiskGC`

| Hạng mục | File cũ (số dòng) → Cấu trúc mới (<=650L) | Lưu ý kỹ thuật chống đỏ CI / hồi quy |
| :--- | :--- | :--- |
| **SSRF + uTLS SSOT** | Copy CIDR 3 nơi + `uploader/utls_okhttp.go` → `internal/netguard/{ssrf,utls_okhttp}.go` | Viết `net.Dialer.Control` (cho `TC-R4.1`); port `utls_okhttp.go` sang `bogdanfinn/utls.UClient` (**5 tham số**) giữ nguyên `dialProxyConnect`; xóa `refraction-networking/utls` khỏi `go.mod` & chạy `go mod tidy`. |
| **Media Store & Unified DiskGC** | **`internal/media/store.go` (616L)** → `media/store.go` (index & CRUD) + **`media/disk_gc.go`** (GC hợp nhất) | Hợp nhất `CleanupWithProtection` + `RunDiskGC`: quét đủ 3 thư mục (`MediaDir`, `RenderDir`, `ThumbDir`), giữ trần **LRU `10 GB`**, nhận `protectedIDs` (cắt hậu tố `_frame` cho `{assetID}_frame.jpg`), thêm `.tmp` vào `isTempArtifactName`, chuẩn hóa tuổi tệp tạm **2 giờ**. Offline loop chỉ dọn `.part`/`.tmp` >2h. Cập nhật `store_test.go`. |
| **Magic-byte & FFmpeg Mix** | Magic-byte lặp → `media/magic.go`; **`ffmpeg_mix.go` (877L)** → `media/{ffmpeg_mix,ffmpeg_filtergraph}.go` | `media/magic.go` **bắt buộc giữ box ISO BMFF `"skip"`** (từ `localhttp/server.go:451`). |
| **Uploader & LocalHTTP** | **`uploader/shopee_cdn.go` (839L)** → `uploader/{s3_sigv4,wangsu,cover,mp4_mutate}.go`; **`localhttp/server.go` (543L)** → `localhttp/{server,cors,handlers_media,handlers_import}.go` | Khớp 100% cây thư mục trong Tài liệu 13. |
| **Lifecycle, Tray & Tunnel** | `cmd/shopeevideo/main.go` (606L) → `main.go` (<80L) + `internal/app/{runtime,single_instance_windows,single_instance_other,confirm_windows,confirm_other,main_test}.go`<br>`tray_windows.go` (1.091L) → `tray/{manager,window_windows,menu_windows,icon_autostart_windows}.go`<br>`tunnel/client.go` (988L) → `tunnel/{client,dispatcher,task_state,concurrency}.go` + `handlers/*` | **Giữ nguyên package path của các biến `-ldflags`** trong `internal/config` và `internal/media` để `infra/scripts/build_desktop_release.ps1` tiêm version/URL/SHA256 bình thường. Thêm RPC `sync_gc_policy` + nhận/log `correlation_id`. |
| **Build Binary** | `desktop/ShopeeVideo.exe` | Chạy `infra/scripts/build_desktop_release.ps1`, xác minh PE resources (`RT_ICON`, `RT_MANIFEST`, `RT_VERSION 3.0.0.0`) & SHA-256. |

**Cổng Nghiệm Thu Pha 4:** Vượt qua `TC-R4.1` → `TC-R4.5` + `go vet ./...` + `go test -count=1 ./...` + build sạch `ShopeeVideo.exe` → Commit `refactor(phase-4): unify netguard, split media/uploader/tray/tunnel & unified diskgc`.

---

## 5. Pha 5 — Chuẩn Hóa Signer Pool (`list_templates` SSOT) & Đồng Bộ Tài Liệu

| Hạng mục | File cũ → Cấu trúc mới | Lưu ý kỹ thuật chống đỏ CI |
| :--- | :--- | :--- |
| **Cấu hình & Pytest** | `signer-pool/config.py` + `signer-pool/pytest.ini` *(MỚI)* | 100% đọc env (bỏ cứng `D:\APP\MinShopee` và `parent / "v2"`); đồng bộ `SVS_MAX_TCP_CONNS = 128`; đăng ký marker `qiling_slow` trong `pytest.ini`. |
| **Định danh SSOT** | `device_gen_3layer.py` (1.346L) → `profiles/{templates,integrity_hashes,identity,tlv_codec,storage}.py` | `identity.py` sinh đồng bộ 1 lần trước Stage-A (hết lệch `wifi_list`, `ime_list`, `storage_gb`, `gsf_id` và props trước Stage-A). |
| **Server, Workers & `list_templates`** | `pool_server.py` (1.010L) → `pool_server.py` (<400L) + `workers.py` | Thêm TCP RPC `list_templates` (xác thực `SIGNER_POOL_SECRET`); cập nhật `backend/app/workers/profile_prewarmer.py` gọi `list_templates` (cache 10p, bỏ qua tick an toàn khi restart) & xóa bảng nhân bản tại `L40–67`. |
| **Hộp đen Qiling** | `qiling_runtime/{__init__,exp9_runtime,s22_runtime}.py` → `qiling_core/{__init__,exp9_runtime,s22_runtime}.py` | ĐÓNG BĂNG lõi ARM64, chỉ trỏ đường dẫn qua `config.py`. |
| **Docker & Cross-Tests** | `signer-pool/Dockerfile` + `test_p4_t2_infra_prod_acceptance.py` + `test_p2_t2_signer_desktop_acceptance.py` + 4 file test Signer | Cập nhật `COPY` trong `Dockerfile`; sửa `test_p4_t2` quét `config.py` + `pool_server.py`; sửa `test_p2_t2` kiểm tra qua RPC `list_templates` thay vì load `device_gen_3layer.py`; thêm `encoding="utf-8"` cho 3 lệnh `subprocess.Popen` trong test signer. |
| **Vệ sinh Tài liệu (Bước chốt cuối Pha 5)** | `docs/01..12` & `docs/README.md` | Gắn banner `[LEGACY / SUPERSEDED BY DOC 13–15]` lên đầu các tài liệu `docs/01..12` để tránh mâu thuẫn ngữ cảnh cho lập trình viên và AI về sau. |

**Cổng Nghiệm Thu Pha 5:** Vượt qua `TC-R5.1` → `TC-R5.6` + Full Regression toàn bộ 5 phân hệ (BE + FE + Go + Signer + Infra) → Commit `refactor(phase-5): clean signer wrapper, list_templates ssot & docs hygiene`.

---

## 6. Cơ Chế Rollback & Merge về `main`

- Mỗi pha đều có commit xanh độc lập trên `refactor/clean-v3`; khi có sự cố có thể `git reset --hard` về commit xanh pha trước trong 1 giây.
- Chỉ merge `refactor/clean-v3` → `main` sau khi vượt qua 100% cổng nghiệm thu cả 5 pha + smoke test thực tế song song 2 tab `/` và `/admin/login`.
