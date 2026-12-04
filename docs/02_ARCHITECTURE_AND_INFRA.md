> **[LEGACY / SUPERSEDED BY DOC 13–15]** Tài liệu đặc tả gốc V3 Baseline — chỉ giữ để tham chiếu lịch sử. Mọi chuẩn kiến trúc, DB schema, phân quyền Admin và kiểm thử hiện hành lấy bộ **Design Lock v2.2 (`docs/13`–`15`)** làm chuẩn cao nhất.

# 02 — Kiến Trúc Tổng Thể & Hạ Tầng Oracle VPS

## 1. Sơ đồ kiến trúc tổng thể 4 khối & Đường đi dữ liệu chuẩn

```text
┌────────────────────────────────────────────────────────────────────────────┐
│ KHỐI 1: WEB FRONTEND (v3/frontend/)                                        │
│ React 19 · TypeScript Strict · Vite · Tailwind CSS · TanStack Query        │
│ • Giao diện 1:1 chuẩn V2 Next (9 trang thuần Việt + Auth Email/Pass + Admin)│
│ • TypeScript API Client TỰ SINH 100% từ /openapi.json của FastAPI          │
│ • 1 lớp cache chung (TanStack Query) -> 0 request trùng, 0 lệch số liệu    │
└───────────────────────────────────┬────────────────────────────────────────┘
                                    │ HTTPS (/api/v3/*) + WSS (/ws/web)
                                    ▼
┌────────────────────────────────────────────────────────────────────────────┐
│ REVERSE PROXY: CADDY (:80 / :443)                                          │
│ • Tự động SSL Let's Encrypt · Nén Gzip & Brotli tự động                    │
│ • Phục vụ static SPA (frontend/dist) + tải /downloads/ShopeeVideo.exe      │
│ • CHẶN TUYỆT ĐỐI /internal/* từ Internet (trả 404)                         │
│ • Proxy /api/v3/* và /ws/* vào container `api` (mạng nội bộ `svs_internal`)│
└───────────────────────────────────┬────────────────────────────────────────┘
                                    │
                                    ▼
┌────────────────────────────────────────────────────────────────────────────┐
│ KHỐI 2A: API GATEWAY & WS HUB (`api` — Python FastAPI)                     │
│ • BẮT BUỘC `uvicorn --workers 1 --loop uvloop --http httptools`            │
│   -> 100% socket `/ws/desktop` & `/ws/web` + `preview_token` nằm chung RAM │
│ • Auth (Email/Argon2id/JWT/rotated_at) · QuotaGuard (Reserve & Refund)     │
│ • UID Registry Guard · Domain Routers (`/api/v3/*`)                        │
│ • Internal RPC (chỉ mạng `svs_internal`, kiểm tra `X-Internal-Secret`):    │
│     - `POST /internal/tunnel/dispatch` (cho `worker` gửi lệnh xuống PC)    │
│     - `POST /internal/realtime/emit`   (cho `worker` đẩy sự kiện lên Web)  │
└───────┬───────────────────┬──────────────────┬────────────────┬────────────┘
        │                   │                  │                │
        │   ┌───────────────┴──────────────┐   │                │
        │   │ KHỐI 2B: ARQ WORKER (`worker`)│   │                │
        │   │ • Hẹn giờ đăng, Retry, Sync  │   │                │
        │   │ • Pre-warm Profile Cron      │───┼─── Internal RPC (http://api:8000/internal/*)
        │   │ • KHÔNG mở WS hub rỗng riêng │   │
        │   └──────┬────────┬──────────────┘   │
        ▼          ▼        ▼                  ▼                ▼
┌────────────────┐ ┌──────────────────┐ ┌──────────────┐ ┌───────────────────┐
│ POSTGRESQL 16  │ │ REDIS-QUEUE      │ │ REDIS-CACHE  │ │ KHỐI 3: SIGNER    │
│ • 30 bảng sạch │ │ • AOF ON         │ │ • AOF OFF    │ │ (v3/signer-pool/) │
│ • FORCE RLS    │ │ • noeviction     │ │ • allkeys-lru│ │ • Qiling 3L-76B   │
│ • 10 SEC DEFINER│ │ • ARQ Jobs/Locks │ │ • Cache SP & │ │ • 2 sign + 1 prov │
│ • shm_size: 2g │ │ • Pair Codes 5m  │ │   Hoa hồng   │ │ • cpus: "2.0"     │
│ • Role tách:   │ │ • Rate Limits    │ │ • 512 MB     │ │ • 1 folder profile│
│   svs_migrator │ │ • 256 MB         │ └──────────────┘ │   độc quyền mount │
│   vs svs_app   │ └──────────────────┘                  └───────────────────┘
└────────────────┘                  ▲
  ▲ (one-shot `migrate` container)  │ WSS `/ws/desktop` (JSON-RPC Multiplexed, KHÔNG Yamux)
                                    │ Headers: Authorization, X-Preview-Token, X-Preview-Addr
┌───────────────────────────────────┴────────────────────────────────────────┐
│ KHỐI 4: DESKTOP COMPANION (v3/desktop/ -> ShopeeVideo.exe ~12 MB, Go)      │
│ • Bỏ `hashicorp/yamux`; dùng JSON-RPC multiplexed trên WebSocket chuẩn     │
│ • Bổ sung `bogdanfinn/fhttp` + `bogdanfinn/utls` cho lệnh `http_proxy`     │
│   (hỗ trợ `okhttp4_h1`, `okhttp4_h2` H2 SETTINGS chuẩn, `follow_redirects=false`)│
│ • Tải MP4 (0-byte VPS) · FFmpeg Mix · Upload Shopee CDN · Preview :17890   │
│ • `check_assets` khi kết nối -> trả `{"assets": {"<id>": <bytes>}}`        │
└────────────────────────────────────────────────────────────────────────────┘
```

### Khóa cứng chống lỗi mất kết nối đa tiến trình (`api` vs `worker`)

> **Quy tắc kiến trúc bắt buộc:**
> 1. Container `api` **BẮT BUỘC chạy đúng `1` tiến trình async (`uvicorn --workers 1 --loop uvloop --http httptools`)**. Toàn bộ tác vụ CPU-bound nặng đã tách hoàn toàn sang `signer-pool` (Qiling) và `ShopeeVideo.exe` (FFmpeg), nên 1 tiến trình `uvloop` gánh dư sức hàng nghìn request I/O đồng thời mà **100% kết nối WebSocket `/ws/desktop`, `/ws/web` và bản đồ `preview_token` ephemeral luôn nằm chung 1 không gian RAM** — loại bỏ hoàn toàn lỗi 50% miss kết nối khi chạy `--workers 2`.
> 2. Container `worker` (ARQ Scheduler) **tuyệt đối không tự giữ một `tunnel_hub` rỗng**. Khi đến giờ hẹn đăng bài (`publish_executor.py`) hoặc tác vụ nền cần gọi `http_proxy`, `upload_cdn`, `download`, `mix` trên PC khách hay đẩy tiến độ lên trình duyệt, `worker` gọi trực tiếp vào **`http://api:8000/internal/tunnel/dispatch`** và **`http://api:8000/internal/realtime/emit`** trên mạng Docker `svs_internal` kèm header `X-Internal-Secret` (`hmac.compare_digest`).
> 3. **Timeout phân tầng & Lease Heartbeat cho Internal RPC:**
>    - Nhóm lệnh nhanh (`probe`, `check_assets`, `extract_frame`): `cmd_timeout = 20s`, HTTP client timeout `35s`.
>    - Lệnh mạng (`http_proxy`): `cmd_timeout = 30s`, HTTP client timeout `45s`.
>    - Nhóm lệnh media/nặng (`download`, `mix`, `upload_cdn` MP4 tới 100+ MB): `cmd_timeout = 300s`, HTTP client `read_timeout = 315s`; đồng thời `publish_executor.py` chạy task heartbeat gia hạn `publish_jobs.lease_expires_at` mỗi 60 giây trong lúc chờ `upload_cdn` / `mix` để không bị `recover_stale_running_publish_jobs` tưởng nhầm worker chết.
> 4. **Base Image Docker bắt buộc (`glibc`, CẤM Alpine cho Python):**
>    - Cả `v3/backend/Dockerfile` (dùng chung cho `migrate`, `api`, `worker`) và `v3/signer-pool/Dockerfile` **BẮT BUỘC dùng `python:3.12-slim-bookworm` (Debian `glibc` ARM64/AMD64)**. Tuyệt đối **CẤM `python:3.12-alpine` (`musl`)** vì thư viện `tls-client` (`.so` cgo ARM64), `unicorn/qiling`, `uvloop`, `argon2-cffi` yêu cầu `glibc`.

---

## 2. Phân bổ tài nguyên tối ưu cho Oracle Cloud VPS (`Ubuntu ARM64 · 3 OCPU · 18 GB RAM · 150 GB SSD`)

### 2.1. Bảng cấp phát container trong `v3/docker-compose.yml`

| Container | Cấu hình chính | Giới hạn CPU (`cpus`) | Giới hạn RAM (`mem_limit`) | RAM dùng thực tế | Ghi chú quan trọng |
| :--- | :--- | :-: | :-: | :-: | :--- |
| `caddy` | `caddy:2-alpine` | `0.25` | `256 MB` | ~50 MB | SSL tự động + chặn `/internal/*` |
| `migrate` | One-shot `alembic upgrade head` (`restart: "no"`) | `0.50` | `512 MB` | Tạm lúc deploy | **Container duy nhất** cầm mật khẩu `svs_migrator` |
| `api` | `uvicorn --workers 1 --loop uvloop --http httptools` | `0.75` | `1.5 GB` | ~250–450 MB | Chỉ cầm `svs_app` (`NOBYPASSRLS`); giữ 100% WS Hub |
| `worker` | `arq app.workers.arq_settings.WorkerSettings` | `0.50` | `1.0 GB` | ~200–350 MB | Chỉ cầm `svs_app`; gọi PC qua Internal RPC tới `api` |
| `signer-pool` | **`2 sign + 1 provision`**, **`MAX_SIGNS_PER_WORKER=100`** | **`2.00`** *(khóa cứng)* | `4.0 GB` | ~1.2–2.0 GB | `cpu_shares: 512`; độc quyền mount `/opt/svs/native/profiles` |
| `postgres` | PG 16: `shared_buffers=2GB`, `effective_cache_size=10GB`, `work_mem=32MB`, `max_connections=100`, **`shm_size: 2g`** | `1.00` | `4.0 GB` | ~2.2–3.0 GB | `shm_size: 2g` bảo vệ `/dev/shm` cho Parallel Query/Vacuum (`dynamic_shared_memory_type = posix`) |
| `redis-queue` | `redis:7-alpine`: `--appendonly yes`, `--maxmemory 256mb`, **`--maxmemory-policy noeviction`** | `0.15` | `384 MB` | ~30–120 MB | **Chuyên cho ARQ Queue, Locks, Pair Codes (TTL 5p), Rate Limits** — 0% nguy cơ evict mất job ARQ có TTL! |
| `redis-cache` | `redis:7-alpine`: `--save ""`, `--appendonly no`, `--maxmemory 512mb`, **`--maxmemory-policy allkeys-lru`** | `0.15` | `640 MB` | ~50–512 MB | **Chuyên cho Cache SP & Hoa hồng Shopee** — tự xả mượt, không ghi AOF mòn SSD |
| **Tổng thực tế lúc cao tải** | **API Web luôn phản hồi `< 50 ms`** | **Chia sẻ 3 OCPU** *(Signer bị khóa tối đa 2.0)* | **~4.5–6.8 GB / 18 GB** | **Còn > 11 GB trống cho OS Page Cache** | Rất dư dả, không swap, không OOM |

> **Giải thích kỹ thuật 2 quyết định hạ tầng quan trọng:**
> - **Tại sao PostgreSQL 16 đặt `shared_buffers=2GB` + `shm_size: 2g`:** Trên Linux, PG16 cấp phát `shared_buffers` qua anonymous `mmap` (không rút từ `/dev/shm`), nhưng lại dùng `/dev/shm` (`dynamic_shared_memory_type = posix`) cho Parallel Query workers, Parallel Hash Join và Parallel Vacuum. Docker mặc định chỉ cấp 64 MB `/dev/shm` → truy vấn song song nặng sẽ văng `No space left on device`. Đặt `shm_size: 2g` triệt tiêu hoàn toàn lỗi này, còn `shared_buffers=2GB` là tối ưu cho DB metadata (0-byte MP4) để chừa RAM cho OS Page Cache và Qiling.
> - **Tại sao tách `redis-queue` và `redis-cache` thay vì dùng 1 Redis `volatile-lru`:** Thư viện Python **ARQ** gắn TTL (`EXPIRE`) lên chính các key vận hành quan trọng (`arq:job:*`, `arq:in-progress:*`, `arq:retry:*`, `arq:result:*`). Nếu gom chung với Cache rồi bật `volatile-lru`, khi Cache đầy Redis sẽ coi key ARQ ngang hàng key Cache và có thể xóa nhầm job đang chạy hoặc chờ retry! Tách 2 container Redis Alpine nhẹ (tốn thêm ~10 MB RAM trên VPS 18 GB) bảo đảm 100% an toàn cho hàng đợi đăng bài đồng thời giảm I/O ổ đĩa SSD vì Cache không cần ghi AOF.

### 2.2. Quy hoạch ổ cứng 150 GB SSD

| Thành phần | Dung lượng dự kiến | Chính sách kiểm soát |
| :--- | :--- | :--- |
| Hệ điều hành Ubuntu + Docker images | ~15–20 GB | `docker image prune` định kỳ |
| PostgreSQL 16 Data (`/var/lib/postgresql/data`) | ~2–25 GB | `cleanup_expired_records()` tự dọn log > 90 ngày |
| Backup tự động PostgreSQL (`pg_dump` `.sql.gz`) | ~5–15 GB | Cron hằng đêm 03:00, xoay vòng giữ 7 bản gần nhất |
| Kho Device Profiles (`/opt/svs/native/profiles/`) | ~1–3 GB | ~50–100 KB / profile → 10.000 profile < 1 GB |
| Log hệ thống & container | ≤ 2 GB | Docker `json-file` (`max-size: 20m`, `max-file: 5`) |
| Video MP4 của khách hàng | **0 GB** | Lưu 100% trên ổ cứng PC khách qua `ShopeeVideo.exe` |
| **Dung lượng dự phòng an toàn** | **> 85 GB trống** | Cảnh báo tự động nếu vượt 80% |

---

## 3. Thiết kế Bảo mật & Cô lập Đa Người Dùng (Security Architecture)

1. **Không còn `DEV_AUTH_BYPASS`:** Cả Local Test lẫn Production dùng chung 1 luồng **Email + Mật khẩu + Xác nhận Email + JWT + HttpOnly Refresh Cookie (`svs_refresh`)**. Mọi endpoint nghiệp vụ không có JWT hợp lệ đều trả **`HTTP 401`**.
2. **Danh sách Public Endpoints tối thiểu (không trả dữ liệu tenant):**
   - `GET /healthz`, `GET /api/v3/health`, `GET /api/v3/desktop/download-info`
   - `POST /api/v3/auth/register`, `verify-email`, `resend-verification`, `login`, `refresh`, `forgot-password`, `reset-password`
   - `POST /api/v3/desktop/pair/exchange`
3. **Phân tách quyền Database & RLS 2 lớp (Defense-in-Depth):**
   - **Tách container `migrate`:** Chỉ container one-shot `migrate` có biến `MIGRATION_DATABASE_URL` (role `svs_migrator`). Container `api` và `worker` chỉ nhận `DATABASE_URL` của role **`svs_app` (`NOSUPERUSER NOBYPASSRLS`)**.
   - **24 bảng nghiệp vụ bật `ENABLE + FORCE ROW LEVEL SECURITY`:** Mọi transaction người dùng đi qua `with_tenant_tx(session, user_id)` chạy `SELECT set_config('app.current_user_id', :uid, true);`.
   - **10 hàm `SECURITY DEFINER` hẹp quyền (7 Core + 3 Admin):** Các tác vụ pre-auth (`refresh`, xác thực `/ws/desktop`), reset trạng thái online khi `api` startup (`reset_all_desktop_devices_offline`), cross-tenant scheduler (`ARQ worker`), và báo cáo/cập nhật gói của Admin gọi duy nhất 10 hàm `SECURITY DEFINER` được kiểm soát chặt (chi tiết ở `04_DATABASE_SCHEMA.md`).
4. **Thu hồi tức thì khi Admin khóa tài khoản (`is_suspended = true`):**
   - Ngay khi Admin đặt `is_suspended = true`, Backend tự động thu hồi toàn bộ `user_sessions` (dưới `with_tenant_tx(target_user_id)`), gọi `tunnel_hub.disconnect_user(user_id)` và `realtime_hub.disconnect_user(user_id)` để đóng lập tức mọi kết nối WS; đồng thời `get_current_user()` và `get_runnable_publish_jobs()` luôn kiểm tra `u.is_suspended = FALSE`.
5. **Chặn SSRF toàn diện trên mọi đường gọi HTTP ra ngoài:**
   - PC Tunnel (`http_proxy`): dùng `safeDialAllowedTarget` (allowlist domain Shopee/TikTok + chặn IP private/LAN kể cả mỗi hop redirect).
   - Proxy riêng (`egress_mode = "proxy"` & `/accounts/test-proxy`): chỉ cho `http/https`, post-DNS check chặn toàn bộ IP private/loopback/Docker/IMDS (`169.254.169.254`).
   - Nhập Google Sheets (`/publishing/sheets/preview|import`): chỉ cho phép URL `https://docs.google.com/spreadsheets/...`, chặn redirect ra ngoài domain cho phép hoặc IP nội bộ.
   - Webhook (`/system/test-webhook` & gửi cảnh báo): bắt buộc `https://` public + post-DNS check chặn toàn bộ IP private/loopback/Docker bridge (`172.16.0.0/12`, `10.0.0.0/8`, `192.168.0.0/16`, `127.0.0.0/8`, `169.254.169.254`).
6. **Mã hóa bí mật lúc lưu trữ:**
   - Mật khẩu: **Argon2id**.
   - Refresh token, Desktop device token, Email OTP/Reset token, Pair code: **SHA-256 hash** (chưa từng lưu plain text).
   - Cookie Shopee (`cookie_raw`, `cookie_whitelist`), Proxy URL (có user:pass), Cookie TikTok dự phòng: mã hóa **AES-256-GCM** bằng `SVS_MASTER_KEY`.
7. **Cô lập mạng nội bộ Docker (`svs_internal`):**
   - `postgres` (`5432`), `redis-queue` (`6379`), `redis-cache` (`6379`), `signer-pool` (`9091`), và `api` (`8000`) **KHÔNG mở cổng ra Internet**. Duy nhất `caddy` mở `80` / `443` và chặn cứng mọi path `/internal/*` từ ngoài.

---

## 4. Đồng bộ hai chiều Multi-PC (`ShopeeVideo.exe`) ↔ Cloud Server

Khắc phục triệt để cả lỗi ảo `source_asset_not_found` lẫn lỗi **xung đột giữa nhiều máy tính (Multi-PC)** cho gói `VIP 1/2/3` (2–5 PC):
1. **Nguồn sự thật trạng thái Online:**
   - Lúc `api` khởi động (`lifespan` startup), gọi 1 lần `reset_all_desktop_devices_offline()` để dọn trạng thái treo trong DB sau restart.
   - `GET /api/v3/desktop/devices` luôn lấy trạng thái `online` trực tiếp từ RAM `tunnel_hub.is_online(user_id, machine_id)` làm nguồn sự thật duy nhất.
2. **Đồng bộ `check_assets` đúng theo từng `machine_id` (không phá trạng thái PC khác):**
   - Khi `ShopeeVideo.exe` của máy `M` kết nối vào `WSS /ws/desktop` (mang `Authorization: Bearer <device_token>`, `X-Preview-Token`, `X-Preview-Addr`):
     - `tunnel_hub` lưu socket + `preview_token` ephemeral + `preview_addr` theo khóa `(user_id, machine_id = M)`.
     - Ngay trong `on_connect`, `api` **CHỈ truy vấn các `media_assets` thuộc đúng `device_machine_id = M`** của user đó và gửi RPC `check_assets` với payload `{"asset_ids": [...]}` (tuyệt đối không hỏi PC B về file đang lưu trên PC A!).
   - `ShopeeVideo.exe` quét ổ cứng thật và trả về:
     ```json
     { "ok": true, "data": { "assets": { "<asset_id_1>": 15423890, "<asset_id_2>": 8210440 } } }
     ```
   - Server tính `missing_ids = set(requested_ids_of_M) - set(data["assets"].keys())`, xóa các dòng `media_assets` bị thiếu thuộc máy `M`, và **chỉ hạ `tiktok_videos.local_status = 'REMOTE'` khi video đó không còn dòng `media_assets` hợp lệ nào ở bất kỳ PC nào**; sau đó đẩy sự kiện `library.synced` qua `/ws/web`.
3. **Định tuyến đích danh theo `target_machine_id` cho lệnh phụ thuộc file đĩa:**
   - Khi chạy `mix`, `probe`, `extract_frame`, `upload_cdn`, `delete_asset`, `tunnel_hub` (và `/internal/tunnel/dispatch`) **bắt buộc định tuyến đích danh tới `target_machine_id = media_asset.device_machine_id`** đang giữ file thật (ưu tiên PC nào đang online nếu cùng file có bản sao trên nhiều PC). Nếu đúng PC giữ file đang offline → trả lỗi rõ ràng `"Máy tính <hostname> đang lưu video này hiện offline"`, không bao giờ bắn nhầm sang PC khác.
   - Các lệnh không phụ thuộc file đĩa sẵn (`http_proxy`, `download`) định tuyến tới PC Primary đang online hoặc `target_machine_id` do user chọn.
