# 13 — Bản Thiết Kế Kiến Trúc Chuẩn V3 (Master Architecture Blueprint v2.2 — Design Lock)

> **Trạng thái:** **Design Lock v2.2** — Đã chốt phương án **`1A – 2B – 3A`** và hoàn tất kiểm định chéo 3 vòng đối chiếu từng dòng mã nguồn thực tế.  
> **Tài liệu đi kèm bắt buộc:**  
> - Kế hoạch triển khai chi tiết theo file & pha: [14_REFACTOR_EXECUTION_PLAN.md](./14_REFACTOR_EXECUTION_PLAN.md)  
> - Đặc tả kiểm thử & thẩm định bộ test chuẩn (**39 Test Case**): [15_REFACTOR_TEST_PLAN_AND_AUDIT.md](./15_REFACTOR_TEST_PLAN_AND_AUDIT.md)
>
> **Hiện trạng hệ thống đã kiểm kê (Baseline trước tái cấu trúc):**  
> 30 bảng DB (`6 Global` không RLS + `24 Tenant` bật `FORCE RLS`, tổng **25 bảng** có `ON DELETE CASCADE` trỏ về `users.id`) · 10 hàm `SECURITY DEFINER` · 27 cài đặt UI chuẩn (6 nhóm) + 2 khóa trạng thái UI nội bộ + 1 khóa bí mật mã hóa · 8 container Docker Production · 14 JSON-RPC + 6 route Local HTTP trên `ShopeeVideo.exe` · 12 mẫu thiết bị (`8` bản live-verified 76B, `14` khóa toàn vẹn APK 3.86.40 / SDK 6500).
>
> **3 quyết định kiến trúc đã khóa:**
> - **`1A` — Cổng Admin riêng biệt:** `/admin/login`, API `/api/v3/admin/auth/*`, cookie `svs_admin_refresh` (`Path=/api/v3/admin/auth`), JWT `aud="admin"`.
> - **`2B` — Bảo toàn dữ liệu 100%:** Không xóa dòng `users` cũ (tránh `ON DELETE CASCADE` trên cả **25 bảng con**); bỏ cột `users.role` để 100% `users` là khách hàng thuần; khởi tạo `super_admin` sạch qua biến môi trường bootstrap hoặc CLI `create-admin`.
> - **`3A` — Triển khai an toàn theo mốc Git & 5 Pha:** Commit mốc đang xanh hiện tại trên `main` → tách nhánh `refactor/clean-v3` → đi tuần tự 5 Pha có nghiệm thu test xanh sau từng pha → đổi test khóa số cứng (`== 30 / 10 / 004_...`) sang test bất biến hành vi, bảo mật & AST kiến trúc.

---

## 1. Kiến trúc tổng thể & 6 Luật Chống Chắp Vá

```mermaid
flowchart TB
    subgraph Clients["2 Ung dung Web tach biet trong 1 codebase Frontend"]
        CU["Customer App (/*) - Khach hang su dung nghiep vu"]
        AD["Admin Portal (/admin/*) - Chi quan tri, KHONG co workspace"]
    end

    subgraph PC["May tinh khach hang (ShopeeVideo.exe - Go 1.24)"]
        LH["Local HTTP 127.0.0.1:17890 - /health /pair /media /thumb /frame /local/import"]
        TUN["WSS Tunnel Client - 15 JSON-RPC + Task Journal + HTTP Proxy"]
        FF["Media Engine - Download, FFmpeg Mix, CDN Upload, Unified DiskGC"]
    end

    EXT[("Internet ngoai - TikTok / Shopee / Shopee CDN")]

    subgraph VPS["May chu VPS (8 container Docker - mang svs_internal)"]
        CAD["Caddy 2 (443/80) - Chan /internal/*, Proxy API & WS"]
        MIG["Migrate (One-shot) - svs_migrator Alembic upgrade head"]
        API["API Gateway (FastAPI, --workers 1 uvloop) - Customer API, Admin API, TunnelHub & RealtimeHub"]
        WRK["ARQ Worker - Scheduler, Campaign Cron, Recovery, Prewarmer, DiskGC, Cleanup"]
        SIG["Signer Pool (TCP :9091) - 2 Sign + 1 Provision Worker (76B) + list_templates"]
        PG[("PostgreSQL 16 - 6 Global + 3 Admin Global + 24 FORCE RLS Tenant")]
        RQ[("Redis Queue - AOF + noeviction: ARQ, RL, Locks, Presence, Token Revoke")]
        RC[("Redis Cache - allkeys-lru: Search, PDP, Health Cache")]
    end

    CU <-->|"HTTPS + JWT(aud=customer) & WSS /ws/web"| CAD
    AD <-->|"HTTPS + JWT(aud=admin)"| CAD
    CU <-->|"Local CORS/PNA :17890 (0 byte MP4 qua VPS)"| LH
    TUN <-->|"Duong ong 2 chieu WSS /ws/desktop (JSON-RPC lenh & ket qua)"| CAD
    CAD <-->|"Proxy 2 chieu HTTP & WebSocket"| API
    MIG -->|"Chay 1 lan truoc api/worker"| PG
    API <--> PG
    API <--> RQ
    API <--> RC
    API <--> SIG
    WRK <--> PG
    WRK <--> RQ
    WRK <--> SIG
    WRK <-->|"HTTP Pooled /internal/tunnel/* & /internal/realtime/*"| API
    TUN <--> FF
    TUN <-->|"http_proxy / check_ip (bang IP mang nha ban)"| EXT
    FF <-->|"Tai MP4 / Upload thang len Shopee CDN"| EXT
    API -.->|"Chi khi tai khoan Shopee chon egress_mode=proxy"| EXT
```

### Luồng đi chi tiết qua Đường ống 2 chiều (`Server ↔ ShopeeVideo.exe`)

```mermaid
sequenceDiagram
    participant WEB as Trinh duyet (Customer App)
    participant WRK as ARQ Worker (VPS)
    participant API as API Gateway + TunnelHub (VPS)
    participant CAD as Caddy 2 (VPS :443)
    participant EXE as ShopeeVideo.exe (May tinh ban)
    participant EXT as TikTok / Shopee / Shopee CDN

    Note over EXE,API: 1. Mo san duong ong 24/7 (May tinh chu dong goi ra VPS, khong can mo port router)
    EXE->>CAD: Outbound WSS /ws/desktop (xac thuc device_token)
    CAD->>API: Chuyen tiep WSS vao TunnelHub (giu ket noi song tren RAM + Redis desktop:online:*)

    Note over WEB,EXT: 2. Server day lenh nguoc qua ong (kem correlation_id / job_id de truy vet)
    WEB->>API: Bam "Dang bai / Tai / Mix / Quet kenh" (HTTPS + X-Request-Id)
    WRK->>API: Hoac Worker goi noi bo POST /internal/tunnel/* (HTTP Pooled + X-Request-Id)
    API->>CAD: Day goi lenh JSON-RPC nguoc ra duong ong WSS
    CAD->>EXE: Truyen lenh (http_proxy / download / mix / upload_cdn / cleanup_storage)

    Note over EXE,EXT: 3. May tinh thuc thi tai cho & gui ket qua nguoc ve Server
    EXE->>EXT: Goi TikTok/Shopee bang IP nha ban hoac Upload MP4 thang len Shopee CDN
    EXT-->>EXE: Tra du lieu JSON / URL CDN
    EXE-->>CAD: Tra ket qua JSON nguoc lai qua dung ong WSS
    CAD-->>API: TunnelHub nhan ket qua & luu DB
    API-->>WRK: Tra ket qua ve Worker (neu Worker goi)
    API-->>WEB: Day tien do realtime len Trinh duyet (WSS /ws/web)
```

> **Ghi chú vận hành về `--workers 1` của container `api`:** Trạng thái online của máy tính được đồng bộ vào Redis Queue (`desktop:online:{uid}:{machine_id}` TTL 45s) để cả `PublishExecutor` lẫn cron `DiskGC` trong container `worker` kiểm tra được máy nào đang trực tuyến (thay thế `get_tunnel_hub().is_online()` vốn luôn trả `False` ở `worker`). Kết nối WebSocket thực tế vẫn giữ trên RAM của `api` (`--workers 1 --loop uvloop --http httptools`).

### 6 Luật Bất Di Bất Dịch (Chống Chắp Vá & Dễ Debug Dài Hạn)
1. **Phụ thuộc 1 chiều tuyệt đối (Strict One-Way Layering):**
   - `api/` *(HTTP Router mỏng, chỉ validate DTO & gọi Service)* → `services/` *(nghiệp vụ thuần)* → `models/` + `core/` *(hạ tầng & tiện ích dùng chung)*.
   - **Cấm tuyệt đối** `services/` hoặc `core/` import từ `api/`/`routers/`, và **cấm Router A import hàm private của Router B**.
   - **Khóa tự động bằng bài test AST:** Backend (`test_architecture_boundaries.py`) và Frontend (script kiểm tra biên giới import giữa `src/apps/customer/` và `src/apps/admin/`).
2. **1 Nguồn Chân Lý Duy Nhất (Single Source of Truth — SSOT):**
   - **SSRF:** Tái sử dụng `backend/app/core/ssrf.py` (613L, đã tồn tại sẵn) cho toàn Backend (xóa 170L copy-paste SSRF trong `egress_client.py`); gom 1 package `desktop/internal/netguard` duy nhất ở Go (có `net.Dialer.Control`).
   - **uTLS (Go):** Chỉ giữ `github.com/bogdanfinn/utls` + `fhttp`, gỡ bỏ `github.com/refraction-networking/utls`.
   - **Hằng số trạng thái & mã lỗi:** 1 nguồn `backend/app/core/constants.py` và `frontend/src/shared/constants/status.ts` (dọn sạch ~610 chỗ hardcode trạng thái rải ở 36 file).
   - **Cài đặt, Mix & Matching Lock:** 1 `SettingsService` duy nhất; 1 `MixService` duy nhất (gộp đầy đủ tham số FFmpeg dùng chung Studio, QuickRun, AutoPrepare); 1 hàm advisory lock `MAX_CONFIRMED_MATCHES = 5` dùng chung cho cả 3 nhánh (`confirm`, `bulk-confirm`, và `save/replace` tại `matching.py:1729`).
   - **Định danh thiết bị & Danh mục mẫu máy ký 76B:** 1 module `signer-pool/profiles/identity.py` sinh đồng bộ 1 lần cả `tags_310.json` + `properties.json` (xử lý tận gốc độ lệch trước Stage-A và các trường `wifi_list`, `ime_list`, `storage_gb`, `gsf_id`); bổ sung lệnh TCP `list_templates` trên `pool_server.py` để `profile_prewarmer.py` không còn nhân bản bảng `HARDWARE_TEMPLATES`.
3. **Ngưỡng độ dài file chuẩn & Ngoại lệ minh bạch:**
   - Mục tiêu **150–450 dòng/file**, **trần cứng 650 dòng/file** (tránh "chặt khúc cơ học" các file thuần 1 trách nhiệm như `core/ssrf.py` 613L, nhưng ép tách triệt để toàn bộ siêu file đa trách nhiệm như `publish_executor.py` 2.375L → pipeline 5 stage).
   - **Danh sách ngoại lệ tường minh trong test AST:** `signer-pool/qiling_core/{exp9_runtime,s22_runtime}.py` (hộp đen ARM64 đã kiểm chứng live 76B) và `frontend/src/api/schema.d.ts` (file tự sinh từ OpenAPI).
4. **Cách ly tuyệt đối Admin và Khách hàng ở cả 3 tầng (DB · Auth/API · Frontend):** Admin **chỉ quản trị**, không có gói cước, không có workspace sử dụng, và không thể ghi dữ liệu nghiệp vụ vào 24 bảng của khách hàng.
5. **Ranh giới Transaction & Side-Effect rõ ràng (Unit of Work Rule):**
   - Service chịu trách nhiệm toàn bộ 1 đơn vị nghiệp vụ trong transaction (`with_tenant_tx` hoặc `session.begin()`).
   - Mọi side-effect ngoài DB (`realtime.emit`, `webhook`, Desktop RPC) **chỉ được bắn sau khi transaction DB đã `commit()`** (trừ các pipeline dài có state-machine checkpoint rõ ràng như `PublishExecutor` / `DownloadService`), chấm dứt cảnh UI nhận event thành công nhưng DB bị rollback.
6. **Observability & Truy vết xuyên 4 tiến trình (`correlation_id` / `job_id`):**
   - Chuẩn hóa truyền `X-Request-Id` / `correlation_id` (kèm `publish_job_id` / `task_id` nếu có) xuyên suốt: `Frontend → FastAPI (api) → ARQ (worker) → POST /internal/tunnel/dispatch → JSON-RPC payload xuống ShopeeVideo.exe (Go) → Signer Pool`.
   - Ghi structured log thống nhất các trường `correlation_id`, `user_id`, `job_id`, `machine_id` để lọc 1 lần ra trọn hành trình xử lý sự cố.

---

## 2. Thiết kế Tách Riêng Tài Khoản Admin & Khách Hàng (Chốt `1A` + `2B`)

```mermaid
flowchart LR
    subgraph CustomerSide["Luong Khach hang (Customer)"]
        C_UI["Customer App (/*) - Lazy chunk rieng"]
        C_AUTH["/api/v3/auth/* - Cookie svs_refresh (Path=/api/v3/auth) + JWT aud=customer"]
        C_API["/api/v3/{accounts,channels,library,matching,studio,publishing,desktop,system}"]
        C_DB[("users + 24 bang FORCE RLS (25 bang CASCADE -> users.id)")]
        C_UI --> C_AUTH --> C_API --> C_DB
    end

    subgraph AdminSide["Luong Quan tri (Admin - CHI quan ly)"]
        A_UI["Admin Portal (/admin/*) - /admin/login + Sidebar quan tri rieng"]
        A_AUTH["/api/v3/admin/auth/* - Cookie svs_admin_refresh (Path=/api/v3/admin/auth) + JWT aud=admin"]
        A_API["/api/v3/admin/* - Users, Plans, Shopee Global, Usage, Health, UIDs, Audit, Admins"]
        A_DB[("admin_users + admin_sessions + admin_audit_logs (append-only)")]
        A_FN["SECURITY DEFINER SQL Functions (verify admin_users.is_active=TRUE, KHONG with_tenant_tx)"]
        A_UI --> A_AUTH --> A_API --> A_DB
        A_API --> A_FN -.->|"Doc tong hop phan trang / Thao tac quan tri co Audit"| C_DB
    end
```

### 2.1. Cách ly xác thực & phiên trình duyệt (Quyết định `1A`)
- **Cookie tách theo `Path`:**
  - Customer: `svs_refresh` (`HttpOnly`, `SameSite=Lax`, `Secure` trên prod, `Path=/api/v3/auth`).
  - Admin: `svs_admin_refresh` (`HttpOnly`, `SameSite=Lax`, `Secure` trên prod, `Path=/api/v3/admin/auth`).
  - Chủ hệ thống mở song song Tab 1 (`/` Customer) và Tab 2 (`/admin` Admin) trên cùng 1 trình duyệt **không bao giờ đá phiên nhau**.
- **JWT tách bằng `aud` (Audience) bắt buộc:**
  - `create_access_token(..., audience="customer" | "admin")` và `decode_access_token(..., expected_audience=...)`.
  - `get_current_customer` từ chối `403` nếu `aud != "customer"`; `get_current_admin` từ chối `403` nếu `aud != "admin"`.
  - Thu hồi tức thì qua Redis (`revoke_all_admin_tokens(admin_id)` và `revoke_jti(jti)`).
  - **Đồng bộ `security_guard.py`:** Thêm `"/api/v3/admin/auth/refresh"` vào `ANTI_REPLAY_EXEMPT_PATHS`; truyền đúng `expected_audience` (`"admin"` cho `/api/v3/admin/*`, `"customer"` cho phần còn lại); xóa alias chết `"/api/v3/studio/apply-bulk"`.
- **Khóa IP Admin tùy chọn ở Reverse Proxy:** Bổ sung khối comment mẫu chuẩn trong [Caddyfile](../infra/caddy/Caddyfile) đặt **trước khối `@api`** dùng matcher `not remote_ip` để chặn đồng thời cả `/admin/*` và `/api/v3/admin/*` khi vận hành cần bật. **Không khai báo biến chết** vào `docker-compose.yml` khi chưa bật.
- **Phân quyền Admin tinh gọn (Pha 1):**
  - 2 vai trò thực tế: `super_admin` (toàn quyền gồm quản lý `plans` & `admins`) và `operator` (xem danh sách/workspace khách, khóa/mở khách, mở khóa UID Shopee, xem usage/health/audit — không tạo/sửa `plans` hay `admins`).
  - `/api/v3/admin/admins` (`api/admin/admins.py`): Pha 1 cung cấp tầng API + CLI `app.cli` (chưa dựng màn UI `AdminsPage` vội).
  - `/api/v3/admin/system/health` (`api/admin/analytics.py`): hiển thị ngay thành thẻ trạng thái gọn trên `AdminShell` / `UsageAnalyticsPage`.
  - Cột `totp_secret_enc` để sẵn `NULL` trong schema cho tương lai (chưa dựng UI 2FA ở Pha 1).

### 2.2. Chuyển đổi không mất dữ liệu & Khởi tạo Admin sạch (Quyết định `2B`)
- **Tuyệt đối không xóa dữ liệu `users`:** Migration `005` tạo 3 bảng `admin_*`, dựng lại các hàm SQL `SECURITY DEFINER`, sau đó chỉ chạy `ALTER TABLE users DROP CONSTRAINT IF EXISTS users_role_check; ALTER TABLE users DROP CONSTRAINT IF EXISTS ck_users_role; ALTER TABLE users DROP COLUMN IF EXISTS role;`. **Không `DELETE FROM users`** → bảo toàn 100% dữ liệu ở cả **25 bảng `ON DELETE CASCADE`** (24 bảng Tenant + `email_tokens`).
- **2 cách khởi tạo `super_admin` chuẩn hóa:**
  1. **Bootstrap env (idempotent trong `main.py` lifespan):** Nếu đặt `SVS_BOOTSTRAP_ADMIN_EMAIL` + `SVS_BOOTSTRAP_ADMIN_PASSWORD` và bảng `admin_users` chưa có admin nào đang hoạt động, tự tạo đúng 1 `super_admin`. *(Xóa `SVS_BOOTSTRAP_ADMIN_PASSWORD` khỏi sub-shell Frontend/Desktop trong `START_V3_LOCAL.bat:136-149`.)*
  2. **Lệnh CLI (`backend/app/cli.py`):** `create-admin`, `reset-admin-password`, `disable-admin` (chạy trên `DATABASE_URL` dưới `svs_app`).

### 2.3. Ma trận phân quyền PostgreSQL (`GRANT`) cho `svs_app`
- **0 chỗ gọi `with_tenant_tx` trong toàn bộ `api/admin/` & `services/admin/`**.

| Nhóm bảng | Quyền của `svs_app` | Ý nghĩa bảo mật |
|---|---|---|
| `plans`, `alembic_version` | `SELECT` ONLY | Mọi Tạo/Sửa/Xóa gói đi qua hàm SQL `admin_manage_plan` kiểm tra `super_admin`. |
| `admin_audit_logs` *(MỚI)* | **`SELECT, INSERT` ONLY** | **Append-only bất biến:** Cấm tuyệt đối `UPDATE` và `DELETE` ở cấp DB ngay cả với `svs_app`. |
| `admin_users` *(MỚI)* | `SELECT, INSERT, UPDATE` | Cấm `DELETE` cứng (chỉ vô hiệu hóa `is_active = FALSE` để giữ nguyên dấu vết audit). |
| `admin_sessions` *(MỚI)* | `SELECT, INSERT, UPDATE, DELETE` | Cho phép xoay vòng/thu hồi phiên & dọn định kỳ trong `cleanup_expired_records()`. |
| `users`, `email_outbox`, `shopee_uid_registry`, `prewarmed_profiles` | `SELECT, INSERT, UPDATE` | Giữ nguyên chuẩn hiện tại. |
| `email_tokens` *(Global)* | `SELECT, INSERT, UPDATE, DELETE` | Giữ nguyên chuẩn hiện tại (Global vì tra cứu khi user chưa đăng nhập). |
| 24 bảng nghiệp vụ Tenant | `SELECT, INSERT, UPDATE, DELETE` | Bảo vệ bởi `ENABLE` + `FORCE ROW LEVEL SECURITY`. |

---

## 3. Cấu trúc Database Chuẩn (33 Bảng = 9 Global + 24 FORCE RLS)

> Toàn bộ tên bảng, cột và chỉ mục bên dưới đã đối chiếu 1:1 với `001_initial_v3_schema.py`..`004` và 8 file ORM thực tế. Các thay đổi ở Migration `005` được gắn nhãn rõ.

### Cụm 1 — Quản trị Hệ thống (3 bảng Global mới — KHÔNG RLS khách hàng)

| Bảng | Các cột chuẩn | Ràng buộc & Vai trò |
|---|---|---|
| **`admin_users`** *(MỚI — Global)* | `id` (UUID PK), `email` (UNIQUE), `password_hash`, `full_name`, `role` (`super_admin` \| `operator`), `is_active` (DEFAULT TRUE), `totp_secret_enc` (BYTEA nullable), `failed_login_count` (DEFAULT 0), `locked_until`, `last_login_at`, `created_at`, `updated_at` | Tách biệt hoàn toàn khỏi `users`; không có gói cước, không có dữ liệu nghiệp vụ. |
| **`admin_sessions`** *(MỚI — Global)* | `id` (UUID PK), `admin_id` (FK `admin_users` CASCADE), `refresh_token_hash` (UNIQUE), `user_agent`, `ip_address`, `expires_at`, `rotated_at`, `revoked_at`, `created_at` | Phiên refresh độc lập với `user_sessions`; được dọn trong `cleanup_expired_records()`. |
| **`admin_audit_logs`** *(MỚI — Global)* | `id` (BIGSERIAL PK), `admin_id` (FK `admin_users` SET NULL), `action`, `target_type` (`user`\|`plan`\|`shopee_uid`\|`admin`\|`system`), `target_id`, `before_json` (JSONB), `after_json` (JSONB), `reason`, `ip_address`, `created_at` | Nhật ký quản trị **append-only** (`svs_app` chỉ `SELECT, INSERT`). Index `(created_at DESC)` và `(target_type, target_id)`. |

### Cụm 2 — Gói Cước & Khách Hàng (4 Global + 1 RLS)

| Bảng | Các cột chuẩn | Ràng buộc & Thay đổi ở Migration `005` |
|---|---|---|
| **`plans`** *(Global)* | `code` (PK), `display_name`, `max_shopee_accounts`, `daily_publish_per_account`, `daily_api_units_limit`, `max_tiktok_channels`, `max_desktop_devices`, **`duration_days`** *(MỚI — INT nullable)*, `price_vnd_monthly`, `is_active`, **`fair_use_json`** *(ĐỔI TÊN từ `extra_limits_json`)*, `created_at`, **`updated_at`** *(MỚI)* | Backfill `duration_days` từ `extra_limits_json->>'duration_days'`, xóa key `duration_days` khỏi JSONB rồi đổi tên sang `fair_use_json`. |
| **`users`** *(Global — 100% Khách hàng)* | `id` (UUID PK), `email` (UNIQUE), `password_hash`, `google_sub` (UNIQUE nullable), `name`, `avatar_url`, `email_verified`, `email_verified_at`, `plan_code` (FK `plans.code`), `plan_expires_at`, `custom_limits_json` (JSONB — hỗ trợ thêm `tiktok_crawl_cooldown_sec >= 0`), `failed_login_count`, `locked_until`, `is_suspended`, **`suspended_reason`** *(MỚI — TEXT DEFAULT `''`)*, `created_at`, `updated_at` | **Bỏ cột `role` và `users_role_check`** (giữ nguyên 100% bản ghi hiện có). |
| **`email_tokens`** *(Global — KHÔNG RLS)* | `id`, `user_id` (FK `users` CASCADE), `purpose` (`verify_email`\|`reset_password`), `token_hash` (UNIQUE), `failed_attempts`, `expires_at`, `consumed_at`, `created_at` | **Giữ Global (KHÔNG RLS)** (bảng thứ 25 có `ON DELETE CASCADE` tới `users.id`). |
| **`email_outbox`** *(Global)* | `id`, `to_email`, `subject`, `purpose`, `body_preview`, `status` (`PENDING`\|`SENT`\|`FAILED`), `error`, `sent_at`, `created_at` | **Không retry OTP** (OTP sống 15p & user có nút gửi lại 60s; tránh lưu `body_enc` bí mật). Chỉ dọn bản ghi >90 ngày trong `cleanup_expired_records()`. |
| **`user_sessions`** *(RLS)* | `id`, `user_id` (FK `users` CASCADE), `refresh_token_hash` (UNIQUE), `user_agent`, `ip_address`, `expires_at`, `rotated_at`, `revoked_at`, `created_at` | Giữ nguyên chuẩn hiện tại (5s grace window & phát hiện reuse). |

### Cụm 3 — Quản lý Thiết bị Máy tính (`ShopeeVideo.exe` — 1 RLS)

| Bảng | Các cột chuẩn | Ràng buộc & Vai trò |
|---|---|---|
| **`desktop_devices`** *(RLS)* | `id`, `user_id`, `machine_id`, `hostname`, `os_label`, `app_version`, `token_hash` (UNIQUE), `preview_addr`, `is_online`, `last_seen_at`, `created_at` | `UNIQUE(user_id, machine_id)`. Online realtime đồng bộ vào Redis Queue `desktop:online:{uid}:{machine_id}` (TTL 45s) cho cả `PublishExecutor` & `DiskGC`. |

### Cụm 4 — Tài khoản Shopee & Kho Thiết bị Ký 76B (2 Global + 3 RLS)

| Bảng | Các cột chuẩn | Ràng buộc thực tế |
|---|---|---|
| **`shopee_uid_registry`** *(Global)* | `spc_u` (PK), `owner_user_id` (FK `users` SET NULL), `last_owner_user_id` (FK `users` SET NULL), `device_profile_name` (UNIQUE — bất biến), `hw_model`, `bound_at`, `unbound_at`, `cooldown_until`, `updated_at` | Khóa chống dùng chung `SPC_U` toàn hệ thống. |
| **`prewarmed_profiles`** *(Global)* | `profile_name` (PK), `hw_key`, `hw_model`, `android_id`, `b1_len` (`CHECK = 76`), `status` (`READY`\|`ASSIGNED`\|`CORRUPT`), `assigned_spc_u`, `created_at`, `assigned_at` | Kho profile 76B dựng sẵn cho `profile_prewarmer`. |
| **`shopee_device_profiles`** *(RLS)* | `id`, `user_id`, `profile_name`, `spc_u`, `hw_model`, `android_id`, `properties_json`, `b1_len` (`CHECK = 76`), `created_at` | `UNIQUE(user_id, profile_name)`. Read-only trên UI khách hàng. |
| **`shopee_accounts`** *(RLS)* | `id`, `user_id`, `name`, `spc_u`, `username`, `nickname`, `avatar_url`, `shop_id`, `affiliate_id`, `cookie_raw_enc` (BYTEA), `cookie_whitelist_enc` (BYTEA), `cookie_preview`, `cookie_keys_json`, `has_spc_st`, `cookie_status`, `cookie_error`, `egress_mode` (`pc_tunnel`\|`proxy`), `proxy_url_enc` (BYTEA), `proxy_meta_json`, `device_profile_name`, `device_model`, `device_android_id`, `permissions_json`, `finance_json`, `perf_30d_json`, `notifications_json`, `notifications_read_ids_json`, `daily_quota`, `perf_range`, `no_cart_policy` (`inherit`\|`block`\|`post_without_cart`), `enabled`, `requires_approval`, `min_interval_sec`, `timeline_next_cursor`, `timeline_has_more`, `notes`, `last_checked_at`, `last_synced_at`, `archived_at`, `created_at`, `updated_at` | 2 partial unique index: toàn cục `UNIQUE(spc_u) WHERE archived_at IS NULL AND spc_u <> ''` và `UNIQUE(user_id, name) WHERE archived_at IS NULL`. Đã bỏ `group_name` từ migration `004`. |
| **`shopee_account_videos`** *(RLS)* | `id`, `user_id`, `account_id` (FK `shopee_accounts` CASCADE), `post_id`, `video_id`, `caption`, `cover_url`, `video_url`, `products_count`, `products_json`, `stats_json`, `posted_at`, `synced_at` | `UNIQUE(user_id, account_id, post_id)`. |

### Cụm 5 — Kênh TikTok, Kho Video & Tải về Máy tính (5 RLS)

| Bảng | Các cột chuẩn | Ràng buộc & Nâng cấp |
|---|---|---|
| **`tiktok_channels`** *(RLS)* | `id`, `user_id`, `handle`, `source_url`, `display_name`, `nickname`, `sec_uid`, `tiktok_user_id`, `avatar_url`, `follower_count`, `heart_count`, `profile_video_count`, `max_videos`, `only_with_products`, `min_views`, `crawl_status`, `crawl_error`, `last_crawl_count`, `last_new_videos`, `last_updated_videos`, `last_crawled_at`, `notes`, `archived_at`, `created_at`, `updated_at` | Partial unique index `UNIQUE(user_id, handle) WHERE archived_at IS NULL`. |
| **`tiktok_videos`** *(RLS)* | `id`, `user_id`, `channel_id` (FK `tiktok_channels` SET NULL), `video_id`, `description`, `duration_sec`, `cover_url`, `play_url`, `play_api_url`, `tt_chain_token`, `views`, `likes`, `comments`, `shares`, `has_shop_product`, `is_ec_video`, `local_status` (`REMOTE`\|`DOWNLOADED`\|`MIXED`), `asset_id`, `mix_status`, `latest_render_id`, `latest_render_asset_id`, `last_preset_name`, `created_time`, `updated_at` | `UNIQUE(user_id, video_id)`. Thêm index `(user_id, mix_status)` cho `COUNT(*) FILTER`. |
| **`tiktok_products`** *(RLS)* | `id`, `user_id`, `product_id`, `title`, `anchor_keyword`, `category_path`, `cover_url`, `images_json`, `selected_image_index`, `crop_box_json`, `auto_match_status`, `updated_at` | `UNIQUE(user_id, product_id)`. |
| **`tiktok_video_products`** *(RLS)* | `user_id`, `video_id`, `product_id`, `created_at` | `PK(user_id, video_id, product_id)` + Composite FKs. |
| **`download_jobs`** *(RLS)* | `id`, `user_id`, `video_id`, `device_machine_id`, `status` (`QUEUED`\|`DOWNLOADING`\|`COMPLETED`\|`FAILED`\|`CANCELLED`), `asset_id`, `byte_size`, `error`, `created_at`, `updated_at` | Composite FK `(user_id, video_id)`. Job kẹt >30p do `recover_stale_background_jobs` xử lý (`GET /tasks` chỉ đọc). |

### Cụm 6 — Ghép Sản Phẩm Shopee (3 RLS)

| Bảng | Các cột chuẩn | Ràng buộc |
|---|---|---|
| **`shopee_products`** *(RLS)* | `id`, `user_id`, `external_id`, `item_id`, `shop_id`, `shop_name`, `is_mall`, `title`, `price_vnd`, `sold_count`, `rating_star`, `comm_rate`, `offer_link`, `image_url`, `images_json`, `updated_at` | `UNIQUE(user_id, external_id)`. |
| **`product_matches`** *(RLS)* | `id`, `user_id`, `tiktok_product_id`, `shopee_product_id`, `confidence`, `image_score`, `text_score`, `status` (`CONFIRMED`\|`REVIEW`\|`REJECTED`\|`INVALIDATED`), `source`, `image_index`, `crop_box_json`, `created_at`, `updated_at` | `UNIQUE(user_id, tiktok_product_id, shopee_product_id)`. Tối đa 5 `CONFIRMED`/SP qua 1 hàm advisory lock duy nhất dùng chung cho cả `confirm`, `bulk-confirm` và `save/replace` (`L1729`). |
| **`match_audit`** *(RLS)* | `id` (BIGSERIAL), `user_id`, `tiktok_product_id`, `shopee_product_id`, `action`, `old_status`, `new_status`, `meta_json`, `created_at` | Giữ nguyên nhật ký thay đổi trạng thái ghép sản phẩm. |

### Cụm 7 — Mix Video Studio & Kho Tài sản Cục bộ (3 RLS)

| Bảng | Các cột chuẩn | Ràng buộc & Nâng cấp ở Migration `005` |
|---|---|---|
| **`mix_presets`** *(RLS)* | `id`, `user_id`, `name`, `description`, `params_json`, `is_default`, `created_at`, `updated_at` | `UNIQUE(user_id, name)` + **`UNIQUE(user_id, id)`** *(MỚI — làm đích cho composite FK từ `publish_jobs`)*. |
| **`media_assets`** *(RLS)* | `id`, `user_id`, `asset_id`, `kind` (`SOURCE`\|`RENDER`\|`THUMB`), `device_machine_id`, `byte_size`, `md5`, `sha256`, `duration_ms`, `width`, `height`, `created_at` | `UNIQUE(user_id, device_machine_id, asset_id)`. |
| **`render_jobs`** *(RLS)* | `id`, `user_id`, `video_id`, `preset_id` (FK `mix_presets` SET NULL), `device_machine_id`, `status`, `output_asset_id`, `byte_size`, `duration_ms`, `error`, `created_at`, `updated_at` | Composite FK `(user_id, video_id)`. |

### Cụm 8 — Đăng bài, Chiến dịch Tự động & Lịch (3 RLS)

| Bảng | Các cột chuẩn | Ràng buộc & Nâng cấp ở Migration `005` |
|---|---|---|
| **`publish_campaigns`** *(RLS)* | `id`, `user_id`, `name`, `account_id`, `channel_handles_json`, `daily_quota`, `start_time_hhmm`, `end_time_hhmm`, `jitter_minutes`, `caption_template`, `auto_attach_product`, `enabled`, **`last_scheduled_date`** *(MỚI — DATE nullable)*, `created_at`, `updated_at` | Phục vụ cron ARQ hàng ngày tự động lên lịch campaign có khóa chống trùng (Mục 4.2). |
| **`publish_jobs`** *(RLS)* | `id`, `user_id`, `idempotency_key`, `account_id`, `campaign_id`, `tiktok_video_id`, `local_asset_id`, **`target_machine_id`** *(MỚI — TEXT nullable)*, **`preset_id`** *(MỚI — UUID nullable)*, `caption`, `shopee_products_json`, `status`, `checkpoint`, `attempt_count`, `next_retry_at`, `lease_token`, `lease_expires_at`, `target_date`, `scheduled_at`, `executed_at`, `published_post_id`, `published_post_url`, `response_code`, `error_code`, `error_message`, `created_at`, `updated_at` | **Composite FK PG16 chống rò cross-tenant:** `FOREIGN KEY (user_id, preset_id) REFERENCES mix_presets(user_id, id) ON DELETE SET NULL (preset_id)` (cùng chuẩn với `fk_publish_jobs_video` có sẵn ở `001` — xóa preset chỉ set `preset_id = NULL`, giữ nguyên `user_id`). |
| **`publish_job_transitions`** *(RLS)* | `id` (BIGSERIAL), `user_id`, `job_id` (FK `publish_jobs` CASCADE), `from_status`, `to_status`, `checkpoint`, `note`, `created_at` | Giữ nguyên state-machine audit trail. |

### Cụm 9 — Quota, Cài đặt & Nhật ký Khách hàng (5 RLS)

| Bảng | Các cột chuẩn | Ràng buộc |
|---|---|---|
| **`usage_daily`** *(RLS)* | `user_id`, `usage_date` (PK), `tiktok_requests_used`, `shopee_requests_used`, `shopee_signs_used`, `publish_total_used`, `updated_at` | Đơn vị API Shopee tính quota; TikTok chỉ thống kê Fair-Use. |
| **`usage_daily_accounts`** *(RLS)* | `user_id`, `account_id`, `usage_date` (PK), `publish_count`, `updated_at` | Chống vượt quota bằng cách xóa bài. |
| **`api_usage_ledger`** *(RLS)* | `id` (BIGSERIAL), `user_id`, `usage_date`, `provider` (`tiktok`\|`shopee`), `action`, `is_signed`, `account_id`, `units`, `status_code`, `latency_ms`, `created_at` | Dọn sau 90 ngày bởi `cleanup_expired_records()`. |
| **`user_settings`** *(RLS)* | `user_id`, `key` (PK), `value_json`, `revision`, `updated_at` | 27 cài đặt UI (6 nhóm) + 2 khóa UI nội bộ (`ui.sidebar_collapsed`, `mix.default_preset_name`) + `tiktok.fallback_cookie_enc`, đi qua 1 `SettingsService` duy nhất. |
| **`activity_events`** *(RLS)* | `id` (BIGSERIAL), `user_id`, `level`, `area`, `action_status`, `message`, `account_name`, `video_id`, `job_id`, `response_code`, `created_at` | Dọn sau 90 ngày bởi `cleanup_expired_records()`. |

### Danh mục 17 hàm SQL `SECURITY DEFINER` chuẩn hóa (0 mạo danh `with_tenant_tx`)
> **Lưu ý SQL bắt buộc ở Migration `005`:** Mọi hàm có thay đổi `RETURNS TABLE` hoặc tên tham số **phải chạy `DROP FUNCTION IF EXISTS ...` trước khi `CREATE FUNCTION`** (PostgreSQL cấm `CREATE OR REPLACE` khi đổi chữ ký đầu ra/tên tham số).

- **Nhóm Core/Worker (9 hàm):**
  1. `lookup_user_session_by_hash(p_token_hash)`
  2. `authenticate_desktop_device(p_token_hash)`
  3. `get_runnable_publish_jobs(p_limit)` *(Nâng cấp — `DROP` rồi tạo lại để trả thêm **`attempt_count`** phục vụ dynamic `_job_id`)*
  4. `recover_stale_running_publish_jobs(p_stale_minutes)` *(`DROP` trước nếu đổi tên tham số)*
  5. `recover_stale_background_jobs(p_stale_minutes)` *(Nâng cấp — `DROP` rồi tạo lại: phục hồi thêm `download_jobs` kẹt `QUEUED/DOWNLOADING` >30 phút)*
  6. `cleanup_expired_records()` *(Nâng cấp: dọn thêm `admin_sessions` hết hạn & `email_outbox` >90 ngày)*
  7. `reset_all_desktop_devices_offline()`
  8. `get_due_publish_campaigns(p_target_date)` *(MỚI — lấy `(user_id, campaign_id)` bật `enabled=TRUE`, chưa chạy ngày `p_target_date`, user còn hạn & không bị khóa)*
  9. `get_users_for_disk_gc()` *(MỚI — phục vụ ARQ cron dọn ổ đĩa Desktop có `protected_asset_ids`)*
- **Nhóm Admin (8 hàm — xác thực `admin_users.id = p_admin_id AND is_active = TRUE` ngay trong SQL):**
  10. `admin_list_users_overview(p_admin_id, p_usage_date, p_search, p_limit, p_offset)` *(`DROP` trước: bỏ cột `role`, thêm `suspended_reason`)*
  11. `admin_get_customer_workspace(p_admin_id, p_customer_id)` *(MỚI)*
  12. `admin_list_global_shopee_accounts(p_admin_id, p_search, p_status, p_limit, p_offset)` *(MỚI — lọc & phân trang trực tiếp trên SQL)*
  13. `admin_get_usage_summary(p_admin_id, p_date_from, p_date_to, p_target_user_id)` *(`DROP` trước nếu đổi tên tham số)*
  14. `admin_manage_plan(p_admin_id, p_op, ...)` *(Thay thế `admin_update_plan`: chỉ cho `role='super_admin'`, dùng cột thật `duration_days` & `fair_use_json`, tách rõ `p_op IN ('create','update','delete')`)*
  15. `admin_revoke_customer_sessions(p_admin_id, p_customer_id)` *(MỚI)*
  16. `admin_release_shopee_uid(p_admin_id, p_spc_u, p_clear_cooldown)` *(MỚI — nguyên tử hóa cả 3 việc: (1) mở khóa `shopee_uid_registry`, (2) archive `shopee_accounts` chủ cũ, (3) **hủy toàn bộ `publish_jobs` trong `CANCELLABLE_PUBLISH_STATUSES` với `error_code='ADMIN_UID_RELEASED'`** và trả `accounts_archived`, `jobs_cancelled`)*
  17. `admin_record_customer_notice(p_admin_id, p_customer_id, p_area, p_action_status, p_message)` *(MỚI — ghi thông báo quản trị vào `activity_events`; dấu vết bất biến ghi tại `admin_audit_logs`)*

---

## 4. Cơ chế Vận hành Chi tiết (7 Điểm chốt kỹ thuật)

### 4.1. Luật định tuyến Multi-PC (`publish_jobs.target_machine_id`) & Redis Presence trong `PublishExecutor`
- `PublishExecutor` kiểm tra máy online qua 1 helper thống nhất: dùng `TunnelHub.is_online()` khi chạy trong tiến trình `api`, và **đọc Redis Queue `desktop:online:{uid}:{machine_id}` khi chạy trong container `worker`** (chấm dứt bug `get_tunnel_hub().is_online()` luôn trả `False` ở `worker`).
- Luật chọn máy:
  1. **Bài dùng video upload cục bộ (`local_asset_id != ""` & `tiktok_video_id IS NULL`):** Máy đích `target_machine_id` offline → **bắt buộc `RETRY_WAIT` (`DESKTOP_OFFLINE`)**, tuyệt đối không nhảy sang máy khác.
  2. **Bài dùng video Library (`tiktok_video_id IS NOT NULL`):** Ưu tiên `target_machine_id` nếu online; nếu offline cho phép fallback sang máy online khác của cùng user (có sẵn asset hoặc được phép tải/mix qua `auto_prepare`, ghi rõ `note` vào `publish_job_transitions`).

### 4.2. Chống trùng lịch cho Cron tự động chạy Campaign (`publish_campaigns`)
- ARQ cron `run_daily_campaigns_tick` chạy mỗi 15 phút trong `00:05–23:45` giờ VN (`Asia/Ho_Chi_Minh`).
- Idempotency 2 lớp: (1) SQL `get_due_publish_campaigns(vn_today)` lọc `enabled=TRUE`, chưa chạy hôm nay, chủ sở hữu không bị khóa & chưa hết hạn gói; (2) khóa Redis `svs:lock:campaign_sched:{user_id}:{campaign_id}:{vn_today}` (TTL 120s), cập nhật `last_scheduled_date = vn_today` trong **cùng transaction `with_tenant_tx`** với các `publish_jobs` vừa tạo.

### 4.3. Giao thức đồng bộ `Desktop DiskGC` hợp nhất (`store.go` + `disk_gc.go`)
- **Tách sạch `desktop/internal/media/store.go` (index & CRUD) và `disk_gc.go` (GC hợp nhất):**
  - Hợp nhất logic của `CleanupWithProtection` và `RunDiskGC` thành **1 bộ dọn duy nhất** chạy trên đủ 3 thư mục (`MediaDir`, `RenderDir`, `ThumbDir`), áp cả **`retention_days`** (từ `storage.retention_days`) lẫn **trần an toàn LRU `10 GB`**, và **tôn trọng tuyệt đối `protected_asset_ids`**.
  - Sửa 3 lỗi chi tiết trong Go: bổ sung `.tmp` vào `isTempArtifactName`, chuẩn hóa mốc tuổi tệp tạm thống nhất **2 giờ**, và cắt hậu tố `_frame` khi so khớp `{assetID}_frame.jpg` với `protected_asset_ids`.
- **Vòng lặp cục bộ khi máy offline:** Chỉ dọn an toàn tệp rác tạm `.part`/`.tmp` >2 giờ, **tuyệt đối không tự xóa video `SOURCE`/`RENDER` khi chưa có `protected_asset_ids` từ server**.
- **2 chiều từ Server:** (1) RPC thứ 15 `sync_gc_policy` (`{retention_days}`) đẩy xuống khi `/ws/desktop` kết nối hoặc đổi Settings; (2) ARQ cron `run_desktop_disk_gc_tick` (6 giờ/lần) gửi RPC `cleanup_storage` kèm `retention_days` & `protected_asset_ids` mới nhất từ DB (gọi vào hàm dọn hợp nhất có cả trần 10 GB LRU).

### 4.4. Chuẩn hóa ARQ Worker & Kết nối nội bộ
- **Persistent `TunnelProxyClient`:** Khởi tạo 1 `httpx.AsyncClient` pooled trong `on_worker_startup`, **truyền `tunnel_proxy_client=ctx.get("tunnel_proxy_client")` vào `PublishExecutor` tại `_resolve_worker_executor(ctx)`**, và đóng sạch bằng `await proxy.aclose()` trong `on_worker_shutdown`. Gỡ bỏ `_try_import_optional_worker_module` trong `arq_settings.py`.
- **Sửa trọn 3 lỗi của `scheduler.py`:**
  1. Trả `attempt_count` từ `get_runnable_publish_jobs` để dựng `_job_id = f"pub:{job_id}:a{attempt_count}"` (không bị `keep_result=300s` trì hoãn retry 1–2 phút).
  2. Giải phóng ngay `lease_token = NULL`, `lease_expires_at = NULL` trên **CẢ 2 nhánh** `deferred_account_busy` (`L182-184`) và `deferred_user_concurrency` (`L187-189`).
  3. Truyền `correlation_id` + `job_id` vào `PublishExecutor` & `TunnelProxyClient` header `X-Request-Id`.

### 4.5. Chiến lược Signer Pool thực dụng (Hộp đen `qiling_core` + `list_templates` SSOT)
- **Đóng băng lõi mô phỏng ARM64:** Đưa `exp9_runtime.py`, `s22_runtime.py` và `__init__.py` vào `signer-pool/qiling_core/` — chỉ trỏ cấu hình đường dẫn sang `signer-pool/config.py` (100% env, xóa mọi đường dẫn cứng `D:\APP\MinShopee` và `parent / "v2"`).
- **Hợp nhất `profiles/identity.py`:** Sinh đồng bộ 1 lần ra cả `tags_310.json` và `properties.json` **trước khi chạy Stage-A** (giải quyết độ lệch trước Stage-A và các trường sinh không tất định `wifi_list`, `ime_list`, `storage_gb`, `gsf_id`).
- **SSOT danh mục thiết bị qua TCP RPC `list_templates`:** `pool_server.py` cung cấp lệnh `list_templates` (xác thực `SIGNER_POOL_SECRET`), trả `{hw_key, short, model, weight_pct, live_verified_76b}`; `profile_prewarmer.py` đọc & cache 10 phút (log warning và bỏ qua tick nếu `signer-pool` đang khởi động lại — xóa hoàn toàn bảng nhân bản ở `profile_prewarmer.py:40-67`).
- Đồng bộ mặc định `SVS_MAX_TCP_CONNS = 128` (khớp `.env.example:81` và `docs/05`).

### 4.6. Kẹp sửa 5 điểm kỹ thuật có sẵn trong code (Pha 1–2)
1. `security_guard.py`: Xóa alias cũ `/api/v3/studio/apply-bulk`; thêm `/api/v3/admin/auth/refresh` vào `ANTI_REPLAY_EXEMPT_PATHS`; giải mã đúng JWT `aud` theo prefix đường dẫn.
2. `services/matching/`: Giữ đúng `refresh_commissions` theo `SIGNED_MOBILE` (xác thực thực tế từ `AUD-010` + wire capture `test_affiliate_item_list_real_schema.py`, đồng bộ lại docstring); bỏ hardcoded `device_id=95352996d50ca3be;device_model=SM-S908U1`; gom đủ 3 nhánh khóa 5 sản phẩm (kể cả `save/replace` tại `matching.py:1729`) vào 1 hàm advisory lock duy nhất.
3. `auth.py`: **Giữ nguyên** ngưỡng khóa `> 5` (lần sai thứ 6 trả **HTTP `429` `ACCOUNT_LOCKED`** — khớp 100% `auth.py` và bộ test hiện có); chuẩn hóa `forgot-password` & `resend-verification` trả HTTP 200 chung (chống email enumeration).
4. `channels.py` + `core/quota/`: Xóa đủ **4 chỗ** đọc `user.role` (`L813, L864, L889, L912`); bổ sung `tiktok_crawl_cooldown_sec` (cho phép `>= 0`) vào `CUSTOM_LIMIT_KEYS`, `sanitize_custom_limits` và `resolve_effective_plan`.
5. `infra/scripts/static_audit.py` + `START_V3_LOCAL.bat`: Mở rộng Rule 4 (`L369`) quét thêm `backend/app/api/`; bổ sung kiểm tra `005_admin_separation_and_clean_schema.py`; xóa `SVS_BOOTSTRAP_ADMIN_PASSWORD` khỏi sub-shell Frontend/Desktop ở `START_V3_LOCAL.bat:136-149`.

### 4.7. Giảm Churn Đổi Tên Không Cần Thiết (Thực Dụng — Giữ Khớp Hạ Tầng & Test)
- **GIỮ NGUYÊN** `frontend/src/api/schema.d.ts` (khớp `package.json`, `infra/scripts/generate_openapi_ts.ps1` và 6 acceptance tests).
- **GIỮ NGUYÊN** `backend/app/models/auth.py`, `backend/app/models/quota.py` (chỉ thêm mới `models/admin.py`) và giữ đường dẫn import `app.core.quota` (tách thành package `backend/app/core/quota/{__init__,plan_limits,guard}.py` re-export đủ symbol cũ).
- **GIỮ NGUYÊN** các alias biến môi trường tương thích ngược trong `.env.example` & `docker-compose.yml` (giữ VPS & `test_infra_prod.py`/`test_p4_t2_infra_prod_acceptance.py` luôn xanh).

---

## 5. Cấu trúc File & Thư mục Chuẩn cho Toàn Dự án

```text
v3/
├── docker-compose.yml              # 8 container Production (giữ alias env tương thích ngược)
├── docker-compose.dev.yml          # PG16 + Dual Redis loopback local dev
├── .env.example                    # Đủ 100% biến Settings + Compose + Signer + SVS_BOOTSTRAP_ADMIN_*
├── START_V3_LOCAL.bat              # Launcher Windows Local Dev (CRLF, xóa SVS_BOOTSTRAP_ADMIN_PASSWORD ở sub-shell)
│
├── docs/                           # 13..15 = Design Lock v2.2 hiện hành; 01..12 gắn nhãn SUPERSEDED cuối Pha 5
│   ├── 13_ARCHITECTURE_BLUEPRINT_V3.md
│   ├── 14_REFACTOR_EXECUTION_PLAN.md
│   └── 15_REFACTOR_TEST_PLAN_AND_AUDIT.md
│
├── infra/
│   ├── caddy/Caddyfile             # HTTPS 443, chặn /internal/* (404), comment mẫu not remote_ip trước @api
│   ├── postgres/                   # init_roles.sh (LF), postgresql.conf
│   ├── scripts/                    # backup_pg.sh (LF), setup_local_env.py, static_audit.py,
│   │                               # export_openapi.py, generate_openapi_ts.ps1, build_desktop_release.ps1
│   └── tests/
│
├── backend/                        # Python 3.12 · FastAPI · SQLAlchemy 2.0 · ARQ
│   ├── migrations/versions/        # 001..004 + 005_admin_separation_and_clean_schema.py (upgrade + downgrade)
│   ├── app/
│   │   ├── main.py                 # Import trực tiếp (fail-fast, bỏ _try_import_optional_module) + bootstrap admin
│   │   ├── cli.py                  # CLI quản trị: create-admin, reset-admin-password, disable-admin
│   │   ├── core/
│   │   │   ├── config.py           # Settings (+ SVS_BOOTSTRAP_ADMIN_*)
│   │   │   ├── constants.py        # SSOT trạng thái, giới hạn, error codes
│   │   │   ├── database.py         # Engine, with_tenant_tx, wrapper 17 hàm SQL SECURITY DEFINER
│   │   │   ├── redis_client.py     # Dual Redis (queue + cache) & presence helper
│   │   │   ├── security.py         # Argon2id, AES-256-GCM, JWT (aud='customer'|'admin'), 2 bộ cookie
│   │   │   ├── security_guard.py   # Anti-replay (+ /admin/auth/refresh), RL, resolve_client_ip, revoke admin/customer
│   │   │   ├── ssrf.py             # 1 bộ SSRF DUY NHẤT (613L, dưới trần 650L — dùng chung cho egress_client)
│   │   │   ├── errors.py           # AppError, ErrorCode, global handler (+ logger.exception cho 500)
│   │   │   ├── logging.py          # Structured JSON logging + correlation_id / job_id contextvars
│   │   │   ├── mailer.py           # SMTP + EmailOutbox (không retry OTP)
│   │   │   ├── parsers.py          # Shared parse_uuid, safe_int, safe_float, as_dict
│   │   │   ├── deps.py             # get_current_customer, get_current_admin, require_super_admin, require_active_plan
│   │   │   └── quota/              # Package giữ nguyên import `app.core.quota` (re-export qua __init__.py)
│   │   │       ├── __init__.py
│   │   │       ├── plan_limits.py  # CUSTOM_LIMIT_KEYS (+ tiktok_crawl_cooldown_sec >= 0), resolve_effective_plan
│   │   │       └── guard.py        # Atomic QuotaGuard Reserve/Refund
│   │   │
│   │   ├── models/                 # Giữ tên file cũ để giảm churn + thêm admin.py
│   │   │   ├── base.py
│   │   │   ├── admin.py            # AdminUser, AdminSession, AdminAuditLog (MỚI)
│   │   │   ├── auth.py             # Plan (duration_days, fair_use_json), User (bỏ role), UserSession, EmailToken, EmailOutbox
│   │   │   ├── quota.py            # UsageDaily, UsageDailyAccount, ApiUsageLedger
│   │   │   ├── desktop.py
│   │   │   ├── shopee.py
│   │   │   ├── tiktok.py
│   │   │   ├── matching.py
│   │   │   ├── studio.py           # MixPreset (+ UNIQUE(user_id, id)), MediaAsset, RenderJob
│   │   │   └── publishing.py       # PublishCampaign (+ last_scheduled_date), PublishJob (+ target_machine_id, composite FK preset_id)
│   │   │
│   │   ├── schemas/                # common.py + admin/* + customer/*
│   │   ├── api/                    # HTTP Routers MỎNG (<250L/file — chỉ validate DTO & gọi Services)
│   │   │   ├── health.py           # /healthz, /api/v3/health
│   │   │   ├── ws.py               # /ws/web (chỉ customer), /ws/desktop (device)
│   │   │   ├── internal.py         # /internal/tunnel/*, /internal/realtime/* (lan truyền X-Request-Id)
│   │   │   ├── admin/              # CHỈ nhận JWT aud='admin'
│   │   │   │   ├── auth.py         # /api/v3/admin/auth/{login,refresh,logout,me,change-password}
│   │   │   │   ├── admins.py       # /api/v3/admin/admins (chỉ super_admin — Pha 1 API + CLI)
│   │   │   │   ├── customers.py    # /api/v3/admin/users/*
│   │   │   │   ├── plans.py        # /api/v3/admin/plans/* (chỉ super_admin được ghi)
│   │   │   │   ├── shopee.py       # /api/v3/admin/shopee-accounts (SQL), /shopee-uids/*
│   │   │   │   ├── analytics.py    # /api/v3/admin/usage, /api/v3/admin/system/health
│   │   │   │   └── audit.py        # /api/v3/admin/audit-logs
│   │   │   └── customer/           # CHỈ nhận JWT aud='customer'
│   │   │       ├── auth.py
│   │   │       ├── desktop.py
│   │   │       ├── accounts_crud.py
│   │   │       ├── accounts_sync.py
│   │   │       ├── channels.py
│   │   │       ├── library.py
│   │   │       ├── matching.py
│   │   │       ├── studio.py
│   │   │       ├── publishing/{jobs,campaigns,sheets,overview}.py
│   │   │       └── system/{dashboard,settings,events_tasks}.py
│   │   │
│   │   ├── services/               # Nghiệp vụ thuần (0 import từ api/, mọi file <=650L)
│   │   │   ├── infra/              # egress_client (<500L, dùng core/ssrf.py), signer_client (+ list_templates),
│   │   │   │                       # tunnel_hub (+ Redis presence), realtime_hub, tunnel_proxy_client (pooled),
│   │   │   │                       # task_tracker/{store,aggregator}.py, activity_log, webhook_notifier
│   │   │   ├── admin/              # admin_auth_service, admin_audit_service, admin_users_service, admin_plans_service
│   │   │   ├── settings/           # settings_service.py (SSOT)
│   │   │   ├── shopee/             # headers, cookie_parser, account_service, gateway_{profile,timeline,analytics}
│   │   │   ├── tiktok/             # channel_service, crawler_service, parser, product_extractor, download_service
│   │   │   ├── matching/           # image_crop, search_engine, pdp_fetcher, match_service (1 lock cho cả 3 nhánh)
│   │   │   ├── studio/             # presets, mix_service (SSOT FFmpeg), media_gc, auto_prepare (<450L)
│   │   │   └── publishing/
│   │   │       ├── caption_builder.py
│   │   │       ├── slot_planner.py
│   │   │       ├── job_service.py
│   │   │       ├── campaign_service.py
│   │   │       ├── sheets/{importer,exporter}.py
│   │   │       └── executor/       # Tách publish_executor.py (2.375L) → 5 stage pipeline rõ ràng!
│   │   │           ├── pipeline.py
│   │   │           ├── asset_resolver.py
│   │   │           ├── desktop_router.py   # Dùng Redis desktop:online:* ở worker + luật Multi-PC
│   │   │           ├── media_uploader.py
│   │   │           ├── shopee_publisher.py
│   │   │           └── retry_policy.py
│   │   │
│   │   └── workers/                # arq_settings (bỏ _try_import_optional_worker_module, đóng proxy pool),
│   │                               # scheduler, recovery, prewarmer (gọi list_templates), maintenance
│   └── tests/
│       ├── unit/                   # Gồm test_architecture_boundaries.py (AST <=650L, 0 services->api, 0 admin with_tenant_tx)
│       └── acceptance/
│
├── frontend/src/                   # React 19 · TypeScript 5.8 · TanStack Query 5 · Tailwind 4
│   ├── main.tsx
│   ├── App.tsx                     # RootErrorBoundary + React.lazy `/admin/*` (+ redirect `#/admin`) vs `/*`
│   ├── api/schema.d.ts             # GIỮ NGUYÊN vị trí (khớp package.json, generate_openapi_ts.ps1 & 6 acceptance tests)
│   ├── shared/                     # constants/status.ts, api/{httpClient,queryClient}.ts, ui/*, utils/*
│   └── apps/
│       ├── customer/               # 0 byte code Admin · 0 import từ apps/admin/ (khóa bằng AST test)
│       │   ├── CustomerApp.tsx
│       │   ├── shell/              # CustomerShell, CustomerAuthProvider, ShellUIProvider, JobTrayProvider,
│       │   │                       # useRealtime, localDesktop, modals/{GlobalCommandPalette,DesktopManagerModal,QuotaPlanModal,ChangePasswordModal}
│       │   └── features/           # Mọi file <=650L:
│       │       ├── auth/{LoginView,RegisterView,VerifyEmailView,ResetPasswordView}.tsx
│       │       ├── dashboard/
│       │       ├── accounts/{AccountsPage,AccountFormModal,CookieProxySection,BulkImportModal,drawer/*}
│       │       ├── channels/{ChannelsPage,ChannelFormModal,ChannelVideosDrawer}.tsx
│       │       ├── library/{LibraryPage,SavedViewsBar,QuickRunModal,VideoDetailSheet,DownloadQueueDrawer}.tsx
│       │       ├── matching/{MatchingPage,MatchRowCard,SearchModal,CropBoxEditor,CompareModal,useMatchHelpers}.tsx
│       │       ├── studio/{StudioPage,PresetRibbon,PresetEditorSheet,ABPreviewModal}.tsx
│       │       ├── publishing/{PublishingPage,JobsTab,CampaignsTab,CalendarTab,SheetImportTab,CreateJobModal,CampaignModal,JobDetailSheet,JobTimelineSection}.tsx
│       │       ├── logs/
│       │       └── settings/{SettingsPage,SettingsFormSections,DiagnosticsPanel}.tsx
│       │
│       └── admin/                  # Cổng Quản trị ĐỘC LẬP (/admin/*) — 0 import từ apps/customer/
│           ├── AdminApp.tsx
│           ├── AdminAuthProvider.tsx
│           ├── AdminLoginPage.tsx
│           ├── AdminShell.tsx      # Kèm thanh trạng thái /api/v3/admin/system/health
│           ├── api/                # adminHttpClient.ts, adminQueries.ts
│           └── pages/              # UsersPage, CustomerWorkspaceDrawer, GlobalShopeeAccountsPage,
│                                   # UsageAnalyticsPage, PlansPage, ShopeeUidsPage, AuditLogsPage
│
├── desktop/                        # Go 1.24 · Single Windows Binary (ShopeeVideo.exe)
│   ├── cmd/shopeevideo/            # main.go (<80L), app.manifest, shopeevideo.rc, rsrc_windows_amd64.syso
│   └── internal/
│       ├── app/                    # runtime.go, single_instance_{windows,other}.go, confirm_{windows,other}.go, main_test.go
│       ├── netguard/               # ssrf.go (+ net.Dialer.Control), utls_okhttp.go (bogdanfinn/utls 5-arg + dialProxyConnect)
│       ├── config/                 # Giữ nguyên package path cho biến -ldflags
│       ├── logging/
│       ├── pairing/
│       ├── localhttp/              # server.go, cors.go, handlers_media.go, handlers_import.go
│       ├── media/                  # store.go (CRUD/index), disk_gc.go (GC hợp nhất + LRU 10GB + protectedIDs + _frame + .tmp + 2h),
│       │                           # magic.go (SSOT, giữ box "skip"), downloader.go, ffmpeg_installer.go (giữ -ldflags),
│       │                           # ffmpeg_mix.go, ffmpeg_filtergraph.go, hardware*.go
│       ├── uploader/               # Tách shopee_cdn.go (839L) → s3_sigv4.go, wangsu.go, cover.go, mp4_mutate.go
│       ├── tunnel/                 # client.go, dispatcher.go (15 RPC + correlation_id), task_state.go, concurrency.go, handlers/*
│       └── tray/                   # manager.go, window_windows.go, menu_windows.go, icon_autostart_windows.go
│
└── signer-pool/                    # Python 3.12 · Qiling ARM64 3-Layer 76B
    ├── Dockerfile                  # Non-root USER svs, COPY config.py, pool_server.py, workers.py, profiles, qiling_core
    ├── pytest.ini                  # Đăng ký marker qiling_slow
    ├── config.py                   # 100% env (bỏ cứng D:\APP\MinShopee & parent/"v2"), SVS_MAX_TCP_CONNS=128
    ├── pool_server.py              # TCP JSON Server + Auth + PoolHolder + list_templates RPC (<400L)
    ├── workers.py                  # sign_in_worker, provision_in_worker
    ├── profiles/                   # templates.py, integrity_hashes.py, identity.py (SSOT trước Stage-A), tlv_codec.py, storage.py
    └── qiling_core/                # Hộp đen ổn định (ĐÓNG BĂNG __init__.py, exp9_runtime.py, s22_runtime.py)
```
