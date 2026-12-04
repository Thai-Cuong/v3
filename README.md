# Shopee Video Studio V3

Nền tảng SaaS đa người dùng (Multi-Tenant) quản lý kênh TikTok, tải/trộn video cục bộ (0-byte MP4 trên VPS), ghép sản phẩm Shopee Affiliate, ký giao thức Mobile API 3-Layer 76B, và tự động lên lịch đăng Shopee Video.

---

## 1. Kiến Trúc Tổng Thể 4 Khối

| Khối | Thành phần | Vai trò cốt lõi |
| :--- | :--- | :--- |
| **Khối 1 — Web Frontend** | `frontend/` (React 19 · TypeScript Strict · Vite · Tailwind · TanStack Query) | Giao diện chuẩn 9 trang nghiệp vụ + Trang Admin; OpenAPI TypeScript Client tự sinh từ FastAPI `/openapi.json`; 1 lớp cache duy nhất (0 request trùng). |
| **Khối 2 — Cloud Backend** | `backend/` (Python 3.12 · FastAPI · SQLAlchemy 2.0 `asyncpg` · ARQ) | Container `api` chạy bắt buộc `--workers 1 --loop uvloop --http httptools` (giữ 100% WebSocket `/ws/desktop` & `/ws/web` chung 1 RAM). Container `worker` chạy ARQ hẹn giờ và gọi ngược về `api` qua `/internal/*` có `X-Internal-Secret`. |
| **Khối 3 — Signer Pool** | `signer-pool/` (Python 3.12 `glibc` · Qiling ARM64 3-Layer 76B) | 2 sign worker + 1 provision worker, tự xoay vòng sau `MAX_SIGNS_PER_WORKER=100`, khóa cứng `cpus: "2.0"` trên Oracle ARM64, dùng 1 thư mục `PROFILES_DIR` duy nhất. |
| **Khối 4 — Desktop Companion** | `desktop/` (`ShopeeVideo.exe`, Go · JSON-RPC WS · `fhttp`/`utls`) | Chạy trên PC người dùng: lưu 100% MP4 cục bộ (**0-byte MP4 trên VPS**), tải video, FFmpeg Mix, upload Shopee CDN, phát Preview `:17890` (`X-Local-Token`), và chuyển tiếp HTTP chuẩn OkHttp4 H1/H2. |

### Bảo mật & Cô lập Hạ tầng
- **Phân tách quyền PostgreSQL 16 + FORCE RLS:** Duy nhất container one-shot `migrate` nhận `MIGRATION_DATABASE_URL` (`svs_migrator`). Container `api` và `worker` chỉ dùng `DATABASE_URL` của role `svs_app` (`NOSUPERUSER NOBYPASSRLS`) với 24 bảng `ENABLE + FORCE ROW LEVEL SECURITY` và 10 hàm `SECURITY DEFINER` hẹp quyền.
- **Dual Redis tách biệt:** `redis-queue` (`appendonly yes`, `noeviction`, 256 MB) bảo vệ tuyệt đối hàng đợi ARQ, Pair Code và Rate Limit; `redis-cache` (`appendonly no`, `allkeys-lru`, 512 MB) chỉ phục vụ cache tìm kiếm sản phẩm & hoa hồng.
- **Mạng nội bộ `svs_internal`:** Chỉ duy nhất `caddy` mở cổng `80`/`443` ra Internet và chặn cứng mọi truy cập `/internal` & `/internal/*` bằng `HTTP 404`.
- **Base Image Python chuẩn `glibc`:** Cả `backend/Dockerfile` và `signer-pool/Dockerfile` đều dùng `python:3.12-slim-bookworm` (cấm Alpine `musl`).

---

## 2. Khởi Chạy Nhanh Trên Windows Local (`START_V3_LOCAL.bat`)

### Yêu cầu trước khi chạy
- Python 3.12 trong `.venv\` (`v3\.venv\Scripts\python.exe`)
- Node.js 20+ đã cài dependencies trong `frontend\` (`npm install`)
- File `.env` sao chép từ `.env.example` (mật khẩu local mặc định đồng bộ `svs_migrator_local_dev` / `svs_app_local_dev` khớp `setup_local_env.py`; nếu chưa có `.env` hoặc các biến `JWT_SECRET`/`JWT_SECRET_KEY`/`SVS_MASTER_KEY`/`INTERNAL_SECRET` đang trống, `START_V3_LOCAL.bat` sẽ tự sinh khóa ngẫu nhiên 32-byte hợp lệ và lưu vào `.env`).

### Chạy 1 cú click
Nhấp đúp hoặc chạy từ Command Prompt tại thư mục `v3\`:

```cmd
START_V3_LOCAL.bat
```

Script tự động thực hiện lần lượt:
1. Kiểm tra `.venv\Scripts\python.exe`, nạp biến môi trường từ `.env` và tự sinh/lưu các khóa local dev (`SVS_MASTER_KEY`, `JWT_SECRET`, `JWT_SECRET_KEY`, `INTERNAL_SECRET`, `SIGNER_POOL_SECRET`) nếu còn trống (không in secret ra màn hình).
2. Khởi động & kiểm tra PostgreSQL 16 cục bộ (`:5432`) cùng 2 Redis (`redis-queue :6379`, `redis-cache :6380`) qua `infra\scripts\setup_local_env.py`.
3. Chạy `alembic upgrade head` bằng `MIGRATION_DATABASE_URL` trong scope tách biệt, sau đó xóa sạch biến này trước khi khởi chạy dịch vụ runtime.
4. Mở 4 cửa sổ riêng biệt (`Signer Pool :9091`, `API Gateway :8000`, `ARQ Worker`, `Frontend Vite :5176`) và tự mở `ShopeeVideo.exe` (với `SVS_DEV_MODE=true`) nếu đã build sẵn.

Truy cập sau khi khởi động:
- **Web UI:** `http://127.0.0.1:5176`
- **API Docs (Swagger):** `http://127.0.0.1:8000/docs`
- **Healthcheck:** `http://127.0.0.1:8000/healthz`

---

## 3. Triển Khai Production Trên Oracle Cloud VPS (Ubuntu ARM64 · 3 OCPU · 18 GB RAM)

### 3.1. Chuẩn bị máy chủ & biến môi trường
```bash
cp .env.example .env
# Điền các giá trị sinh ngẫu nhiên mạnh (>= 32 bytes) cho Production (KHÔNG dùng mật khẩu *_local_dev):
# SVS_DOMAIN, POSTGRES_PASSWORD, SVS_MIGRATOR_PASSWORD, SVS_APP_PASSWORD,
# DATABASE_URL (svs_app), MIGRATION_DATABASE_URL (svs_migrator),
# SVS_MASTER_KEY, JWT_SECRET, JWT_SECRET_KEY, INTERNAL_SECRET, SIGNER_POOL_SECRET, SMTP_*
```

### 3.2. Build Frontend tĩnh & `ShopeeVideo.exe`
```bash
# Build Frontend tĩnh để Caddy phục vụ tại /srv/frontend
cd frontend && npm ci && npm run build && cd ..

# (Trên Windows) Build ShopeeVideo.exe Production chuẩn bằng script release (-trimpath -s -w -H=windowsgui + resource manifest):
powershell -NoProfile -ExecutionPolicy Bypass -File .\infra\scripts\build_desktop_release.ps1 -ServerURL "https://shopeevideo.duckdns.org" -OutputPath "downloads\ShopeeVideo.exe"
```

### 3.3. Khởi chạy 8 container Production
```bash
# Đảm bảo thư mục bind-mount profiles có quyền ghi cho container signer-pool (non-root USER svs):
mkdir -p /opt/svs/native/profiles && chmod 775 /opt/svs/native/profiles
# (Khuyến nghị: sau khi build image, lấy UID user svs bằng `docker compose run --rm --entrypoint id signer-pool` rồi `chown -R <uid>:<gid> /opt/svs/native/profiles`)

docker compose up -d --build
docker compose ps
```

8 container hoạt động trên mạng riêng `svs_internal`:
1. `caddy` (`80/443`, tự động HTTPS Let's Encrypt, chặn `/internal/*` 404)
2. `migrate` (one-shot `alembic upgrade head`, duy nhất cầm `MIGRATION_DATABASE_URL`)
3. `api` (`uvicorn --workers 1 --loop uvloop --http httptools`, `svs_app`)
4. `worker` (`arq app.workers.arq_settings.WorkerSettings`, `svs_app`)
5. `signer-pool` (`cpus: "2.0"`, `2 sign + 1 provision`, `MAX_SIGNS_PER_WORKER=100`)
6. `postgres` (PG16, `shm_size: 2g`, `infra/postgres/postgresql.conf`)
7. `redis-queue` (`appendonly yes`, `maxmemory 256mb`, `noeviction`)
8. `redis-cache` (`appendonly no`, `maxmemory 512mb`, `allkeys-lru`)

### 3.4. Cron Sao lưu PostgreSQL Hằng Đêm (03:00)
```bash
chmod +x infra/scripts/backup_pg.sh
crontab -e
# Thêm dòng sau để sao lưu lúc 03:00 mỗi ngày (tự nén gzip, kiểm tra toàn vẹn, giữ 7 ngày, cảnh báo đĩa >= 80%):
0 3 * * * /opt/svs/v3/infra/scripts/backup_pg.sh >> /var/log/svs_pg_backup.log 2>&1
```

---

## 4. Kiểm Thử & Kiểm Toán Chất Lượng

```powershell
# Kiểm thử cấu hình hạ tầng Production
.\.venv\Scripts\python.exe -m pytest infra/tests/unit/test_infra_prod.py -v

# Kiểm thử Backend
.\.venv\Scripts\python.exe -m pytest backend/tests/unit -v

# Kiểm tra lint Python
.\.venv\Scripts\ruff.exe check backend infra/tests/unit/test_infra_prod.py

# Kiểm thử Frontend (typecheck + unit + build)
Set-Location frontend; npm run typecheck; npm test -- --run; npm run build

# Kiểm thử Desktop Companion (Go)
Set-Location desktop; go test ./...

# Kiểm toán tĩnh 10 luật cứng
.\.venv\Scripts\python.exe infra/scripts/static_audit.py --repo-root . --role coder --base-ref NONE
```
