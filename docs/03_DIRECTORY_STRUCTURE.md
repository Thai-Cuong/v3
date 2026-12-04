> **[LEGACY / SUPERSEDED BY DOC 13–15]** Tài liệu đặc tả gốc V3 Baseline — chỉ giữ để tham chiếu lịch sử. Mọi chuẩn kiến trúc, DB schema, phân quyền Admin và kiểm thử hiện hành lấy bộ **Design Lock v2.2 (`docs/13`–`15`)** làm chuẩn cao nhất.

# 03 — Cấu Trúc Thư Mục Chuẩn & Ma Trận Di Cư Từ V2 Sang V3

## 1. Cây thư mục chuẩn của `e:\PROJECT\SHOPEE VIDEO APP\ShopeeVideoStudio_Git\v3\`

```text
v3/                                    # DỰ ÁN & GIT REPO ĐỘC LẬP 100% (origin: git@github-svs-v3:Thai-Cuong/v3.git)
├── .git/                              # Khởi tạo độc lập ở Pha 0.5 (`git init -b main`), tách hoàn toàn khỏi repo `v2/`
├── .gitignore                         # Chặn `.qa_evidence/`, `.venv/`, `node_modules/`, `dist/`, `__pycache__/`
├── PROGRESS_LEDGER.md                 # Sổ tiến độ nghiệm thu (chỉ `cor` ghi sau khi MERGED_MAIN)
├── .qa_evidence/                      # Kho bằng chứng vật lý bất biến ngoài worktree tạm (không commit git)
├── README.md                          # Hướng dẫn cài đặt, chạy Local Test & deploy Oracle VPS
├── .env.example                       # Mẫu biến môi trường chuẩn (không chứa secret thật)
├── docker-compose.yml                 # Production Oracle Ubuntu (3 CPU / 18 GB RAM: caddy, migrate, api, worker, signer-pool, postgres, redis-queue, redis-cache)
├── docker-compose.dev.yml             # Dev cục bộ Windows (postgres + redis-queue + redis-cache)
├── START_V3_LOCAL.bat                 # 1 file khởi chạy duy nhất trên Windows PC (CRLF chuẩn)
│
├── docs/                              # Bộ tài liệu thiết kế nguồn chuẩn duy nhất (Single Source of Truth)
│   ├── README.md
│   ├── 01_PRODUCT_SCOPE.md
│   ├── 02_ARCHITECTURE_AND_INFRA.md
│   ├── 03_DIRECTORY_STRUCTURE.md
│   ├── 04_DATABASE_SCHEMA.md
│   ├── 05_SIGNER_AND_PROFILES.md
│   ├── 06_API_AND_WS_SPEC.md
│   ├── 07_IMPLEMENTATION_AND_QA_PLAN.md
│   └── 08_MULTI_AGENT_SYSTEM_SPEC.md  # Kiến trúc vận hành Multi-Agent 2 Cấp – 2 Vòng (`/swarm`)
│
├── backend/                           # Cloud Backend 100% Python (FastAPI + Pydantic v2 + asyncpg)
│   ├── pyproject.toml                 # Dependencies (fastapi, uvicorn[standard], uvloop [sys_platform != 'win32'], sqlalchemy, asyncpg, alembic, arq, redis, argon2-cffi, cryptography, pillow, openpyxl, tls-client, pytest, ruff)
│   ├── Dockerfile                     # Multi-stage `python:3.12-slim-bookworm` (`glibc` ARM64/AMD64, CẤM Alpine vì `tls-client`/cgo; dùng chung cho migrate, api, worker)
│   ├── alembic.ini                    # Quản lý migration DB chuẩn hóa
│   ├── migrations/
│   │   ├── env.py
│   │   └── versions/
│   │       └── 001_initial_v3_schema.py  # 1 migration sạch tạo 30 bảng + FORCE RLS + 10 SECURITY DEFINER (7 Core + 3 Admin) + unaccent_vi + seed 4 gói
│   ├── app/
│   │   ├── main.py                    # FastAPI app, CORS, Gzip, lifespan (gọi `reset_all_desktop_devices_offline`), mount routers
│   │   ├── core/
│   │   │   ├── config.py              # Pydantic Settings (tách MIGRATION_DATABASE_URL vs DATABASE_URL, REDIS_QUEUE_URL vs REDIS_CACHE_URL, INTERNAL_SECRET)
│   │   │   ├── database.py            # Async engine/session pool + helper `with_tenant_tx(session, user_id)` + helper gọi 10 SECURITY DEFINER
│   │   │   ├── redis_client.py        # 2 client tách biệt: `redis_queue` (ARQ/PairCode/RateLimit/Lock) & `redis_cache` (Shopee SP/Hoa hồng)
│   │   │   ├── security.py            # Argon2id password, JWT access/refresh, rotated_at grace, AES-256-GCM, mask_email, X-Internal-Secret check
│   │   │   ├── quota.py               # QuotaGuard nguyên tử + Reserve & Refund + plan_expires_at fallback + kiểm tra lịch theo ngày D
│   │   │   ├── mailer.py              # Gửi Email xác nhận & reset mật khẩu (SMTP + Local `email_outbox`)
│   │   │   └── errors.py              # Chuẩn hóa JSON lỗi thống nhất (400/401/403/409/429/500)
│   │   ├── models/                    # SQLAlchemy 2.0 ORM models (30 bảng vật lý)
│   │   │   ├── auth.py                # Plan, User, UserSession, EmailToken, EmailOutbox
│   │   │   ├── quota.py               # UsageDaily, UsageDailyAccount, ApiUsageLedger
│   │   │   ├── desktop.py             # DesktopDevice (pair codes chuyển sang redis-queue)
│   │   │   ├── shopee.py              # ShopeeUidRegistry, PrewarmedProfile, ShopeeDeviceProfile, ShopeeAccount, ShopeeAccountVideo
│   │   │   ├── tiktok.py              # TiktokChannel, TiktokVideo, TiktokProduct, TiktokVideoProduct, DownloadJob
│   │   │   ├── matching.py            # ShopeeProduct, ProductMatch, MatchAudit
│   │   │   ├── studio.py              # MixPreset, MediaAsset, RenderJob
│   │   │   └── publishing.py          # PublishCampaign, PublishJob, PublishJobTransition, UserSetting, ActivityEvent
│   │   ├── schemas/                   # Pydantic v2 Request/Response schemas (nguồn sinh OpenAPI; flatten khớp types.ts; 64-bit ID dạng str)
│   │   │   ├── auth.py
│   │   │   ├── admin.py
│   │   │   ├── desktop.py
│   │   │   ├── accounts.py
│   │   │   ├── channels.py
│   │   │   ├── library.py
│   │   │   ├── matching.py
│   │   │   ├── studio.py
│   │   │   ├── publishing.py
│   │   │   └── system.py
│   │   ├── routers/                   # 1 bộ route duy nhất `/api/v3/...` + `/ws/*` + `/internal/*`
│   │   │   ├── health.py
│   │   │   ├── auth.py                # Register, Verify, Login, Refresh (rotated_at), Logout, Change/Forgot/Reset Pass, ws-ticket
│   │   │   ├── admin.py               # Quản lý user, gán gói VIP & hạn, xem usage TikTok/Shopee, tra cứu/mở khóa UID
│   │   │   ├── desktop.py             # Pair-code (redis-queue), pair/exchange, devices list (kèm ephemeral preview_token), revoke, download-info
│   │   │   ├── accounts.py            # Shopee accounts + UID Registry check + UNIQUE(spc_u) + PATCH UID mismatch check + sync + detail + perf
│   │   │   ├── channels.py            # TikTok channels + crawl + fallback cookie
│   │   │   ├── library.py             # Video library + downloads + refresh link + quick-pipeline
│   │   │   ├── matching.py            # Matching table (20/page), hybrid/image/text search, crop, commission, confirm
│   │   │   ├── studio.py              # Mix table (20/page), presets CRUD, apply-bulk (409 guard), test-preset
│   │   │   ├── publishing.py          # Jobs (quota theo ngày D), campaigns, auto-schedule, execute, calendar, Excel/Sheets
│   │   │   ├── system.py              # Dashboard, command-search (unaccent_vi), events/logs, 39 settings, diagnostics
│   │   │   ├── internal.py            # `/internal/tunnel/dispatch` & `/internal/realtime/emit` (chỉ container `worker`, kiểm tra `X-Internal-Secret`)
│   │   │   └── ws.py                  # `/ws/web` (browser realtime) & `/ws/desktop` (JSON-RPC multiplexed + X-Preview-Token/Addr)
│   │   ├── services/                  # Lớp logic nghiệp vụ độc lập
│   │   │   ├── signer_client.py       # Persistent async TCP client nối signer-pool (:9091) đúng RPC `sign_request` / `provision_profile`
│   │   │   ├── tunnel_hub.py          # Giữ kết nối `/ws/desktop` theo `(user_id, machine_id)` + `preview_token` RAM + định tuyến `target_machine_id` + `check_assets` theo từng máy + `disconnect_user`
│   │   │   ├── tunnel_proxy_client.py # Client cho `worker` gọi `/internal/tunnel/dispatch` (timeout phân tầng 35s/300s) & `/internal/realtime/emit` sang `api`
│   │   │   ├── realtime_hub.py        # Broadcast sự kiện WebSocket `/ws/web` theo `user_id`
│   │   │   ├── egress_client.py       # Cổng HTTP thống nhất: `pc_tunnel` (qua `http_proxy` RPC) hoặc `proxy` (trực tiếp qua `tls-client` `okhttp4_android_13` trong `asyncio.to_thread`)
│   │   │   ├── shopee_headers.py      # 4 bộ Headers chuẩn 1:1 từ V2 `headers.go` (Signed Mobile / Unsigned Mobile / VOD / Search H2)
│   │   │   ├── shopee_gateway.py      # Gọi Shopee (tự áp đúng nhóm header + QuotaGuard Reserve/Refund + Cookie Whitelist)
│   │   │   ├── tiktok_crawler.py      # Quét kênh TikTok (qua `follow_redirects=false` + đọc đủ mảng `set_cookies` + QuotaGuard)
│   │   │   ├── matcher_engine.py      # Crop ảnh (Pillow), tìm SP Shopee (HTTP/2 `okhttp4_h2`), cache `redis-cache`
│   │   │   ├── publish_executor.py    # State machine 8 API `video_upload/01..08` (checkpoint + idempotency + `OUTCOME_UNKNOWN`)
│   │   │   ├── caption_builder.py     # Dựng caption chuẩn (thay `{product_title}`, `{video_caption}`, `{hashtags}`, ≤ 150 ký tự)
│   │   │   └── sheet_importer.py      # Đọc/xuất Excel (`.xlsx`/`.csv`) & Google Sheets (khóa SSRF chỉ cho `docs.google.com/spreadsheets/`)
│   │   └── workers/
│   │       ├── arq_settings.py        # Cấu hình ARQ worker nối `redis-queue`
│   │       ├── scheduler.py           # Gọi `get_runnable_publish_jobs`, `recover_stale_running_publish_jobs`, `recover_stale_background_jobs`, `cleanup_expired_records`
│   │       └── profile_prewarmer.py   # Gọi `signer-pool` (`provision_profile`) duy trì 10–15 hồ sơ `READY` trong `prewarmed_profiles`
│   └── tests/                         # Bộ kiểm thử tự động Backend (tách cứng Unit của Coder vs Acceptance độc quyền Verifier)
│       ├── conftest.py                # [Shared File của be-core] Fixture PG16/RLS/users cơ sở
│       ├── unit/                      # [Coder viết & tự chạy] Unit tests cho từng module
│       └── acceptance/                # [ĐỘC QUYỀN verifier-r1 — Coder CẤM sửa] Kiểm chứng toàn diện theo TC-x.y
│           ├── conftest.py            # Fixture mở rộng riêng cho R1 (HTTP mock/replay khớp api_docs_hub)
│           ├── test_auth_and_rls.py   # 401 guard, register/verify/login, OTP brute-force, rotated_at 5s grace, 2-user RLS, 10 SECURITY DEFINER, suspend disconnect
│           ├── test_plans_and_quota.py# Free/VIP1/2/3, plan_expires_at (kể cả lúc worker execute), TikTok+Shopee requests, Reserve & Refund, quota ngày D
│           ├── test_uid_registry.py   # Khóa duy nhất SPC_U, pg_advisory_xact_lock race, trùng cùng 1 email, 409 masked email, PATCH UID mismatch, cooldown 24h
│           ├── test_signer_and_tunnel.py # RPC `sign_request`/`provision_profile`, JSON-RPC `http_proxy`, Multi-PC `check_assets` & routing, Internal RPC worker->api
│           ├── test_accounts_channels.py # 4 nhóm header Shopee (chặn gắn sign lên mall/affiliate), TikTok 302 + multi Set-Cookie
│           ├── test_library_matching.py  # Phân trang 20/trang, redis-cache hit, 64-bit ID dạng string
│           ├── test_studio_mix.py     # Chặn Mix `409 ASSET_NOT_DOWNLOADED`
│           └── test_publishing_system.py # Caption `{hashtags}`, DRYRUN_OK, outcome-review, state machine, `unaccent_vi`, SSRF Sheets/Webhook
│
├── signer-pool/                       # Dịch vụ Ký & Tạo Device Profile (Python Qiling 3-Layer 76B)
│   ├── Dockerfile                     # `python:3.12-slim-bookworm` (`glibc` ARM64/AMD64, CẤM Alpine) + Qiling + libshpssdk.so
│   ├── requirements.txt
│   ├── pool_server.py                 # Copy & tinh chỉnh từ v2 (`2 sign + 1 provision`, `MAX_SIGNS_PER_WORKER=100`, 1 thư mục `PROFILES_DIR`)
│   ├── device_gen_3layer.py           # Copy nguyên bản đã kiểm chứng từ v2 (`b1_len == 76`)
│   └── tests/
│       ├── unit/                      # [signer-desktop viết] Unit tests
│       └── acceptance/                # [ĐỘC QUYỀN verifier-r1] test_pool_server.py (`b1_len == 76`)
│
├── desktop/                           # Ứng dụng máy tính Windows (Go — ShopeeVideo.exe ~12 MB)
│   ├── go.mod / go.sum                # Bỏ `hashicorp/yamux`; THÊM `github.com/bogdanfinn/fhttp` + `github.com/bogdanfinn/utls`
│   ├── cmd/shopeevideo/               # Copy từ v2/desktop/cmd/shopeevideo/ (trỏ `/api/v3` & `/ws/desktop`)
│   └── internal/
│       ├── localhttp/                 # Copy từ v2 (`127.0.0.1:17890` + `X-Local-Token` + CORS dev)
│       ├── media/                     # Copy từ v2 (Download MP4, FFmpeg Mix, Probe, Extract Frame, AssetStore)
│       ├── uploader/                  # Copy từ v2 (Upload Shopee CDN + OkHttp4 uTLS)
│       └── tunnel/                    # TÁI CẤU TRÚC SẠCH: JSON-RPC multiplexed WS (bỏ Yamux) + `http_proxy` (`fhttp` H1/H2, `setHeaderExact`, `follow_redirects=false`, `set_cookies`, `safeDialAllowedTarget`)
│
├── frontend/                          # Duy nhất 1 bản Web UI chuẩn (dựng khung NGAY TỪ PHA 1!)
│   ├── package.json                   # React 19 + TypeScript + Vite + Tailwind + `@tanstack/react-query` + `openapi-typescript`
│   ├── vite.config.ts                 # Cổng dev chuẩn `5176`, proxy `/api/v3` & `/ws`
│   ├── tsconfig.json                  # `strict: true`
│   ├── src/
│   │   ├── api/
│   │   │   ├── schema.d.ts            # TỰ SINH 100% từ FastAPI `/openapi.json`
│   │   │   ├── client.ts              # Fetch client chuẩn (JWT + single-flight 401 refresh)
│   │   │   └── queries/               # TanStack Query hooks (1 nguồn cache duy nhất)
│   │   ├── shared/                    # Context, router, realtime WS, localPreview (`X-Local-Token`), format, caption
│   │   ├── components/                # UI kit primitives, overlays, DataTable, Auth views, Desktop/Quota modals
│   │   └── pages/                     # 9 trang giữ chuẩn UI/UX 1:1 V2 Next + `AdminPage.tsx` (chỉ hiện với role='admin')
│   └── tests/                         # Vitest tests (`unit/` của fe-ui · `acceptance/` độc quyền verifier-r1)
│       ├── unit/
│       └── acceptance/
│
├── tests/                             # [ĐỘC QUYỀN verifier-r2] Kịch bản Live E2E Playwright Chromium (`1920×1080`)
│   └── e2e/
│       └── verify_phase_<N>.py        # Tự động kiểm chứng Network (0 duplicate), Console (0 errors), UI Parity 1:1 V2
│
└── infra/                             # Hạ tầng triển khai & sao lưu cho Oracle Ubuntu
    ├── caddy/Caddyfile                # HTTPS tự động + Gzip/Brotli + SPA + `/downloads/` + chặn `/internal/*`
    ├── postgres/
    │   ├── postgresql.conf            # Tinh chỉnh Oracle 18 GB RAM (`shared_buffers=2GB`, `effective_cache_size=10GB`, `work_mem=32MB`)
    │   └── init_roles.sql             # Tạo role `svs_app` (`NOSUPERUSER NOBYPASSRLS`) & `svs_migrator`
    └── scripts/
        ├── run_logged_cmd.py          # Wrapper chạy lệnh chuẩn (chụp return code thật, tự Redact secret, tính SHA-256)
        ├── static_audit.py            # Script kiểm toán tĩnh 10 luật cứng bằng Python AST (Owned Paths, 24 RLS, 10 SEC DEFINER, cấm Alpine, Blacklist)
        ├── verify_evidence_packet.py  # Script xác minh JUnit/JSON + SHA-256 + Stale Commit + Secret Redaction Scanner
        ├── export_openapi.py          # Xuất `openapi.json` offline từ `app.openapi()` (không cần bật server tranh port)
        ├── backup_pg.sh               # Cron sao lưu mỗi đêm 03:00, giữ 7 ngày
        └── generate_openapi_ts.ps1    # Sinh `frontend/src/api/schema.d.ts` (hỗ trợ cả file tĩnh từ `export_openapi.py` & URL `:8000`)
```

---

## 2. Ma trận Di cư chính xác từ `v2/` sang `v3/` (Copy gì — Cải tiến gì — Viết mới gì — Bỏ gì)

| Thành phần ở `v2/` | Hành động sang `v3/` | Lý do cụ thể |
| :--- | :--- | :--- |
| `v2/frontend-next/src/components/ui/*` & `src/index.css` | ✅ **Copy trực tiếp sang `v3/frontend/` (ngay Pha 1)** | Bộ UI Kit, bảng màu, typography đã hoàn chỉnh và kiểm chứng |
| `v2/frontend-next/src/pages/*` (9 trang) | 🔁 **Copy giao diện 1:1 theo từng Pha (Pha 1 → Pha 6), thay lớp fetch bằng TanStack Query + OpenAPI client** | Giữ nguyên 100% nút bấm, tên thuần Việt, bố cục; xóa sạch request trùng & mapper vá lỗi |
| `v2/frontend-next/src/components/DesktopAndQuotaModals.tsx` | 🔁 **Copy bản tối giản mới nhất, thêm thanh đo TikTok/Shopee & trạng thái hết hạn VIP** | Đã được duyệt giao diện gọn sạch |
| `v2/desktop/` (`ShopeeVideo.exe`) | 🔧 **Copy `media/`, `localhttp/`, `uploader/` + Tái cấu trúc `internal/tunnel/`** | **Bỏ `hashicorp/yamux`**, chuyển sang **JSON-RPC multiplexed trên WebSocket**, thêm **`bogdanfinn/fhttp` + `bogdanfinn/utls`** cho lệnh `http_proxy` (H1 + H2 SETTINGS chuẩn, `follow_redirects=false`, `set_cookies`), giữ nguyên `X-Preview-Token` & `check_assets` |
| `v2/signer-pool/pool_server.py` & `device_gen_3layer.py` | 🔁 **Copy sang `v3/signer-pool/`**, chỉnh mặc định `2 sign + 1 provision`, **`MAX_SIGNS_PER_WORKER=100`**, giữ nguyên **1 thư mục `PROFILES_DIR`** và tên RPC `sign_request`/`provision_profile` | Lõi ký 3-Layer 76B đã kiểm chứng 100%, tránh lệch giao thức và tránh `UC_ERR_MAP` |
| `v2/server/` (Go ~15.000 dòng) | ❌ **KHÔNG copy — thay bằng `v3/backend/` Python FastAPI sạch** | Chỉ tham chiếu chuẩn xác 4 hàm header (`headers.go`), 6 hàm `SECURITY DEFINER` (`migrations/008..010`), `newOkHttp4H2Transport` (`dialer.go`), và 46 đặc tả tại `D:\APP\MinShopee\api_docs_hub\` |
| `v2/frontend/` (bản cũ) & AI Studio mock | ❌ **KHÔNG copy sang `v3/`** | Loại bỏ hoàn toàn bản cũ & dữ liệu mock |
| `v2/server/internal/db/migrations/001..013` | 🔁 **Gộp sạch thành `001_initial_v3_schema.py` (30 bảng + 10 `SECURITY DEFINER`)** | Bảo toàn 100% cơ chế an toàn RLS/Scheduler/Admin của V2, loại bỏ cột chắp vá |
| `v2/.devdata/pg/` | ❌ **KHÔNG copy dữ liệu cũ** | DB V3 khởi tạo **mới tinh sạch sẽ** để test từng chức năng từ đầu |
